//! Opt-in finite observation handoff. Only the worker pipe carries samples.
//! See docs/decisions/0003-modulation-inference.md.
use crate::{
    control::CaptureControl,
    io_control::{write_event, NonblockingFd},
};
use rustfft::num_complex::Complex32;
use std::{io, os::fd::RawFd, time::Duration};
use surf_rf::{inspection::SignalInspector, observation::ObservationTracker};

const CAPACITY: usize = 4;
const MAX_SAMPLES: usize = 500_000;
const CHANNEL_HZ: u32 = 40_000;

struct Window {
    id: u64,
    frequency: u64,
    start: f64,
    samples: Vec<Complex32>,
}

pub struct Selection {
    rate: u32,
    center: u64,
    interval: f64,
    next_check: f64,
    windows: Vec<Window>,
    collecting: bool,
}

// The collector connects the write end of an anonymous pipe to fd 0.
// Ignore ordinary stdin, files, terminals and inherited environment settings
// without that pipe. Never fall back to either public output stream.
fn worker_pipe(fd: RawFd) -> bool {
    // SAFETY: fstat initializes stat on success. Neither call takes ownership.
    unsafe {
        let mut stat = std::mem::MaybeUninit::uninit();
        libc::fstat(fd, stat.as_mut_ptr()) == 0
            && stat.assume_init().st_mode & libc::S_IFMT == libc::S_IFIFO
            && libc::fcntl(fd, libc::F_GETFL) & libc::O_ACCMODE == libc::O_WRONLY
    }
}

impl Selection {
    pub fn configured(rate: u32, center: u64) -> Option<Self> {
        let interval: f64 = std::env::var("SURF_AMC_PIPE_INTERVAL").ok()?.parse().ok()?;
        if !(2_000_000..=20_000_000).contains(&rate)
            || !(0.01..=3600.0).contains(&interval)
            || !worker_pipe(libc::STDIN_FILENO)
        {
            return None;
        }
        Some(Self::new(rate, center, interval))
    }

    fn new(rate: u32, center: u64, interval: f64) -> Self {
        Self {
            rate,
            center,
            interval,
            next_check: 0.0,
            windows: Vec::with_capacity(CAPACITY),
            collecting: false,
        }
    }

    pub fn push(&mut self, tracker: &ObservationTracker, time: f64, samples: &[Complex32]) {
        // A missing detection (including a reset on a gap) ends the window.
        let limit = MAX_SAMPLES.min(self.rate as usize / 20);
        if self.collecting {
            let window = self.windows.last_mut().unwrap();
            if tracker.detected_in_frame(window.id, time) {
                let take = samples.len().min(limit - window.samples.len());
                window.samples.extend_from_slice(&samples[..take]);
                self.collecting = window.samples.len() < limit;
                return;
            }
            self.collecting = false;
        }
        if self.windows.len() >= CAPACITY || time < self.next_check {
            return;
        }
        self.next_check = time + 0.005;
        let candidate = tracker
            .confirmed_snapshots()
            .into_iter()
            .filter(|track| {
                let offset = self.center.abs_diff(track.frequency_hz);
                let half = CHANNEL_HZ as u64 / 2;
                track.detected_time_ms >= 5.0
                    && track.mean_bandwidth_hz <= CHANNEL_HZ.into()
                    && offset > half + 25_000
                    && offset + half < self.rate as u64 * 3 / 8
                    && !self.windows.iter().any(|w| w.id == track.observation_id)
                    && tracker.detected_in_frame(track.observation_id, time)
            })
            .max_by(|a, b| a.peak_power_dbfs.total_cmp(&b.peak_power_dbfs));
        if let Some(track) = candidate {
            let mut data = Vec::with_capacity(limit);
            data.extend_from_slice(&samples[..samples.len().min(limit)]);
            self.windows.push(Window {
                id: track.observation_id,
                frequency: track.frequency_hz,
                start: time,
                samples: data,
            });
            self.collecting = samples.len() < limit;
            self.next_check = time + self.interval;
        }
    }

    /// Called after the source has stopped and all observation records were sent.
    pub fn deliver(self, control: &CaptureControl) -> io::Result<()> {
        let fd = libc::STDIN_FILENO;
        let _guard = NonblockingFd::new(fd)?;
        let mut deadline = CaptureControl::new(Some(Duration::from_millis(750)));
        deadline.cancelled = control.cancelled.clone();
        for window in self.windows {
            if deadline.stopped() {
                return Ok(());
            }
            let mut filter =
                SignalInspector::new(self.rate, self.center, window.frequency, CHANNEL_HZ);
            let mut iq = Vec::new();
            filter.push_with_channel(&window.samples, 0, |x, _| {
                iq.extend_from_slice(&x.re.to_le_bytes());
                iq.extend_from_slice(&x.im.to_le_bytes());
            });
            let report = filter.finish();
            let damaged = report.invalid_samples > 0 || report.clipped_fraction > 0.001;
            if damaged {
                iq.clear();
            }
            let mut header = serde_json::to_vec(&serde_json::json!({
                "observation_id": window.id,
                "frequency_hz": window.frequency,
                "window_start": window.start,
                "window_duration_ms": window.samples.len() as f64 * 1000.0 / self.rate as f64,
                "channel_bandwidth_hz": CHANNEL_HZ,
                "analysis_sample_rate_hz": report.analysis_sample_rate_hz,
                "window_samples": iq.len() / 8,
                "damaged": damaged,
            }))?;
            header.push(b'\n');
            if !write_event(fd, &header, &deadline)? || !write_event(fd, &iq, &deadline)? {
                return Ok(());
            }
        }
        // EOF without the sentinel means a failed or truncated delivery.
        write_event(fd, b"{}\n", &deadline)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use surf_rf::{dsp::BurstCandidate, event::ModulationGuess, observation::TrackerConfig};

    #[test]
    fn selector_respects_confirmation_gap_interval_and_capacity() {
        let mut tracker = ObservationTracker::new(TrackerConfig {
            frequency_tolerance_hz: 5_000,
            gap_seconds: 0.004,
            frame_seconds: 0.001,
            update_seconds: 1.0,
            max_tracks: 8,
            min_detections: 3,
            strong_peak_snr_db: 50.0,
        });
        let mut selection = Selection::new(2_000_000, 100_000_000, 0.1);
        let candidate = BurstCandidate {
            frequency_hz: 100_250_000,
            power_db: -20.0,
            noise_floor_db: -60.0,
            bandwidth_hz: 20_000,
            modulation_guess: ModulationGuess::Unknown,
        };
        let samples = vec![Complex32::default(); 2_000];
        let mut records = Vec::new();
        for i in 0..1000 {
            let time = i as f64 / 1000.0;
            let mut signal = candidate.clone();
            if i < 50 {
                signal.frequency_hz = 100_000_000; // DC
            } else if i < 100 {
                signal.bandwidth_hz = 80_000;
            }
            tracker.observe(time, &[signal], i % 30 == 0, &mut records);
            selection.push(&tracker, time, &samples);
        }
        assert_eq!(selection.windows.len(), CAPACITY);
        assert!(selection.windows[0].start >= 0.104);
        for window in &selection.windows {
            assert!(window.samples.len() < 60_000); // never spans a 30 ms gap
            assert!(!window.samples.is_empty());
        }
        for pair in selection.windows.windows(2) {
            assert!(pair[1].start >= pair[0].start + 0.1);
            assert_ne!(pair[1].id, pair[0].id);
        }
    }
}

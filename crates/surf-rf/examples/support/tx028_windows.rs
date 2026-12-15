//! Probe-only bounded IQ retention. No serialization or file I/O of samples.
use rustfft::num_complex::Complex32;
use serde::Serialize;
use std::collections::{BTreeSet, VecDeque};

pub const RATE: u32 = 8_000_000;
pub const WINDOW_SAMPLES: usize = RATE as usize / 2;
const HISTORY_SAMPLES: usize = RATE as usize / 25;
pub const MAX_WINDOWS: usize = 3;

pub struct Window {
    pub first_sample: u64,
    pub trigger_sample: u64,
    pub observation_id: u64,
    pub iq: Vec<u8>,
}

#[derive(Serialize)]
pub struct InputLevels {
    sample_count: usize,
    rms_dbfs: Option<f64>,
    peak_dbfs: Option<f64>,
    pretrigger_sample_count: usize,
    pretrigger_rms_dbfs: Option<f64>,
    components_at_cs8_rails: u64,
    measurement: &'static str,
}

impl Window {
    pub fn input_levels(&self) -> InputLevels {
        let samples = self.iq.len() / 2;
        let prior = (self.trigger_sample.saturating_sub(self.first_sample) as usize).min(samples);
        let (mut sum, mut prior_sum, mut peak, mut rails) = (0.0_f64, 0.0, 0.0_f64, 0);
        for (index, pair) in self.iq.chunks_exact(2).enumerate() {
            let i = pair[0] as i8;
            let q = pair[1] as i8;
            let power = (f64::from(i).powi(2) + f64::from(q).powi(2)) / 128.0_f64.powi(2);
            sum += power;
            peak = peak.max(power);
            if index < prior {
                prior_sum += power;
            }
            rails += u64::from(i == -128 || i == 127) + u64::from(q == -128 || q == 127);
        }
        let db = |power: f64| (power > 0.0 && power.is_finite()).then(|| 10.0 * power.log10());
        InputLevels {
            sample_count: samples,
            rms_dbfs: db(sum / samples.max(1) as f64),
            peak_dbfs: db(peak),
            pretrigger_sample_count: prior,
            pretrigger_rms_dbfs: db(prior_sum / prior.max(1) as f64),
            components_at_cs8_rails: rails,
            measurement: "full_band_complex_power_iq_divided_by_128_not_fft_bin_power; pretrigger_is_not_guaranteed_noise_only; zero_power_is_null",
        }
    }
}

pub struct Windows {
    history: VecDeque<u8>,
    expected: Option<u64>,
    seen: BTreeSet<u64>,
    active: Option<Window>,
    pub completed: Vec<Window>,
    pub gaps: u64,
    pub discarded_partial_windows: u64,
    pub skipped_triggers: u64,
}

impl Default for Windows {
    fn default() -> Self {
        Self {
            history: VecDeque::with_capacity(HISTORY_SAMPLES * 2),
            expected: None,
            seen: BTreeSet::new(),
            active: None,
            completed: Vec::with_capacity(MAX_WINDOWS),
            gaps: 0,
            discarded_partial_windows: 0,
            skipped_triggers: 0,
        }
    }
}

impl Windows {
    pub fn selected(&self, id: u64) -> bool {
        self.completed
            .iter()
            .chain(self.active.iter())
            .any(|window| window.observation_id == id)
    }

    pub fn push(&mut self, samples: &[Complex32], first: u64, trigger: Option<u64>) {
        if self.expected.is_some_and(|expected| expected != first) {
            self.gaps += 1;
            self.history.clear();
            if self.active.take().is_some() {
                self.discarded_partial_windows += 1;
            }
        }
        self.expected = Some(first + samples.len() as u64);
        if let Some(id) = trigger.filter(|id| !self.seen.contains(id)) {
            // A hard cap also bounds metadata if noisy RF creates many tracks.
            if self.seen.len() < 256 {
                self.seen.insert(id);
            }
            if self.active.is_none() && self.completed.len() < MAX_WINDOWS {
                let mut iq = Vec::with_capacity(WINDOW_SAMPLES * 2);
                iq.extend(self.history.iter().copied());
                self.active = Some(Window {
                    first_sample: first.saturating_sub(iq.len() as u64 / 2),
                    trigger_sample: first,
                    observation_id: id,
                    iq,
                });
            } else {
                self.skipped_triggers += 1;
            }
        }
        for sample in samples {
            // NativeSource converts CS8 to exact multiples of 1/128. This
            // inverse conversion preserves those bytes, including -128.
            let pair = [sample.re, sample.im]
                .map(|x| (x * 128.0).round().clamp(-128.0, 127.0) as i8 as u8);
            if let Some(window) = &mut self.active {
                window.iq.extend(pair);
                if window.iq.len() == WINDOW_SAMPLES * 2 {
                    self.completed.push(self.active.take().unwrap());
                }
            }
            if self.history.len() == HISTORY_SAMPLES * 2 {
                self.history.pop_front();
                self.history.pop_front();
            }
            self.history.extend(pair);
        }
    }

    pub fn finish(&mut self) {
        if self.active.take().is_some() {
            self.discarded_partial_windows += 1;
        }
        self.history.clear();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn zeros(n: usize) -> Vec<Complex32> {
        vec![Complex32::default(); n]
    }

    #[test]
    fn preserves_native_signed_bytes_and_prior_sample_interval() {
        let mut windows = Windows::default();
        windows.push(&[Complex32::new(-1.0, 127.0 / 128.0)], 100, None);
        windows.push(&zeros(WINDOW_SAMPLES - 1), 101, Some(8));
        let window = &windows.completed[0];
        assert_eq!((window.first_sample, window.trigger_sample), (100, 101));
        assert_eq!(&window.iq[..2], &[128, 127]);
        assert_eq!(window.iq.len(), WINDOW_SAMPLES * 2);
        assert_eq!(window.observation_id, 8);
    }

    #[test]
    fn gaps_discard_partial_windows_and_clear_history() {
        let mut windows = Windows::default();
        windows.push(&zeros(100), 0, Some(1));
        windows.push(&zeros(WINDOW_SAMPLES), 200, Some(2));
        assert_eq!(windows.gaps, 1);
        assert_eq!(windows.discarded_partial_windows, 1);
        assert_eq!(windows.completed[0].first_sample, 200);
        assert_eq!(windows.completed[0].observation_id, 2);
    }

    #[test]
    fn bounded_capacity_deduplicates_updates_and_counts_skipped_triggers() {
        let mut windows = Windows::default();
        let frame = zeros(WINDOW_SAMPLES);
        for id in 0..5 {
            windows.push(&frame, id * WINDOW_SAMPLES as u64, Some(id));
        }
        windows.push(&zeros(1), 5 * WINDOW_SAMPLES as u64, Some(4));
        assert_eq!(windows.completed.len(), MAX_WINDOWS);
        assert_eq!(windows.skipped_triggers, 2);
        assert_eq!(windows.history.len(), HISTORY_SAMPLES * 2);
        assert!(windows.active.is_none());
    }

    #[test]
    fn capture_end_discards_incomplete_window_without_decoding_it() {
        let mut windows = Windows::default();
        windows.push(&zeros(1), 0, Some(1));
        windows.finish();
        assert!(windows.completed.is_empty());
        assert_eq!(windows.discarded_partial_windows, 1);
        assert!(windows.history.is_empty());
    }

    #[test]
    fn bounded_input_levels_report_power_and_rails_without_samples() {
        let window = Window {
            first_sample: 10,
            trigger_sample: 11,
            observation_id: 1,
            iq: vec![0, 0, 127, 0, 128, 0],
        };
        let levels = window.input_levels();
        assert_eq!(levels.sample_count, 3);
        assert_eq!(levels.pretrigger_sample_count, 1);
        assert_eq!(levels.pretrigger_rms_dbfs, None);
        assert_eq!(levels.peak_dbfs, Some(0.0));
        assert_eq!(levels.components_at_cs8_rails, 2);
        let expected = 10.0 * ((127.0_f64.powi(2) / 128.0_f64.powi(2) + 1.0) / 3.0).log10();
        assert!((levels.rms_dbfs.unwrap() - expected).abs() < 1e-10);
        let encoded = serde_json::to_string(&levels).unwrap();
        assert!(encoded.len() < 1024);
        assert!(!encoded.contains("[0,0"));
    }
}

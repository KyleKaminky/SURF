//! Fixed-tuning discovery. Only the channels actually selected need extra metadata.
use super::{
    sensor_pulses, source, windows, CaptureControl, Complex32, IqSource, ObservationTracker,
    SensorFixture, SignalObservation, Windows, BUILTIN_MIN_TRIGGER_DETECTIONS, FFT, RATE,
};
use anyhow::{ensure, Result};
use rand::{rngs::StdRng, RngCore, SeedableRng};
use serde::Serialize;
use std::{collections::VecDeque, ops::Range};

pub const FIXTURE_BAND: (u64, u64) = (433_050_000, 434_790_000);
pub const FIXTURE_CENTER: u64 = 434_920_000;
pub const FOCUS_TOLERANCE_HZ: u64 = 5_000;
const FOCUS_MIN_DETECTIONS: u64 = 5;

#[derive(Default, Serialize)]
pub struct Selection {
    /// Number of tracks crossing the hit threshold in the requested band.
    qualifying_tracks: u64,
    startup_skips: u64,
    sparse_skips: u64,
    repeated_channel_skips: u64,
    simultaneous_skips: u64,
    #[serde(skip)]
    channels: Vec<(u64, u64)>,
    #[serde(skip)]
    focused: bool,
}

impl Selection {
    // A targeted follow-up accepts separate onsets in the same narrow band.
    // Sparse tracks in prior surveys reached 24 hits only after 100+ ms,
    // outside the 40 ms history. Trigger earlier, keeping that history bound.
    pub fn new(focused: bool) -> Self {
        Self {
            focused,
            ..Self::default()
        }
    }

    pub fn min_detections(&self) -> u64 {
        if self.focused {
            FOCUS_MIN_DETECTIONS
        } else {
            BUILTIN_MIN_TRIGGER_DETECTIONS
        }
    }

    pub fn validate(band: (u64, u64), center: u64) -> Result<()> {
        let (low, high) = band;
        ensure!(
            low >= 1_020_000
                && high <= 5_999_980_000
                && (100_000..=2_800_000).contains(&high.saturating_sub(low))
                && (1_000_000..=6_000_000_000).contains(&center)
                && (center < low || center > high)
                && [low, high]
                    .iter()
                    .all(|edge| (130_000..=2_930_000).contains(&edge.abs_diff(center))),
            "discovery band must fit one usable tuning, clear of DC and filter edges"
        );
        Ok(())
    }

    pub fn frequency(&self, id: u64) -> Option<u64> {
        self.channels
            .iter()
            .find(|(key, _)| *key == id)
            .map(|x| x.1)
    }

    // The tracker increments once per track per FFT. At exactly the threshold
    // each track gets one decision, including when another window is active.
    pub fn choose(
        &mut self,
        tracker: &ObservationTracker,
        frame_end: f64,
        anchor: f64,
        band: (u64, u64),
    ) -> Option<SignalObservation> {
        let minimum = self.min_detections();
        let mut eligible = tracker.confirmed_snapshots().into_iter().filter(|r| {
            if r.last_seen != frame_end
                || r.detection_count != minimum
                || !(band.0..=band.1).contains(&r.frequency_hz)
            {
                return false;
            }
            self.qualifying_tracks += 1;
            if r.first_seen < anchor + FFT as f64 / RATE as f64 {
                // Activity already present at stream start lacks a measured onset.
                self.startup_skips += 1;
            } else if r.duration_ms > 40.0 {
                // A complete onset would already have escaped the pretrigger history.
                self.sparse_skips += 1;
            } else if !self.focused
                && self
                    .channels
                    .iter()
                    .any(|(_, hz)| hz.abs_diff(r.frequency_hz) <= 20_000)
            {
                self.repeated_channel_skips += 1;
            } else {
                return true;
            }
            false
        });
        let mut best = eligible.next()?;
        for other in eligible {
            self.simultaneous_skips += 1;
            if other.peak_power_dbfs > best.peak_power_dbfs {
                best = other;
            }
        }
        Some(best)
    }

    pub fn update(&mut self, windows: &Windows, trigger: Option<SignalObservation>) {
        self.channels.retain(|(id, _)| windows.selected(*id));
        if let Some(row) = trigger.filter(|r| windows.selected(r.observation_id)) {
            self.channels.push((row.observation_id, row.frequency_hz));
        }
        debug_assert!(self.channels.len() <= windows::MAX_WINDOWS);
    }

    pub fn skipped(&self) -> u64 {
        self.startup_skips
            + self.sparse_skips
            + self.repeated_channel_skips
            + self.simultaneous_skips
    }
}

// Deterministic two-second control. Generate one FFT at a time and pass
// through the exact same detector, tracker, pretrigger and decode path as RX.
pub struct Fixture {
    cursor: usize,
    pulses: VecDeque<(Range<usize>, usize)>,
    tones: [Complex32; 16],
    rng: StdRng,
}

impl Fixture {
    pub fn new() -> Self {
        let mut pulses = VecDeque::new();
        for (offset_ms, step, kind) in [
            (0, 2, SensorFixture::Valid),
            (600, 3, SensorFixture::BadChecksum),
            (1200, 2, SensorFixture::Valid),
        ] {
            let offset = offset_ms * 8000;
            for pulse in sensor_pulses(kind) {
                pulses.push_back((pulse.start + offset..pulse.end + offset, step));
            }
        }
        // A brief, unrelated in-band carrier. It must remain observable but
        // not reach the minimum number of detections for a decode.
        let start = 1800 * 8000;
        pulses.push_back((start..start + 8000, 1));
        Self {
            cursor: 0,
            pulses,
            tones: std::array::from_fn(|n| {
                Complex32::from_polar(0.055, -std::f32::consts::TAU * n as f32 / 16.0)
            }),
            rng: StdRng::seed_from_u64(20261214),
        }
    }
}

impl IqSource for Fixture {
    fn name(&self) -> &'static str {
        "simulated"
    }

    fn read_into(
        &mut self,
        samples: &mut [Complex32],
        _control: &CaptureControl,
    ) -> Result<Option<source::FrameInfo>, source::SourceError> {
        let first = self.cursor;
        if first >= 2 * RATE as usize {
            return Ok(None);
        }
        for sample in samples {
            let bits = self.rng.next_u32();
            let noise = |x: u8| (f32::from(x) - 127.5) / 4096.0;
            *sample = Complex32::new(noise(bits as u8), noise((bits >> 8) as u8));
            if let Some((pulse, step)) = self.pulses.front() {
                if pulse.contains(&self.cursor) {
                    *sample += self.tones[self.cursor * step % self.tones.len()];
                }
                if self.cursor + 1 == pulse.end {
                    self.pulses.pop_front();
                }
            }
            self.cursor += 1;
        }
        Ok(Some(source::FrameInfo {
            first_sample: first as u64,
        }))
    }
}

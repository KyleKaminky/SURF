use crate::event::ModulationGuess;
use rustfft::num_complex::Complex32;
use rustfft::FftPlanner;
use std::sync::Arc;

#[derive(Debug, Clone)]
pub struct BurstCandidate {
    pub frequency_hz: u64,
    pub power_db: f32,
    pub noise_floor_db: f32,
    pub bandwidth_hz: u64,
    pub modulation_guess: ModulationGuess,
}

#[derive(Debug, Clone)]
pub struct SpectrumSnapshot {
    pub timestamp: f64,
    pub candidate: Option<BurstCandidate>,
}

pub struct SpectrumAnalyzer {
    fft_size: usize,
    sample_rate_hz: u32,
    center_freq_hz: u64,
    threshold_db: f32,
    dc_suppression_bins: usize,
    window: Vec<f32>,
    fft: Arc<dyn rustfft::Fft<f32>>,
    buffer: Vec<Complex32>,
    scratch: Vec<Complex32>,
    power: Vec<f32>,
    noise: Vec<f32>,
    normalization: f32,
}

impl SpectrumAnalyzer {
    pub fn new(
        fft_size: usize,
        sample_rate_hz: u32,
        center_freq_hz: u64,
        threshold_db: f32,
        dc_suppression_bins: usize,
    ) -> Self {
        assert!(fft_size >= 128 && fft_size.is_power_of_two());
        assert!(dc_suppression_bins < fft_size / 2);
        assert!(sample_rate_hz > 0 && threshold_db.is_finite() && threshold_db > 0.0);
        let mut planner = FftPlanner::new();
        let fft = planner.plan_fft_forward(fft_size);
        let window = hann_window(fft_size);
        let normalization = window.iter().sum::<f32>().powi(2);
        let scratch = vec![Complex32::default(); fft.get_inplace_scratch_len()];

        Self {
            fft_size,
            sample_rate_hz,
            center_freq_hz,
            threshold_db,
            dc_suppression_bins,
            window,
            fft,
            buffer: vec![Complex32::default(); fft_size],
            scratch,
            power: vec![0.0; fft_size],
            noise: Vec::with_capacity(fft_size),
            normalization,
        }
    }

    /// Timestamp is the first sample time, supplied by capture, not DSP wall time.
    pub fn analyze(&mut self, samples: &[Complex32], timestamp: f64) -> SpectrumSnapshot {
        if !self.compute_spectrum(samples) {
            return SpectrumSnapshot {
                timestamp,
                candidate: None,
            };
        }

        let noise_floor_db = self.noise_floor();
        let (peak_index, peak_power_db) = self
            .power
            .iter()
            .copied()
            .enumerate()
            .max_by(|(_, left), (_, right)| left.total_cmp(right))
            .unwrap();
        let candidate = (peak_power_db - noise_floor_db >= self.threshold_db).then(|| {
            let (start, end) = contiguous_region(
                &self.power,
                peak_index,
                noise_floor_db + self.threshold_db * 0.65,
            );
            self.candidate(peak_index, start, end, noise_floor_db)
        });
        SpectrumSnapshot {
            timestamp,
            candidate,
        }
    }

    /// Find distinct above-threshold regions. Retain the strongest `limit` regions
    /// in a caller-owned buffer and return the number omitted by this bound.
    pub fn analyze_regions(
        &mut self,
        samples: &[Complex32],
        candidates: &mut Vec<BurstCandidate>,
        limit: usize,
    ) -> usize {
        assert!(limit > 0);
        candidates.clear();
        if !self.compute_spectrum(samples) {
            return 0;
        }
        let noise = self.noise_floor();
        // A noiseless fixture can put the median below f32 FFT roundoff. Avoid
        // turning numerical residue into tracks; this is not an RF noise model.
        let strongest = self.power.iter().copied().fold(f32::NEG_INFINITY, f32::max);
        let floor = (noise + self.threshold_db * 0.65).max(strongest - 120.0);
        let mut index = 0;
        let mut found = 0_usize;
        while index < self.power.len() {
            if self.power[index] < floor {
                index += 1;
                continue;
            }
            let start = index;
            let mut peak = index;
            while index + 1 < self.power.len() && self.power[index + 1] >= floor {
                index += 1;
                if self.power[index] > self.power[peak] {
                    peak = index;
                }
            }
            if self.power[peak] - noise >= self.threshold_db {
                found += 1;
                let candidate = self.candidate(peak, start, index, noise);
                if candidates.len() < limit {
                    candidates.push(candidate);
                } else {
                    let weakest = candidates
                        .iter()
                        .enumerate()
                        .min_by(|(_, a), (_, b)| a.power_db.total_cmp(&b.power_db))
                        .unwrap()
                        .0;
                    if candidate.power_db > candidates[weakest].power_db {
                        candidates[weakest] = candidate;
                    }
                }
            }
            index += 1;
        }
        candidates.sort_unstable_by_key(|candidate| candidate.frequency_hz);
        found.saturating_sub(limit)
    }

    fn compute_spectrum(&mut self, samples: &[Complex32]) -> bool {
        if samples.len() != self.fft_size {
            return false;
        }

        for ((out, sample), window) in self.buffer.iter_mut().zip(samples).zip(&self.window) {
            *out = *sample * *window;
        }
        self.fft
            .process_with_scratch(&mut self.buffer, &mut self.scratch);
        self.noise.clear();
        for (index, power) in self.power.iter_mut().enumerate() {
            let fft_index = (index + self.fft_size / 2) % self.fft_size;
            let linear = self.buffer[fft_index].norm_sqr() / self.normalization;
            *power = 10.0 * linear.max(1.0e-20).log10();
            if index.abs_diff(self.fft_size / 2) <= self.dc_suppression_bins {
                *power = f32::NEG_INFINITY;
            } else {
                self.noise.push(*power);
            }
        }
        true
    }

    fn noise_floor(&mut self) -> f32 {
        let middle = self.noise.len() / 2;
        let (_, noise, _) = self.noise.select_nth_unstable_by(middle, f32::total_cmp);
        *noise
    }

    fn candidate(
        &self,
        peak_index: usize,
        start_bin: usize,
        end_bin: usize,
        noise_floor_db: f32,
    ) -> BurstCandidate {
        let bin_width_hz = self.sample_rate_hz as f32 / self.fft_size as f32;
        let center_offset_bins = peak_index as isize - (self.fft_size / 2) as isize;
        let frequency_hz = (self.center_freq_hz as i128
            + (center_offset_bins as f32 * bin_width_hz) as i128)
            .max(0) as u64;
        let bandwidth_hz = (((end_bin - start_bin + 1) as f32) * bin_width_hz).round() as u64;
        // Spectral peak count alone cannot distinguish a carrier, OOK, and FSK.
        let modulation_guess = ModulationGuess::Unknown;

        BurstCandidate {
            frequency_hz,
            power_db: self.power[peak_index],
            noise_floor_db,
            bandwidth_hz,
            modulation_guess,
        }
    }
}

pub struct BurstTracker {
    last_frequency_hz: Option<u64>,
    burst_start: Option<f64>,
    tolerance_hz: u64,
    last_time: Option<f64>,
    frame_seconds: f64,
}

impl BurstTracker {
    pub fn new(tolerance_hz: u64, frame_seconds: f64) -> Self {
        Self {
            last_frequency_hz: None,
            burst_start: None,
            tolerance_hz,
            last_time: None,
            frame_seconds,
        }
    }

    pub fn duration_ms(&mut self, snapshot: &SpectrumSnapshot) -> Option<f32> {
        let Some(candidate) = snapshot.candidate.as_ref() else {
            self.reset();
            return None;
        };
        let same_burst = self
            .last_frequency_hz
            .map(|previous| previous.abs_diff(candidate.frequency_hz) <= self.tolerance_hz)
            .unwrap_or(false)
            && self.last_time.is_some_and(|last| {
                let gap = snapshot.timestamp - last;
                gap > 0.0 && gap <= self.frame_seconds * 1.5
            });

        if !same_burst {
            self.burst_start = Some(snapshot.timestamp);
        }

        self.last_frequency_hz = Some(candidate.frequency_hz);
        self.last_time = Some(snapshot.timestamp);
        let start = self.burst_start.unwrap_or(snapshot.timestamp);
        Some(((snapshot.timestamp - start + self.frame_seconds) * 1000.0).max(0.0) as f32)
    }

    pub fn reset(&mut self) {
        self.last_frequency_hz = None;
        self.burst_start = None;
        self.last_time = None;
    }
}

fn hann_window(size: usize) -> Vec<f32> {
    (0..size)
        .map(|index| {
            let phase = std::f32::consts::TAU * index as f32 / size as f32;
            0.5 * (1.0 - phase.cos())
        })
        .collect()
}

fn contiguous_region(values: &[f32], peak_index: usize, floor: f32) -> (usize, usize) {
    let mut start = peak_index;
    while start > 0 && values[start - 1] >= floor {
        start -= 1;
    }

    let mut end = peak_index;
    while end + 1 < values.len() && values[end + 1] >= floor {
        end += 1;
    }

    (start, end)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_contiguous_region_around_peak() {
        let values = vec![-30.0, -12.0, -4.0, -5.0, -20.0];
        assert_eq!(contiguous_region(&values, 2, -15.0), (1, 3));
    }

    #[test]
    fn tone_power_is_independent_of_fft_size() {
        for size in [512, 2048, 8192] {
            let mut analyzer = SpectrumAnalyzer::new(size, 8_000_000, 434_000_000, 18.0, 5);
            let samples = crate::fixtures::tone(size, 32.0, 0.5);
            let peak = analyzer.analyze(&samples, 10.0).candidate.unwrap();
            assert!(
                (peak.power_db - (-6.0206)).abs() < 0.01,
                "{}",
                peak.power_db
            );
            assert_eq!(
                peak.frequency_hz,
                434_000_000 + 32 * 8_000_000 / size as u64
            );
            assert!(matches!(peak.modulation_guess, ModulationGuess::Unknown));
        }
    }

    #[test]
    fn suppresses_dc_without_losing_off_center_signal() {
        let mut samples = crate::fixtures::noise(2048, 0.01, 7);
        crate::fixtures::add_tone(&mut samples, 0.0, 0.7);
        crate::fixtures::add_tone(&mut samples, -64.0, 0.15);
        let mut analyzer = SpectrumAnalyzer::new(2048, 8_000_000, 434_000_000, 18.0, 5);
        assert_eq!(
            analyzer
                .analyze(&samples, 10.0)
                .candidate
                .unwrap()
                .frequency_hz,
            433_750_000
        );
    }

    #[test]
    fn seeded_noise_and_silence_do_not_trigger_at_test_threshold() {
        let mut analyzer = SpectrumAnalyzer::new(2048, 8_000_000, 434_000_000, 18.0, 5);
        assert!(analyzer
            .analyze(&vec![Complex32::default(); 2048], 0.0)
            .candidate
            .is_none());
        for seed in 0..100 {
            assert!(analyzer
                .analyze(&crate::fixtures::noise(2048, 0.02, seed), 0.0)
                .candidate
                .is_none());
        }
    }

    #[test]
    fn ook_gap_and_dropped_samples_reset_duration() {
        let mut analyzer = SpectrumAnalyzer::new(2048, 2_048_000, 434_000_000, 18.0, 5);
        let mut tracker = BurstTracker::new(4000, 0.001);
        let tone = crate::fixtures::tone(2048, 32.0, 0.5);
        assert!((tracker.duration_ms(&analyzer.analyze(&tone, 10.0)).unwrap() - 1.0).abs() < 0.01);
        assert!(
            (tracker
                .duration_ms(&analyzer.analyze(&tone, 10.001))
                .unwrap()
                - 2.0)
                .abs()
                < 0.01
        );
        assert!(tracker
            .duration_ms(&analyzer.analyze(&vec![Complex32::default(); 2048], 10.002))
            .is_none());
        assert!(
            (tracker
                .duration_ms(&analyzer.analyze(&tone, 10.003))
                .unwrap()
                - 1.0)
                .abs()
                < 0.01
        );
        assert!(
            (tracker
                .duration_ms(&analyzer.analyze(&tone, 10.100))
                .unwrap()
                - 1.0)
                .abs()
                < 0.01
        );
    }

    #[test]
    fn fsk_fixture_tracks_both_tone_positions_without_claiming_modulation() {
        let mut analyzer = SpectrumAnalyzer::new(2048, 2_048_000, 434_000_000, 18.0, 5);
        for bin in [-32, 32, -32, 32] {
            let peak = analyzer
                .analyze(&crate::fixtures::tone(2048, bin as f32, 0.5), 1.0)
                .candidate
                .unwrap();
            assert_eq!(peak.frequency_hz as i64, 434_000_000 + bin as i64 * 1000);
            assert!(matches!(peak.modulation_guess, ModulationGuess::Unknown));
        }
    }
}

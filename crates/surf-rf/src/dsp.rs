use crate::event::ModulationGuess;
use rustfft::num_complex::Complex32;
use rustfft::FftPlanner;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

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
}

impl SpectrumAnalyzer {
    pub fn new(
        fft_size: usize,
        sample_rate_hz: u32,
        center_freq_hz: u64,
        threshold_db: f32,
        dc_suppression_bins: usize,
    ) -> Self {
        let mut planner = FftPlanner::new();
        let fft = planner.plan_fft_forward(fft_size);
        let window = hann_window(fft_size);

        Self {
            fft_size,
            sample_rate_hz,
            center_freq_hz,
            threshold_db,
            dc_suppression_bins,
            window,
            fft,
        }
    }

    pub fn analyze(&self, samples: &[Complex32]) -> SpectrumSnapshot {
        let timestamp = unix_timestamp();
        if samples.len() != self.fft_size {
            return SpectrumSnapshot {
                timestamp,
                candidate: None,
            };
        }

        let mut buffer: Vec<Complex32> = samples
            .iter()
            .zip(self.window.iter())
            .map(|(sample, window)| *sample * *window)
            .collect();

        self.fft.process(&mut buffer);

        let shifted_power = shifted_power_db(&buffer);
        let detection_power = suppress_dc_bins(&shifted_power, self.dc_suppression_bins);
        let noise_floor_db = median(&shifted_power);
        let Some((peak_index, peak_power_db)) = detection_power
            .iter()
            .copied()
            .enumerate()
            .max_by(|(_, left), (_, right)| left.total_cmp(right))
        else {
            return SpectrumSnapshot {
                timestamp,
                candidate: None,
            };
        };

        if peak_power_db - noise_floor_db < self.threshold_db {
            return SpectrumSnapshot {
                timestamp,
                candidate: None,
            };
        }

        let bin_width_hz = self.sample_rate_hz as f32 / self.fft_size as f32;
        let burst_floor = noise_floor_db + self.threshold_db * 0.65;
        let (start_bin, end_bin) = contiguous_region(&detection_power, peak_index, burst_floor);
        let center_offset_bins = peak_index as isize - (self.fft_size / 2) as isize;
        let frequency_hz = (self.center_freq_hz as i128
            + (center_offset_bins as f32 * bin_width_hz) as i128)
            .max(0) as u64;
        let bandwidth_hz = (((end_bin - start_bin + 1) as f32) * bin_width_hz).round() as u64;
        let modulation_guess =
            estimate_modulation(&detection_power[start_bin..=end_bin], burst_floor);

        SpectrumSnapshot {
            timestamp,
            candidate: Some(BurstCandidate {
                frequency_hz,
                power_db: peak_power_db,
                noise_floor_db,
                bandwidth_hz,
                modulation_guess,
            }),
        }
    }
}

pub struct BurstTracker {
    last_frequency_hz: Option<u64>,
    burst_start: Option<f64>,
    tolerance_hz: u64,
}

impl BurstTracker {
    pub fn new(tolerance_hz: u64) -> Self {
        Self {
            last_frequency_hz: None,
            burst_start: None,
            tolerance_hz,
        }
    }

    pub fn duration_ms(&mut self, snapshot: &SpectrumSnapshot) -> Option<f32> {
        let candidate = snapshot.candidate.as_ref()?;
        let same_burst = self
            .last_frequency_hz
            .map(|previous| previous.abs_diff(candidate.frequency_hz) <= self.tolerance_hz)
            .unwrap_or(false);

        if !same_burst {
            self.burst_start = Some(snapshot.timestamp);
        }

        self.last_frequency_hz = Some(candidate.frequency_hz);
        let start = self.burst_start.unwrap_or(snapshot.timestamp);
        Some(((snapshot.timestamp - start) * 1000.0).max(0.0) as f32)
    }
}

fn hann_window(size: usize) -> Vec<f32> {
    (0..size)
        .map(|index| {
            let phase = std::f32::consts::TAU * index as f32 / (size - 1) as f32;
            0.5 * (1.0 - phase.cos())
        })
        .collect()
}

fn shifted_power_db(buffer: &[Complex32]) -> Vec<f32> {
    let len = buffer.len();
    (0..len)
        .map(|shifted_index| {
            let fft_index = (shifted_index + len / 2) % len;
            let normalized_power = buffer[fft_index].norm_sqr() / len as f32;
            10.0 * (normalized_power + 1.0e-12).log10()
        })
        .collect()
}

fn suppress_dc_bins(values: &[f32], radius_bins: usize) -> Vec<f32> {
    let mut suppressed = values.to_vec();
    let center = suppressed.len() / 2;
    let start = center.saturating_sub(radius_bins);
    let end = (center + radius_bins).min(suppressed.len().saturating_sub(1));

    for value in &mut suppressed[start..=end] {
        *value = f32::NEG_INFINITY;
    }

    suppressed
}

fn median(values: &[f32]) -> f32 {
    let mut sorted = values.to_vec();
    sorted.sort_by(f32::total_cmp);
    sorted[sorted.len() / 2]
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

fn estimate_modulation(region: &[f32], floor: f32) -> ModulationGuess {
    let mut peaks = 0;
    for window in region.windows(3) {
        if window[1] >= floor && window[1] > window[0] && window[1] > window[2] {
            peaks += 1;
        }
    }

    match peaks {
        0 | 1 => ModulationGuess::Ook,
        2..=4 => ModulationGuess::Fsk,
        _ => ModulationGuess::Unknown,
    }
}

fn unix_timestamp() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs_f64())
        .unwrap_or_default()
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
    fn median_uses_middle_value() {
        assert_eq!(median(&[-3.0, -1.0, -2.0]), -2.0);
    }

    #[test]
    fn suppresses_dc_window_around_center_bin() {
        let values = vec![1.0, 2.0, 3.0, 4.0, 5.0];
        let suppressed = suppress_dc_bins(&values, 1);

        assert_eq!(suppressed[0], 1.0);
        assert_eq!(suppressed[1], f32::NEG_INFINITY);
        assert_eq!(suppressed[2], f32::NEG_INFINITY);
        assert_eq!(suppressed[3], f32::NEG_INFINITY);
        assert_eq!(suppressed[4], 5.0);
    }
}

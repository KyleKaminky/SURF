//! Bounded, fixed-tuning spectral co-occurrence evidence; never emits IQ.
use rustfft::{num_complex::Complex32, Fft, FftPlanner};
use serde::Serialize;
use std::sync::Arc;

const MAX_FRAMES: usize = 600_000;
const MAX_COMPONENTS: usize = 5;
const TIME_BINS: usize = 64;
const THRESHOLD_DB: f32 = 18.0;
const MIN_HIT_FRAMES: u64 = 5;
const GROUP_RADIUS_BINS: usize = 4;
const MAX_REPORT_BYTES: usize = 15_500;

#[derive(Debug, Clone, Serialize)]
pub struct WideComponent {
    pub frequency_hz: u64,
    pub peak_power_dbfs: f32,
    pub frame_hits: u64,
    pub detected_time_ms: f64,
    pub first_seen: f64,
    pub last_seen: f64,
    pub activity_bins: Vec<u32>,
}

#[derive(Debug, Clone, Serialize)]
pub struct ComponentPair {
    pub first_frequency_hz: u64,
    pub second_frequency_hz: u64,
    pub coincident_frames: u64,
    pub overlap_of_less_frequent: f64,
}

#[derive(Debug, Clone, Serialize)]
pub struct WideEpisodeWindow {
    pub activity_bin_start: usize,
    pub activity_bin_end: usize,
    pub minimum_frames_per_bin: u32,
    pub first_seen: f64,
    pub last_seen: f64,
    pub detected_time_ms: f64,
    pub peak_power_dbfs: f32,
    pub component_frame_hits: Vec<u32>,
    pub pair_coincident_frames: Vec<u32>,
}

#[derive(Debug, Serialize)]
pub struct WideInspectionReport {
    pub schema_version: &'static str,
    pub method: &'static str,
    pub frequency_hz: u64,
    pub tuner_frequency_hz: u64,
    pub span_hz: u32,
    pub fft_bin_width_hz: f64,
    pub detection_threshold_db: f32,
    pub mean_noise_floor_dbfs: f64,
    pub started_at: f64,
    pub ended_at: f64,
    pub processed_frames: u64,
    pub valid_frames: u64,
    pub sample_gaps: u64,
    pub invalid_frames: u64,
    pub clipped_samples: u64,
    pub truncated: bool,
    pub valid: bool,
    pub classification: &'static str,
    pub components: Vec<WideComponent>,
    pub pairs: Vec<ComponentPair>,
    pub activity_bins: Vec<u32>,
    pub episode_windows: Vec<WideEpisodeWindow>,
    pub omitted_episode_windows: u32,
}

#[derive(Clone, Copy)]
struct FrameMask {
    first_sample: u64,
    bits: [u64; 2],
}

impl FrameMask {
    fn set(&mut self, index: usize) {
        self.bits[index / 64] |= 1 << (index % 64);
    }

    fn contains_near(&self, center: usize, width: usize) -> bool {
        let start = center.saturating_sub(GROUP_RADIUS_BINS);
        let end = (center + GROUP_RADIUS_BINS).min(width - 1);
        (start..=end).any(|index| self.bits[index / 64] & (1 << (index % 64)) != 0)
    }
}

pub struct WideSpectralInspector {
    sample_rate_hz: u32,
    tuner_hz: u64,
    frequency_hz: u64,
    span_hz: u32,
    fft_size: usize,
    first_bin: usize,
    width: usize,
    fft: Arc<dyn Fft<f32>>,
    window: Vec<f32>,
    normalization: f32,
    buffer: Vec<Complex32>,
    scratch: Vec<Complex32>,
    powers: Vec<f32>,
    noise: Vec<f32>,
    hits: Vec<u64>,
    peaks: Vec<f32>,
    noise_sum_dbfs: f64,
    frames: Vec<FrameMask>,
    frame_peaks: Vec<f32>,
    processed_frames: u64,
    invalid_frames: u64,
    clipped_samples: u64,
    sample_gaps: u64,
    expected_sample: Option<u64>,
    truncated: bool,
}

impl WideSpectralInspector {
    pub fn new(rate: u32, tuner: u64, frequency: u64, span: u32, fft_size: usize) -> Self {
        assert_eq!(rate, 8_000_000);
        assert!(matches!(fft_size, 2048 | 4096));
        assert!((100_000..=200_000).contains(&span));
        let bin_width = rate as f64 / fft_size as f64;
        let offset = frequency as f64 - tuner as f64;
        let first_bin =
            ((offset - span as f64 / 2.0) / bin_width + fft_size as f64 / 2.0).ceil() as usize;
        let last_bin =
            ((offset + span as f64 / 2.0) / bin_width + fft_size as f64 / 2.0).floor() as usize;
        assert!(first_bin > 0 && last_bin < fft_size && last_bin - first_bin < 128);
        let width = last_bin - first_bin + 1;
        let mut planner = FftPlanner::new();
        let fft = planner.plan_fft_forward(fft_size);
        let window: Vec<f32> = (0..fft_size)
            .map(|index| {
                0.5 * (1.0 - (std::f32::consts::TAU * index as f32 / fft_size as f32).cos())
            })
            .collect();
        let normalization = window.iter().sum::<f32>().powi(2);
        let scratch = vec![Complex32::default(); fft.get_inplace_scratch_len()];
        Self {
            sample_rate_hz: rate,
            tuner_hz: tuner,
            frequency_hz: frequency,
            span_hz: span,
            fft_size,
            first_bin,
            width,
            fft,
            window,
            normalization,
            buffer: vec![Complex32::default(); fft_size],
            scratch,
            powers: vec![0.0; width],
            noise: vec![0.0; width],
            hits: vec![0; width],
            peaks: vec![f32::NEG_INFINITY; width],
            noise_sum_dbfs: 0.0,
            frames: Vec::new(),
            frame_peaks: Vec::new(),
            processed_frames: 0,
            invalid_frames: 0,
            clipped_samples: 0,
            sample_gaps: 0,
            expected_sample: None,
            truncated: false,
        }
    }

    pub fn push(&mut self, samples: &[Complex32], first_sample: u64) {
        assert_eq!(samples.len(), self.fft_size);
        self.processed_frames += 1;
        if self
            .expected_sample
            .is_some_and(|expected| expected != first_sample)
        {
            self.sample_gaps += 1;
        }
        self.expected_sample = Some(first_sample + self.fft_size as u64);
        if self.frames.len() >= MAX_FRAMES {
            self.truncated = true;
            return;
        }
        if samples
            .iter()
            .any(|sample| !sample.re.is_finite() || !sample.im.is_finite())
        {
            self.invalid_frames += 1;
            return;
        }
        self.clipped_samples += samples
            .iter()
            .filter(|sample| sample.re.abs() >= 0.99 || sample.im.abs() >= 0.99)
            .count() as u64;
        for ((out, sample), taper) in self.buffer.iter_mut().zip(samples).zip(&self.window) {
            *out = *sample * *taper;
        }
        self.fft
            .process_with_scratch(&mut self.buffer, &mut self.scratch);
        for (local, power) in self.powers.iter_mut().enumerate() {
            let shifted = self.first_bin + local;
            let fft_index = (shifted + self.fft_size / 2) % self.fft_size;
            *power = 10.0
                * (self.buffer[fft_index].norm_sqr() / self.normalization)
                    .max(1e-20)
                    .log10();
        }
        self.noise.copy_from_slice(&self.powers);
        let middle = self.width / 2;
        let (_, median, _) = self.noise.select_nth_unstable_by(middle, f32::total_cmp);
        self.noise_sum_dbfs += *median as f64;
        let strongest = self
            .powers
            .iter()
            .copied()
            .fold(f32::NEG_INFINITY, f32::max);
        let threshold = (*median + THRESHOLD_DB).max(strongest - 60.0);
        let mut mask = FrameMask {
            first_sample,
            bits: [0; 2],
        };
        let mut index = 0;
        while index < self.width {
            if self.powers[index] < threshold {
                index += 1;
                continue;
            }
            let mut peak = index;
            while index + 1 < self.width && self.powers[index + 1] >= threshold {
                index += 1;
                if self.powers[index] > self.powers[peak] {
                    peak = index;
                }
            }
            self.hits[peak] += 1;
            self.peaks[peak] = self.peaks[peak].max(self.powers[peak]);
            mask.set(peak);
            index += 1;
        }
        self.frames.push(mask);
        self.frame_peaks.push(strongest);
    }

    fn time_bin(&self, first_sample: u64, duration: f64) -> usize {
        (((first_sample as f64 / self.sample_rate_hz as f64 / duration.max(f64::MIN_POSITIVE))
            * TIME_BINS as f64) as usize)
            .min(TIME_BINS - 1)
    }

    fn episode_windows(
        &self,
        selected: &[usize],
        activity_bins: &[u32],
        duration: f64,
        started_at: f64,
        frame_seconds: f64,
    ) -> Vec<WideEpisodeWindow> {
        let threshold = activity_bins
            .iter()
            .copied()
            .max()
            .unwrap_or(0)
            .div_ceil(10)
            .max(5);
        let mut windows = Vec::new();
        let mut start = None;
        for (index, &count) in activity_bins.iter().chain(std::iter::once(&0)).enumerate() {
            if count >= threshold && start.is_none() {
                start = Some(index);
            } else if count < threshold {
                if let Some(first) = start.take() {
                    windows.push((first, index));
                }
            }
        }
        let mut window_for_bin = [None; TIME_BINS];
        for (index, &(first, last)) in windows.iter().enumerate() {
            for bin in &mut window_for_bin[first..last] {
                *bin = Some(index);
            }
        }
        let pair_count = selected.len() * selected.len().saturating_sub(1) / 2;
        let mut episodes: Vec<WideEpisodeWindow> = windows
            .into_iter()
            .map(|(first, last)| WideEpisodeWindow {
                activity_bin_start: first,
                activity_bin_end: last,
                minimum_frames_per_bin: threshold,
                first_seen: 0.0,
                last_seen: 0.0,
                detected_time_ms: 0.0,
                peak_power_dbfs: f32::NEG_INFINITY,
                component_frame_hits: vec![0; selected.len()],
                pair_coincident_frames: vec![0; pair_count],
            })
            .collect();
        for (frame, &peak) in self.frames.iter().zip(&self.frame_peaks) {
            let Some(index) = window_for_bin[self.time_bin(frame.first_sample, duration)] else {
                continue;
            };
            let active: Vec<bool> = selected
                .iter()
                .map(|&bin| frame.contains_near(bin, self.width))
                .collect();
            if !active.iter().any(|&is_active| is_active) {
                continue;
            }
            let episode = &mut episodes[index];
            if episode.detected_time_ms == 0.0 {
                episode.first_seen =
                    started_at + frame.first_sample as f64 / self.sample_rate_hz as f64;
            }
            episode.last_seen = started_at
                + (frame.first_sample + self.fft_size as u64) as f64 / self.sample_rate_hz as f64;
            episode.detected_time_ms += frame_seconds * 1000.0;
            episode.peak_power_dbfs = episode.peak_power_dbfs.max(peak);
            let mut pair_index = 0;
            for first in 0..active.len() {
                if active[first] {
                    episode.component_frame_hits[first] += 1;
                }
                for second in first + 1..active.len() {
                    if active[first] && active[second] {
                        episode.pair_coincident_frames[pair_index] += 1;
                    }
                    pair_index += 1;
                }
            }
        }
        episodes
    }

    fn frequency_for(&self, local_bin: usize) -> u64 {
        let offset = (self.first_bin + local_bin) as isize - (self.fft_size / 2) as isize;
        (self.tuner_hz as f64 + offset as f64 * self.sample_rate_hz as f64 / self.fft_size as f64)
            .round() as u64
    }

    pub fn finish(self, started_at: f64, receiver_healthy: bool) -> WideInspectionReport {
        let mut selected = Vec::new();
        let mut ranked: Vec<usize> = (0..self.width)
            .filter(|&index| self.hits[index] >= MIN_HIT_FRAMES)
            .collect();
        ranked.sort_by(|&left, &right| {
            self.hits[right]
                .cmp(&self.hits[left])
                .then_with(|| self.peaks[right].total_cmp(&self.peaks[left]))
        });
        for index in ranked {
            if selected.len() == MAX_COMPONENTS {
                break;
            }
            if selected
                .iter()
                .all(|&chosen: &usize| chosen.abs_diff(index) > 2 * GROUP_RADIUS_BINS)
            {
                selected.push(index);
            }
        }
        selected.sort_unstable();
        let frame_seconds = self.fft_size as f64 / self.sample_rate_hz as f64;
        let end_sample = self.expected_sample.unwrap_or(0);
        let duration = end_sample as f64 / self.sample_rate_hz as f64;
        let mut components = Vec::new();
        let mut frame_hits = vec![0_u64; selected.len()];
        let mut overlap = vec![vec![0_u64; selected.len()]; selected.len()];
        let mut activity_bins = vec![0_u32; TIME_BINS];
        let mut component_activity_bins = vec![vec![0_u32; TIME_BINS]; selected.len()];
        let mut first = vec![None; selected.len()];
        let mut last = vec![0_u64; selected.len()];
        for frame in &self.frames {
            let active: Vec<bool> = selected
                .iter()
                .map(|&index| frame.contains_near(index, self.width))
                .collect();
            let time_bin = self.time_bin(frame.first_sample, duration);
            if active.iter().any(|&value| value) {
                activity_bins[time_bin] += 1;
            }
            for (index, &is_active) in active.iter().enumerate() {
                if !is_active {
                    continue;
                }
                frame_hits[index] += 1;
                component_activity_bins[index][time_bin] += 1;
                first[index].get_or_insert(frame.first_sample);
                last[index] = frame.first_sample;
                for other in index + 1..active.len() {
                    if active[other] {
                        overlap[index][other] += 1;
                    }
                }
            }
        }
        for (index, &bin) in selected.iter().enumerate() {
            let start = bin.saturating_sub(GROUP_RADIUS_BINS);
            let end = (bin + GROUP_RADIUS_BINS).min(self.width - 1);
            let peak = self.peaks[start..=end]
                .iter()
                .copied()
                .fold(f32::NEG_INFINITY, f32::max);
            components.push(WideComponent {
                frequency_hz: self.frequency_for(bin),
                peak_power_dbfs: peak,
                frame_hits: frame_hits[index],
                detected_time_ms: frame_hits[index] as f64 * frame_seconds * 1000.0,
                first_seen: started_at
                    + first[index].unwrap_or_default() as f64 / self.sample_rate_hz as f64,
                last_seen: started_at
                    + last[index] as f64 / self.sample_rate_hz as f64
                    + frame_seconds,
                activity_bins: component_activity_bins[index].clone(),
            });
        }
        let mut pairs = Vec::new();
        for first in 0..components.len() {
            for second in first + 1..components.len() {
                pairs.push(ComponentPair {
                    first_frequency_hz: components[first].frequency_hz,
                    second_frequency_hz: components[second].frequency_hz,
                    coincident_frames: overlap[first][second],
                    overlap_of_less_frequent: overlap[first][second] as f64
                        / frame_hits[first].min(frame_hits[second]).max(1) as f64,
                });
            }
        }
        let episode_windows = self.episode_windows(
            &selected,
            &activity_bins,
            duration,
            started_at,
            frame_seconds,
        );
        let mut report = WideInspectionReport {
            schema_version: "surf.wide_inspection.v3",
            method: "bounded_spectral_cooccurrence_v1",
            frequency_hz: self.frequency_hz,
            tuner_frequency_hz: self.tuner_hz,
            span_hz: self.span_hz,
            fft_bin_width_hz: self.sample_rate_hz as f64 / self.fft_size as f64,
            detection_threshold_db: THRESHOLD_DB,
            mean_noise_floor_dbfs: if self.frames.is_empty() {
                -200.0
            } else {
                self.noise_sum_dbfs / self.frames.len() as f64
            },
            started_at,
            ended_at: started_at + duration,
            processed_frames: self.processed_frames,
            valid_frames: self.frames.len() as u64,
            sample_gaps: self.sample_gaps,
            invalid_frames: self.invalid_frames,
            clipped_samples: self.clipped_samples,
            truncated: self.truncated,
            valid: receiver_healthy
                && !self.truncated
                && self.sample_gaps == 0
                && self.invalid_frames == 0
                && self.clipped_samples as f64
                    <= self.processed_frames as f64 * self.fft_size as f64 * 0.001
                && !self.frames.is_empty(),
            classification: "NOT_ATTEMPTED",
            components,
            pairs,
            activity_bins,
            episode_windows,
            omitted_episode_windows: 0,
        };
        while serde_json::to_vec(&report).expect("finite report").len() > MAX_REPORT_BYTES
            && !report.episode_windows.is_empty()
        {
            report.episode_windows.pop();
            report.omitted_episode_windows += 1;
        }
        report
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture_frames(together: bool, tuning_offset_hz: i64) -> WideInspectionReport {
        let rate = 8_000_000;
        let fft_size = 4096;
        let target = 445_515_000;
        let tuner = (target as i64 + tuning_offset_hz) as u64;
        let base = -tuning_offset_hz as f32;
        let mut inspector = WideSpectralInspector::new(rate, tuner, target, 200_000, fft_size);
        for frame in 0..80 {
            let mut samples = vec![Complex32::default(); fft_size];
            for (index, sample) in samples.iter_mut().enumerate() {
                let t = (frame * fft_size + index) as f32 / rate as f32;
                let center = if frame < 40 || together { 0.35 } else { 0.0 };
                let sides = if (frame < 40 && together) || (frame >= 40 && !together) {
                    0.12
                } else {
                    0.0
                };
                *sample = Complex32::from_polar(center, std::f32::consts::TAU * base * t)
                    + Complex32::from_polar(sides, std::f32::consts::TAU * (base - 39_062.5) * t)
                    + Complex32::from_polar(sides, std::f32::consts::TAU * (base + 39_062.5) * t);
            }
            inspector.push(&samples, (frame * fft_size) as u64);
        }
        inspector.finish(1000.0, true)
    }

    #[test]
    fn groups_three_simultaneous_spectral_lines_without_claiming_modulation() {
        let report = fixture_frames(true, 500_000);
        assert!(report.valid);
        assert_eq!(report.schema_version, "surf.wide_inspection.v3");
        assert_eq!(report.classification, "NOT_ATTEMPTED");
        assert!(report.components.len() >= 3);
        let center = report
            .components
            .iter()
            .find(|component| component.frequency_hz.abs_diff(445_515_000) < 4_000)
            .unwrap();
        assert!(center.frame_hits > 60);
        assert!(report.pairs.iter().any(|pair| pair.coincident_frames >= 35));
    }

    #[test]
    fn separated_lines_do_not_count_as_coincident() {
        let report = fixture_frames(false, 500_000);
        assert!(report.valid);
        assert!(report.components.len() >= 3);
        assert!(report.pairs.iter().any(|pair| pair.coincident_frames == 0));
        let center = report
            .components
            .iter()
            .find(|component| component.frequency_hz.abs_diff(445_515_000) < 4_000)
            .unwrap();
        assert!(center.activity_bins[..32].iter().sum::<u32>() > 0);
        assert_eq!(center.activity_bins[32..].iter().sum::<u32>(), 0);
        let lower = &report.components[0];
        assert_eq!(lower.activity_bins[..32].iter().sum::<u32>(), 0);
        assert!(lower.activity_bins[32..].iter().sum::<u32>() > 0);
        assert_eq!(
            lower.activity_bins.iter().sum::<u32>() as u64,
            lower.frame_hits
        );
    }

    #[test]
    fn absolute_synthetic_frequencies_survive_opposite_tuning_offsets() {
        let first = fixture_frames(true, 500_000);
        let second = fixture_frames(true, -500_000);
        assert_eq!(first.tuner_frequency_hz, 446_015_000);
        assert_eq!(second.tuner_frequency_hz, 445_015_000);
        for (left, right) in first.components.iter().zip(&second.components) {
            assert!(left.frequency_hz.abs_diff(right.frequency_hz) <= 2_000);
        }
    }

    #[test]
    fn sample_gap_invalidates_report() {
        let mut inspector =
            WideSpectralInspector::new(8_000_000, 446_000_000, 445_500_000, 200_000, 4096);
        inspector.push(&vec![Complex32::default(); 4096], 0);
        inspector.push(&vec![Complex32::default(); 4096], 8192);
        let report = inspector.finish(1000.0, true);
        assert_eq!(report.sample_gaps, 1);
        assert!(!report.valid);
    }

    #[test]
    fn separates_bursts_with_episode_power_timing_and_overlap() {
        let rate = 8_000_000;
        let fft_size = 4096;
        let target = 445_515_000;
        let mut inspector =
            WideSpectralInspector::new(rate, target + 500_000, target, 200_000, fft_size);
        for frame in 0..2048 {
            let mut samples = vec![Complex32::default(); fft_size];
            for (index, sample) in samples.iter_mut().enumerate() {
                let t = (frame * fft_size + index) as f64 / rate as f64;
                let center = if (256..768).contains(&frame) {
                    0.2
                } else if (1280..1792).contains(&frame) {
                    0.4
                } else {
                    0.0
                };
                let side = if (256..768).contains(&frame) {
                    0.08
                } else {
                    0.0
                };
                let tone = |amplitude: f32, frequency_hz: f64| {
                    let (sin, cos) = (std::f64::consts::TAU * frequency_hz * t).sin_cos();
                    Complex32::new(amplitude * cos as f32, amplitude * sin as f32)
                };
                *sample = tone(center, -500_000.0)
                    + tone(side, -500_000.0 - 39_062.5)
                    + tone(side, -500_000.0 + 39_062.5);
            }
            inspector.push(&samples, (frame * fft_size) as u64);
        }
        let report = inspector.finish(1000.0, true);
        assert!(report.valid);
        assert_eq!(report.episode_windows.len(), 2);
        assert_eq!(report.omitted_episode_windows, 0);
        let first = &report.episode_windows[0];
        let second = &report.episode_windows[1];
        assert!((first.first_seen - 1000.131072).abs() < 0.001);
        assert!((second.first_seen - 1000.65536).abs() < 0.001);
        assert!((first.detected_time_ms - 262.144).abs() < 1.0);
        assert!((second.detected_time_ms - 262.144).abs() < 1.0);
        assert!(second.peak_power_dbfs > first.peak_power_dbfs + 4.0);
        assert!(first.pair_coincident_frames.iter().any(|&count| count > 0));
        assert!(second
            .pair_coincident_frames
            .iter()
            .all(|&count| count == 0));
        assert!(serde_json::to_vec(&report).unwrap().len() < MAX_REPORT_BYTES);
    }

    #[test]
    fn full_duration_metadata_stays_bounded() {
        let mut inspector =
            WideSpectralInspector::new(8_000_000, 446_015_000, 445_515_000, 200_000, 4096);
        let bin = inspector.width / 2;
        let frame_count = 585_000_u64;
        inspector.hits[bin] = frame_count;
        inspector.peaks[bin] = -30.0;
        inspector.processed_frames = frame_count;
        inspector.expected_sample = Some(frame_count * 4096);
        for frame in 0..frame_count {
            let mut mask = FrameMask {
                first_sample: frame * 4096,
                bits: [0; 2],
            };
            mask.set(bin);
            inspector.frames.push(mask);
            inspector.frame_peaks.push(-30.0);
        }
        let report = inspector.finish(1000.0, true);
        assert!(report.valid);
        assert_eq!(report.episode_windows.len(), 1);
        assert_eq!(report.episode_windows[0].component_frame_hits, [585_000]);
        assert_eq!(report.episode_windows[0].peak_power_dbfs, -30.0);
        assert!(serde_json::to_vec(&report).unwrap().len() < MAX_REPORT_BYTES);
    }
}

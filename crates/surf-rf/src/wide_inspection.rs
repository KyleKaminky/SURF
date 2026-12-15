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
// One printable symbol per FFT bin. Index i represents -120 + 2*i dBFS.
const POWER_LEVELS: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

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
    #[serde(skip_serializing_if = "Option::is_none")]
    pub waterfall: Option<Waterfall>,
}

#[derive(Debug, Serialize)]
pub struct Waterfall {
    pub first_bin_hz: f64,
    pub bin_count: usize,
    pub row_seconds: f64,
    pub frames_per_row: Vec<u32>,
    pub peak_dbfs: Vec<String>,
}

#[derive(Clone, Copy)]
struct PowerRow {
    frames: u32,
    peaks: [f32; 128],
}

impl PowerRow {
    const EMPTY: Self = Self {
        frames: 0,
        peaks: [f32::NEG_INFINITY; 128],
    };

    fn include(&mut self, frames: u32, powers: &[f32]) {
        self.frames += frames;
        for (peak, &power) in self.peaks.iter_mut().zip(powers) {
            *peak = peak.max(power);
        }
    }

    fn encode(&self, bin_count: usize) -> String {
        if self.frames == 0 {
            return String::new();
        }
        self.peaks[..bin_count]
            .iter()
            .map(|power| {
                let level = ((power.clamp(-120.0, 6.0) + 120.0) * 0.5).round();
                POWER_LEVELS[level as usize] as char
            })
            .collect()
    }
}

/// One independent 131.072 ms peak accumulator. It shares the same FFT
/// and encoding as the archive, but never coarsens as the capture grows.
pub struct LiveWaterfall {
    index: u64,
    row: PowerRow,
}

impl Default for LiveWaterfall {
    fn default() -> Self {
        Self {
            index: 0,
            row: PowerRow::EMPTY,
        }
    }
}

#[derive(Serialize)]
pub struct LiveRow {
    index: u64,
    first_bin_hz: f64,
    frames: u32,
    peak_dbfs: String,
    sample_gaps: u64,
    clipped_samples: u64,
}

// Sample-position buckets preserve gaps. Merge adjacent rows in place as the
// stream grows, so a short or cancelled capture still uses the available rows.
struct PowerGrid {
    samples_per_row: u64,
    rows: Vec<PowerRow>,
}

impl PowerGrid {
    fn row(&mut self, first_sample: u64) -> &mut PowerRow {
        while first_sample / self.samples_per_row >= TIME_BINS as u64 {
            self.merge_pairs();
        }
        &mut self.rows[(first_sample / self.samples_per_row) as usize]
    }

    fn merge_pairs(&mut self) {
        for index in 0..TIME_BINS / 2 {
            let mut left = self.rows[2 * index];
            let right = &self.rows[2 * index + 1];
            left.include(right.frames, &right.peaks);
            self.rows[index] = left;
        }
        self.rows[TIME_BINS / 2..].fill(PowerRow::EMPTY);
        self.samples_per_row *= 2;
    }

    fn finish(
        &self,
        end_sample: u64,
        fft_size: usize,
        rate: u32,
        first_bin_hz: f64,
        bin_count: usize,
    ) -> Waterfall {
        let row_count = end_sample
            .checked_sub(fft_size as u64)
            .map_or(0, |last| 1 + (last / self.samples_per_row) as usize);
        let rows = &self.rows[..row_count];
        let peak_dbfs = rows.iter().map(|row| row.encode(bin_count)).collect();
        Waterfall {
            first_bin_hz,
            bin_count,
            row_seconds: self.samples_per_row as f64 / rate as f64,
            frames_per_row: rows.iter().map(|row| row.frames).collect(),
            peak_dbfs,
        }
    }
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
    waterfall: Option<PowerGrid>,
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
            waterfall: None,
            processed_frames: 0,
            invalid_frames: 0,
            clipped_samples: 0,
            sample_gaps: 0,
            expected_sample: None,
            truncated: false,
        }
    }

    /// Standalone inspections start at sample 0. Sweep holds start mid-dwell
    /// and use only the cheaper co-occurrence aggregates.
    pub fn with_waterfall(mut self) -> Self {
        self.expected_sample = Some(0);
        self.waterfall = Some(PowerGrid {
            samples_per_row: self.fft_size as u64,
            rows: vec![PowerRow::EMPTY; TIME_BINS],
        });
        self
    }

    /// The first frame of the next sample-time bucket seals the previous
    /// one. Index jumps are gaps. Only the final v4 report includes the tail.
    pub fn push_live(
        &mut self,
        samples: &[Complex32],
        first_sample: u64,
        live: &mut LiveWaterfall,
    ) -> Option<LiveRow> {
        let index = first_sample / (256 * self.fft_size as u64);
        let frames = self.frames.len();
        self.push(samples, first_sample);
        let sealed = (index != live.index && live.row.frames > 0).then(|| LiveRow {
            index: live.index,
            first_bin_hz: self.bin_center(0),
            frames: live.row.frames,
            peak_dbfs: live.row.encode(self.width),
            sample_gaps: self.sample_gaps,
            clipped_samples: self.clipped_samples,
        });
        if index != live.index {
            live.row = PowerRow::EMPTY;
            live.index = index;
        }
        if self.frames.len() > frames {
            live.row.include(1, &self.powers);
        }
        sealed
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
        // Advance even for an invalid frame, without recording fabricated power.
        let row = self.waterfall.as_mut().map(|grid| grid.row(first_sample));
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
        if let Some(row) = row {
            row.include(1, &self.powers);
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

    fn bin_center(&self, local_bin: usize) -> f64 {
        let offset = (self.first_bin + local_bin) as isize - (self.fft_size / 2) as isize;
        self.tuner_hz as f64 + offset as f64 * self.sample_rate_hz as f64 / self.fft_size as f64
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
                frequency_hz: self.bin_center(bin).round() as u64,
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
        let first_bin_hz = self.bin_center(0);
        let mut grid = self.waterfall;
        let waterfall = |grid: &PowerGrid| {
            grid.finish(
                end_sample,
                self.fft_size,
                self.sample_rate_hz,
                first_bin_hz,
                self.width,
            )
        };
        let mut report = WideInspectionReport {
            schema_version: if grid.is_some() {
                "surf.wide_inspection.v4"
            } else {
                "surf.wide_inspection.v3"
            },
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
            waterfall: grid.as_ref().map(waterfall),
        };
        while serde_json::to_vec(&report).expect("finite report").len() > MAX_REPORT_BYTES {
            // On a busy channel trade some time resolution for episode details
            // before dropping any windows. Keep at least 16 complete rows.
            if let Some(grid) = grid
                .as_mut()
                .filter(|g| end_sample >= 32 * g.samples_per_row)
            {
                grid.merge_pairs();
                report.waterfall = Some(waterfall(grid));
            } else if report.episode_windows.pop().is_some() {
                report.omitted_episode_windows += 1;
            } else {
                break;
            }
        }
        report
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preview_indexes_gaps_and_never_changes_the_final_grid() {
        let mut inspector =
            WideSpectralInspector::new(8_000_000, 446_015_000, 445_515_000, 100_000, 4096)
                .with_waterfall();
        let mut live = LiveWaterfall::default();
        let mut samples = [Complex32::default(); 4096];
        assert!(inspector.push_live(&samples, 0, &mut live).is_none());
        samples[8].re = f32::NAN;
        assert!(inspector.push_live(&samples, 4096, &mut live).is_none());
        samples[8].re = 0.0;
        let sealed = inspector
            .push_live(&samples, 2 * 256 * 4096, &mut live)
            .unwrap();
        assert_eq!((sealed.index, sealed.frames, sealed.sample_gaps), (0, 1, 1));
        assert_eq!(sealed.peak_dbfs, "A".repeat(51));
        let next = inspector
            .push_live(&samples, 3 * 256 * 4096, &mut live)
            .unwrap();
        assert_eq!((next.index, next.frames), (2, 1));
        let result = inspector.finish(1.0, true);
        assert!(!result.valid);
        assert_eq!(result.invalid_frames, 1);
        assert_eq!(
            result.waterfall.unwrap().frames_per_row.iter().sum::<u32>(),
            3
        );
    }

    fn fixture_frames(together: bool, tuning_offset_hz: i64) -> WideInspectionReport {
        let rate = 8_000_000;
        let fft_size = 4096;
        let target = 445_515_000;
        let tuner = (target as i64 + tuning_offset_hz) as u64;
        let base = -tuning_offset_hz as f32;
        let mut inspector =
            WideSpectralInspector::new(rate, tuner, target, 200_000, fft_size).with_waterfall();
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
        assert_eq!(report.schema_version, "surf.wide_inspection.v4");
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
        let left = first.waterfall.unwrap();
        let right = second.waterfall.unwrap();
        assert_eq!(left.first_bin_hz, right.first_bin_hz);
        assert_eq!(
            left.first_bin_hz + 51.0 * first.fft_bin_width_hz,
            445_515_000.0
        );
        assert_eq!(left.bin_count, 103);
        assert_eq!(left.frames_per_row, [2; 40]);
        assert_eq!(left.row_seconds, 0.001024);
        for grid in [left, right] {
            // Center tone (-9.1 dBFS) throughout, side tones (-18.4 dBFS)
            // only in the first half. Every row retains subthreshold bins too.
            for (i, row) in grid.peak_dbfs.iter().enumerate() {
                assert_eq!(row.len(), 103);
                assert_eq!(row.as_bytes()[51], POWER_LEVELS[55]);
                for bin in [31, 71] {
                    if i < 20 {
                        assert_eq!(row.as_bytes()[bin], POWER_LEVELS[51]);
                    } else {
                        assert_ne!(row.as_bytes()[bin], POWER_LEVELS[51]);
                    }
                }
            }
        }
    }

    #[test]
    fn sample_gap_invalidates_report() {
        let mut inspector =
            WideSpectralInspector::new(8_000_000, 446_000_000, 445_500_000, 200_000, 4096)
                .with_waterfall();
        inspector.push(&vec![Complex32::default(); 4096], 0);
        inspector.push(&vec![Complex32::default(); 4096], 8192);
        inspector.push(&vec![Complex32::new(f32::NAN, 0.0); 4096], 12288);
        let report = inspector.finish(1000.0, true);
        assert_eq!(report.sample_gaps, 1);
        assert_eq!(report.invalid_frames, 1);
        assert!(!report.valid);
        let grid = report.waterfall.unwrap();
        assert_eq!(grid.frames_per_row, [1, 0, 1, 0]);
        assert_eq!(grid.peak_dbfs[0], "A".repeat(103));
        assert!(grid.peak_dbfs[1].is_empty());
        assert_eq!(grid.peak_dbfs[2], "A".repeat(103));
        assert!(grid.peak_dbfs[3].is_empty());
    }

    #[test]
    fn empty_and_interrupted_waterfalls_keep_sample_positions() {
        let inspector = || {
            WideSpectralInspector::new(8_000_000, 446_000_000, 445_500_000, 100_000, 4096)
                .with_waterfall()
        };
        let empty = inspector().finish(1000.0, false);
        assert!(!empty.valid);
        assert!(empty.waterfall.unwrap().peak_dbfs.is_empty());
        let mut interrupted = inspector();
        let samples = vec![Complex32::default(); 4096];
        for frame in [2, 3, 4, 128] {
            interrupted.push(&samples, frame * 4096);
        }
        let report = interrupted.finish(1000.0, true);
        assert_eq!(report.sample_gaps, 2);
        assert!(!report.valid);
        let grid = report.waterfall.unwrap();
        assert_eq!(grid.bin_count, 51);
        assert_eq!(grid.row_seconds, 0.002048);
        assert_eq!(grid.frames_per_row.len(), 33);
        assert_eq!(grid.frames_per_row[..2], [2, 1]);
        assert_eq!(grid.frames_per_row[32], 1);
        assert!(grid.peak_dbfs[2..32].iter().all(String::is_empty));
    }

    #[test]
    fn separates_bursts_with_episode_power_timing_and_overlap() {
        let rate = 8_000_000;
        let fft_size = 4096;
        let target = 445_515_000;
        let mut inspector =
            WideSpectralInspector::new(rate, target + 500_000, target, 200_000, fft_size)
                .with_waterfall();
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
        let grid = report.waterfall.as_ref().unwrap();
        assert_eq!(grid.frames_per_row, [32; 64]);
        assert_eq!(grid.peak_dbfs[8].as_bytes()[51], POWER_LEVELS[53]);
        assert_eq!(grid.peak_dbfs[40].as_bytes()[51], POWER_LEVELS[56]);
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
    fn busy_waterfall_shares_line_budget_with_episode_windows() {
        let mut inspector =
            WideSpectralInspector::new(8_000_000, 446_015_000, 445_515_000, 200_000, 4096)
                .with_waterfall();
        let bins = [11, 31, 51, 71, 91];
        let frames = 65_536;
        inspector.processed_frames = frames;
        inspector.expected_sample = Some(frames * 4096);
        for bin in bins {
            inspector.hits[bin] = frames / 2;
            inspector.peaks[bin] = -18.5;
        }
        for frame in 0..frames {
            let mut mask = FrameMask {
                first_sample: frame * 4096,
                bits: [0; 2],
            };
            let mut powers = [-70.0; 103];
            if frame / 1024 % 2 == 0 {
                for bin in bins {
                    mask.set(bin);
                    powers[bin] = -18.5;
                }
            }
            inspector.frames.push(mask);
            inspector.frame_peaks.push(powers[51]);
            inspector
                .waterfall
                .as_mut()
                .unwrap()
                .row(frame * 4096)
                .include(1, &powers);
        }
        let report = inspector.finish(1_797_000_000.123456, true);
        let grid = report.waterfall.as_ref().unwrap();
        assert!((16..64).contains(&grid.frames_per_row.len()));
        assert_eq!(grid.frames_per_row.iter().sum::<u32>() as u64, frames);
        assert_eq!(report.components.len(), 5);
        assert_eq!(report.pairs.len(), 10);
        assert_eq!(
            report.episode_windows.len() as u32 + report.omitted_episode_windows,
            32
        );
        let mut line = serde_json::to_value(&report).unwrap();
        line["capture_id"] = serde_json::json!("x".repeat(128));
        line["source"] = serde_json::json!("simulated");
        assert!(serde_json::to_vec(&line).unwrap().len() < 16_384);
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

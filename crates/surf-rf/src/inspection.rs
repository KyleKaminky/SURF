//! Bounded, single-channel diagnostics. Never serialize ordered complex samples.
use rustfft::num_complex::{Complex32, Complex64};
use rustfft::FftPlanner;
use serde::Serialize;
use std::f64::consts::{PI, TAU};

pub const WINDOW: usize = 32_768;
const MAX_EPISODE_WINDOWS: usize = 64;
const TAPS: usize = 257;
const GRID: usize = 32;
const HIST: usize = 32;
const TRACE: usize = 64;

#[derive(Debug, Clone, Serialize)]
pub struct InspectionReport {
    pub schema_version: &'static str,
    pub frequency_hz: u64,
    pub channel_bandwidth_hz: u32,
    pub analysis_sample_rate_hz: f64,
    pub window_start_seconds: f64,
    pub window_duration_ms: f64,
    pub window_samples: usize,
    pub windows_evaluated: u64,
    pub sample_gaps: u64,
    pub invalid_samples: u64,
    pub clipped_fraction: f64,
    pub channel_rms_dbfs: f64,
    pub carrier_offset_hz: f64,
    pub carrier_estimate_valid: bool,
    pub phase_reference_rad: f64,
    pub frequency_separation_hz: f64,
    pub amplitude_contrast: f64,
    pub envelope_binary_fraction: f64,
    pub envelope_transitions: usize,
    pub frequency_transitions: usize,
    pub on_frequency_std_hz: f64,
    pub frequency_cluster_error: f64,
    pub envelope_tone_fraction: f64,
    pub envelope_tone_rate_hz: f64,
    pub modulation_guess: &'static str,
    pub decision_reason: &'static str,
    pub method: &'static str,
    pub amplitude_scale: f64,
    pub iq_density_before: Vec<u32>,
    pub iq_density_after: Vec<u32>,
    pub iq_density_on: Vec<u32>,
    pub on_sample_count: usize,
    pub amplitude_histogram: Vec<u32>,
    pub frequency_histogram: Vec<u32>,
    pub amplitude_trace: Vec<f64>,
    pub amplitude_trace_low: Vec<f64>,
    pub amplitude_trace_high: Vec<f64>,
    pub frequency_trace_hz: Vec<f64>,
    pub frequency_trace_low_hz: Vec<f64>,
    pub frequency_trace_high_hz: Vec<f64>,
    pub frequency_trace_counts: Vec<u32>,
}

#[derive(Debug, Clone)]
pub struct WindowEvidence {
    pub start_seconds: f64,
    pub duration_ms: f64,
    pub channel_rms_dbfs: f64,
    pub amplitude_contrast: f64,
    pub frequency_separation_hz: f64,
    pub on_frequency_std_hz: f64,
    pub modulation_guess: &'static str,
    pub decision_reason: &'static str,
}

impl From<&InspectionReport> for WindowEvidence {
    fn from(report: &InspectionReport) -> Self {
        Self {
            start_seconds: report.window_start_seconds,
            duration_ms: report.window_duration_ms,
            channel_rms_dbfs: report.channel_rms_dbfs,
            amplitude_contrast: report.amplitude_contrast,
            frequency_separation_hz: report.frequency_separation_hz,
            on_frequency_std_hz: report.on_frequency_std_hz,
            modulation_guess: report.modulation_guess,
            decision_reason: report.decision_reason,
        }
    }
}

struct MovingAverage {
    ring: Vec<Complex64>,
    index: usize,
    sum: Complex64,
}

impl MovingAverage {
    fn new(size: usize) -> Self {
        Self {
            ring: vec![Complex64::default(); size],
            index: 0,
            sum: Complex64::default(),
        }
    }
    fn push(&mut self, x: Complex64) -> Complex64 {
        self.sum += x - self.ring[self.index];
        self.ring[self.index] = x;
        self.index = (self.index + 1) % self.ring.len();
        self.sum / self.ring.len() as f64
    }
    fn reset(&mut self) {
        self.ring.fill(Complex64::default());
        self.sum = Complex64::default();
        self.index = 0;
    }
}

pub struct SignalInspector {
    rate: f64,
    frequency: u64,
    bandwidth: u32,
    decimation: usize,
    oscillator: Complex64,
    step: Complex64,
    averages: [MovingAverage; 3],
    input_count: u64,
    stage_count: usize,
    fir: Vec<f32>,
    delay: Vec<Complex32>,
    delay_index: usize,
    window: Vec<Complex32>,
    window_start: f64,
    best: Option<InspectionReport>,
    best_power: f64,
    windows: u64,
    total_input: u64,
    clipped: u64,
    invalid: u64,
    gaps: u64,
    expected_sample: Option<u64>,
    collect_windows: bool,
    episode_windows: Vec<WindowEvidence>,
    windows_truncated: bool,
}

impl SignalInspector {
    pub fn new(rate: u32, center: u64, frequency: u64, bandwidth: u32) -> Self {
        assert!((2_000_000..=20_000_000).contains(&rate));
        assert!((10_000..=40_000).contains(&bandwidth));
        let decimation = (rate / 250_000) as usize;
        let intermediate_rate = rate as f64 / decimation as f64;
        let cutoff = bandwidth as f64 / 2.0 / intermediate_rate;
        let mut fir: Vec<f32> = (0..TAPS)
            .map(|n| {
                let t = n as f64 - (TAPS / 2) as f64;
                let sinc = if t == 0.0 {
                    2.0 * cutoff
                } else {
                    (TAU * cutoff * t).sin() / (PI * t)
                };
                let window = 0.42 - 0.5 * (TAU * n as f64 / (TAPS - 1) as f64).cos()
                    + 0.08 * (2.0 * TAU * n as f64 / (TAPS - 1) as f64).cos();
                (sinc * window) as f32
            })
            .collect();
        let sum: f32 = fir.iter().sum();
        for value in &mut fir {
            *value /= sum;
        }
        let offset = frequency as f64 - center as f64;
        Self {
            rate: rate as f64,
            frequency,
            bandwidth,
            decimation,
            oscillator: Complex64::new(1.0, 0.0),
            step: Complex64::from_polar(1.0, -TAU * offset / rate as f64),
            averages: std::array::from_fn(|_| MovingAverage::new(decimation)),
            input_count: 0,
            stage_count: 0,
            fir,
            delay: vec![Complex32::default(); TAPS],
            delay_index: 0,
            window: Vec::with_capacity(WINDOW),
            window_start: 0.0,
            best: None,
            best_power: -1.0,
            windows: 0,
            total_input: 0,
            clipped: 0,
            invalid: 0,
            gaps: 0,
            expected_sample: None,
            collect_windows: false,
            episode_windows: Vec::new(),
            windows_truncated: false,
        }
    }

    pub fn for_episode_evidence(rate: u32, center: u64, frequency: u64, bandwidth: u32) -> Self {
        let mut inspector = Self::new(rate, center, frequency, bandwidth);
        inspector.collect_windows = true;
        inspector
    }

    fn reset_channel(&mut self) {
        for avg in &mut self.averages {
            avg.reset();
        }
        self.delay.fill(Complex32::default());
        self.delay_index = 0;
        self.input_count = 0;
        self.stage_count = 0;
        self.oscillator = Complex64::new(1.0, 0.0);
        self.window.clear();
    }

    pub fn push(&mut self, samples: &[Complex32], first_sample: u64) {
        self.push_inner(samples, first_sample, |_, _| {});
    }

    /// Offline TX028 evaluation only. Filtered IQ stays with a Rust callback;
    /// time is the existing delay-compensated sample-center estimate in seconds.
    #[cfg(feature = "tx028-iq-evaluation")]
    pub fn push_with_channel(
        &mut self,
        samples: &[Complex32],
        first_sample: u64,
        output: impl FnMut(Complex32, f64),
    ) {
        self.push_inner(samples, first_sample, output);
    }

    fn push_inner(
        &mut self,
        samples: &[Complex32],
        first_sample: u64,
        mut output: impl FnMut(Complex32, f64),
    ) {
        if self.expected_sample.is_some_and(|n| n != first_sample) {
            self.gaps += 1;
            self.reset_channel();
        }
        self.expected_sample = Some(first_sample + samples.len() as u64);
        for (index, sample) in samples.iter().enumerate() {
            self.total_input += 1;
            if !sample.re.is_finite() || !sample.im.is_finite() {
                self.invalid += 1;
                self.reset_channel();
                continue;
            }
            if sample.re.abs() >= 0.99 || sample.im.abs() >= 0.99 {
                self.clipped += 1;
            }
            let mut mixed = Complex64::new(sample.re as f64, sample.im as f64) * self.oscillator;
            self.oscillator *= self.step;
            self.input_count += 1;
            if self.input_count % 4096 == 0 {
                self.oscillator /= self.oscillator.norm();
            }
            // Three bounded moving averages provide the CIC-shaped anti-alias
            // stage without ever-growing floating-point integrators.
            for avg in &mut self.averages {
                mixed = avg.push(mixed);
            }
            if self.input_count % self.decimation as u64 != 0 {
                continue;
            }
            self.delay[self.delay_index] = Complex32::new(mixed.re as f32, mixed.im as f32);
            self.delay_index = (self.delay_index + 1) % TAPS;
            self.stage_count += 1;
            if self.stage_count < TAPS + 3 || self.stage_count % 2 != 0 {
                continue;
            }
            let mut filtered = Complex32::default();
            // Evaluate the final FIR only at decimated output positions.
            let (left, right) = self.delay.split_at(self.delay_index);
            for (x, coefficient) in right.iter().chain(left).zip(&self.fir) {
                filtered += *x * *coefficient;
            }
            let delay = (TAPS / 2 * self.decimation) as f64 + 1.5 * (self.decimation - 1) as f64;
            let sample_time = (first_sample as f64 + index as f64 - delay).max(0.0) / self.rate;
            output(filtered, sample_time);
            if self.window.is_empty() {
                self.window_start = sample_time;
            }
            self.window.push(filtered);
            if self.window.len() == WINDOW {
                self.consider_window();
                self.window.copy_within(WINDOW / 2.., 0);
                self.window.truncate(WINDOW / 2);
                self.window_start += (WINDOW / 2) as f64 / self.analysis_rate();
            }
        }
    }

    fn analysis_rate(&self) -> f64 {
        self.rate / (2 * self.decimation) as f64
    }

    fn consider_window(&mut self) {
        if self.window.is_empty() {
            return;
        }
        self.windows += 1;
        let power =
            self.window.iter().map(|x| x.norm_sqr() as f64).sum::<f64>() / self.window.len() as f64;
        let keep_episode_window = self.collect_windows
            && ((self.window.len() == WINDOW && self.windows % 2 == 1)
                || (self.window.len() >= WINDOW / 2 && self.window.len() < WINDOW));
        if keep_episode_window || power > self.best_power {
            let report = analyze_window(
                &self.window,
                self.analysis_rate(),
                self.frequency,
                self.bandwidth,
                self.window_start,
            );
            if keep_episode_window {
                if self.episode_windows.len() < MAX_EPISODE_WINDOWS {
                    self.episode_windows.push(WindowEvidence::from(&report));
                } else {
                    self.windows_truncated = true;
                }
            }
            if power > self.best_power {
                self.best_power = power;
                self.best = Some(report);
            }
        }
    }

    pub fn finish(self) -> InspectionReport {
        self.finish_with_windows().0
    }

    pub fn finish_with_windows(mut self) -> (InspectionReport, Vec<WindowEvidence>, bool) {
        self.consider_window();
        let mut report = self.best.take().unwrap_or_else(|| {
            analyze_window(
                &[],
                self.analysis_rate(),
                self.frequency,
                self.bandwidth,
                0.0,
            )
        });
        report.windows_evaluated = self.windows;
        report.sample_gaps = self.gaps;
        report.invalid_samples = self.invalid;
        report.clipped_fraction = self.clipped as f64 / self.total_input.max(1) as f64;
        let failure = if self.invalid > 0 {
            Some("nonfinite_input")
        } else if self.gaps > 0 {
            Some("sample_gap")
        } else if report.clipped_fraction > 0.001 {
            Some("clipping")
        } else {
            None
        };
        if let Some(reason) = failure {
            report.modulation_guess = "UNKNOWN";
            report.decision_reason = reason;
            report.carrier_estimate_valid = false;
            for window in &mut self.episode_windows {
                window.modulation_guess = "UNKNOWN";
                window.decision_reason = reason;
            }
        }
        (report, self.episode_windows, self.windows_truncated)
    }
}

fn transitions(states: impl Iterator<Item = Option<bool>>) -> usize {
    let mut candidate = None;
    let mut stable = None;
    let mut count = 0;
    let mut changes = 0;
    for state in states {
        if state.is_none() {
            candidate = None;
            count = 0;
            continue;
        }
        if state == candidate {
            count += 1;
        } else {
            candidate = state;
            count = 1;
        }
        if count == 8 && stable != candidate {
            if stable.is_some() {
                changes += 1;
            }
            stable = candidate;
        }
    }
    changes
}

fn quantile(values: &[f64], fraction: f64) -> f64 {
    if values.is_empty() {
        0.0
    } else {
        values[((values.len() - 1) as f64 * fraction) as usize]
    }
}

fn plot_precision(value: f64, scale: f64) -> f64 {
    (value * scale).round() / scale
}

fn envelope_tone(amplitudes: &[f64], rate: f64) -> (f64, f64) {
    let n = amplitudes.len();
    if n < 2048 {
        return (0.0, 0.0);
    }
    let mean = amplitudes.iter().sum::<f64>() / n as f64;
    let mut spectrum: Vec<Complex64> = amplitudes
        .iter()
        .enumerate()
        .map(|(i, &amplitude)| {
            let window = 0.5 - 0.5 * (TAU * i as f64 / (n - 1) as f64).cos();
            Complex64::new((amplitude - mean) * window, 0.0)
        })
        .collect();
    FftPlanner::<f64>::new()
        .plan_fft_forward(n)
        .process(&mut spectrum);
    let first = ((100.0 * n as f64 / rate).ceil() as usize).max(1);
    let last = ((5000.0 * n as f64 / rate).floor() as usize).min(n / 2);
    if first > last {
        return (0.0, 0.0);
    }
    let mut peak = 0.0;
    let mut peak_bin = first;
    let mut total = 0.0;
    for (bin, value) in spectrum.iter().enumerate().take(last + 1).skip(first) {
        let energy = value.norm_sqr();
        total += energy;
        if energy > peak {
            peak = energy;
            peak_bin = bin;
        }
    }
    if total <= 1e-20 {
        (0.0, 0.0)
    } else {
        (peak / total, peak_bin as f64 * rate / n as f64)
    }
}

fn density(
    samples: &[Complex32],
    scale: f64,
    rate: f64,
    offset: f64,
    phase: f64,
    gate: Option<f64>,
) -> Vec<u32> {
    let mut bins = vec![0; GRID * GRID];
    for (i, x) in samples.iter().enumerate() {
        if gate.is_some_and(|threshold| (x.norm() as f64) <= threshold) {
            continue;
        }
        let corrected = Complex64::new(x.re as f64, x.im as f64)
            * Complex64::from_polar(1.0, -TAU * offset * i as f64 / rate - phase);
        let column = ((corrected.re / scale + 1.0) * 0.5 * GRID as f64)
            .clamp(0.0, (GRID - 1) as f64) as usize;
        let row = ((corrected.im / scale + 1.0) * 0.5 * GRID as f64).clamp(0.0, (GRID - 1) as f64)
            as usize;
        bins[row * GRID + column] += 1;
    }
    bins
}

fn analyze_window(
    samples: &[Complex32],
    rate: f64,
    frequency: u64,
    bandwidth: u32,
    start: f64,
) -> InspectionReport {
    let n = samples.len();
    let amplitudes: Vec<f64> = samples.iter().map(|x| x.norm() as f64).collect();
    let mut sorted = amplitudes.clone();
    sorted.sort_unstable_by(f64::total_cmp);
    let high = quantile(&sorted, 0.9).max(1e-12);
    let low = quantile(&sorted, 0.1);
    let scale = quantile(&sorted, 0.99).max(1e-12) * 1.1;
    let power = amplitudes.iter().map(|a| a * a).sum::<f64>() / n.max(1) as f64;
    let mut frequency_values = vec![None; n];
    let mut frequencies = Vec::with_capacity(n);
    for i in 1..n {
        if amplitudes[i] > high * 0.65 && amplitudes[i - 1] > high * 0.65 {
            let d = samples[i] * samples[i - 1].conj();
            let hz = d.arg() as f64 * rate / TAU;
            frequency_values[i] = Some(hz);
            frequencies.push(hz);
        }
    }
    frequencies.sort_unstable_by(f64::total_cmp);
    let mut centers = [quantile(&frequencies, 0.2), quantile(&frequencies, 0.8)];
    let mut counts = [0_usize; 2];
    for _ in 0..8 {
        let mut sums = [0.0; 2];
        counts = [0; 2];
        for &f in &frequencies {
            let k = usize::from((f - centers[1]).abs() < (f - centers[0]).abs());
            sums[k] += f;
            counts[k] += 1;
        }
        for k in 0..2 {
            if counts[k] > 0 {
                centers[k] = sums[k] / counts[k] as f64;
            }
        }
    }
    centers.sort_by(f64::total_cmp);
    let separation = centers[1] - centers[0];
    let error = (frequencies
        .iter()
        .map(|f| (f - centers[0]).powi(2).min((f - centers[1]).powi(2)))
        .sum::<f64>()
        / frequencies.len().max(1) as f64)
        .sqrt()
        / separation.max(1.0);
    let median = quantile(&frequencies, 0.5);
    let std = (frequencies
        .iter()
        .map(|f| (f - median).powi(2))
        .sum::<f64>()
        / frequencies.len().max(1) as f64)
        .sqrt();
    let binary_fraction = amplitudes
        .iter()
        .filter(|&&a| a < high * 0.2 || a > high * 0.65)
        .count() as f64
        / n.max(1) as f64;
    let off_fraction =
        amplitudes.iter().filter(|&&a| a < high * 0.2).count() as f64 / n.max(1) as f64;
    let envelope_transitions = transitions(amplitudes.iter().map(|&a| {
        if a < high * 0.2 {
            Some(false)
        } else if a > high * 0.65 {
            Some(true)
        } else {
            None
        }
    }));
    let frequency_transitions = transitions(frequency_values.iter().map(|f| {
        f.and_then(|f| {
            if (f - centers[0]).abs() < separation * 0.2 {
                Some(false)
            } else if (f - centers[1]).abs() < separation * 0.2 {
                Some(true)
            } else {
                None
            }
        })
    }));
    let fsk = separation > (bandwidth as f64 * 0.05).max(500.0)
        && separation < bandwidth as f64 * 0.65
        && error < 0.1
        && counts
            .iter()
            .all(|&c| c as f64 > frequencies.len() as f64 * 0.2)
        && low / high > 0.65
        && frequency_transitions >= 6;
    let ook = high / low.max(1e-12) > 5.0
        && binary_fraction > 0.8
        && off_fraction > 0.05
        && off_fraction < 0.9
        && envelope_transitions >= 6
        && std < (bandwidth as f64 * 0.015).max(200.0);
    let am_candidate = !ook
        && !fsk
        && low / high > 0.15
        && low / high < 0.75
        && off_fraction < 0.03
        && std < (bandwidth as f64 * 0.015).max(200.0)
        && power > 1e-9;
    let (envelope_tone_fraction, envelope_tone_rate_hz) = if am_candidate {
        envelope_tone(&amplitudes, rate)
    } else {
        (0.0, 0.0)
    };
    let am = am_candidate && envelope_tone_fraction > 0.45;
    let fm = !ook
        && !fsk
        && !am
        && low / high > 0.85
        && off_fraction < 0.01
        && std > (bandwidth as f64 * 0.035).max(700.0)
        && std < bandwidth as f64 * 0.25
        && separation > (bandwidth as f64 * 0.05).max(1000.0)
        && error > 0.15
        && frequency_transitions >= 20
        && power > 1e-9;
    let offset = if fsk {
        (centers[0] + centers[1]) / 2.0
    } else {
        median
    };
    let mut modulation = "UNKNOWN";
    let mut reason = "insufficient_structure";
    if n < 2048 || frequencies.len() < 128 {
        reason = "insufficient_samples";
    } else if power < 1e-9 {
        reason = "low_level";
    } else if offset.abs() + if fsk { separation / 2.0 } else { 0.0 } > bandwidth as f64 * 0.4 {
        reason = "channel_edge";
    } else if ook {
        modulation = "OOK_LIKE";
        reason = "on_off_with_stable_carrier";
    } else if fsk {
        modulation = "FSK_LIKE";
        reason = "two_frequency_levels";
    } else if am {
        modulation = "AM_LIKE";
        reason = "periodic_envelope_stable_carrier";
    } else if fm {
        modulation = "FM_LIKE";
        reason = "continuous_frequency_variation";
    }
    let carrier_valid = n >= 2048
        && frequencies.len() >= 128
        && power >= 1e-9
        && reason != "channel_edge"
        && (fsk || std < 200.0);
    let mut phase_sum = Complex64::default();
    for (i, x) in samples.iter().enumerate() {
        if amplitudes[i] > high * 0.65 {
            phase_sum += Complex64::new(x.re as f64, x.im as f64)
                * Complex64::from_polar(1.0, -TAU * offset * i as f64 / rate);
        }
    }
    let phase = phase_sum.arg();
    let mut amplitude_histogram = vec![0; HIST];
    let mut frequency_histogram = vec![0; HIST];
    let mut amplitude_trace = vec![0.0; TRACE];
    let mut frequency_trace = vec![0.0; TRACE];
    let mut trace_counts = [0_u32; TRACE];
    let mut frequency_counts = vec![0_u32; TRACE];
    let mut amplitude_bins = vec![Vec::new(); TRACE];
    let mut frequency_bins = vec![Vec::new(); TRACE];
    for i in 0..n {
        let bin = (i * TRACE / n).min(TRACE - 1);
        let normalized_amplitude = amplitudes[i] / scale;
        amplitude_trace[bin] += normalized_amplitude;
        amplitude_bins[bin].push(normalized_amplitude);
        trace_counts[bin] += 1;
        amplitude_histogram[((normalized_amplitude * HIST as f64) as usize).min(HIST - 1)] += 1;
        if let Some(f) = frequency_values[i] {
            frequency_trace[bin] += f - offset;
            frequency_bins[bin].push(f - offset);
            frequency_counts[bin] += 1;
            let fbin = (((f - offset) / bandwidth as f64 + 0.5) * HIST as f64)
                .clamp(0.0, (HIST - 1) as f64) as usize;
            frequency_histogram[fbin] += 1;
        }
    }
    let mut amplitude_trace_low = vec![0.0; TRACE];
    let mut amplitude_trace_high = vec![0.0; TRACE];
    let mut frequency_trace_low_hz = vec![0.0; TRACE];
    let mut frequency_trace_high_hz = vec![0.0; TRACE];
    for i in 0..TRACE {
        amplitude_trace[i] /= trace_counts[i].max(1) as f64;
        frequency_trace[i] /= frequency_counts[i].max(1) as f64;
        amplitude_bins[i].sort_unstable_by(f64::total_cmp);
        frequency_bins[i].sort_unstable_by(f64::total_cmp);
        amplitude_trace_low[i] = quantile(&amplitude_bins[i], 0.1);
        amplitude_trace_high[i] = quantile(&amplitude_bins[i], 0.9);
        frequency_trace_low_hz[i] = quantile(&frequency_bins[i], 0.1);
        frequency_trace_high_hz[i] = quantile(&frequency_bins[i], 0.9);
        amplitude_trace[i] = plot_precision(amplitude_trace[i], 10_000.0);
        amplitude_trace_low[i] = plot_precision(amplitude_trace_low[i], 10_000.0);
        amplitude_trace_high[i] = plot_precision(amplitude_trace_high[i], 10_000.0);
        frequency_trace[i] = plot_precision(frequency_trace[i], 10.0);
        frequency_trace_low_hz[i] = plot_precision(frequency_trace_low_hz[i], 10.0);
        frequency_trace_high_hz[i] = plot_precision(frequency_trace_high_hz[i], 10.0);
    }
    let on_sample_count = amplitudes.iter().filter(|&&a| a > high * 0.65).count();
    InspectionReport {
        schema_version: "surf.signal_inspection.v4",
        frequency_hz: frequency,
        channel_bandwidth_hz: bandwidth,
        analysis_sample_rate_hz: rate,
        window_start_seconds: start,
        window_duration_ms: n as f64 / rate * 1000.0,
        window_samples: n,
        windows_evaluated: 0,
        sample_gaps: 0,
        invalid_samples: 0,
        clipped_fraction: 0.0,
        channel_rms_dbfs: 10.0 * power.max(1e-20).log10(),
        carrier_offset_hz: offset,
        carrier_estimate_valid: carrier_valid,
        phase_reference_rad: phase,
        frequency_separation_hz: separation,
        amplitude_contrast: (high / low.max(1e-12)).min(1e12),
        envelope_binary_fraction: binary_fraction,
        envelope_transitions,
        frequency_transitions,
        on_frequency_std_hz: std,
        frequency_cluster_error: error,
        envelope_tone_fraction,
        envelope_tone_rate_hz,
        modulation_guess: modulation,
        decision_reason: reason,
        method: "bounded_channel_heuristic_v3",
        amplitude_scale: scale,
        iq_density_before: density(samples, scale, rate, 0.0, 0.0, None),
        iq_density_after: density(samples, scale, rate, offset, phase, None),
        iq_density_on: density(samples, scale, rate, offset, phase, Some(high * 0.65)),
        on_sample_count,
        amplitude_histogram,
        frequency_histogram,
        amplitude_trace,
        amplitude_trace_low,
        amplitude_trace_high,
        frequency_trace_hz: frequency_trace,
        frequency_trace_low_hz,
        frequency_trace_high_hz,
        frequency_trace_counts: frequency_counts,
    }
}

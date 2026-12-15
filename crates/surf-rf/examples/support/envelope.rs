//! Post-capture measurements on a focused 125 kS/s channel. Preserve only
//! distributions of threshold crossings, never a pulse sequence or bits.
use rustfft::num_complex::Complex32;
use serde_json::{json, Value};

const BIN: usize = 8;
const BIN_US: usize = 64;

fn quantile(values: &[usize], percent: usize) -> Option<usize> {
    let last = values.len().checked_sub(1)?;
    Some(values[(last * percent + 50) / 100])
}

pub fn summarize(channel: &[Complex32]) -> Value {
    let power: Vec<_> = channel
        .chunks_exact(BIN)
        .map(|s| s.iter().map(|x| x.norm_sqr()).sum::<f32>() / BIN as f32)
        .collect();
    let mut sorted = power.clone();
    sorted.sort_unstable_by(f32::total_cmp);
    let median = sorted
        .get(sorted.len() / 2)
        .copied()
        .unwrap_or_default()
        .max(1e-18);
    let upper = sorted
        .get(sorted.len() * 995 / 1000)
        .copied()
        .unwrap_or_default()
        .max(median);

    // Require a rise to at least 10 dB over the window median and no
    // further than 6 dB below p99.5. Hysteresis limits chatter. Ignore
    // isolated one-bin excursions, common even in a quiet channel.
    let high = (10.0 * median).max(upper / 4.0);
    let mut widths = Vec::new();
    let mut gaps = Vec::new();
    let mut start = None;
    let mut previous_end = None;
    for (i, &level) in power.iter().chain([&0.0]).enumerate() {
        if let Some(first) = start {
            if level < high / 2.0 {
                if i - first >= 2 {
                    widths.push((i - first) * BIN_US);
                    if let Some(end) = previous_end {
                        gaps.push((first - end) * BIN_US);
                    }
                    previous_end = Some(i);
                }
                start = None;
            }
        } else if level >= high {
            start = Some(i);
        }
    }
    widths.sort_unstable();
    gaps.sort_unstable();
    let active_us = widths.iter().sum::<usize>();
    json!({
        "contrast_db": 10.0 * (upper / median).log10(),
        "pulse_count": widths.len(),
        "active_us": active_us,
        "span_us": active_us + gaps.iter().sum::<usize>(),
        "pulse_p10_us": quantile(&widths, 10),
        "pulse_median_us": quantile(&widths, 50),
        "pulse_p90_us": quantile(&widths, 90),
        "gap_median_us": quantile(&gaps, 50),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn thresholds_count_supported_runs_only_and_flush_the_last() {
        let quiet = Complex32::new(0.01, 0.0);
        let pulse = Complex32::new(0.10, 0.0);
        let mut samples = vec![quiet; 100 * BIN];
        for run in [3..4, 10..12, 17..20, 95..100] {
            samples[run.start * BIN..run.end * BIN].fill(pulse);
        }
        let result = summarize(&samples);
        assert!((result["contrast_db"].as_f64().unwrap() - 20.).abs() < 0.01);
        assert_eq!(result["pulse_count"], 3);
        assert_eq!(result["active_us"], 10 * BIN_US);
        assert_eq!(result["span_us"], 90 * BIN_US);
        assert_eq!(result["pulse_p10_us"], 2 * BIN_US);
        assert_eq!(result["pulse_median_us"], 3 * BIN_US);
        assert_eq!(result["pulse_p90_us"], 5 * BIN_US);
    }

    #[test]
    fn no_pulses_means_no_timing_statistics() {
        for sample in [Complex32::default(), Complex32::new(0.25, 0.5)] {
            let result = summarize(&[sample; 100 * BIN]);
            assert_eq!(result["pulse_count"], 0);
            assert_eq!(result["span_us"], 0);
            assert_eq!(result["pulse_median_us"], Value::Null);
            assert_eq!(result["gap_median_us"], Value::Null);
        }
    }
}

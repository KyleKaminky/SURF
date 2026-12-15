//! Compare the beginning and end of a focused, filtered window. A spectral
//! maximum or repeated envelope need not be a carrier or a transmitted frame.
use rustfft::{num_complex::Complex32, FftPlanner};
use serde_json::{json, Value};

const RATE: usize = 125_000;
const SEGMENT: usize = RATE / 5; // 200 ms, including up to 40 ms pretrigger
const FFT: usize = 1024;
const BIN: usize = 8; // 64 µs

// Welch power estimate with a Hann taper and 50% overlap. Keep bins away
// from the FIR transition where the filter itself biases peak/median ratios.
fn spectrum(samples: &[Complex32], radius: usize) -> Vec<f64> {
    let fft = FftPlanner::new().plan_fft_forward(FFT);
    let mut scratch = vec![Complex32::default(); fft.get_inplace_scratch_len()];
    let mut buffer = [Complex32::default(); FFT];
    let hann: [f32; FFT] =
        std::array::from_fn(|i| 0.5 - 0.5 * (std::f32::consts::TAU * i as f32 / FFT as f32).cos());
    let mut bins = vec![0.0; 2 * radius + 1];
    let mut frames = 0;
    for frame in samples.windows(FFT).step_by(FFT / 2) {
        for i in 0..FFT {
            buffer[i] = frame[i] * hann[i];
        }
        fft.process_with_scratch(&mut buffer, &mut scratch);
        for (i, power) in bins.iter_mut().enumerate() {
            *power += f64::from(buffer[(FFT + i - radius) % FFT].norm_sqr());
        }
        frames += 1;
    }
    for power in &mut bins {
        *power = (*power / (frames as f64 * (FFT / 2).pow(2) as f64)).max(1e-18);
    }
    bins
}

// Remove the slow burst shape (centered 33-bin moving average) so a long
// high-power interval alone cannot dominate the short-lag search. Normalize
// by the whole segment's energy to penalize matches with little overlap.
fn envelope_match(samples: &[Complex32], check_us: Option<usize>) -> (usize, f64, f64) {
    let mut power: Vec<f64> = samples
        .chunks_exact(BIN)
        .map(|s| s.iter().map(|x| f64::from(x.norm_sqr())).sum())
        .collect();
    let mut prefix = Vec::with_capacity(power.len() + 1);
    prefix.push(0.0);
    for (i, x) in power.iter().enumerate() {
        prefix.push(prefix[i] + x);
    }
    for (i, x) in power.iter_mut().enumerate() {
        let start = i.saturating_sub(16);
        let end = (i + 17).min(prefix.len() - 1);
        *x -= (prefix[end] - prefix[start]) / (end - start) as f64;
    }
    let energy = power.iter().map(|x| x * x).sum::<f64>();
    let mut best = (4096, 0.0);
    let mut checked = 0.0_f64;
    if energy > 1e-20 {
        for lag in 64..=1250 {
            let product: f64 = power[lag..].iter().zip(&power).map(|(x, y)| x * y).sum();
            let score = (product / energy).min(1.0);
            if score > best.1 {
                best = (lag * 64, score);
            }
            // The prediction came from older captures. Test the same five
            // lag bins in both segments, independently of the winning peak.
            if check_us.is_some_and(|us| (lag * 64).abs_diff(us) <= 128) {
                checked = checked.max(score);
            }
        }
    }
    (best.0, best.1, checked)
}

pub fn summarize(channel: &[Complex32], bandwidth: u32, check_us: Option<usize>) -> Value {
    // Never borrow time from adjacent captures. The late segment is a
    // within-window reference, not guaranteed to contain only noise.
    if channel.len() < 2 * SEGMENT {
        return Value::Null;
    }
    let first = &channel[..SEGMENT];
    let last = &channel[channel.len() - SEGMENT..];
    let radius = (if bandwidth == 10_000 { 3000 } else { 6000 }) * FFT / RATE;
    let mut early = spectrum(first, radius);
    let late = spectrum(last, radius);
    let mut peak = radius;
    for i in 0..early.len() {
        if early[i] > early[peak] {
            peak = i;
        }
    }
    let offset = (peak as f64 - radius as f64) * RATE as f64 / FFT as f64;
    let change = 10.0 * (early[peak] / late[peak]).log10();
    let height = early[peak];
    early.sort_unstable_by(f64::total_cmp);
    let (lag_us, correlation, checked) = envelope_match(first, check_us);
    let (_, reference_correlation, reference) = envelope_match(last, check_us);
    let mut summary = json!({
        "peak_offset_hz": offset.round() as i32,
        "peak_over_median_db": 10.0 * (height / early[radius]).log10(),
        "peak_change_db": change,
        "lag_us": lag_us,
        "correlation": correlation,
        "reference_correlation": reference_correlation,
    });
    if let Some(lag) = check_us {
        summary["lag_test"] = json!({
            "lag_us":lag, "correlation":checked, "reference_correlation":reference
        });
    }
    summary
}

#[cfg(test)]
mod tests {
    use super::*;
    use rand::{rngs::StdRng, Rng, SeedableRng};

    #[test]
    fn offset_and_frame_lag_with_independent_late_noise() {
        let mut rng = StdRng::seed_from_u64(20261215);
        let mut samples: Vec<_> = (0..RATE / 2)
            .map(|_| Complex32::new(rng.gen_range(-0.1..0.1), rng.gen_range(-0.1..0.1)))
            .collect();
        let noise = summarize(&samples, 16_000, None);
        assert!(noise.get("lag_test").is_none());
        assert!(noise["correlation"].as_f64().unwrap() < 0.1);
        assert!(noise["peak_over_median_db"].as_f64().unwrap() < 4.0);
        // Four uneven pulses recurring every 16.384 ms on a -1.22 kHz tone.
        for (i, sample) in samples.iter_mut().enumerate().take(SEGMENT) {
            if matches!(i % 2048, 0..=127 | 320..=399 | 448..=671 | 1408..=1567) {
                let angle = -std::f32::consts::TAU * 10.0 * (i % FFT) as f32 / FFT as f32;
                *sample += Complex32::from_polar(0.35, angle);
            }
        }
        for width in [10_000, 16_000] {
            let detected = summarize(&samples, width, Some(16_320));
            assert_eq!(detected["peak_offset_hz"], -1221);
            assert!(detected["peak_change_db"].as_f64().unwrap() > 10.);
            assert_eq!(detected["lag_us"], 16_384);
            assert!(detected["correlation"].as_f64().unwrap() > 0.7);
            assert_eq!(detected["lag_test"]["correlation"], detected["correlation"]);
            assert!(
                detected["lag_test"]["reference_correlation"]
                    .as_f64()
                    .unwrap()
                    < 0.1
            );
            let wrong = summarize(&samples, width, Some(8192));
            assert!(wrong["lag_test"]["correlation"].as_f64().unwrap() < 0.15);
            assert_eq!(
                detected["reference_correlation"],
                noise["reference_correlation"]
            );
        }
    }

    #[test]
    fn silence_has_no_supported_peak_or_lag() {
        let silent = summarize(&vec![Complex32::default(); RATE / 2], 16_000, None);
        for key in [
            "peak_change_db",
            "peak_over_median_db",
            "correlation",
            "reference_correlation",
        ] {
            assert_eq!(silent[key], 0.0);
        }
    }
}

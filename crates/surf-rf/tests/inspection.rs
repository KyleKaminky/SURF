use rustfft::num_complex::Complex32;
use std::f64::consts::TAU;
use surf_rf::inspection::{InspectionReport, SignalInspector, WindowEvidence, WINDOW};

fn inspect(kind: &str, offset: f64, noise: f32) -> InspectionReport {
    inspect_with_windows(kind, offset, noise, false).0
}

fn inspect_with_windows(
    kind: &str,
    offset: f64,
    noise: f32,
    collect_windows: bool,
) -> (InspectionReport, Vec<WindowEvidence>, bool) {
    let rate = 2_000_000;
    let mut inspector = if collect_windows {
        SignalInspector::for_episode_evidence(rate, 304_500_000, 304_000_000, 20_000)
    } else {
        SignalInspector::new(rate, 304_500_000, 304_000_000, 20_000)
    };
    let mut phase = 0.0_f64;
    let mut random = 1_u32;
    for block in 0..350 {
        let samples: Vec<_> = (0..2000)
            .map(|j| {
                let i = block * 2000 + j;
                let bit = (i / 2000) % 2 == 0;
                let amplitude = match kind {
                    "noise" => 0.0,
                    "ook" | "ook_neighbor" if !bit => 0.0,
                    "single_burst" if i > 400_000 => 0.0,
                    "am" => 0.3 * (1.0 + 0.6 * (TAU * i as f64 / 8000.0).sin()),
                    "am_step" => {
                        if i < 350_000 {
                            0.2
                        } else {
                            0.4
                        }
                    }
                    "fade" => 0.15 + 0.3 * i as f64 / 700_000.0,
                    _ => 0.3,
                };
                let frequency = -500_000.0
                    + offset
                    + if kind == "fsk" {
                        if bit {
                            -3000.0
                        } else {
                            3000.0
                        }
                    } else if kind == "fm" {
                        3000.0 * (TAU * i as f64 / 8000.0).sin()
                    } else {
                        0.0
                    };
                phase = (phase + TAU * frequency / rate as f64).rem_euclid(TAU);
                let phase_shift = if kind == "bpsk" && bit {
                    std::f64::consts::PI
                } else {
                    0.0
                };
                let mut x = Complex32::from_polar(amplitude as f32, (phase + phase_shift) as f32);
                if kind == "two_tones" {
                    x += Complex32::from_polar(
                        0.3,
                        (TAU * (-500_000.0 + offset + 3000.0) * i as f64 / rate as f64) as f32,
                    );
                }
                if kind == "ook_neighbor" {
                    x += Complex32::from_polar(
                        0.3,
                        (TAU * -480_000.0 * i as f64 / rate as f64) as f32,
                    );
                }
                if kind == "clipped" {
                    x *= 8.0;
                    x.re = x.re.clamp(-1.0, 1.0);
                    x.im = x.im.clamp(-1.0, 1.0);
                }
                random = random.wrapping_mul(1664525).wrapping_add(1013904223);
                x.re += (random as f32 / u32::MAX as f32 - 0.5) * noise;
                random = random.wrapping_mul(1664525).wrapping_add(1013904223);
                x.im += (random as f32 / u32::MAX as f32 - 0.5) * noise;
                x
            })
            .collect();
        inspector.push(&samples, block as u64 * 2000);
    }
    inspector.finish_with_windows()
}

#[test]
fn episode_windows_keep_synthetic_classifications_and_abstentions() {
    for (kind, expected) in [
        ("ook", "OOK_LIKE"),
        ("fsk", "FSK_LIKE"),
        ("am", "AM_LIKE"),
        ("fm", "FM_LIKE"),
        ("noise", "UNKNOWN"),
        ("two_tones", "UNKNOWN"),
    ] {
        let (_, windows, truncated) = inspect_with_windows(kind, 1500.0, 0.01, true);
        assert!(!truncated, "{kind}");
        assert!((1..=2).contains(&windows.len()), "{kind}");
        assert_eq!(windows[0].modulation_guess, expected, "{kind}");
    }
}

#[test]
fn episode_inspector_keeps_a_useful_partial_tail_window() {
    let mut inspector =
        SignalInspector::for_episode_evidence(2_000_000, 304_500_000, 304_000_000, 20_000);
    let silence = vec![Complex32::default(); 400_000];
    inspector.push(&silence, 0);
    let (_, windows, truncated) = inspector.finish_with_windows();
    assert!(!truncated);
    assert_eq!(windows.len(), 1);
    assert!(windows[0].duration_ms >= 150.0);
    assert_eq!(windows[0].modulation_guess, "UNKNOWN");
}

#[test]
fn removes_carrier_rotation_without_inventing_modulation() {
    let report = inspect("carrier", 1500.0, 0.001);
    assert!(report.carrier_estimate_valid);
    assert!(
        (report.carrier_offset_hz - 1500.0).abs() < 10.0,
        "{:?}",
        report
    );
    assert_eq!(report.modulation_guess, "UNKNOWN");
    let before = report
        .iq_density_before
        .iter()
        .filter(|&&n| n > 100)
        .count();
    let after = report.iq_density_after.iter().filter(|&&n| n > 100).count();
    assert!(before > 10 && after <= 16, "before {before}, after {after}");
}

#[test]
fn classifies_repeated_ook_and_preserves_fsk_deviation_after_centering() {
    for offset in [-2000.0, 1500.0] {
        let ook = inspect("ook", offset, 0.01);
        assert_eq!(ook.modulation_guess, "OOK_LIKE", "{:?}", ook);
        assert!((ook.carrier_offset_hz - offset).abs() < 30.0);
        let fsk = inspect("fsk", offset, 0.001);
        assert_eq!(fsk.modulation_guess, "FSK_LIKE", "{:?}", fsk);
        assert!(serde_json::to_vec(&fsk).unwrap().len() < 16_000);
        assert!((fsk.carrier_offset_hz - offset).abs() < 100.0);
        assert!((fsk.frequency_separation_hz - 6000.0).abs() < 200.0);
        assert!(fsk
            .frequency_trace_low_hz
            .iter()
            .zip(&fsk.frequency_trace_high_hz)
            .any(|(low, high)| high - low > 4000.0));
        assert!(ook
            .amplitude_trace_low
            .iter()
            .zip(&ook.amplitude_trace_high)
            .any(|(low, high)| high - low > 0.5));
        let am = inspect("am", offset, 0.01);
        assert_eq!(am.modulation_guess, "AM_LIKE", "{:?}", am);
        assert!(am.carrier_estimate_valid);
        assert!(am.envelope_tone_fraction > 0.45);
        assert!((am.envelope_tone_rate_hz - 250.0).abs() < 5.0);
        let fm = inspect("fm", offset, 0.01);
        assert_eq!(fm.modulation_guess, "FM_LIKE", "{:?}", fm);
        assert!(!fm.carrier_estimate_valid);
        assert!(fm.on_frequency_std_hz > 700.0);
    }
}

#[test]
fn abstains_on_noise_single_bursts_fading_bpsk_overlaps_clipping_and_channel_edge() {
    for kind in [
        "noise",
        "single_burst",
        "am_step",
        "fade",
        "bpsk",
        "two_tones",
        "clipped",
    ] {
        let report = inspect(kind, 1500.0, 0.01);
        assert_eq!(report.modulation_guess, "UNKNOWN", "{kind}: {:?}", report);
        assert!(
            serde_json::to_vec(&report).unwrap().len() < 16_000,
            "{kind}"
        );
    }
    assert_eq!(
        inspect("ook", 9000.0, 0.001).decision_reason,
        "channel_edge"
    );
}

#[test]
fn bounds_payload_and_marks_sample_gaps_and_invalid_input() {
    let report = inspect("ook", 1500.0, 0.01);
    assert!(report.window_samples <= WINDOW);
    assert_eq!(
        report.iq_density_after.iter().sum::<u32>(),
        report.window_samples as u32
    );
    assert_eq!(report.schema_version, "surf.signal_inspection.v4");
    assert_eq!(report.iq_density_before.len(), 1024);
    assert_eq!(report.iq_density_on.len(), 1024);
    assert_eq!(
        report.iq_density_on.iter().sum::<u32>(),
        report.on_sample_count as u32
    );
    assert_eq!(report.amplitude_trace.len(), 64);
    assert_eq!(report.amplitude_trace_low.len(), 64);
    assert_eq!(report.frequency_trace_high_hz.len(), 64);
    assert!(report
        .amplitude_trace_low
        .iter()
        .zip(&report.amplitude_trace_high)
        .all(|(a, b)| a <= b));
    assert!(serde_json::to_vec(&report).unwrap().len() < 16_000);
    let mut inspector = SignalInspector::new(2_000_000, 304500000, 304000000, 20000);
    inspector.push(&[Complex32::default(); 2048], 0);
    inspector.push(&[Complex32::default(); 2048], 4096);
    let report = inspector.finish();
    assert_eq!(report.sample_gaps, 1);
    assert_eq!(report.modulation_guess, "UNKNOWN");
    assert_eq!(report.decision_reason, "sample_gap");
    let mut inspector = SignalInspector::new(2_000_000, 304500000, 304000000, 20000);
    inspector.push(&[Complex32::new(f32::NAN, 0.0)], 0);
    assert_eq!(inspector.finish().decision_reason, "nonfinite_input");
}

#[test]
fn filters_a_nearby_out_of_channel_carrier_before_classification() {
    let report = inspect("ook_neighbor", 1500.0, 0.001);
    assert_eq!(report.modulation_guess, "OOK_LIKE", "{:?}", report);
    assert!((report.carrier_offset_hz - 1500.0).abs() < 30.0);
}

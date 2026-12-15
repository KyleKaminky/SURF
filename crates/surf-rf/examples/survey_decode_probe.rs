include!("tx028_capture_probe.rs");

#[test]
fn focused_filter_rejects_neighbor_and_preserves_center() {
    // Measure the entire channelizer at the native input rate, including the
    // first decimation stage. A nominal bandwidth isn't a rectangular mask.
    let target = 433_959_000;
    let center = target + 500_000;
    for width in [10_000, 16_000] {
        for offset in [
            0, 2000, 4000, 5000, 6000, 8000, 10_000, 17_000, 125_000, 250_000,
        ] {
            let mut channel = SignalInspector::new(RATE, center, target, width);
            let step = std::f64::consts::TAU * (offset as f64 - 500_000.) / RATE as f64;
            let tone: Vec<_> = (0..48_000)
                .map(|n| {
                    let (q, i) = (step * n as f64).sin_cos();
                    Complex32::new(i as f32, q as f32)
                })
                .collect();
            let (mut power, mut count) = (0.0, 0);
            channel.push_with_channel(&tone, 0, |sample, _| {
                power += sample.norm_sqr();
                count += 1;
            });
            let db = 10.0 * (power / count as f32).log10();
            eprintln!("width {width}, offset {offset}, {db:.3} dB");
            if offset <= 2_000 {
                assert!(db.abs() < 0.1);
            } else if offset == width / 2 {
                assert!((-6.3..-5.9).contains(&db));
            } else if offset >= 17_000 {
                assert!(db < -55.0);
            }
        }
    }
}

#[test]
#[ignore = "needs SURF_TX028_TEST_DECODER set to the prepared radio-disabled rtl_433"]
fn focused_weak_sensor_control() {
    use rand::{rngs::StdRng, Rng, SeedableRng};
    let decoder = PathBuf::from(std::env::var_os("SURF_TX028_TEST_DECODER").unwrap());
    let target = 433_959_000;
    let center = target + 500_000;
    for noise in [56., 16.] {
        let mut window = sensor_window(SensorFixture::Valid);
        let mut rng = StdRng::seed_from_u64(20261215);
        for component in &mut window.iq {
            let signal = *component as i8 as f64 / 16.;
            *component = (signal + noise * rng.gen_range(-1.0..1.0)).round() as i8 as u8;
        }
        let mut contrast = 0.0;
        for narrow_filter in [false, true] {
            let result = decode_builtin_window(
                &decoder,
                &window,
                center,
                target,
                Analysis::Focused {
                    trigger_frequency_hz: target,
                    narrow_filter,
                    check_lag_us: None,
                },
                false,
                &AtomicBool::new(false),
            );
            eprintln!(
                "noise {noise}, width {}, contrast {}, pulses {}, {}",
                result["channel_bandwidth_hz"],
                result["burst_envelope"]["contrast_db"],
                result["burst_envelope"]["pulse_count"],
                result["decoder"]["outcome"]
            );
            let db = result["burst_envelope"]["contrast_db"].as_f64().unwrap();
            if narrow_filter {
                assert!(db > contrast + 1.5);
            }
            contrast = db;
            if noise == 56.0 {
                assert_eq!(result["decoder"]["outcome"], "no_message");
            } else {
                assert_eq!(result["decoder"]["records"][0]["model"], "Acurite-Tower");
            }
        }
    }
}

// Compare the known weather fixture to itself under a weaker per-bin
// contrast. These controls do not model or identify a particular transmitter.
#[test]
#[ignore = "needs SURF_TX028_TEST_DECODER set to the prepared radio-disabled rtl_433"]
fn weather_sensor_contrast_controls() {
    use rand::{rngs::StdRng, Rng, SeedableRng};
    let decoder = PathBuf::from(std::env::var_os("SURF_TX028_TEST_DECODER").unwrap());
    let target = 433_937_500;
    let center = target + 500_000;
    for (shift, noise) in [(0., 40.), (-11718.75, 40.), (-11718.75, 12.)] {
        let mut window = sensor_window(SensorFixture::Valid);
        let mut rng = StdRng::seed_from_u64(20261214);
        for (index, pair) in window.iq.chunks_exact_mut(2).enumerate() {
            let amplitude = if pair[0] != 0 || pair[1] != 0 {
                4.0
            } else {
                0.0
            };
            let angle = std::f64::consts::TAU * (shift - 500000.) * index as f64 / RATE as f64;
            let (q, i) = angle.sin_cos();
            for (value, wave) in pair.iter_mut().zip([i, q]) {
                *value = (amplitude * wave + noise * rng.gen_range(-1.0..1.0)).round() as i8 as u8;
            }
        }
        let mut fft = SpectrumAnalyzer::new(FFT, RATE, center, 12., 5);
        let mut candidates = Vec::new();
        let mut db = Vec::new();
        for frame in window.iq.chunks_exact(FFT * 2).take(400) {
            let samples: Vec<_> = frame
                .chunks_exact(2)
                .map(|bytes| {
                    Complex32::new(bytes[0] as i8 as f32 / 128., bytes[1] as i8 as f32 / 128.)
                })
                .collect();
            fft.analyze_regions(&samples, &mut candidates, 64);
            if let Some(candidate) = candidates
                .iter()
                .find(|c| c.frequency_hz.abs_diff((target as f64 + shift) as u64) < 3000)
            {
                db.push(candidate.power_db - candidate.noise_floor_db);
            }
        }
        assert!(db.len() >= BUILTIN_MIN_TRIGGER_DETECTIONS as usize);
        let output = decode_builtin_window(
            &decoder,
            &window,
            center,
            target,
            Analysis::Standard,
            false,
            &AtomicBool::new(false),
        );
        let mean_db = db.iter().sum::<f32>() / db.len() as f32;
        let outcome = &output["decoder"]["outcome"];
        eprintln!(
            "offset {shift} Hz, {} frames, mean contrast {mean_db:.2} dB, {outcome}",
            db.len()
        );
        if noise == 40. {
            assert_eq!(outcome, "no_message");
        } else {
            assert_eq!(outcome, "decoded_candidate");
            assert_eq!(output["decoder"]["records"][0]["model"], "Acurite-Tower");
        }
    }
}

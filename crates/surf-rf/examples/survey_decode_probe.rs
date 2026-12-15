include!("tx028_capture_probe.rs");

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

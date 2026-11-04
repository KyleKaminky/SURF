use surf_rf::{
    dsp::SpectrumAnalyzer,
    fixtures::{add_tone, noise},
    observation::{Activity, EndReason, ObservationState, ObservationTracker, TrackerConfig},
};

#[test]
fn synthetic_remote_produces_three_activities_beside_a_persistent_carrier() {
    let mut idle = noise(128, 0.001, 42);
    add_tone(&mut idle, -40.0, 0.01);
    let mut pressed = idle.clone();
    add_tone(&mut pressed, -20.0, 0.3);
    let mut analyzer = SpectrumAnalyzer::new(128, 128000, 304000000, 18.0, 2);
    let mut tracker = ObservationTracker::new(TrackerConfig {
        frequency_tolerance_hz: 2000,
        gap_seconds: 0.15,
        frame_seconds: 0.001,
        update_seconds: 1.0,
        max_tracks: 64,
        min_detections: 3,
        strong_peak_snr_db: 30.0,
    });
    let mut candidates = Vec::with_capacity(64);
    let mut output = Vec::new();
    for frame in 0..12500 {
        let button = (1000..1500).contains(&frame)
            || (6000..6500).contains(&frame)
            || (11000..11500).contains(&frame);
        // Ten-millisecond on/off periods exercise gap bridging within each press.
        let samples = if button && frame % 20 < 10 {
            &pressed
        } else {
            &idle
        };
        assert_eq!(analyzer.analyze_regions(samples, &mut candidates, 64), 0);
        tracker.observe(
            100.0 + frame as f64 * 0.001,
            &candidates,
            false,
            &mut output,
        );
    }
    tracker.finish(EndReason::CaptureEnd, &mut output);
    let completed: Vec<_> = output
        .iter()
        .filter(|o| o.state == ObservationState::Ended)
        .collect();
    let presses: Vec<_> = completed
        .iter()
        .filter(|o| o.frequency_hz == 303980000)
        .collect();
    assert_eq!(presses.len(), 3);
    for (i, press) in presses.iter().enumerate() {
        assert!((press.first_seen - (101.0 + i as f64 * 5.0)).abs() < 1e-6);
        assert!((press.duration_ms - 490.0).abs() < 0.01);
        assert_eq!(press.detection_count, 250);
        assert_eq!(press.activity, Activity::Brief);
        assert_eq!(press.end_reason, Some(EndReason::IdleTimeout));
    }
    let persistent: Vec<_> = completed
        .iter()
        .filter(|o| o.frequency_hz == 303960000)
        .collect();
    assert_eq!(persistent.len(), 1);
    assert_eq!(persistent[0].activity, Activity::Sustained);
    assert_eq!(persistent[0].detection_count, 12500);
}

#[test]
fn noiseless_carrier_does_not_turn_fft_roundoff_into_tracks() {
    use rustfft::num_complex::Complex32;
    let cycle = [
        Complex32::new(0.5, 0.0),
        Complex32::new(0.0, 0.5),
        Complex32::new(-0.5, 0.0),
        Complex32::new(0.0, -0.5),
    ];
    let samples: Vec<_> = cycle.into_iter().cycle().take(2048).collect();
    let mut analyzer = SpectrumAnalyzer::new(2048, 8000000, 434000000, 18.0, 5);
    let mut candidates = Vec::with_capacity(64);
    assert_eq!(analyzer.analyze_regions(&samples, &mut candidates, 64), 0);
    assert_eq!(candidates.len(), 1);
    assert_eq!(candidates[0].frequency_hz, 436000000);
}

#[test]
fn multi_region_detection_is_bounded_and_keeps_strongest_peaks() {
    let mut samples = noise(2048, 0.001, 11);
    add_tone(&mut samples, 0.0, 0.8);
    add_tone(&mut samples, -64.0, 0.2);
    add_tone(&mut samples, 64.0, 0.1);
    add_tone(&mut samples, 128.0, 0.3);
    let mut analyzer = SpectrumAnalyzer::new(2048, 2048000, 304000000, 18.0, 5);
    let mut candidates = Vec::with_capacity(2);
    assert_eq!(analyzer.analyze_regions(&samples, &mut candidates, 2), 1);
    assert_eq!(candidates.len(), 2);
    assert_eq!(candidates[0].frequency_hz, 303936000);
    assert_eq!(candidates[1].frequency_hz, 304128000);
    assert_eq!(analyzer.analyze_regions(&[], &mut candidates, 2), 0);
    assert!(candidates.is_empty());
}

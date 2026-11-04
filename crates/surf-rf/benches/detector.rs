use surf_rf::{
    dsp, fixtures,
    observation::{ObservationTracker, TrackerConfig},
    wide_inspection::WideSpectralInspector,
};

use std::{hint::black_box, time::Instant};

fn main() {
    let size = 2048;
    let mut input = fixtures::noise(size, 0.01, 7);
    fixtures::add_tone(&mut input, 100.0, 0.4);
    let mut analyzer = dsp::SpectrumAnalyzer::new(size, 8_000_000, 434_000_000, 18.0, 5);
    for _ in 0..1000 {
        black_box(analyzer.analyze(black_box(&input), 0.0));
    }
    let frames = 50_000;
    let start = Instant::now();
    for _ in 0..frames {
        black_box(analyzer.analyze(black_box(&input), 0.0));
    }
    let seconds = start.elapsed().as_secs_f64();
    println!(
        "mode=single_peak frames={frames} fft_size={size} seconds={seconds:.3} samples_per_second={:.0}",
        frames as f64 * size as f64 / seconds
    );

    fixtures::add_tone(&mut input, -100.0, 0.1);
    let frame_seconds = size as f64 / 8_000_000.0;
    let mut tracker = ObservationTracker::new(TrackerConfig {
        frequency_tolerance_hz: 7813,
        gap_seconds: 0.15,
        frame_seconds,
        update_seconds: 1.0,
        max_tracks: 64,
        min_detections: 3,
        strong_peak_snr_db: 30.0,
    });
    let mut candidates = Vec::with_capacity(64);
    let mut records = Vec::with_capacity(192);
    for frame in 0..1000 {
        analyzer.analyze_regions(&input, &mut candidates, 64);
        records.clear();
        tracker.observe(
            frame as f64 * frame_seconds,
            &candidates,
            false,
            &mut records,
        );
    }
    let start = Instant::now();
    for frame in 1000..frames + 1000 {
        black_box(analyzer.analyze_regions(black_box(&input), &mut candidates, 64));
        records.clear();
        tracker.observe(
            frame as f64 * frame_seconds,
            &candidates,
            false,
            &mut records,
        );
        black_box(&records);
    }
    let seconds = start.elapsed().as_secs_f64();
    println!("mode=two_region_tracking frames={frames} fft_size={size} seconds={seconds:.3} samples_per_second={:.0}",
        frames as f64 * size as f64 / seconds);

    fixtures::add_tone(&mut input, 500_000.0, 0.35);
    let mut wide = WideSpectralInspector::new(8_000_000, 434_000_000, 434_500_000, 200_000, size);
    let start = Instant::now();
    for frame in 0..frames {
        black_box(analyzer.analyze_regions(black_box(&input), &mut candidates, 64));
        records.clear();
        tracker.observe(
            frame as f64 * frame_seconds,
            &candidates,
            false,
            &mut records,
        );
        wide.push(&input, frame as u64 * size as u64);
        black_box(&records);
    }
    let seconds = start.elapsed().as_secs_f64();
    black_box(wide.finish(0.0, true));
    println!("mode=two_region_tracking_plus_wide frames={frames} fft_size={size} seconds={seconds:.3} samples_per_second={:.0}",
        frames as f64 * size as f64 / seconds);
}

// One explicitly coordinated receive-only probe, with optional local fixtures.
// Only Rust handles sample files and the private decoder pipe. Playback is offline.
// Reuse the accepted receiver modules without changing its binary or CLI.
#[allow(dead_code)]
#[path = "../src/control.rs"]
mod control;
#[cfg(test)]
#[allow(dead_code)]
#[path = "tx028_iq_evaluation.rs"]
mod evaluation_fixture;
#[allow(dead_code)]
#[path = "../src/io_control.rs"]
mod io_control;
#[allow(dead_code)]
#[path = "../src/native.rs"]
mod native;
#[path = "support/tx028_recording.rs"]
mod recording;
#[allow(dead_code)]
#[path = "../src/source.rs"]
mod source;
#[path = "support/tx028_windows.rs"]
mod windows;

use anyhow::{bail, ensure, Context, Result};
use clap::Parser;
use control::CaptureControl;
use rustfft::num_complex::Complex32;
use serde_json::{json, Value};
use source::IqSource;
use std::{
    collections::BTreeMap,
    fs::File,
    os::fd::{AsRawFd, FromRawFd},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use surf_rf::{
    dsp::SpectrumAnalyzer,
    inspection::SignalInspector,
    observation::{EndReason, ObservationTracker, TrackerConfig},
    tx028_decoder::{decode_iq_builtin, decode_iq_evaluation},
};
use windows::{Windows, RATE};

const CENTER: u64 = 304_500_000;
const TARGET: u64 = 303_980_000;
const FFT: usize = 2048;
const BUILTIN_MIN_TRIGGER_DETECTIONS: u64 = 24;

fn select_probe_trigger(
    tracker: &ObservationTracker,
    frame_end: f64,
    target: u64,
    min_detections: u64,
) -> Option<u64> {
    // Publication is throttled to one second, longer than a remote burst.
    // Inspect confirmed tracker state instead, and require a detection in this
    // frame so a stale track cannot trigger after a gap or while another band is active.
    tracker
        .confirmed_snapshots()
        .into_iter()
        .filter(|r| {
            r.last_seen == frame_end
                && r.frequency_hz.abs_diff(target) <= 30_000
                && r.detection_count >= min_detections
        })
        .min_by_key(|r| r.frequency_hz.abs_diff(target))
        .map(|r| r.observation_id)
}

#[derive(Parser)]
struct Args {
    #[arg(long)]
    decoder: PathBuf,
    #[arg(long)]
    lease_fd: Option<i32>,
    /// Retain selected windows in a fresh local directory (explicit opt-in).
    #[arg(long, conflicts_with = "replay_dir")]
    record_dir: Option<PathBuf>,
    /// Decode an existing fixture without opening or acquiring a receiver.
    #[arg(long, conflicts_with_all = ["lease_fd", "hackrf_library"])]
    replay_dir: Option<PathBuf>,
    #[arg(long, default_value_t = 30.0)]
    duration_seconds: f64,
    /// Use rtl_433's built-in decoders on an isolated target channel.
    #[arg(long)]
    builtin_decoders: bool,
    #[arg(long, requires = "builtin_decoders")]
    center_freq_hz: Option<u64>,
    #[arg(long, requires = "builtin_decoders")]
    target_freq_hz: Option<u64>,
    #[arg(long, requires = "builtin_decoders")]
    burst_threshold_db: Option<f32>,
    /// Automated ABI fixture only; the live launcher never supplies this.
    #[arg(long)]
    hackrf_library: Option<PathBuf>,
}

fn emit(value: &Value) -> Result<()> {
    let mut bytes = serde_json::to_vec(value)?;
    ensure!(bytes.len() <= 512 * 1024, "structured report exceeds limit");
    bytes.push(b'\n');
    let control = CaptureControl::new(Some(Duration::from_secs(2)));
    ensure!(
        io_control::write_event(1, &bytes, &control)?,
        "output timed out"
    );
    Ok(())
}

fn decode_window(decoder: &Path, window: &windows::Window, cancelled: &AtomicBool) -> Value {
    let report = decode_iq_evaluation(decoder, &window.iq, RATE, cancelled);
    json!({
        "first_sample":window.first_sample,
        "end_sample_exclusive":window.first_sample + window.iq.len() as u64 / 2,
        "trigger_sample":window.trigger_sample, "trigger_observation_id":window.observation_id,
        "association":"same_capture_window_only_not_confirmed_emitter_or_frequency",
        "input_bytes":window.iq.len(), "decoder":report,
        "input_levels":window.input_levels(),
    })
}

// Reduce a selected full-band window to one 40 kHz channel before a built-in
// decoder sees it. The fixed gain is digital and cannot improve physical SNR.
fn decode_builtin_window(
    decoder: &Path,
    window: &windows::Window,
    center: u64,
    target: u64,
    cancelled: &AtomicBool,
) -> Value {
    let mut inspector = SignalInspector::new(RATE, center, target, 40_000);
    let mut samples = Vec::with_capacity(2048);
    let mut channel = Vec::with_capacity(125_000 / 2);
    for (block, bytes) in window.iq.chunks(4096).enumerate() {
        samples.clear();
        samples.extend(bytes.chunks_exact(2).map(|pair| {
            Complex32::new(
                f32::from(pair[0] as i8) / 128.0,
                f32::from(pair[1] as i8) / 128.0,
            )
        }));
        inspector.push_with_channel(
            &samples,
            window.first_sample + block as u64 * 2048,
            |sample, _| channel.push(sample),
        );
    }
    let peak = channel
        .iter()
        .map(|sample| sample.re.abs().max(sample.im.abs()))
        .fold(0.0_f32, f32::max);
    let gain = if peak > 0.0 {
        (0.75 / peak).min(4096.0)
    } else {
        1.0
    };
    let mut iq = Vec::with_capacity(channel.len() * 2);
    for sample in channel {
        iq.extend(
            [sample.re, sample.im]
                .map(|x| (x * gain * 128.0).round().clamp(-128.0, 127.0) as i8 as u8),
        );
    }
    let inspection = inspector.finish();
    let decoder = decode_iq_builtin(decoder, &iq, 125_000, cancelled);
    json!({
        "first_sample":window.first_sample,
        "end_sample_exclusive":window.first_sample + window.iq.len() as u64 / 2,
        "trigger_observation_id":window.observation_id,
        "association":"same_capture_filtered_channel_window_not_confirmed_emitter",
        "target_hypothesis_hz":target,
        "channel_bandwidth_hz":40_000,
        "channel_sample_rate_hz":125_000,
        "channel_samples":iq.len()/2,
        "digital_amplitude_gain":gain,
        "inspection":{"modulation_guess":inspection.modulation_guess,
            "decision_reason":inspection.decision_reason,
            "amplitude_contrast":inspection.amplitude_contrast},
        "decoder":decoder,
        "full_band_levels":window.input_levels(),
    })
}

fn replay_fixture(decoder: &Path, directory: &Path, cancelled: &AtomicBool) -> Result<Value> {
    let fixture = recording::Fixture::open(directory)?;
    let mut decoded = Vec::with_capacity(fixture.len());
    for index in 0..fixture.len() {
        let window = fixture.read_window(index)?;
        decoded.push(decode_window(decoder, &window, cancelled));
    }
    Ok(json!({
        "schema":"surf.tx028_recorded_replay.v1", "source":"recorded_iq_playback",
        "status":if cancelled.load(Ordering::Relaxed) {"cancelled"} else {"completed"},
        "live_receive":false, "hardware_accessed":false,
        "manifest":directory.join("manifest.json"), "manifest_sha256":fixture.manifest_sha256,
        "original_writer_sha256":fixture.writer_sha256(), "original_capture":fixture.capture(),
        "windows":decoded, "m2_complete":false,
    }))
}

// Save before decoding: a worker failure must not destroy the offline fixture.
// Keep original receiver status/health separate from a recording failure.
fn save_recording(
    recording: Option<&recording::Recording>,
    report: &mut Value,
    windows: &[windows::Window],
) -> bool {
    let Some(recording) = recording else {
        report["iq_recorded"] = json!(false);
        return true;
    };
    match recording.save(report.clone(), windows) {
        Ok(saved) => {
            report["iq_recorded"] = json!(!windows.is_empty());
            report["recording"] = saved;
            true
        }
        Err(_) => {
            report["iq_recorded"] = json!(false);
            report["capture_status"] = report["status"].clone();
            report["status"] = json!("failed");
            report["recording"] = json!({"status":"failed", "complete_manifest_available":false,
                "note":"retained files may be incomplete; no final counters inferred"});
            false
        }
    }
}

fn main() -> Result<()> {
    let args = Args::parse();
    ensure!(args.decoder.is_absolute(), "decoder path must be absolute");
    ensure!(
        !args.builtin_decoders || (args.record_dir.is_none() && args.replay_dir.is_none()),
        "built-in decoder probe is memory-only"
    );
    let center = args.center_freq_hz.unwrap_or(CENTER);
    let target = args.target_freq_hz.unwrap_or(TARGET);
    let threshold = args.burst_threshold_db.unwrap_or(18.0);
    if args.builtin_decoders {
        ensure!(
            args.center_freq_hz.is_some() && args.target_freq_hz.is_some(),
            "center and target required"
        );
        ensure!(
            target.abs_diff(center) >= 100_000 && target.abs_diff(center) <= 3_000_000,
            "target must be inside usable band and away from DC"
        );
        ensure!(
            threshold.is_finite() && (12.0..=30.0).contains(&threshold),
            "invalid detection threshold"
        );
    }
    let _stdout = io_control::NonblockingFd::new(1)?;
    let cancelled = Arc::new(AtomicBool::new(false));
    let signal = cancelled.clone();
    ctrlc::set_handler(move || signal.store(true, Ordering::Relaxed))?;
    // This branch is deliberately before lease validation and every native call.
    if let Some(directory) = &args.replay_dir {
        return emit(&replay_fixture(&args.decoder, directory, &cancelled)?);
    }
    ensure!(
        args.duration_seconds.is_finite()
            && (0.1..=if args.builtin_decoders { 120.0 } else { 30.0 })
                .contains(&args.duration_seconds),
        "capture duration outside bounded range"
    );
    let lease_fd = args.lease_fd.context("inherited receiver lease required")?;
    ensure!(lease_fd > 2, "inherited receiver lease required");
    // The launcher passes the same locked open-file description used by SURF.
    ensure!(
        unsafe { libc::fcntl(lease_fd, libc::F_GETFD) } >= 0,
        "lease descriptor unavailable"
    );
    let lease = unsafe { File::from_raw_fd(lease_fd) };
    ensure!(lease.metadata()?.is_file(), "lease must be a file");
    ensure!(
        unsafe { libc::flock(lease.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0,
        "receiver lease busy"
    );
    let recording = args
        .record_dir
        .as_deref()
        .map(recording::Recording::create)
        .transpose()?;
    let mut analyzer = SpectrumAnalyzer::new(FFT, RATE, center, threshold, 5);
    let mut tracker = ObservationTracker::new(TrackerConfig {
        frequency_tolerance_hz: 7813,
        gap_seconds: 0.150,
        frame_seconds: FFT as f64 / RATE as f64,
        update_seconds: 1.0,
        max_tracks: 64,
        min_detections: 3,
        strong_peak_snr_db: 30.0,
    });
    let mut receiver = match native::NativeSource::open(
        args.hackrf_library.as_deref(),
        center,
        RATE,
        false,
        16,
        20,
    ) {
        Ok(receiver) => receiver,
        Err(_) => {
            let mut report = json!({"schema":if args.builtin_decoders {"surf.survey_decode_probe.v1"} else {"surf.tx028_capture_probe.v1"}, "status":"failed",
                "source":if args.hackrf_library.is_some() {"automated_native_abi_fixture"} else {"hackrf_native"},
                "sample_rate_hz":RATE, "center_freq_hz":center, "sample_flow_verified":false,
                "failure_stage":"receiver_open", "final_receiver_health":null,
                "windows":[], "observations":[], "m2_complete":false});
            save_recording(recording.as_ref(), &mut report, &[]);
            emit(&report)?;
            bail!("receiver open failed; no specific cause inferred");
        }
    };
    let anchor = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64();
    let capture_id = format!(
        "{}-{}-{}",
        if args.builtin_decoders {
            "survey-decode"
        } else {
            "tx028-probe"
        },
        (anchor * 1e6) as u64,
        std::process::id()
    );
    let started = Instant::now();
    let mut samples = vec![Complex32::default(); FFT];
    let mut candidates = Vec::with_capacity(64);
    let mut records = Vec::with_capacity(192);
    let mut retained = BTreeMap::new();
    let mut omitted_observations = 0_u64;
    let mut omitted_regions = 0_u64;
    let mut windows = Windows::default();
    let mut expected_sample = 0;
    let mut processed_samples = 0_u64;
    let mut failure = None;
    // Match the accepted receiver: setup time must not consume the RX budget.
    let mut control = CaptureControl::new(Some(Duration::from_secs_f64(args.duration_seconds)));
    control.cancelled = cancelled.clone();
    while !control.stopped() {
        let frame = match receiver.read_into(&mut samples, &control) {
            Ok(Some(frame)) => frame,
            Ok(None) => break,
            Err(_) => {
                failure = Some("receiving_samples");
                break;
            }
        };
        if processed_samples == 0
            && emit(&json!({"event":"listening", "capture_id":capture_id,
                "sample_flow_verified":true, "duration_seconds":args.duration_seconds}))
            .is_err()
        {
            failure = Some("output");
            break;
        }
        let gap = frame.first_sample != expected_sample;
        expected_sample = frame.first_sample + FFT as u64;
        processed_samples += FFT as u64;
        omitted_regions += analyzer.analyze_regions(&samples, &mut candidates, 64) as u64;
        records.clear();
        let timestamp = anchor + frame.first_sample as f64 / RATE as f64;
        tracker.observe(timestamp, &candidates, gap, &mut records);
        let trigger = if candidates
            .iter()
            .any(|c| c.frequency_hz.abs_diff(target) <= 30_000)
        {
            select_probe_trigger(
                &tracker,
                timestamp + FFT as f64 / RATE as f64,
                target,
                if args.builtin_decoders {
                    BUILTIN_MIN_TRIGGER_DETECTIONS
                } else {
                    1
                },
            )
        } else {
            None
        };
        windows.push(&samples, frame.first_sample, trigger);
        for record in &records {
            if retained.len() < 256 || retained.contains_key(&record.observation_id) {
                retained.insert(record.observation_id, record.clone());
            } else if args.builtin_decoders && record.frequency_hz.abs_diff(target) <= 30_000 {
                if let Some(id) = retained
                    .iter()
                    .find(|(_, r)| r.frequency_hz.abs_diff(target) > 30_000)
                    .map(|(id, _)| *id)
                {
                    retained.remove(&id);
                    retained.insert(record.observation_id, record.clone());
                } else {
                    omitted_observations += 1;
                }
            } else {
                omitted_observations += 1;
            }
        }
    }
    if receiver.stop().is_err() {
        failure = failure.or(Some("stopping_receiver"));
    }
    let receiver_stats = receiver.stats();
    drop(receiver); // No decoder starts until the hardware has been released.
    let capture_elapsed = started.elapsed().as_secs_f64();
    windows.finish();
    records.clear();
    tracker.finish(
        if failure.is_some() {
            EndReason::CaptureError
        } else {
            EndReason::CaptureEnd
        },
        &mut records,
    );
    for record in records {
        if retained.len() < 256 || retained.contains_key(&record.observation_id) {
            retained.insert(record.observation_id, record);
        } else {
            omitted_observations += 1;
        }
    }
    let mut report = json!({
        "schema":if args.builtin_decoders {"surf.survey_decode_probe.v1"} else {"surf.tx028_capture_probe.v1"}, "capture_id":capture_id,
        "source":if args.hackrf_library.is_some() {"automated_native_abi_fixture"} else {"hackrf_native"},
        "status":if failure.is_some() {"failed"} else if cancelled.load(Ordering::Relaxed) {"cancelled"} else {"completed"},
        "failure_stage":failure, "host_utc_anchor":anchor,
        "timing_note":"host UTC anchor plus sample offsets; no hardware UTC or packet timestamp",
        "center_freq_hz":center, "sample_rate_hz":RATE, "target_hypothesis_hz":target,
        "burst_threshold_db":threshold,
        "minimum_trigger_detections":if args.builtin_decoders {BUILTIN_MIN_TRIGGER_DETECTIONS} else {1},
        "rf_amp_enabled":false, "lna_gain_db":16, "vga_gain_db":20,
        "channel_isolated":false, "capture_elapsed_seconds":capture_elapsed,
        "processed_samples":processed_samples, "sample_flow_verified":processed_samples > 0,
        "final_receiver_health":receiver_stats, "drop_accounting":"host_queue_only",
        "sample_discontinuities":windows.gaps,
        "discarded_partial_windows":windows.discarded_partial_windows,
        "skipped_triggers":windows.skipped_triggers,
        "omitted_regions":omitted_regions, "omitted_observation_updates":omitted_observations,
        "observations":retained.into_values().collect::<Vec<_>>(),
        "m2_complete":false,
    });
    let saved = save_recording(recording.as_ref(), &mut report, &windows.completed);
    let decoded: Vec<_> = windows
        .completed
        .iter()
        .map(|window| {
            if args.builtin_decoders {
                decode_builtin_window(&args.decoder, window, center, target, &cancelled)
            } else {
                decode_window(&args.decoder, window, &cancelled)
            }
        })
        .collect();
    report["windows"] = json!(decoded);
    emit(&report)?;
    if failure.is_some() || !saved {
        bail!("capture probe failed; retained partial metadata");
    }
    Ok(())
}

#[cfg(test)]
mod probe_tests {
    use super::*;
    use surf_rf::{dsp::BurstCandidate, event::ModulationGuess};

    #[test]
    fn generic_probe_filters_channel_before_builtin_decoder() {
        use std::os::unix::fs::PermissionsExt;
        let directory =
            std::env::temp_dir().join(format!("surf-generic-probe-test-{}", std::process::id()));
        std::fs::create_dir_all(&directory).unwrap();
        let decoder = directory.join("decoder");
        std::fs::write(
            &decoder,
            format!(
                "#!/bin/sh\nprintf '%s\\n' \"$@\" > '{}'\n/bin/cat >/dev/null\nprintf '%s\\n' '{{\"model\":\"test-sensor\",\"id\":7}}'\n",
                directory.join("args").display()
            ),
        )
        .unwrap();
        std::fs::set_permissions(&decoder, std::fs::Permissions::from_mode(0o700)).unwrap();
        let case = evaluation_fixture::valid("generic-channel", RATE, -562_500.0);
        let window = windows::Window {
            first_sample: 0,
            trigger_sample: 320_000,
            observation_id: 7,
            iq: evaluation_fixture::synthesize(&case),
        };
        let result = decode_builtin_window(
            &decoder,
            &window,
            434_500_000,
            433_937_500,
            &AtomicBool::new(false),
        );
        assert_eq!(result["decoder"]["outcome"], "decoded_candidate");
        assert_eq!(result["decoder"]["records"][0]["id"], 7);
        assert!(result["channel_samples"].as_u64().unwrap() > 0);
        assert_eq!(result["target_hypothesis_hz"], 433_937_500_u64);
        let args = std::fs::read_to_string(directory.join("args")).unwrap();
        assert!(args.contains("-s\n125000\n"));
        std::fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    #[ignore = "requires pinned decoder and a fresh fixture destination; run capture_probe.py prepare"]
    fn recorded_waveform_matches_memory_decode() {
        let decoder = PathBuf::from(std::env::var_os("SURF_TX028_TEST_DECODER").unwrap());
        let directory = PathBuf::from(std::env::var_os("SURF_TX028_TEST_FIXTURE_DIR").unwrap());
        let case = evaluation_fixture::valid("recorded-playback", RATE, -520_000.0);
        let mut iq = evaluation_fixture::synthesize(&case);
        iq.resize(windows::WINDOW_SAMPLES * 2, 0);
        let cancelled = AtomicBool::new(false);
        let windows: Vec<_> = (0..windows::MAX_WINDOWS)
            .map(|index| windows::Window {
                first_sample: index as u64 * 24_000_000,
                trigger_sample: index as u64 * 24_000_000 + 400_000,
                observation_id: index as u64 + 1,
                iq: iq.clone(),
            })
            .collect();
        let mut report = json!({"capture_id":"synthetic-recording-round-trip", "source":"synthetic_fixture",
            "status":"completed", "sample_rate_hz":RATE, "center_freq_hz":CENTER,
            "final_receiver_health":null, "drop_accounting":"not_applicable_synthetic"});
        let recorder = recording::Recording::create(&directory).unwrap();
        assert!(save_recording(Some(&recorder), &mut report, &windows));
        assert_eq!(report["recording"]["sample_bytes"], 24_000_000);
        let expected = decode_window(&decoder, &windows[0], &cancelled);
        assert_eq!(expected["decoder"]["outcome"], "decoded_candidate");
        let replay = replay_fixture(&decoder, &directory, &cancelled).unwrap();
        assert_eq!(replay["hardware_accessed"], false);
        assert_eq!(replay["original_capture"]["source"], "synthetic_fixture");
        for window in replay["windows"].as_array().unwrap() {
            assert_eq!(window["decoder"], expected["decoder"]);
            assert_eq!(window["input_levels"], expected["input_levels"]);
        }
        // A decoder failure leaves the already-committed fixture replayable.
        let failed =
            replay_fixture(&directory.join("missing-decoder"), &directory, &cancelled).unwrap();
        assert_ne!(
            failed["windows"][0]["decoder"]["outcome"],
            "decoded_candidate"
        );
        assert_eq!(
            recording::Fixture::open(&directory).unwrap().len(),
            windows::MAX_WINDOWS
        );
    }

    fn tracker() -> ObservationTracker {
        ObservationTracker::new(TrackerConfig {
            frequency_tolerance_hz: 7813,
            gap_seconds: 0.150,
            frame_seconds: FFT as f64 / RATE as f64,
            update_seconds: 1.0,
            max_tracks: 64,
            min_detections: 3,
            strong_peak_snr_db: 30.0,
        })
    }

    fn candidate(frequency_hz: u64, snr: f32) -> BurstCandidate {
        BurstCandidate {
            frequency_hz,
            power_db: -80.0 + snr,
            noise_floor_db: -80.0,
            bandwidth_hz: 50_000,
            modulation_guess: ModulationGuess::Unknown,
        }
    }

    #[test]
    fn selection_preserves_short_burst_before_periodic_publication() {
        let mut tracker = tracker();
        let mut windows = Windows::default();
        let mut records = Vec::new();
        let samples = vec![Complex32::default(); FFT];
        let signal = [candidate(TARGET, 20.0)];
        let mut published_active = false;
        let mut published_ended = false;
        // The live failure involved ~330 ms bursts, all shorter than the one
        // second publication interval. Exercise that exact lifecycle in memory.
        for frame in 0..2200 {
            let first = frame * FFT as u64;
            let timestamp = 1_700_000_000.0 + first as f64 / RATE as f64;
            records.clear();
            tracker.observe(
                timestamp,
                if frame < 1300 { &signal } else { &[] },
                false,
                &mut records,
            );
            published_active |= records.iter().any(|r| r.end_reason.is_none());
            published_ended |= records
                .iter()
                .any(|r| r.end_reason == Some(EndReason::IdleTimeout));
            windows.push(
                &samples,
                first,
                select_probe_trigger(&tracker, timestamp + FFT as f64 / RATE as f64, TARGET, 1),
            );
        }
        windows.finish();
        assert!(!published_active);
        assert!(published_ended);
        assert_eq!(
            windows.completed.len(),
            1,
            "confirmed short burst must retain an IQ window"
        );
        assert_eq!(windows.completed[0].trigger_sample, 2 * FFT as u64);
        assert_eq!(windows.completed[0].iq.len(), windows::WINDOW_SAMPLES * 2);
        assert_eq!(windows.discarded_partial_windows, 0);
    }

    #[test]
    fn trigger_preserves_confirmation_band_and_freshness_rules() {
        let mut tracker = tracker();
        let mut records = Vec::new();
        let dt = FFT as f64 / RATE as f64;
        for frame in 0..3 {
            let timestamp = 1_700_000_000.0 + frame as f64 * dt;
            tracker.observe(timestamp, &[candidate(TARGET, 20.0)], false, &mut records);
            assert_eq!(
                select_probe_trigger(&tracker, timestamp + dt, TARGET, 1).is_some(),
                frame == 2
            );
        }
        let timestamp = 1_700_000_000.0 + 3.0 * dt;
        tracker.observe(timestamp, &[], false, &mut records);
        assert_eq!(
            select_probe_trigger(&tracker, timestamp + dt, TARGET, 1),
            None
        );
        let timestamp = 1_700_000_000.0 + 4.0 * dt;
        tracker.observe(
            timestamp,
            &[candidate(TARGET + 40_000, 40.0)],
            true,
            &mut records,
        );
        assert_eq!(
            select_probe_trigger(&tracker, timestamp + dt, TARGET, 1),
            None
        );
        let timestamp = 1_700_000_000.0 + 5.0 * dt;
        tracker.observe(timestamp, &[candidate(TARGET, 40.0)], false, &mut records);
        assert!(select_probe_trigger(&tracker, timestamp + dt, TARGET, 1).is_some());
    }

    #[test]
    fn generic_trigger_waits_for_sustained_target_evidence() {
        let target = 433_937_500;
        let mut tracker = tracker();
        let mut records = Vec::new();
        let dt = FFT as f64 / RATE as f64;
        for frame in 0..BUILTIN_MIN_TRIGGER_DETECTIONS {
            let timestamp = 1_700_000_000.0 + frame as f64 * dt;
            records.clear();
            tracker.observe(timestamp, &[candidate(target, 19.0)], false, &mut records);
            let selected = select_probe_trigger(
                &tracker,
                timestamp + dt,
                target,
                BUILTIN_MIN_TRIGGER_DETECTIONS,
            );
            assert_eq!(
                selected.is_some(),
                frame + 1 == BUILTIN_MIN_TRIGGER_DETECTIONS
            );
        }
    }
}

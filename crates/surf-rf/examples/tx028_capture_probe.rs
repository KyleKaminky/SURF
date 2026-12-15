// One explicitly coordinated receive-only probe, with optional local fixtures.
// Only Rust handles sample files and the private decoder pipe. Playback is offline.
// Reuse the accepted receiver modules without changing its binary or CLI.
#[path = "support/burst_structure.rs"]
mod burst_structure;
#[allow(dead_code)]
#[path = "../src/control.rs"]
mod control;
#[path = "support/discovery.rs"]
mod discovery;
#[path = "support/envelope.rs"]
mod envelope;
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

#[path = "support/probe_io.rs"]
mod probe_io;
use anyhow::{bail, ensure, Result};
use clap::Parser;
use control::CaptureControl;
use probe_io::{acquire_lease, emit};
use rustfft::num_complex::Complex32;
use serde_json::{json, Value};
use source::IqSource;
use std::{
    collections::BTreeMap,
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
    observation::{EndReason, ObservationTracker, SignalObservation, TrackerConfig},
    tx028_decoder::{decode_iq_builtin, decode_iq_evaluation},
};
use windows::{Windows, RATE};

const CENTER: u64 = 304_500_000;
const TARGET: u64 = 303_980_000;
const FFT: usize = 2048;
// The 12 dB burst probe can stall for more than eight USB transfers under
// load. Reserve 4 MiB for that process only, still dropping on overflow.
const PROBE_BLOCKS: usize = 16;
const TRACK_TOLERANCE_HZ: u64 = 7_813;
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

// Keep the observation for every selected window, even on the last tracker
// flush or when a busy band has already filled the bounded metadata report.
fn retain_observation(
    retained: &mut BTreeMap<u64, SignalObservation>,
    record: SignalObservation,
    band: Option<(u64, u64)>,
    windows: &Windows,
    omitted: &mut u64,
) {
    if retained.len() >= 256 && !retained.contains_key(&record.observation_id) {
        *omitted += 1;
        let Some((low, high)) = band else { return };
        let priority = |r: &SignalObservation| {
            if windows.selected(r.observation_id) {
                3
            } else if (low..=high).contains(&r.frequency_hz) {
                1 + u8::from(r.detection_count >= BUILTIN_MIN_TRIGGER_DETECTIONS)
            } else {
                0
            }
        };
        let rank = priority(&record);
        if rank == 0 {
            return;
        }
        let Some(id) = retained
            .values()
            .find(|r| priority(r) < rank)
            .map(|r| r.observation_id)
        else {
            return;
        };
        retained.remove(&id);
    }
    retained.insert(record.observation_id, record);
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
    #[arg(long, requires_all = ["builtin_decoders", "discovery_end_hz", "center_freq_hz"],
        conflicts_with_all = ["target_freq_hz", "fan_diagnostics"])]
    discovery_start_hz: Option<u64>,
    #[arg(long, requires = "discovery_start_hz")]
    discovery_end_hz: Option<u64>,
    #[arg(long, requires = "discovery_start_hz", conflicts_with_all = ["lease_fd", "hackrf_library"])]
    discovery_fixture: bool,
    /// Capture repeated onsets within 5 kHz of a prior measurement.
    #[arg(long, requires_all = ["builtin_decoders", "center_freq_hz", "target_freq_hz"],
        conflicts_with_all = ["fan_diagnostics", "sensor_fixture", "discovery_start_hz"])]
    focused: bool,
    /// Reduce the nominal passband to 10 kHz for weak, centered bursts.
    #[arg(long, requires = "focused")]
    narrow_filter: bool,
    /// Test a retained envelope lag, alongside the independent peak search.
    #[arg(long, requires = "focused")]
    check_lag_us: Option<usize>,
    #[arg(long, requires = "focused", conflicts_with_all = ["lease_fd", "hackrf_library"])]
    focused_fixture: bool,
    /// Analyze the channel in memory without starting a decoder worker.
    #[arg(long, requires = "builtin_decoders")]
    observe_only: bool,
    #[arg(long, requires = "builtin_decoders", conflicts_with = "sensor_fixture")]
    fan_diagnostics: bool,
    /// Fixed offline weather sensor control, with no receiver or fixture file.
    #[arg(long, value_enum, requires = "builtin_decoders",
        conflicts_with_all = ["lease_fd", "hackrf_library", "center_freq_hz", "target_freq_hz", "burst_threshold_db"])]
    sensor_fixture: Option<SensorFixture>,
    /// Automated ABI fixture only; the live launcher never supplies this.
    #[arg(long)]
    hackrf_library: Option<PathBuf>,
}

#[derive(Clone, Copy, clap::ValueEnum)]
enum SensorFixture {
    Valid,
    BadChecksum,
}

// One synthetic Acurite Tower frame at -500 kHz. See the pinned rtl_433
// src/devices/acurite.c for field widths, parity and pulse durations.
// Check the same channel filter, quantization and decoder used after reception.
fn sensor_pulses(kind: SensorFixture) -> Vec<std::ops::Range<usize>> {
    let mut frame = [0xc0, 0x2a, 0x44, 0xaa, 0x09, 0x3f, 0x20];
    if matches!(kind, SensorFixture::BadChecksum) {
        frame[6] ^= 1;
    }
    let mut pulses = Vec::with_capacity(60);
    let mut cursor = 40_000 * 8;
    let mut pulse = |high_us: usize, low_us: usize| {
        pulses.push(cursor..cursor + high_us * 8);
        cursor += (high_us + low_us) * 8;
    };
    for _ in 0..4 {
        pulse(620, 596);
    }
    for byte in frame {
        for bit in (0..8).rev() {
            if byte & (1 << bit) == 0 {
                pulse(220, 392);
            } else {
                pulse(408, 204);
            }
        }
    }
    pulses
}

fn sensor_window(kind: SensorFixture) -> windows::Window {
    let mut iq = vec![0; windows::WINDOW_SAMPLES * 2];
    for pulse in sensor_pulses(kind) {
        for sample in pulse {
            let angle = -std::f64::consts::TAU * (sample % 16) as f64 / 16.0;
            iq[2 * sample] = (angle.cos() * 64.0).round() as i8 as u8;
            iq[2 * sample + 1] = (angle.sin() * 64.0).round() as i8 as u8;
        }
    }
    windows::Window {
        first_sample: 0,
        trigger_sample: 320_000,
        observation_id: 0,
        iq,
    }
}

fn sensor_fixture(kind: SensorFixture, decoder: &Path, cancelled: &AtomicBool) -> Value {
    let window = sensor_window(kind);
    let mut decoded = decode_builtin_window(
        decoder,
        &window,
        434_420_000,
        433_920_000,
        Analysis::Standard,
        false,
        cancelled,
    );
    decoded["trigger_observation_id"] = Value::Null;
    decoded["association"] = json!("synthetic_window_only");
    json!({
        "schema":"surf.survey_decode_probe.v1", "source":"simulated",
        "status":if cancelled.load(Ordering::Relaxed) {"cancelled"} else {"completed"},
        "sample_rate_hz":RATE, "center_freq_hz":434_420_000, "target_hypothesis_hz":433_920_000,
        "sample_flow_verified":false, "final_receiver_health":null, "iq_recorded":false,
        "observations":[], "windows":[decoded],
    })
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

enum Analysis {
    Standard,
    Fan,
    Focused {
        trigger_frequency_hz: u64,
        narrow_filter: bool,
        check_lag_us: Option<usize>,
    },
}

// Reduce a selected full-band window to one channel before a built-in
// decoder sees it. The fixed gain is digital and cannot improve physical SNR.
fn decode_builtin_window(
    decoder: &Path,
    window: &windows::Window,
    center: u64,
    target: u64,
    analysis: Analysis,
    observe_only: bool,
    cancelled: &AtomicBool,
) -> Value {
    // The normal 40 kHz passband can also include a 17 kHz-offset neighbor.
    let bandwidth = match analysis {
        Analysis::Focused {
            narrow_filter: true,
            ..
        } => 10_000,
        Analysis::Focused { .. } => 16_000,
        _ => 40_000,
    };
    let mut inspector = SignalInspector::new(RATE, center, target, bandwidth);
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
    let inspection = inspector.finish();
    let mut result = json!({
        "first_sample":window.first_sample,
        "end_sample_exclusive":window.first_sample + window.iq.len() as u64 / 2,
        "trigger_observation_id":window.observation_id,
        "trigger_sample":window.trigger_sample,
        "association":"same_capture_filtered_channel_window_not_confirmed_emitter",
        "target_hypothesis_hz":target,
        "channel_bandwidth_hz":bandwidth,
        "channel_sample_rate_hz":125_000,
        "channel_samples":channel.len(),
        "inspection":{"modulation_guess":inspection.modulation_guess,
            "decision_reason":inspection.decision_reason,
            "amplitude_contrast":inspection.amplitude_contrast},
        "full_band_levels":window.input_levels(),
    });
    if let Analysis::Focused {
        trigger_frequency_hz,
        check_lag_us,
        ..
    } = analysis
    {
        result["trigger_frequency_hz"] = json!(trigger_frequency_hz);
        result["burst_envelope"] = envelope::summarize(&channel);
        result["burst_structure"] = burst_structure::summarize(&channel, bandwidth, check_lag_us);
    }
    if observe_only {
        result["decoder"] = json!({"engine":"rtl_433", "outcome":"not_requested", "records":[]});
        return result;
    }
    let mut iq = Vec::with_capacity(channel.len() * 2);
    for sample in channel {
        iq.extend(
            [sample.re, sample.im]
                .map(|x| (x * gain * 128.0).round().clamp(-128.0, 127.0) as i8 as u8),
        );
    }
    result["digital_amplitude_gain"] = json!(gain);
    result["decoder"] = json!(decode_iq_builtin(decoder, &iq, 125_000, cancelled));
    if matches!(analysis, Analysis::Fan) {
        result["pulse_analysis"] = json!(surf_rf::tx028_decoder::diagnose_channel_iq(
            decoder, &iq, cancelled
        ));
    }
    result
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
    let discovery_band = args.discovery_start_hz.zip(args.discovery_end_hz);
    let simulated = args.discovery_fixture || args.focused_fixture;
    if let Some(lag) = args.check_lag_us {
        ensure!(
            (4096..=80_000).contains(&lag) && lag % 64 == 0,
            "invalid envelope lag"
        );
    }
    ensure!(
        !args.observe_only || args.focused || discovery_band.is_some(),
        "observation only requires focused or discovery selection"
    );
    if let Some(band) = discovery_band {
        discovery::Selection::validate(band, center)?;
        ensure!(
            !args.discovery_fixture
                || (band == discovery::FIXTURE_BAND
                    && center == discovery::FIXTURE_CENTER
                    && args.duration_seconds == 2.0),
            "unexpected simulation settings"
        );
    } else if args.builtin_decoders && args.sensor_fixture.is_none() {
        ensure!(
            args.center_freq_hz.is_some() && args.target_freq_hz.is_some(),
            "center and target required"
        );
        ensure!(
            target.abs_diff(center) >= 100_000 && target.abs_diff(center) <= 3_000_000,
            "target must be inside usable band and away from DC"
        );
        ensure!(
            !args.focused
                || ((1_020_000..=5_999_980_000).contains(&target)
                    && (1_000_000..=6_000_000_000).contains(&center)),
            "focused channel outside usable range"
        );
        ensure!(
            !args.focused_fixture
                || (target == 433_920_000
                    && center == discovery::FIXTURE_CENTER
                    && args.duration_seconds == 2.0),
            "unexpected simulation settings"
        );
        ensure!(
            !args.fan_diagnostics
                || (center == CENTER
                    && target == TARGET
                    && (5.0..=60.0).contains(&args.duration_seconds)),
            "unexpected fan settings"
        );
    }
    if args.builtin_decoders {
        ensure!(
            threshold.is_finite() && (12.0..=30.0).contains(&threshold),
            "invalid detection threshold"
        );
    }
    let _stdout = io_control::NonblockingFd::new(1)?;
    let cancelled = Arc::new(AtomicBool::new(false));
    let signal = cancelled.clone();
    ctrlc::set_handler(move || signal.store(true, Ordering::Relaxed))?;
    if let Some(kind) = args.sensor_fixture {
        return emit(&sensor_fixture(kind, &args.decoder, &cancelled));
    }
    // This branch is deliberately before lease validation and every native call.
    if let Some(directory) = &args.replay_dir {
        return emit(&replay_fixture(&args.decoder, directory, &cancelled)?);
    }
    let range = if discovery_band.is_some() {
        1.0..=300.0
    } else if args.builtin_decoders {
        0.1..=120.0
    } else {
        0.1..=30.0
    };
    ensure!(
        args.duration_seconds.is_finite() && range.contains(&args.duration_seconds),
        "capture duration outside bounded range"
    );
    let _lease = if simulated {
        None
    } else {
        Some(acquire_lease(args.lease_fd)?)
    };
    let recording = args
        .record_dir
        .as_deref()
        .map(recording::Recording::create)
        .transpose()?;
    let mut analyzer = SpectrumAnalyzer::new(FFT, RATE, center, threshold, 5);
    let mut tracker = ObservationTracker::new(TrackerConfig {
        frequency_tolerance_hz: TRACK_TOLERANCE_HZ,
        gap_seconds: 0.150,
        frame_seconds: FFT as f64 / RATE as f64,
        update_seconds: 1.0,
        max_tracks: 64,
        min_detections: 3,
        strong_peak_snr_db: 30.0,
    });
    let mut receiver: Box<dyn IqSource> = if simulated {
        Box::new(discovery::Fixture::new())
    } else {
        match native::NativeSource::open_with_pool(
            args.hackrf_library.as_deref(),
            center,
            RATE,
            false,
            16,
            20,
            PROBE_BLOCKS,
        ) {
            Ok(receiver) => Box::new(receiver),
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
    let mut selection = discovery::Selection::new(args.focused);
    let selection_band = discovery_band.or_else(|| {
        args.focused.then(|| {
            let tolerance = discovery::FOCUS_TOLERANCE_HZ;
            (target - tolerance, target + tolerance)
        })
    });
    let priority_band = selection_band.or_else(|| {
        args.builtin_decoders
            .then_some((target.saturating_sub(30_000), target.saturating_add(30_000)))
    });
    let mut expected_sample = 0;
    let mut segment_start = anchor;
    let mut processed_samples = 0_u64;
    let mut failure = None;
    // Match the accepted receiver: setup time must not consume the RX budget.
    let mut control = CaptureControl::new(Some(Duration::from_secs_f64(if simulated {
        10.0
    } else {
        args.duration_seconds
    })));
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
        if gap {
            segment_start = timestamp;
        }
        tracker.observe(timestamp, &candidates, gap, &mut records);
        let mut chosen = None;
        let trigger = if let Some(band) = selection_band {
            // Current peak and track mean can sit on opposite sides of
            // the fixed anchor. Only the mean determines band membership.
            let margin = 2 * TRACK_TOLERANCE_HZ;
            if candidates
                .iter()
                .any(|c| (band.0 - margin..=band.1 + margin).contains(&c.frequency_hz))
            {
                chosen = selection.choose(
                    &tracker,
                    timestamp + FFT as f64 / RATE as f64,
                    segment_start,
                    band,
                );
            }
            chosen.as_ref().map(|r| r.observation_id)
        } else if candidates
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
        if selection_band.is_some() && (chosen.is_some() || gap) {
            selection.update(&windows, chosen);
        }
        for record in records.drain(..) {
            retain_observation(
                &mut retained,
                record,
                priority_band,
                &windows,
                &mut omitted_observations,
            );
        }
    }
    if simulated && !cancelled.load(Ordering::Relaxed) && processed_samples < 2 * u64::from(RATE) {
        failure = failure.or(Some("fixture_timeout"));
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
        retain_observation(
            &mut retained,
            record,
            priority_band,
            &windows,
            &mut omitted_observations,
        );
    }
    let mut report = json!({
        "schema":if args.builtin_decoders {"surf.survey_decode_probe.v1"} else {"surf.tx028_capture_probe.v1"}, "capture_id":capture_id,
        "source":if args.hackrf_library.is_some() {"automated_native_abi_fixture"} else {"hackrf_native"},
        "status":if failure.is_some() {"failed"} else if cancelled.load(Ordering::Relaxed) {"cancelled"} else {"completed"},
        "failure_stage":failure, "host_utc_anchor":anchor,
        "timing_note":"host UTC anchor plus sample offsets; no hardware UTC or packet timestamp",
        "center_freq_hz":center, "sample_rate_hz":RATE, "target_hypothesis_hz":target,
        "burst_threshold_db":threshold,
        "minimum_trigger_detections":if args.builtin_decoders {selection.min_detections()} else {1},
        "rf_amp_enabled":false, "lna_gain_db":16, "vga_gain_db":20,
        "channel_isolated":false, "capture_elapsed_seconds":capture_elapsed,
        "processed_samples":processed_samples, "sample_flow_verified":processed_samples > 0,
        "final_receiver_health":receiver_stats, "drop_accounting":"host_queue_only",
        "sample_discontinuities":windows.gaps,
        "discarded_partial_windows":windows.discarded_partial_windows,
        "skipped_triggers":windows.skipped_triggers + selection.skipped(),
        "omitted_regions":omitted_regions, "omitted_observation_updates":omitted_observations,
        "observations":retained.into_values().collect::<Vec<_>>(),
        "m2_complete":false,
    });
    if let Some((low, high)) = discovery_band {
        report["target_hypothesis_hz"] = Value::Null;
        report["discovery_start_hz"] = json!(low);
        report["discovery_end_hz"] = json!(high);
    }
    if args.focused {
        report["trigger_tolerance_hz"] = json!(discovery::FOCUS_TOLERANCE_HZ);
        report["narrow_filter"] = json!(args.narrow_filter);
    }
    if args.observe_only {
        report["observe_only"] = json!(true);
    }
    if selection_band.is_some() {
        report["selection"] = json!(selection);
        report["selection"]["busy_or_full_skips"] = json!(windows.skipped_triggers);
        report["track_capacity_evictions"] = json!(tracker.capacity_evictions);
        report["confirmed_tracks"] = json!(tracker.confirmed_tracks);
        report["suppressed_tracks"] = json!(tracker.suppressed_tracks);
        if simulated {
            report["source"] = json!("simulated");
            report["final_receiver_health"] = Value::Null;
            report["drop_accounting"] = json!("unavailable");
            report["lna_gain_db"] = Value::Null;
            report["vga_gain_db"] = Value::Null;
        }
    }
    let saved = save_recording(recording.as_ref(), &mut report, &windows.completed);
    let decoded: Vec<_> = windows
        .completed
        .iter()
        .map(|window| {
            if args.builtin_decoders {
                let frequency = if discovery_band.is_some() {
                    selection
                        .frequency(window.observation_id)
                        .expect("selected channel")
                } else {
                    target
                };
                let analysis = if args.focused {
                    let trigger_frequency_hz = selection
                        .frequency(window.observation_id)
                        .expect("focused trigger");
                    Analysis::Focused {
                        trigger_frequency_hz,
                        narrow_filter: args.narrow_filter,
                        check_lag_us: args.check_lag_us,
                    }
                } else if args.fan_diagnostics {
                    Analysis::Fan
                } else {
                    Analysis::Standard
                };
                decode_builtin_window(
                    &args.decoder,
                    window,
                    center,
                    frequency,
                    analysis,
                    args.observe_only,
                    &cancelled,
                )
            } else {
                decode_window(&args.decoder, window, &cancelled)
            }
        })
        .collect();
    report["windows"] = json!(decoded);
    if failure.is_none() && saved && cancelled.load(Ordering::Relaxed) {
        report["status"] = json!("cancelled");
    }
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
            Analysis::Standard,
            false,
            &AtomicBool::new(false),
        );
        assert_eq!(result["decoder"]["outcome"], "decoded_candidate");
        assert_eq!(result["decoder"]["records"][0]["id"], 7);
        assert!(result["channel_samples"].as_u64().unwrap() > 0);
        assert_eq!(result["target_hypothesis_hz"], 433_937_500_u64);
        let args = std::fs::read_to_string(directory.join("args")).unwrap();
        assert!(args.contains("-s\n125000\n"));
        std::fs::remove_file(directory.join("args")).unwrap();
        let focused = decode_builtin_window(
            &decoder,
            &sensor_window(SensorFixture::Valid),
            434_420_000,
            433_920_000,
            Analysis::Focused {
                trigger_frequency_hz: 433_919_000,
                narrow_filter: false,
                check_lag_us: None,
            },
            true,
            &AtomicBool::new(false),
        );
        assert_eq!(focused["decoder"]["outcome"], "not_requested");
        assert!(
            !directory.join("args").exists(),
            "observe-only must not invoke worker"
        );
        assert_eq!(focused["channel_bandwidth_hz"], 16_000);
        assert_eq!(focused["trigger_frequency_hz"], 433_919_000);
        assert_eq!(focused["target_hypothesis_hz"], 433_920_000);
        assert_eq!(focused["burst_envelope"]["pulse_count"], 60);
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
            frequency_tolerance_hz: TRACK_TOLERANCE_HZ,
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
    fn discovery_requires_a_single_tuning_clear_of_dc_and_edges() {
        let band = (433_050_000, 434_790_000);
        assert!(discovery::Selection::validate(band, 434_920_000).is_ok());
        assert!(discovery::Selection::validate(band, 432_920_000).is_ok());
        for center in [433_920_000, 434_919_999, 436_000_000] {
            assert!(discovery::Selection::validate(band, center).is_err());
        }
    }

    #[test]
    fn discovery_selects_once_with_measured_onset_and_strongest_in_band_peak() {
        let dt = FFT as f64 / RATE as f64;
        let band = (TARGET - 50_000, TARGET + 50_000);
        let signals = [
            candidate(TARGET, 20.0),
            candidate(TARGET + 40_000, 25.0),
            candidate(TARGET + 80_000, 35.0),
        ];
        for (onset, spacing, expected) in [
            (1.0, dt, "startup_skips"),
            (1.01, 0.002, "sparse_skips"),
            (1.01, dt, "simultaneous_skips"),
        ] {
            let mut tracker = tracker();
            let mut selection = discovery::Selection::default();
            for frame in 1..=BUILTIN_MIN_TRIGGER_DETECTIONS + 2 {
                let when = onset + (frame - 1) as f64 * spacing;
                tracker.observe(when, &signals, false, &mut vec![]);
                let chosen = selection.choose(&tracker, when + dt, 1.0, band);
                if frame == BUILTIN_MIN_TRIGGER_DETECTIONS && expected == "simultaneous_skips" {
                    assert_eq!(chosen.unwrap().frequency_hz, TARGET + 40_000);
                } else {
                    assert!(chosen.is_none());
                }
            }
            let counts = json!(selection);
            assert_eq!(counts["qualifying_tracks"], 2);
            assert_eq!(
                counts[expected],
                if expected == "simultaneous_skips" {
                    1
                } else {
                    2
                }
            );
        }
    }

    #[test]
    fn focused_gate_collects_sparse_repeats_and_rejects_a_stronger_neighbor() {
        let dt = FFT as f64 / RATE as f64;
        let target = 433_959_000;
        let band = (
            target - discovery::FOCUS_TOLERANCE_HZ,
            target + discovery::FOCUS_TOLERANCE_HZ,
        );
        let mut selection = discovery::Selection::new(true);
        let mut tracker = tracker();
        let mut windows = Windows::default();
        let mut selected = Vec::new();
        let mut records = Vec::new();
        // Each burst reaches five hits in 24.8 ms but 24 hits only after
        // 141 ms. The +17 kHz neighbor would pass the ordinary probe gate.
        let signals = [
            candidate(target + 17_000, 40.0),
            candidate(target - 700, 13.0),
        ];
        let samples = vec![Complex32::default(); FFT];
        for i in 0..4 * 2000 {
            let time = 1.0 + i as f64 * dt;
            let burst = i % 2000;
            let hit = (24..=24 * 24).contains(&burst) && burst % 24 == 0;
            tracker.observe(time, if hit { &signals } else { &[] }, false, &mut records);
            let chosen = selection.choose(&tracker, time + dt, 1.0, band);
            let id = chosen.as_ref().map(|record| record.observation_id);
            windows.push(&samples, i * FFT as u64, id);
            if let Some(record) = chosen {
                assert_eq!(burst, 5 * 24);
                assert_eq!(record.frequency_hz, target - 700);
                selected.push(record.observation_id);
                selection.update(&windows, Some(record));
            }
        }
        assert_eq!(selected.len(), 4);
        assert_eq!(windows.completed.len(), 3);
        for &id in &selected[..3] {
            assert_eq!(selection.frequency(id), Some(target - 700));
        }
        assert_eq!(windows.skipped_triggers, 1);
        assert_eq!(selection.skipped(), 0);
    }

    #[test]
    fn focused_gate_applies_frequency_pretrigger_and_segment_limits() {
        let dt = FFT as f64 / RATE as f64;
        let band = (
            TARGET - discovery::FOCUS_TOLERANCE_HZ,
            TARGET + discovery::FOCUS_TOLERANCE_HZ,
        );
        for (offset, onset, spacing, expected, skipped) in [
            (5_000, 1.010, 0.009, true, 0),
            (5_001, 1.010, 0.009, false, 0),
            (0, 1.000, 0.001, false, 1),
            (0, 1.010, 0.010, false, 1),
        ] {
            let mut tracker = tracker();
            let mut selection = discovery::Selection::new(true);
            for i in 0..7 {
                let time = onset + i as f64 * spacing;
                tracker.observe(time, &[candidate(TARGET + offset, 30.)], false, &mut vec![]);
                let chosen = selection.choose(&tracker, time + dt, 1.0, band);
                assert_eq!(chosen.is_some(), expected && i == 4);
            }
            assert_eq!(selection.skipped(), skipped);
        }
    }

    #[test]
    fn saturated_report_retains_triggers_over_other_target_tracks() {
        let mut tracker = tracker();
        tracker.observe(1.0, &[candidate(TARGET, 40.0)], false, &mut vec![]);
        let mut record = tracker.confirmed_snapshots().pop().unwrap();
        let mut windows = Windows::default();
        let mut retained = BTreeMap::new();
        let mut omitted = 0;
        for id in 1..=256 {
            record.observation_id = id;
            retained.insert(id, record.clone());
        }
        windows.push(&[Complex32::default()], 0, Some(257));
        for id in [257, 258] {
            record.observation_id = id;
            retain_observation(
                &mut retained,
                record.clone(),
                Some((TARGET - 30_000, TARGET + 30_000)),
                &windows,
                &mut omitted,
            );
        }
        assert_eq!(omitted, 2);
        assert_eq!(retained.len(), 256);
        assert!(retained.contains_key(&257));
        assert!(!retained.contains_key(&258));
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

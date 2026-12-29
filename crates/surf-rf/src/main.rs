mod amc;
mod config;
mod control;
mod io_control;
mod native;
mod source;
mod sweep_runner;

use anyhow::{Context, Result};
use clap::Parser;
use config::{Cli, OutputKind, SourceKind};
use control::CaptureControl;
use io_control::{write_event, NonblockingFd};
use native::{NativeSource, ReceiverProbe};
use rustfft::num_complex::Complex32;
use source::{HackrfCliSource, IqSource, SimulatedInspectionKind, SimulatedSource};
use std::{
    io::{self, Write},
    os::fd::AsRawFd,
    sync::atomic::Ordering,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use surf_rf::{
    dsp::{BurstTracker, SpectrumAnalyzer},
    event::RfEvent,
    inspection::SignalInspector,
    observation::{EndReason, ObservationTracker, SignalObservation, TrackerConfig},
    sweep::SweepPlan,
    wide_inspection::{LiveRow, LiveWaterfall, WideSpectralInspector},
};

const MAX_TRACKS: usize = 64;

#[derive(serde::Serialize)]
struct LiveRecord<'a> {
    schema_version: &'static str,
    capture_id: &'a str,
    source: &'a str,
    dropped_samples: u64,
    invalid_transfers: u64,
    #[serde(flatten)]
    row: LiveRow,
}

// A slow display must never stall RX. POSIX guarantees atomic pipe writes
// at this size even on macOS. Missing rows are visible from their indices.
fn try_preview(record: &LiveRecord<'_>, json: &mut Vec<u8>, fd: i32) -> Result<()> {
    json.clear();
    serde_json::to_writer(&mut *json, record)?;
    json.push(b'\n');
    anyhow::ensure!(json.len() <= 512, "oversized waterfall row");
    // SAFETY: fd is the nonblocking stdout descriptor. The slice lives
    // through the syscall. No buffered output is mixed with these writes.
    let sent = unsafe { libc::write(fd, json.as_ptr().cast(), json.len()) };
    if sent < 0 {
        let error = io::Error::last_os_error();
        if matches!(
            error.kind(),
            io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
        ) {
            return Ok(());
        }
        return Err(error.into());
    }
    anyhow::ensure!(sent as usize == json.len(), "partial waterfall row");
    Ok(())
}

#[derive(serde::Serialize)]
struct ObservationRecord<'a> {
    capture_id: &'a str,
    source: &'a str,
    #[serde(flatten)]
    observation: &'a SignalObservation,
}

fn write_json(
    value: &impl serde::Serialize,
    json: &mut Vec<u8>,
    fd: i32,
    control: &CaptureControl,
) -> Result<bool> {
    json.clear();
    serde_json::to_writer(&mut *json, value)?;
    json.push(b'\n');
    match write_event(fd, json, control) {
        Ok(written) => Ok(written),
        Err(error) if error.kind() == io::ErrorKind::BrokenPipe => Ok(false),
        Err(error) => Err(error.into()),
    }
}

fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter("surf_rf=info,warn")
        .with_writer(io::stderr)
        .init();
    let cli = Cli::parse();
    validate_cli(&cli)?;
    if matches!(cli.output, OutputKind::ReceiverCheck) {
        let probe = match cli.source {
            SourceKind::HackrfNative => ReceiverProbe::native(cli.hackrf_library.as_deref()),
            SourceKind::Simulated => ReceiverProbe::simulated(),
            SourceKind::Hackrf => {
                anyhow::bail!("receiver check requires native or simulated source")
            }
        };
        writeln!(io::stdout().lock(), "{}", serde_json::to_string(&probe)?)?;
        return Ok(());
    }
    let cancelled = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let signal_flag = cancelled.clone();
    ctrlc::set_handler(move || signal_flag.store(true, Ordering::Relaxed))?;
    if matches!(cli.output, OutputKind::Sweep) {
        return sweep_runner::run(&cli, cancelled);
    }

    let mut analyzer = SpectrumAnalyzer::new(
        cli.fft_size,
        cli.sample_rate_hz,
        cli.center_freq_hz,
        cli.burst_threshold_db,
        cli.dc_suppression_bins,
    );
    let mut samples = vec![Complex32::default(); cli.fft_size];
    let mut tracker = BurstTracker::new(
        (cli.sample_rate_hz as u64 / cli.fft_size as u64) * 4,
        cli.fft_size as f64 / cli.sample_rate_hz as f64,
    );
    let mut observations = ObservationTracker::new(TrackerConfig {
        frequency_tolerance_hz: cli.observation_tolerance_hz.unwrap_or_else(|| {
            (2.0 * cli.sample_rate_hz as f64 / cli.fft_size as f64).ceil() as u64
        }),
        gap_seconds: cli.observation_gap_ms / 1000.0,
        frame_seconds: cli.fft_size as f64 / cli.sample_rate_hz as f64,
        update_seconds: 1.0,
        max_tracks: MAX_TRACKS,
        min_detections: cli.observation_min_detections,
        strong_peak_snr_db: cli.observation_confirm_snr_db,
    });
    let mut candidates = Vec::with_capacity(MAX_TRACKS);
    let mut records = Vec::with_capacity(MAX_TRACKS * 3);
    let mut amc =
        if matches!(cli.output, OutputKind::Observations) && cli.duration_seconds.is_some() {
            amc::Selection::configured(cli.sample_rate_hz, cli.center_freq_hz)
        } else {
            None
        };
    let mut inspector = cli.inspect_frequency_hz.map(|frequency| {
        SignalInspector::new(
            cli.sample_rate_hz,
            cli.center_freq_hz,
            frequency,
            cli.inspect_bandwidth_hz,
        )
    });
    let mut wide_inspector = cli.wide_frequency_hz.map(|frequency| {
        WideSpectralInspector::new(
            cli.sample_rate_hz,
            cli.center_freq_hz,
            frequency,
            cli.wide_span_hz,
            cli.fft_size,
        )
        .with_waterfall()
    });
    // A fast simulator can place the selected inspection window beyond the
    // requested duration. Also bound sample time, to within one FFT frame.
    let mut frame_limit = cli.frames.unwrap_or(u64::MAX);
    if (wide_inspector.is_some() || inspector.is_some())
        && matches!(cli.source, SourceKind::Simulated)
    {
        let duration = cli.duration_seconds.expect("validated inspection duration");
        let frames = (duration * cli.sample_rate_hz as f64 / cli.fft_size as f64).ceil();
        frame_limit = frame_limit.min(frames as u64);
    }
    let stdout = io::stdout();
    let output = stdout.lock();
    let fd = output.as_raw_fd();
    let _stdout_flags = NonblockingFd::new(fd)?;

    let mut source: Box<dyn IqSource> = match cli.source {
        SourceKind::Simulated => Box::new(if let Some(frequency) = cli.wide_frequency_hz {
            SimulatedSource::for_wide_inspection(
                cli.sample_rate_hz,
                (frequency as f64 - cli.center_freq_hz as f64) as f32,
            )
        } else if let Some(frequency) = cli.inspect_frequency_hz {
            SimulatedSource::for_inspection(
                cli.sample_rate_hz,
                (frequency as f64 - cli.center_freq_hz as f64) as f32,
                cli.simulated_inspection_kind
                    .unwrap_or(SimulatedInspectionKind::Ook),
            )
        } else {
            SimulatedSource::new(cli.sample_rate_hz)
        }),
        SourceKind::Hackrf => Box::new(
            HackrfCliSource::spawn(
                &cli.hackrf_transfer_path,
                cli.center_freq_hz,
                cli.sample_rate_hz,
                cli.amp_enable,
                cli.lna_gain_db,
                cli.vga_gain_db,
            )
            .context("initializing HackRF CLI source")?,
        ),
        SourceKind::HackrfNative => Box::new(NativeSource::open(
            cli.hackrf_library.as_deref(),
            cli.center_freq_hz,
            cli.sample_rate_hz,
            cli.amp_enable,
            cli.lna_gain_db,
            cli.vga_gain_db,
        )?),
    };
    // Host UTC anchor plus sample position; not a hardware timestamp. Sample
    // indices include observed queue drops so processing lag does not stretch RF time.
    let anchor_time = SystemTime::now().duration_since(UNIX_EPOCH)?;
    let anchor = anchor_time.as_secs_f64();
    let capture_id = format!("{}-{}", anchor_time.as_nanos(), std::process::id());
    let source_name = source.name();
    let started = Instant::now();
    let mut control = CaptureControl::new(cli.duration_seconds.map(Duration::from_secs_f64));
    control.cancelled = cancelled;
    let mut frame_count = 0_u64;
    let mut event_count = 0_u64;
    let mut observation_count = 0_u64;
    let mut omitted_regions = 0_u64;
    let mut output_open = true;
    let mut discontinuities = 0_u64;
    let mut expected_sample = 0;
    let mut json = Vec::with_capacity(1024);
    let mut live = cli.live_waterfall.then(LiveWaterfall::default);

    let outcome = (|| -> Result<()> {
        while !control.stopped() && frame_count < frame_limit {
            let Some(frame) = source
                .read_into(&mut samples, &control)
                .context("receiving IQ")?
            else {
                break;
            };
            let sample_gap = frame.first_sample != expected_sample;
            if sample_gap {
                discontinuities += 1;
                tracker.reset();
            }
            expected_sample = frame.first_sample + samples.len() as u64;
            let timestamp = anchor + frame.first_sample as f64 / cli.sample_rate_hz as f64;
            frame_count += 1;
            if let Some(inspector) = &mut inspector {
                inspector.push(&samples, frame.first_sample);
                continue;
            }
            if let Some(inspector) = &mut wide_inspector {
                if let Some(live) = &mut live {
                    if let Some(row) = inspector.push_live(&samples, frame.first_sample, live) {
                        let stats = source.stats();
                        try_preview(
                            &LiveRecord {
                                schema_version: "surf.waterfall_row.v1",
                                capture_id: &capture_id,
                                source: source_name,
                                dropped_samples: stats.dropped_samples,
                                invalid_transfers: stats.invalid_transfers,
                                row,
                            },
                            &mut json,
                            fd,
                        )?;
                    }
                    if matches!(cli.source, SourceKind::Simulated) && frame_count % 32 == 0 {
                        let elapsed = expected_sample as f64 / cli.sample_rate_hz as f64;
                        let pace =
                            Duration::from_secs_f64(elapsed).saturating_sub(started.elapsed());
                        std::thread::sleep(pace);
                    }
                } else {
                    inspector.push(&samples, frame.first_sample);
                }
                continue;
            }
            if matches!(cli.output, OutputKind::Observations) {
                omitted_regions +=
                    analyzer.analyze_regions(&samples, &mut candidates, MAX_TRACKS) as u64;
                records.clear();
                observations.observe(timestamp, &candidates, sample_gap, &mut records);
                if let Some(selection) = &mut amc {
                    selection.push(&observations, timestamp, &samples);
                }
                for observation in &records {
                    output_open = false;
                    if !write_json(
                        &ObservationRecord {
                            capture_id: &capture_id,
                            source: source_name,
                            observation,
                        },
                        &mut json,
                        fd,
                        &control,
                    )? {
                        return Ok(());
                    }
                    output_open = true;
                    observation_count += 1;
                }
                continue;
            }
            let snapshot = analyzer.analyze(&samples, timestamp);
            let duration = tracker.duration_ms(&snapshot);
            if let Some(candidate) = snapshot.candidate {
                let event = RfEvent {
                    schema_version: "surf.rf_event.v1",
                    frequency_hz: candidate.frequency_hz,
                    timestamp,
                    power_db: candidate.power_db,
                    noise_floor_db: candidate.noise_floor_db,
                    bandwidth_hz: candidate.bandwidth_hz,
                    burst_detected: true,
                    burst_duration_ms: duration.unwrap_or_default(),
                    modulation_guess: candidate.modulation_guess,
                    source: source.name().to_owned(),
                };
                output_open = false;
                if !write_json(&event, &mut json, fd, &control)? {
                    break;
                }
                output_open = true;
                event_count += 1;
            }
        }
        Ok(())
    })();
    let stopped = source.stop().context("stopping receiver");
    let mut outcome = outcome.and(stopped);
    let stats = source.stats();
    drop(source);
    if let Some(inspector) = inspector {
        let mut report = serde_json::to_value(inspector.finish())?;
        report["capture_id"] = serde_json::json!(capture_id);
        report["source"] = serde_json::json!(source_name);
        if outcome.is_err() {
            report["modulation_guess"] = serde_json::json!("UNKNOWN");
            report["decision_reason"] = serde_json::json!("capture_error");
            report["carrier_estimate_valid"] = serde_json::json!(false);
        }
        let flush = CaptureControl::new(Some(Duration::from_millis(250)));
        output_open = write_json(&report, &mut json, fd, &flush)?;
    }
    if let Some(inspector) = wide_inspector {
        let receiver_healthy =
            outcome.is_ok() && stats.dropped_samples == 0 && stats.invalid_transfers == 0;
        let mut report = serde_json::to_value(inspector.finish(anchor, receiver_healthy))?;
        report["capture_id"] = serde_json::json!(capture_id);
        report["source"] = serde_json::json!(source_name);
        let flush = CaptureControl::new(Some(Duration::from_millis(250)));
        output_open = write_json(&report, &mut json, fd, &flush)?;
    }
    let mut unwritten_final_observations = 0;
    if matches!(cli.output, OutputKind::Observations) {
        records.clear();
        observations.finish(
            if outcome.is_err() {
                EndReason::CaptureError
            } else {
                EndReason::CaptureEnd
            },
            &mut records,
        );
        // RX is stopped. Give final summaries a single bounded flush budget, even
        // after cancellation; never append after a potentially partial JSON write.
        let flush = CaptureControl::new(Some(Duration::from_millis(250)));
        unwritten_final_observations = records.len();
        for observation in &records {
            if !output_open {
                break;
            }
            match write_json(
                &ObservationRecord {
                    capture_id: &capture_id,
                    source: source_name,
                    observation,
                },
                &mut json,
                fd,
                &flush,
            ) {
                Ok(true) => {
                    observation_count += 1;
                    unwritten_final_observations -= 1;
                }
                Ok(false) => {
                    output_open = false;
                }
                Err(error) => {
                    output_open = false;
                    outcome = outcome.and(Err(error));
                }
            }
        }
    }
    let elapsed_seconds = started.elapsed().as_secs_f64();
    if let Some(selection) = amc {
        if outcome.is_ok()
            && output_open
            && discontinuities == 0
            && stats.dropped_samples == 0
            && stats.invalid_transfers == 0
        {
            // Optional enrichment cannot change acquisition health or its timing.
            let _ = selection.deliver(&control);
        }
    }
    eprintln!(
        "{}",
        serde_json::json!({
            "type": "capture_summary", "backend": format!("{:?}", cli.source),
            "processed_frames": frame_count, "processed_samples": frame_count * cli.fft_size as u64,
            "emitted_events": event_count, "elapsed_seconds": elapsed_seconds,
            "capture_id": capture_id, "output": format!("{:?}", cli.output),
            "emitted_observations": observation_count, "omitted_regions": omitted_regions,
            "track_capacity_evictions": observations.capacity_evictions,
            "confirmed_tracks": observations.confirmed_tracks,
            "suppressed_tracks": observations.suppressed_tracks,
            "suppressed_detections": observations.suppressed_detections,
            "observation_confirmation": if matches!(cli.output, OutputKind::Observations) {
                Some(serde_json::json!({"min_detections": cli.observation_min_detections,
                    "strong_peak_snr_db": cli.observation_confirm_snr_db}))
            } else { None },
            "unwritten_final_observations": unwritten_final_observations,
            "output_incomplete": !output_open,
            "sample_discontinuities": discontinuities, "receiver": stats,
            "status": if outcome.is_err() { "failed" } else if control.cancelled.load(Ordering::Relaxed) { "cancelled" } else { "completed" },
            "drop_accounting": if matches!(cli.source, SourceKind::HackrfNative) { "host_queue_only" } else { "unavailable" },
        })
    );
    outcome
}

fn validate_cli(cli: &Cli) -> Result<()> {
    anyhow::ensure!(
        !cli.live_waterfall || matches!(cli.output, OutputKind::WideInspection),
        "live waterfall requires wide inspection output"
    );
    anyhow::ensure!(
        cli.simulated_inspection_kind.is_none()
            || (matches!(cli.source, SourceKind::Simulated)
                && matches!(cli.output, OutputKind::Inspection)),
        "synthetic fixture selection requires simulated inspection output"
    );
    let sweeping = matches!(cli.output, OutputKind::Sweep);
    anyhow::ensure!(
        sweeping == (cli.sweep_start_hz.is_some() && cli.sweep_end_hz.is_some()),
        "sweep output requires --sweep-start-hz and --sweep-end-hz"
    );
    anyhow::ensure!(
        sweeping || (cli.sweep_start_hz.is_none() && cli.sweep_end_hz.is_none()),
        "sweep bounds require sweep output"
    );
    if sweeping {
        anyhow::ensure!(
            matches!(cli.source, SourceKind::HackrfNative | SourceKind::Simulated),
            "sweep requires the native or simulated receiver"
        );
        anyhow::ensure!(
            cli.duration_seconds
                .is_some_and(|s| s.is_finite() && (1.0..=1800.0).contains(&s)),
            "sweep requires a 1..1800 second duration"
        );
        let adaptive = cli.sweep_scan_seconds.is_some();
        anyhow::ensure!(
            adaptive == cli.sweep_target_seconds.is_some(),
            "adaptive sweep requires scan and target seconds together"
        );
        if adaptive {
            let scan = cli.sweep_scan_seconds.unwrap();
            let target = cli.sweep_target_seconds.unwrap();
            anyhow::ensure!(
                cli.sample_rate_hz == 8_000_000,
                "adaptive sweep currently requires 8 MS/s"
            );
            anyhow::ensure!(
                scan.is_finite() && (0.25..=2.0).contains(&scan),
                "adaptive scan must be 0.25..2 seconds"
            );
            anyhow::ensure!(
                target.is_finite() && (0.1..=10.0).contains(&target),
                "adaptive target must be 0.1..10 seconds"
            );
            anyhow::ensure!(
                cli.sweep_dwell_seconds.is_finite()
                    && (scan + 0.5..=scan + 5.0).contains(&cli.sweep_dwell_seconds)
                    && cli.sweep_dwell_seconds <= 10.0,
                "adaptive maximum dwell must add 0.5..5 seconds to scan"
            );
        } else {
            anyhow::ensure!(
                cli.sweep_dwell_seconds.is_finite()
                    && (1.0..=10.0).contains(&cli.sweep_dwell_seconds),
                "sweep dwell must be 1..10 seconds"
            );
        }
        SweepPlan::new(
            cli.sweep_start_hz.unwrap(),
            cli.sweep_end_hz.unwrap(),
            cli.sample_rate_hz,
        )
        .map_err(anyhow::Error::msg)?;
    }
    anyhow::ensure!(
        sweeping || (cli.sweep_scan_seconds.is_none() && cli.sweep_target_seconds.is_none()),
        "adaptive sweep settings require sweep output"
    );
    anyhow::ensure!(matches!(cli.output, OutputKind::Inspection) == cli.inspect_frequency_hz.is_some(),
        "inspection output requires --inspect-frequency-hz, and that option requires inspection output");
    anyhow::ensure!(
        matches!(cli.output, OutputKind::WideInspection) == cli.wide_frequency_hz.is_some(),
        "wide-inspection output requires --wide-frequency-hz"
    );
    if let Some(frequency) = cli.wide_frequency_hz {
        anyhow::ensure!(
            matches!(cli.source, SourceKind::Simulated | SourceKind::HackrfNative),
            "wide inspection requires simulated or native receiver"
        );
        anyhow::ensure!(
            cli.sample_rate_hz == 8_000_000 && cli.fft_size == 4096,
            "wide inspection requires 8 MS/s and FFT size 4096"
        );
        anyhow::ensure!(
            (100_000..=200_000).contains(&cli.wide_span_hz),
            "wide span must be 100000..200000 Hz"
        );
        anyhow::ensure!(
            frequency >= 1_000_000 + cli.wide_span_hz as u64 / 2
                && frequency <= 6_000_000_000 - cli.wide_span_hz as u64 / 2
                && (1_000_000..=6_000_000_000).contains(&cli.center_freq_hz),
            "wide span must lie within 1 MHz..6 GHz"
        );
        let distance = frequency.abs_diff(cli.center_freq_hz);
        anyhow::ensure!(
            distance > cli.wide_span_hz as u64 / 2 + 25_000
                && distance + cli.wide_span_hz as u64 / 2 < cli.sample_rate_hz as u64 * 3 / 8,
            "wide channel overlaps DC or filter edges"
        );
        anyhow::ensure!(
            cli.duration_seconds
                .is_some_and(|seconds| seconds.is_finite() && (1.0..=300.0).contains(&seconds)),
            "wide inspection requires 1..300 seconds"
        );
    }
    if let Some(frequency) = cli.inspect_frequency_hz {
        anyhow::ensure!(
            (2_000_000..=20_000_000).contains(&cli.sample_rate_hz),
            "inspection requires 2..20 MS/s"
        );
        anyhow::ensure!(
            (10_000..=40_000).contains(&cli.inspect_bandwidth_hz),
            "inspection bandwidth must be 10000..40000 Hz"
        );
        anyhow::ensure!(
            frequency <= 6_000_000_000 && cli.center_freq_hz <= 6_000_000_000,
            "inspection frequency must be at most 6 GHz"
        );
        let distance = frequency.abs_diff(cli.center_freq_hz);
        anyhow::ensure!(
            distance > cli.inspect_bandwidth_hz as u64 / 2 + 25_000
                && distance + cli.inspect_bandwidth_hz as u64 / 2
                    < cli.sample_rate_hz as u64 * 3 / 8,
            "inspection channel overlaps DC or filter edges"
        );
        anyhow::ensure!(
            cli.duration_seconds
                .is_some_and(|s| s.is_finite() && s > 0.0 && s <= 30.0),
            "inspection requires a duration of at most 30 seconds"
        );
    }
    anyhow::ensure!(
        (1..=1_000_000).contains(&cli.observation_min_detections),
        "--observation-min-detections must be between 1 and 1000000"
    );
    anyhow::ensure!(
        cli.observation_confirm_snr_db.is_finite()
            && cli.observation_confirm_snr_db > 0.0
            && cli.observation_confirm_snr_db <= 200.0,
        "--observation-confirm-snr-db must be finite, positive, and at most 200"
    );
    anyhow::ensure!(
        cli.observation_gap_ms.is_finite() && (0.0..=10000.0).contains(&cli.observation_gap_ms),
        "--observation-gap-ms must be finite and between 0 and 10000"
    );
    anyhow::ensure!(
        cli.observation_tolerance_hz
            .is_none_or(|tolerance| tolerance <= cli.sample_rate_hz as u64 / 2),
        "--observation-tolerance-hz must not exceed half the sample rate"
    );
    anyhow::ensure!(
        cli.fft_size.is_power_of_two() && (128..=65536).contains(&cli.fft_size),
        "--fft-size must be a power of two between 128 and 65536"
    );
    anyhow::ensure!(
        (1..=20_000_000).contains(&cli.sample_rate_hz),
        "--sample-rate-hz must be between 1 and 20000000"
    );
    anyhow::ensure!(
        cli.dc_suppression_bins < cli.fft_size / 2,
        "--dc-suppression-bins must be less than half the FFT size"
    );
    anyhow::ensure!(
        cli.burst_threshold_db.is_finite() && cli.burst_threshold_db > 0.0,
        "--burst-threshold-db must be finite and positive"
    );
    if let Some(seconds) = cli.duration_seconds {
        anyhow::ensure!(
            seconds.is_finite() && seconds > 0.0 && seconds <= 86400.0,
            "--duration-seconds must be finite, positive, and at most 86400"
        );
    }
    if !matches!(cli.source, SourceKind::Simulated) {
        anyhow::ensure!(
            cli.sample_rate_hz >= 2_000_000,
            "HackRF sample rate must be at least 2000000; prefer 8000000 or higher"
        );
        anyhow::ensure!(
            cli.center_freq_hz <= 6_000_000_000,
            "HackRF frequency must be at most 6 GHz"
        );
        anyhow::ensure!(
            cli.lna_gain_db <= 40 && cli.lna_gain_db % 8 == 0,
            "LNA gain must be 0..40 in steps of 8"
        );
        anyhow::ensure!(
            cli.vga_gain_db <= 62 && cli.vga_gain_db % 2 == 0,
            "VGA gain must be 0..62 in steps of 2"
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_unbounded_or_invalid_capture_parameters() {
        for args in [
            vec!["surf-rf", "--duration-seconds", "NaN"],
            vec!["surf-rf", "--output", "sweep"],
            vec!["surf-rf", "--sweep-start-hz", "300000000"],
            vec![
                "surf-rf",
                "--output",
                "sweep",
                "--sweep-start-hz",
                "300000000",
            ],
            vec![
                "surf-rf",
                "--output",
                "sweep",
                "--sweep-start-hz",
                "300000000",
                "--sweep-end-hz",
                "300100000",
                "--duration-seconds",
                "10",
            ],
            vec![
                "surf-rf",
                "--output",
                "sweep",
                "--sweep-start-hz",
                "300000000",
                "--sweep-end-hz",
                "305000000",
                "--duration-seconds",
                "1801",
            ],
            vec![
                "surf-rf",
                "--output",
                "sweep",
                "--sweep-start-hz",
                "300000000",
                "--sweep-end-hz",
                "305000000",
                "--duration-seconds",
                "10",
                "--sweep-dwell-seconds",
                "0.1",
            ],
            vec![
                "surf-rf",
                "--output",
                "sweep",
                "--source",
                "hackrf",
                "--sweep-start-hz",
                "300000000",
                "--sweep-end-hz",
                "305000000",
                "--duration-seconds",
                "10",
            ],
            vec!["surf-rf", "--output", "inspection"],
            vec!["surf-rf", "--live-waterfall"],
            vec!["surf-rf", "--inspect-frequency-hz", "304000000"],
            vec![
                "surf-rf",
                "--output",
                "inspection",
                "--inspect-frequency-hz",
                "304000000",
                "--center-freq-hz",
                "304000000",
                "--duration-seconds",
                "1",
            ],
            vec![
                "surf-rf",
                "--output",
                "inspection",
                "--inspect-frequency-hz",
                "304000000",
                "--center-freq-hz",
                "304500000",
                "--duration-seconds",
                "31",
            ],
            vec![
                "surf-rf",
                "--output",
                "inspection",
                "--inspect-frequency-hz",
                "304000000",
                "--center-freq-hz",
                "304500000",
                "--inspect-bandwidth-hz",
                "1000000",
                "--duration-seconds",
                "1",
            ],
            vec!["surf-rf", "--fft-size", "1073741824"],
            vec!["surf-rf", "--source", "hackrf-native", "--lna-gain-db", "7"],
            vec!["surf-rf", "--simulated-inspection-kind", "am"],
            vec![
                "surf-rf",
                "--source",
                "hackrf-native",
                "--output",
                "inspection",
                "--inspect-frequency-hz",
                "304000000",
                "--center-freq-hz",
                "304500000",
                "--duration-seconds",
                "1",
                "--simulated-inspection-kind",
                "am",
            ],
            vec!["surf-rf", "--burst-threshold-db", "inf"],
            vec!["surf-rf", "--observation-gap-ms", "NaN"],
            vec!["surf-rf", "--observation-min-detections", "0"],
            vec!["surf-rf", "--observation-min-detections", "1000001"],
            vec!["surf-rf", "--observation-confirm-snr-db", "NaN"],
            vec!["surf-rf", "--observation-confirm-snr-db", "0"],
            vec!["surf-rf", "--observation-confirm-snr-db", "201"],
            vec!["surf-rf", "--observation-gap-ms", "10001"],
            vec!["surf-rf", "--observation-tolerance-hz", "2000001"],
        ] {
            assert!(validate_cli(&Cli::try_parse_from(args).unwrap()).is_err());
        }
    }
}

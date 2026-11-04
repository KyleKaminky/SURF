//! Direct-libHackRF sweep execution. Only bounded per-dwell metadata leaves Rust.
use crate::{
    config::{Cli, SourceKind},
    control::CaptureControl,
    io_control::NonblockingFd,
    native::{CaptureStats, NativeSource},
    source::{IqSource, SimulatedSource},
    write_json, MAX_TRACKS,
};
use anyhow::{Context, Result};
use rustfft::num_complex::Complex32;
use serde::Serialize;
use std::{
    io,
    os::fd::AsRawFd,
    sync::{atomic::Ordering, Arc},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use surf_rf::{
    dsp::SpectrumAnalyzer,
    episode_inspection::{summarize_episode_modulation, EpisodeModulation},
    inspection::{InspectionReport, SignalInspector},
    observation::{EndReason, ObservationTracker, TrackerConfig},
    sweep::{CandidateSet, SweepCandidate, SweepPlan, TargetRegistry, TargetUpdate, DC_GUARD_HZ},
    wide_inspection::{ComponentPair, WideInspectionReport, WideSpectralInspector},
};

const MAX_DWELLS: usize = 1800;
const MAX_SCAN_IQ_SECONDS: f64 = 0.5;

// A single bounded scan slice is replayed only after capture, avoiding extra
// channel DSP in the receiver loop when the triggering burst preceded a hold.
struct ScanIqBuffer {
    frames: Vec<Complex32>,
    frame_len: usize,
    max_frames: usize,
    count: usize,
    next_frame: usize,
    latest_first_sample: u64,
}

impl ScanIqBuffer {
    fn new(sample_rate_hz: u32, frame_len: usize) -> Self {
        let max_frames =
            ((sample_rate_hz as f64 * MAX_SCAN_IQ_SECONDS) / frame_len as f64).ceil() as usize;
        Self {
            frames: Vec::with_capacity(max_frames * frame_len),
            frame_len,
            max_frames,
            count: 0,
            next_frame: 0,
            latest_first_sample: 0,
        }
    }

    fn clear(&mut self) {
        self.frames.clear();
        self.count = 0;
        self.next_frame = 0;
    }

    fn push(&mut self, samples: &[Complex32], first_sample: u64) {
        debug_assert_eq!(samples.len(), self.frame_len);
        self.latest_first_sample = first_sample;
        if self.count < self.max_frames {
            self.frames.extend_from_slice(samples);
            self.count += 1;
            self.next_frame = self.count % self.max_frames;
        } else {
            let start = self.next_frame * self.frame_len;
            self.frames[start..start + self.frame_len].copy_from_slice(samples);
            self.next_frame = (self.next_frame + 1) % self.max_frames;
        }
    }

    fn replay(&self, inspector: &mut SignalInspector) {
        if self.count == 0 {
            return;
        }
        let first_sample =
            self.latest_first_sample + self.frame_len as u64 - (self.count * self.frame_len) as u64;
        let first_frame = if self.count == self.max_frames {
            self.next_frame
        } else {
            0
        };
        let split = first_frame * self.frame_len;
        inspector.push(&self.frames[split..], first_sample);
        if split > 0 {
            let second_first_sample = first_sample + (self.frames.len() - split) as u64;
            inspector.push(&self.frames[..split], second_first_sample);
        }
    }
}

#[cfg(test)]
mod scan_iq_tests {
    use super::*;
    use surf_rf::observation::Activity;

    #[test]
    fn scan_ring_replays_only_the_latest_bounded_half_second() {
        let mut buffer = ScanIqBuffer::new(2_000_000, 2000);
        let frame = vec![Complex32::new(0.1, 0.0); 2000];
        for index in 0..600 {
            buffer.push(&frame, index * 2000);
        }
        assert_eq!(buffer.count, 500);
        assert_eq!(buffer.frames.len(), 1_000_000);
        let mut inspector =
            SignalInspector::for_episode_evidence(2_000_000, 304_500_000, 304_000_000, 20_000);
        buffer.replay(&mut inspector);
        let (report, windows, truncated) = inspector.finish_with_windows();
        assert_eq!(report.sample_gaps, 0);
        assert!(!truncated);
        assert!(windows[0].start_seconds > 0.09);
        assert!(windows[0].start_seconds < 0.11);
    }

    #[test]
    fn scan_only_burst_is_attached_to_its_episode_without_claiming_modulation() {
        let mut buffer = ScanIqBuffer::new(2_000_000, 2000);
        for frame_index in 0..500 {
            let samples: Vec<_> = (0..2000)
                .map(|offset| {
                    let sample = frame_index * 2000 + offset;
                    let active = (100_000..300_000).contains(&sample) && (sample / 2000) % 2 == 0;
                    let amplitude = if active { 0.3 } else { 0.0 };
                    match sample % 4 {
                        0 => Complex32::new(amplitude, 0.0),
                        1 => Complex32::new(0.0, -amplitude),
                        2 => Complex32::new(-amplitude, 0.0),
                        _ => Complex32::new(0.0, amplitude),
                    }
                })
                .collect();
            buffer.push(&samples, (frame_index * 2000) as u64);
        }
        let mut inspector =
            SignalInspector::for_episode_evidence(2_000_000, 304_500_000, 304_000_000, 20_000);
        buffer.replay(&mut inspector);
        let (_, windows, truncated) = inspector.finish_with_windows();
        let candidate = SweepCandidate {
            observation_id: 1,
            frequency_hz: 304_000_000,
            first_seen: 1_000.05,
            last_seen: 1_000.15,
            detected_time_ms: 42.0,
            detection_count: 164,
            mean_bandwidth_hz: 20_000,
            peak_power_dbfs: -25.0,
            mean_noise_floor_dbfs: -77.0,
            activity: Activity::Brief,
            modulation_guess: "UNKNOWN",
        };
        let evidence =
            summarize_episode_modulation(&[candidate], 304_000_000, 1_000.0, &windows, truncated);
        assert_eq!(evidence.len(), 1);
        assert!(evidence[0].window_count >= 1);
        assert_eq!(evidence[0].modulation_guess, "UNKNOWN");
        assert_eq!(evidence[0].decision_reason, "insufficient_episode_evidence");
    }
}

#[derive(Serialize)]
struct DwellRecord {
    schema_version: &'static str,
    capture_id: String,
    source: &'static str,
    sequence: usize,
    center_index: usize,
    cycle_index: usize,
    center_freq_hz: u64,
    usable_start_hz: u64,
    usable_end_hz: u64,
    dc_exclusion_hz: u64,
    started_at: f64,
    ended_at: f64,
    requested_dwell_seconds: f64,
    settled_samples: u64,
    processed_frames: u64,
    processed_samples: u64,
    sample_discontinuities: u64,
    omitted_regions: u64,
    confirmed_tracks: u64,
    suppressed_tracks: u64,
    suppressed_detections: u64,
    track_capacity_evictions: u64,
    receiver: CaptureStats,
    coverage_valid: bool,
    candidates: Vec<SweepCandidate>,
    #[serde(skip_serializing_if = "Option::is_none")]
    adaptive: Option<AdaptiveDwell>,
    #[serde(skip_serializing_if = "Option::is_none")]
    wide_followup: Option<WideFollowup>,
    #[serde(skip_serializing_if = "Option::is_none")]
    episode_modulations: Option<Vec<EpisodeModulation>>,
}

#[derive(Serialize)]
struct AdaptiveDwell {
    scan_seconds: f64,
    hold_seconds: f64,
    held_frequency_hz: Option<u64>,
    target_updates: Vec<TargetUpdate>,
    target_capacity_rejections: u64,
}

#[derive(Serialize)]
struct WideFollowupComponent {
    frequency_hz: u64,
    peak_power_dbfs: f32,
    frame_hits: u64,
    detected_time_ms: f64,
    first_seen: f64,
    last_seen: f64,
}

#[derive(Serialize)]
struct WideFollowup {
    frequency_hz: u64,
    span_hz: u32,
    fft_bin_width_hz: f64,
    processed_frames: u64,
    valid_frames: u64,
    sample_gaps: u64,
    invalid_frames: u64,
    clipped_samples: u64,
    mean_noise_floor_dbfs: f64,
    truncated: bool,
    valid: bool,
    components: Vec<WideFollowupComponent>,
    pairs: Vec<ComponentPair>,
}

impl From<WideInspectionReport> for WideFollowup {
    fn from(report: WideInspectionReport) -> Self {
        Self {
            frequency_hz: report.frequency_hz,
            span_hz: report.span_hz,
            fft_bin_width_hz: report.fft_bin_width_hz,
            processed_frames: report.processed_frames,
            valid_frames: report.valid_frames,
            sample_gaps: report.sample_gaps,
            invalid_frames: report.invalid_frames,
            clipped_samples: report.clipped_samples,
            mean_noise_floor_dbfs: report.mean_noise_floor_dbfs,
            truncated: report.truncated,
            valid: report.valid,
            components: report
                .components
                .into_iter()
                .map(|component| WideFollowupComponent {
                    frequency_hz: component.frequency_hz,
                    peak_power_dbfs: component.peak_power_dbfs,
                    frame_hits: component.frame_hits,
                    detected_time_ms: component.detected_time_ms,
                    first_seen: component.first_seen,
                    last_seen: component.last_seen,
                })
                .collect(),
            pairs: report.pairs,
        }
    }
}

struct DwellOutcome {
    record: DwellRecord,
    inspection: Option<(u64, InspectionReport)>,
    wide_inspector: Option<WideSpectralInspector>,
}

struct DwellRequest<'a> {
    cli: &'a Cli,
    plan: &'a SweepPlan,
    capture_id: &'a str,
    sequence: usize,
    dwell_seconds: f64,
    deadline: Instant,
    cancelled: Arc<std::sync::atomic::AtomicBool>,
    registry: Option<&'a TargetRegistry>,
}

fn now_seconds() -> Result<f64> {
    Ok(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64())
}

fn run_dwell(request: DwellRequest<'_>) -> Result<Option<DwellOutcome>> {
    let DwellRequest {
        cli,
        plan,
        capture_id,
        sequence,
        dwell_seconds,
        deadline,
        cancelled,
        registry,
    } = request;
    let center_index = sequence % plan.centers.len();
    let center_hz = plan.centers[center_index];
    let mut source: Box<dyn IqSource> = match cli.source {
        SourceKind::HackrfNative => Box::new(NativeSource::open(
            cli.hackrf_library.as_deref(),
            center_hz,
            cli.sample_rate_hz,
            cli.amp_enable,
            cli.lna_gain_db,
            cli.vga_gain_db,
        )?),
        SourceKind::Simulated => Box::new(if registry.is_some() {
            SimulatedSource::for_adaptive(cli.sample_rate_hz)
        } else {
            SimulatedSource::new(cli.sample_rate_hz)
        }),
        SourceKind::Hackrf => anyhow::bail!("CLI receiver cannot run the native sweep"),
    };
    let duration = dwell_seconds.min(
        deadline
            .saturating_duration_since(Instant::now())
            .as_secs_f64(),
    );
    if duration < 0.1 {
        source
            .stop()
            .context("stopping receiver after sweep deadline")?;
        return Ok(None);
    }
    let started_at = now_seconds()?;
    let mut control = CaptureControl::new(Some(Duration::from_secs_f64(duration)));
    control.cancelled = cancelled;
    let result = (|| -> Result<DwellOutcome> {
        let mut samples = vec![Complex32::default(); cli.fft_size];
        let mut settled_samples = 0;
        while settled_samples < cli.sample_rate_hz as u64 / 20 && !control.stopped() {
            let Some(_) = source
                .read_into(&mut samples, &control)
                .context("settling receiver")?
            else {
                break;
            };
            settled_samples += samples.len() as u64;
        }
        let mut analyzer = SpectrumAnalyzer::new(
            cli.fft_size,
            cli.sample_rate_hz,
            center_hz,
            cli.burst_threshold_db,
            cli.dc_suppression_bins,
        );
        let mut tracker = ObservationTracker::new(TrackerConfig {
            frequency_tolerance_hz: (2.0 * cli.sample_rate_hz as f64 / cli.fft_size as f64).ceil()
                as u64,
            gap_seconds: 0.150,
            frame_seconds: cli.fft_size as f64 / cli.sample_rate_hz as f64,
            update_seconds: 1.0,
            max_tracks: MAX_TRACKS,
            min_detections: cli.observation_min_detections,
            strong_peak_snr_db: cli.observation_confirm_snr_db,
        });
        let mut detections = Vec::with_capacity(MAX_TRACKS);
        let mut records = Vec::with_capacity(MAX_TRACKS * 3);
        let mut selected = CandidateSet::default();
        let mut expected_sample = None;
        let mut processed_frames = 0;
        let mut discontinuities = 0;
        let mut omitted_regions = 0;
        let frame_limit =
            (duration * cli.sample_rate_hz as f64 / cli.fft_size as f64).ceil() as u64;
        let scan_seconds = cli.sweep_scan_seconds.map(|scan| scan.min(duration));
        let scan_frame_limit = scan_seconds
            .map(|scan| (scan * cli.sample_rate_hz as f64 / cli.fft_size as f64).ceil() as u64);
        let mut held_frequency_hz = None;
        let mut hold_start_frame = 0;
        let mut inspector: Option<SignalInspector> = None;
        let mut wide_inspector: Option<WideSpectralInspector> = None;
        let mut scan_iq = registry
            .as_ref()
            .map(|_| ScanIqBuffer::new(cli.sample_rate_hz, cli.fft_size));
        while !control.stopped() && processed_frames < frame_limit {
            let Some(frame) = source
                .read_into(&mut samples, &control)
                .context("receiving IQ")?
            else {
                break;
            };
            let sample_gap = expected_sample.is_some_and(|n| n != frame.first_sample);
            if sample_gap {
                discontinuities += 1;
                if let Some(buffer) = &mut scan_iq {
                    buffer.clear();
                }
            }
            expected_sample = Some(frame.first_sample + samples.len() as u64);
            processed_frames += 1;
            let timestamp = started_at + frame.first_sample as f64 / cli.sample_rate_hz as f64;
            omitted_regions +=
                analyzer.analyze_regions(&samples, &mut detections, MAX_TRACKS) as u64;
            records.clear();
            tracker.observe(timestamp, &detections, sample_gap, &mut records);
            for record in &records {
                selected.consider(record, plan, center_hz);
            }
            if let Some(inspector) = &mut inspector {
                inspector.push(&samples, frame.first_sample);
            }
            if let Some(inspector) = &mut wide_inspector {
                inspector.push(&samples, frame.first_sample);
            }
            if held_frequency_hz.is_none() {
                if let Some(buffer) = &mut scan_iq {
                    buffer.push(&samples, frame.first_sample);
                }
            }
            if scan_frame_limit.is_some_and(|limit| processed_frames >= limit)
                && held_frequency_hz.is_none()
            {
                for snapshot in tracker.confirmed_snapshots() {
                    selected.consider(&snapshot, plan, center_hz);
                }
                let chosen = selected
                    .entries()
                    .iter()
                    .filter(|candidate| registry.is_some_and(|r| r.wants_hold(candidate)))
                    .max_by(|left, right| left.peak_power_dbfs.total_cmp(&right.peak_power_dbfs));
                if let Some(candidate) =
                    chosen.filter(|_| duration > scan_seconds.unwrap_or(duration) + 0.1)
                {
                    held_frequency_hz = Some(candidate.frequency_hz);
                    hold_start_frame = processed_frames;
                    inspector = Some(SignalInspector::for_episode_evidence(
                        cli.sample_rate_hz,
                        center_hz,
                        candidate.frequency_hz,
                        40_000,
                    ));
                    if cli.sample_rate_hz == 8_000_000
                        && matches!(cli.fft_size, 2048 | 4096)
                        && candidate.frequency_hz.abs_diff(center_hz) >= 150_000
                        && registry.is_some_and(|r| r.wants_wide(candidate))
                    {
                        wide_inspector = Some(WideSpectralInspector::new(
                            cli.sample_rate_hz,
                            center_hz,
                            candidate.frequency_hz,
                            200_000,
                            cli.fft_size,
                        ));
                    }
                } else {
                    break;
                }
            }
        }
        records.clear();
        tracker.finish(EndReason::CaptureEnd, &mut records);
        for record in &records {
            selected.consider(record, plan, center_hz);
        }
        let (usable_start_hz, usable_end_hz) = plan.usable_bounds(center_hz);
        let candidates = selected.finish();
        let (inspection, episode_modulations) = if let Some(inspector) = inspector {
            let frequency = held_frequency_hz.unwrap();
            let (hold_report, mut windows, hold_truncated) = inspector.finish_with_windows();
            let mut report = hold_report;
            let mut truncated = hold_truncated;
            if let Some(scan_iq) = &scan_iq {
                let mut scan_inspector = SignalInspector::for_episode_evidence(
                    cli.sample_rate_hz,
                    center_hz,
                    frequency,
                    40_000,
                );
                scan_iq.replay(&mut scan_inspector);
                let (scan_report, scan_windows, scan_truncated) =
                    scan_inspector.finish_with_windows();
                if scan_report.channel_rms_dbfs > report.channel_rms_dbfs {
                    report = scan_report;
                }
                windows.extend(scan_windows);
                truncated |= scan_truncated;
            }
            windows.sort_by(|left, right| left.start_seconds.total_cmp(&right.start_seconds));
            if windows.len() > 64 {
                windows.truncate(64);
                truncated = true;
            }
            let evidence = summarize_episode_modulation(
                &candidates,
                frequency,
                started_at,
                &windows,
                truncated,
            );
            (Some((frequency, report)), Some(evidence))
        } else {
            (None, None)
        };
        let actual_scan_seconds = scan_seconds.unwrap_or(duration);
        let actual_hold_seconds = (processed_frames.saturating_sub(hold_start_frame) as f64
            * cli.fft_size as f64
            / cli.sample_rate_hz as f64)
            .min((duration - actual_scan_seconds).max(0.0));
        Ok(DwellOutcome {
            record: DwellRecord {
                schema_version: if episode_modulations.is_some() {
                    "surf.sweep_dwell.v4"
                } else if registry.is_some() {
                    "surf.sweep_dwell.v2"
                } else {
                    "surf.sweep_dwell.v1"
                },
                capture_id: capture_id.to_owned(),
                source: source.name(),
                sequence,
                center_index,
                cycle_index: sequence / plan.centers.len(),
                center_freq_hz: center_hz,
                usable_start_hz,
                usable_end_hz,
                dc_exclusion_hz: DC_GUARD_HZ,
                started_at,
                ended_at: 0.0,
                requested_dwell_seconds: if held_frequency_hz.is_some() {
                    duration
                } else {
                    actual_scan_seconds
                },
                settled_samples,
                processed_frames,
                processed_samples: processed_frames * cli.fft_size as u64,
                sample_discontinuities: discontinuities,
                omitted_regions,
                confirmed_tracks: tracker.confirmed_tracks,
                suppressed_tracks: tracker.suppressed_tracks,
                suppressed_detections: tracker.suppressed_detections,
                track_capacity_evictions: tracker.capacity_evictions,
                receiver: CaptureStats::default(),
                coverage_valid: false,
                candidates,
                adaptive: scan_seconds.map(|scan| AdaptiveDwell {
                    scan_seconds: scan,
                    hold_seconds: if held_frequency_hz.is_some() {
                        actual_hold_seconds
                    } else {
                        0.0
                    },
                    held_frequency_hz,
                    target_updates: Vec::new(),
                    target_capacity_rejections: 0,
                }),
                wide_followup: None,
                episode_modulations,
            },
            inspection,
            wide_inspector,
        })
    })();
    let stopped = source.stop().context("stopping receiver after dwell");
    let stats = source.stats();
    drop(source);
    let mut outcome = result?;
    stopped?;
    if matches!(cli.source, SourceKind::Simulated) {
        while !control.stopped() {
            thread::sleep(Duration::from_millis(10));
        }
    }
    outcome.record.ended_at = now_seconds()?;
    outcome.record.coverage_valid = outcome.record.processed_samples as f64
        >= outcome.record.requested_dwell_seconds * cli.sample_rate_hz as f64 * 0.75
        && outcome.record.sample_discontinuities == 0
        && stats.dropped_samples == 0
        && stats.invalid_transfers == 0
        && (registry.is_none() || outcome.record.track_capacity_evictions == 0);
    outcome.record.receiver = stats;
    if let Some(inspector) = outcome.wide_inspector.take() {
        let report = inspector.finish(started_at, outcome.record.coverage_valid);
        if report.processed_frames > 0 {
            outcome.record.wide_followup = Some(report.into());
            if outcome.record.episode_modulations.is_none() {
                outcome.record.schema_version = "surf.sweep_dwell.v3";
            }
        }
    }
    Ok(Some(outcome))
}

pub fn run(cli: &Cli, cancelled: Arc<std::sync::atomic::AtomicBool>) -> Result<()> {
    let plan = SweepPlan::new(
        cli.sweep_start_hz.expect("validated sweep start"),
        cli.sweep_end_hz.expect("validated sweep end"),
        cli.sample_rate_hz,
    )
    .map_err(anyhow::Error::msg)?;
    let started = Instant::now();
    let duration = cli.duration_seconds.expect("validated sweep duration");
    let deadline = started + Duration::from_secs_f64(duration);
    let anchor = SystemTime::now().duration_since(UNIX_EPOCH)?;
    let capture_id = format!("{}-{}", anchor.as_nanos(), std::process::id());
    let stdout = io::stdout();
    let output = stdout.lock();
    let fd = output.as_raw_fd();
    let _stdout_flags = NonblockingFd::new(fd)?;
    let mut json = Vec::with_capacity(4096);
    let mut receiver = CaptureStats::default();
    let mut frames = 0;
    let mut discontinuities = 0;
    let mut omitted_regions = 0;
    let mut confirmed_tracks = 0;
    let mut suppressed_tracks = 0;
    let mut suppressed_detections = 0;
    let mut track_capacity_evictions = 0;
    let mut output_open = true;
    let mut sequence = 0;
    let mut registry = cli.sweep_target_seconds.map(TargetRegistry::new);
    let outcome = (|| -> Result<()> {
        while Instant::now() < deadline && !cancelled.load(Ordering::Relaxed) {
            anyhow::ensure!(sequence < MAX_DWELLS, "sweep dwell budget exhausted");
            let remaining = deadline
                .saturating_duration_since(Instant::now())
                .as_secs_f64();
            if remaining < 0.1 {
                break;
            }
            let Some(mut dwell) = run_dwell(DwellRequest {
                cli,
                plan: &plan,
                capture_id: &capture_id,
                sequence,
                dwell_seconds: cli.sweep_dwell_seconds,
                deadline,
                cancelled: cancelled.clone(),
                registry: registry.as_ref(),
            })?
            else {
                break;
            };
            if let (Some(registry), Some(adaptive)) =
                (registry.as_mut(), dwell.record.adaptive.as_mut())
            {
                if dwell.record.coverage_valid {
                    adaptive.target_updates = registry.observe_dwell(
                        &dwell.record.candidates,
                        dwell
                            .inspection
                            .as_ref()
                            .map(|(frequency, report)| (*frequency, report)),
                    );
                    if let Some(followup) = &dwell.record.wide_followup {
                        if followup.valid {
                            registry.note_wide_attempt(followup.frequency_hz);
                        }
                    }
                }
                adaptive.target_capacity_rejections = registry.capacity_rejections;
            }
            let record = dwell.record;
            frames += record.processed_frames;
            discontinuities += record.sample_discontinuities;
            omitted_regions += record.omitted_regions;
            confirmed_tracks += record.confirmed_tracks;
            suppressed_tracks += record.suppressed_tracks;
            suppressed_detections += record.suppressed_detections;
            track_capacity_evictions += record.track_capacity_evictions;
            receiver.received_samples += record.receiver.received_samples;
            receiver.dropped_samples += record.receiver.dropped_samples;
            receiver.invalid_transfers += record.receiver.invalid_transfers;
            receiver.queue_high_water_blocks = receiver
                .queue_high_water_blocks
                .max(record.receiver.queue_high_water_blocks);
            let flush = CaptureControl::new(Some(Duration::from_millis(250)));
            if !write_json(&record, &mut json, fd, &flush)? {
                output_open = false;
                break;
            }
            sequence += 1;
        }
        Ok(())
    })();
    eprintln!(
        "{}",
        serde_json::json!({
            "type": "capture_summary", "backend": format!("{:?}", cli.source),
            "capture_id": capture_id, "output": "Sweep", "elapsed_seconds": started.elapsed().as_secs_f64(),
            "processed_frames": frames, "processed_samples": frames * cli.fft_size as u64,
            "emitted_events": 0, "emitted_observations": 0, "omitted_regions": omitted_regions,
            "track_capacity_evictions": track_capacity_evictions,
            "confirmed_tracks": confirmed_tracks, "suppressed_tracks": suppressed_tracks,
            "suppressed_detections": suppressed_detections,
            "unwritten_final_observations": 0, "output_incomplete": !output_open,
            "sample_discontinuities": discontinuities, "receiver": receiver,
            "status": if outcome.is_err() { "failed" } else if cancelled.load(Ordering::Relaxed) { "cancelled" } else { "completed" },
            "drop_accounting": if matches!(cli.source, SourceKind::HackrfNative) { "host_queue_only" } else { "unavailable" },
            "sweep_dwells": sequence, "planned_centers": plan.centers.len(),
        })
    );
    outcome
}

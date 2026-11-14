//! Offline aggregate inspection of the verified TX028 fixture. No hardware API.
#[allow(dead_code)]
#[path = "support/tx028_recording.rs"]
mod recording;
#[cfg(test)]
#[allow(dead_code)]
#[path = "tx028_iq_evaluation.rs"]
mod synthetic;
#[allow(dead_code)]
#[path = "support/tx028_windows.rs"]
mod windows;

use anyhow::{ensure, Result};
use clap::Parser;
use rustfft::num_complex::Complex32;
use serde_json::json;
use std::{
    io::Write,
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};
use surf_rf::inspection::SignalInspector;
use surf_rf::tx028_decoder::{decode_iq_evaluation, diagnose_channel_iq};

const CHANNEL_RATE: u32 = 125_000;

#[derive(Parser)]
struct Args {
    #[arg(long)]
    recording: PathBuf,
    #[arg(long)]
    decoder: Option<PathBuf>,
    #[arg(long, requires = "decoder")]
    analyze_pulses: bool,
}

// Fixed gain over the complete offline window preserves envelope timing. The
// gain is digital processing, never receiver gain or calibrated signal power.
fn scale_channel(samples: &[Complex32]) -> (Vec<u8>, f32) {
    let peak = samples
        .iter()
        .map(|s| s.re.abs().max(s.im.abs()))
        .fold(0.0_f32, f32::max);
    let gain = if peak > 0.0 {
        (0.75 / peak).min(4096.0)
    } else {
        1.0
    };
    let mut iq = Vec::with_capacity(samples.len() * 2);
    for sample in samples {
        iq.extend([sample.re, sample.im].map(|x| (x * gain * 128.0).round() as i8 as u8));
    }
    (iq, gain)
}

struct ChannelWindow {
    iq: Vec<u8>,
    gain: f32,
    first_time: Option<f64>,
    inspection: surf_rf::inspection::InspectionReport,
}

fn inspect_channel(window: &windows::Window) -> Result<ChannelWindow> {
    let mut inspector = SignalInspector::new(windows::RATE, 304_500_000, 303_980_000, 40_000);
    let mut samples = Vec::with_capacity(2048);
    let mut channel = Vec::with_capacity(CHANNEL_RATE as usize / 2);
    let mut first_time = None;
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
            |sample, time| {
                first_time.get_or_insert(time);
                channel.push(sample);
            },
        );
    }
    ensure!(
        channel.len() <= CHANNEL_RATE as usize / 2,
        "channel window limit"
    );
    let (iq, gain) = scale_channel(&channel);
    Ok(ChannelWindow {
        iq,
        gain,
        first_time,
        inspection: inspector.finish(),
    })
}

fn main() -> Result<()> {
    let args = Args::parse();
    let cancelled = Arc::new(AtomicBool::new(false));
    let signal = cancelled.clone();
    ctrlc::set_handler(move || signal.store(true, Ordering::Relaxed))?;
    let fixture = recording::Fixture::open(&args.recording)?;
    let center = fixture.capture()["center_freq_hz"].as_u64().unwrap_or(0);
    ensure!(center == 304_500_000, "unexpected fixture center frequency");
    let mut results = Vec::new();
    for index in 0..fixture.len() {
        ensure!(
            !cancelled.load(Ordering::Relaxed),
            "offline inspection cancelled"
        );
        let window = fixture.read_window(index)?;
        let channel = inspect_channel(&window)?;
        let decoded = args
            .decoder
            .as_ref()
            .map(|decoder| decode_iq_evaluation(decoder, &channel.iq, CHANNEL_RATE, &cancelled));
        let pulses = if args.analyze_pulses {
            args.decoder
                .as_ref()
                .map(|decoder| diagnose_channel_iq(decoder, &channel.iq, &cancelled))
        } else {
            None
        };
        let inspection = channel.inspection;
        results.push(
            json!({"window_index":index, "trigger_observation_id":window.observation_id,
            "full_band_levels":window.input_levels(),
            "pulse_analysis":pulses,
            "channel_decode":{"decoder":decoded, "sample_rate_hz":CHANNEL_RATE,
                "samples":channel.iq.len()/2, "first_sample_center_seconds":channel.first_time,
                "digital_amplitude_gain":channel.gain, "channel_bandwidth_hz":40_000,
                "method":"existing_inspector_channel_then_constant_window_gain_v1",
                "association":"filtered_target_channel_window_not_confirmed_device_identity"},
            "inspection":{"frequency_hz":inspection.frequency_hz,
                "channel_bandwidth_hz":inspection.channel_bandwidth_hz,
                "analysis_sample_rate_hz":inspection.analysis_sample_rate_hz,
                "window_start_seconds":inspection.window_start_seconds,
                "window_duration_ms":inspection.window_duration_ms,
                "channel_rms_dbfs":inspection.channel_rms_dbfs,
                "carrier_offset_hz":inspection.carrier_offset_hz,
                "carrier_estimate_valid":inspection.carrier_estimate_valid,
                "amplitude_contrast":inspection.amplitude_contrast,
                "envelope_binary_fraction":inspection.envelope_binary_fraction,
                "envelope_transitions":inspection.envelope_transitions,
                "frequency_separation_hz":inspection.frequency_separation_hz,
                "modulation_guess":inspection.modulation_guess,
                "decision_reason":inspection.decision_reason,
                "method":inspection.method}}),
        );
    }
    let report = json!({"schema":"surf.tx028_recorded_diagnostics.v1",
        "source":"recorded_iq_playback", "hardware_accessed":false,
        "status":if cancelled.load(Ordering::Relaxed) {"cancelled"} else {"completed"},
        "manifest":args.recording.join("manifest.json"),
        "manifest_sha256":fixture.manifest_sha256,
        "original_writer_sha256":fixture.writer_sha256(),
        "original_capture_source":fixture.capture()["source"],
        "original_capture_status":fixture.capture()["status"],
        "original_receiver_health":fixture.capture()["final_receiver_health"],
        "original_drop_accounting":fixture.capture()["drop_accounting"],
        "original_capture_id":fixture.capture()["capture_id"], "windows":results,
        "m2_complete":false});
    let mut bytes = serde_json::to_vec(&report)?;
    ensure!(bytes.len() < 32_768, "aggregate diagnostics exceed limit");
    bytes.push(b'\n');
    std::io::stdout().write_all(&bytes)?;
    Ok(())
}

#[cfg(test)]
mod channel_tests {
    use super::*;

    #[test]
    #[ignore = "requires pinned decoder; set SURF_TX028_TEST_DECODER"]
    fn weak_channel_preserves_fields_and_negative_results() {
        let decoder = PathBuf::from(std::env::var_os("SURF_TX028_TEST_DECODER").unwrap());
        for case in synthetic::channel_cases() {
            let window = windows::Window {
                first_sample: 8_000_000,
                trigger_sample: 8_400_000,
                observation_id: 1,
                iq: synthetic::synthesize(&case),
            };
            let channel = inspect_channel(&window).unwrap();
            let report =
                decode_iq_evaluation(&decoder, &channel.iq, CHANNEL_RATE, &AtomicBool::new(false));
            assert_eq!(
                serde_json::to_value(report.result).unwrap(),
                case.expected,
                "{}",
                case.name
            );
            if case.name == "weak_light_71" || case.name == "wrong_prefix" {
                let diagnosis = serde_json::to_value(diagnose_channel_iq(
                    &decoder,
                    &channel.iq,
                    &AtomicBool::new(false),
                ))
                .unwrap();
                let frames = diagnosis["unvalidated_frames"].as_array().unwrap();
                assert_eq!(frames.len(), 3);
                assert_eq!(frames[0]["raw_low_8_bits"], 113);
                assert_eq!(diagnosis["packages"].as_array().unwrap().len(), 3);
                assert_eq!(diagnosis["summaries_truncated"], false);
            }
            assert!(channel.first_time.unwrap() > 1.0);
            assert!(channel.iq.len() <= window.iq.len() / 64);
            assert!(channel.iq.iter().all(|x| (*x as i8).unsigned_abs() <= 96));
        }
    }

    #[test]
    fn channel_timing_and_inspection_are_independent_of_block_boundaries() {
        let iq = synthetic::synthesize(&synthetic::valid("channel", windows::RATE, -520_000.0));
        let samples: Vec<_> = iq
            .chunks_exact(2)
            .map(|p| Complex32::new(f32::from(p[0] as i8) / 128.0, f32::from(p[1] as i8) / 128.0))
            .collect();
        let collect = |block_size: usize| {
            let mut inspector =
                SignalInspector::new(windows::RATE, 304_500_000, 303_980_000, 40_000);
            let mut channel = Vec::new();
            for (index, block) in samples.chunks(block_size).enumerate() {
                inspector.push_with_channel(
                    block,
                    8_000_000 + (index * block_size) as u64,
                    |sample, time| channel.push((sample, time)),
                );
            }
            (channel, serde_json::to_value(inspector.finish()).unwrap())
        };
        let (whole, whole_report) = collect(samples.len());
        let (blocked, blocked_report) = collect(997);
        assert_eq!(whole, blocked);
        assert_eq!(whole_report, blocked_report);
        assert!(whole
            .windows(2)
            .all(|p| ((p[1].1 - p[0].1) - 1.0 / f64::from(CHANNEL_RATE)).abs() < 1e-12));
        let mut unchanged = SignalInspector::new(windows::RATE, 304_500_000, 303_980_000, 40_000);
        unchanged.push(&samples, 8_000_000);
        assert_eq!(
            whole_report,
            serde_json::to_value(unchanged.finish()).unwrap()
        );
    }
}

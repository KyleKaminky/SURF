//! Offline IQ evaluation: Rust generates all samples and privately pipes them
//! to rtl_433. Only bounded structured results reach stdout. Never opens a radio.
use anyhow::{bail, Result};
use serde_json::{json, Value};
use std::{
    io::Write,
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Instant,
};
use surf_rf::tx028_decoder::{decode_iq_evaluation, MAX_IQ_BYTES};

pub(crate) struct Case {
    pub(crate) name: &'static str,
    rate: u32,
    offset: f64,
    command: u8,
    last_command: Option<u8>,
    prefix: u16,
    repeats: usize,
    signal: bool,
    amplitude: f64,
    leading_us: u32,
    truncate_us: Option<u32>,
    pub(crate) expected: Value,
}

pub(crate) fn valid(name: &'static str, rate: u32, offset: f64) -> Case {
    Case {
        name,
        rate,
        offset,
        command: 0x74,
        last_command: None,
        prefix: 0xfc6,
        repeats: 3,
        signal: true,
        amplitude: 80.0,
        leading_us: 50_000,
        truncate_us: None,
        expected: json!({"outcome":"decoded_candidate", "address_code":10,
            "command_code":116, "action":"fan_speed", "requested_speed":"high"}),
    }
}

// Independent physical level model of the published inverted rc-switch tuple:
// high sync marker, then 24 low/high symbols, then the long low sync interval.
fn levels(case: &Case) -> Vec<(bool, u32)> {
    let mut levels = vec![(false, case.leading_us)];
    for row in 0..case.repeats {
        let command = if row + 1 == case.repeats {
            case.last_command.unwrap_or(case.command)
        } else {
            case.command
        };
        let word = (u32::from(case.prefix) << 12) | (10 << 8) | u32::from(command);
        levels.push((true, 400));
        for shift in (0..24).rev() {
            if word & (1 << shift) != 0 {
                levels.extend([(false, 800), (true, 400)]);
            } else {
                levels.extend([(false, 400), (true, 800)]);
            }
        }
        levels.push((false, 13_600));
    }
    levels.push((false, 50_000));
    levels
}

fn noise(state: &mut u64) -> f64 {
    *state ^= *state << 13;
    *state ^= *state >> 7;
    *state ^= *state << 17;
    ((*state & 255) as f64 / 255.0 - 0.5) * 2.0
}

pub(crate) fn synthesize(case: &Case) -> Vec<u8> {
    let levels = levels(case);
    // Convert cumulative time boundaries to samples, avoiding per-symbol
    // rounding drift at the 250 kS/s reference rate.
    let duration_us: u64 = levels.iter().map(|(_, us)| u64::from(*us)).sum();
    let sample_count = duration_us * u64::from(case.rate) / 1_000_000;
    assert!(sample_count * 2 <= MAX_IQ_BYTES as u64);
    let mut bytes = Vec::with_capacity(sample_count as usize * 2);
    let angle = std::f64::consts::TAU * case.offset / f64::from(case.rate);
    let (step_sin, step_cos) = angle.sin_cos();
    let (mut cos, mut sin) = (1.0_f64, 0.0_f64);
    let mut random = 0xd1b5_4a32_d192_ed03_u64;
    let (mut time_us, mut emitted) = (0_u64, 0_u64);
    for (high, duration) in levels {
        time_us += u64::from(duration);
        let end = time_us * u64::from(case.rate) / 1_000_000;
        let amplitude = if high && case.signal {
            case.amplitude
        } else {
            0.0
        };
        for _ in emitted..end {
            let i = (amplitude * cos + noise(&mut random))
                .round()
                .clamp(-127.0, 127.0);
            let q = (amplitude * sin + noise(&mut random))
                .round()
                .clamp(-127.0, 127.0);
            bytes.extend([i as i8 as u8, q as i8 as u8]);
            (cos, sin) = (
                cos * step_cos - sin * step_sin,
                sin * step_cos + cos * step_sin,
            );
        }
        emitted = end;
    }
    if let Some(end_us) = case.truncate_us {
        bytes.truncate((u64::from(end_us) * u64::from(case.rate) / 1_000_000 * 2) as usize);
    }
    bytes
}

fn cases() -> Vec<Case> {
    let mut cases = vec![
        valid("control_250ksps", 250_000, 20_000.0),
        valid("hackrf_format_8msps", 8_000_000, 20_000.0),
        valid("negative_offset_520khz", 8_000_000, -520_000.0),
        valid("positive_offset_520khz", 8_000_000, 520_000.0),
        valid("noise_only", 8_000_000, 20_000.0),
        valid("wrong_prefix", 8_000_000, 20_000.0),
        valid("insufficient_repeats", 8_000_000, 20_000.0),
        valid("light_dim", 8_000_000, 20_000.0),
        valid("color_command_unsupported", 8_000_000, 20_000.0),
        valid("late_burst", 8_000_000, 20_000.0),
        valid("conflicting_frames", 8_000_000, 20_000.0),
        valid("four_matching_frames", 8_000_000, 20_000.0),
        valid("truncated_final_frame", 8_000_000, 20_000.0),
    ];
    cases[4].signal = false;
    cases[4].expected = json!({"outcome":"no_message"});
    cases[5].prefix = 0xfc5;
    cases[5].expected = json!({"outcome":"no_message"});
    cases[6].repeats = 2;
    cases[6].expected = json!({"outcome":"insufficient_repeats", "valid_frames":2});
    cases[7].command = 0x6e;
    cases[7].expected = json!({"outcome":"decoded_candidate", "address_code":10,
        "command_code":110, "action":"light_dim"});
    cases[8].command = 0x6d;
    cases[8].expected =
        json!({"outcome":"unsupported_command", "address_code":10, "command_code":109});
    cases[9].leading_us = 200_000;
    cases[10].last_command = Some(0x75);
    cases[10].expected = json!({"outcome":"invalid_frame"});
    cases[11].repeats = 4;
    cases[12].truncate_us = Some(145_600);
    cases[12].expected = json!({"outcome":"insufficient_repeats", "valid_frames":2});
    let mut weak = valid("weak_8msps", 8_000_000, -520_000.0);
    weak.amplitude = 16.0;
    cases.push(weak);
    for (name, repeats, leading_us) in [
        ("weak_40ms_lead_in", 3, 40_000),
        ("weak_five_repeats", 5, 40_000),
        ("weak_eight_repeats", 8, 40_000),
        ("weak_ten_repeats", 10, 10_000),
    ] {
        let mut weak = valid(name, 8_000_000, -520_000.0);
        weak.amplitude = 16.0;
        weak.repeats = repeats;
        weak.leading_us = leading_us;
        cases.push(weak);
    }
    let mut weak_wrong = valid("weak_wrong_prefix", 8_000_000, -520_000.0);
    weak_wrong.amplitude = 16.0;
    weak_wrong.prefix = 0xfc5;
    weak_wrong.expected = json!({"outcome":"no_message"});
    cases.push(weak_wrong);
    let mut weak_conflict = valid("weak_conflicting_repeats", 8_000_000, -520_000.0);
    weak_conflict.amplitude = 16.0;
    weak_conflict.repeats = 5;
    weak_conflict.last_command = Some(0x75);
    weak_conflict.expected = json!({"outcome":"invalid_frame"});
    cases.push(weak_conflict);
    cases
}

#[allow(dead_code)] // Reused by the separate channel diagnostics test executable.
pub(crate) fn channel_cases() -> Vec<Case> {
    let mut cases = Vec::new();
    for (name, command, signal, prefix, last_command, expected) in [
        (
            "weak_light_71",
            0x71,
            true,
            0xfc6,
            None,
            json!({"outcome":"decoded_candidate","address_code":10,"command_code":113,"action":"light_toggle"}),
        ),
        (
            "weak_light_72",
            0x72,
            true,
            0xfc6,
            None,
            json!({"outcome":"decoded_candidate","address_code":10,"command_code":114,"action":"light_toggle"}),
        ),
        (
            "noise_only",
            0x71,
            false,
            0xfc6,
            None,
            json!({"outcome":"no_message"}),
        ),
        (
            "wrong_prefix",
            0x71,
            true,
            0xfc5,
            None,
            json!({"outcome":"no_message"}),
        ),
        (
            "conflicting_repeats",
            0x71,
            true,
            0xfc6,
            Some(0x72),
            json!({"outcome":"invalid_frame"}),
        ),
    ] {
        let mut case = valid(name, 8_000_000, -520_000.0);
        case.amplitude = 2.0; // Measured live fixture has only a few CS8 counts.
        case.command = command;
        case.signal = signal;
        case.prefix = prefix;
        case.last_command = last_command;
        case.expected = expected;
        cases.push(case);
    }
    cases
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args_os().collect();
    if !(2..=3).contains(&args.len()) {
        bail!("usage: tx028_iq_evaluation /absolute/path/to/rtl_433 [case_name]");
    }
    let executable = PathBuf::from(&args[1]);
    let only = args.get(2).map(|s| s.to_string_lossy());
    let cancelled = Arc::new(AtomicBool::new(false));
    let flag = cancelled.clone();
    ctrlc::set_handler(move || flag.store(true, Ordering::Relaxed))?;
    let mut results = Vec::new();
    for (index, case) in cases().into_iter().enumerate() {
        if only.as_ref().is_some_and(|name| name != case.name) {
            continue;
        }
        let generation = Instant::now();
        let iq = synthesize(&case);
        let generation_seconds = generation.elapsed().as_secs_f64();
        let started = Instant::now();
        let report = decode_iq_evaluation(&executable, &iq, case.rate, &cancelled);
        let decode_seconds = started.elapsed().as_secs_f64();
        let actual = serde_json::to_value(&report.result)?;
        let samples = iq.len() as u64 / 2;
        let first_sample = (index as u64 + 10) * u64::from(case.rate);
        results.push(json!({
            "name":case.name, "source":"synthetic_iq_generated_in_rust",
            "format":"cs8", "sample_rate_hz":case.rate,
            "synthetic_capture_center_hz":304_500_000,
            "synthetic_carrier_offset_hz":case.offset,
            "synthetic_on_amplitude_cs8":case.amplitude,
            "input_bytes":iq.len(), "sample_count":samples,
            "batch_first_sample":first_sample, "batch_end_sample_exclusive":first_sample+samples,
            "timing_scope":"supplied_batch_only_not_packet_timestamp",
            "represented_seconds":samples as f64 / f64::from(case.rate),
            "generation_seconds":generation_seconds, "decode_seconds":decode_seconds,
            "input_megabytes_per_decode_second":iq.len() as f64 / 1_000_000.0 / decode_seconds,
            "expected":case.expected, "actual":actual, "passed":actual==case.expected,
            "provenance":report.provenance
        }));
    }
    if results.is_empty() {
        bail!("unknown evaluation case");
    }
    let passed = results.iter().all(|r| r["passed"] == true);
    let output = json!({
        "schema":"surf.tx028_iq_transport_evaluation.v1", "cases":results, "passed":passed,
        "hardware_accessed":false, "iq_written_to_files":false, "iq_in_python_or_mcp":false,
        "live_integration":false, "m2_complete":false
    });
    let mut stdout = std::io::stdout().lock();
    serde_json::to_writer(&mut stdout, &output)?;
    writeln!(stdout)?;
    // Failed expectations are recorded as structured evidence, not samples.
    if !passed {
        std::process::exit(1);
    }
    Ok(())
}

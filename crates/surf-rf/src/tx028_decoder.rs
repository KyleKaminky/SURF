//! Bounded, offline TX028-RS candidate decoding. No receiver access.
//!
//! The caller supplies a trusted local rtl_433 executable and integer pulse
//! durations. The feature-gated survey probe can also decode a filtered window.
//! The opt-in IQ evaluation is governed by docs/decisions/0001-local-decoder-iq-evaluation.md.
use serde::{Deserialize, Serialize};
#[cfg(feature = "tx028-iq-evaluation")]
use serde_json::Value;
use std::{
    fmt::Write as _,
    io::{self, Read, Write},
    os::{fd::AsRawFd, unix::process::CommandExt},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::atomic::{AtomicBool, Ordering},
    thread,
    time::{Duration, Instant},
};

pub const MAX_PULSES: usize = 512;
pub const MAX_DURATION_US: u64 = 2_000_000;
pub const MAX_INPUT_BYTES: usize = 8_192;
pub const MAX_STDOUT_BYTES: usize = 4_096;
pub const MAX_STDERR_BYTES: usize = 8_192;
pub const MAX_WALL_TIME: Duration = Duration::from_secs(2);
pub const PROFILE_REVISION: &str = "tx028-rs-pulses-v1";
const PROFILE: &str = include_str!("../../../tools/m2/tx028/pulse-profile.txt");

#[cfg(feature = "tx028-iq-evaluation")]
pub const MAX_IQ_DURATION_US: u64 = 500_000;
#[cfg(feature = "tx028-iq-evaluation")]
pub const MAX_IQ_BYTES: usize = 8_000_000;
#[cfg(feature = "tx028-iq-evaluation")]
const IQ_PROFILE: &str = include_str!("../../../tools/m2/tx028/iq-profile.txt");

#[cfg(feature = "tx028-iq-evaluation")]
mod pulse_diagnostics;
#[cfg(feature = "tx028-iq-evaluation")]
pub use pulse_diagnostics::diagnose_channel_iq;

#[derive(Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Speed {
    High,
    Medium,
    Low,
}

#[derive(Debug, Serialize, PartialEq, Eq)]
#[serde(tag = "action", rename_all = "snake_case")]
pub enum RequestedAction {
    FanSpeed { requested_speed: Speed },
    FanOff,
    PowerToggle,
    LightToggle,
    LightDim,
}

#[derive(Debug, Serialize, PartialEq, Eq)]
#[serde(tag = "outcome", rename_all = "snake_case")]
pub enum DecodeOutcome {
    DecodedCandidate {
        address_code: u8,
        command_code: u8,
        #[serde(flatten)]
        request: RequestedAction,
    },
    UnsupportedCommand {
        address_code: u8,
        command_code: u8,
    },
    NoMessage,
    InsufficientRepeats {
        valid_frames: u8,
    },
    InvalidFrame,
    InvalidOutput,
    InvalidInput {
        reason: &'static str,
    },
    Unavailable,
    FailedToStart,
    WorkerFailed {
        exit_code: Option<i32>,
    },
    IoFailure,
    OutputLimit {
        stream: &'static str,
    },
    TimedOut,
    Cancelled,
}

#[derive(Debug, Serialize)]
pub struct DecoderProvenance {
    pub engine: &'static str,
    pub profile_revision: &'static str,
    pub protocol_validation: &'static str,
    // A path does not establish the executable's version. The offline verifier
    // separately records its hash and the verified source/build manifest.
    pub executable: PathBuf,
}

#[derive(Debug, Serialize)]
pub struct DecodeReport {
    #[serde(flatten)]
    pub result: DecodeOutcome,
    pub provenance: DecoderProvenance,
}

/// A bounded result from rtl_433's built-in decoders. These are decoder claims,
/// not verified device identities or a frequency association.
#[cfg(feature = "tx028-iq-evaluation")]
#[derive(Debug, Serialize)]
pub struct BuiltinDecodeReport {
    pub outcome: &'static str,
    pub records: Vec<Value>,
    pub worker_error: Option<DecodeOutcome>,
    pub engine: &'static str,
    pub executable: PathBuf,
    pub validation: &'static str,
}

/// Feed one isolated, bounded channel to the built-in rtl_433 decoders.
/// IQ stays in Rust and the pinned radio-disabled child process.
#[cfg(feature = "tx028-iq-evaluation")]
pub fn decode_iq_builtin(
    executable: &Path,
    cs8_iq: &[u8],
    sample_rate_hz: u32,
    cancelled: &AtomicBool,
) -> BuiltinDecodeReport {
    let result = if cancelled.load(Ordering::Relaxed) {
        Err(DecodeOutcome::Cancelled)
    } else if !matches!(sample_rate_hz, 125_000 | 250_000 | 8_000_000) {
        Err(DecodeOutcome::InvalidInput {
            reason: "sample_rate",
        })
    } else if cs8_iq.is_empty()
        || cs8_iq.len() % 2 != 0
        || cs8_iq.len() > MAX_IQ_BYTES
        || cs8_iq.len() as u64 / 2 > u64::from(sample_rate_hz) * MAX_IQ_DURATION_US / 1_000_000
    {
        Err(DecodeOutcome::InvalidInput {
            reason: "iq_window_limit",
        })
    } else {
        run_worker(
            executable,
            cs8_iq,
            sample_rate_hz,
            "cs8:-",
            cancelled,
            MAX_WALL_TIME,
            WorkerMode::Builtin,
        )
        .and_then(|(stdout, _)| normalize_builtin(&stdout))
    };
    let (outcome, records, worker_error) = match result {
        Ok(records) if records.is_empty() => ("no_message", records, None),
        Ok(records) => ("decoded_candidate", records, None),
        Err(error) => ("failed", Vec::new(), Some(error)),
    };
    BuiltinDecodeReport {
        outcome,
        records,
        worker_error,
        engine: "rtl_433",
        executable: executable.to_owned(),
        validation: "unverified_builtin_decoder_claim",
    }
}

#[cfg(feature = "tx028-iq-evaluation")]
fn normalize_builtin(stdout: &[u8]) -> Result<Vec<Value>, DecodeOutcome> {
    let text = std::str::from_utf8(stdout).map_err(|_| DecodeOutcome::InvalidOutput)?;
    let mut records = Vec::new();
    for line in text.lines().filter(|line| !line.trim().is_empty()) {
        if records.len() == 12 {
            return Err(DecodeOutcome::OutputLimit { stream: "records" });
        }
        let value: Value = serde_json::from_str(line).map_err(|_| DecodeOutcome::InvalidOutput)?;
        let fields = value.as_object().ok_or(DecodeOutcome::InvalidOutput)?;
        if !fields.get("model").is_some_and(Value::is_string) || fields.len() > 32 {
            return Err(DecodeOutcome::InvalidOutput);
        }
        let mut bounded = serde_json::Map::new();
        for (key, value) in fields {
            if key.len() > 64
                || !key
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
            {
                return Err(DecodeOutcome::InvalidOutput);
            }
            match value {
                Value::String(text) if text.len() <= 128 && !text.chars().any(char::is_control) => {
                }
                Value::Bool(_) | Value::Number(_) | Value::Null => {}
                _ => return Err(DecodeOutcome::InvalidOutput),
            }
            bounded.insert(key.clone(), value.clone());
        }
        records.push(Value::Object(bounded));
    }
    Ok(records)
}

/// Decode one bounded metadata batch. Durations are [high_us, low_us].
///
/// Success means a candidate command request, not device identity, physical
/// state, integrity/authentication, or live validation. No received strings or
/// decoder diagnostic text are forwarded.
pub fn decode_pulses(
    executable: &Path,
    pulses: &[[u32; 2]],
    cancelled: &AtomicBool,
) -> DecodeReport {
    DecodeReport {
        result: decode_bounded(executable, pulses, cancelled, MAX_WALL_TIME),
        provenance: DecoderProvenance {
            engine: "rtl_433",
            profile_revision: PROFILE_REVISION,
            protocol_validation: "reference_only",
            executable: executable.to_owned(),
        },
    }
}

/// Experimental private-pipe input, supplied only by Rust. The optional probe
/// may load a validated local fixture under architecture decision 0002.
/// Synthetic data and the separately authorized bounded capture probe only.
/// The caller owns batch timing; decoder timestamps are deliberately disabled.
#[cfg(feature = "tx028-iq-evaluation")]
pub fn decode_iq_evaluation(
    executable: &Path,
    cs8_iq: &[u8],
    sample_rate_hz: u32,
    cancelled: &AtomicBool,
) -> DecodeReport {
    let result = if cancelled.load(Ordering::Relaxed) {
        DecodeOutcome::Cancelled
    } else if !matches!(sample_rate_hz, 125_000 | 250_000 | 8_000_000) {
        DecodeOutcome::InvalidInput {
            reason: "sample_rate",
        }
    } else if cs8_iq.is_empty() || cs8_iq.len() % 2 != 0 {
        DecodeOutcome::InvalidInput {
            reason: "iq_sample_alignment",
        }
    } else if cs8_iq.len() > MAX_IQ_BYTES
        || cs8_iq.len() as u64 / 2 > u64::from(sample_rate_hz) * MAX_IQ_DURATION_US / 1_000_000
    {
        DecodeOutcome::InvalidInput {
            reason: "iq_window_limit",
        }
    } else {
        run_bounded(
            executable,
            cs8_iq,
            sample_rate_hz,
            "cs8:-",
            cancelled,
            MAX_WALL_TIME,
        )
    };
    DecodeReport {
        result,
        provenance: DecoderProvenance {
            engine: "rtl_433",
            profile_revision: "tx028-rs-iq-frames-v3-adaptive-repeats",
            protocol_validation: "reference_only",
            executable: executable.to_owned(),
        },
    }
}

fn encode_pulses(pulses: &[[u32; 2]]) -> Result<Vec<u8>, DecodeOutcome> {
    let invalid = |reason| DecodeOutcome::InvalidInput { reason };
    if pulses.is_empty() || pulses.len() > MAX_PULSES {
        return Err(invalid("pulse_count"));
    }
    let mut duration = 0_u64;
    let mut text = String::from(";pulse data\n;version 1\n;timescale 1us\n");
    for &[high, low] in pulses {
        if !(1..=100_000).contains(&high) || !(1..=100_000).contains(&low) {
            return Err(invalid("pulse_duration"));
        }
        duration += u64::from(high) + u64::from(low);
        if duration > MAX_DURATION_US {
            return Err(invalid("batch_duration"));
        }
        writeln!(text, "{high} {low}").expect("writing to String cannot fail");
        if text.len() > MAX_INPUT_BYTES {
            return Err(invalid("input_bytes"));
        }
    }
    Ok(text.into_bytes())
}

struct ChildGuard(Child);

impl Drop for ChildGuard {
    fn drop(&mut self) {
        // The child is placed in its own process group before exec. Also stop
        // descendants that could otherwise retain pipes after their parent exits.
        unsafe { libc::kill(-(self.0.id() as i32), libc::SIGKILL) };
        let _ = self.0.kill();
        let _ = self.0.wait(); // Reap on success, errors, cancellation, and panic.
    }
}

fn nonblocking(fd: &impl AsRawFd) -> io::Result<()> {
    // These descriptors are owned by this attempt and closed on return.
    let flags = unsafe { libc::fcntl(fd.as_raw_fd(), libc::F_GETFL) };
    if flags < 0
        || unsafe { libc::fcntl(fd.as_raw_fd(), libc::F_SETFL, flags | libc::O_NONBLOCK) } < 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

// Read at most one chunk each turn: an unending writer cannot starve the
// deadline/cancellation checks or the other pipe. Never retain beyond the cap.
fn drain(
    pipe: &mut impl Read,
    bytes: &mut Vec<u8>,
    limit: usize,
    stream: &'static str,
) -> Result<bool, DecodeOutcome> {
    let mut chunk = [0_u8; 1024];
    match pipe.read(&mut chunk) {
        Ok(0) => Ok(true),
        Ok(n) => {
            if n > limit.saturating_sub(bytes.len()) {
                return Err(DecodeOutcome::OutputLimit { stream });
            }
            bytes.extend_from_slice(&chunk[..n]);
            Ok(false)
        }
        Err(e)
            if matches!(
                e.kind(),
                io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
            ) =>
        {
            Ok(false)
        }
        Err(_) => Err(DecodeOutcome::IoFailure),
    }
}

fn decode_bounded(
    executable: &Path,
    pulses: &[[u32; 2]],
    cancelled: &AtomicBool,
    timeout: Duration,
) -> DecodeOutcome {
    if cancelled.load(Ordering::Relaxed) {
        return DecodeOutcome::Cancelled;
    }
    let input = match encode_pulses(pulses) {
        Ok(input) => input,
        Err(outcome) => return outcome,
    };
    run_bounded(executable, &input, 1_000_000, "ook:-", cancelled, timeout)
}

fn run_bounded(
    executable: &Path,
    input: &[u8],
    sample_rate_hz: u32,
    input_format: &str,
    cancelled: &AtomicBool,
    timeout: Duration,
) -> DecodeOutcome {
    match run_worker(
        executable,
        input,
        sample_rate_hz,
        input_format,
        cancelled,
        timeout,
        WorkerMode::Tx028,
    ) {
        Ok((out, _)) => {
            #[cfg(feature = "tx028-iq-evaluation")]
            if input_format == "cs8:-" {
                return normalize_iq_frames(&out);
            }
            normalize(&out)
        }
        Err(outcome) => outcome,
    }
}

#[derive(Clone, Copy)]
enum WorkerMode {
    Tx028,
    #[cfg(feature = "tx028-iq-evaluation")]
    Tx028Analyze,
    #[cfg(feature = "tx028-iq-evaluation")]
    Builtin,
}

fn run_worker(
    executable: &Path,
    input: &[u8],
    sample_rate_hz: u32,
    input_format: &str,
    cancelled: &AtomicBool,
    timeout: Duration,
    mode: WorkerMode,
) -> Result<(Vec<u8>, Vec<u8>), DecodeOutcome> {
    // No PATH search, shell, client-supplied options, default config, network
    // source, or radio index. Format/rate come only from the two fixed entry points.
    if !executable.is_absolute() {
        return Err(DecodeOutcome::InvalidInput {
            reason: "executable_path",
        });
    }
    let started = Instant::now();
    let (use_profile, analyze) = match mode {
        WorkerMode::Tx028 => (true, false),
        #[cfg(feature = "tx028-iq-evaluation")]
        WorkerMode::Tx028Analyze => (true, true),
        #[cfg(feature = "tx028-iq-evaluation")]
        WorkerMode::Builtin => (false, false),
    };
    let profile = match input_format {
        #[cfg(feature = "tx028-iq-evaluation")]
        "cs8:-" => IQ_PROFILE.trim(),
        _ => PROFILE.trim(),
    };
    let mut command = Command::new(executable);
    // Diagnostic mode exposes only bounded unvalidated numeric fields. Removing
    // the reference prefix filter here never relaxes the normal decode guard.
    let diagnostic_profile = profile.replace(",match={13}fe30", "");
    command.args(["-c", "0"]);
    if use_profile {
        command.args([
            "-R",
            "0",
            "-X",
            if analyze {
                &diagnostic_profile
            } else {
                profile
            },
        ]);
    }
    if input_format == "cs8:-" {
        // The default fixed minimum misses the weaker synthetic fixture even
        // when its pulse model is correct. Reuse upstream's noise-adaptive
        // minimum; keep its SNR ratio and all frame/repeat guards unchanged.
        command.args(["-Y", "autolevel"]);
    }
    if analyze {
        command.arg("-A");
    }
    let child = command
        .args(["-F", "json", "-M", "time:off", "-s"])
        .arg(sample_rate_hz.to_string())
        .args(["-r", input_format])
        .env_clear()
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .process_group(0)
        .spawn();
    let child = match child {
        Ok(child) => child,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Err(DecodeOutcome::Unavailable),
        Err(_) => return Err(DecodeOutcome::FailedToStart),
    };
    let mut child = ChildGuard(child);
    let mut stdin = child.0.stdin.take();
    let mut stdout = child.0.stdout.take().expect("stdout was piped");
    let mut stderr = child.0.stderr.take().expect("stderr was piped");
    if nonblocking(stdin.as_ref().expect("stdin was piped")).is_err()
        || nonblocking(&stdout).is_err()
        || nonblocking(&stderr).is_err()
    {
        return Err(DecodeOutcome::IoFailure);
    }
    let (mut out, mut err) = (Vec::new(), Vec::new());
    let (mut out_eof, mut err_eof) = (false, false);
    let mut sent = 0;
    let mut status = None;
    loop {
        if cancelled.load(Ordering::Relaxed) {
            return Err(DecodeOutcome::Cancelled);
        }
        if started.elapsed() >= timeout.min(MAX_WALL_TIME) {
            return Err(DecodeOutcome::TimedOut);
        }
        if let Some(pipe) = stdin.as_mut() {
            match pipe.write(&input[sent..]) {
                Ok(0) => return Err(DecodeOutcome::IoFailure),
                Ok(n) => sent += n,
                Err(e)
                    if matches!(
                        e.kind(),
                        io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
                    ) => {}
                Err(e) if e.kind() == io::ErrorKind::BrokenPipe => stdin = None,
                Err(_) => return Err(DecodeOutcome::IoFailure),
            }
            if sent == input.len() {
                stdin = None; // EOF is required by rtl_433's offline input.
            }
        }
        if !out_eof {
            match drain(&mut stdout, &mut out, MAX_STDOUT_BYTES, "stdout") {
                Ok(eof) => out_eof = eof,
                Err(outcome) => return Err(outcome),
            }
        }
        if !err_eof {
            match drain(
                &mut stderr,
                &mut err,
                if analyze { 65_536 } else { MAX_STDERR_BYTES },
                "stderr",
            ) {
                Ok(eof) => err_eof = eof,
                Err(outcome) => return Err(outcome),
            }
        }
        if status.is_none() {
            match child.0.try_wait() {
                Ok(value) => status = value,
                Err(_) => return Err(DecodeOutcome::IoFailure),
            }
        }
        if let Some(status) = status {
            if !status.success() {
                // Never promote a partial record from a failed worker.
                return Err(DecodeOutcome::WorkerFailed {
                    exit_code: status.code(),
                });
            }
            if sent != input.len() {
                return Err(DecodeOutcome::IoFailure);
            }
            if out_eof && err_eof {
                return Ok((out, err));
            }
        }
        thread::sleep(Duration::from_millis(2));
    }
}

#[derive(Deserialize)]
struct FlexRecord {
    model: String,
    count: u32,
    num_rows: u32,
    len: u32,
    framing_bit: u32,
    prefix: u32,
    address_code: u8,
    command_code: u8,
}

fn normalize(stdout: &[u8]) -> DecodeOutcome {
    let text = match std::str::from_utf8(stdout) {
        Ok(text) => text,
        Err(_) => return DecodeOutcome::InvalidOutput,
    };
    let mut lines = text.lines().filter(|line| !line.trim().is_empty());
    let Some(line) = lines.next() else {
        return DecodeOutcome::NoMessage;
    };
    if lines.next().is_some() {
        return DecodeOutcome::InvalidFrame;
    }
    // Typed deserialization rejects bool-as-int, missing/duplicate fields,
    // overflow, and malformed JSON. Extra upstream fields are never forwarded.
    let row: FlexRecord = match serde_json::from_str(line) {
        Ok(row) => row,
        Err(_) => return DecodeOutcome::InvalidOutput,
    };
    validate_frame(row, 3)
}

fn validate_frame(row: FlexRecord, repeats: u32) -> DecodeOutcome {
    if row.model != "DawnSun-TX028-RS-candidate"
        || row.count != repeats
        || row.num_rows != repeats
        || row.len != 25
        || row.framing_bit != 1
        || row.prefix != 0xfc6
        || row.address_code > 15
    {
        return DecodeOutcome::InvalidFrame;
    }
    let request = match row.command_code {
        0x74 => RequestedAction::FanSpeed {
            requested_speed: Speed::High,
        },
        0x75 => RequestedAction::FanSpeed {
            requested_speed: Speed::Medium,
        },
        0x76 => RequestedAction::FanSpeed {
            requested_speed: Speed::Low,
        },
        0x77 => RequestedAction::FanOff,
        0x7e | 0x7d => RequestedAction::PowerToggle,
        0x72 | 0x71 => RequestedAction::LightToggle,
        0x6e => RequestedAction::LightDim,
        command_code => {
            return DecodeOutcome::UnsupportedCommand {
                address_code: row.address_code,
                command_code,
            }
        }
    };
    DecodeOutcome::DecodedCandidate {
        address_code: row.address_code,
        command_code: row.command_code,
        request,
    }
}

// The IQ frontend splits the reference's 13.6 ms gaps into individual
// packages. Require at least three agreeing frames, with a hard cap of twelve
// per bounded window. Button presses and radio retransmissions are different
// counts. Any conflict or malformed frame rejects the whole candidate.
#[cfg(feature = "tx028-iq-evaluation")]
fn normalize_iq_frames(stdout: &[u8]) -> DecodeOutcome {
    let text = match std::str::from_utf8(stdout) {
        Ok(text) => text,
        Err(_) => return DecodeOutcome::InvalidOutput,
    };
    let mut frames = Vec::with_capacity(12);
    for line in text.lines().filter(|line| !line.trim().is_empty()) {
        if frames.len() == 12 {
            return DecodeOutcome::InvalidFrame;
        }
        let row: FlexRecord = match serde_json::from_str(line) {
            Ok(row) => row,
            Err(_) => return DecodeOutcome::InvalidOutput,
        };
        let normalized = validate_frame(row, 1);
        if !matches!(
            normalized,
            DecodeOutcome::DecodedCandidate { .. } | DecodeOutcome::UnsupportedCommand { .. }
        ) {
            return normalized;
        }
        frames.push(normalized);
    }
    if frames.is_empty() {
        return DecodeOutcome::NoMessage;
    }
    if frames.iter().any(|frame| frame != &frames[0]) {
        return DecodeOutcome::InvalidFrame;
    }
    if frames.len() < 3 {
        return DecodeOutcome::InsufficientRepeats {
            valid_frames: frames.len() as u8,
        };
    }
    frames.remove(0)
}

#[cfg(test)]
mod tests;

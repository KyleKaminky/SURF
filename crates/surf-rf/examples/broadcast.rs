//! Exclusive, bounded receive-only broadcast applications. No sample-bearing IPC.
#[path = "support/adsb.rs"]
mod adsb;
#[path = "support/ais.rs"]
mod ais;
#[path = "support/aprs.rs"]
mod aprs;
#[path = "../src/control.rs"]
mod control;
#[path = "support/fm_rds.rs"]
mod fm_rds;
#[path = "support/hdlc.rs"]
mod hdlc;
#[allow(dead_code)]
#[path = "../src/io_control.rs"]
mod io_control;
#[allow(dead_code)]
#[path = "../src/native.rs"]
mod native;
#[path = "support/probe_io.rs"]
mod probe_io;
#[path = "support/radio_filter.rs"]
mod radio_filter;
#[allow(dead_code)]
#[path = "../src/source.rs"]
mod source;

use anyhow::{ensure, Context, Result};
use clap::{Parser, ValueEnum};
use control::CaptureControl;
use probe_io::{acquire_lease, emit};
use rustfft::num_complex::Complex32;
use serde_json::{json, Value};
use source::IqSource;
use std::{
    sync::{atomic::Ordering, mpsc::sync_channel},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

const RATE: u32 = 8_000_000;
const BLOCK: usize = 4096;

#[derive(Default)]
struct Coverage {
    processed: u64,
    expected: u64,
    gaps: u64,
}

impl Coverage {
    fn advance(&mut self, first: u64, n: usize) {
        self.gaps += u64::from(self.expected != first);
        self.expected = first + n as u64;
        self.processed += n as u64;
    }

    fn report(&self, data: &mut Value, live: bool) {
        data["processed_samples"] = json!(self.processed);
        data["sample_discontinuities"] = json!(self.gaps);
        if live {
            // Absolute time of the last processed block's end. Includes gaps,
            // excludes queued or partial samples left unread at shutdown.
            data["sample_end_exclusive"] = json!(self.expected);
        }
    }
}

#[derive(Clone, Copy, ValueEnum)]
enum Application {
    Adsb,
    Ais,
    Aprs,
    FmRds,
}

/// A decoder sees blocks of up to 4096 samples at 8 MS/s with the tuner
/// 500 kHz high. A jump in first_sample signals a discontinuity.
trait Broadcast: Sized {
    fn new(frequency_hz: u64) -> Self;
    fn push(&mut self, samples: &[Complex32], first_sample: u64);
    fn result(&self) -> serde_json::Value;
    fn fixture(samples: &mut [Complex32], first_sample: u64);
    fn live_fixture(samples: &mut [Complex32], first_sample: u64) {
        Self::fixture(samples, first_sample);
    }
}

#[derive(Clone, Copy, ValueEnum)]
enum Source {
    HackrfNative,
    Simulated,
}
#[derive(Parser)]
struct Args {
    #[arg(long)]
    application: Application,
    #[arg(long)]
    frequency_hz: u64,
    #[arg(long)]
    duration_seconds: f64,
    #[arg(long)]
    source: Source,
    #[arg(long)]
    lease_fd: Option<i32>,
    /// Publish periodic decoder snapshots as well as the terminal summary.
    #[arg(long)]
    live: bool,
}

fn main() -> Result<()> {
    let args = Args::parse();
    let frequency = args.frequency_hz;
    match args.application {
        Application::Adsb => {
            ensure!(frequency == 1_090_000_000, "ADS-B requires 1090 MHz");
            listen::<adsb::Decoder>(&args, "adsb", 32, 32)
        }
        Application::Ais => {
            ensure!(
                frequency == 162_000_000,
                "AIS requires the 162 MHz channel pair"
            );
            listen::<ais::Decoder>(&args, "ais", 24, 24)
        }
        Application::Aprs => {
            ensure!(frequency == 144_390_000, "APRS requires 144.39 MHz");
            listen::<aprs::Decoder>(&args, "aprs", 24, 24)
        }
        Application::FmRds => {
            ensure!(
                (87_500_000..=108_000_000).contains(&frequency),
                "invalid FM channel"
            );
            ensure!(
                !matches!(args.source, Source::Simulated) || frequency == 97_300_000,
                "FM RDS simulation uses 97.3 MHz"
            );
            listen::<fm_rds::Decoder>(&args, "fm-rds", 16, 20)
        }
    }
}

fn listen<D: Broadcast>(args: &Args, name: &str, lna: u8, vga: u8) -> Result<()> {
    let frequency = args.frequency_hz;
    let mut decoder = D::new(frequency);
    let simulated = matches!(args.source, Source::Simulated);
    let center = frequency + 500_000;
    let max_duration = if args.live { 600.0 } else { 120.0 };
    ensure!(
        (1.0..=max_duration).contains(&args.duration_seconds),
        "duration must be 1..{max_duration} s"
    );
    ensure!(
        !simulated || args.duration_seconds == 2.0,
        "simulation uses two sample seconds"
    );
    let _output = io_control::NonblockingFd::new(1)?;
    let _lease = if simulated {
        None
    } else {
        Some(acquire_lease(args.lease_fd)?)
    };
    let mut report = json!({
        "schema": "surf.broadcast.v1",
        "source": if simulated { "simulated" } else { "hackrf-native" },
        "application": name, "frequency_hz":frequency, "center_freq_hz":center,
        "sample_rate_hz": RATE, "duration_seconds": args.duration_seconds,
        "lna_gain_db": (!simulated).then_some(lna), "vga_gain_db": (!simulated).then_some(vga),
    });
    let mut receiver = if simulated {
        None
    } else {
        match native::NativeSource::open(None, center, RATE, false, lna, vga) {
            Ok(receiver) => Some(receiver),
            Err(_) => {
                report["status"] = json!("failed");
                report["failure_stage"] = json!("receiver_open");
                if args.live {
                    report["sample_end_exclusive"] = json!(0);
                }
                return emit(&report);
            }
        }
    };
    let limit = if simulated {
        12.0
    } else {
        args.duration_seconds
    };
    let control = CaptureControl::new(Some(Duration::from_secs_f64(limit)));
    let signal = control.cancelled.clone();
    ctrlc::set_handler(move || signal.store(true, Ordering::Relaxed))?;
    let anchor = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64();
    let capture = format!("{}-{}-{}", name, (anchor * 1e6) as u64, std::process::id());
    let start = Instant::now();
    report["capture_id"] = json!(capture);
    report["host_utc_anchor"] = json!(anchor);
    let snapshot =
        |decoder: &D, rx: &Option<native::NativeSource>, coverage: &Coverage, clipped: u64| {
            let mut data = report.clone();
            data["capture_elapsed_seconds"] = json!(start.elapsed().as_secs_f64());
            coverage.report(&mut data, args.live);
            data["clipped_components"] = json!(clipped);
            data["final_receiver_health"] = json!(rx.as_ref().map(IqSource::stats));
            data["result"] = decoder.result();
            data
        };
    // A slow reader must not stall the sample loop. One pending snapshot
    // and one in flight, each bounded by the decoder's result limits.
    let feed = args.live.then(|| {
        let (sender, updates) = sync_channel::<Value>(1);
        let writer = thread::spawn(move || updates.iter().try_for_each(|value| emit(&value)));
        (sender, writer)
    });
    let period = u64::from(RATE) / if simulated { 4 } else { 1 };
    let mut next_update = period;
    let mut samples = [Complex32::default(); BLOCK];
    let mut coverage = Coverage::default();
    let mut clipped = 0_u64;
    let mut failure = None;
    while !control.stopped() {
        let (first, n) = if let Some(rx) = &mut receiver {
            match rx.read_into(&mut samples, &control) {
                Ok(Some(frame)) => (frame.first_sample, BLOCK),
                Ok(None) => break,
                Err(_) => {
                    failure = Some("receiving_samples");
                    break;
                }
            }
        } else {
            let processed = coverage.processed;
            let remaining = 2 * u64::from(RATE) - processed;
            if remaining == 0 {
                break;
            }
            let n = BLOCK.min(remaining as usize);
            if args.live {
                D::live_fixture(&mut samples[..n], processed);
            } else {
                D::fixture(&mut samples[..n], processed);
            }
            (processed, n)
        };
        if coverage.processed == 0 {
            emit(&json!({"event":"listening", "capture_id":capture, "sample_flow_verified":true}))?;
        }
        coverage.advance(first, n);
        for s in &samples[..n] {
            clipped += u64::from(s.re <= -1.0 || s.re >= 127.0 / 128.0);
            clipped += u64::from(s.im <= -1.0 || s.im >= 127.0 / 128.0);
        }
        decoder.push(&samples[..n], first);
        if let Some((sender, _)) = &feed {
            if coverage.processed >= next_update {
                if simulated {
                    let target = Duration::from_secs_f64(next_update as f64 / f64::from(RATE));
                    thread::sleep(target.saturating_sub(start.elapsed()));
                }
                let mut update = snapshot(&decoder, &receiver, &coverage, clipped);
                update["event"] = json!("broadcast");
                update["status"] = json!("listening");
                update["failure_stage"] = Value::Null;
                if sender.try_send(update).is_err() {
                    failure = Some("snapshot_output");
                    break;
                }
                next_update += period;
            }
        }
    }
    if let Some(rx) = &mut receiver {
        if rx.stop().is_err() {
            failure.get_or_insert("stopping_receiver");
        }
    }
    let cancelled = control.cancelled.load(Ordering::Relaxed);
    if !cancelled
        && (coverage.processed == 0 || simulated && coverage.processed < 2 * u64::from(RATE))
    {
        failure.get_or_insert("incomplete_capture");
    }
    let mut report = snapshot(&decoder, &receiver, &coverage, clipped);
    if let Some((sender, writer)) = feed {
        drop(sender);
        writer
            .join()
            .ok()
            .context("failed to join the broadcast snapshot writer")??;
    }
    report["status"] = json!(if failure.is_some() {
        "failed"
    } else if cancelled {
        "cancelled"
    } else {
        "completed"
    });
    report["failure_stage"] = json!(failure);
    emit(&report)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn live_timeline_counts_gaps_without_inflating_sample_time() {
        let mut coverage = Coverage::default();
        let mut data = json!({});
        coverage.report(&mut data, true);
        assert_eq!(data["sample_end_exclusive"], 0);
        coverage.advance(0, BLOCK);
        coverage.report(&mut data, true);
        assert_eq!(data["sample_end_exclusive"], data["processed_samples"]);

        let resume = 1_u64 << 32;
        coverage.advance(resume, BLOCK);
        coverage.advance(resume + BLOCK as u64, 17);
        coverage.report(&mut data, true);
        assert_eq!(data["sample_end_exclusive"], resume + BLOCK as u64 + 17);
        assert_eq!(data["processed_samples"], 2 * BLOCK + 17);
        assert_eq!(data["sample_discontinuities"], 1);
        let mut normal = json!({});
        coverage.report(&mut normal, false);
        assert!(normal.get("sample_end_exclusive").is_none());
    }
}

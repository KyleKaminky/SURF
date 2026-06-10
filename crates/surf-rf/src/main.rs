mod config;
mod dsp;
mod event;
mod source;

use anyhow::{Context, Result};
use clap::Parser;
use config::{Cli, SourceKind};
use dsp::{BurstTracker, SpectrumAnalyzer};
use event::RfEvent;
use source::{HackrfCliSource, IqSource, SimulatedSource};
use std::io::{self, Write};

fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter("surf_rf=info,warn")
        .with_writer(io::stderr)
        .init();

    let cli = Cli::parse();
    validate_cli(&cli)?;

    let mut source: Box<dyn IqSource> = match cli.source {
        SourceKind::Simulated => Box::new(SimulatedSource::new(cli.sample_rate_hz)),
        SourceKind::Hackrf => Box::new(
            HackrfCliSource::spawn(
                &cli.hackrf_transfer_path,
                cli.center_freq_hz,
                cli.sample_rate_hz,
                cli.amp_enable,
                cli.lna_gain_db,
                cli.vga_gain_db,
            )
            .context("could not initialize HackRF source")?,
        ),
    };

    let analyzer = SpectrumAnalyzer::new(
        cli.fft_size,
        cli.sample_rate_hz,
        cli.center_freq_hz,
        cli.burst_threshold_db,
        cli.dc_suppression_bins,
    );
    let mut tracker = BurstTracker::new((cli.sample_rate_hz / cli.fft_size as u32) as u64 * 4);
    let mut stdout = io::BufWriter::new(io::stdout());
    let mut frame_count = 0_u64;

    loop {
        if cli.frames.is_some_and(|limit| frame_count >= limit) {
            break;
        }

        let samples = source
            .read_samples(cli.fft_size)
            .context("failed to read IQ samples")?;
        let snapshot = analyzer.analyze(&samples);

        if let Some(candidate) = snapshot.candidate.as_ref() {
            let duration_ms = tracker.duration_ms(&snapshot).unwrap_or_default();
            let event = RfEvent::new(
                candidate.frequency_hz,
                snapshot.timestamp,
                candidate.power_db,
                candidate.noise_floor_db,
                candidate.bandwidth_hz,
                duration_ms,
                candidate.modulation_guess,
                source.name(),
            );

            serde_json::to_writer(&mut stdout, &event)?;
            writeln!(&mut stdout)?;
            stdout.flush()?;
        }

        frame_count += 1;
    }

    Ok(())
}

fn validate_cli(cli: &Cli) -> Result<()> {
    anyhow::ensure!(
        cli.fft_size.is_power_of_two(),
        "--fft-size must be a power of two"
    );
    anyhow::ensure!(cli.fft_size >= 128, "--fft-size must be at least 128");
    anyhow::ensure!(cli.sample_rate_hz > 0, "--sample-rate-hz must be positive");
    anyhow::ensure!(
        cli.dc_suppression_bins < cli.fft_size / 2,
        "--dc-suppression-bins must be less than half the FFT size"
    );
    Ok(())
}

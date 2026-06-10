use clap::{Parser, ValueEnum};
use std::path::PathBuf;

#[derive(Debug, Clone, Parser)]
#[command(author, version, about = "SURF Rust RF event generator")]
pub struct Cli {
    #[arg(long, value_enum, default_value = "simulated")]
    pub source: SourceKind,

    #[arg(long, default_value_t = 433_920_000)]
    pub center_freq_hz: u64,

    #[arg(long, default_value_t = 2_000_000)]
    pub sample_rate_hz: u32,

    #[arg(long, default_value_t = 2048)]
    pub fft_size: usize,

    #[arg(long, default_value_t = 12.0)]
    pub burst_threshold_db: f32,

    #[arg(long, default_value_t = 5)]
    pub dc_suppression_bins: usize,

    #[arg(long)]
    pub frames: Option<u64>,

    #[arg(long, default_value_t = false)]
    pub amp_enable: bool,

    #[arg(long, default_value_t = 16)]
    pub lna_gain_db: u8,

    #[arg(long, default_value_t = 20)]
    pub vga_gain_db: u8,

    #[arg(long, default_value = "hackrf_transfer")]
    pub hackrf_transfer_path: PathBuf,
}

#[derive(Debug, Copy, Clone, ValueEnum)]
pub enum SourceKind {
    Simulated,
    Hackrf,
}

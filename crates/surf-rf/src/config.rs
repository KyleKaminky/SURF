use crate::source::SimulatedInspectionKind;
use clap::{Parser, ValueEnum};
use std::path::PathBuf;

#[derive(Debug, Clone, Parser)]
#[command(author, version, about = "SURF Rust RF event generator")]
pub struct Cli {
    #[arg(long, value_enum, default_value = "simulated")]
    pub source: SourceKind,

    /// Legacy frame events or merged multi-signal observations (different schema).
    #[arg(long, value_enum, default_value = "events")]
    pub output: OutputKind,

    /// Single narrow channel for bounded modulation diagnostics (inspection output only).
    #[arg(long)]
    pub inspect_frequency_hz: Option<u64>,

    #[arg(long, default_value_t = 20_000)]
    pub inspect_bandwidth_hz: u32,

    /// Center frequency for bounded wide spectral co-occurrence diagnostics.
    #[arg(long)]
    pub wide_frequency_hz: Option<u64>,

    #[arg(long, default_value_t = 200_000)]
    pub wide_span_hz: u32,

    /// Emit bounded, best-effort peak-power rows during a fixed wide inspection.
    #[arg(long)]
    pub live_waterfall: bool,

    /// Known-truth synthetic fixture; only with simulated inspection output.
    #[arg(long, value_enum)]
    pub simulated_inspection_kind: Option<SimulatedInspectionKind>,

    /// Inclusive requested sweep bounds; sweep mode only.
    #[arg(long)]
    pub sweep_start_hz: Option<u64>,

    #[arg(long)]
    pub sweep_end_hz: Option<u64>,

    #[arg(long, default_value_t = 2.0)]
    pub sweep_dwell_seconds: f64,

    /// Adaptive quick-look duration; omitted for the fixed-dwell sweep.
    #[arg(long)]
    pub sweep_scan_seconds: Option<f64>,

    /// Confirmed signal-on time requested per adaptive target.
    #[arg(long)]
    pub sweep_target_seconds: Option<f64>,

    /// Maximum undetected interval to bridge inside an observation.
    #[arg(long, default_value_t = 150.0)]
    pub observation_gap_ms: f64,

    /// Peak-frequency distance from the initial track anchor; default: two FFT bins.
    #[arg(long)]
    pub observation_tolerance_hz: Option<u64>,

    /// Detections required before publishing a track; 1 disables confirmation filtering.
    #[arg(long, default_value_t = 3)]
    pub observation_min_detections: u64,

    /// A single peak this far above the estimated noise floor can confirm a track.
    #[arg(long, default_value_t = 30.0)]
    pub observation_confirm_snr_db: f32,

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

    /// Wall-clock capture limit in seconds; Ctrl-C/SIGTERM also stops capture.
    #[arg(long)]
    pub duration_seconds: Option<f64>,

    /// Explicit trusted libhackrf path for the hackrf-native backend.
    #[arg(long)]
    pub hackrf_library: Option<PathBuf>,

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
    /// Direct libhackrf receive with bounded buffers and drop accounting.
    HackrfNative,
}

#[derive(Debug, Copy, Clone, ValueEnum)]
pub enum OutputKind {
    Events,
    Observations,
    Inspection,
    WideInspection,
    Sweep,
    /// Check receiver access without starting a stream.
    ReceiverCheck,
}

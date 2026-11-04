use serde::Serialize;

#[derive(Debug, Clone, Serialize)]
pub struct RfEvent {
    pub schema_version: &'static str,
    pub frequency_hz: u64,
    pub timestamp: f64,
    pub power_db: f32,
    pub noise_floor_db: f32,
    pub bandwidth_hz: u64,
    pub burst_detected: bool,
    pub burst_duration_ms: f32,
    pub modulation_guess: ModulationGuess,
    pub source: String,
}

#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "UPPERCASE")]
pub enum ModulationGuess {
    Ook,
    Fsk,
    Unknown,
}

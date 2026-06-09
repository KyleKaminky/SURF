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

impl RfEvent {
    pub fn new(
        frequency_hz: u64,
        timestamp: f64,
        power_db: f32,
        noise_floor_db: f32,
        bandwidth_hz: u64,
        burst_duration_ms: f32,
        modulation_guess: ModulationGuess,
        source: impl Into<String>,
    ) -> Self {
        Self {
            schema_version: "surf.rf_event.v1",
            frequency_hz,
            timestamp,
            power_db,
            noise_floor_db,
            bandwidth_hz,
            burst_detected: true,
            burst_duration_ms,
            modulation_guess,
            source: source.into(),
        }
    }
}

#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "UPPERCASE")]
pub enum ModulationGuess {
    Ook,
    Fsk,
    Unknown,
}

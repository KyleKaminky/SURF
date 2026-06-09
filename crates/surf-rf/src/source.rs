use rustfft::num_complex::Complex32;
use std::f32::consts::TAU;
use std::io::Read;
use std::path::Path;
use std::process::{Child, ChildStdout, Command, Stdio};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum SourceError {
    #[error("failed to start hackrf_transfer: {0}")]
    StartHackrf(std::io::Error),

    #[error("hackrf_transfer did not expose stdout")]
    MissingStdout,

    #[error("failed to read IQ from source: {0}")]
    Read(std::io::Error),
}

pub trait IqSource {
    fn read_samples(&mut self, samples: usize) -> Result<Vec<Complex32>, SourceError>;
    fn name(&self) -> &'static str;
}

pub struct SimulatedSource {
    sample_rate_hz: u32,
    sample_index: u64,
    phase: f32,
}

impl SimulatedSource {
    pub fn new(sample_rate_hz: u32) -> Self {
        Self {
            sample_rate_hz,
            sample_index: 0,
            phase: 0.0,
        }
    }
}

impl IqSource for SimulatedSource {
    fn read_samples(&mut self, samples: usize) -> Result<Vec<Complex32>, SourceError> {
        let mut rng = rand::thread_rng();
        let mut out = Vec::with_capacity(samples);
        let period_samples = self.sample_rate_hz as u64;
        let burst_samples = (self.sample_rate_hz as f32 * 0.120) as u64;

        for _ in 0..samples {
            let position = self.sample_index % period_samples;
            let burst_active = position < burst_samples;
            let fsk_half = position > burst_samples / 2;
            let tone_offset_hz = if fsk_half { 55_000.0 } else { -55_000.0 };
            let phase_step = TAU * tone_offset_hz / self.sample_rate_hz as f32;

            let noise_i = (rand::Rng::gen::<f32>(&mut rng) - 0.5) * 0.03;
            let noise_q = (rand::Rng::gen::<f32>(&mut rng) - 0.5) * 0.03;
            let signal = if burst_active {
                self.phase += phase_step;
                Complex32::new(self.phase.cos() * 0.45, self.phase.sin() * 0.45)
            } else {
                Complex32::new(0.0, 0.0)
            };

            out.push(signal + Complex32::new(noise_i, noise_q));
            self.sample_index += 1;
        }

        Ok(out)
    }

    fn name(&self) -> &'static str {
        "simulated"
    }
}

pub struct HackrfCliSource {
    _child: Child,
    stdout: ChildStdout,
}

impl HackrfCliSource {
    pub fn spawn(
        hackrf_transfer_path: &Path,
        center_freq_hz: u64,
        sample_rate_hz: u32,
        amp_enable: bool,
        lna_gain_db: u8,
        vga_gain_db: u8,
    ) -> Result<Self, SourceError> {
        let mut child = Command::new(hackrf_transfer_path)
            .arg("-r")
            .arg("-")
            .arg("-f")
            .arg(center_freq_hz.to_string())
            .arg("-s")
            .arg(sample_rate_hz.to_string())
            .arg("-a")
            .arg(if amp_enable { "1" } else { "0" })
            .arg("-l")
            .arg(lna_gain_db.to_string())
            .arg("-g")
            .arg(vga_gain_db.to_string())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()
            .map_err(SourceError::StartHackrf)?;

        let stdout = child.stdout.take().ok_or(SourceError::MissingStdout)?;
        Ok(Self {
            _child: child,
            stdout,
        })
    }
}

impl IqSource for HackrfCliSource {
    fn read_samples(&mut self, samples: usize) -> Result<Vec<Complex32>, SourceError> {
        let mut raw = vec![0_u8; samples * 2];
        self.stdout
            .read_exact(&mut raw)
            .map_err(SourceError::Read)?;

        let mut out = Vec::with_capacity(samples);
        for pair in raw.chunks_exact(2) {
            let i = pair[0] as i8 as f32 / 128.0;
            let q = pair[1] as i8 as f32 / 128.0;
            out.push(Complex32::new(i, q));
        }
        Ok(out)
    }

    fn name(&self) -> &'static str {
        "hackrf"
    }
}

impl Drop for HackrfCliSource {
    fn drop(&mut self) {
        let _ = self._child.kill();
        let _ = self._child.wait();
    }
}

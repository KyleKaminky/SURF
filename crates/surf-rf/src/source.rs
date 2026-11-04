use crate::{
    control::CaptureControl,
    io_control::{wait_fd, NonblockingFd},
    native::CaptureStats,
};
use clap::ValueEnum;
use rand::{rngs::StdRng, Rng, SeedableRng};
use rustfft::num_complex::Complex32;
use std::f32::consts::TAU;
use std::io::Read;
use std::os::fd::AsRawFd;
use std::path::Path;
use std::process::{Child, ChildStdout, Command, Stdio};
use std::time::{Duration, Instant};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum SourceError {
    #[error("failed to start hackrf_transfer: {0}")]
    StartHackrf(std::io::Error),

    #[error("hackrf_transfer did not expose stdout")]
    MissingStdout,

    #[error("failed to read IQ from source: {0}")]
    Read(std::io::Error),

    #[error("{0}")]
    Hardware(String),
}

pub struct FrameInfo {
    pub first_sample: u64,
}

pub trait IqSource {
    fn read_into(
        &mut self,
        samples: &mut [Complex32],
        control: &CaptureControl,
    ) -> Result<Option<FrameInfo>, SourceError>;
    fn name(&self) -> &'static str;
    fn stop(&mut self) -> Result<(), SourceError> {
        Ok(())
    }
    fn stats(&self) -> CaptureStats {
        CaptureStats::default()
    }
}

pub struct SimulatedSource {
    sample_rate_hz: u32,
    sample_index: u64,
    phase: f32,
    rng: StdRng,
    inspection_offset: Option<f32>,
    wide_offset: Option<f32>,
    wide_phases: [f32; 2],
    inspection_kind: SimulatedInspectionKind,
    adaptive: bool,
}

#[derive(Debug, Copy, Clone, PartialEq, Eq, ValueEnum)]
pub enum SimulatedInspectionKind {
    Ook,
    Fsk,
    Am,
    Fm,
    Bpsk,
    Carrier,
    Noise,
}

impl SimulatedSource {
    pub fn new(sample_rate_hz: u32) -> Self {
        Self {
            sample_rate_hz,
            sample_index: 0,
            phase: 0.0,
            rng: StdRng::seed_from_u64(42),
            inspection_offset: None,
            wide_offset: None,
            wide_phases: [0.0; 2],
            inspection_kind: SimulatedInspectionKind::Ook,
            adaptive: false,
        }
    }

    pub fn for_inspection(
        sample_rate_hz: u32,
        offset_hz: f32,
        kind: SimulatedInspectionKind,
    ) -> Self {
        let mut source = Self::new(sample_rate_hz);
        source.inspection_offset = Some(offset_hz);
        source.inspection_kind = kind;
        source
    }

    pub fn for_adaptive(sample_rate_hz: u32) -> Self {
        let mut source = Self::new(sample_rate_hz);
        source.adaptive = true;
        source
    }

    pub fn for_wide_inspection(sample_rate_hz: u32, offset_hz: f32) -> Self {
        let mut source = Self::new(sample_rate_hz);
        source.wide_offset = Some(offset_hz);
        source
    }
}

impl IqSource for SimulatedSource {
    fn read_into(
        &mut self,
        samples: &mut [Complex32],
        control: &CaptureControl,
    ) -> Result<Option<FrameInfo>, SourceError> {
        if control.stopped() {
            return Ok(None);
        }
        let first_sample = self.sample_index;
        if let Some(offset) = self.wide_offset {
            for sample in samples.iter_mut() {
                let active = self.sample_index % (self.sample_rate_hz as u64)
                    < self.sample_rate_hz as u64 / 2;
                self.phase =
                    (self.phase + TAU * offset / self.sample_rate_hz as f32).rem_euclid(TAU);
                for (phase, side) in self.wide_phases.iter_mut().zip([-39_000.0, 39_000.0]) {
                    *phase = (*phase + TAU * (offset + side) / self.sample_rate_hz as f32)
                        .rem_euclid(TAU);
                }
                let tone = if active {
                    Complex32::from_polar(0.35, self.phase)
                        + Complex32::from_polar(0.12, self.wide_phases[0])
                        + Complex32::from_polar(0.12, self.wide_phases[1])
                } else {
                    Complex32::default()
                };
                *sample = tone
                    + Complex32::new(
                        (self.rng.gen::<f32>() - 0.5) * 0.01,
                        (self.rng.gen::<f32>() - 0.5) * 0.01,
                    );
                self.sample_index += 1;
            }
            return Ok(Some(FrameInfo { first_sample }));
        }
        let period_samples = self.sample_rate_hz as u64 * if self.adaptive { 3 } else { 1 };
        let burst_samples = if self.adaptive {
            self.sample_rate_hz as u64 * 2
        } else {
            (self.sample_rate_hz as f32 * 0.120) as u64
        };

        for sample in samples.iter_mut() {
            let position = self.sample_index % period_samples;
            let bit = (self.sample_index / (self.sample_rate_hz as u64 / 1000)) % 2 == 0;
            let burst_active = position < burst_samples;
            let fsk_half = position > burst_samples / 2;
            let (amplitude, tone_offset_hz, phase_shift) =
                if let Some(offset) = self.inspection_offset {
                    let base = offset + 1500.0;
                    match self.inspection_kind {
                        SimulatedInspectionKind::Ook => {
                            (if burst_active && bit { 0.45 } else { 0.0 }, base, 0.0)
                        }
                        SimulatedInspectionKind::Fsk => {
                            (0.45, base + if bit { -3000.0 } else { 3000.0 }, 0.0)
                        }
                        SimulatedInspectionKind::Am => {
                            let phase = TAU * 250.0 * position as f32 / self.sample_rate_hz as f32;
                            (0.3 * (1.0 + 0.6 * phase.sin()), base, 0.0)
                        }
                        SimulatedInspectionKind::Fm => {
                            let phase = TAU * 250.0 * position as f32 / self.sample_rate_hz as f32;
                            (0.45, base + 3000.0 * phase.sin(), 0.0)
                        }
                        SimulatedInspectionKind::Bpsk => {
                            (0.45, base, if bit { std::f32::consts::PI } else { 0.0 })
                        }
                        SimulatedInspectionKind::Carrier => (0.45, base, 0.0),
                        SimulatedInspectionKind::Noise => (0.0, base, 0.0),
                    }
                } else if self.adaptive {
                    (
                        if burst_active { 0.45 } else { 0.0 },
                        500_000.0 + if bit { -3000.0 } else { 3000.0 },
                        0.0,
                    )
                } else {
                    (
                        if burst_active { 0.45 } else { 0.0 },
                        if fsk_half { 55_000.0 } else { -55_000.0 },
                        0.0,
                    )
                };
            let phase_step = TAU * tone_offset_hz / self.sample_rate_hz as f32;

            let noise_i = (self.rng.gen::<f32>() - 0.5) * 0.03;
            let noise_q = (self.rng.gen::<f32>() - 0.5) * 0.03;
            if burst_active || self.inspection_offset.is_some() {
                self.phase = (self.phase + phase_step).rem_euclid(TAU);
            }
            let signal = if amplitude > 0.0 {
                Complex32::new(
                    (self.phase + phase_shift).cos() * amplitude,
                    (self.phase + phase_shift).sin() * amplitude,
                )
            } else {
                Complex32::new(0.0, 0.0)
            };

            *sample = signal + Complex32::new(noise_i, noise_q);
            self.sample_index += 1;
        }

        Ok(Some(FrameInfo { first_sample }))
    }

    fn name(&self) -> &'static str {
        "simulated"
    }
}

pub struct HackrfCliSource {
    _child: Child,
    // Restore descriptor flags before ChildStdout closes it.
    _nonblocking: NonblockingFd,
    stdout: ChildStdout,
    raw: Vec<u8>,
    sample_index: u64,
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
        let nonblocking = match NonblockingFd::new(stdout.as_raw_fd()) {
            Ok(guard) => guard,
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(SourceError::Read(error));
            }
        };
        Ok(Self {
            _child: child,
            _nonblocking: nonblocking,
            stdout,
            raw: Vec::new(),
            sample_index: 0,
        })
    }
}

impl IqSource for HackrfCliSource {
    fn read_into(
        &mut self,
        samples: &mut [Complex32],
        control: &CaptureControl,
    ) -> Result<Option<FrameInfo>, SourceError> {
        self.raw.resize(samples.len() * 2, 0);
        let mut filled = 0;
        let start = Instant::now();
        while filled < self.raw.len() {
            if control.stopped() {
                return Ok(None);
            }
            if start.elapsed() > Duration::from_secs(2) {
                return Err(SourceError::Hardware("IQ stream timed out".into()));
            }
            match self.stdout.read(&mut self.raw[filled..]) {
                Ok(0) => {
                    return Err(SourceError::Hardware(
                        "hackrf_transfer closed its IQ stream".into(),
                    ))
                }
                Ok(n) => filled += n,
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                    wait_fd(self.stdout.as_raw_fd(), libc::POLLIN).map_err(SourceError::Read)?
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(SourceError::Read(e)),
            }
        }
        for (sample, pair) in samples.iter_mut().zip(self.raw.chunks_exact(2)) {
            let i = pair[0] as i8 as f32 / 128.0;
            let q = pair[1] as i8 as f32 / 128.0;
            *sample = Complex32::new(i, q);
        }
        let first_sample = self.sample_index;
        self.sample_index += samples.len() as u64;
        Ok(Some(FrameInfo { first_sample }))
    }

    fn name(&self) -> &'static str {
        "hackrf"
    }
}

impl Drop for HackrfCliSource {
    fn drop(&mut self) {
        if matches!(self._child.try_wait(), Ok(Some(_))) {
            return;
        }
        // Let the CLI stop RX and close USB before resorting to SIGKILL.
        unsafe {
            libc::kill(self._child.id() as i32, libc::SIGINT);
        }
        let until = Instant::now() + Duration::from_millis(500);
        while Instant::now() < until {
            if matches!(self._child.try_wait(), Ok(Some(_))) {
                return;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        let _ = self._child.kill();
        let _ = self._child.wait();
    }
}

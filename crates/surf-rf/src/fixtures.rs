//! Deterministic synthetic IQ. Used only by Rust tests and benchmarks.
use rand::{rngs::StdRng, Rng, SeedableRng};
use rustfft::num_complex::Complex32;
use std::f32::consts::TAU;

pub fn noise(size: usize, amplitude: f32, seed: u64) -> Vec<Complex32> {
    let mut rng = StdRng::seed_from_u64(seed);
    (0..size)
        .map(|_| {
            Complex32::new(
                rng.gen_range(-amplitude..amplitude),
                rng.gen_range(-amplitude..amplitude),
            )
        })
        .collect()
}

pub fn add_tone(samples: &mut [Complex32], bin: f32, amplitude: f32) {
    let size = samples.len() as f32;
    for (i, sample) in samples.iter_mut().enumerate() {
        let phase = TAU * bin * i as f32 / size;
        *sample += Complex32::from_polar(amplitude, phase);
    }
}

pub fn tone(size: usize, bin: f32, amplitude: f32) -> Vec<Complex32> {
    let mut samples = vec![Complex32::new(0.0, 0.0); size];
    add_tone(&mut samples, bin, amplitude);
    samples
}

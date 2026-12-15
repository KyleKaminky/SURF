use rustfft::num_complex::Complex32;
use std::f32::consts::TAU;

// Windowed-sinc FIR. Evaluate only at each stage's output sample rate.
pub(super) struct Filter<const N: usize> {
    taps: [f32; N],
    history: [Complex32; N],
    pos: usize,
}

impl<const N: usize> Filter<N> {
    pub(super) fn new(cutoff: f32, rate: f32) -> Self {
        let mut taps = std::array::from_fn(|i| {
            let t = i as f32 - (N / 2) as f32;
            let a = TAU * t * cutoff / rate;
            let window = 0.54 - 0.46 * (TAU * i as f32 / (N - 1) as f32).cos();
            window * if t == 0.0 { 1.0 } else { a.sin() / a }
        });
        let gain = taps.iter().sum::<f32>();
        taps.iter_mut().for_each(|tap| *tap /= gain);
        Self {
            taps,
            history: [Complex32::default(); N],
            pos: 0,
        }
    }

    pub(super) fn push(&mut self, sample: Complex32) {
        self.history[self.pos] = sample;
        self.pos = (self.pos + 1) % N;
    }

    pub(super) fn output(&self) -> Complex32 {
        let (left, right) = self.history.split_at(self.pos);
        right
            .iter()
            .chain(left)
            .zip(self.taps.iter())
            .map(|(x, scale)| x * *scale)
            .sum()
    }
}

//! Receive-only FM Radio Data System. Only a repeated programme identifier
//! and repeated group-zero service labels leave this module. No audio or RT.
use super::radio_filter::Filter;
use rustfft::num_complex::Complex32;
use serde_json::{json, Value};
use std::{f32::consts::TAU, sync::OnceLock};

const SUBSAMPLES: usize = 16;
const A: u32 = 0x0fc;
const B: u32 = 0x198;
const C: u32 = 0x168;
const CP: u32 = 0x350;
const D: u32 = 0x1b4;

fn remainder(mut word: u32) -> u32 {
    for bit in (10..26).rev() {
        if word & (1 << bit) != 0 {
            word ^= 0x5b9 << (bit - 10);
        }
    }
    word
}

// No bit repair. Every one of the 104 bits must pass its own block's
// offset-dependent check. A version B group also carries a second PI.
fn check_group(bits: u128) -> Option<[u16; 4]> {
    let block = |shift: usize| (bits >> shift) as u32 & 0x3ff_ffff;
    let [a, b, c, d] = [78, 52, 26, 0].map(block);
    let version_b = b & (1 << 21) != 0;
    if remainder(a) != A
        || remainder(b) != B
        || remainder(c) != if version_b { CP } else { C }
        || remainder(d) != D
        || (version_b && a >> 10 != c >> 10)
        || a >> 10 == 0
    {
        return None;
    }
    Some([a, b, c, d].map(|word| (word >> 10) as u16))
}

#[derive(Default)]
struct Service {
    pi: u16,
    groups: u32,
    type0: u32,
    start: Option<u64>,
    end: Option<u64>,
    parts: [u16; 4],
    seen: u8,
    candidate: Option<String>,
    cycles: u32,
    label: Option<String>,
    label_cycles: u32,
    changed: bool,
}

impl Service {
    fn accept(&mut self, [pi, b, _, d]: [u16; 4], sample: u64) {
        if self.pi != pi {
            *self = Self {
                pi,
                start: Some(sample),
                ..Self::default()
            };
        }
        self.end = Some(sample);
        self.groups += 1;
        if b >> 12 != 0 {
            return;
        }
        self.type0 += 1;
        let address = (b & 3) as usize;
        if self.parts[address] != d && self.seen & (1 << address) != 0 {
            // A changed segment before a set completes breaks the cycle.
            self.seen = 0;
        }
        self.parts[address] = d;
        self.seen |= 1 << address;
        if self.seen != 15 {
            return;
        }
        self.seen = 0;
        let bytes: Vec<u8> = self
            .parts
            .iter()
            .flat_map(|word| word.to_be_bytes())
            .collect();
        if !bytes.iter().all(|byte| (32..=126).contains(byte)) || bytes == b"        " {
            self.candidate = None;
            self.cycles = 0;
            return;
        }
        let text = std::str::from_utf8(&bytes).unwrap().trim().to_owned();
        if self.candidate.as_ref() != Some(&text) {
            self.changed |= self.candidate.is_some();
            self.candidate = Some(text);
            self.cycles = 1;
        } else {
            self.cycles += 1;
            self.label = self.candidate.clone();
            self.label_cycles = self.cycles;
        }
    }
}

#[derive(Clone, Copy, Default)]
struct Timing {
    last: Option<Complex32>,
    bits: u128,
    count: usize,
}

pub struct Decoder {
    expected: u64,
    segment_start: u64,
    mix: [Complex32; 16],
    channel: Filter<33>,
    previous: Complex32,
    carrier: [Complex32; 500],
    intermediate: Filter<127>,
    baseband: Filter<61>,
    pilot_sum: Complex32,
    pilot_level: f64,
    power: f64,
    samples: usize,
    ticks: usize,
    symbols: [Complex32; SUBSAMPLES],
    phases: [Timing; SUBSAMPLES],
    next_group: usize,
    service: Service,
}

impl crate::Broadcast for Decoder {
    fn new(_frequency_hz: u64) -> Self {
        Self {
            expected: 0,
            segment_start: 0,
            mix: std::array::from_fn(|i| Complex32::from_polar(1.0, TAU * i as f32 / 16.0)),
            channel: Filter::new(99_000.0, 500_000.0),
            previous: Complex32::default(),
            carrier: std::array::from_fn(|i| Complex32::from_polar(1.0, -TAU * i as f32 / 500.0)),
            intermediate: Filter::new(6_000.0, 500_000.0),
            baseband: Filter::new(2_300.0, 20_000.0),
            pilot_sum: Complex32::default(),
            pilot_level: 0.0,
            power: 0.0,
            samples: 0,
            ticks: 0,
            symbols: [Complex32::default(); SUBSAMPLES],
            phases: [Timing::default(); SUBSAMPLES],
            next_group: 0,
            service: Service::default(),
        }
    }

    fn push(&mut self, samples: &[Complex32], first_sample: u64) {
        assert_eq!(samples.len() % 16, 0);
        if self.expected != first_sample {
            *self = Self::new(0);
            self.segment_start = first_sample;
        }
        self.expected = first_sample + samples.len() as u64;
        // The shared receiver tunes 500 kHz above the requested station.
        // Mix and combine 16 input samples. At 500 kS/s, isolate the FM
        // channel before the polar discriminator.
        for chunk in samples.chunks_exact(16) {
            let mixed: Complex32 = chunk.iter().zip(self.mix.iter()).map(|(x, y)| x * y).sum();
            self.channel.push(mixed);
            let value = self.channel.output();
            let hz = (value * self.previous.conj()).arg() * (500_000.0 / TAU);
            self.previous = value;
            let n = self.samples;
            self.samples += 1;
            self.pilot_sum += self.carrier[(19 * n) % 500] * hz;
            if self.samples % 5000 == 0 {
                self.pilot_level += self.pilot_sum.norm() as f64 * 2.0 / 5000.0;
                self.pilot_sum = Complex32::default();
            }
            self.intermediate.push(self.carrier[(57 * n) % 500] * hz);
            if self.samples % 25 == 0 {
                self.baseband.push(self.intermediate.output());
                let value = self.baseband.output();
                self.power += value.norm_sqr() as f64;
                // 20 to 19 kS/s. The timing bank absorbs the ±0.5 input
                // sample jitter. 19 kS/s is exactly 16 samples per bit.
                if self.samples % 500 != 0 {
                    self.symbol(value);
                }
            }
        }
    }

    fn result(&self) -> Value {
        let service = &self.service;
        json!({
            "schema_version": "surf.fm_rds.v1",
            "segment_start_sample": self.segment_start,
            "first_group_end_sample": service.start,
            "last_group_end_sample": service.end,
            "valid_groups": service.groups,
            "pi_code": (service.groups >= 2).then(|| format!("{:04X}",service.pi)),
            "pi_repeats": service.groups,
            "type0_groups": service.type0,
            "program_service": service.label,
            "program_service_cycles": service.label_cycles,
            "program_service_changed": service.changed,
            "pilot_deviation_hz": self.pilot_level / (self.samples / 5000).max(1) as f64,
            "rds_band_rms_hz": (2.0 * self.power / (self.samples / 25).max(1) as f64).sqrt(),
        })
    }
    fn fixture(samples: &mut [Complex32], first_sample: u64) {
        static BITS: OnceLock<Vec<bool>> = OnceLock::new();
        let bits = BITS.get_or_init(fixture_bits);
        // All sinusoidal terms are periodic over 8,000 samples. The 57 kHz
        // phase contribution crosses zero at every biphase transition.
        static WAVE: OnceLock<Vec<[Complex32; 2]>> = OnceLock::new();
        let wave = WAVE.get_or_init(|| {
            (0..8000)
                .map(|i| {
                    let t = TAU * i as f32 / 8000.;
                    let phase =
                        -TAU * (i % 16) as f32 / 16.0 + 22.0 * t.sin() + 0.32 * (19.0 * t).sin();
                    let modulation = 0.05 * (57.0 * t).sin();
                    [
                        Complex32::from_polar(0.35, phase - modulation),
                        Complex32::from_polar(0.35, phase + modulation),
                    ]
                })
                .collect()
        });
        for (i, sample) in samples.iter_mut().enumerate() {
            let n = first_sample as usize + i;
            let chip = n * 19 / 64_000;
            let polarity = bits[chip / 2 % bits.len()] ^ (chip % 2 != 0);
            *sample = wave[n % 8000][polarity as usize];
        }
    }
}

impl Decoder {
    fn symbol(&mut self, value: Complex32) {
        let phase = self.ticks % SUBSAMPLES;
        self.ticks += 1;
        self.symbols[phase] = value;
        if self.ticks < SUBSAMPLES {
            return;
        }
        // Difference of half-symbol integrals, then differential detection
        // using the previous complex phasor at this same timing offset.
        let mut matched = Complex32::default();
        for i in 0..SUBSAMPLES / 2 {
            matched += self.symbols[(self.ticks + i) % SUBSAMPLES]
                - self.symbols[(self.ticks + i + SUBSAMPLES / 2) % SUBSAMPLES];
        }
        let lane = &mut self.phases[phase];
        let Some(last) = lane.last.replace(matched) else {
            return;
        };
        let bit = (last.conj() * matched).re < 0.0;
        lane.bits = (lane.bits << 1) | bit as u128;
        lane.count += 1;
        if lane.count >= 104 && self.ticks >= self.next_group {
            if let Some(group) = check_group(lane.bits) {
                // Multiple timing hypotheses can see the same transmission.
                self.next_group = self.ticks + 103 * SUBSAMPLES;
                self.service
                    .accept(group, self.segment_start + self.samples as u64 * 16);
            }
        }
    }
}

// In-memory deterministic simulation only. A cyclic test pattern spans
// two sets of four PS segments, using both A and B group versions.
fn fixture_bits() -> Vec<bool> {
    let mut bits = Vec::new();
    let mut state = false;
    for _ in 0..2 {
        for (i, text) in b"SURF FM ".chunks_exact(2).enumerate() {
            let (version, c, offset) = if i % 2 == 0 {
                (0, 0xcdcd, C)
            } else {
                (0x800, 0xc0de, CP)
            };
            let data = [
                (0xc0de, A),
                (version | i as u32, B),
                (c, offset),
                (u16::from_be_bytes([text[0], text[1]]) as u32, D),
            ];
            for (word, offset) in data {
                let block = (word << 10) ^ remainder(word << 10) ^ offset;
                for bit in (0..26).rev() {
                    state ^= block & (1 << bit) != 0;
                    bits.push(state);
                }
            }
        }
    }
    bits
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Broadcast;

    #[test]
    fn checks_every_single_bit_and_rejects_mismatched_repeated_pi() {
        // EBU Tech 3244-E appendix 2: the unit information word's basic
        // code vector is 0x5B9. Apply the four offset words independently.
        let group = (0x545_u128 << 78) | (0x198 << 52) | (0x168 << 26) | 0x1b4;
        assert_eq!(check_group(group), Some([1, 0, 0, 0]));
        for bit in 0..104 {
            assert_eq!(check_group(group ^ (1 << bit)), None);
        }
        let b = 0x800_u32 << 10;
        let coded_b = (b ^ remainder(b) ^ B) as u128;
        let version_b = (0x545_u128 << 78) | (coded_b << 52) | (0x350 << 26) | 0x1b4;
        assert_eq!(check_group(version_b), None);
        assert!(check_group(version_b ^ (0x5b9 << 26)).is_some());
    }

    #[test]
    fn service_needs_independent_sets_and_resets_across_pi_changes() {
        let mut service = Service::default();
        for i in 0..8 {
            let pair = [*b"SU", *b"RF", *b" F", *b"M "][i % 4];
            service.accept([0xc0de, (i % 4) as u16, 0, u16::from_be_bytes(pair)], 0);
            assert_eq!(service.label.is_some(), i == 7);
        }
        assert_eq!(service.label.as_deref(), Some("SURF FM"));
        service.accept([0xbeef, 0, 0, 0], 0);
        assert_eq!(service.groups, 1);
        assert!(service.label.is_none());
        for _ in 0..2 {
            for segment in 0..4 {
                service.accept([0xbeef, segment, 0, 0xffff], 0);
            }
        }
        assert!(service.label.is_none());
    }

    #[test]
    fn recovers_fixture_from_arbitrary_phase_and_never_bridges_a_gap() {
        let mut decoder = Decoder::new(97_300_000);
        let mut samples = [Complex32::default(); 4096];
        for block in 0..2050 {
            let start = block * 4096;
            Decoder::fixture(&mut samples, start + 1379);
            decoder.push(&samples, start);
        }
        let report = decoder.result();
        assert_eq!(report["pi_code"], "C0DE");
        assert_eq!(report["program_service"], "SURF FM");
        assert!(report["valid_groups"].as_u64().unwrap() <= 12);
        assert!(report["program_service_cycles"].as_u64().unwrap() >= 2);
        decoder.push(&[Complex32::default(); 4096], 10_000_000);
        let reset = decoder.result();
        assert!(reset["pi_code"].is_null());
        assert!(reset["program_service"].is_null());
        assert_eq!(reset["segment_start_sample"], 10_000_000);
    }
}

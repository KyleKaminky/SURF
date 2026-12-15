//! Dual-channel AIS position reports. ITU-R M.1371-5, Annexes 2 and 8.
//! See docs/ais.md for the tested subset, units and validation limits.
use crate::{hdlc, radio_filter::Filter, Broadcast};
use rustfft::num_complex::Complex32;
use serde::Serialize;
use serde_json::{json, Value};
use std::{collections::BTreeMap, f32::consts::TAU, sync::OnceLock};

const RATE: usize = 8_000_000;
const SYMBOLS: usize = 9_600;
const MAX_TRACKS: usize = 64;

#[derive(Serialize)]
struct Position {
    latitude: f64,
    longitude: f64,
    sample: u64,
}

#[derive(Serialize)]
struct Track {
    mmsi: String,
    frame_count: u64,
    first_sample: u64,
    last_sample: u64,
    position: Option<Position>,
}

// HDLC delivers octets LSB first. Fields then run from the MSB of byte zero.
fn parse(bytes: &[u8], sample: u64) -> Option<(u32, Option<Position>)> {
    if bytes.len() != 21 {
        return None;
    }
    let lon_start = match bytes[0] >> 2 {
        1..=3 => 61,
        18 => 57,
        _ => return None,
    };
    let unsigned = |start: usize, len: usize| {
        (start..start + len).fold(0u32, |v, i| {
            (v << 1) | u32::from((bytes[i / 8] >> (7 - i % 8)) & 1)
        })
    };
    let mmsi = unsigned(8, 30);
    if !(1..=999_999_999).contains(&mmsi) {
        return None;
    }
    let degrees = |start, len| {
        let shift = 32 - len;
        let signed = ((unsigned(start, len) << shift) as i32) >> shift;
        f64::from(signed) / 600_000.0
    };
    let longitude = degrees(lon_start, 28);
    let latitude = degrees(lon_start + 28, 27);
    if longitude == 181.0 || latitude == 91.0 {
        return Some((mmsi, None));
    }
    if latitude.abs() > 90.0 || longitude.abs() > 180.0 {
        return None;
    }
    Some((
        mmsi,
        Some(Position {
            latitude,
            longitude,
            sample,
        }),
    ))
}

#[derive(Default)]
struct Slicer {
    high: bool,
    framer: hdlc::Framer,
}

struct Channel {
    mixer: [Complex32; 320],
    filter: Filter<81>,
    index: usize,
    sum: Complex32,
    previous: Complex32,
    clock: usize,
    phase: usize,
    slicers: [[Slicer; 9]; 5],
    suppress_until: u64,
}

impl Channel {
    fn new(offset_hz: f32) -> Self {
        Self {
            mixer: std::array::from_fn(|i| {
                Complex32::from_polar(0.05, TAU * i as f32 * offset_hz / RATE as f32)
            }),
            filter: Filter::new(8_500.0, 400_000.0),
            index: 0,
            sum: Complex32::default(),
            previous: Complex32::default(),
            clock: 0,
            phase: 0,
            slicers: Default::default(),
            suppress_until: 0,
        }
    }

    fn push(&mut self, value: Complex32, sample: u64) -> Option<(u32, Option<Position>)> {
        // Both oscillators repeat every 320 inputs. Integrate to 400 kHz, then
        // apply a low-pass FIR before the final decimation to 50 kHz.
        self.sum += self.mixer[self.index] * value;
        self.index = (self.index + 1) % 320;
        if self.index % 20 != 0 {
            return None;
        }
        self.filter.push(std::mem::take(&mut self.sum));
        if self.index % 160 != 0 {
            return None;
        }
        let current = self.filter.output();
        let hz = (current * self.previous.conj()).arg() * (50_000.0 / TAU);
        self.previous = current;

        // Five symbol clocks and fixed discriminator thresholds spanning ±4 kHz.
        // Only one result per physical frame can survive across these trials.
        self.clock += SYMBOLS * self.slicers.len();
        if self.clock < 50_000 {
            return None;
        }
        self.clock -= 50_000;
        self.phase = (self.phase + 1) % self.slicers.len();
        let mut report = None;
        for (i, slicer) in self.slicers[self.phase].iter_mut().enumerate() {
            let high = hz > (i as f32 - 4.0) * 1000.0;
            let bit = high == slicer.high;
            slicer.high = high;
            if let Some(bytes) = slicer.framer.push(bit) {
                if sample >= self.suppress_until {
                    report = parse(bytes, sample);
                    if report.is_some() {
                        self.suppress_until = sample + (RATE / 1000) as u64;
                    }
                }
            }
        }
        report
    }
}

pub(super) struct Decoder {
    channels: [Channel; 2],
    expected: u64,
    tracks: BTreeMap<u32, Track>,
    valid: u64,
    omitted: u64,
}

impl Decoder {
    fn add(&mut self, mmsi: u32, position: Option<Position>, sample: u64) {
        self.valid += 1;
        if self.tracks.len() == MAX_TRACKS && !self.tracks.contains_key(&mmsi) {
            self.omitted += 1;
            return;
        }
        let track = self.tracks.entry(mmsi).or_insert_with(|| Track {
            mmsi: format!("{mmsi:09}"),
            first_sample: sample,
            last_sample: sample,
            frame_count: 0,
            position: None,
        });
        track.frame_count += 1;
        track.last_sample = sample;
        if position.is_some() {
            track.position = position;
        }
    }
}

impl Broadcast for Decoder {
    fn new(frequency_hz: u64) -> Self {
        assert_eq!(frequency_hz, 162_000_000);
        Self {
            channels: [525_000.0, 475_000.0].map(Channel::new),
            expected: 0,
            tracks: BTreeMap::new(),
            valid: 0,
            omitted: 0,
        }
    }

    fn push(&mut self, samples: &[Complex32], first_sample: u64) {
        if self.expected != first_sample {
            self.channels = [525_000.0, 475_000.0].map(Channel::new);
        }
        self.expected = first_sample + samples.len() as u64;
        for (i, &sample) in samples.iter().enumerate() {
            let index = first_sample + i as u64;
            for channel in 0..2 {
                if let Some((mmsi, pos)) = self.channels[channel].push(sample, index) {
                    self.add(mmsi, pos, index);
                }
            }
        }
    }

    fn result(&self) -> Value {
        json!({
            "valid_frames": self.valid,
            "omitted_frames": self.omitted,
            "tracks": self.tracks.values().collect::<Vec<_>>(),
        })
    }

    fn fixture(samples: &mut [Complex32], first_sample: u64) {
        static PHASES: OnceLock<[Vec<f32>; 2]> = OnceLock::new();
        let [a, b] = PHASES.get_or_init(|| [CLASS_A, CLASS_B].map(|data| fixture_phase(&data)));
        samples.fill(Complex32::default());
        // Partially overlapping messages on separate channels, then an A repeat.
        for (start, offset, phase) in [
            (1_000_037, -523_600, a),
            (1_018_319, -476_800, b),
            (9_000_713, -525_000, a),
        ] {
            add_burst(samples, first_sample, start, offset, phase);
        }
    }
}

// Type 1 example, Gary Kessler, NMEA 0183 slides 28–29. Type 18 is synthetic.
const CLASS_A: [u8; 21] = [
    0x04, 0x1a, 0xc2, 0x2f, 0x94, 0x00, 0x0e, 0x66, 0x8c, 0xc0, 0xf0, 0x10, 0xe1, 0x4a, 0x04, 0xf6,
    0x3c, 0x4c, 0x00, 0x00, 0x00,
];
const CLASS_B: [u8; 21] = [
    0x48, 0xeb, 0x79, 0xa2, 0xc4, 0x00, 0x00, 0x04, 0x6f, 0x41, 0x06, 0xd8, 0xbe, 0x10, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00,
];

const SUBSTEPS: usize = 16;

// Build two deterministic offline GMSK examples at 16 subsamples/symbol,
// with a Gaussian BT of 0.4 and modulation index 0.5. No hardware output.
fn fixture_phase(data: &[u8]) -> Vec<f32> {
    let mut sign = 1.0;
    let mut levels = Vec::new();
    for bit in (0..24).map(|i| i % 2 == 1).chain(hdlc::encode(data)) {
        if !bit {
            sign = -sign;
        }
        levels.extend(std::iter::repeat_n(sign, SUBSTEPS));
    }
    let sigma = std::f32::consts::LN_2.sqrt() * SUBSTEPS as f32 / (TAU * 0.4);
    let taps: [f32; 33] =
        std::array::from_fn(|i| (-0.5 * ((i as f32 - 16.0) / sigma).powi(2)).exp());
    let step = TAU / (4.0 * SUBSTEPS as f32 * taps.iter().sum::<f32>());
    let mut phase = vec![0.0; levels.len() + taps.len()];
    for (i, gain) in taps.into_iter().enumerate() {
        for (j, &value) in levels.iter().enumerate() {
            phase[i + j + 1] += value * step * gain;
        }
    }
    for i in 1..phase.len() {
        phase[i] += phase[i - 1];
    }
    phase
}

fn add_burst(samples: &mut [Complex32], first: u64, start: u64, offset_hz: i64, phase: &[f32]) {
    const RATE_OUT: usize = SUBSTEPS * SYMBOLS;
    let end = start + ((phase.len() - 1) * RATE / RATE_OUT) as u64;
    for n in start.max(first)..end.min(first + samples.len() as u64) {
        let index = (n - start) as usize * RATE_OUT;
        let i = index / RATE;
        let t = (index % RATE) as f32 / RATE as f32;
        let carrier = ((n - start) as i64 * offset_hz % RATE as i64) as f32 / RATE as f32;
        let angle = phase[i] + t * (phase[i + 1] - phase[i]) + TAU * carrier;
        samples[(n - first) as usize] += Complex32::from_polar(0.25, angle);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rand::{rngs::StdRng, Rng, SeedableRng};

    #[test]
    fn position_units_and_unknown_fields() {
        for ty in 1..=3 {
            let mut data = CLASS_A;
            data[0] = ty << 2;
            let (mmsi, position) = parse(&data, 20).unwrap();
            assert_eq!(mmsi, 112233445);
            let p = position.unwrap();
            assert_eq!((p.latitude, p.longitude, p.sample), (29.5, -81.1, 20));
        }
        let (mmsi, position) = parse(&CLASS_B, 25).unwrap();
        assert_eq!(mmsi, 987654321);
        let p = position.unwrap();
        assert_eq!((p.latitude, p.longitude, p.sample), (-32.25, 15.5, 25));

        let mut wrong = CLASS_B;
        wrong[7..14].copy_from_slice(&[0x33, 0xc8, 0xd6, 0x03, 0x41, 0x21, 0x40]);
        assert!(parse(&wrong, 10).unwrap().1.is_none()); // 181° / 91° unavailable
        wrong[7..14].copy_from_slice(&[0x34, 0xed, 0xce, 0x03, 0x4a, 0x49, 0x00]);
        assert!(parse(&wrong, 10).is_none()); // Outside geographic range
        wrong[0] = 5 << 2;
        assert!(parse(&wrong, 10).is_none());
        assert!(parse(&CLASS_A[..20], 10).is_none());
        assert!(parse(&[0xff; 21], 10).is_none());
        let mut no_id = CLASS_B;
        no_id[1..5].fill(0);
        assert!(parse(&no_id, 10).is_none());
    }

    #[test]
    fn two_noisy_channels_at_once_across_uneven_blocks() {
        let mut decoder = Decoder::new(162_000_000);
        let mut rng = StdRng::seed_from_u64(512);
        let mut data = vec![Complex32::default(); 290_000];
        let start = 950_003;
        Decoder::fixture(&mut data, start);
        for s in &mut data {
            let mut quantize = |x: f32| (128.0 * (x + rng.gen_range(-0.10..0.10))).round() / 128.0;
            *s = Complex32::new(quantize(s.re), quantize(s.im));
        }
        for (i, chunk) in data.chunks(997).enumerate() {
            decoder.push(chunk, start + (i * 997) as u64);
        }
        assert_eq!(decoder.valid, 2);
        assert_eq!(decoder.tracks.len(), 2);
        for track in decoder.tracks.values() {
            assert_eq!(track.frame_count, 1);
            assert!((1_180_000..1_220_000).contains(&track.first_sample));
            assert_eq!(track.first_sample, track.last_sample);
        }
    }

    #[test]
    fn gap_invalidates_both_packets_and_resumes_on_fresh_data() {
        let mut decoder = Decoder::new(162_000_000);
        let mut samples = vec![Complex32::default(); 260_000];
        Decoder::fixture(&mut samples, 980_000);
        decoder.push(&samples[..90_000], 980_000);
        decoder.push(&samples[93_000..], 1_073_000);
        assert_eq!(decoder.valid, 0);
        Decoder::fixture(&mut samples, 8_980_000);
        decoder.push(&samples, 8_980_000);
        assert_eq!(decoder.valid, 1);
        assert_eq!(decoder.tracks[&112233445].frame_count, 1);
    }

    #[test]
    fn bounded_track_count_and_position_timestamp() {
        let mut decoder = Decoder::new(162_000_000);
        let (mmsi, p) = parse(&CLASS_B, 7).unwrap();
        decoder.add(mmsi, p, 7);
        for i in 1..=64 {
            decoder.add(i, None, 7);
        }
        decoder.add(mmsi, None, 91);
        let track = &decoder.tracks[&mmsi];
        assert_eq!(track.position.as_ref().unwrap().sample, 7);
        assert_eq!(track.last_sample, 91);
        assert_eq!(
            (decoder.valid, decoder.omitted, decoder.tracks.len()),
            (66, 1, 64)
        );
    }
}

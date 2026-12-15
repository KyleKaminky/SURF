//! Receive-only DF17 at 8 MS/s with the tuner 500 kHz above the channel.
//! Protocol and independent test vectors: Junzi Sun, The 1090 Megahertz Riddle,
//! chapters 3–5, 7 and 10. See docs/broadcast.md.
use rustfft::num_complex::Complex32;
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::BTreeMap;

const PACKET: usize = (8 + 112) * 8;
const MAX_ADDRESSES: usize = 64;
const RATE: u64 = 8_000_000;
const PREAMBLE: [usize; 4] = [0, 8, 28, 36];

#[derive(Default, Serialize)]
struct Track {
    address: String,
    frame_count: u64,
    first_sample: u64,
    last_sample: u64,
    callsign: Option<String>,
    callsign_sample: Option<u64>,
    barometric_altitude_ft: Option<i32>,
    altitude_sample: Option<u64>,
    position: Option<Position>,
    segment: Option<u64>,
    velocity: Option<Velocity>,
    #[serde(skip)]
    last_cpr: Option<Cpr>,
}

#[derive(Serialize)]
struct Velocity {
    sample: u64,
    ground_speed_kt: Option<f64>,
    track_deg: Option<f64>,
    heading_deg: Option<f64>,
}

// TC19, https://mode-s.org/1090mhz/content/ads-b/5-airborne-velocity.html
// Ground track and reported magnetic heading have different references.
fn velocity(frame: u128, sample: u64) -> Option<Velocity> {
    let subtype = (frame >> 72) & 7;
    let east = ((frame >> 56) & 1023) as u16;
    let north = ((frame >> 45) & 1023) as u16;
    match subtype {
        1 | 2 => {
            let scale = if subtype == 1 { 1.0 } else { 4.0 };
            // Zero codes mean unavailable. One encodes zero knots.
            let component = |value: u16, sign: u128| {
                let knots = f64::from(value.checked_sub(1)?) * scale;
                Some(if frame & sign == 0 { knots } else { -knots })
            };
            let x = component(east, 1 << 66)?;
            let y = component(north, 1 << 55)?;
            let speed = x.hypot(y);
            Some(Velocity {
                sample,
                ground_speed_kt: Some(speed),
                track_deg: (speed > 0.0).then(|| x.atan2(y).to_degrees().rem_euclid(360.0)),
                heading_deg: None,
            })
        }
        3 | 4 if frame & (1 << 66) != 0 => Some(Velocity {
            sample,
            ground_speed_kt: None,
            track_deg: None,
            heading_deg: Some(f64::from(east) * 360.0 / 1024.0),
        }),
        _ => None,
    }
}

#[derive(Serialize)]
struct Position {
    latitude: f64,
    longitude: f64,
    sample: u64,
    paired_sample: u64,
}

#[derive(Clone, Copy)]
struct Cpr {
    sample: u64,
    odd: bool,
    lat: f64,
    lon: f64,
}

fn zones(lat: f64) -> f64 {
    if lat.abs() > 87.0 {
        return 1.0;
    }
    if lat.abs() == 87.0 {
        return 2.0;
    }
    let delta = 1.0 - (std::f64::consts::PI / 30.0).cos();
    let angle = (1.0 - delta / lat.to_radians().cos().powi(2)).acos();
    (std::f64::consts::TAU / angle).floor().clamp(2.0, 59.0)
}

impl Cpr {
    fn pair(self, prior: Cpr) -> Option<Position> {
        if prior.odd == self.odd || self.sample.checked_sub(prior.sample)? > RATE * 10 {
            return None;
        }
        let (even, odd) = if self.odd {
            (prior, self)
        } else {
            (self, prior)
        };
        let j = (59.0 * even.lat - 60.0 * odd.lat + 0.5).floor();
        let latitude = |msg: Self, n: f64| {
            let lat = 360.0 / n * (j.rem_euclid(n) + msg.lat);
            if lat >= 270.0 {
                lat - 360.0
            } else {
                lat
            }
        };
        let a = latitude(even, 60.0);
        let b = latitude(odd, 59.0);
        if a.abs() > 90.0 || b.abs() > 90.0 || zones(a) != zones(b) {
            return None;
        }
        let nl = zones(a);
        let m = (even.lon * (nl - 1.0) - odd.lon * nl + 0.5).floor();
        let n = if self.odd { (nl - 1.0).max(1.0) } else { nl };
        let lon = 360.0 / n * (m.rem_euclid(n) + self.lon);
        Some(Position {
            latitude: if self.odd { b } else { a },
            longitude: if lon >= 180.0 { lon - 360.0 } else { lon },
            sample: self.sample,
            paired_sample: prior.sample,
        })
    }
}

fn callsign(frame: u128) -> Option<String> {
    let mut text = String::with_capacity(8);
    for i in (0..8).rev() {
        text.push(match ((frame >> (24 + 6 * i)) & 63) as u8 {
            x @ 1..=26 => char::from(x + 64),
            x @ (32 | 48..=57) => char::from(x),
            _ => return None,
        });
    }
    let trimmed = text.trim();
    (!trimmed.is_empty()).then(|| trimmed.to_owned())
}

fn crc(frame: u128) -> u32 {
    let mut rem = 0_u32;
    for bit in (0..112).rev() {
        rem = (rem << 1) | ((frame >> bit) & 1) as u32;
        if rem & 0x1000000 != 0 {
            rem ^= 0x1fff409;
        }
    }
    rem
}

impl Track {
    fn add(&mut self, frame: u128, sample: u64, segment: u64) {
        self.frame_count += 1;
        self.last_sample = sample;
        match (frame >> 75) & 31 {
            1..=4 => {
                if let Some(value) = callsign(frame) {
                    self.callsign = Some(value);
                    self.callsign_sample = Some(sample);
                }
            }
            9..=18 => {
                let alt = ((frame >> 60) & 0xfff) as i32;
                if alt & 16 != 0 {
                    self.barometric_altitude_ft = Some(((alt >> 5) * 16 + (alt & 15)) * 25 - 1000);
                    self.altitude_sample = Some(sample);
                }
                let cpr = Cpr {
                    sample,
                    odd: (frame >> 58) & 1 != 0,
                    lat: ((frame >> 41) & 0x1ffff) as f64 / 131072.0,
                    lon: ((frame >> 24) & 0x1ffff) as f64 / 131072.0,
                };
                if let Some(pos) = self.last_cpr.and_then(|prior| cpr.pair(prior)) {
                    self.position = Some(pos);
                    self.segment = Some(segment);
                }
                self.last_cpr = Some(cpr);
            }
            19 => self.velocity = velocity(frame, sample),
            _ => {}
        }
    }
}

pub struct Decoder {
    oscillator: [Complex32; 16],
    signal: Vec<Complex32>,
    power: Vec<f32>,
    expected: u64,
    next: u64,
    tracks: BTreeMap<u32, Track>,
    segment: u64,
    valid: u64,
    crc_rejected: u64,
    omitted: u64,
}

impl crate::Broadcast for Decoder {
    fn new(_: u64) -> Self {
        Self {
            oscillator: std::array::from_fn(|k| {
                Complex32::from_polar(1.0, std::f32::consts::TAU * k as f32 / 16.0)
            }),
            signal: Vec::with_capacity(4096 + PACKET),
            power: Vec::with_capacity(4096 + PACKET),
            expected: 0,
            next: 0,
            tracks: BTreeMap::new(),
            segment: 0,
            valid: 0,
            crc_rejected: 0,
            omitted: 0,
        }
    }

    fn push(&mut self, samples: &[Complex32], first: u64) {
        if samples.is_empty() {
            return;
        }
        if first != self.expected {
            self.signal.clear();
            self.next = first;
            self.segment += 1;
            for track in self.tracks.values_mut() {
                track.last_cpr = None;
                track.velocity = None;
            }
        }
        self.expected = first + samples.len() as u64;
        let base = first - self.signal.len() as u64;
        // Remove block DC, rotate the desired channel to zero and coherently
        // integrate the four samples of each 0.5 µs PPM half-symbol.
        let dc = samples.iter().copied().sum::<Complex32>() / samples.len() as f32;
        self.signal.extend(
            samples
                .iter()
                .enumerate()
                .map(|(i, s)| (*s - dc) * self.oscillator[(i + first as usize) % 16]),
        );
        if self.signal.len() < PACKET {
            return;
        }
        self.power.clear();
        self.power.extend(
            self.signal
                .windows(4)
                .map(|x| (x[0] + x[1] + x[2] + x[3]).norm_sqr()),
        );
        let mut i = self.next.saturating_sub(base) as usize;
        while i + PACKET <= self.signal.len() {
            let p = &self.power[i..];
            i += 1;
            if p[0] <= p[4] || p[8] <= p[12] || p[28] <= p[32] || p[36] <= p[40] {
                continue;
            }
            let noise = [4, 12, 16, 20, 24, 32, 40, 44, 48, 52, 56, 60]
                .iter()
                .map(|k| p[*k])
                .sum::<f32>()
                / 12.0;
            if PREAMBLE.iter().any(|k| p[*k] < 2.0 * noise)
                || PREAMBLE.iter().map(|k| p[*k]).sum::<f32>() < 20.0 * noise
            {
                continue;
            }
            let mut frame = 0_u128;
            for k in 0..112 {
                let pos = 64 + k * 8;
                frame = (frame << 1) | u128::from(p[pos] > p[pos + 4]);
                if k == 4 && frame != 17 {
                    break;
                }
            }
            if frame >> 107 != 17 {
                continue;
            }
            if crc(frame) != 0 {
                self.crc_rejected += 1;
                continue;
            }
            let sample = base + i as u64 - 1;
            i += PACKET - 1;
            self.valid += 1;
            let address = ((frame >> 80) & 0xffffff) as u32;
            if self.tracks.len() >= MAX_ADDRESSES && !self.tracks.contains_key(&address) {
                self.omitted += 1;
                continue;
            }
            self.tracks
                .entry(address)
                .or_insert_with(|| Track {
                    address: format!("{address:06X}"),
                    first_sample: sample,
                    ..Track::default()
                })
                .add(frame, sample, self.segment);
        }
        self.next = base + i as u64;
        let consumed = self.signal.len() - (PACKET - 1);
        self.signal.drain(..consumed);
    }

    fn result(&self) -> Value {
        json!({
            "valid_frames":self.valid,
            "crc_rejected_alignments":self.crc_rejected,
            "omitted_frames":self.omitted,
            "tracks": self.tracks.values().collect::<Vec<_>>(),
        })
    }
    // Three published DF17 test vectors plus a CRC negative, entirely in memory.
    fn fixture(samples: &mut [Complex32], first: u64) {
        fixture_packets(
            samples,
            first,
            &[
                (3703, IDENT),
                (70691, IDENT ^ 1),
                (1_200_000, ODD),
                (5_601_235, EVEN),
            ],
        );
    }

    // Two synthetic 2 s tracks near 39.84 N, 104.72 W. The fixed DF17 test
    // vectors alternate even and odd CPR positions and include a small turn.
    // SURF101 travels northeast at 7,800 ft, SURF202 southwest at 32,500 ft.
    fn live_fixture(samples: &mut [Complex32], first: u64) {
        fixture_packets(
            samples,
            first,
            &[
                (80_000, 0x8DF00001204D5486C70C60CA9160),
                (98_203, 0x8DF00002204D5486CB0CA01489AA),
                (264_000, 0x8DF0000199008A0B40000083A9DF),
                (282_203, 0x8DF0000299052BA9C00000FA4CC5),
                (464_000, 0x8DF00001582D028DD53C12AC8256),
                (482_203, 0x8DF0000258A7C290E33DE59E3429),
                (1_600_000, 0x8DF00001582D061C8BD109220CA4),
                (1_618_203, 0x8DF0000258A7C61F7FD2CB6EC0A1),
                (3_600_000, 0x8DF00001582D028DDD3C18C24C29),
                (3_618_203, 0x8DF0000258A7C290C93DD9AF2BB8),
                (5_600_000, 0x8DF00001582D061C95D110427787),
                (5_618_203, 0x8DF0000258A7C61F5FD2BCD6CEA4),
                (7_600_000, 0x8DF00001582D028DE53C1FCB063C),
                (7_618_203, 0x8DF0000258A7C290A73DCADDFC87),
                (7_880_000, 0x8DF0000199008E0A800000C4834B),
                (7_898_203, 0x8DF00002990526AA4000007B381B),
                (9_600_000, 0x8DF00001582D061C9DD1162CF1A2),
                (9_618_203, 0x8DF0000258A7C61F3DD2AE021E9E),
                (11_600_000, 0x8DF00001582D028DED3C265B0139),
                (11_618_203, 0x8DF0000258A7C290853DBB7E7E2D),
                (13_600_000, 0x8DF00001582D061CA5D11D25F3ED),
                (13_618_203, 0x8DF0000258A7C61F1DD29FB9B7D6),
                (15_600_000, 0x8DF00001582D028DF53C2D177F5F),
                (15_618_203, 0x8DF0000258A7C290633DAC883781),
            ],
        );
    }
}

fn fixture_packets(samples: &mut [Complex32], first: u64, packets: &[(u64, u128)]) {
    samples.fill(Complex32::default());
    for &(start, frame) in packets {
        let lo = start.max(first);
        let hi = (start + PACKET as u64).min(first + samples.len() as u64);
        for index in lo..hi {
            let chip = (index - start) as usize / 4;
            let high = if chip < 16 {
                PREAMBLE.contains(&(chip * 4))
            } else {
                (frame >> (111 - (chip - 16) / 2)) & 1 != (chip as u128 & 1)
            };
            if high {
                let phase = -std::f32::consts::TAU * (index % 16) as f32 / 16.0;
                samples[(index - first) as usize] = Complex32::from_polar(0.31, phase);
            }
        }
    }
}

const IDENT: u128 = 0x8D4840D6202CC371C32CE0576098;
const EVEN: u128 = 0x8D40621D58C382D690C8AC2863A7;
const ODD: u128 = 0x8D40621D58C386435CC412692AD6;

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Broadcast;

    #[test]
    fn known_good_identification_and_crc_negative() {
        assert_eq!(crc(IDENT), 0);
        assert_eq!(callsign(IDENT).as_deref(), Some("KLM1023"));
        for i in 0..112 {
            assert_ne!(crc(IDENT ^ (1 << i)), 0);
        }
    }

    #[test]
    fn ground_track_and_heading_are_distinct_and_sample_timed() {
        // Examples A and B from The 1090 Megahertz Riddle, chapter 7.
        let ground = 0x8D485020994409940838175B284F;
        let air = 0x8DA05F219B06B6AF189400CBC33F;
        assert_eq!(crc(ground) | crc(air), 0);
        let mut track = Track::default();
        track.add(ground, 590 * RATE, 0);
        let v = track.velocity.as_ref().unwrap();
        assert_eq!(v.sample, 590 * RATE);
        assert!((v.ground_speed_kt.unwrap() - 159.20).abs() < 0.01);
        assert!((v.track_deg.unwrap() - 182.88).abs() < 0.01);
        assert!(v.heading_deg.is_none());
        track.add(air, 591 * RATE, 0);
        let v = track.velocity.as_ref().unwrap();
        assert_eq!(v.sample, 591 * RATE);
        assert!(v.track_deg.is_none() && v.ground_speed_kt.is_none());
        assert!((v.heading_deg.unwrap() - 243.98).abs() < 0.01);
    }

    #[test]
    fn velocity_missing_codes_are_not_zero_or_north() {
        let subtype1 = 1_u128 << 72;
        let east = 1_u128 << 56;
        let north = 1_u128 << 45;
        assert!(velocity(subtype1 | east, 0).is_none());
        assert!(velocity(subtype1 | north, 0).is_none());
        let still = velocity(subtype1 | east | north, 0).unwrap();
        assert_eq!(still.ground_speed_kt, Some(0.0));
        assert_eq!(still.track_deg, None);
        let fast = velocity((2 << 72) | (3 * east) | north, 0).unwrap();
        assert_eq!(fast.ground_speed_kt, Some(8.0));
        assert_eq!(fast.track_deg, Some(90.0));
        assert!(velocity((3 << 72) | east, 0).is_none());
        assert_eq!(
            velocity((4 << 72) | (1 << 66), 0).unwrap().heading_deg,
            Some(0.0)
        );
    }

    #[test]
    fn fixture_has_two_moving_tracks_and_restores_position_after_gap() {
        let mut decoder = Decoder::new(1_090_000_000);
        let mut block = [Complex32::default(); 4096];
        let mut first = 0;
        let mut last = [39.83, 39.85];
        for quarter in 1..=8 {
            if quarter == 5 {
                first += block.len() as u64;
            }
            while first < quarter * RATE / 4 {
                Decoder::live_fixture(&mut block, first);
                decoder.push(&block, first);
                first += block.len() as u64;
            }
            assert_eq!(decoder.tracks.len(), 2);
            for (i, track) in decoder.tracks.values().enumerate() {
                assert_eq!(track.callsign.as_deref(), Some(["SURF101", "SURF202"][i]));
                let pos = track.position.as_ref().unwrap();
                if quarter == 5 {
                    // Keep the pre-gap fix until another pair arrives.
                    assert_eq!(pos.latitude, last[i]);
                    assert!(track.velocity.is_none());
                } else {
                    assert_eq!(pos.latitude > last[i], i == 0);
                    assert_ne!(pos.latitude, last[i]);
                }
                assert_eq!(track.segment, Some(u64::from(quarter >= 6)));
                last[i] = pos.latitude;
            }
        }
        assert_eq!(decoder.valid, 24);
    }

    #[test]
    fn air_position_requires_fresh_complementary_pair() {
        let mut track = Track::default();
        track.add(ODD, 0, 0);
        track.add(EVEN, RATE * 11, 0);
        assert!(track.position.is_none());
        track.add(EVEN, RATE * 12, 0);
        assert!(track.position.is_none());
        track.add(ODD, RATE * 13, 0);
        track.add(EVEN, RATE * 14, 0);
        let pos = track.position.unwrap();
        assert!((pos.latitude - 52.2572).abs() < 0.0001);
        assert!((pos.longitude - 3.91937).abs() < 0.0001);
        assert_eq!(track.barometric_altitude_ft, Some(38000));
    }

    #[test]
    fn packet_crosses_blocks_but_never_a_gap() {
        let mut decoder = Decoder::new(1090000000);
        let mut data = [Complex32::default(); 4096];
        Decoder::fixture(&mut data, 0);
        decoder.push(&data, 0);
        Decoder::fixture(&mut data, 4096);
        decoder.push(&data, 4097);
        assert_eq!(decoder.valid, 0);
        for block in 0..19 {
            Decoder::fixture(&mut data, block * 4096);
            decoder.push(&data, block * 4096);
        }
        assert_eq!(decoder.valid, 1);
        assert!(decoder.crc_rejected > 0);
    }

    #[test]
    fn noisy_odd_and_even_frames_cannot_pair_across_missing_samples() {
        use rand::{rngs::StdRng, Rng, SeedableRng};
        let mut rng = StdRng::seed_from_u64(20261214);
        let mut decoder = Decoder::new(1_090_000_000);
        let mut block = [Complex32::default(); 4096];
        for first in [1_199_000, 5_601_000] {
            Decoder::fixture(&mut block, first);
            for sample in &mut block {
                *sample += Complex32::new(rng.gen_range(-0.08..0.08), rng.gen_range(-0.08..0.08));
            }
            decoder.push(&block, first);
        }
        let track = &decoder.tracks[&0x40621D];
        assert_eq!(track.frame_count, 2);
        assert_eq!(track.barometric_altitude_ft, Some(38_000));
        assert!(track.position.is_none());
    }
}

//! Receive-only Bell 202 and a small numeric subset of APRS. See docs/aprs.md.
use super::{hdlc, radio_filter::Filter};
use rustfft::num_complex::Complex32;
use serde_json::{json, Value};
use std::{f32::consts::TAU, sync::OnceLock};

const LIMIT: usize = 32;
const SPS: usize = 20; // Audio at 24 kHz, 1200 bits/s.
const TONES: [f32; 2] = [1200.0, 2200.0];

enum Packet {
    Beacon,
    Telemetry {
        sequence: u16,
        analog: [u8; 5],
        digital: u8,
    },
}

// Inspect the structure only. No station addresses, coordinates, comments,
// messages or raw frame data are carried across the parser boundary.
fn parse(frame: &[u8]) -> Option<Packet> {
    let mut info = frame;
    for index in 0..10 {
        let addr = info.get(..7)?;
        if addr[0] == b' ' << 1
            || !addr[..6]
                .iter()
                .all(|&x| x & 1 == 0 && matches!(x >> 1, b'0'..=b'9' | b'A'..=b'Z' | b' '))
        {
            return None;
        }
        info = &info[7..];
        if addr[6] & 1 != 0 {
            if index == 0 {
                return None;
            }
            let data = info.strip_prefix(&[0x03, 0xf0])?;
            if data.len() > 256 {
                return None;
            }
            return match data.first()? {
                b'T' => telemetry(data.strip_prefix(b"T#")?),
                b'!' | b'=' => beacon(&data[1..]),
                b'/' | b'@'
                    if data.len() >= 8
                        && data[1..7].iter().all(u8::is_ascii_digit)
                        && matches!(data[7], b'z' | b'h' | b'/') =>
                {
                    beacon(&data[8..])
                }
                _ => None,
            };
        }
    }
    None
}

fn telemetry(data: &[u8]) -> Option<Packet> {
    let mut values = [0u16; 6];
    for (chunk, value) in data.get(..24)?.chunks_exact(4).zip(&mut values) {
        if chunk[3] != b',' || !chunk[..3].iter().all(u8::is_ascii_digit) {
            return None;
        }
        *value = chunk[..3]
            .iter()
            .fold(0, |v, b| 10 * v + u16::from(b - b'0'));
    }
    let mut analog = [0; 5];
    for (out, &value) in analog.iter_mut().zip(&values[1..]) {
        *out = u8::try_from(value).ok()?;
    }
    let mut digital = 0;
    for &b in data.get(24..32)? {
        if !matches!(b, b'0' | b'1') {
            return None;
        }
        digital = (digital << 1) | (b - b'0');
    }
    Some(Packet::Telemetry {
        sequence: values[0],
        analog,
        digital,
    })
}

fn beacon(body: &[u8]) -> Option<Packet> {
    let digits = |s: &[u8]| s.iter().all(|b| b.is_ascii_digit() || *b == b' ');
    let plain = body.len() >= 19
        && body[4] == b'.'
        && body[14] == b'.'
        && matches!(body[7], b'N' | b'S')
        && matches!(body[17], b'E' | b'W')
        && digits(&body[..4])
        && digits(&body[5..7])
        && digits(&body[9..14])
        && digits(&body[15..17])
        && body[8].is_ascii_graphic()
        && body[18].is_ascii_graphic();
    let compressed = body.len() >= 13
        && matches!(body[0], b'/' | b'\\' | b'A'..=b'Z' | b'a'..=b'j')
        && body[1..9].iter().all(|b| (33..=123).contains(b))
        && body[9].is_ascii_graphic()
        && body[10..13].iter().all(|b| (32..=126).contains(b));
    (plain || compressed).then_some(Packet::Beacon)
}

#[derive(Default)]
struct Summary {
    first: Option<u64>,
    last: Option<u64>,
    telemetry: Vec<Value>,
    beacons: u32,
    reported: u32,
}

impl Summary {
    fn record(&mut self, packet: Packet, sample: u64) {
        // Multiple symbol phases can validate the same flag. Even the shortest
        // supported packet needs considerably more than 125 ms on air.
        if self.last.is_some_and(|last| sample < last + 1_000_000) {
            return;
        }
        self.first.get_or_insert(sample);
        self.last = Some(sample);
        match packet {
            Packet::Beacon => self.beacons += 1,
            Packet::Telemetry {
                sequence,
                analog,
                digital,
            } => {
                self.reported += 1;
                if self.telemetry.len() < LIMIT {
                    self.telemetry.push(json!({
                        "sequence": sequence, "analog": analog, "digital": digital, "sample": sample
                    }));
                }
            }
        }
    }
}

#[derive(Default)]
struct Timing {
    mark: bool,
    framer: hdlc::Framer,
}

struct Receiver {
    mix: [Complex32; 16],
    coarse: Filter<65>,
    channel: Filter<43>,
    samples: usize,
    last_iq: Complex32,
    dc: f32,
    last_audio: f32,
    window: [f32; SPS],
    tones: [[Complex32; SPS]; 2],
    timing: [[Timing; 3]; SPS],
    tick: usize,
}

impl Receiver {
    fn new() -> Self {
        Self {
            mix: std::array::from_fn(|i| Complex32::from_polar(1.0, TAU * i as f32 / 16.0)),
            coarse: Filter::new(16_000.0, 500_000.0),
            channel: Filter::new(8_000.0, 50_000.0),
            samples: 0,
            last_iq: Complex32::default(),
            dc: 0.0,
            last_audio: 0.0,
            window: [0.0; SPS],
            tones: TONES.map(|hz| {
                std::array::from_fn(|i| Complex32::from_polar(1.0, TAU * i as f32 * hz / 24_000.0))
            }),
            timing: std::array::from_fn(|_| std::array::from_fn(|_| Timing::default())),
            tick: 0,
        }
    }

    fn push(&mut self, block: &[Complex32], sample: u64, summary: &mut Summary) {
        let mixed = block.iter().zip(self.mix).map(|(x, m)| x * m).sum();
        self.coarse.push(mixed);
        self.samples += 1;
        if self.samples % 10 != 0 {
            return;
        }
        self.channel.push(self.coarse.output());
        if self.samples % 20 != 0 {
            return;
        }
        let iq = self.channel.output();
        let phase = (iq * self.last_iq.conj()).arg();
        self.last_iq = iq;
        self.dc += 0.025 * (phase - self.dc);
        // Interpolate the discriminator output from 25 to 24 kHz.
        let audio = phase - self.dc;
        let frac = (self.samples / 20) % 25;
        if frac != 0 {
            let x = self.last_audio + (audio - self.last_audio) * frac as f32 / 24.0;
            self.symbol(x, sample, summary);
        }
        self.last_audio = audio;
    }

    fn symbol(&mut self, x: f32, sample: u64, summary: &mut Summary) {
        self.window.copy_within(1.., 0);
        self.window[SPS - 1] = x;
        let [mark, space] = self.tones.each_ref().map(|tone| {
            self.window
                .iter()
                .zip(tone)
                .map(|(x, t)| t * *x)
                .sum::<Complex32>()
                .norm_sqr()
        });
        // Try symbol offsets and three tone balances. Only a complete frame
        // with a valid FCS can produce a candidate.
        for (timing, weight) in self.timing[self.tick].iter_mut().zip([0.5, 1.0, 2.0]) {
            let high = mark > weight * space;
            let bit = timing.mark == high;
            timing.mark = high;
            if let Some(packet) = timing.framer.push(bit).and_then(parse) {
                summary.record(packet, sample);
            }
        }
        self.tick = (self.tick + 1) % SPS;
    }
}

pub(super) struct Decoder {
    expected: u64,
    rx: Receiver,
    summary: Summary,
}

impl crate::Broadcast for Decoder {
    fn new(_frequency_hz: u64) -> Self {
        Self {
            expected: 0,
            rx: Receiver::new(),
            summary: Summary::default(),
        }
    }

    fn push(&mut self, samples: &[Complex32], first_sample: u64) {
        if first_sample != self.expected {
            self.rx = Receiver::new();
        }
        self.expected = first_sample + samples.len() as u64;
        for (i, block) in samples.chunks_exact(16).enumerate() {
            self.rx
                .push(block, first_sample + (i as u64 + 1) * 16, &mut self.summary);
        }
    }

    fn result(&self) -> Value {
        let s = &self.summary;
        json!({
            "valid_frames": s.reported + s.beacons,
            "beacon_frames": s.beacons, "telemetry_frames": s.reported,
            "omitted_frames": s.reported as usize - s.telemetry.len(),
            "first_sample": s.first, "last_sample": s.last, "telemetry": s.telemetry,
        })
    }

    fn fixture(samples: &mut [Complex32], first_sample: u64) {
        static WAVE: OnceLock<Vec<Complex32>> = OnceLock::new();
        let wave = WAVE.get_or_init(synthetic);
        let lo: [Complex32; 16] =
            std::array::from_fn(|i| Complex32::from_polar(0.6, -TAU * i as f32 / 16.0));
        for (i, out) in samples.iter_mut().enumerate() {
            let n = first_sample as usize + i;
            *out = wave.get(n * 3 / 1000).copied().unwrap_or_default() * lo[n % 16];
        }
    }
}

fn fixture_frame(payload: &[u8]) -> Vec<u8> {
    let mut frame = Vec::new();
    for (name, ssid) in [(b"APRS  ", 0xe0), (b"N0CALL", 0x61)] {
        frame.extend(name.iter().map(|b| b << 1));
        frame.push(ssid);
    }
    frame.extend([0x03, 0xf0]);
    frame.extend(payload);
    frame
}

// Deterministic synthetic receive test. Add carrier offset and unequal
// tone levels so a clean zero-offset bit stream alone cannot pass the test.
fn synthetic() -> Vec<Complex32> {
    let mut bits: Vec<bool> = (0..160).map(|i| 0x7e & (1 << (i % 8)) != 0).collect();
    bits.extend(hdlc::encode(&fixture_frame(
        b"T#042,123,045,255,000,007,10110001",
    )));
    bits.extend(hdlc::encode(&fixture_frame(b"!0000.00N/00000.00E-")));
    bits.extend([true; 32]);
    let (mut mark, mut tone, mut phase) = (true, 0f32, 0f32);
    let mut wave = Vec::new();
    for bit in bits {
        mark ^= !bit;
        let hz = if mark { 1200.0 } else { 2200.0 };
        for _ in 0..SPS {
            tone = (tone + TAU * hz / 24_000.0) % TAU;
            let deviation = if mark { 1700.0 } else { 2700.0 };
            phase = (phase + TAU * (1350.0 + deviation * tone.sin()) / 24_000.0) % TAU;
            wave.push(Complex32::from_polar(1.0, phase));
        }
    }
    wave
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Broadcast;

    #[test]
    fn only_numeric_telemetry_and_supported_beacons() {
        let telemetry = b"T#999,003,127,100,000,255,01111111ignore this comment";
        let packet = parse(&fixture_frame(telemetry)).unwrap();
        let mut summary = Summary::default();
        summary.record(packet, 4_000_000);
        assert_eq!(
            summary.telemetry,
            [json!({
                "sequence": 999, "analog": [3, 127, 100, 0, 255],
                "digital": 127, "sample": 4_000_000
            })]
        );
        let mut base = fixture_frame(b"=0000.00S/00000.00E-");
        assert!(matches!(parse(&base), Some(Packet::Beacon)));
        base[14] = 0x13;
        assert!(parse(&base).is_none());
        base[14] = 3;
        base[15] = 0xcc;
        assert!(parse(&base).is_none());
        assert!(matches!(
            parse(&fixture_frame(b"@120101z/ZZZZZZZZ-abc")),
            Some(Packet::Beacon)
        ));
        for invalid in [
            ":SOMEBODY :ignore",
            ">",
            "!bad",
            "@0000",
            "T#123,003,127,100,000,255,0111111",
            "T#123,256,127,100,000,255,01111111",
            "T#123,003.127,100,000,255,01111111",
            "T#123,003,127,100,000,255,01111112",
        ] {
            assert!(parse(&fixture_frame(invalid.as_bytes())).is_none());
        }
    }

    #[test]
    fn repeated_hypotheses_and_storage_are_bounded() {
        let mut decoder = Decoder::new(144_390_000);
        for i in 1..=40 {
            for delay in [0, 320, 640] {
                let packet = parse(&fixture_frame(b"T#042,123,045,255,000,007,10110001")).unwrap();
                decoder.summary.record(packet, 4_000_000 * i + delay);
            }
        }
        assert_eq!(decoder.result()["valid_frames"], 40);
        assert_eq!(decoder.result()["omitted_frames"], 8);
        assert_eq!(decoder.summary.telemetry.len(), LIMIT);
    }

    #[test]
    fn noisy_offset_reception_and_gap_recovery() {
        let mut complete = Decoder::new(144_390_000);
        let mut interrupted = Decoder::new(144_390_000);
        let mut block = [Complex32::default(); 4096];
        let mut state = 12345u32;
        let mut noise = || {
            state = state.wrapping_mul(1664525).wrapping_add(1013904223);
            state as i32 as f32 / i32::MAX as f32 * 0.3
        };
        for i in 0..1600 {
            let first = 4096 * i;
            Decoder::fixture(&mut block, first + 1337);
            for sample in &mut block {
                *sample += Complex32::new(noise(), noise());
            }
            complete.push(&block, first);
            // Skip a single block within the telemetry packet. The next
            // beacon must decode, but no frame can straddle this gap.
            if i != 600 {
                interrupted.push(&block, first);
            }
        }
        let result = complete.result();
        assert_eq!(result["valid_frames"], 2);
        assert_eq!(result["beacon_frames"], 1);
        let first = &result["telemetry"][0];
        assert_eq!(first["sequence"], 42);
        assert_eq!(first["digital"], 177);
        assert_eq!(first["analog"], json!([123, 45, 255, 0, 7]));
        assert_eq!(interrupted.result()["beacon_frames"], 1);
        assert_eq!(interrupted.result()["telemetry_frames"], 0);
    }
}

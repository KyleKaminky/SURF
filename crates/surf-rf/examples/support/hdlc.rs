//! Bit-synchronous HDLC deframing after NRZI decoding. RFC 1662 §§5, C.2.
//! Both AIS and AX.25 deliver each octet least-significant bit first.

const MAX_DATA: usize = 330;
const FLAG: u8 = 0x7e;

fn fcs(bytes: &[u8]) -> u16 {
    let mut crc = 0xffff;
    for byte in bytes {
        crc ^= u16::from(*byte);
        for _ in 0..8 {
            crc = if crc & 1 == 0 {
                crc >> 1
            } else {
                (crc >> 1) ^ 0x8408
            };
        }
    }
    !crc
}

#[derive(Default)]
pub(super) struct Framer {
    pending: u8,
    held: u8,
    active: bool,
    ones: u8,
    nbits: usize,
    data: Vec<u8>,
}

impl Framer {
    /// Delay de-stuffing by one flag. Neither flag can supply a data or stuffed bit.
    pub(super) fn push(&mut self, bit: bool) -> Option<&[u8]> {
        if self.held < 8 {
            self.held += 1;
        } else if self.active {
            self.accept(self.pending & 0x80 != 0);
        }
        self.pending = (self.pending << 1) | u8::from(bit);
        if self.held != 8 || self.pending != FLAG {
            return None;
        }
        let n = self.nbits / 8;
        let good = self.active && self.ones != 5 && self.nbits % 8 == 0 && n >= 3;
        self.active = true;
        self.held = 0;
        self.ones = 0;
        self.nbits = 0;
        if good && fcs(&self.data[..n - 2]).to_le_bytes() == self.data[n - 2..n] {
            return Some(&self.data[..n - 2]);
        }
        None
    }

    fn accept(&mut self, bit: bool) {
        if self.ones == 5 {
            self.ones = 0;
            self.active = !bit;
            return;
        }
        if self.nbits == (MAX_DATA + 2) * 8 {
            self.active = false;
            return;
        }
        self.ones = if bit { self.ones + 1 } else { 0 };
        if self.nbits == 0 {
            self.data.clear();
        }
        let index = self.nbits / 8;
        if index == self.data.len() {
            self.data.push(0);
        }
        self.data[index] |= u8::from(bit) << (self.nbits % 8);
        self.nbits += 1;
    }
}

/// Offline fixture builder only. Constructs logical bits between two flags.
pub(super) fn encode(bytes: &[u8]) -> Vec<bool> {
    assert!(bytes.len() <= MAX_DATA);
    let flag = || (0..8).map(|i| FLAG & (1 << i) != 0);
    let mut bits: Vec<bool> = flag().collect();
    let mut ones = 0;
    for byte in bytes.iter().copied().chain(fcs(bytes).to_le_bytes()) {
        for i in 0..8 {
            let bit = byte & (1 << i) != 0;
            bits.push(bit);
            ones = if bit { ones + 1 } else { 0 };
            if ones == 5 {
                bits.push(false);
                ones = 0;
            }
        }
    }
    bits.extend(flag());
    bits
}

#[cfg(test)]
mod tests {
    use super::*;

    fn frames(bits: &[bool]) -> Vec<Vec<u8>> {
        let mut decoder = Framer::default();
        bits.iter()
            .filter_map(|b| decoder.push(*b).map(<[u8]>::to_vec))
            .collect()
    }

    #[test]
    fn x25_check_and_consecutive_flags() {
        assert_eq!(fcs(b"123456789"), 0x906e);
        let bytes = [0, 0xff, FLAG, 0xf8, 0xff, 0x1f];
        let mut bits = encode(&bytes);
        bits.extend(encode(&bytes));
        bits.extend(&encode(&bytes)[8..]);
        assert_eq!(frames(&bits), [bytes; 3]);
    }

    #[test]
    fn truncated_corrupt_unstuffed_and_oversized_frames_resynchronize() {
        let valid = encode(&[0xff; MAX_DATA]);
        assert_eq!(frames(&valid).len(), 1);
        let mut corrupted = valid.clone();
        corrupted[8] = false;
        assert!(frames(&corrupted).is_empty());
        assert!(frames(&valid[..valid.len() - 1]).is_empty());
        let mut missing_stuff = valid.clone();
        missing_stuff.remove(13);
        assert!(frames(&missing_stuff).is_empty());
        let mut long = valid[..8].to_vec();
        long.extend(std::iter::repeat_n(false, MAX_DATA * 9));
        long.extend(valid);
        assert_eq!(frames(&long).len(), 1);
    }
}

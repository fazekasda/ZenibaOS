// SPDX-License-Identifier: Apache-2.0
//! Native digest for the WebSocket handshake: SHA-1 (FIPS 180-4) and the
//! `Sec-WebSocket-Accept` value of RFC 6455 section 4.2.2. Plan row N69.
//!
//! SHA-1 is used here only because RFC 6455 fixes it for the accept value.
//! It proves that the server read the handshake, not who the peer is. Do not
//! use it for anything that needs collision resistance.
//!
//! No heap, no `unsafe`, no panics: the state is 92 bytes.

/// GUID appended to the client key (RFC 6455 section 1.3).
pub const GUID: &[u8; 36] = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

/// Length of the base64 accept value: 20 digest bytes in 28 characters.
pub const ACCEPT_LEN: usize = 28;

/// Incremental SHA-1.
#[derive(Clone)]
pub struct Sha1 {
    state: [u32; 5],
    block: [u8; 64],
    /// Bytes in `block`.
    filled: usize,
    /// Message bytes so far, modulo 2^64.
    total: u64,
}

impl Default for Sha1 {
    fn default() -> Self {
        Self::new()
    }
}

impl Sha1 {
    pub const fn new() -> Self {
        Self {
            state: [
                0x6745_2301,
                0xEFCD_AB89,
                0x98BA_DCFE,
                0x1032_5476,
                0xC3D2_E1F0,
            ],
            block: [0; 64],
            filled: 0,
            total: 0,
        }
    }

    pub fn update(&mut self, data: &[u8]) {
        self.total = self.total.wrapping_add(data.len() as u64);
        for &byte in data {
            if let Some(slot) = self.block.get_mut(self.filled) {
                *slot = byte;
            }
            self.filled += 1;
            if self.filled == 64 {
                self.compress();
                self.filled = 0;
            }
        }
    }

    pub fn finish(mut self) -> [u8; 20] {
        let bits = self.total.wrapping_mul(8);
        self.update(&[0x80]);
        while self.filled != 56 {
            self.update(&[0]);
        }
        self.update(&bits.to_be_bytes());
        let mut out = [0u8; 20];
        for (chunk, word) in out.chunks_exact_mut(4).zip(self.state) {
            chunk.copy_from_slice(&word.to_be_bytes());
        }
        out
    }

    fn compress(&mut self) {
        let mut w = [0u32; 80];
        for (word, chunk) in w.iter_mut().zip(self.block.chunks_exact(4)) {
            *word = u32::from_be_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }
        let [mut a, mut b, mut c, mut d, mut e] = self.state;
        for (i, &word) in w.iter().enumerate() {
            let (f, k) = match i {
                0..=19 => ((b & c) | (!b & d), 0x5A82_7999),
                20..=39 => (b ^ c ^ d, 0x6ED9_EBA1),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8F1B_BCDC),
                _ => (b ^ c ^ d, 0xCA62_C1D6),
            };
            let t = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(word);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = t;
        }
        for (s, v) in self.state.iter_mut().zip([a, b, c, d, e]) {
            *s = s.wrapping_add(v);
        }
    }
}

/// SHA-1 of `data` in one call.
pub fn sha1(data: &[u8]) -> [u8; 20] {
    let mut hash = Sha1::new();
    hash.update(data);
    hash.finish()
}

/// `base64(SHA-1(key + GUID))`, the `Sec-WebSocket-Accept` value. `key` is
/// the client's `Sec-WebSocket-Key` value as sent, already checked.
pub fn accept(key: &[u8]) -> [u8; ACCEPT_LEN] {
    let mut hash = Sha1::new();
    hash.update(key);
    hash.update(GUID);
    let digest = hash.finish();
    let mut out = [b'='; ACCEPT_LEN];
    for (group, chunk) in out.chunks_exact_mut(4).zip(digest.chunks(3)) {
        let b0 = chunk.first().copied().unwrap_or(0);
        let b1 = chunk.get(1).copied().unwrap_or(0);
        let b2 = chunk.get(2).copied().unwrap_or(0);
        let n = u32::from(b0) << 16 | u32::from(b1) << 8 | u32::from(b2);
        for (j, slot) in group.iter_mut().enumerate() {
            if j <= chunk.len() {
                *slot = ALPHABET[((n >> (18 - 6 * j)) & 63) as usize];
            }
        }
    }
    out
}

const ALPHABET: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

/// Value of a standard base64 character, or `None`.
pub(crate) fn base64_value(byte: u8) -> Option<u8> {
    ALPHABET
        .iter()
        .position(|&c| c == byte)
        .and_then(|i| u8::try_from(i).ok())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hex(bytes: &[u8]) -> [u8; 40] {
        let mut out = [0u8; 40];
        for (pair, byte) in out.chunks_exact_mut(2).zip(bytes) {
            pair[0] = b"0123456789abcdef"[usize::from(byte >> 4)];
            pair[1] = b"0123456789abcdef"[usize::from(byte & 15)];
        }
        out
    }

    // FIPS 180-4 / NIST CAVS example vectors.
    #[test]
    fn sha1_known_vectors() {
        assert_eq!(
            &hex(&sha1(b"")),
            b"da39a3ee5e6b4b0d3255bfef95601890afd80709"
        );
        assert_eq!(
            &hex(&sha1(b"abc")),
            b"a9993e364706816aba3e25717850c26c9cd0d89d"
        );
        assert_eq!(
            &hex(&sha1(
                b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"
            )),
            b"84983e441c3bd26ebaae4aa1f95129e5e54670f1"
        );
    }

    #[test]
    fn sha1_million_a() {
        let mut hash = Sha1::new();
        for _ in 0..1000 {
            hash.update(&[b'a'; 1000]);
        }
        assert_eq!(
            &hex(&hash.finish()),
            b"34aa973cd4c4daa4f61eeb2bdbad27316534016f"
        );
    }

    /// Padding boundaries: 55, 56, 63, 64 and 65 bytes, fed whole and split
    /// at every position.
    #[test]
    fn sha1_split_and_padding_boundaries() {
        let data = [0x5Au8; 130];
        for len in [0, 1, 55, 56, 57, 63, 64, 65, 119, 120, 128, 130] {
            let whole = sha1(&data[..len]);
            for split in 0..=len {
                let mut hash = Sha1::new();
                hash.update(&data[..split]);
                hash.update(&data[split..len]);
                assert_eq!(hash.finish(), whole, "len {len} split {split}");
            }
        }
        // 56 bytes need a second padding block.
        assert_eq!(
            &hex(&sha1(&data[..56])),
            &hex(&{
                let mut h = Sha1::new();
                for b in &data[..56] {
                    h.update(core::slice::from_ref(b));
                }
                h.finish()
            })
        );
    }

    /// RFC 6455 section 1.3 example.
    #[test]
    fn accept_rfc_vector() {
        assert_eq!(
            &accept(b"dGhlIHNhbXBsZSBub25jZQ=="),
            b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
        );
    }

    #[test]
    fn base64_alphabet() {
        assert_eq!(base64_value(b'A'), Some(0));
        assert_eq!(base64_value(b'/'), Some(63));
        assert_eq!(base64_value(b'='), None);
        assert_eq!(base64_value(b'-'), None);
    }
}

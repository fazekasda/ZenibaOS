//! Integers from and to bytes and floats.

use super::{
    CHUNK, Failure, IntError, Num, alloc, finish, from_i64, from_u64, magnitude_bits, write,
};
use crate::heap::{Heap, Kind};
use crate::string::{self, Text};
use crate::{Fault, Value};

/// `value.to_bytes(len, byteorder, signed=signed)`, a new `bytes`. The errors
/// are those of `mp_obj_int_to_bytes`.
pub fn to_bytes(
    heap: &mut Heap<'_>,
    value: Value,
    len: usize,
    little: bool,
    signed: bool,
) -> Result<Value, Failure> {
    let n = Num::of(heap, value)?;
    if n.neg && !signed {
        return Err(IntError::NegativeUnsigned.into());
    }
    let overflow = || IntError::BytesOverflow(u32::try_from(len).unwrap_or(u32::MAX));
    // Two's complement: zeros up to the first digit that is not 0.
    let mut first = 0;
    while first < n.len && n.digit(heap, first)? == 0 {
        first += 1;
    }
    let fill: u8 = if n.neg { 0xff } else { 0 };
    let word = |heap: &Heap<'_>, at: usize| -> Result<u32, Fault> {
        let digit = n.digit(heap, at)?;
        Ok(if !n.neg || at < first {
            digit
        } else if at == first {
            digit.wrapping_neg()
        } else {
            !digit
        })
    };
    let byte = |heap: &Heap<'_>, at: usize| -> Result<u8, Fault> {
        let [a, b, c, d] = word(heap, at / 4)?.to_le_bytes();
        Ok(match at % 4 {
            0 => a,
            1 => b,
            2 => c,
            _ => d,
        })
    };
    // Every byte that does not fit must only repeat the sign.
    for at in len..n.len * 4 {
        if byte(heap, at)? != fill {
            return Err(overflow().into());
        }
    }
    // MicroPython works on 16-bit digits, and tests the sign bit of the last
    // byte that it made. For a large number that is the last byte of the
    // result only when the digits fill it exactly. So `(2**39).to_bytes(5,
    // 'big', signed=True)` is accepted there, and here.
    let exact =
        n.value.as_int().is_some() || len == (magnitude_bits(heap, &n)? as usize).div_ceil(16) * 2;
    if signed && exact {
        let fits = match len.checked_sub(1) {
            Some(last) => byte(heap, last)? >> 7 == fill >> 7,
            None => n.len == 0,
        };
        if !fits {
            return Err(overflow().into());
        }
    }
    let out = heap.alloc_bytes_uninit(Kind::Bytes, len)?;
    for at in 0..len.div_ceil(4) {
        let bytes = word(heap, at)?.to_le_bytes();
        let target = heap.bytes_mut(out)?;
        for (place, byte) in (at * 4..len).zip(bytes) {
            let place = if little { place } else { len - 1 - place };
            *target.get_mut(place).ok_or(Fault::Corrupt)? = byte;
        }
    }
    Ok(out)
}

/// The unsigned integer of the bytes of a `bytes` or `str`, as
/// `int.from_bytes`.
pub fn from_bytes(heap: &mut Heap<'_>, source: Value, little: bool) -> Result<Value, Fault> {
    let bytes = text(heap, source)?;
    let total = bytes.len();
    // The digits that count, without the zeros at the top.
    let used = if little {
        bytes.iter().rposition(|&b| b != 0).map_or(0, |at| at + 1)
    } else {
        total - bytes.iter().position(|&b| b != 0).unwrap_or(total)
    };
    // The byte of a significance.
    let place = |at: usize| if little { at } else { total - 1 - at };
    let digit = |bytes: &[u8], at: usize| -> Result<u32, Fault> {
        let mut digit = 0;
        for byte in (at * 4..used).take(4).rev() {
            digit = (digit << 8) | u32::from(*bytes.get(place(byte)).ok_or(Fault::Corrupt)?);
        }
        Ok(digit)
    };
    if used <= 8 {
        let n = u64::from(digit(bytes, 0)?) | (u64::from(digit(bytes, 1)?) << 32);
        return from_u64(heap, n);
    }
    let len = used.div_ceil(4);
    let out = alloc(heap, len)?;
    let mut digits = [0; CHUNK];
    let mut at = 0;
    while at < len {
        let count = CHUNK.min(len - at);
        let bytes = text(heap, source)?;
        for (offset, target) in digits.iter_mut().take(count).enumerate() {
            *target = digit(bytes, at + offset)?;
        }
        write(heap, out, at, digits.get(..count).ok_or(Fault::Corrupt)?)?;
        at += count;
    }
    finish(heap, out, len, false)
}

/// The bytes of a `str` or `bytes`.
pub(super) fn text<'a>(heap: &'a Heap<'_>, value: Value) -> Result<&'a [u8], Fault> {
    match string::text(heap, value)? {
        Some(Text::Str(bytes) | Text::Bytes(bytes)) => Ok(bytes),
        None => Err(Fault::Corrupt),
    }
}

/// The nearest `f32`, ties to even, and infinity beyond the largest.
///
/// MicroPython adds the digits one by one in `f32`, which rounds more than once
/// and can differ from this in the last bit.
pub fn to_f32(heap: &Heap<'_>, value: Value) -> Result<f32, Fault> {
    let n = Num::of(heap, value)?;
    let bits = magnitude_bits(heap, &n)?;
    let magnitude = if bits > 128 {
        f32::INFINITY
    } else {
        // The top 64 bits, and in the lowest of them whether a 1 is below.
        let shift = bits.saturating_sub(64);
        let (word, low) = ((shift / 32) as usize, shift % 32);
        let mut digits = [0; 3];
        n.read(heap, word, &mut digits)?;
        let [a, b, c] = digits;
        let window = u128::from(a) | (u128::from(b) << 32) | (u128::from(c) << 64);
        let mut top = (window >> low) as u64;
        let mut lost = a & !(u32::MAX << low) != 0;
        for at in 0..word {
            lost = lost || n.digit(heap, at)? != 0;
        }
        top |= u64::from(lost);
        // `shift` is at most 64, a normal exponent.
        top as f32 * f32::from_bits((127 + shift) << 23)
    };
    Ok(if n.neg { -magnitude } else { magnitude })
}

/// `int(x)` of a float, which drops the fraction.
pub fn from_f32(heap: &mut Heap<'_>, x: f32) -> Result<Value, Failure> {
    let bits = x.to_bits();
    let neg = bits >> 31 != 0;
    let exponent = (bits >> 23) & 0xff;
    let fraction = bits & 0x007f_ffff;
    if exponent == 0xff {
        return Err(if fraction == 0 {
            IntError::InfinityToInt
        } else {
            IntError::NanToInt
        }
        .into());
    }
    let Some(exponent) = exponent.checked_sub(127) else {
        return Ok(from_i64(heap, 0)?);
    };
    let mantissa = u64::from(fraction | 0x0080_0000);
    if exponent <= 62 {
        let magnitude = if exponent <= 23 {
            mantissa >> (23 - exponent)
        } else {
            mantissa << (exponent - 23)
        };
        let value = from_u64(heap, magnitude)?;
        return if neg {
            Ok(super::neg(heap, value)?)
        } else {
            Ok(value)
        };
    }
    // At most 127, so the shift is at most 104 and the digits at most 5.
    let shift = exponent - 23;
    let (word, low) = ((shift / 32) as usize, shift % 32);
    let out = alloc(heap, word + 2)?;
    let zeros = [0; 3];
    write(heap, out, 0, zeros.get(..word).ok_or(Fault::Corrupt)?)?;
    let pair = mantissa << low;
    write(heap, out, word, &[pair as u32, (pair >> 32) as u32])?;
    Ok(finish(heap, out, word + 2, neg)?)
}

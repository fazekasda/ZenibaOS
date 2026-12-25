//! The operations that take time in proportion to the size of their operands.

use super::{
    CHUNK, Failure, IntError, Num, alloc, compare_magnitudes, copy, finish, from_i64, write,
};
use crate::heap::Heap;
use crate::{Class, Fault, Value};

/// Runs `digit` over the places `0..len` of two magnitudes and stores what it
/// returns.
fn combine(
    heap: &mut Heap<'_>,
    a: &Num,
    b: &Num,
    out: Value,
    len: usize,
    mut digit: impl FnMut(usize, u32, u32) -> u32,
) -> Result<(), Fault> {
    let (mut x, mut y) = ([0; CHUNK], [0; CHUNK]);
    let mut at = 0;
    while at < len {
        let count = CHUNK.min(len - at);
        a.read(heap, at, &mut x)?;
        b.read(heap, at, &mut y)?;
        for (place, (x, y)) in x.iter_mut().zip(&y).take(count).enumerate() {
            *x = digit(at + place, *x, *y);
        }
        write(heap, out, at, x.get(..count).ok_or(Fault::Corrupt)?)?;
        at += count;
    }
    Ok(())
}

/// `|a| - |b|` into the first `a.len` digits of `out`, where `|a| >= |b|`.
pub(super) fn subtract_magnitudes(
    heap: &mut Heap<'_>,
    a: &Num,
    b: &Num,
    out: Value,
) -> Result<(), Fault> {
    let mut borrow = false;
    combine(heap, a, b, out, a.len, |_, x, y| {
        let (difference, first) = x.overflowing_sub(y);
        let (difference, second) = difference.overflowing_sub(u32::from(borrow));
        borrow = first | second;
        difference
    })
}

/// `a` plus the magnitude of `b` with the sign `b_neg`.
pub(super) fn add_signed(
    heap: &mut Heap<'_>,
    a: &Num,
    b: &Num,
    b_neg: bool,
) -> Result<Value, Fault> {
    if a.neg == b_neg {
        let len = a.len.max(b.len) + 1;
        let out = alloc(heap, len)?;
        let mut carry = 0;
        combine(heap, a, b, out, len, |_, x, y| {
            let sum = u64::from(x) + u64::from(y) + carry;
            carry = sum >> 32;
            sum as u32
        })?;
        return finish(heap, out, len, a.neg);
    }
    let (large, small, neg) = match compare_magnitudes(heap, a, b)? {
        core::cmp::Ordering::Less => (b, a, b_neg),
        _ => (a, b, a.neg),
    };
    // The signs differ, so one of the two is below 0 and not empty.
    let out = alloc(heap, large.len)?;
    subtract_magnitudes(heap, large, small, out)?;
    finish(heap, out, large.len, neg)
}

fn pair(a: Value, b: Value) -> Option<(i32, i32)> {
    Some((a.as_int()?, b.as_int()?))
}

pub fn add(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Value, Fault> {
    if let Some((x, y)) = pair(a, b) {
        return from_i64(heap, i64::from(x) + i64::from(y));
    }
    let (a, b) = (Num::of(heap, a)?, Num::of(heap, b)?);
    add_signed(heap, &a, &b, b.neg)
}

pub fn sub(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Value, Fault> {
    if let Some((x, y)) = pair(a, b) {
        return from_i64(heap, i64::from(x) - i64::from(y));
    }
    let (a, b) = (Num::of(heap, a)?, Num::of(heap, b)?);
    add_signed(heap, &a, &b, !b.neg)
}

/// The magnitude of a number with another sign.
fn with_sign(heap: &mut Heap<'_>, n: &Num, neg: bool) -> Result<Value, Fault> {
    let out = alloc(heap, n.len)?;
    copy(heap, n, out)?;
    finish(heap, out, n.len, neg)
}

pub fn neg(heap: &mut Heap<'_>, a: Value) -> Result<Value, Fault> {
    if let Class::Int(x) = a.class() {
        return from_i64(heap, -i64::from(x));
    }
    let a = Num::of(heap, a)?;
    with_sign(heap, &a, !a.neg)
}

pub fn abs(heap: &mut Heap<'_>, a: Value) -> Result<Value, Fault> {
    if let Class::Int(x) = a.class() {
        return from_i64(heap, i64::from(x).abs());
    }
    let n = Num::of(heap, a)?;
    if n.neg {
        with_sign(heap, &n, false)
    } else {
        Ok(n.value)
    }
}

/// `~a`, which is `-a - 1`.
pub fn invert(heap: &mut Heap<'_>, a: Value) -> Result<Value, Fault> {
    if let Class::Int(x) = a.class() {
        return Value::int(!x).ok_or(Fault::Corrupt);
    }
    let mut a = Num::of(heap, a)?;
    a.neg = !a.neg;
    let one = Num::of(heap, Value::TRUE)?;
    add_signed(heap, &a, &one, true)
}

/// Turns the digits of a magnitude into those of two's complement, where the
/// number is below 0: zeros up to the first digit that is not 0, which is
/// negated, and inverted from there.
struct Complement {
    neg: bool,
    first: usize,
}

impl Complement {
    fn of(heap: &Heap<'_>, n: &Num) -> Result<Self, Fault> {
        let mut first = 0;
        if n.neg {
            // The number is not 0, so this ends below its length.
            while n.digit(heap, first)? == 0 && first < n.len {
                first += 1;
            }
        }
        Ok(Self { neg: n.neg, first })
    }

    fn digit(&self, at: usize, digit: u32) -> u32 {
        if !self.neg || at < self.first {
            digit
        } else if at == self.first {
            digit.wrapping_neg()
        } else {
            !digit
        }
    }
}

fn bits(
    heap: &mut Heap<'_>,
    a: Value,
    b: Value,
    digit: fn(u32, u32) -> u32,
) -> Result<Value, Fault> {
    if let Some((x, y)) = pair(a, b) {
        let result = digit(x.cast_unsigned(), y.cast_unsigned()).cast_signed();
        return Value::int(result).ok_or(Fault::Corrupt);
    }
    let (a, b) = (Num::of(heap, a)?, Num::of(heap, b)?);
    let (x_complement, y_complement) = (Complement::of(heap, &a)?, Complement::of(heap, &b)?);
    let neg = digit(u32::from(a.neg), u32::from(b.neg)) & 1 != 0;
    // One digit more than either: it holds the sign alone.
    let len = a.len.max(b.len) + 1;
    let out = alloc(heap, len)?;
    let mut carry = 1;
    combine(heap, &a, &b, out, len, |at, x, y| {
        let result = digit(x_complement.digit(at, x), y_complement.digit(at, y));
        if neg {
            // Back to a magnitude: invert and add 1.
            let sum = u64::from(!result) + carry;
            carry = sum >> 32;
            sum as u32
        } else {
            result
        }
    })?;
    finish(heap, out, len, neg)
}

pub fn and(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Value, Fault> {
    bits(heap, a, b, |x, y| x & y)
}

pub fn or(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Value, Fault> {
    bits(heap, a, b, |x, y| x | y)
}

pub fn xor(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Value, Fault> {
    bits(heap, a, b, |x, y| x ^ y)
}

/// A shift count. It has to fit a machine word of the badge, without its
/// lowest number, as `mpz_as_int_checked`.
fn count(heap: &Heap<'_>, value: Value) -> Result<u32, Failure> {
    let n = Num::of(heap, value)?;
    let magnitude = n.digit(heap, 0)?;
    if n.len > 1 || magnitude > i32::MAX.cast_unsigned() {
        return Err(IntError::Overflow.into());
    }
    if n.neg {
        return Err(IntError::NegativeShift.into());
    }
    Ok(magnitude)
}

/// `digit` shifted left by `bits`, below 32, with the bits of the digit under
/// it.
pub(super) fn shifted(digit: u32, under: u32, bits: u32) -> u32 {
    if bits == 0 {
        digit
    } else {
        (digit << bits) | (under >> (32 - bits))
    }
}

/// The magnitude of `n`, shifted left by `count` bits, into the first
/// `count / 32 + n.len + 1` digits of `out`.
pub(super) fn shift_left(
    heap: &mut Heap<'_>,
    n: &Num,
    count: u32,
    out: Value,
) -> Result<(), Fault> {
    let (words, bits) = ((count / 32) as usize, count % 32);
    let zeros = [0; CHUNK];
    let mut at = 0;
    while at < words {
        let part = zeros.get(..CHUNK.min(words - at)).ok_or(Fault::Corrupt)?;
        write(heap, out, at, part)?;
        at += part.len();
    }
    let mut digits = [0; CHUNK];
    let mut under = 0;
    let len = n.len + 1;
    let mut at = 0;
    while at < len {
        let count = CHUNK.min(len - at);
        n.read(heap, at, &mut digits)?;
        for digit in digits.iter_mut().take(count) {
            let here = *digit;
            *digit = shifted(here, under, bits);
            under = here;
        }
        write(
            heap,
            out,
            words + at,
            digits.get(..count).ok_or(Fault::Corrupt)?,
        )?;
        at += count;
    }
    Ok(())
}

/// `a << b`.
pub fn shl(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Value, Failure> {
    let count = count(heap, b)?;
    if let Some(x) = a.as_int()
        && count < 32
    {
        return Ok(from_i64(heap, i64::from(x) << count)?);
    }
    let a = Num::of(heap, a)?;
    if a.len == 0 || count == 0 {
        return Ok(a.value);
    }
    // Below 2^27, so no overflow. A result beyond the arena is `NoSpace`.
    let len = (count / 32) as usize + a.len + 1;
    let out = alloc(heap, len)?;
    shift_left(heap, &a, count, out)?;
    Ok(finish(heap, out, len, a.neg)?)
}

/// `a >> b`, which rounds towards minus infinity.
pub fn shr(heap: &mut Heap<'_>, a: Value, b: Value) -> Result<Value, Failure> {
    let count = count(heap, b)?;
    let a = Num::of(heap, a)?;
    if a.len == 0 || count == 0 {
        return Ok(a.value);
    }
    let (words, bits) = ((count / 32) as usize, count % 32);
    if words >= a.len {
        return Ok(Value::int(if a.neg { -1 } else { 0 }).ok_or(Fault::Corrupt)?);
    }
    // Whether a 1 falls off.
    let mut lost = a.digit(heap, words)? & !(u32::MAX << bits) != 0;
    for at in 0..words {
        if lost {
            break;
        }
        lost = a.digit(heap, at)? != 0;
    }
    let kept = a.len - words;
    // One more digit for the carry of the rounding.
    let out = alloc(heap, kept + 1)?;
    let mut digits = [0; CHUNK + 1];
    let mut carry = a.neg && lost;
    let mut at = 0;
    while at <= kept {
        let count = CHUNK.min(kept + 1 - at);
        a.read(heap, words + at, &mut digits)?;
        let mut result = [0; CHUNK];
        for (result, pair) in result.iter_mut().zip(digits.windows(2)).take(count) {
            let &[digit, above] = pair else {
                return Err(Fault::Corrupt.into());
            };
            let mut value = if bits == 0 {
                digit
            } else {
                (digit >> bits) | (above << (32 - bits))
            };
            if carry {
                (value, carry) = value.overflowing_add(1);
            }
            *result = value;
        }
        write(heap, out, at, result.get(..count).ok_or(Fault::Corrupt)?)?;
        at += count;
    }
    Ok(finish(heap, out, kept + 1, a.neg)?)
}

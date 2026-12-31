//! Integers of any size, with MicroPython's results (`py/objint_mpz.c`).
//!
//! An integer that fits 31 bits is a small integer and never a block. A larger
//! one is a block of kind `BigInt`: its magnitude in 32-bit digits, the lowest
//! first and the highest not 0, with [`NEGATIVE`] as its flag. So equal numbers
//! have one form. The functions take both forms, and `False` and `True`.
//!
//! # Simple and stepped
//!
//! A simple function ends in one call. Its time is linear in the size of its
//! operands and result, and the caller charges the fuel for that. A stepped
//! one returns a job when the operands are large. The job does a bounded piece
//! with each step.
//!
//! | Function | Form |
//! | --- | --- |
//! | [`add`], [`sub`], [`neg`], [`abs`], [`invert`] | simple |
//! | [`and`], [`or`], [`xor`], [`shl`], [`shr`] | simple |
//! | [`compare`], [`eq`], [`truth`], [`bit_length`], [`hash`] | simple |
//! | [`to_bytes`], [`from_bytes`], [`to_f32`], [`from_f32`] and the machine words | simple |
//! | [`mul`], [`floor_div`], [`modulo`], [`divmod`], [`pow`], [`pow_mod`] | stepped, see [`Job`] |
//! | [`parse`], [`to_str`] | stepped for long texts and numbers, see [`Parse`] and [`ToStr`] |
//!
//! The largest number that fits the arena makes a long step of a simple
//! function, as a list that grows does.

mod convert;
mod engine;
mod job;
mod linear;
#[cfg(test)]
mod tests;
mod text;

pub use convert::{from_bytes, from_f32, to_bytes, to_f32};
pub use job::{Job, Output, SLOTS, Start, divmod, floor_div, modulo, mul, pow, pow_mod};
pub use linear::{abs, add, and, invert, neg, or, shl, shr, sub, xor};
pub use text::{Begun, PARSE_SLOTS, Parse, Style, TO_STR_SLOTS, ToStr, parse, to_str};
pub(crate) use text::{PRINT_TEXT, is_long, parse_constant, short_decimal};

use core::cmp::Ordering;

use crate::heap::{Heap, Kind};
use crate::{Class, Constant, Fault, Value};

/// The flag of a `BigInt` block whose number is below 0.
pub const NEGATIVE: u8 = 1;
/// The most digits of 32 bits that an operator takes or gives: 262,144 bits,
/// which are about 78,900 decimal digits. The operations that are linear in
/// their operands are not sliced. At an estimated 0.5 microseconds for a digit
/// in PSRAM, which nobody has measured, one of this size takes about 4 ms.
pub const MAX_DIGITS: usize = 8192;
/// Digits that are copied or worked on through the stack at a time.
const CHUNK: usize = 32;

/// The work that one step of a job, a [`Parse`] or a [`ToStr`] may do, in
/// digit operations or bytes. A step goes over it by one piece at most, and
/// [`Budget::used`] says by how much.
#[derive(Clone, Copy, Debug)]
pub struct Budget {
    limit: usize,
    used: usize,
}

impl Budget {
    pub fn new(limit: usize) -> Self {
        Self { limit, used: 0 }
    }

    pub fn spend(&mut self, work: usize) {
        self.used = self.used.saturating_add(work);
    }

    pub fn is_spent(&self) -> bool {
        self.used >= self.limit
    }

    /// All the work so far, also what went beyond the limit.
    pub fn used(&self) -> usize {
        self.used
    }
}

/// Why an operation has no result. Each is a Python exception of MicroPython,
/// with the text that is given here.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum IntError {
    /// `ZeroDivisionError: divide by zero`, of `//`, `%` and `divmod`.
    ZeroDivision,
    /// `ValueError: divide by zero`, of `pow` with a modulus of 0.
    ZeroModulus,
    /// `ValueError: negative shift count`.
    NegativeShift,
    /// `**` with an exponent below 0. Python gets a float, which the caller
    /// makes. It is no exception.
    NegativePower,
    /// `OverflowError: overflow converting long int to machine word`.
    Overflow,
    /// `OverflowError: can't convert negative int to unsigned`.
    NegativeUnsigned,
    /// `OverflowError: value would overflow a %d byte buffer`.
    BytesOverflow(u32),
    /// `OverflowError: can't convert inf to int`.
    InfinityToInt,
    /// `ValueError: can't convert NaN to int`.
    NanToInt,
    /// `ValueError: invalid syntax for integer with base %d`.
    Syntax(u8),
    /// `ValueError: int() arg 2 must be >= 2 and <= 36`.
    Base,
}

/// Why a function did not give its result.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Failure {
    Fault(Fault),
    Error(IntError),
}

impl From<Fault> for Failure {
    fn from(fault: Fault) -> Self {
        Self::Fault(fault)
    }
}

impl From<IntError> for Failure {
    fn from(error: IntError) -> Self {
        Self::Error(error)
    }
}

/// An integer as sign and magnitude, to read digit by digit.
#[derive(Clone, Copy, Debug)]
struct Num {
    neg: bool,
    /// Digits of the magnitude, none for 0.
    len: usize,
    /// The integer, or the buffer that holds the digits.
    value: Value,
    /// The magnitude of a small integer.
    small: u32,
}

impl Num {
    fn of(heap: &Heap<'_>, value: Value) -> Result<Self, Fault> {
        let n = match value.class() {
            Class::Int(n) => n,
            Class::Constant(Constant::False) => 0,
            Class::Constant(Constant::True) => 1,
            Class::Ref(_) if heap.kind(value)? == Kind::BigInt => {
                return Ok(Self {
                    neg: heap.flags(value)? & NEGATIVE != 0,
                    len: heap.payload(value)?.len(),
                    value,
                    small: 0,
                });
            }
            _ => return Err(Fault::Corrupt),
        };
        Ok(Self {
            neg: n < 0,
            len: usize::from(n != 0),
            value: Value::int(n).ok_or(Fault::Corrupt)?,
            small: n.unsigned_abs(),
        })
    }

    /// The first `len` digits of a buffer.
    fn buffer(block: Value, len: usize) -> Self {
        Self {
            neg: false,
            len,
            value: block,
            small: 0,
        }
    }

    /// The digits from `at` on, with zeros behind the last one.
    fn read(&self, heap: &Heap<'_>, at: usize, out: &mut [u32]) -> Result<(), Fault> {
        out.fill(0);
        let count = self.len.saturating_sub(at).min(out.len());
        if count == 0 {
            return Ok(());
        }
        let out = out.get_mut(..count).ok_or(Fault::Corrupt)?;
        if self.value.is_reference() {
            let digits = heap.payload(self.value)?.get(at..at + count);
            out.copy_from_slice(digits.ok_or(Fault::Corrupt)?);
        } else if let Some(first) = out.first_mut() {
            // A small integer has one digit, so `at` is 0.
            *first = self.small;
        }
        Ok(())
    }

    fn digit(&self, heap: &Heap<'_>, at: usize) -> Result<u32, Fault> {
        let mut out = [0];
        self.read(heap, at, &mut out)?;
        let [digit] = out;
        Ok(digit)
    }
}

/// A block for `len` digits, which the caller writes before it reads them.
fn alloc(heap: &mut Heap<'_>, len: usize) -> Result<Value, Fault> {
    heap.alloc_raw_uninit(Kind::BigInt, len)
}

fn write(heap: &mut Heap<'_>, block: Value, at: usize, digits: &[u32]) -> Result<(), Fault> {
    let end = at.checked_add(digits.len()).ok_or(Fault::Corrupt)?;
    heap.raw_mut(block)?
        .get_mut(at..end)
        .ok_or(Fault::Corrupt)?
        .copy_from_slice(digits);
    Ok(())
}

/// Copies the magnitude of `from` to the start of a block.
fn copy(heap: &mut Heap<'_>, from: &Num, to: Value) -> Result<(), Fault> {
    let mut buffer = [0; CHUNK];
    let mut at = 0;
    while at < from.len {
        let count = CHUNK.min(from.len - at);
        let part = buffer.get_mut(..count).ok_or(Fault::Corrupt)?;
        from.read(heap, at, part)?;
        write(heap, to, at, part)?;
        at += count;
    }
    Ok(())
}

/// How many of the first `len` digits of a block are left without the zeros at
/// the top.
fn trimmed(heap: &Heap<'_>, block: Value, len: usize) -> Result<usize, Fault> {
    let digits = heap.payload(block)?.get(..len).ok_or(Fault::Corrupt)?;
    Ok(digits
        .iter()
        .rposition(|&digit| digit != 0)
        .map_or(0, |top| top + 1))
}

/// The small integer of a sign and a magnitude, if there is one.
fn small(magnitude: u32, neg: bool) -> Option<Value> {
    let n = i64::from(magnitude);
    let n = if neg { -n } else { n };
    Value::int(i32::try_from(n).ok()?)
}

/// Turns the first `len` digits of a block into the integer: a small one if it
/// fits, else the block, cut to size. It may run again on its own result.
fn finish(heap: &mut Heap<'_>, block: Value, len: usize, neg: bool) -> Result<Value, Fault> {
    let len = trimmed(heap, block, len)?;
    if len <= 1 {
        let digits = heap.payload(block)?;
        let magnitude = if len == 0 {
            0
        } else {
            *digits.first().ok_or(Fault::Corrupt)?
        };
        if let Some(value) = small(magnitude, neg) {
            return Ok(value);
        }
    }
    heap.set_flags(block, if neg { NEGATIVE } else { 0 })?;
    heap.shrink(block, len)?;
    Ok(block)
}

fn from_parts(heap: &mut Heap<'_>, magnitude: u64, neg: bool) -> Result<Value, Fault> {
    if let Some(value) = u32::try_from(magnitude).ok().and_then(|m| small(m, neg)) {
        return Ok(value);
    }
    let digits = [magnitude as u32, (magnitude >> 32) as u32];
    let block = alloc(heap, 2)?;
    write(heap, block, 0, &digits)?;
    finish(heap, block, 2, neg)
}

pub fn from_u32(heap: &mut Heap<'_>, n: u32) -> Result<Value, Fault> {
    from_parts(heap, u64::from(n), false)
}

pub fn from_i32(heap: &mut Heap<'_>, n: i32) -> Result<Value, Fault> {
    from_i64(heap, i64::from(n))
}

pub fn from_u64(heap: &mut Heap<'_>, n: u64) -> Result<Value, Fault> {
    from_parts(heap, n, false)
}

pub fn from_i64(heap: &mut Heap<'_>, n: i64) -> Result<Value, Fault> {
    from_parts(heap, n.unsigned_abs(), n < 0)
}

/// Sign and magnitude, `None` for a magnitude beyond 64 bits.
fn parts(heap: &Heap<'_>, value: Value) -> Result<Option<(bool, u64)>, Fault> {
    let n = Num::of(heap, value)?;
    if n.len > 2 {
        return Ok(None);
    }
    let mut digits = [0; 2];
    n.read(heap, 0, &mut digits)?;
    let [low, high] = digits;
    Ok(Some((n.neg, u64::from(low) | (u64::from(high) << 32))))
}

/// `None` if the number does not fit, as in the three functions below.
pub fn to_i64(heap: &Heap<'_>, value: Value) -> Result<Option<i64>, Fault> {
    Ok(parts(heap, value)?.and_then(|(neg, magnitude)| {
        if neg {
            0_i64.checked_sub_unsigned(magnitude)
        } else {
            i64::try_from(magnitude).ok()
        }
    }))
}

pub fn to_u64(heap: &Heap<'_>, value: Value) -> Result<Option<u64>, Fault> {
    Ok(parts(heap, value)?.and_then(|(neg, magnitude)| (!neg).then_some(magnitude)))
}

pub fn to_i32(heap: &Heap<'_>, value: Value) -> Result<Option<i32>, Fault> {
    Ok(to_i64(heap, value)?.and_then(|n| i32::try_from(n).ok()))
}

/// The number of an `int` as a machine word of the badge, which an index or a
/// count has to fit, as `mpz_as_int_checked`: `None` beyond 32 bits, and also
/// for -2^31, which MicroPython refuses.
pub fn to_word(heap: &Heap<'_>, value: Value) -> Result<Option<i32>, Fault> {
    Ok(to_i32(heap, value)?.filter(|&n| n != i32::MIN))
}

pub fn to_u32(heap: &Heap<'_>, value: Value) -> Result<Option<u32>, Fault> {
    Ok(to_u64(heap, value)?.and_then(|n| u32::try_from(n).ok()))
}

/// The low 64 bits of the two's complement of an `int`, of any size.
pub fn low_u64(heap: &Heap<'_>, value: Value) -> Result<u64, Fault> {
    let n = Num::of(heap, value)?;
    let mut low = 0;
    for at in 0..n.len.min(2) {
        low |= u64::from(n.digit(heap, at)?) << (32 * at);
    }
    Ok(if n.neg { low.wrapping_neg() } else { low })
}

/// The low 8 bits of the two's complement of an `int`, of any size.
pub fn low_byte(heap: &Heap<'_>, value: Value) -> Result<u8, Fault> {
    let n = Num::of(heap, value)?;
    let low = match n.len {
        0 => 0,
        _ => n.digit(heap, 0)?,
    };
    let low = if n.neg { low.wrapping_neg() } else { low };
    let [byte, ..] = low.to_le_bytes();
    Ok(byte)
}

/// Whether a value is an `int` of either form. `bool` is not.
pub fn is_int(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(match value.class() {
        Class::Int(_) => true,
        Class::Ref(_) => heap.kind(value)? == Kind::BigInt,
        _ => false,
    })
}

fn compare_magnitudes(heap: &Heap<'_>, a: &Num, b: &Num) -> Result<Ordering, Fault> {
    if a.len != b.len {
        return Ok(a.len.cmp(&b.len));
    }
    let (mut x, mut y) = ([0; CHUNK], [0; CHUNK]);
    let mut end = a.len;
    while end > 0 {
        let at = end.saturating_sub(CHUNK);
        a.read(heap, at, &mut x)?;
        b.read(heap, at, &mut y)?;
        for (x, y) in x.iter().zip(&y).rev() {
            if x != y {
                return Ok(x.cmp(y));
            }
        }
        end = at;
    }
    Ok(Ordering::Equal)
}

pub fn compare(heap: &Heap<'_>, a: Value, b: Value) -> Result<Ordering, Fault> {
    let (a, b) = (Num::of(heap, a)?, Num::of(heap, b)?);
    Ok(match (a.neg, b.neg) {
        (false, true) => Ordering::Greater,
        (true, false) => Ordering::Less,
        (false, false) => compare_magnitudes(heap, &a, &b)?,
        (true, true) => compare_magnitudes(heap, &a, &b)?.reverse(),
    })
}

pub fn eq(heap: &Heap<'_>, a: Value, b: Value) -> Result<bool, Fault> {
    Ok(compare(heap, a, b)? == Ordering::Equal)
}

/// Whether the number is not 0.
pub fn truth(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(Num::of(heap, value)?.len != 0)
}

fn magnitude_bits(heap: &Heap<'_>, n: &Num) -> Result<u32, Fault> {
    let Some(top) = n.len.checked_sub(1) else {
        return Ok(0);
    };
    // An arena has at most 2^21 words, so this cannot overflow.
    Ok(top as u32 * 32 + (32 - n.digit(heap, top)?.leading_zeros()))
}

/// The bits of the magnitude, as `int.bit_length` of CPython.
pub fn bit_length(heap: &Heap<'_>, value: Value) -> Result<u32, Fault> {
    let n = Num::of(heap, value)?;
    magnitude_bits(heap, &n)
}

/// The Python hash: the number itself if it is small, else its lowest 31 bits
/// in two's complement, as MicroPython.
pub fn hash(heap: &Heap<'_>, value: Value) -> Result<i32, Fault> {
    let n = Num::of(heap, value)?;
    let low = n.digit(heap, 0)?;
    let low = if n.neg { low.wrapping_neg() } else { low };
    Ok((low << 1).cast_signed() >> 1)
}

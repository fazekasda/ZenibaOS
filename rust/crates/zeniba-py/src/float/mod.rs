//! The `float` of MicroPython's 32-bit build (`py/objfloat.c`).
//!
//! A float is a block of kind `Float` with the bits of one `f32`. The
//! operators work on `f32`, so the caller converts the operands first with
//! [`operand`]. An `int` on either side of a float becomes a float, also in a
//! comparison.
//!
//! # Simple and stepped
//!
//! All functions here are simple. Their time does not depend on the size of
//! data, except two, and the caller charges the fuel for those:
//!
//! | Function | Cost |
//! | --- | --- |
//! | [`operand`] of a large integer | linear in its digits |
//! | [`parse`] | linear in the text, one short pass |
//! | all others | constant |

// The arithmetic follows `objfloat.c`, the rounding `mp_builtin_round`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objfloat.c, MIT.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/modbuiltins.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

mod parse;
#[cfg(test)]
mod tests;

pub use parse::parse;

use core::cmp::Ordering;

use crate::heap::{Heap, Kind};
use crate::int;
use crate::{Class, Constant, Fault, Value};

/// Why an operation has no result. Each is a Python exception of MicroPython,
/// with the text that is given here.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FloatError {
    /// `ZeroDivisionError: divide by zero`, also of 0 to a negative power.
    ZeroDivision,
    /// A negative number to a power with a fraction. MicroPython returns a
    /// `complex`, which does not exist here yet:
    /// `ValueError: complex values not supported`.
    Complex,
    /// `ValueError: invalid syntax for number`.
    Syntax,
}

/// A new float.
pub fn new(heap: &mut Heap<'_>, x: f32) -> Result<Value, Fault> {
    let block = heap.alloc_raw_uninit(Kind::Float, 1)?;
    *heap.raw_mut(block)?.first_mut().ok_or(Fault::Corrupt)? = x.to_bits();
    Ok(block)
}

/// Whether a value is a `float`.
pub fn is_float(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && heap.kind(value)? == Kind::Float)
}

/// The number in a float block.
pub fn get(heap: &Heap<'_>, value: Value) -> Result<f32, Fault> {
    if heap.kind(value)? != Kind::Float {
        return Err(Fault::Corrupt);
    }
    let bits = heap.payload(value)?.first().ok_or(Fault::Corrupt)?;
    Ok(f32::from_bits(*bits))
}

/// A number as an operand of a float operation, as `mp_obj_get_float_maybe`:
/// a `float`, an `int` of any size or a `bool`. `None` for any other value.
pub fn operand(heap: &Heap<'_>, value: Value) -> Result<Option<f32>, Fault> {
    Ok(match value.class() {
        Class::Int(n) => Some(n as f32),
        Class::Constant(Constant::False) => Some(0.0),
        Class::Constant(Constant::True) => Some(1.0),
        Class::Ref(_) => match heap.kind(value)? {
            Kind::Float => Some(get(heap, value)?),
            Kind::BigInt => Some(int::to_f32(heap, value)?),
            _ => None,
        },
        _ => None,
    })
}

pub fn add(x: f32, y: f32) -> f32 {
    x + y
}

pub fn sub(x: f32, y: f32) -> f32 {
    x - y
}

pub fn mul(x: f32, y: f32) -> f32 {
    x * y
}

/// `x / y`. Two integers are divided as floats too, after the caller has
/// converted both.
pub fn true_div(x: f32, y: f32) -> Result<f32, FloatError> {
    nonzero(y)?;
    Ok(x / y)
}

pub fn floor_div(x: f32, y: f32) -> Result<f32, FloatError> {
    Ok(divmod(x, y)?.0)
}

/// `x % y`, which has the sign of `y`.
pub fn modulo(x: f32, y: f32) -> Result<f32, FloatError> {
    nonzero(y)?;
    // `%` of `f32` is `fmod`.
    let rest = x % y;
    Ok(if rest == 0.0 {
        0.0_f32.copysign(y)
    } else if (rest < 0.0) != (y < 0.0) {
        rest + y
    } else {
        rest
    })
}

/// `divmod(x, y)`: the floor of the quotient and the rest, as
/// `mp_obj_float_divmod` computes them.
pub fn divmod(x: f32, y: f32) -> Result<(f32, f32), FloatError> {
    nonzero(y)?;
    let mut rest = x % y;
    let mut quotient = (x - rest) / y;
    if rest == 0.0 {
        rest = 0.0_f32.copysign(y);
    } else if (rest < 0.0) != (y < 0.0) {
        rest += y;
        quotient -= 1.0;
    }
    let floor = if quotient == 0.0 {
        0.0_f32.copysign(x / y)
    } else {
        let floor = libm::floorf(quotient);
        if quotient - floor > 0.5 {
            floor + 1.0
        } else {
            floor
        }
    };
    Ok((floor, rest))
}

/// `x ** y`, also for `int ** negative int`, after the caller has converted
/// both.
pub fn pow(x: f32, y: f32) -> Result<f32, FloatError> {
    if x == 0.0 && y < 0.0 && !y.is_infinite() {
        return Err(FloatError::ZeroDivision);
    }
    if x < 0.0 && y != libm::floorf(y) && !y.is_nan() {
        return Err(FloatError::Complex);
    }
    Ok(libm::powf(x, y))
}

pub fn neg(x: f32) -> f32 {
    -x
}

pub fn abs(x: f32) -> f32 {
    x.abs()
}

/// Whether the number is not 0. A NaN is true.
pub fn truth(x: f32) -> bool {
    x != 0.0
}

/// The order of two numbers, `None` when one is a NaN, which makes `<`, `<=`,
/// `>`, `>=` and `==` false.
pub fn compare(x: f32, y: f32) -> Option<Ordering> {
    x.partial_cmp(&y)
}

pub fn eq(x: f32, y: f32) -> bool {
    x == y
}

/// The Python hash. Numbers that are equal have equal hashes, so a float
/// without a fraction hashes as the `int` of the same value does, at every
/// size. A float with a fraction hashes as its integer part. Infinity is -1,
/// minus infinity and NaN are 0, as on the badge's MicroPython.
pub fn hash(x: f32) -> i32 {
    // Below 2^31, and for the values that are not finite, this is the
    // saturating cast that the C build compiles to.
    let low = if x.is_finite() && x.abs() >= 2_147_483_648.0 {
        let bits = x.to_bits();
        // The exponent is at least 31, so the value is the mantissa shifted
        // to the left. From a shift of 32 on, its low 32 bits are 0.
        let shift = ((bits >> 23) & 0xff).saturating_sub(127 + 23);
        let magnitude = ((bits & 0x007f_ffff) | 0x0080_0000)
            .checked_shl(shift)
            .unwrap_or(0);
        if x < 0.0 {
            magnitude.wrapping_neg()
        } else {
            magnitude
        }
    } else {
        (x as i32).cast_unsigned()
    };
    // The 31 bits of a small integer.
    (low << 1).cast_signed() >> 1
}

fn nonzero(y: f32) -> Result<(), FloatError> {
    if y == 0.0 {
        Err(FloatError::ZeroDivision)
    } else {
        Ok(())
    }
}

/// `round(x)`, ties to even. A new `int`.
pub fn round(heap: &mut Heap<'_>, x: f32) -> Result<Value, int::Failure> {
    int::from_f32(heap, libm::rintf(x))
}

/// `round(x, digits)` of a float, which stays a float. It scales, rounds and
/// scales back in `f32` as `mp_builtin_round` does, so its result is that of
/// MicroPython and not always the nearest one.
pub fn round_to(x: f32, digits: i32) -> f32 {
    let scale = libm::powf(10.0, digits as f32);
    libm::rintf(x * scale) / scale
}

/// `math.floor`. A new `int`.
pub fn floor(heap: &mut Heap<'_>, x: f32) -> Result<Value, int::Failure> {
    int::from_f32(heap, libm::floorf(x))
}

/// `math.ceil`. A new `int`.
pub fn ceil(heap: &mut Heap<'_>, x: f32) -> Result<Value, int::Failure> {
    int::from_f32(heap, libm::ceilf(x))
}

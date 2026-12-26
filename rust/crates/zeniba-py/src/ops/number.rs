//! The operators of numbers: `int` of both forms, `bool` and `float`, as
//! `mp_binary_op` of `py/runtime.c`, `py/objint_mpz.c` and `py/objfloat.c`
//! do them.
//!
//! An operation that [`int`] does with a [`Job`] gets one piece of it here. A
//! job that is not done after that is the caller's: it runs in a frame.

// The order of the cases follows these files.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objint_mpz.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objfloat.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::{BinaryOp, Reply, UnaryOp, as_number};
use crate::float::{self, FloatError};
use crate::heap::Kind;
use crate::int::{self, Budget, Failure, IntError, Job, MAX_DIGITS, Output, Start};
use crate::object;
use crate::{Context, Error, Fault, Value};

/// The digit operations of one step of a job. At an estimated 0.5
/// microseconds each, which nobody has measured, a step takes about 2 ms.
pub(crate) const JOB_BUDGET: usize = 4096;

/// What a value is to an operator.
#[derive(Clone, Copy)]
enum Operand {
    Small(i32),
    Big,
    Float,
    Other,
}

fn operand(cx: &Context<'_, '_>, value: Value) -> Result<Operand, Fault> {
    if let Some(n) = value.as_int() {
        return Ok(Operand::Small(n));
    }
    if value.is_reference() {
        match cx.heap.kind(value)? {
            Kind::BigInt => return Ok(Operand::Big),
            Kind::Float => return Ok(Operand::Float),
            _ => {}
        }
    }
    Ok(Operand::Other)
}

/// The digits of a number, which the work on it is in proportion to.
pub(crate) fn size(cx: &Context<'_, '_>, value: Value) -> Result<usize, Fault> {
    Ok(match operand(cx, value)? {
        Operand::Big => cx.heap.payload(value)?.len(),
        _ => 1,
    })
}

/// Refuses an integer of more than [`MAX_DIGITS`], else gives it back.
pub(crate) fn bounded(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    match size(cx, value)? > MAX_DIGITS {
        true => Err(cx.raise(Error::IntTooLarge)),
        false => Ok(value),
    }
}

/// The exception of a failed function of [`int`].
pub(crate) fn int_fault(cx: &mut Context<'_, '_>, failure: Failure) -> Fault {
    let error = match failure {
        Failure::Fault(fault) => return fault,
        Failure::Error(error) => error,
    };
    cx.raise(match error {
        IntError::ZeroDivision => Error::ZeroDivision,
        IntError::ZeroModulus => Error::ZeroModulus,
        IntError::NegativeShift => Error::NegativeShift,
        // A negative power is a float, which is made before `int` is asked.
        IntError::NegativePower => return Fault::Corrupt,
        IntError::Overflow => Error::IntOverflow,
        IntError::NegativeUnsigned => Error::NegativeUnsigned,
        IntError::BytesOverflow(n) => Error::BytesOverflow(n),
        IntError::InfinityToInt => Error::InfinityToInt,
        IntError::NanToInt => Error::NanToInt,
        IntError::Syntax(base) => Error::IntSyntax(u32::from(base)),
        IntError::Base => Error::IntBase,
    })
}

pub(crate) fn float_fault(cx: &mut Context<'_, '_>, error: FloatError) -> Fault {
    cx.raise(match error {
        FloatError::ZeroDivision => Error::ZeroDivision,
        FloatError::Complex => Error::Complex,
        FloatError::Syntax => Error::FloatSyntax,
    })
}

/// The float of a number, which is paid for.
fn to_float(cx: &mut Context<'_, '_>, value: Value) -> Result<f32, Fault> {
    let size = size(cx, value)?;
    cx.charge(size);
    float::operand(cx.heap, value)?.ok_or(Fault::Corrupt)
}

fn new_float(cx: &mut Context<'_, '_>, x: f32) -> Result<Reply, Fault> {
    Ok(Reply::Value(float::new(cx.heap, x)?))
}

/// The value of the result of a job: a number, or the tuple of `divmod`.
pub(crate) fn job_value(cx: &mut Context<'_, '_>, output: Output) -> Result<Value, Fault> {
    match output {
        Output::One(value) => bounded(cx, value),
        Output::Two(quotient, rest) => {
            let quotient = bounded(cx, quotient)?;
            let rest = bounded(cx, rest)?;
            pair(cx, quotient, rest)
        }
    }
}

fn pair(cx: &mut Context<'_, '_>, first: Value, second: Value) -> Result<Value, Fault> {
    let tuple = cx.heap.alloc_filling(Kind::Tuple, 2)?;
    cx.heap.fill(tuple, &[first, second])?;
    Ok(tuple)
}

/// Does the first piece of a job. What is left of it goes to a frame.
fn begin(cx: &mut Context<'_, '_>, started: Result<Start, Failure>) -> Result<Reply, Fault> {
    let mut job: Job = match started {
        Ok(Start::Done(output)) => return Ok(Reply::Value(job_value(cx, output)?)),
        Ok(Start::Job(job)) => job,
        Err(failure) => return Err(int_fault(cx, failure)),
    };
    let mut budget = Budget::new(JOB_BUDGET);
    let done = job.step(cx.heap, &mut budget)?;
    cx.charge(budget.used());
    Ok(match done {
        Some(output) => Reply::Value(job_value(cx, output)?),
        None => Reply::Long(job),
    })
}

/// A unary operator of an `int`.
pub(super) fn int_unary(
    cx: &mut Context<'_, '_>,
    op: UnaryOp,
    value: Value,
) -> Result<Reply, Fault> {
    if matches!(op, UnaryOp::Not | UnaryOp::Len) {
        return Ok(Reply::Unsupported);
    }
    if op == UnaryOp::Bool {
        // A block is never 0.
        return Ok(Reply::Value(Value::bool(value.as_int() != Some(0))));
    }
    if op == UnaryOp::Positive {
        return Ok(Reply::Value(value));
    }
    let value = bounded(cx, value)?;
    let size = size(cx, value)?;
    cx.charge(size.saturating_mul(2));
    let result = match op {
        UnaryOp::Negative => int::neg(cx.heap, value)?,
        UnaryOp::Invert => int::invert(cx.heap, value)?,
        _ => int::abs(cx.heap, value)?,
    };
    Ok(Reply::Value(bounded(cx, result)?))
}

pub(super) fn float_unary(
    cx: &mut Context<'_, '_>,
    op: UnaryOp,
    value: Value,
) -> Result<Reply, Fault> {
    let x = float::get(cx.heap, value)?;
    match op {
        UnaryOp::Bool => Ok(Reply::Value(Value::bool(float::truth(x)))),
        UnaryOp::Positive => Ok(Reply::Value(value)),
        UnaryOp::Negative => new_float(cx, float::neg(x)),
        UnaryOp::Abs if x.is_sign_negative() => new_float(cx, float::abs(x)),
        UnaryOp::Abs => Ok(Reply::Value(value)),
        UnaryOp::Invert | UnaryOp::Not | UnaryOp::Len => Ok(Reply::Unsupported),
    }
}

/// A binary operator with a number on the left.
pub(super) fn binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    let plain = op.plain();
    // `ops::binary` has done this for a small integer on the left only.
    let right = as_number(right);
    match (operand(cx, left)?, operand(cx, right)?) {
        // An `int` and a `float` contain nothing.
        _ if op == BinaryOp::In => Ok(Reply::Unsupported),
        (Operand::Float, Operand::Small(_) | Operand::Big | Operand::Float)
        | (Operand::Small(_) | Operand::Big, Operand::Float) => {
            float_binary(cx, plain, left, right)
        }
        (Operand::Small(x), Operand::Small(y)) => match super::int::binary(cx, op, x, y)? {
            Some(reply) => Ok(reply),
            None => large(cx, plain, left, right),
        },
        (Operand::Small(_) | Operand::Big, Operand::Small(_) | Operand::Big) => {
            large(cx, plain, left, right)
        }
        (Operand::Small(_) | Operand::Big, Operand::Other) if plain == BinaryOp::Multiply => {
            repeat(cx, right, left)
        }
        _ => Ok(Reply::Unsupported),
    }
}

/// A count times a sequence is the sequence times the count.
fn repeat(cx: &mut Context<'_, '_>, sequence: Value, count: Value) -> Result<Reply, Fault> {
    let kind = super::type_of(cx, sequence)?;
    let repeats = [
        object::STR_TYPE,
        object::BYTES_TYPE,
        object::TUPLE_TYPE,
        object::LIST_TYPE,
    ];
    match kind.binary {
        Some(slot) if repeats.contains(&kind.object) => {
            slot(cx, BinaryOp::Multiply, sequence, count)
        }
        _ => Ok(Reply::Unsupported),
    }
}

fn float_binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    let (x, y) = (to_float(cx, left)?, to_float(cx, right)?);
    let compared = match op {
        BinaryOp::Less => Some(x < y),
        BinaryOp::More => Some(x > y),
        BinaryOp::LessEqual => Some(x <= y),
        BinaryOp::MoreEqual => Some(x >= y),
        _ => None,
    };
    if let Some(truth) = compared {
        return Ok(Reply::Value(Value::bool(truth)));
    }
    let result = match op {
        BinaryOp::Add => Ok(float::add(x, y)),
        BinaryOp::Subtract => Ok(float::sub(x, y)),
        BinaryOp::Multiply => Ok(float::mul(x, y)),
        BinaryOp::TrueDivide => float::true_div(x, y),
        BinaryOp::FloorDivide => float::floor_div(x, y),
        BinaryOp::Modulo => float::modulo(x, y),
        BinaryOp::Power => float::pow(x, y),
        _ => return Ok(Reply::Unsupported),
    };
    match result {
        Ok(result) => new_float(cx, result),
        Err(error) => Err(float_fault(cx, error)),
    }
}

/// An operator on two integers that the small way does not do.
fn large(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    let (left, right) = (bounded(cx, left)?, bounded(cx, right)?);
    let (n, m) = (size(cx, left)?, size(cx, right)?);
    let compared = match op {
        BinaryOp::Less => Some(int::compare(cx.heap, left, right)?.is_lt()),
        BinaryOp::More => Some(int::compare(cx.heap, left, right)?.is_gt()),
        BinaryOp::LessEqual => Some(int::compare(cx.heap, left, right)?.is_le()),
        BinaryOp::MoreEqual => Some(int::compare(cx.heap, left, right)?.is_ge()),
        _ => None,
    };
    // Operands and a result that is about as large.
    cx.charge(n.saturating_add(m).saturating_mul(2));
    if let Some(truth) = compared {
        return Ok(Reply::Value(Value::bool(truth)));
    }
    let result = match op {
        BinaryOp::Or => int::or(cx.heap, left, right)?,
        BinaryOp::Xor => int::xor(cx.heap, left, right)?,
        BinaryOp::And => int::and(cx.heap, left, right)?,
        BinaryOp::Add => int::add(cx.heap, left, right)?,
        BinaryOp::Subtract => int::sub(cx.heap, left, right)?,
        BinaryOp::Lshift | BinaryOp::Rshift => shift(cx, op, left, right)?,
        BinaryOp::TrueDivide => {
            if !int::truth(cx.heap, right)? {
                return Err(cx.raise(Error::ZeroDivision));
            }
            let (x, y) = (to_float(cx, left)?, to_float(cx, right)?);
            return new_float(cx, x / y);
        }
        BinaryOp::Multiply => {
            // The product has `n + m` digits or one less.
            if int::truth(cx.heap, left)? && int::truth(cx.heap, right)? && n + m > MAX_DIGITS + 1 {
                return Err(cx.raise(Error::IntTooLarge));
            }
            let started = int::mul(cx.heap, left, right);
            return begin(cx, started);
        }
        BinaryOp::FloorDivide => {
            let started = int::floor_div(cx.heap, left, right);
            return begin(cx, started);
        }
        BinaryOp::Modulo => {
            let started = int::modulo(cx.heap, left, right);
            return begin(cx, started);
        }
        BinaryOp::Power => return power(cx, left, right),
        _ => return Ok(Reply::Unsupported),
    };
    let size = size(cx, result)?;
    cx.charge(size);
    Ok(Reply::Value(bounded(cx, result)?))
}

fn shift(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Value, Fault> {
    let result = match op {
        BinaryOp::Lshift => {
            // Refused before the block of the result is made. A count beyond
            // a machine word is `shl`'s `OverflowError`.
            let count = int::to_i32(cx.heap, right)?.and_then(|n| u64::try_from(n).ok());
            let bits = u64::from(int::bit_length(cx.heap, left)?);
            if bits != 0 && count.is_some_and(|count| bits + count > MAX_BITS) {
                return Err(cx.raise(Error::IntTooLarge));
            }
            int::shl(cx.heap, left, right)
        }
        _ => int::shr(cx.heap, left, right),
    };
    result.map_err(|failure| int_fault(cx, failure))
}

/// The bits of [`MAX_DIGITS`].
const MAX_BITS: u64 = MAX_DIGITS as u64 * 32;

/// `left ** right` of two integers.
fn power(cx: &mut Context<'_, '_>, left: Value, right: Value) -> Result<Reply, Fault> {
    if int::compare(cx.heap, right, Value::FALSE)?.is_lt() {
        let (x, y) = (to_float(cx, left)?, to_float(cx, right)?);
        return match float::pow(x, y) {
            Ok(result) => new_float(cx, result),
            Err(error) => Err(float_fault(cx, error)),
        };
    }
    let bits = u64::from(int::bit_length(cx.heap, left)?);
    if bits > 1 {
        // The result has more than `(bits - 1) * right` bits, and at most
        // twice as many, which the check of the result sees.
        let least = int::to_u64(cx.heap, right)?.and_then(|e| e.checked_mul(bits - 1));
        if least.is_none_or(|least| least >= MAX_BITS) {
            return Err(cx.raise(Error::IntTooLarge));
        }
    }
    let started = int::pow(cx.heap, left, right);
    begin(cx, started)
}

/// `divmod(left, right)`, `None` for values that have none.
pub(super) fn divmod(
    cx: &mut Context<'_, '_>,
    left: Value,
    right: Value,
) -> Result<Option<Reply>, Fault> {
    Ok(match (operand(cx, left)?, operand(cx, right)?) {
        (Operand::Other, _) | (_, Operand::Other) => None,
        (Operand::Float, _) | (_, Operand::Float) => {
            let (x, y) = (to_float(cx, left)?, to_float(cx, right)?);
            let (quotient, rest) = match float::divmod(x, y) {
                Ok(both) => both,
                Err(error) => return Err(float_fault(cx, error)),
            };
            let quotient = float::new(cx.heap, quotient)?;
            let rest = float::new(cx.heap, rest)?;
            Some(Reply::Value(pair(cx, quotient, rest)?))
        }
        _ => {
            let (left, right) = (bounded(cx, left)?, bounded(cx, right)?);
            let size = size(cx, left)?.saturating_add(size(cx, right)?);
            cx.charge(size.saturating_mul(2));
            let started = int::divmod(cx.heap, left, right);
            Some(begin(cx, started)?)
        }
    })
}

/// `pow(base, exponent, modulus)`, which takes integers only, and no `bool`.
pub(super) fn pow_mod(
    cx: &mut Context<'_, '_>,
    base: Value,
    exponent: Value,
    modulus: Value,
) -> Result<Reply, Fault> {
    for value in [base, exponent, modulus] {
        if !int::is_int(cx.heap, value)? {
            return Err(cx.raise(Error::PowIntegers));
        }
        bounded(cx, value)?;
    }
    let size = size(cx, base)?.saturating_add(size(cx, modulus)?);
    cx.charge(size.saturating_mul(2));
    let started = int::pow_mod(cx.heap, base, exponent, modulus);
    begin(cx, started)
}

/// Refuses an integer that is too large to say how often a sequence is
/// repeated. A small one and one that fits a machine word pass.
pub(super) fn check_count(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    if matches!(operand(cx, value)?, Operand::Big) && int::to_word(cx.heap, value)?.is_none() {
        return Err(cx.raise(Error::IntOverflow));
    }
    Ok(())
}

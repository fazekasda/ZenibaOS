//! Arithmetic on small integers, with MicroPython's results
//! (`py/runtime.c`, `py/smallint.c`). A result that does not fit goes to the
//! large integers.

use super::{BinaryOp, Reply, not_yet};
use crate::{Context, Error, Fault, Later, Value};

/// The result of an operator on two small integers.
pub(super) fn binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    x: i32,
    y: i32,
) -> Result<Reply, Fault> {
    let (a, b) = (i64::from(x), i64::from(y));
    let result = match op.plain() {
        BinaryOp::Less => return Ok(Reply::Value(Value::bool(x < y))),
        BinaryOp::More => return Ok(Reply::Value(Value::bool(x > y))),
        BinaryOp::LessEqual => return Ok(Reply::Value(Value::bool(x <= y))),
        BinaryOp::MoreEqual => return Ok(Reply::Value(Value::bool(x >= y))),
        BinaryOp::Or => a | b,
        BinaryOp::Xor => a ^ b,
        BinaryOp::And => a & b,
        BinaryOp::Add => a + b,
        BinaryOp::Subtract => a - b,
        BinaryOp::Multiply => a * b,
        BinaryOp::Lshift | BinaryOp::Rshift if y < 0 => {
            return Err(cx.raise(Error::NegativeShift));
        }
        BinaryOp::Lshift if x == 0 => 0,
        BinaryOp::Lshift if y >= 32 => return big(cx),
        BinaryOp::Lshift => a << y,
        BinaryOp::Rshift => a >> y.min(63),
        BinaryOp::FloorDivide | BinaryOp::Modulo | BinaryOp::TrueDivide if y == 0 => {
            return Err(cx.raise(Error::ZeroDivision));
        }
        // Towards minus infinity, and the remainder has the sign of `y`.
        BinaryOp::FloorDivide => a / b - i64::from(a % b != 0 && (a < 0) != (b < 0)),
        BinaryOp::Modulo => (a % b + b) % b,
        // The result is a float.
        BinaryOp::TrueDivide => return not_yet(cx, Later::Rs12),
        BinaryOp::Power if y < 0 => return not_yet(cx, Later::Rs12),
        BinaryOp::Power => match power(a, y) {
            Some(result) => result,
            None => return big(cx),
        },
        _ => return Ok(Reply::Unsupported),
    };
    match i32::try_from(result).ok().and_then(Value::int) {
        Some(value) => Ok(Reply::Value(value)),
        None => big(cx),
    }
}

/// Where RS12 takes over: a result that needs a large integer.
fn big(cx: &mut Context<'_, '_>) -> Result<Reply, Fault> {
    not_yet(cx, Later::Rs12)
}

/// `base` to the power of `exponent`, or `None` if it does not fit 64 bits.
/// The loop runs once for each bit of the exponent.
fn power(mut base: i64, mut exponent: i32) -> Option<i64> {
    let mut result: i64 = 1;
    while exponent > 0 {
        if exponent & 1 != 0 {
            result = result.checked_mul(base)?;
        }
        exponent >>= 1;
        if exponent > 0 {
            base = base.checked_mul(base)?;
        }
    }
    Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn powers_up_to_the_edge_of_64_bits() {
        assert_eq!(power(3, 0), Some(1));
        assert_eq!(power(2, 10), Some(1024));
        assert_eq!(power(-2, 3), Some(-8));
        assert_eq!(power(2, 62), Some(1 << 62));
        assert_eq!(power(2, 63), None);
        assert_eq!(power(-1, Value::INT_MAX), Some(-1));
    }
}

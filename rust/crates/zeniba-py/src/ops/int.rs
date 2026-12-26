//! Arithmetic on two small integers, with MicroPython's results
//! (`py/runtime.c`, `py/smallint.c`). The fast way: no block and no frame for
//! a result that fits. The rest goes to [`super::number`].

use super::{BinaryOp, Reply};
use crate::{Context, Error, Fault, Value, int};

/// The result of an operator on two small integers, or `None` where the
/// operands have to be taken as numbers of any size or as floats.
pub(super) fn binary(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    x: i32,
    y: i32,
) -> Result<Option<Reply>, Fault> {
    let (a, b) = (i64::from(x), i64::from(y));
    let value = |value| Ok(Some(Reply::Value(value)));
    let result = match op.plain() {
        BinaryOp::Less => return value(Value::bool(x < y)),
        BinaryOp::More => return value(Value::bool(x > y)),
        BinaryOp::LessEqual => return value(Value::bool(x <= y)),
        BinaryOp::MoreEqual => return value(Value::bool(x >= y)),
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
        BinaryOp::Lshift if y >= 32 => return Ok(None),
        BinaryOp::Lshift => a << y,
        BinaryOp::Rshift => a >> y.min(63),
        BinaryOp::FloorDivide | BinaryOp::Modulo if y == 0 => {
            return Err(cx.raise(Error::ZeroDivision));
        }
        // Towards minus infinity, and the remainder has the sign of `y`.
        BinaryOp::FloorDivide => a / b - i64::from(a % b != 0 && (a < 0) != (b < 0)),
        BinaryOp::Modulo => (a % b + b) % b,
        BinaryOp::Power if y >= 0 => match power(a, y) {
            Some(result) => result,
            None => return Ok(None),
        },
        // `/` and a negative power give a float.
        BinaryOp::TrueDivide | BinaryOp::Power => return Ok(None),
        _ => return Ok(Some(Reply::Unsupported)),
    };
    match i32::try_from(result).ok().and_then(Value::int) {
        Some(small) => value(small),
        None => value(int::from_i64(cx.heap, result)?),
    }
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

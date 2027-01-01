//! The constants of an image that are numbers.

use super::{LoadError, Stop};
use crate::heap::Heap;
use crate::{Fault, Value, float};

/// The longest text of an integer that is read in one piece here. A longer one
/// is read by `int`, in steps.
const MAX_INTEGER_TEXT: usize = 32;

/// An integer constant, written in decimal. `None` for one that `int` reads:
/// a long text, which it also checks, or a number beyond the small ones.
pub(super) fn small_integer(text: &[u8]) -> Result<Option<Value>, Stop> {
    if text.len() > MAX_INTEGER_TEXT {
        return Ok(None);
    }
    let (negative, digits) = match text.split_first() {
        Some((b'-', digits)) => (true, digits),
        _ => (false, text),
    };
    if digits.is_empty() || !digits.iter().all(u8::is_ascii_digit) {
        return Err(LoadError::BadConstant.into());
    }
    let small = digits.iter().try_fold(0_i32, |number, &digit| {
        let digit = i32::from(digit - b'0');
        let number = number.checked_mul(10)?;
        // Negative numbers reach one further than positive ones.
        if negative {
            number.checked_sub(digit)
        } else {
            number.checked_add(digit)
        }
    });
    Ok(small.and_then(Value::int))
}

/// The longest text of a float. `mpy-cross` and our compiler write the `repr`
/// of the number, of 25 bytes at most.
const MAX_FLOAT_TEXT: usize = 64;

/// A float constant, written as text. It is read in one piece, in one pass over
/// the text.
pub(super) fn float(
    heap: &mut Heap<'_>,
    image: Value,
    start: usize,
    end: usize,
) -> Result<Value, Stop> {
    let text = heap.bytes(image)?.get(start..end).ok_or(Fault::Corrupt)?;
    if text.len() > MAX_FLOAT_TEXT {
        return Err(LoadError::BadConstant.into());
    }
    // Paid for also when the text is damaged.
    heap.note_read(text.len().div_ceil(4));
    let number = float::parse(text).map_err(|_| LoadError::BadConstant)?;
    Ok(float::new(heap, number)?)
}

/// A complex constant, written as text. There is no `complex` yet.
pub(super) fn complex() -> Result<Value, Stop> {
    Err(LoadError::Complex.into())
}

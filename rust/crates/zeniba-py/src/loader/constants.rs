//! The constants of an image that are numbers.

use super::{LoadError, Stop};
use crate::Value;

/// An integer constant, written in decimal.
pub(super) fn integer(text: &[u8]) -> Result<Value, Stop> {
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
    match small.and_then(Value::int) {
        Some(value) => Ok(value),
        None => long_integer(),
    }
}

/// An integer that does not fit a small one. RS12 makes these, from the digits
/// that [`integer`] has checked.
fn long_integer() -> Result<Value, Stop> {
    Err(LoadError::LongInteger.into())
}

/// A float constant, written as text. RS12 makes these.
pub(super) fn float() -> Result<Value, Stop> {
    Err(LoadError::Float.into())
}

/// A complex constant, written as text. RS12 makes these, if at all.
pub(super) fn complex() -> Result<Value, Stop> {
    Err(LoadError::Complex.into())
}

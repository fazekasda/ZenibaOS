//! Text to float, with what MicroPython takes (`py/parsenum.c`).

// The grammar follows `mp_parse_num_float` and `mp_parse_float_internal`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/parsenum.c, MIT.
// Copyright (c) 2013-2017 Damien P. George

use core::fmt::Write;

use super::FloatError;

/// Significant digits that are kept. A decimal number halfway between two
/// floats has at most 113, so with these and a mark for the rest the nearest
/// float is still known.
const KEPT: usize = 128;
/// The kept digits, the mark, and `e` with an exponent.
const BUFFER: usize = KEPT + 1 + 12;
/// Larger exponents change nothing: a text is at most 8 MB long.
const MAX_EXPONENT: i32 = 100_000_000;

/// The float of a text: what `float()` takes of a `str` or `bytes`, and a
/// float literal or constant. The result is the nearest float, ties to even,
/// with infinity beyond the largest.
///
/// White space around the number and a sign are taken. So are `inf`,
/// `infinity` and `nan` in any case. The quirks of MicroPython stay: an
/// underscore may stand anywhere in the digits, `.` alone is 0, and so is an
/// exponent without digits before it.
pub fn parse(text: &[u8]) -> Result<f32, FloatError> {
    let text = trim_start(text);
    let (negative, body) = match text.split_first() {
        Some((b'+', rest)) => (false, rest),
        Some((b'-', rest)) => (true, rest),
        _ => (false, text),
    };
    let (magnitude, rest) = if let Some(rest) = word(body, b"inf") {
        (f32::INFINITY, word(rest, b"inity").unwrap_or(rest))
    } else if let Some(rest) = word(body, b"nan") {
        (f32::NAN, rest)
    } else {
        decimal(body)?
    };
    if rest.len() == body.len() || !trim_start(rest).is_empty() {
        return Err(FloatError::Syntax);
    }
    Ok(if negative { -magnitude } else { magnitude })
}

/// The text behind `word`, which may be written in any case.
fn word<'a>(text: &'a [u8], word: &[u8]) -> Option<&'a [u8]> {
    let (head, rest) = text.split_at_checked(word.len())?;
    head.eq_ignore_ascii_case(word).then_some(rest)
}

fn trim_start(text: &[u8]) -> &[u8] {
    let space = |byte: &u8| matches!(byte, b'\t'..=b'\r' | b' ');
    let count = text.iter().take_while(|byte| space(byte)).count();
    text.get(count..).unwrap_or_default()
}

/// A decimal number without sign, and the text behind it.
fn decimal(text: &[u8]) -> Result<(f32, &[u8]), FloatError> {
    let mut digits = Digits::new();
    let mut exponent = 0_i32;
    let mut negative_exponent = false;
    let (mut in_fraction, mut in_exponent) = (false, false);
    let mut rest = text;
    while let Some((&byte, after)) = rest.split_first() {
        match byte {
            b'0'..=b'9' if in_exponent => {
                let digit = i32::from(byte - b'0');
                exponent = exponent
                    .saturating_mul(10)
                    .saturating_add(digit)
                    .min(MAX_EXPONENT);
            }
            b'0'..=b'9' => digits.push(byte, in_fraction),
            b'.' if !in_fraction && !in_exponent => in_fraction = true,
            b'e' | b'E' if !in_exponent => {
                in_exponent = true;
                let after = match after.split_first() {
                    Some((b'+', after)) => after,
                    Some((b'-', after)) => {
                        negative_exponent = true;
                        after
                    }
                    _ => after,
                };
                if after.is_empty() {
                    return Err(FloatError::Syntax);
                }
                rest = after;
                continue;
            }
            b'_' => {}
            _ => break,
        }
        rest = after;
    }
    if negative_exponent {
        exponent = -exponent;
    }
    Ok((digits.value(exponent)?, rest))
}

/// The significant digits of a number as an integer times a power of ten.
struct Digits {
    buffer: [u8; BUFFER],
    len: usize,
    exponent: i32,
    /// A digit that was not kept is not 0.
    more: bool,
}

impl Digits {
    fn new() -> Self {
        Self {
            buffer: [0; BUFFER],
            len: 0,
            exponent: 0,
            more: false,
        }
    }

    fn push(&mut self, digit: u8, in_fraction: bool) {
        let leading_zero = self.len == 0 && digit == b'0';
        let kept = !leading_zero
            && self.len < KEPT
            && self.buffer.get_mut(self.len).is_some_and(|place| {
                *place = digit;
                true
            });
        if kept {
            self.len += 1;
        }
        if kept || leading_zero {
            if in_fraction {
                self.exponent = self.exponent.saturating_sub(1);
            }
        } else {
            self.more |= digit != b'0';
            if !in_fraction {
                self.exponent = self.exponent.saturating_add(1);
            }
        }
    }

    /// The float nearest to the digits times ten to `exponent`.
    fn value(mut self, exponent: i32) -> Result<f32, FloatError> {
        if self.len == 0 {
            return Ok(0.0);
        }
        let mut exponent = self.exponent.saturating_add(exponent);
        if self.more {
            // The mark: the number is above the kept digits and below the
            // next number of so many digits.
            *self.buffer.get_mut(self.len).ok_or(FloatError::Syntax)? = b'1';
            self.len += 1;
            exponent = exponent.saturating_sub(1);
        }
        let mut writer = Writer {
            buffer: &mut self.buffer,
            len: self.len,
        };
        // Neither can fail: there is room, and `core` takes this form.
        write!(writer, "e{exponent}").map_err(|_| FloatError::Syntax)?;
        let len = writer.len;
        let text = self.buffer.get(..len).ok_or(FloatError::Syntax)?;
        core::str::from_utf8(text)
            .ok()
            .and_then(|text| text.parse().ok())
            .ok_or(FloatError::Syntax)
    }
}

struct Writer<'a> {
    buffer: &'a mut [u8],
    len: usize,
}

impl Write for Writer<'_> {
    fn write_str(&mut self, text: &str) -> core::fmt::Result {
        let end = self.len.checked_add(text.len()).ok_or(core::fmt::Error)?;
        self.buffer
            .get_mut(self.len..end)
            .ok_or(core::fmt::Error)?
            .copy_from_slice(text.as_bytes());
        self.len = end;
        Ok(())
    }
}

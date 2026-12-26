//! The text of a float: the layout of `mp_format_float` with the digits from
//! `core`, which are exact.

// The layout follows `mp_format_float` and `mp_format_mantissa`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/formatfloat.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use core::fmt::{self, Write};

/// The significant digits that are ever written. They are enough to tell every
/// float from its neighbours, and MicroPython writes no more. Further places
/// are zeros.
const MAX_DIGITS: i64 = 9;
/// The length of MicroPython's buffer for the number without its `%` and `.0`.
/// It limits how many places are written.
const ROOM: i64 = 33;
/// The digits of the exact value of any `f32`, which has at most 112.
const EXACT: usize = 120;
const SHORT: usize = 48;

/// A short text, such as that of a float.
#[derive(Clone, Copy, Debug)]
pub struct Short {
    bytes: [u8; SHORT],
    len: usize,
}

impl Short {
    pub(super) const EMPTY: Self = Self {
        bytes: [0; SHORT],
        len: 0,
    };

    pub fn as_bytes(&self) -> &[u8] {
        self.bytes.get(..self.len).unwrap_or_default()
    }

    pub(super) fn len(&self) -> usize {
        self.len
    }

    /// The layout keeps every text shorter than the buffer.
    pub(super) fn push(&mut self, byte: u8) {
        if let Some(place) = self.bytes.get_mut(self.len) {
            *place = byte;
            self.len += 1;
        }
    }

    pub(super) fn push_all(&mut self, bytes: &[u8]) {
        for &byte in bytes {
            self.push(byte);
        }
    }

    fn pop_while(&mut self, byte: u8) {
        while self.as_bytes().last() == Some(&byte) {
            self.len -= 1;
        }
    }
}

/// The text of `repr` and `str`: the shortest that reads back as the same
/// float, with `.0` for a whole number.
pub fn float_repr(x: f32) -> Short {
    let mut text = format(x, b'g', Digits::Shortest, 0);
    if !text
        .as_bytes()
        .iter()
        .any(|b| matches!(b, b'.' | b'e' | b'n'))
    {
        text.push_all(b".0");
    }
    text
}

/// Which digits to write.
#[derive(Clone, Copy)]
pub(super) enum Digits {
    /// As many as tell the float from its neighbours.
    Shortest,
    /// The precision of a specification.
    Precision(u32),
}

/// `x` with the format `e`, `E`, `f`, `F`, `g` or `G`. `sign` is what stands
/// before a number that is not negative: `+`, a space or 0 for nothing.
pub(super) fn format(x: f32, format: u8, digits: Digits, sign: u8) -> Short {
    let mut out = Short::EMPTY;
    let negative = x.is_sign_negative() && !x.is_nan();
    let x = if negative { -x } else { x };
    let sign = if negative { b'-' } else { sign };
    let mut room = ROOM;
    if sign != 0 {
        out.push(sign);
        room -= 1;
    }
    let lower = format & 0x20;
    if !x.is_finite() {
        let word = if x.is_nan() { b"NAN" } else { b"INF" };
        for &letter in word {
            out.push(letter | lower);
        }
        return out;
    }
    let format = format | 0x20;
    let mut fixed = format == b'f';
    let mut general = format == b'g';
    let decimal = match digits {
        Digits::Shortest => Decimal::shortest(x),
        Digits::Precision(_) => Decimal::exact(x),
    };
    let (mut precision, zeros_up_to) = match digits {
        Digits::Shortest => (MAX_DIGITS, 16),
        Digits::Precision(p) => (i64::from(p), i64::from(p).min(room - 3)),
    };
    // The exponent of ten of the first digit, 0 for 0.
    let mut exponent = decimal.exponent;
    if fixed && exponent > 0 && exponent + precision + 2 > room {
        fixed = false;
        general = true;
        precision += 1;
    }

    // How many digits to make, the zeros in front of them for `f`, and the
    // zeros behind them.
    let mut wanted = precision;
    let mut leading = 0;
    if fixed {
        wanted = wanted.min(room - 3);
        if exponent >= 0 {
            wanted += exponent + 1;
        } else if wanted > 2 && exponent < -2 {
            leading = (-exponent).min(wanted) - 2;
            wanted -= leading;
        } else {
            wanted += 1;
        }
    } else if !general || wanted == 0 {
        wanted += 1;
    }
    // The zeros that a fraction of `f` has in front of its first digit are not
    // among the significant ones. MicroPython counts some of them. With
    // `leading`, the 0 before the point is not among the digits made here.
    let zeros = if fixed && exponent < 0 {
        (-exponent - leading - i64::from(leading > 0)).clamp(0, MAX_DIGITS)
    } else {
        0
    };
    let mut trailing = (wanted - MAX_DIGITS - zeros).max(0);
    wanted = wanted.min(MAX_DIGITS + zeros);
    let overhead = if fixed { 3 } else { 7 };
    trailing = trailing.min(room - wanted - overhead);
    if let Digits::Shortest = digits {
        wanted = decimal.len;
        trailing = 0;
    }

    // The power of ten that turns the value into the digits as an integer, and
    // the number of digits before the point, less one.
    let mut point = 0;
    let scale = if x == 0.0 {
        0
    } else if !fixed {
        wanted - exponent - 1
    } else if exponent >= 0 {
        point = exponent;
        wanted - 1 - exponent
    } else if leading > 0 {
        out.push_all(b"0.");
        for _ in 0..leading {
            out.push(b'0');
        }
        point = NO_POINT;
        wanted + leading
    } else {
        wanted - 1
    };
    let mantissa = match digits {
        Digits::Shortest => decimal.integer(),
        Digits::Precision(_) => decimal.round(decimal.exponent + 1 + scale),
    };

    let mut cap = 1_u64;
    for _ in 0..wanted {
        cap = cap.saturating_mul(10);
    }
    let mut mantissa = mantissa;
    if mantissa != 0 && mantissa >= cap {
        // Rounding made one digit more.
        if fixed {
            wanted += 1;
            point += 1;
        } else {
            mantissa /= 10;
            exponent += 1;
        }
    }

    // `g` writes small exponents as zeros.
    if general && exponent != 0 {
        if exponent >= 0 {
            if exponent < zeros_up_to {
                point += exponent;
                if point >= wanted {
                    trailing = point - (wanted - 1);
                }
                exponent = 0;
            }
        } else if exponent >= -4 {
            let mut dropped = 0;
            while exponent < 0 && mantissa % 10 == 0 {
                mantissa /= 10;
                dropped += 1;
                exponent += 1;
            }
            wanted -= dropped;
            out.push_all(b"0.");
            for _ in 0..dropped - exponent - 1 {
                out.push(b'0');
            }
            point = NO_POINT;
            exponent = 0;
        }
    }

    // The digits, with the point behind digit `point`.
    let mut digits_text = [b'0'; 24];
    let count = usize::try_from(wanted).unwrap_or(0).min(digits_text.len());
    for place in digits_text.iter_mut().take(count).rev() {
        *place = b'0' + (mantissa % 10) as u8;
        mantissa /= 10;
    }
    let mut dot = point >= NO_POINT;
    for (at, &digit) in digits_text.iter().take(count).enumerate() {
        out.push(digit);
        if at as i64 == point && point + 1 < wanted {
            out.push(b'.');
            dot = true;
        }
    }
    if trailing > 0 {
        let mut before_point = point - (wanted - 1);
        for _ in 0..trailing {
            if before_point == 0 {
                out.push(b'.');
                dot = true;
            }
            before_point -= 1;
            out.push(b'0');
        }
    }
    if general && dot {
        out.pop_while(b'0');
        out.pop_while(b'.');
    }
    if (exponent != 0 || (!fixed && !general)) && !fixed {
        out.push(b'E' | lower);
        out.push(if exponent < 0 { b'-' } else { b'+' });
        let e = exponent.unsigned_abs();
        if e >= 100 {
            out.push(b'0' + (e / 100 % 10) as u8);
        }
        out.push(b'0' + (e / 10 % 10) as u8);
        out.push(b'0' + (e % 10) as u8);
    }
    out
}

/// The `point` of a number whose point is written already.
const NO_POINT: i64 = 255;

/// A float that is not negative as decimal digits: `d.ddd` times ten to
/// `exponent`. The digits are 0 to 9, and all are 0 for 0.
struct Decimal {
    digits: [u8; EXACT],
    len: i64,
    exponent: i64,
}

impl Decimal {
    /// Every digit of the value.
    fn exact(x: f32) -> Self {
        let mut text = Text::new();
        // It cannot fail: the buffer holds the longest.
        let _ = write!(text, "{:.*e}", EXACT - 1, x);
        Self::read(text.as_bytes())
    }

    /// The fewest digits that read back as `x`.
    fn shortest(x: f32) -> Self {
        let mut text = Text::new();
        let _ = write!(text, "{x:e}");
        Self::read(text.as_bytes())
    }

    /// Reads the `d.ddde-7` of `core`.
    fn read(text: &[u8]) -> Self {
        let mut number = Self {
            digits: [0; EXACT],
            len: 0,
            exponent: 0,
        };
        let mut parts = text.split(|&b| b == b'e');
        let mantissa = parts.next().unwrap_or_default();
        for (place, &byte) in number
            .digits
            .iter_mut()
            .zip(mantissa.iter().filter(|b| b.is_ascii_digit()))
        {
            *place = byte - b'0';
            number.len += 1;
        }
        let exponent = parts.next().unwrap_or_default();
        let (negative, exponent) = match exponent.split_first() {
            Some((b'-', rest)) => (true, rest),
            _ => (false, exponent),
        };
        for &byte in exponent.iter().filter(|b| b.is_ascii_digit()) {
            number.exponent = number.exponent * 10 + i64::from(byte - b'0');
        }
        if negative {
            number.exponent = -number.exponent;
        }
        number
    }

    fn digit(&self, at: i64) -> u8 {
        let digit = usize::try_from(at).ok().and_then(|at| self.digits.get(at));
        digit.copied().unwrap_or(0)
    }

    /// All digits as one integer, for the shortest ones.
    fn integer(&self) -> u64 {
        (0..self.len.min(18)).fold(0, |n, at| n * 10 + u64::from(self.digit(at)))
    }

    /// The first `count` digits as an integer, rounded to the nearest one by
    /// all the digits behind them, ties to even. A `count` below 0 is a place
    /// so far above the number that it rounds to 0.
    fn round(&self, count: i64) -> u64 {
        if count < 0 {
            return 0;
        }
        // At most `MAX_DIGITS` and one that rounding adds.
        let count = count.min(18);
        let mut n = (0..count).fold(0, |n, at| n * 10 + u64::from(self.digit(at)));
        let next = self.digit(count);
        let more = self
            .digits
            .iter()
            .skip(usize::try_from(count + 1).unwrap_or(EXACT))
            .any(|&digit| digit != 0);
        if next > 5 || (next == 5 && (more || n % 2 == 1)) {
            n += 1;
        }
        n
    }
}

/// A buffer that `core` formats into.
struct Text {
    bytes: [u8; EXACT + 8],
    len: usize,
}

impl Text {
    fn new() -> Self {
        Self {
            bytes: [0; EXACT + 8],
            len: 0,
        }
    }

    fn as_bytes(&self) -> &[u8] {
        self.bytes.get(..self.len).unwrap_or_default()
    }
}

impl Write for Text {
    fn write_str(&mut self, text: &str) -> fmt::Result {
        let end = self.len.checked_add(text.len()).ok_or(fmt::Error)?;
        self.bytes
            .get_mut(self.len..end)
            .ok_or(fmt::Error)?
            .copy_from_slice(text.as_bytes());
        self.len = end;
        Ok(())
    }
}

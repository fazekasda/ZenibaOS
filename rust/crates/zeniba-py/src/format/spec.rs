//! The format specification and the flags of `%`.

// The grammar follows `mp_obj_str_format_helper` and `str_modulo_format`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use crate::Value;
use crate::int::Style;

/// Larger widths and precisions are cut to this. No arena holds such a text.
const LIMIT: u32 = 1 << 30;
/// A width or precision that no text reaches, which fits a slot.
const BEYOND: u32 = 1 << 24;

/// Why a specification is refused. Each is a Python exception of MicroPython,
/// with the text that is given here. All are `ValueError`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FormatError {
    /// `invalid format specifier`.
    Invalid,
    /// `sign not allowed in string format specifier`.
    SignInString,
    /// `sign not allowed with integer format specifier 'c'`.
    SignWithChar,
    /// `'=' alignment not allowed in string format specifier`.
    EqualsInString,
    /// `unknown format code '%c' for object of type '%s'`. The caller knows the
    /// type of its value.
    UnknownCode(u8),
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Align {
    #[default]
    Right,
    Left,
    Center,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Sign {
    /// A sign for numbers below 0 only.
    #[default]
    Minus,
    Plus,
    Space,
}

/// How one value is formatted, from `format` or from `%`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Spec {
    /// One byte, as in MicroPython.
    pub fill: u8,
    pub align: Align,
    /// The padding comes behind the sign and the prefix: `=` of `format`, `0`
    /// of `%`. `%` can have this together with [`Align::Left`].
    pub after_sign: bool,
    pub sign: Sign,
    /// `#`: the prefix of base 2, 8 or 16.
    pub prefix: bool,
    pub width: Option<u32>,
    /// `,` or `_` between groups of digits.
    pub group: Option<u8>,
    pub precision: Option<u32>,
    /// The letter at the end, such as `d` or `g`.
    pub kind: Option<u8>,
    /// It comes from `%`, where the precision of an integer is its fewest
    /// digits. `format` ignores it, as MicroPython does.
    pub percent: bool,
}

/// What an integer type of a specification asks for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Integer {
    /// Digits of [`int::to_str`](crate::int::to_str) in this style, which then
    /// go to [`integer_field`](super::integer_field).
    Digits(Style),
    /// `c`: the character with this number.
    Char,
    /// `e`, `f`, `g` or `%`: the integer as a float.
    Float,
}

impl Spec {
    /// What `%` starts with: right aligned, without a width.
    pub const PERCENT: Self = Self {
        fill: b' ',
        align: Align::Right,
        after_sign: false,
        sign: Sign::Minus,
        prefix: false,
        width: None,
        group: None,
        precision: None,
        kind: None,
        percent: true,
    };

    /// The specification of `format`, without its braces and colon and with
    /// nested fields already filled in:
    /// `[[fill]align][sign][#][0][width][,_][.precision][type]`. `numeric` says
    /// whether the value is an `int`, `bool` or `float`, which changes the
    /// defaults.
    pub fn parse(text: &[u8], numeric: bool) -> Result<Self, FormatError> {
        let alignment = |byte: u8| matches!(byte, b'<' | b'>' | b'=' | b'^');
        let mut spec = Self {
            percent: false,
            ..Self::PERCENT
        };
        let mut fill = None;
        let mut align = None;
        let mut rest = text;
        match *rest {
            [first, ref after @ ..] if alignment(first) => {
                align = Some(first);
                rest = after;
            }
            [first, second, ref after @ ..] if alignment(second) => {
                fill = Some(first);
                align = Some(second);
                rest = after;
            }
            _ => {}
        }
        if let [sign @ (b'+' | b'-' | b' '), ref after @ ..] = *rest {
            spec.sign = match sign {
                b'+' => Sign::Plus,
                b' ' => Sign::Space,
                _ => Sign::Minus,
            };
            rest = after;
        }
        if let [b'#', ref after @ ..] = *rest {
            spec.prefix = true;
            rest = after;
        }
        if rest.first() == Some(&b'0') {
            if align.is_none() && numeric {
                align = Some(b'=');
            }
            fill = fill.or(Some(b'0'));
        }
        spec.width = number(&mut rest);
        if let [group @ (b',' | b'_'), ref after @ ..] = *rest {
            spec.group = Some(group);
            rest = after;
        }
        if let [b'.', ref after @ ..] = *rest {
            rest = after;
            // A `.` without digits leaves the precision unset.
            spec.precision = number(&mut rest);
        }
        if let [kind, ref after @ ..] = *rest
            && b"bcdeEfFgGnosxX%".contains(&kind)
        {
            spec.kind = Some(kind);
            rest = after;
        }
        if !rest.is_empty() {
            return Err(FormatError::Invalid);
        }
        spec.fill = fill.unwrap_or(b' ');
        match align {
            Some(b'<') => spec.align = Align::Left,
            Some(b'^') => spec.align = Align::Center,
            Some(b'=') => spec.after_sign = true,
            Some(_) => {}
            None if numeric => {}
            None => spec.align = Align::Left,
        }
        if spec.sign != Sign::Minus {
            match spec.kind {
                Some(b's') => return Err(FormatError::SignInString),
                Some(b'c') => return Err(FormatError::SignWithChar),
                _ => {}
            }
        }
        Ok(spec)
    }

    /// Takes a flag of `%`. `false` if the byte is none, and the width starts
    /// there. The conversions `i` and `u` are the kind `d`.
    pub fn percent_flag(&mut self, flag: u8) -> bool {
        match flag {
            b'-' => self.align = Align::Left,
            b'+' => self.sign = Sign::Plus,
            // `+` wins over a space.
            b' ' if self.sign == Sign::Plus => {}
            b' ' => self.sign = Sign::Space,
            b'#' => self.prefix = true,
            b'0' => {
                self.after_sign = true;
                self.fill = b'0';
            }
            _ => return false,
        }
        true
    }

    /// What an `int` or `bool` with this specification needs.
    pub fn integer(&self) -> Result<Integer, FormatError> {
        let kind = self.kind.unwrap_or(b'd');
        let base = match kind {
            b'b' => 2,
            b'o' => 8,
            b'd' | b'n' => 10,
            b'x' | b'X' => 16,
            b'c' => return Ok(Integer::Char),
            b'e' | b'E' | b'f' | b'F' | b'g' | b'G' | b'%' => return Ok(Integer::Float),
            _ => return Err(FormatError::UnknownCode(kind)),
        };
        Ok(Integer::Digits(Style {
            base,
            upper: kind == b'X',
            prefix: false,
            group: self.group,
            sign: false,
        }))
    }

    /// Refuses what text cannot have: the `=` alignment and number types.
    ///
    /// The `0` flag of `%` sets that alignment. MicroPython accepts `'%05s'`
    /// and pads with spaces, so the caller resets `after_sign` and `fill` for
    /// text first.
    pub fn check_text(&self) -> Result<(), FormatError> {
        if self.after_sign {
            return Err(FormatError::EqualsInString);
        }
        match self.kind {
            None | Some(b's') => Ok(()),
            Some(kind) => Err(FormatError::UnknownCode(kind)),
        }
    }
}

/// The number at the start of the text, if there is one.
pub(super) fn number(text: &mut &[u8]) -> Option<u32> {
    let mut found = None;
    while let [digit @ b'0'..=b'9', ref after @ ..] = **text {
        let n = found.unwrap_or(0_u32);
        let digit = u32::from(digit - b'0');
        found = Some(n.saturating_mul(10).saturating_add(digit).min(LIMIT));
        *text = after;
    }
    found
}

// A packed specification is a word of flags and two numbers, each below
// `Value::INT_MAX` for every specification: the flags take 27 bits, and a
// width or precision is cut to `BEYOND`, which no text reaches.
const _: () = assert!(BEYOND <= Value::INT_MAX as u32 && 1 << 27 <= Value::INT_MAX as u32 + 1);

impl Spec {
    /// The specification in three numbers, each of which a slot holds.
    pub(crate) fn pack(&self) -> [u32; 3] {
        let align = match self.align {
            Align::Right => 0,
            Align::Left => 1,
            Align::Center => 2,
        };
        let sign = match self.sign {
            Sign::Minus => 0,
            Sign::Plus => 1,
            Sign::Space => 2,
        };
        let group = match self.group {
            None => 0,
            Some(b',') => 1,
            Some(_) => 2,
        };
        let flags = u32::from(self.fill)
            | align << 8
            | u32::from(self.after_sign) << 10
            | sign << 11
            | u32::from(self.prefix) << 13
            | u32::from(self.percent) << 14
            | u32::from(self.width.is_some()) << 15
            | u32::from(self.precision.is_some()) << 16
            | group << 17
            | u32::from(self.kind.unwrap_or(0)) << 19;
        let cut = |n: Option<u32>| n.unwrap_or(0).min(BEYOND);
        [flags, cut(self.width), cut(self.precision)]
    }

    pub(crate) fn unpack([flags, width, precision]: [u32; 3]) -> Self {
        let bit = |n: u32| flags >> n & 1 != 0;
        let kind = (flags >> 19 & 0xff) as u8;
        Self {
            fill: (flags & 0xff) as u8,
            align: match flags >> 8 & 3 {
                1 => Align::Left,
                2 => Align::Center,
                _ => Align::Right,
            },
            after_sign: bit(10),
            sign: match flags >> 11 & 3 {
                1 => Sign::Plus,
                2 => Sign::Space,
                _ => Sign::Minus,
            },
            prefix: bit(13),
            percent: bit(14),
            width: bit(15).then_some(width),
            precision: bit(16).then_some(precision),
            group: match flags >> 17 & 3 {
                1 => Some(b','),
                2 => Some(b'_'),
                _ => None,
            },
            kind: (kind != 0).then_some(kind),
        }
    }
}

//! The next piece of a format string: of `str.format` and of `%`. Both are
//! pure functions over the bytes, and neither looks at an argument.

// The grammar follows `mp_obj_str_format_helper` and `str_modulo_format`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use super::Spec;
use super::spec::number;
use crate::error::FormatText;

/// The most bytes of one [`Item::Literal`] or [`Percent::Literal`].
pub(crate) const RUN: usize = 4 * 1024;

/// Bytes `from..to` of the format string.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Range {
    pub(crate) from: usize,
    pub(crate) to: usize,
}

/// A piece of a format string of `str.format`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Item {
    /// `len` bytes from `from` on stand as they are. Go on at `next`.
    Literal {
        from: usize,
        len: usize,
        next: usize,
    },
    /// `{name!conversion:spec}`.
    Field {
        name: Option<Range>,
        /// `r` or `s`.
        conversion: Option<u8>,
        /// `None` without a `:` or with nothing behind it.
        spec: Option<Range>,
        /// Behind the `}`.
        next: usize,
    },
}

/// The piece that starts at `at`, which is below `end`. `end` cuts the string,
/// as a nested specification ends at the `}` of its field.
pub(crate) fn item(text: &[u8], at: usize, end: usize) -> Result<Item, FormatText> {
    let text = text.get(..end).unwrap_or(text);
    let byte = |n: usize| text.get(n).copied();
    let literal = |from, len, next| Ok(Item::Literal { from, len, next });
    match byte(at) {
        Some(b'}') => {
            return match byte(at + 1) {
                Some(b'}') => literal(at + 1, 1, at + 2),
                _ => Err(FormatText::SingleBrace),
            };
        }
        Some(b'{') => {}
        _ => {
            let rest = text.get(at..).unwrap_or_default();
            let len = rest
                .iter()
                .take(RUN)
                .take_while(|&&b| b != b'{' && b != b'}')
                .count();
            return literal(at, len, at + len);
        }
    }
    let mut at = at + 1;
    if byte(at) == Some(b'{') {
        return literal(at, 1, at + 1);
    }
    let ends = |b: u8| matches!(b, b'}' | b'!' | b':');
    let mut name = None;
    if byte(at).is_some_and(|b| !ends(b)) {
        let from = at;
        while byte(at).is_some_and(|b| !ends(b)) {
            at += 1;
        }
        name = Some(Range { from, to: at });
    }
    let mut conversion = None;
    if byte(at) == Some(b'!') {
        at += 1;
        match byte(at) {
            Some(c @ (b'r' | b's')) => conversion = Some(c),
            _ => return Err(FormatText::BadConversion),
        }
        at += 1;
    }
    let mut spec = None;
    if byte(at) == Some(b':') {
        at += 1;
        // `{:}` is `{}`.
        if byte(at) != Some(b'}') {
            let from = at;
            let mut nest = 1u32;
            while let Some(b) = byte(at) {
                match b {
                    b'{' => nest = nest.saturating_add(1),
                    b'}' => {
                        nest -= 1;
                        if nest == 0 {
                            break;
                        }
                    }
                    _ => {}
                }
                at += 1;
            }
            spec = Some(Range { from, to: at });
        }
    }
    match byte(at) {
        None => Err(FormatText::Unmatched),
        Some(b'}') => Ok(Item::Field {
            name,
            conversion,
            spec,
            next: at + 1,
        }),
        Some(_) => Err(FormatText::ExpectedColon),
    }
}

/// A width or precision of `%`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Amount {
    None,
    /// `*`: an argument.
    Star,
    Given(u32),
}

/// A conversion of `%`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Conversion {
    /// The flags, without the width, precision and code.
    pub(crate) spec: Spec,
    pub(crate) width: Amount,
    pub(crate) precision: Amount,
    /// `None` if the string ends before it.
    pub(crate) code: Option<u8>,
    /// Where the code is.
    pub(crate) at: usize,
}

/// A piece of a format string of `%`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Percent {
    Literal {
        from: usize,
        len: usize,
        next: usize,
    },
    /// The `%` of a `%(`, which the caller checks for a dictionary. `None` in
    /// `key` means that there is no `)`.
    Key { key: Option<Range> },
    /// The flags and what follows them.
    Plain,
}

/// The piece that starts at `at`, which is below the length.
pub(crate) fn percent(text: &[u8], at: usize) -> Result<Percent, FormatText> {
    let literal = |from, len, next| Ok(Percent::Literal { from, len, next });
    if text.get(at) != Some(&b'%') {
        let rest = text.get(at..).unwrap_or_default();
        let len = rest.iter().take(RUN).take_while(|&&b| b != b'%').count();
        return literal(at, len, at + len);
    }
    match text.get(at + 1) {
        None => Err(FormatText::Incomplete),
        Some(b'%') => literal(at + 1, 1, at + 2),
        Some(b'(') => {
            let from = at + 2;
            let rest = text.get(from..).unwrap_or_default();
            let key = rest.iter().position(|&b| b == b')').map(|len| Range {
                from,
                to: from + len,
            });
            Ok(Percent::Key { key })
        }
        Some(_) => Ok(Percent::Plain),
    }
}

/// The flags, width, precision and code from `at` on, behind the `%` or the
/// key.
pub(crate) fn conversion(text: &[u8], at: usize) -> Conversion {
    let mut spec = Spec::PERCENT;
    let mut at = at;
    while text.get(at).is_some_and(|&b| spec.percent_flag(b)) {
        at += 1;
    }
    let take = |at: &mut usize| {
        if text.get(*at) == Some(&b'*') {
            *at += 1;
            return Amount::Star;
        }
        let mut rest = text.get(*at..).unwrap_or_default();
        let before = rest.len();
        let found = number(&mut rest);
        *at += before - rest.len();
        found.map_or(Amount::None, Amount::Given)
    };
    let width = take(&mut at);
    let mut precision = Amount::None;
    if text.get(at) == Some(&b'.') {
        at += 1;
        // A `.` at the end sets nothing.
        if at < text.len() {
            precision = match take(&mut at) {
                Amount::None => Amount::Given(0),
                found => found,
            };
        }
    }
    Conversion {
        spec,
        width,
        precision,
        code: text.get(at).copied(),
        at,
    }
}

//! Padding, sign, prefix and grouping, for integers, floats and text in one
//! place.

// The order and the padding follow `mp_print_strn`, `mp_print_mp_int` and
// `mp_print_float`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/mpprint.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use super::float::{self, Digits};
use super::{Align, Short, Sign, Spec};
use crate::heap::Heap;
use crate::string::{Text, str_bytes, text};
use crate::{Fault, Value};

/// Bytes that are copied through the stack at a time.
const CHUNK: usize = 64;

/// The bytes that pad one side.
#[derive(Clone, Copy, Debug)]
struct Pad {
    len: usize,
    fill: u8,
    /// Zeros with a separator: the separator, the period and where the pattern
    /// starts in it.
    group: Option<(u8, usize, usize)>,
}

impl Pad {
    const NONE: Self = Self {
        len: 0,
        fill: b' ',
        group: None,
    };

    fn spaces(len: usize) -> Self {
        Self { len, ..Self::NONE }
    }

    fn byte(&self, at: usize) -> u8 {
        match self.group {
            Some((separator, period, start)) if (start + at % period) % period == period - 1 => {
                separator
            }
            _ => self.fill,
        }
    }
}

/// The part of a field that is the value.
#[derive(Clone, Copy, Debug)]
enum Body {
    Short(Short),
    /// Bytes of a `str` or `bytes`.
    Text {
        value: Value,
        len: usize,
    },
}

impl Body {
    fn len(&self) -> usize {
        match self {
            Self::Short(text) => text.len(),
            Self::Text { len, .. } => *len,
        }
    }
}

/// One formatted value, in the order of the text: spaces, sign and prefix
/// before the padding, padding, sign and prefix behind it, the value, padding,
/// spaces.
#[derive(Clone, Copy, Debug)]
pub struct Field {
    before: Pad,
    head: Short,
    left: Pad,
    inner: Short,
    body: Body,
    right: Pad,
    after: Pad,
}

/// What `mp_print_strn` puts around `len` bytes. The width can be below 0.
fn pads(len: usize, spec: &Spec, fill: u8, width: i64) -> (Pad, Pad) {
    let len = i64::try_from(len).unwrap_or(i64::MAX);
    let mut pad = width.saturating_sub(len);
    let mut group = None;
    if fill == b'0'
        && let Some(separator) = spec.group
    {
        let period: i64 = if separator == b'_' { 5 } else { 4 };
        let mut width = width;
        // The text never starts with a separator: one more zero.
        if width % period == 0 {
            pad = pad.saturating_add(1);
            width = width.saturating_add(1);
        }
        let start = (period - 1 - width % period).rem_euclid(period);
        group = Some((separator, period as usize, start as usize));
    }
    let pad = usize::try_from(pad).unwrap_or(0);
    let (left, right) = match spec.align {
        Align::Center => (pad / 2, pad - pad / 2),
        Align::Left => (0, pad),
        Align::Right => (pad, 0),
    };
    let one = |len| Pad { len, fill, group };
    (one(left), one(right))
}

fn width_of(spec: &Spec) -> i64 {
    spec.width.map_or(0, i64::from)
}

impl Field {
    const fn of(body: Body) -> Self {
        Self {
            before: Pad::NONE,
            head: Short::EMPTY,
            left: Pad::NONE,
            inner: Short::EMPTY,
            body,
            right: Pad::NONE,
            after: Pad::NONE,
        }
    }

    /// The length of the text. A width can make it larger than any arena.
    pub fn len(&self) -> usize {
        self.parts()
            .iter()
            .fold(0, |sum: usize, part| sum.saturating_add(part.len()))
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    fn parts(&self) -> [Part<'_>; 7] {
        [
            Part::Pad(&self.before),
            Part::Bytes(self.head.as_bytes()),
            Part::Pad(&self.left),
            Part::Bytes(self.inner.as_bytes()),
            match &self.body {
                Body::Short(text) => Part::Bytes(text.as_bytes()),
                Body::Text { value, len } => Part::Text(*value, *len),
            },
            Part::Pad(&self.right),
            Part::Pad(&self.after),
        ]
    }

    /// Fills `out` with the text from `at` on, and returns how much of it there
    /// was. Less than `out` holds only at the end.
    pub fn read(&self, heap: &Heap<'_>, at: usize, out: &mut [u8]) -> Result<usize, Fault> {
        let mut skip = at;
        let mut done = 0;
        for part in self.parts() {
            let len = part.len();
            if skip >= len {
                skip -= len;
                continue;
            }
            let target = out.get_mut(done..).ok_or(Fault::Corrupt)?;
            if target.is_empty() {
                break;
            }
            let count = (len - skip).min(target.len());
            let target = target.get_mut(..count).ok_or(Fault::Corrupt)?;
            match part {
                Part::Pad(pad) => {
                    for (offset, place) in target.iter_mut().enumerate() {
                        *place = pad.byte(skip + offset);
                    }
                }
                Part::Bytes(bytes) => {
                    target.copy_from_slice(bytes.get(skip..skip + count).ok_or(Fault::Corrupt)?);
                }
                Part::Text(value, _) => {
                    let (Some(Text::Str(bytes)) | Some(Text::Bytes(bytes))) = text(heap, value)?
                    else {
                        return Err(Fault::Corrupt);
                    };
                    target.copy_from_slice(bytes.get(skip..skip + count).ok_or(Fault::Corrupt)?);
                }
            }
            done += count;
            skip = 0;
        }
        Ok(done)
    }

    /// Writes the next pieces into `out`, a block that was allocated for the
    /// whole text, with this field at `base`. `done` starts at 0. About
    /// `budget` bytes are written and taken off it. `true` when the field is
    /// complete.
    pub fn copy_step(
        &self,
        heap: &mut Heap<'_>,
        out: Value,
        base: usize,
        done: &mut usize,
        budget: &mut usize,
    ) -> Result<bool, Fault> {
        let len = self.len();
        while *done < len {
            let mut piece = [0; CHUNK];
            let count = self.read(heap, *done, &mut piece)?;
            let at = base.checked_add(*done).ok_or(Fault::Corrupt)?;
            let end = at.checked_add(count).ok_or(Fault::Corrupt)?;
            heap.bytes_mut(out)?
                .get_mut(at..end)
                .ok_or(Fault::Corrupt)?
                .copy_from_slice(piece.get(..count).ok_or(Fault::Corrupt)?);
            *done += count;
            *budget = budget.saturating_sub(count);
            if *budget == 0 {
                break;
            }
        }
        Ok(*done >= len)
    }
}

enum Part<'a> {
    Pad(&'a Pad),
    Bytes(&'a [u8]),
    Text(Value, usize),
}

impl Part<'_> {
    fn len(&self) -> usize {
        match self {
            Self::Pad(pad) => pad.len,
            Self::Bytes(bytes) => bytes.len(),
            Self::Text(_, len) => *len,
        }
    }
}

/// A `str` or `bytes` in its width. The first `len` bytes of it are taken,
/// which the caller has cut to the precision.
pub fn text_field(value: Value, len: usize, spec: &Spec) -> Field {
    let mut field = Field::of(Body::Text { value, len });
    (field.left, field.right) = pads(len, spec, spec.fill, width_of(spec));
    field
}

/// A float, for the types `e E f F g G n %` and none. `%` of Python hands over
/// its conversion as the type.
pub fn float_field(x: f32, spec: &Spec) -> Result<Field, super::FormatError> {
    let (format, x, percent) = match spec.kind {
        None | Some(b'n') => (b'g', x, false),
        Some(kind @ (b'e' | b'E' | b'f' | b'F' | b'g' | b'G')) => (kind, x, false),
        Some(b'%') => (b'f', x * 100.0, true),
        Some(kind) => return Err(super::FormatError::UnknownCode(kind)),
    };
    let sign = match spec.sign {
        Sign::Minus => 0,
        Sign::Plus => b'+',
        Sign::Space => b' ',
    };
    // Without a precision it is 6.
    let digits = Digits::Precision(spec.precision.unwrap_or(6));
    let mut text = float::format(x, format, digits, sign);
    if percent {
        text.push(b'%');
    }
    let mut field = Field::of(Body::Short(text));
    let mut width = width_of(spec);
    if spec.after_sign
        && let Some((&first @ (b' ' | b'+' | b'-'), rest)) = text.as_bytes().split_first()
    {
        field.head.push(first);
        let mut body = Short::EMPTY;
        body.push_all(rest);
        field.body = Body::Short(body);
        width -= 1;
    }
    (field.left, field.right) = pads(field.body.len(), spec, spec.fill, width);
    Ok(field)
}

/// An integer of a specification whose [`Spec::integer`] asked for digits.
/// `digits` is the `str` that `int::to_str` made in that style, without sign
/// and prefix, and `negative` says whether the number is below 0.
pub fn integer_field(
    heap: &Heap<'_>,
    digits: Value,
    negative: bool,
    spec: &Spec,
) -> Result<Field, Fault> {
    let len = str_bytes(heap, digits)?.len();
    let mut fill = spec.fill;
    let mut width = width_of(spec);
    let mut precision = match spec.precision {
        Some(precision) if spec.percent => i64::from(precision),
        _ => 0,
    };
    if spec.align == Align::Right && fill == b'0' {
        width = width.max(precision);
        precision = 0;
    }
    let mut sign = Short::EMPTY;
    let mut prefix = Short::EMPTY;
    if negative {
        sign.push(b'-');
    } else {
        match spec.sign {
            Sign::Plus => prefix.push(b'+'),
            Sign::Space => prefix.push(b' '),
            Sign::Minus => {}
        }
    }
    let letter = match spec.kind {
        Some(kind @ (b'b' | b'o' | b'x' | b'X')) if spec.prefix => Some(kind),
        _ => None,
    };
    if let Some(letter) = letter {
        prefix.push(b'0');
        prefix.push(letter);
    }
    let after_sign = spec.after_sign || precision > 1;
    let mut field = Field::of(Body::Text { value: digits, len });
    // The sign of a number below 0 goes before the prefix.
    let mut lead = sign;
    lead.push_all(prefix.as_bytes());
    let core = if after_sign {
        len
    } else {
        field.inner = lead;
        len.saturating_add(lead.len())
    };
    let count = |n: i64| usize::try_from(n).unwrap_or(0);
    let mut align = spec.align;
    if precision > 1 {
        let mut taken = i64::try_from(len).unwrap_or(i64::MAX).max(precision);
        taken = taken.saturating_add(lead.len() as i64);
        if taken < width {
            if align == Align::Left {
                field.after = Pad::spaces(count(width - taken));
            } else {
                field.before = Pad::spaces(count(width - taken));
            }
        }
        fill = b'0';
        if align == Align::Left {
            align = Align::Right;
        }
    }
    if after_sign {
        field.head = lead;
        width -= lead.len() as i64;
    }
    if precision > 1 {
        width = precision;
    }
    let spec = Spec { align, ..*spec };
    (field.left, field.right) = pads(core, &spec, fill, width);
    Ok(field)
}

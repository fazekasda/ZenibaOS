//! `str` and `bytes`: operators, items, conversions, as `py/objstr.c` and
//! `py/objstrunicode.c` of MicroPython.
//!
//! What a value holds is asked of [`string::buffer`](crate::string::buffer),
//! so that `bytearray` and `memoryview` can join.
//!
//! # Simple and stepped
//!
//! | Operation | Form |
//! | --- | --- |
//! | `b[i]`, `len` of `bytes`, `bool`, `ord`, `chr` | simple |
//! | `+`, `*`, `in`, ordering, `==`, `s[i]`, slices, `len` of `str`, `ord` of a long `str`, `hash`, `repr`, `encode`, `decode` | a [`Job`], done at once if it takes no more than [`TEXT_STEP`] |

// The operators and the slices follow `mp_obj_str_binary_op`, `bytes_subscr`
// and the constructors; the slice bounds follow `py/objslice.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstrunicode.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2016 Paul Sokolovsky
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objslice.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

mod job;
mod methods;
mod scan;
mod walk;

pub(crate) use job::{
    ASCII, CHUNK, Job, Op, SLOTS, TEXT_STEP, UTF_8, copy, intern, number, operands_are_fixed,
    shared, spend, valid_utf8,
};
pub(crate) use methods::{
    ALPHA, DIGIT, LEFT, LOWER, RIGHT, SPACE, UPPER, affix, case, center, find, from_hex, hex,
    is_all, lines, occurrences, partition, replace, split, strip,
};
pub(crate) use walk::{code_point, is_continuation};

use crate::class;
use crate::heap::Kind;
use crate::int::{is_int, to_word};
use crate::number_builtins::word;
use crate::ops::{self, BinaryOp, Reply};
use crate::string::{self, Text, buffer};
use crate::{Context, Error, Fault, Value, bytearray, float, memoryview, names};

// `n[1]` of a comparison.
pub(crate) const LESS: u32 = 0;
pub(crate) const MORE: u32 = 1;
pub(crate) const EQUAL: u32 = 2;
pub(crate) const LESS_EQUAL: u32 = 3;
pub(crate) const MORE_EQUAL: u32 = 4;
pub(crate) const NOT_EQUAL: u32 = 5;

pub(crate) fn is_str(cx: &Context<'_, '_>, value: Value) -> Result<bool, Fault> {
    Ok(matches!(string::text(cx.heap, value)?, Some(Text::Str(_))))
}

fn length(cx: &Context<'_, '_>, value: Value) -> Result<usize, Fault> {
    Ok(buffer(cx.heap, value)?.ok_or(Fault::Corrupt)?.len())
}

/// `left < right` and the other comparisons, `==` and `!=` too.
pub(crate) fn compare(
    cx: &mut Context<'_, '_>,
    op: BinaryOp,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    let code = match op {
        BinaryOp::Less => LESS,
        BinaryOp::More => MORE,
        BinaryOp::Equal => EQUAL,
        BinaryOp::LessEqual => LESS_EQUAL,
        BinaryOp::MoreEqual => MORE_EQUAL,
        BinaryOp::NotEqual => NOT_EQUAL,
        _ => return Err(Fault::Corrupt),
    };
    // The same object needs no look at its bytes.
    if left == right {
        let holds = matches!(code, EQUAL | LESS_EQUAL | MORE_EQUAL);
        return Ok(Reply::Value(Value::bool(holds)));
    }
    let mut job = Job::new(Op::Compare, left, right);
    job.n[1] = code;
    job.begin(cx)
}

/// `left + right`, with the type of the left one.
pub(crate) fn concat(cx: &mut Context<'_, '_>, left: Value, right: Value) -> Result<Reply, Fault> {
    let (a, b) = (length(cx, left)?, length(cx, right)?);
    let str = is_str(cx, left)?;
    // MicroPython gives an operand back where the other one is empty: the
    // right one only if it has the type of the result.
    if a == 0 && string::text(cx.heap, right)?.is_some() && str == is_str(cx, right)? {
        return Ok(Reply::Value(right));
    }
    if b == 0 {
        return Ok(Reply::Value(left));
    }
    let kind = if str { Kind::Str } else { Kind::Bytes };
    let mut job = Job::new(Op::Fill, left, right);
    job.filling(cx, kind, (left, 0, a), a, right)?;
    job.begin(cx)
}

/// `array + other`, a new `bytearray`.
pub(crate) fn concat_array(
    cx: &mut Context<'_, '_>,
    array: Value,
    other: Value,
) -> Result<Reply, Fault> {
    let a = length(cx, array)?;
    let mut job = Job::new(Op::Fill, array, other);
    job.filling(cx, Kind::Bytes, (array, 0, a), a, other)?;
    job.begin(cx)
}

/// `value * count`.
pub(crate) fn repeat(cx: &mut Context<'_, '_>, value: Value, count: Value) -> Result<Reply, Fault> {
    let count = usize::try_from(word(cx, count)?).unwrap_or(0);
    let len = length(cx, value)?;
    let str = is_str(cx, value)?;
    let total = len.checked_mul(count).ok_or(Fault::NoSpace)?;
    if total == 0 {
        return Ok(Reply::Value(match str {
            true => names::EMPTY,
            false => string::new_bytes(cx.heap, b"")?,
        }));
    }
    let kind = if str { Kind::Str } else { Kind::Bytes };
    let mut job = Job::new(Op::Fill, value, Value::NULL);
    job.filling(cx, kind, (value, 0, len), total, Value::NULL)?;
    job.begin(cx)
}

/// `item in container`. A `str` takes a `str` only. `bytes` takes what has
/// bytes, and else looks for the item among its numbers.
pub(crate) fn contains(
    cx: &mut Context<'_, '_>,
    container: Value,
    item: Value,
) -> Result<Reply, Fault> {
    let str = is_str(cx, container)?;
    let found = match string::text(cx.heap, item)? {
        Some(Text::Str(_)) => item,
        Some(Text::Bytes(_)) if !str => item,
        None if !str && bytearray::is(cx.heap, item)? => item,
        None if !str && memoryview::is(cx.heap, item)? => {
            memoryview::refuse_unreadable(cx, item)?;
            item
        }
        _ if str => {
            let given = ops::type_name(cx, item)?;
            return Err(cx.raise(Error::NotStr(given)));
        }
        _ => match byte_number(cx, item)? {
            Some(byte) => string::new_bytes(cx.heap, &[byte])?,
            None => return Ok(Reply::Value(Value::FALSE)),
        },
    };
    Job::new(Op::Contains, container, found).begin(cx)
}

/// The byte that a number is equal to.
pub(crate) fn byte_number(cx: &Context<'_, '_>, item: Value) -> Result<Option<u8>, Fault> {
    let item = ops::as_number(class::native_part(cx.heap, item)?);
    if let Some(n) = item.as_int() {
        return Ok(u8::try_from(n).ok());
    }
    if float::is_float(cx.heap, item)? {
        let x = float::get(cx.heap, item)?;
        return Ok((0..=255u8).find(|&byte| f32::from(byte) == x));
    }
    Ok(None)
}

/// An index of a `str`, as `mp_obj_get_int_maybe`.
fn str_index(cx: &mut Context<'_, '_>, index: Value) -> Result<i32, Fault> {
    let index = class::native_part(cx.heap, index)?;
    if let Some(n) = ops::as_number(index).as_int() {
        return Ok(n);
    }
    if is_int(cx.heap, index)? {
        return match to_word(cx.heap, index)? {
            Some(n) => Ok(n),
            None => Err(cx.raise(Error::IntOverflow)),
        };
    }
    let given = ops::type_name(cx, index)?;
    Err(cx.raise(Error::StringIndex(given)))
}

/// `s[index]` of a `str`.
pub(crate) fn str_item(
    cx: &mut Context<'_, '_>,
    text: Value,
    index: Value,
) -> Result<Reply, Fault> {
    let len = length(cx, text)?;
    let index = str_index(cx, index)?;
    let mut job = Job::new(Op::Index, text, Value::NULL);
    job.start_walk(len, index)?;
    job.begin(cx)
}

/// The start, stop and step of a slice object.
fn parts(cx: &Context<'_, '_>, slice: Value) -> Result<[Value; 3], Fault> {
    let values = cx.heap.values(slice)?;
    let get = |n| values.get(n).ok_or(Fault::Corrupt);
    Ok([get(0)?, get(1)?, get(2)?])
}

/// `s[start:stop]` of a `str`, which has no steps.
pub(crate) fn str_slice(
    cx: &mut Context<'_, '_>,
    text: Value,
    slice: Value,
) -> Result<Reply, Fault> {
    let [start, stop, step] = parts(cx, slice)?;
    if step != Value::NONE && Some(step) != Value::int(1) {
        return Err(cx.raise(Error::SliceStep));
    }
    let len = length(cx, text)?;
    let start = match start {
        Value::NONE => 0,
        start => str_index(cx, start)?,
    };
    let mut job = Job::new(Op::Slice, text, Value::NULL);
    job.start_walk(len, start)?;
    if stop != Value::NONE {
        let stop = str_index(cx, stop)?;
        job.n[4] = stop.unsigned_abs().min(methods::BEYOND);
        job.n[5] = 1 | u32::from(stop < 0) << 1;
    }
    job.begin(cx)
}

/// The bounds of a slice of `len` bytes, which has no steps either. They are
/// cut as `mp_obj_slice_indices` does, and the end is not before the start.
pub(crate) fn byte_bounds(
    cx: &mut Context<'_, '_>,
    len: usize,
    slice: Value,
) -> Result<(usize, usize), Fault> {
    let [start, stop, step] = parts(cx, slice)?;
    let step = match step {
        Value::NONE => 1,
        step => word(cx, step)?,
    };
    if step == 0 {
        return Err(cx.raise(Error::SliceStepZero));
    }
    let size = i32::try_from(len).map_err(|_| Fault::Corrupt)?;
    let mut bound = |value: Value, otherwise: i32| -> Result<i32, Fault> {
        Ok(match value {
            Value::NONE => otherwise,
            value => {
                let n = word(cx, value)?;
                let n = if n < 0 { n.saturating_add(size) } else { n };
                n.clamp(0, size)
            }
        })
    };
    let start = bound(start, 0)?;
    let stop = bound(stop, size)?;
    if step != 1 {
        return Err(cx.raise(Error::SliceStep));
    }
    let start = usize::try_from(start).map_err(|_| Fault::Corrupt)?;
    let stop = usize::try_from(stop).map_err(|_| Fault::Corrupt)?;
    Ok((start, stop.max(start)))
}

/// `b[start:stop]` of `bytes` or of a `bytearray`, as new `bytes`, which the
/// job hands out as a `bytearray` for one.
pub(crate) fn bytes_slice(
    cx: &mut Context<'_, '_>,
    bytes: Value,
    slice: Value,
) -> Result<Reply, Fault> {
    let len = length(cx, bytes)?;
    let (start, stop) = byte_bounds(cx, len, slice)?;
    let count = stop - start;
    if count == 0 {
        return Ok(Reply::Value(string::new_bytes(cx.heap, b"")?));
    }
    let mut job = Job::new(Op::Fill, bytes, Value::NULL);
    job.filling(cx, Kind::Bytes, (bytes, start, count), count, Value::NULL)?;
    job.begin(cx)
}

/// The encoding that an argument names, `utf-8` without one.
fn encoding(cx: &mut Context<'_, '_>, name: Value) -> Result<u32, Fault> {
    if name.is_null() {
        return Ok(UTF_8);
    }
    let Some(Text::Str(text)) = string::text(cx.heap, name)? else {
        let given = ops::type_name(cx, name)?;
        return Err(cx.raise(Error::NotStr(given)));
    };
    match text {
        b"utf-8" | b"utf8" => Ok(UTF_8),
        b"ascii" => Ok(ASCII),
        _ => Err(cx.raise(Error::UnknownEncoding(name))),
    }
}

/// `str(source, name, errors)` and `bytes.decode`.
pub(crate) fn decode(
    cx: &mut Context<'_, '_>,
    source: Value,
    name: Value,
    errors: Value,
) -> Result<Job, Fault> {
    memoryview::refuse_unreadable(cx, source)?;
    if buffer(cx.heap, source)?.is_none() {
        return Err(cx.raise(Error::BufferRequired));
    }
    let mut job = Job::new(Op::Decode, source, errors);
    job.n[1] = encoding(cx, name)?;
    Ok(job)
}

/// `bytes(source, name)` and `str.encode` of a `str`.
pub(crate) fn encode(cx: &mut Context<'_, '_>, source: Value, name: Value) -> Result<Job, Fault> {
    let encoding = encoding(cx, name)?;
    let mut job = Job::new(Op::Decode, source, Value::NULL);
    // A `str` is UTF-8 already.
    if encoding == ASCII {
        job.n[1] = ASCII;
        job.n[3] = 1;
    } else {
        let len = length(cx, source)?;
        job.filling(cx, Kind::Bytes, (source, 0, len), len, Value::NULL)?;
    }
    Ok(job)
}

/// `len` of a `str`, which counts characters.
pub(crate) fn count(text: Value) -> Job {
    Job::new(Op::Count, text, Value::NULL)
}

/// `ord` of a `str` or `bytes`.
pub(crate) fn ord(cx: &mut Context<'_, '_>, value: Value) -> Result<Reply, Fault> {
    let Some(text) = string::text(cx.heap, value)? else {
        let given = ops::type_name(cx, value)?;
        return Err(cx.raise(Error::NotStr(given)));
    };
    let (bytes, len) = match text {
        // Four bytes are one character at most, so a longer text is wrong.
        Text::Str(bytes) if bytes.len() > 4 => (bytes, None),
        Text::Str(bytes) => {
            let chars = bytes.iter().filter(|&&b| !is_continuation(b)).count();
            (bytes, Some(chars))
        }
        Text::Bytes(bytes) => (bytes, Some(bytes.len())),
    };
    match len {
        Some(1) => {
            let code = match text {
                Text::Str(_) => code_point(bytes),
                Text::Bytes(_) => bytes.first().copied().map_or(0, u32::from),
            };
            let code = i32::try_from(code).ok().and_then(Value::int);
            code.map(Reply::Value).ok_or(Fault::Corrupt)
        }
        Some(len) => Err(cx.raise(Error::OrdLength(number(len)?))),
        None => {
            let mut job = count(value);
            job.n[2] = 1;
            job.begin(cx)
        }
    }
}

/// `chr(value)`.
pub(crate) fn chr(cx: &mut Context<'_, '_>, value: Value) -> Result<Value, Fault> {
    let code = u32::try_from(word(cx, value)?).ok();
    let Some(code) = code.filter(|&code| code < 0x11_0000) else {
        return Err(cx.raise(Error::CharRange));
    };
    // A surrogate is no character that a `str` can hold.
    let Some(char) = char::from_u32(code) else {
        return Err(cx.raise(Error::Raised(crate::object::UNICODE_ERROR)));
    };
    intern(cx, char.encode_utf8(&mut [0; 4]).as_bytes())
}

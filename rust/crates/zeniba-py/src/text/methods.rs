//! The methods of `str` and `bytes`: what each one checks before it starts a
//! [`Job`]. `scan.rs` has the steps of the jobs.
//!
//! They follow `py/objstr.c` of MicroPython. The first argument is the value
//! itself, which the caller has checked.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objstr.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014-2018 Paul Sokolovsky

use super::walk::{Search, is_continuation};
use super::{Job, Op, is_str, str_index};
use crate::class;
use crate::heap::{Kind, MAX_WORDS};
use crate::int::is_int;
use crate::number_builtins::word;
use crate::object;
use crate::ops::{self, Reply};
use crate::string::{self, Text, buffer};
use crate::{Context, Error, Fault, Value, bytearray, list, memoryview, names};

/// A bound, a width or a limit beyond any text of the largest arena, small
/// enough that the packed form of a bound fits a slot.
pub(super) const BEYOND: u32 = 1 << 24;

/// A `start` or `end` in one number: the magnitude, whether it is negative and
/// that it is there.
const fn packed(magnitude: u32, negative: bool) -> u32 {
    magnitude << 2 | (negative as u32) << 1 | 1
}

/// The bytes of the largest arena, which no length or position reaches.
const MAX_BYTES: usize = MAX_WORDS * 4;

// Every number that a job saves fits a slot. The largest are: a packed bound;
// a length or a position, below `MAX_BYTES`; the length that `repr` adds up,
// 4 bytes for each byte; and `BEYOND` for a bound, a width or a limit.
const _: () = {
    assert!(MAX_BYTES < BEYOND as usize);
    assert!(packed(BEYOND, true) <= Value::INT_MAX as u32);
    assert!(4 * MAX_BYTES <= Value::INT_MAX as usize);
};

// Flags of the jobs that need them.
/// A search or a split goes from the end.
pub(super) const BACK: u32 = 1;
/// `index` raises where `find` gives -1.
pub(super) const RAISES: u32 = 2;
/// Positions count characters.
pub(super) const CHARS: u32 = 4;

// Which characters `is...` asks for.
pub(crate) const SPACE: u32 = 0;
pub(crate) const ALPHA: u32 = 1;
pub(crate) const DIGIT: u32 = 2;
pub(crate) const UPPER: u32 = 3;
pub(crate) const LOWER: u32 = 4;

/// Which ends `strip` cuts.
pub(crate) const LEFT: u32 = 1;
pub(crate) const RIGHT: u32 = 2;

fn argument(args: &[Value], n: usize) -> Result<Value, Fault> {
    args.get(n).copied().ok_or(Fault::Corrupt)
}

fn length(cx: &Context<'_, '_>, value: Value) -> Result<usize, Fault> {
    Ok(buffer(cx.heap, value)?.ok_or(Fault::Corrupt)?.len())
}

fn slot(n: usize) -> Result<u32, Fault> {
    u32::try_from(n).map_err(|_| Fault::Corrupt)
}

fn raise_type(cx: &mut Context<'_, '_>, value: Value) -> Result<Fault, Fault> {
    let given = ops::type_name(cx, value)?;
    Ok(cx.raise(Error::NotStr(given)))
}

/// An argument has to be a `str` for a `str`, and `bytes` for `bytes`, as
/// `str_check_arg_type` has it.
fn check_kind(cx: &mut Context<'_, '_>, own: Value, arg: Value) -> Result<(), Fault> {
    let str = is_str(cx, own)?;
    match string::text(cx.heap, arg)? {
        Some(Text::Str(_)) if str => Ok(()),
        Some(Text::Bytes(_)) if !str => Ok(()),
        None if !str && bytearray::is(cx.heap, arg)? => Ok(()),
        _ if str => Err(raise_type(cx, arg)?),
        _ => {
            let given = ops::type_name(cx, arg)?;
            Err(cx.raise(Error::NotBytes(given)))
        }
    }
}

/// A start or end argument for a slot: the index, whether it is negative and
/// whether it is there.
fn bound(cx: &mut Context<'_, '_>, str: bool, arg: Option<Value>) -> Result<u32, Fault> {
    let Some(arg) = arg.filter(|&arg| arg != Value::NONE) else {
        return Ok(0);
    };
    let n = if str {
        str_index(cx, arg)?
    } else if ops::as_number(arg).as_int().is_some() || is_int(cx.heap, arg)? {
        word(cx, arg)?
    } else {
        // As `mp_get_index` has it.
        let given = ops::type_name(cx, arg)?;
        let class = names::BYTES;
        return Err(cx.raise(Error::IndexType { class, given }));
    };
    Ok(packed(n.unsigned_abs().min(BEYOND), n < 0))
}

/// A job over `text` between the arguments `start` and `end`, which are at
/// `args[2..]`. MicroPython converts `end` first for some methods.
fn bounded(
    cx: &mut Context<'_, '_>,
    op: Op,
    args: &[Value],
    needle: Value,
    end_first: bool,
) -> Result<Job, Fault> {
    let text = argument(args, 0)?;
    let str = is_str(cx, text)?;
    let mut job = Job::new(op, text, needle);
    job.n[5] = if str { CHARS } else { 0 };
    for at in if end_first { [3, 2] } else { [2, 3] } {
        let packed = bound(cx, str, args.get(at).copied())?;
        *job.n.get_mut(at + 4).ok_or(Fault::Corrupt)? = packed;
    }
    Ok(job)
}

/// `find`, `rfind`, `index` and `rindex`.
pub(crate) fn find(
    cx: &mut Context<'_, '_>,
    args: &[Value],
    back: bool,
    raises: bool,
) -> Result<Reply, Fault> {
    let (text, mut needle) = (argument(args, 0)?, argument(args, 1)?);
    // `bytes` also looks for a number, or for the value of an instance.
    needle = class::native_part(cx.heap, needle)?;
    let number = ops::as_number(needle).as_int();
    if !is_str(cx, text)? && (number.is_some() || is_int(cx.heap, needle)?) {
        // One that is no machine word is an overflow.
        let Ok(byte) = u8::try_from(word(cx, needle)?) else {
            return Err(cx.raise(Error::ByteRange));
        };
        needle = string::new_bytes(cx.heap, &[byte])?;
    } else {
        check_kind(cx, text, needle)?;
    }
    let mut job = bounded(cx, Op::Find, args, needle, false)?;
    job.n[5] |= if back { BACK } else { 0 } | if raises { RAISES } else { 0 };
    job.begin(cx)
}

/// `count`.
pub(crate) fn occurrences(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let (text, needle) = (argument(args, 0)?, argument(args, 1)?);
    check_kind(cx, text, needle)?;
    bounded(cx, Op::Occurrences, args, needle, false)?.begin(cx)
}

/// `startswith` and `endswith`. A prefix is checked when its turn comes.
pub(crate) fn affix(cx: &mut Context<'_, '_>, args: &[Value], ends: bool) -> Result<Reply, Fault> {
    let prefix = argument(args, 1)?;
    let mut job = bounded(cx, Op::Affix, args, prefix, true)?;
    job.n[5] |= if ends { BACK } else { 0 };
    job.begin(cx)
}

/// The `is...` tests.
pub(crate) fn is_all(cx: &mut Context<'_, '_>, args: &[Value], kind: u32) -> Result<Reply, Fault> {
    let mut job = Job::new(Op::Is, argument(args, 0)?, Value::NULL);
    job.n[1] = kind;
    job.begin(cx)
}

/// `strip`, `lstrip` and `rstrip`, by characters of a `str`.
pub(crate) fn strip(cx: &mut Context<'_, '_>, args: &[Value], ends: u32) -> Result<Reply, Fault> {
    let text = argument(args, 0)?;
    let chars = match args.get(1) {
        Some(&chars) => {
            check_kind(cx, text, chars)?;
            chars
        }
        None => Value::NONE,
    };
    let mut job = Job::new(Op::Strip, text, chars);
    job.n[1] = slot(length(cx, text)?)?;
    job.n[5] = ends | if is_str(cx, text)? { CHARS } else { 0 };
    job.begin(cx)
}

/// `upper` and `lower`, which change ASCII only.
pub(crate) fn case(cx: &mut Context<'_, '_>, args: &[Value], upper: bool) -> Result<Reply, Fault> {
    let mut job = Job::new(Op::Case, argument(args, 0)?, Value::NULL);
    job.n[1] = u32::from(upper);
    job.begin(cx)
}

/// `center(width)`.
pub(crate) fn center(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let width = argument(args, 1)?;
    // A negative width is a huge one in MicroPython, which no arena holds.
    let width = u32::try_from(word(cx, width)?).map_err(|_| Fault::NoSpace)?;
    let mut job = Job::new(Op::Center, argument(args, 0)?, Value::NULL);
    job.n[2] = width.min(BEYOND);
    job.begin(cx)
}

/// `split` and `rsplit` with a count.
pub(crate) fn split(cx: &mut Context<'_, '_>, args: &[Value], back: bool) -> Result<Reply, Fault> {
    let text = argument(args, 0)?;
    let sep = args.get(1).copied().unwrap_or(Value::NONE);
    let mut splits = match args.get(2) {
        Some(&splits) => u32::try_from(word(cx, splits)?).ok(),
        None => None,
    };
    // Without a limit it does not matter from which side.
    let back = back && splits.is_some();
    if sep == Value::NONE {
        if back {
            return Err(cx.raise(Error::RsplitNone));
        }
    } else {
        check_kind(cx, text, sep)?;
        if length(cx, sep)? == 0 {
            return Err(cx.raise(Error::EmptySeparator));
        }
    }
    splits = splits.map(|n| n.min(BEYOND));
    let len = length(cx, text)?;
    let result = list::new_list(cx.heap, &[])?;
    let mut job = Job::new(Op::Split, text, sep);
    job.v[2] = result;
    job.n[3] = splits.unwrap_or(BEYOND);
    job.n[4] = if back { BACK } else { 0 };
    if sep != Value::NONE {
        if back {
            job.n[0] = slot(len)?;
            job.phase = super::scan::SPLIT_BACK;
            let sep_len = length(cx, sep)?;
            if let Some(search) = Search::new(0, len, sep_len, true) {
                job.n[1] = slot(search.at)?;
            } else {
                job.n[2] = BEYOND;
            }
        } else {
            job.phase = super::scan::SPLIT_AT;
        }
    }
    job.begin(cx)
}

/// `splitlines(keepends)`.
pub(crate) fn lines(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let keep = match args.get(1) {
        Some(&keep) => ops::truth(cx, keep)?,
        None => false,
    };
    let result = list::new_list(cx.heap, &[])?;
    let mut job = Job::new(Op::Lines, argument(args, 0)?, Value::NULL);
    job.v[2] = result;
    job.n[3] = u32::from(keep);
    job.begin(cx)
}

/// `partition` and `rpartition`.
pub(crate) fn partition(
    cx: &mut Context<'_, '_>,
    args: &[Value],
    back: bool,
) -> Result<Reply, Fault> {
    let (text, sep) = (argument(args, 0)?, argument(args, 1)?);
    check_kind(cx, text, sep)?;
    let (len, sep_len) = (length(cx, text)?, length(cx, sep)?);
    if sep_len == 0 {
        return Err(cx.raise(Error::EmptySeparator));
    }
    let mut job = Job::new(Op::Partition, text, sep);
    job.n[4] = u32::from(back);
    match Search::new(0, len, sep_len, back) {
        Some(search) => job.n[0] = slot(search.at)?,
        None => job.phase = super::scan::PARTITION_MISS,
    }
    job.begin(cx)
}

/// `replace(old, new, count)`.
pub(crate) fn replace(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let text = argument(args, 0)?;
    let max = match args.get(3) {
        Some(&max) => match word(cx, max)? {
            0 => return Ok(Reply::Value(text)),
            max => u32::try_from(max).map_or(BEYOND, |n| n.min(BEYOND)),
        },
        None => BEYOND,
    };
    let (old, new) = (argument(args, 1)?, argument(args, 2)?);
    check_kind(cx, text, old)?;
    check_kind(cx, text, new)?;
    if length(cx, old)? > length(cx, text)? {
        return Ok(Reply::Value(text));
    }
    let mut job = Job::new(Op::Replace, text, old);
    job.v[2] = new;
    job.n[2] = max;
    // An empty `old` is found in front of each character, and one is taken at
    // once: in front of the first.
    if length(cx, old)? == 0 {
        job.n[3] = 1;
    }
    job.begin(cx)
}

/// `hex(sep)` of `bytes`.
pub(crate) fn hex(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let source = argument(args, 0)?;
    memoryview::refuse_unreadable(cx, source)?;
    if length(cx, source)? == 0 {
        return Ok(Reply::Value(names::EMPTY));
    }
    let mut job = Job::new(Op::Hex, source, Value::NULL);
    if let Some(&sep) = args.get(1) {
        let first = match string::text(cx.heap, sep)? {
            Some(Text::Str(text) | Text::Bytes(text)) => Some(text.first().copied()),
            None => None,
        };
        let Some(first) = first else {
            return Err(raise_type(cx, sep)?);
        };
        // A part of a character would make no `str`.
        let Some(first) = first.filter(u8::is_ascii) else {
            return Err(cx.raise(Error::Raised(crate::object::VALUE_ERROR)));
        };
        job.n[1] = 1;
        job.n[2] = u32::from(first);
    }
    job.begin(cx)
}

/// `bytes.fromhex(data)`, whose first argument is the class.
pub(crate) fn from_hex(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Reply, Fault> {
    let source = argument(args, 1)?;
    memoryview::refuse_unreadable(cx, source)?;
    let Some(len) = buffer(cx.heap, source)?.map(<[u8]>::len) else {
        return Err(cx.raise(Error::BufferRequired));
    };
    let mut job = Job::new(Op::Unhex, source, Value::NULL);
    job.v[2] = cx.heap.alloc_bytes_uninit(Kind::Bytes, len / 2)?;
    // The class says what comes out, not the source.
    job.mutable = argument(args, 0)? == object::BYTEARRAY_TYPE;
    Ok(match job.run_step(cx)? {
        Some(value) => Reply::Value(value),
        None => Reply::Text(job),
    })
}

/// The characters of `text`, which `count` and `center` count.
pub(super) fn characters(text: &[u8]) -> usize {
    text.iter().filter(|&&b| !is_continuation(b)).count()
}

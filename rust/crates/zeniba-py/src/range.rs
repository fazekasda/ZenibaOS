//! `range`: its block holds start, stop and step, and its items are computed.
//! Lengths and items are exact where MicroPython's 32 bit arithmetic wraps.

// The rules follow `objrange.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objrange.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use crate::heap::{Heap, Kind};
use crate::number_builtins::word;
use crate::object::Builtin;
use crate::{Context, Error, Fault, Value, builtins, int, names, seq};

const RAW_WORDS: usize = 3;

pub(crate) static RANGE: Builtin = Builtin {
    name: names::RANGE,
    owner: Value::NULL,
    min: 1,
    max: 3,
    function: new_range,
};

fn new_range(cx: &mut Context<'_, '_>, args: &[Value]) -> Result<Value, Fault> {
    let (start, stop, step) = match *args {
        [stop] => (0, word(cx, stop)?, 1),
        [start, stop] => (word(cx, start)?, word(cx, stop)?, 1),
        [start, stop, step] => (word(cx, start)?, word(cx, stop)?, word(cx, step)?),
        _ => return Err(Fault::Corrupt),
    };
    if step == 0 {
        return Err(cx.raise(Error::ZeroStep));
    }
    make(cx.heap, [start, stop, step])
}

fn make(heap: &mut Heap<'_>, parts: [i32; RAW_WORDS]) -> Result<Value, Fault> {
    let range = heap.alloc(Kind::Range, RAW_WORDS)?;
    for (word, part) in heap.raw_mut(range)?.iter_mut().zip(parts) {
        *word = part.cast_unsigned();
    }
    Ok(range)
}

/// Start, stop and step.
pub(crate) fn parts(heap: &Heap<'_>, range: Value) -> Result<[i32; 3], Fault> {
    if heap.kind(range)? != Kind::Range {
        return Err(Fault::Corrupt);
    }
    match *heap.payload(range)? {
        [start, stop, step] if step != 0 => Ok([
            start.cast_signed(),
            stop.cast_signed(),
            step.cast_signed(),
        ]),
        _ => Err(Fault::Corrupt),
    }
}

/// The number of items, below `2^32`.
pub(crate) fn len(heap: &Heap<'_>, range: Value) -> Result<i64, Fault> {
    let [start, stop, step] = parts(heap, range)?.map(i64::from);
    let span = match step > 0 {
        true => stop - start,
        false => start - stop,
    };
    Ok(match span > 0 {
        true => (span - 1) / step.abs() + 1,
        false => 0,
    })
}

/// Item `at`, which the range has.
fn item_at(heap: &mut Heap<'_>, range: Value, at: i64) -> Result<Value, Fault> {
    let [start, _, step] = parts(heap, range)?.map(i64::from);
    int::from_i64(heap, start + at * step)
}

/// The item at a position of a walk, `None` from the end on.
pub(crate) fn next(
    cx: &mut Context<'_, '_>,
    range: Value,
    position: u32,
) -> Result<Option<(Value, u32)>, Fault> {
    let at = i64::from(position);
    if at >= len(cx.heap, range)? {
        return Ok(None);
    }
    // A position is kept as a small integer. A walk over more items than that
    // ends in an error.
    let after = position + 1;
    if Value::int(after.cast_signed()).is_none() {
        return Err(cx.raise(Error::IntOverflow));
    }
    Ok(Some((item_at(cx.heap, range, at)?, after)))
}

/// `range[index]` for an index that is a machine word, `None` out of range.
pub(crate) fn get(heap: &mut Heap<'_>, range: Value, index: i32) -> Result<Option<Value>, Fault> {
    let len = len(heap, range)?;
    let at = match index < 0 {
        true => len + i64::from(index),
        false => i64::from(index),
    };
    match (0..len).contains(&at) {
        true => item_at(heap, range, at).map(Some),
        false => Ok(None),
    }
}

/// `range[slice]`, which is a range.
pub(crate) fn slice(
    cx: &mut Context<'_, '_>,
    range: Value,
    slice: Value,
) -> Result<Value, Fault> {
    let [start, _, step] = parts(cx.heap, range)?.map(i64::from);
    let len = len(cx.heap, range)?;
    let (from, to, by) = seq::indices(cx, slice, len)?;
    let part = |n: Option<i64>| n.and_then(|n| i32::try_from(n).ok());
    let (Some(start), Some(stop), Some(step)) = (
        part(from.checked_mul(step).and_then(|n| n.checked_add(start))),
        part(to.checked_mul(step).and_then(|n| n.checked_add(start))),
        part(i64::from(by).checked_mul(step)),
    ) else {
        return Err(cx.raise(Error::IntOverflow));
    };
    make(cx.heap, [start, stop, step])
}

/// What `print` writes.
pub(crate) fn print(cx: &mut Context<'_, '_>, range: Value) -> Result<(), Fault> {
    let [start, stop, step] = parts(cx.heap, range)?;
    cx.host.write(b"range(");
    for (n, part) in [start, stop, step].into_iter().enumerate() {
        if n == 2 && step == 1 {
            break;
        }
        if n != 0 {
            cx.host.write(b", ");
        }
        builtins::write_decimal(cx, part)?;
    }
    cx.host.write(b")");
    Ok(())
}

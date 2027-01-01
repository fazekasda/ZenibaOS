//! What lists and tuples do with many items at once: copy, repeat, join,
//! replace a slice, reverse. Each is a [`Job`] that writes a bounded number of
//! items a step.
//!
//! A job that is short is done at once. A longer one runs in the frame
//! `SEQ_JOB` from its first item on. That frame calls no Python, allocates
//! nothing and takes no exception from outside, so no program sees a list that
//! is half moved. The blocks that the job needs are made before its first item.

// The slice bounds follow `mp_obj_slice_indices` of `objslice.c` and
// `mp_seq_extract_slice` of `sequence.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objslice.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/sequence.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

use crate::heap::{Heap, Kind};
use crate::number_builtins::word;
use crate::{Context, Error, Fault, Reply, Value, list};

/// The most items that one step writes.
const PIECE: usize = 4096;
/// The items that are moved between two blocks at once.
const CHUNK: usize = 32;

/// The slots that a job is kept in.
pub(crate) const SLOTS: usize = 13;

/// Item `k` of the new block is item `a + k * b` of the base, modulo `c` if
/// that is not zero.
const STRIDE: u8 = 0;
/// The new block is the base up to `a`, the `c` new items, then the base from
/// `b` up to its length `d`, and `NULL` after that.
const SPLICE: u8 = 1;
/// As [`SPLICE`], in the base itself.
const MOVE: u8 = 2;
/// The first `d` items of the base swap places.
const REVERSE: u8 = 3;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Job {
    mode: u8,
    /// The new item is `source` itself, and `c` is 1.
    single: bool,
    /// The block that is read.
    base: Value,
    /// The block of the new items, or the one new item.
    source: Value,
    /// The block that is written, `NULL` when that is the base.
    dest: Value,
    /// The list that gets the block and the length, `NULL` for a tuple.
    list: Value,
    /// What the job gives.
    result: Value,
    a: i32,
    b: i32,
    c: i32,
    d: i32,
    /// The length of the list afterwards.
    len: i32,
    done: u32,
}

impl Job {
    const EMPTY: Self = Self {
        mode: STRIDE,
        single: false,
        base: Value::NULL,
        source: Value::NULL,
        dest: Value::NULL,
        list: Value::NULL,
        result: Value::NONE,
        a: 0,
        b: 0,
        c: 0,
        d: 0,
        len: 0,
        done: 0,
    };

    pub(crate) fn save(&self) -> Result<[Value; SLOTS], Fault> {
        let n = |n: i32| Value::int(n).ok_or(Fault::Corrupt);
        let done = i32::try_from(self.done).map_err(|_| Fault::Corrupt)?;
        Ok([
            n(i32::from(self.mode) | i32::from(self.single) << 4)?,
            self.base,
            self.source,
            self.dest,
            self.list,
            self.result,
            n(self.a)?,
            n(self.b)?,
            n(self.c)?,
            n(self.d)?,
            n(self.len)?,
            n(done)?,
            Value::NULL,
        ])
    }

    pub(crate) fn load(slots: &[Value; SLOTS]) -> Result<Self, Fault> {
        let &[
            mode,
            base,
            source,
            dest,
            list,
            result,
            a,
            b,
            c,
            d,
            len,
            done,
            _,
        ] = slots;
        let n = |value: Value| value.as_int().ok_or(Fault::Corrupt);
        let mode = n(mode)?;
        Ok(Self {
            mode: (mode & 0xf) as u8,
            single: mode >> 4 != 0,
            base,
            source,
            dest,
            list,
            result,
            a: n(a)?,
            b: n(b)?,
            c: n(c)?,
            d: n(d)?,
            len: n(len)?,
            done: u32::try_from(n(done)?).map_err(|_| Fault::Corrupt)?,
        })
    }

    /// The items that the whole job writes.
    fn total(&self, heap: &Heap<'_>) -> Result<usize, Fault> {
        Ok(match self.mode {
            STRIDE | SPLICE => heap.payload_len(self.dest)?,
            MOVE => {
                let (tail, cleared) = self.move_parts()?;
                tail + size(self.c)? + cleared
            }
            REVERSE => size(self.d)? / 2,
            _ => return Err(Fault::Corrupt),
        })
    }

    /// The items behind the slice that have to move, and the ones that are
    /// left over at the end.
    fn move_parts(&self) -> Result<(usize, usize), Fault> {
        let (lo, hi, m, len) = (size(self.a)?, size(self.b)?, size(self.c)?, size(self.d)?);
        let tail = match lo + m == hi {
            true => 0,
            false => len.checked_sub(hi).ok_or(Fault::Corrupt)?,
        };
        Ok((tail, len.saturating_sub(size(self.len)?)))
    }

    /// New item `k`.
    fn new_item(&self, heap: &Heap<'_>, k: usize) -> Result<Value, Fault> {
        match self.single {
            true => Ok(self.source),
            false => read(heap, self.source, k),
        }
    }

    /// Item `k` of the block that [`STRIDE`] or [`SPLICE`] makes.
    fn item(&self, heap: &Heap<'_>, k: usize) -> Result<Value, Fault> {
        if self.mode == STRIDE {
            let at = i64::from(self.a) + i64::from(self.b) * k as i64;
            let at = match self.c {
                0 => at,
                wrap => at.rem_euclid(i64::from(wrap)),
            };
            let at = usize::try_from(at).map_err(|_| Fault::Corrupt)?;
            return read(heap, self.base, at);
        }
        let (lo, hi, m, len) = (size(self.a)?, size(self.b)?, size(self.c)?, size(self.d)?);
        if k < lo {
            read(heap, self.base, k)
        } else if k < lo + m {
            self.new_item(heap, k - lo)
        } else if k < size(self.len)? {
            let at = hi + (k - lo - m);
            match at < len {
                true => read(heap, self.base, at),
                false => Err(Fault::Corrupt),
            }
        } else {
            Ok(Value::NULL)
        }
    }

    /// Writes up to `count` items. `Some` is the result.
    fn step(&mut self, heap: &mut Heap<'_>, count: usize) -> Result<Option<Value>, Fault> {
        let total = self.total(heap)?;
        let end = total.min(self.done as usize + count);
        match self.mode {
            STRIDE | SPLICE => {
                let mut at = self.done as usize;
                let mut chunk = [Value::NULL; CHUNK];
                while at < end {
                    let n = CHUNK.min(end - at);
                    let part = chunk.get_mut(..n).ok_or(Fault::Corrupt)?;
                    for (k, slot) in part.iter_mut().enumerate() {
                        *slot = self.item(heap, at + k)?;
                    }
                    heap.fill(self.dest, part)?;
                    at += n;
                }
            }
            MOVE => {
                let (lo, hi, m) = (size(self.a)?, size(self.b)?, size(self.c)?);
                let (tail, _) = self.move_parts()?;
                for k in self.done as usize..end {
                    if k < tail {
                        // From the far end when the items move up, so that
                        // none is written over before it has moved.
                        let n = match lo + m > hi {
                            true => tail - 1 - k,
                            false => k,
                        };
                        let value = read(heap, self.base, hi + n)?;
                        put(heap, self.base, lo + m + n, value)?;
                    } else if k < tail + m {
                        let value = self.new_item(heap, k - tail)?;
                        put(heap, self.base, lo + (k - tail), value)?;
                    } else {
                        let at = size(self.len)? + (k - tail - m);
                        put(heap, self.base, at, Value::NULL)?;
                    }
                }
            }
            REVERSE => {
                let len = size(self.d)?;
                for k in self.done as usize..end {
                    let other = len.checked_sub(k + 1).ok_or(Fault::Corrupt)?;
                    let (first, last) = (read(heap, self.base, k)?, read(heap, self.base, other)?);
                    put(heap, self.base, k, last)?;
                    put(heap, self.base, other, first)?;
                }
            }
            _ => return Err(Fault::Corrupt),
        }
        self.done = u32::try_from(end).map_err(|_| Fault::Corrupt)?;
        if end < total {
            return Ok(None);
        }
        self.finish(heap)?;
        Ok(Some(self.result))
    }

    fn finish(&self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        if self.list.is_null() {
            return Ok(());
        }
        if !self.dest.is_null() {
            let old = list::items(heap, self.list)?;
            list::set_items(heap, self.list, self.dest)?;
            // The list alone held its old block.
            if !old.is_null() && old != self.dest {
                heap.free(old)?;
            }
        }
        // A list that is three quarters empty gives half of its room back.
        if self.mode == MOVE && self.len < self.d {
            let room = heap.values(self.base)?.len();
            if room > list::MIN_CAPACITY && room / 4 >= size(self.len)? {
                heap.shrink(self.base, room / 2)?;
            }
        }
        list::set_len(heap, self.list, size(self.len)?)
    }

    /// Runs some of a job that a frame holds.
    pub(crate) fn advance(&mut self, cx: &mut Context<'_, '_>) -> Result<Option<Value>, Fault> {
        let before = self.done;
        let result = self.step(cx.heap, PIECE)?;
        cx.charge((self.done - before) as usize);
        Ok(result)
    }

    /// Does a short job now. A longer one is for a frame.
    fn begin(mut self, cx: &mut Context<'_, '_>) -> Result<Reply, Fault> {
        if self.total(cx.heap)? > PIECE {
            return Ok(Reply::Seq(self));
        }
        let result = self.advance(cx)?.ok_or(Fault::Corrupt)?;
        Ok(Reply::Value(result))
    }
}

/// A number of items as a slot keeps it.
fn number(n: usize) -> Result<i32, Fault> {
    // More do not fit the arena.
    i32::try_from(n)
        .ok()
        .filter(|&n| Value::int(n).is_some())
        .ok_or(Fault::NoSpace)
}

fn size(n: i32) -> Result<usize, Fault> {
    usize::try_from(n).map_err(|_| Fault::Corrupt)
}

fn read(heap: &Heap<'_>, block: Value, at: usize) -> Result<Value, Fault> {
    heap.values(block)?.get(at).ok_or(Fault::Corrupt)
}

fn put(heap: &mut Heap<'_>, block: Value, at: usize, value: Value) -> Result<(), Fault> {
    match heap.values_mut(block)?.set(at, value) {
        true => Ok(()),
        false => Err(Fault::Corrupt),
    }
}

/// The block and the number of the items of a tuple or list, `None` for any
/// other value. The block of an empty one may be `NULL` or `()`.
pub(crate) fn items(heap: &Heap<'_>, value: Value) -> Result<Option<(Value, usize)>, Fault> {
    if value == Value::EMPTY_TUPLE {
        return Ok(Some((value, 0)));
    }
    if !value.is_reference() {
        return Ok(None);
    }
    Ok(match heap.kind(value)? {
        Kind::Tuple => Some((value, heap.values(value)?.len())),
        Kind::List => Some((list::items(heap, value)?, list::len(heap, value)?)),
        _ => None,
    })
}

/// A new tuple or list, with the block that the job writes `count` items into.
fn new_sequence(
    heap: &mut Heap<'_>,
    job: &mut Job,
    tuple: bool,
    count: usize,
) -> Result<(), Fault> {
    job.len = number(count)?;
    if count == 0 {
        job.result = match tuple {
            true => Value::EMPTY_TUPLE,
            false => list::new_list(heap, &[])?,
        };
        return Ok(());
    }
    if tuple {
        job.dest = heap.alloc_filling(Kind::Tuple, count)?;
        job.result = job.dest;
    } else {
        job.list = list::new_list(heap, &[])?;
        job.dest = heap.alloc_filling(Kind::Values, count)?;
        job.result = job.list;
    }
    Ok(())
}

/// A new tuple or list of `count` items of a block: from `start` on, `step`
/// apart, and around again after `wrap` items if that is not zero.
fn stride(
    cx: &mut Context<'_, '_>,
    tuple: bool,
    block: Value,
    (start, step, wrap): (i32, i32, i32),
    count: usize,
) -> Result<Reply, Fault> {
    let mut job = Job {
        base: block,
        a: start,
        b: step,
        c: wrap,
        ..Job::EMPTY
    };
    new_sequence(cx.heap, &mut job, tuple, count)?;
    match count {
        0 => Ok(Reply::Value(job.result)),
        _ => job.begin(cx),
    }
}

/// A new tuple or list of the items of a tuple or list, from `start` on.
pub(crate) fn copy(
    cx: &mut Context<'_, '_>,
    tuple: bool,
    source: Value,
    start: usize,
    count: usize,
) -> Result<Reply, Fault> {
    let (block, _) = items(cx.heap, source)?.ok_or(Fault::Corrupt)?;
    stride(cx, tuple, block, (number(start)?, 1, 0), count)
}

/// `sequence * times`.
pub(crate) fn repeat(
    cx: &mut Context<'_, '_>,
    tuple: bool,
    source: Value,
    times: i32,
) -> Result<Reply, Fault> {
    let (block, len) = items(cx.heap, source)?.ok_or(Fault::Corrupt)?;
    let count = len
        .checked_mul(usize::try_from(times).unwrap_or(0))
        .ok_or(Fault::NoSpace)?;
    stride(cx, tuple, block, (0, 1, number(len)?), count)
}

/// `left + right`, two tuples or two lists.
pub(crate) fn join(
    cx: &mut Context<'_, '_>,
    tuple: bool,
    left: Value,
    right: Value,
) -> Result<Reply, Fault> {
    let (base, len) = items(cx.heap, left)?.ok_or(Fault::Corrupt)?;
    let (source, more) = items(cx.heap, right)?.ok_or(Fault::Corrupt)?;
    let count = len.checked_add(more).ok_or(Fault::NoSpace)?;
    let mut job = Job {
        mode: SPLICE,
        base,
        source,
        a: number(len)?,
        b: number(len)?,
        c: number(more)?,
        d: number(len)?,
        ..Job::EMPTY
    };
    new_sequence(cx.heap, &mut job, tuple, count)?;
    match count {
        0 => Ok(Reply::Value(job.result)),
        _ => job.begin(cx),
    }
}

/// What goes into a slice of a list.
#[derive(Clone, Copy)]
pub(crate) enum New {
    /// The items of a tuple or list, or nothing for `()`.
    Items(Value),
    One(Value),
}

/// Replaces the items from `lo` to `hi` of a list, and gives `result`. A list
/// that has no room moves to a block of twice the size.
pub(crate) fn splice(
    cx: &mut Context<'_, '_>,
    list: Value,
    lo: usize,
    hi: usize,
    new: New,
    result: Value,
) -> Result<Reply, Fault> {
    let len = list::len(cx.heap, list)?;
    let base = list::items(cx.heap, list)?;
    let (source, count, single) = match new {
        New::One(value) => (value, 1, true),
        New::Items(value) => {
            let (block, count) = items(cx.heap, value)?.ok_or(Fault::Corrupt)?;
            (block, count, false)
        }
    };
    if lo > hi || hi > len {
        return Err(Fault::Corrupt);
    }
    let after = (len - (hi - lo)).checked_add(count).ok_or(Fault::NoSpace)?;
    let room = match base.is_null() {
        true => 0,
        false => cx.heap.values(base)?.len(),
    };
    let mut job = Job {
        mode: MOVE,
        single,
        base,
        source,
        list,
        result,
        a: number(lo)?,
        b: number(hi)?,
        c: number(count)?,
        d: number(len)?,
        len: number(after)?,
        ..Job::EMPTY
    };
    // A list that goes into itself is read while it moves, except at its end.
    let overlaps = !single && count != 0 && source == base && lo != len;
    if after > room || overlaps {
        let size = match after > room {
            true => after.max(room.saturating_mul(2)).max(list::MIN_CAPACITY),
            false => room,
        };
        job.mode = SPLICE;
        job.dest = cx.heap.alloc_filling(Kind::Values, size)?;
    }
    job.begin(cx)
}

/// `list.reverse()`.
pub(crate) fn reverse(cx: &mut Context<'_, '_>, list: Value) -> Result<Reply, Fault> {
    let len = list::len(cx.heap, list)?;
    let job = Job {
        mode: REVERSE,
        base: list::items(cx.heap, list)?,
        list,
        d: number(len)?,
        len: number(len)?,
        ..Job::EMPTY
    };
    job.begin(cx)
}

/// The places of a slice in a sequence of `len` items.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Bounds {
    /// The first place. With no places it is where a slice with step 1 takes
    /// new items.
    pub(crate) start: usize,
    pub(crate) step: i32,
    pub(crate) count: usize,
}

/// Start, stop and step of a slice object in a sequence of `len` items, as
/// `mp_obj_slice_indices`.
pub(crate) fn indices(
    cx: &mut Context<'_, '_>,
    slice: Value,
    len: i64,
) -> Result<(i64, i64, i32), Fault> {
    let values = cx.heap.values(slice)?;
    let (Some(start), Some(stop), Some(step)) = (values.get(0), values.get(1), values.get(2))
    else {
        return Err(Fault::Corrupt);
    };
    let step = match step {
        Value::NONE => 1,
        step => word(cx, step)?,
    };
    if step == 0 {
        return Err(cx.raise(Error::SliceStepZero));
    }
    let (low, high) = match step > 0 {
        true => (0, len),
        false => (-1, len - 1),
    };
    let mut place = |value: Value, otherwise: i64| -> Result<i64, Fault> {
        Ok(match value {
            Value::NONE => otherwise,
            value => {
                let n = i64::from(word(cx, value)?);
                let n = if n < 0 { n + len } else { n };
                // `high` is below `low` for a length below zero, which
                // `slice.indices` takes.
                n.max(low).min(high)
            }
        })
    };
    let (first, last) = match step > 0 {
        true => (low, high),
        false => (high, low),
    };
    Ok((place(start, first)?, place(stop, last)?, step))
}

/// The places that a slice takes, as `mp_seq_extract_slice`.
pub(crate) fn bounds(cx: &mut Context<'_, '_>, slice: Value, len: usize) -> Result<Bounds, Fault> {
    let len = i64::try_from(len).map_err(|_| Fault::Corrupt)?;
    let (start, stop, step) = indices(cx, slice, len)?;
    let by = i64::from(step);
    let span = match by > 0 {
        true => stop - start,
        false => start - stop,
    };
    let count = match span > 0 {
        true => (span - 1) / by.abs() + 1,
        false => 0,
    };
    Ok(Bounds {
        // Nothing is left of a start before the first item.
        start: usize::try_from(start.max(0)).map_err(|_| Fault::Corrupt)?,
        step,
        count: usize::try_from(count).map_err(|_| Fault::Corrupt)?,
    })
}

/// `sequence[slice]` of a tuple or list, of its own kind.
pub(crate) fn slice(
    cx: &mut Context<'_, '_>,
    tuple: bool,
    sequence: Value,
    slice: Value,
) -> Result<Reply, Fault> {
    let (block, len) = items(cx.heap, sequence)?.ok_or(Fault::Corrupt)?;
    let bounds = bounds(cx, slice, len)?;
    // A step longer than the sequence takes one item, like any other such.
    let longest = number(len)?.saturating_add(1);
    let step = bounds.step.clamp(-longest, longest);
    stride(
        cx,
        tuple,
        block,
        (number(bounds.start)?, step, 0),
        bounds.count,
    )
}

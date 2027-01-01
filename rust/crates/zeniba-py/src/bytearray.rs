//! `bytearray`: a small block with the length, and a `bytes` block that holds
//! the data and has room to grow, as `list` has it. The identity of a
//! `bytearray` stays when its data moves.
//!
//! What a method does with the bytes is the business of `text`, whose jobs
//! read a `bytearray` like `bytes`. What they make is `bytes`, which
//! [`own`] hands out as a `bytearray`. This module has the storage and what
//! changes a `bytearray`, as `py/objarray.c` of MicroPython.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objarray.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014 Paul Sokolovsky

use crate::class;
use crate::heap::{Heap, Kind, MAX_WORDS};
use crate::int::{self, is_int};
use crate::ops::{self, Reply};
use crate::text::{self, Job, Op};
use crate::{Context, Error, Fault, Value, memoryview};

/// Raw word: the length. Value: the block of data, `NULL` without room.
pub(crate) const RAW_WORDS: usize = 1;
const DATA: usize = 0;
/// The room that the first [`append`] makes.
const MIN_ROOM: usize = 8;

/// The bytes of the largest arena, which no length reaches.
const MAX_BYTES: usize = MAX_WORDS * 4;
// The numbers of a splice: lengths and positions of at most `MAX_BYTES`.
const _: () = assert!(MAX_BYTES <= Value::INT_MAX as usize);

// What a splice gives when it is done.
/// `None`, as `extend`.
pub(crate) const GIVES_NONE: u32 = 0;
/// The `bytearray`, as `+=`.
pub(crate) const GIVES_TARGET: u32 = 1;

pub(crate) fn is(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && heap.kind(value)? == Kind::ByteArray)
}

/// A `bytearray` without data.
pub(crate) fn empty(heap: &mut Heap<'_>) -> Result<Value, Fault> {
    heap.alloc(Kind::ByteArray, RAW_WORDS + 1)
}

/// A `bytearray` of all of `block`, a `bytes` block that nothing else refers
/// to.
pub(crate) fn wrap(heap: &mut Heap<'_>, block: Value) -> Result<Value, Fault> {
    let len = heap.bytes(block)?.len();
    let array = empty(heap)?;
    set_data(heap, array, block)?;
    set_len(heap, array, len)?;
    Ok(array)
}

/// [`wrap`] for a `bytes` block, any other value as it is.
pub(crate) fn own(heap: &mut Heap<'_>, value: Value) -> Result<Value, Fault> {
    match value.is_reference() && heap.kind(value)? == Kind::Bytes {
        true => wrap(heap, value),
        false => Ok(value),
    }
}

pub(crate) fn len(heap: &Heap<'_>, array: Value) -> Result<usize, Fault> {
    let &len = heap.payload(array)?.first().ok_or(Fault::Corrupt)?;
    Ok(len as usize)
}

/// The block of data, `NULL` without one.
pub(crate) fn data(heap: &Heap<'_>, array: Value) -> Result<Value, Fault> {
    heap.values(array)?.get(DATA).ok_or(Fault::Corrupt)
}

pub(crate) fn contents<'a>(heap: &'a Heap<'_>, array: Value) -> Result<&'a [u8], Fault> {
    let (block, len) = (data(heap, array)?, len(heap, array)?);
    if block.is_null() {
        return Ok(&[]);
    }
    heap.bytes(block)?.get(..len).ok_or(Fault::Corrupt)
}

/// [`contents`], to change.
pub(crate) fn contents_mut<'a>(
    heap: &'a mut Heap<'_>,
    array: Value,
) -> Result<&'a mut [u8], Fault> {
    let (block, len) = (data(heap, array)?, len(heap, array)?);
    if block.is_null() {
        return Ok(&mut []);
    }
    heap.bytes_mut(block)?.get_mut(..len).ok_or(Fault::Corrupt)
}

fn room(heap: &Heap<'_>, array: Value) -> Result<usize, Fault> {
    let block = data(heap, array)?;
    if block.is_null() {
        return Ok(0);
    }
    Ok(heap.bytes(block)?.len())
}

fn set_data(heap: &mut Heap<'_>, array: Value, block: Value) -> Result<(), Fault> {
    match heap.values_mut(array)?.set(DATA, block) {
        true => Ok(()),
        false => Err(Fault::Corrupt),
    }
}

fn set_len(heap: &mut Heap<'_>, array: Value, len: usize) -> Result<(), Fault> {
    *heap.raw_mut(array)?.first_mut().ok_or(Fault::Corrupt)? = len as u32;
    Ok(())
}

/// Replaces the byte at `at`, which must exist.
pub(crate) fn set(heap: &mut Heap<'_>, array: Value, at: usize, byte: u8) -> Result<(), Fault> {
    if at >= len(heap, array)? {
        return Err(Fault::Corrupt);
    }
    let block = data(heap, array)?;
    *heap.bytes_mut(block)?.get_mut(at).ok_or(Fault::Corrupt)? = byte;
    Ok(())
}

/// A writer's `bytearray` with this many bytes does not grow in one step.
/// The pieces of `json.dumps` and the messages that are written at once stay
/// shorter.
const GROWN_AT_ONCE: usize = 6 * 1024;
/// The bytes that one step of [`grow`] copies or clears.
const GROWTH_PIECE: usize = 8 * 1024;

/// [`extend_bytes`] for a writer that alone can reach the `bytearray`. A long
/// one that is full gives [`Fault::Grow`] instead, at the same moment at which
/// it would grow here. The writer makes the block with [`larger`] and fills it
/// with [`grow`], so it takes no more memory than in one step.
pub(crate) fn extend_in_steps(
    cx: &mut Context<'_, '_>,
    array: Value,
    bytes: &[u8],
) -> Result<(), Fault> {
    let len = len(cx.heap, array)?;
    let end = len.checked_add(bytes.len()).ok_or(Fault::NoSpace)?;
    let full = len >= GROWN_AT_ONCE && end > room(cx.heap, array)?;
    #[cfg(test)]
    let full = full && !at_once::get();
    if full {
        return Err(Fault::Grow(u32::try_from(end).map_err(|_| Fault::NoSpace)?));
    }
    extend_bytes(cx, array, bytes)
}

/// The block for a `bytearray` that has to hold `end` bytes, not filled yet.
pub(crate) fn larger(cx: &mut Context<'_, '_>, end: usize) -> Result<Value, Fault> {
    let size = end.saturating_mul(2).max(MIN_ROOM);
    cx.heap.alloc_bytes_uninit(Kind::Bytes, size)
}

/// One step that fills `larger`, of which `done` bytes are filled. `None` when
/// it has become the data of the `bytearray`. It allocates nothing.
pub(crate) fn grow(
    cx: &mut Context<'_, '_>,
    array: Value,
    larger: Value,
    done: usize,
) -> Result<Option<usize>, Fault> {
    let len = len(cx.heap, array)?;
    let size = cx.heap.bytes(larger)?.len();
    let old = data(cx.heap, array)?;
    let end = if done < len { len } else { size };
    let count = end.saturating_sub(done).min(GROWTH_PIECE);
    if done < len {
        // Read and written.
        cx.charge(count / 2);
        cx.heap.copy_bytes(old, done, larger, done, count)?;
    } else {
        // The rest is read by nothing, but has to hold bytes.
        cx.charge(count / 4);
        let rest = cx.heap.bytes_mut(larger)?.get_mut(done..done + count);
        rest.ok_or(Fault::Corrupt)?.fill(0);
    }
    if done + count < size {
        return Ok(Some(done + count));
    }
    set_data(cx.heap, array, larger)?;
    cx.heap.free(old)?;
    Ok(None)
}

/// Adds a byte at the end. Data that is full moves to a block twice as large
/// in one go, as a list does.
pub(crate) fn append(cx: &mut Context<'_, '_>, array: Value, byte: u8) -> Result<(), Fault> {
    let len = len(cx.heap, array)?;
    if len >= room(cx.heap, array)? {
        let larger = len.saturating_mul(2).max(MIN_ROOM);
        let new = cx.heap.alloc_bytes_uninit(Kind::Bytes, larger)?;
        let old = data(cx.heap, array)?;
        if !old.is_null() {
            cx.charge(len / 4);
            cx.heap.copy_bytes(old, 0, new, 0, len)?;
        }
        // The rest of the block is read by nothing, but has to hold bytes.
        let rest = cx.heap.bytes_mut(new)?.get_mut(len..);
        rest.ok_or(Fault::Corrupt)?.fill(0);
        set_data(cx.heap, array, new)?;
        if !old.is_null() {
            cx.heap.free(old)?;
        }
    }
    let block = data(cx.heap, array)?;
    *cx.heap
        .bytes_mut(block)?
        .get_mut(len)
        .ok_or(Fault::Corrupt)? = byte;
    set_len(cx.heap, array, len + 1)
}

/// The byte that is stored for a value: the low 8 bits of an `int` or a
/// `bool`, as MicroPython stores them without a check.
pub(crate) fn low_byte(cx: &mut Context<'_, '_>, value: Value) -> Result<u8, Fault> {
    let value = class::native_part(cx.heap, value)?;
    let number = ops::as_number(value);
    if number.as_int().is_none() && !is_int(cx.heap, number)? {
        let name = ops::type_name(cx, value)?;
        return Err(cx.raise(Error::CannotConvertInt(name)));
    }
    int::low_byte(cx.heap, number)
}

/// The number of bytes of `source`, 0 for `NULL`.
fn source_len(heap: &Heap<'_>, source: Value) -> Result<usize, Fault> {
    if source.is_null() {
        return Ok(0);
    }
    memoryview::source_len(heap, source)?.ok_or(Fault::Corrupt)
}

/// Puts the bytes of `source`, which has a buffer, in place of the bytes
/// `start..stop` of `array`.
pub(crate) fn splice(
    array: Value,
    source: Value,
    (start, stop): (usize, usize),
) -> Result<Job, Fault> {
    let mut job = Job::new(Op::Splice, array, source);
    job.n[0] = text::number(start)?;
    job.n[1] = text::number(stop)?;
    Ok(job)
}

/// `extend` and `+=` with a source that has a buffer.
pub(crate) fn extending(
    cx: &Context<'_, '_>,
    array: Value,
    source: Value,
    gives: u32,
) -> Result<Job, Fault> {
    let end = len(cx.heap, array)?;
    let mut job = splice(array, source, (end, end))?;
    job.n[3] = gives;
    Ok(job)
}

/// What a splice of `array` gives.
fn gave(array: Value, gives: usize) -> Value {
    match gives as u32 {
        GIVES_TARGET => array,
        _ => Value::NONE,
    }
}

impl Job {
    /// Phase 0 decides where the result is built: behind the old bytes if they
    /// stay and there is room, else in a new block, `v[2]`. Phase 1 copies,
    /// with `n[2]` bytes done, and the new length in `n[4]`. Nothing is
    /// visible before the last step, so the source may be the target.
    pub(crate) fn splice(
        &mut self,
        cx: &mut Context<'_, '_>,
        budget: &mut usize,
    ) -> Result<Option<Value>, Fault> {
        let [array, source, block, ..] = self.v;
        let [start, stop, done, gives, new_len, ..] = self.n.map(|n| n as usize);
        if self.phase == 0 {
            let old = len(cx.heap, array)?;
            let added = source_len(cx.heap, source)?;
            let kept = old.checked_sub(stop.saturating_sub(start));
            let new_len = kept.ok_or(Fault::Corrupt)?.saturating_add(added);
            // A short replacement of the same length is written in place, in
            // one step. It may overlap its source, as `memmove` may. A shared
            // source is read into a new block first, so that a host that stops
            // giving bytes leaves the target as it was.
            let shared = memoryview::is_shared(cx.heap, source)?;
            if new_len == old && added <= text::TEXT_STEP && !shared {
                if added != 0 {
                    let target = data(cx.heap, array)?;
                    memoryview::copy(cx, source, 0, target, start, added)?;
                }
                text::spend(budget, added.max(1));
                return Ok(Some(gave(array, gives)));
            }
            if new_len > MAX_BYTES {
                return Err(Fault::NoSpace);
            }
            let appends = start == old && stop == old;
            if !appends || new_len > room(cx.heap, array)? {
                // What grows at its end gets room for more.
                let size = match appends {
                    true => new_len.max(old.saturating_mul(2)).min(MAX_BYTES),
                    false => new_len,
                };
                let new = cx.heap.alloc_bytes_uninit(Kind::Bytes, size)?;
                let rest = cx.heap.bytes_mut(new)?.get_mut(new_len..);
                rest.ok_or(Fault::Corrupt)?.fill(0);
                self.v[2] = new;
            }
            // Behind the old bytes, they are done already.
            self.n[2] = text::number(if self.v[2].is_null() { old } else { 0 })?;
            self.n[4] = text::number(new_len)?;
            self.phase = 1;
            text::spend(budget, 1);
            return Ok(None);
        }
        let target = match block.is_null() {
            true => data(cx.heap, array)?,
            false => block,
        };
        if done < new_len {
            // `new_len` is `start`, the source and the old bytes from `stop`.
            let added = source_len(cx.heap, source)?;
            let (from, at, end) = if done < start {
                (array, done, start)
            } else if done < start + added {
                (source, done - start, start + added)
            } else {
                (array, done - added - start + stop, new_len)
            };
            let count = (end - done).min(*budget);
            memoryview::copy(cx, from, at, target, done, count)?;
            text::spend(budget, count.max(1));
            self.n[2] = text::number(done + count)?;
            return Ok(None);
        }
        if !block.is_null() {
            set_data(cx.heap, array, block)?;
        }
        set_len(cx.heap, array, new_len)?;
        Ok(Some(gave(array, gives)))
    }
}

/// Runs a [`splice`] that is short at once, else a frame goes on with it.
pub(crate) fn begin(cx: &mut Context<'_, '_>, mut job: Job) -> Result<Reply, Fault> {
    Ok(job.run_step(cx)?.map_or(Reply::Text(job), Reply::Value))
}

/// Adds bytes at the end, all of them or none. The room grows as that of
/// [`append`] does.
pub(crate) fn extend_bytes(
    cx: &mut Context<'_, '_>,
    array: Value,
    bytes: &[u8],
) -> Result<(), Fault> {
    // A `bytearray` that never held a byte has no block to write into.
    if bytes.is_empty() {
        return Ok(());
    }
    let len = len(cx.heap, array)?;
    // Without data there is no block to write nothing into.
    if bytes.is_empty() {
        return Ok(());
    }
    let end = len.checked_add(bytes.len()).ok_or(Fault::NoSpace)?;
    if end > room(cx.heap, array)? {
        let larger = end.saturating_mul(2).max(MIN_ROOM);
        let new = cx.heap.alloc_bytes_uninit(Kind::Bytes, larger)?;
        let old = data(cx.heap, array)?;
        if !old.is_null() {
            cx.charge(len / 4);
            cx.heap.copy_bytes(old, 0, new, 0, len)?;
        }
        let rest = cx.heap.bytes_mut(new)?.get_mut(len..);
        rest.ok_or(Fault::Corrupt)?.fill(0);
        set_data(cx.heap, array, new)?;
        if !old.is_null() {
            cx.heap.free(old)?;
        }
    }
    let block = data(cx.heap, array)?;
    let target = cx.heap.bytes_mut(block)?.get_mut(len..end);
    target.ok_or(Fault::Corrupt)?.copy_from_slice(bytes);
    set_len(cx.heap, array, end)
}

/// Lets a test grow in one step, to compare what fits.
#[cfg(test)]
pub(crate) mod at_once {
    extern crate std;

    std::thread_local! {
        static SET: core::cell::Cell<bool> = const { core::cell::Cell::new(false) };
    }

    pub(super) fn get() -> bool {
        SET.with(core::cell::Cell::get)
    }

    pub(crate) fn set(value: bool) {
        SET.with(|set| set.set(value));
    }
}

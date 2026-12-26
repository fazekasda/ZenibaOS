//! `memoryview`: a window on bytes that something else holds, with items of
//! type `B` only. `py/objarray.c` of MicroPython has the other types too;
//! they come with the module `array`, as a type code beside the start and the
//! length.
//!
//! A view names its owner and an offset, never an address. The owner is a
//! `str`, `bytes` or `bytearray`, or a handle of a shared buffer of the host,
//! so the handle lives as long as a view of it. A view of a view names the
//! owner of the first one, so views do not nest.
//!
//! The owner of a view may grow or shrink, and its data may move. The view
//! keeps its start and its length and reads what the owner has there now.
//! Nothing outside the bytes of the owner is read or written: what would be is
//! a `ValueError`, until the owner is long enough again.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/objarray.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Copyright (c) 2014 Paul Sokolovsky

use core::num::NonZeroU64;

use crate::heap::{Heap, Kind};
use crate::{Context, Error, Fault, Value, bytearray, handle, string, text};

/// Raw words: the start in the owner and the length. Value: the owner, a
/// handle for a shared buffer.
pub(crate) const RAW_WORDS: usize = 2;
const OWNER: usize = 0;

/// What a view was made with.
#[derive(Clone, Copy)]
pub(crate) struct View {
    /// A handle for a shared buffer.
    owner: Value,
    start: u32,
    len: u32,
}

pub(crate) fn is(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(value.is_reference() && heap.kind(value)? == Kind::MemoryView)
}

fn parts(heap: &Heap<'_>, view: Value) -> Result<View, Fault> {
    let &[start, len, ..] = heap.payload(view)? else {
        return Err(Fault::Corrupt);
    };
    let owner = heap.values(view)?.get(OWNER).ok_or(Fault::Corrupt)?;
    Ok(View { owner, start, len })
}

fn make(heap: &mut Heap<'_>, view: View) -> Result<Value, Fault> {
    let made = heap.alloc(Kind::MemoryView, RAW_WORDS + 1)?;
    let raw = heap.raw_mut(made)?.get_mut(..RAW_WORDS);
    raw.ok_or(Fault::Corrupt)?
        .copy_from_slice(&[view.start, view.len]);
    match heap.values_mut(made)?.set(OWNER, view.owner) {
        true => Ok(made),
        false => Err(Fault::Corrupt),
    }
}

/// `memoryview(source)`.
pub(crate) fn new(cx: &mut Context<'_, '_>, source: Value) -> Result<Value, Fault> {
    if is(cx.heap, source)? {
        let view = parts(cx.heap, source)?;
        return make(cx.heap, view);
    }
    let Some(len) = string::buffer(cx.heap, source)?.map(<[u8]>::len) else {
        return Err(cx.raise(Error::BufferRequired));
    };
    let view = View {
        owner: source,
        start: 0,
        len: text::number(len)?,
    };
    make(cx.heap, view)
}

/// A view of the `len` bytes of the shared buffer that `handle` stands for, a
/// handle block. A shared buffer is written once, so it keeps its length.
pub fn new_shared(heap: &mut Heap<'_>, handle: Value, len: usize) -> Result<Value, Fault> {
    if !handle::is(heap, handle)? {
        return Err(Fault::Corrupt);
    }
    let view = View {
        owner: handle,
        start: 0,
        len: u32::try_from(len).map_err(|_| Fault::NoSpace)?,
    };
    // A length is an `int` in a slot.
    if len > Value::INT_MAX as usize {
        return Err(Fault::NoSpace);
    }
    make(heap, view)
}

/// The part `lo..hi` of a view, which shares its bytes.
pub(crate) fn slice(
    heap: &mut Heap<'_>,
    view: Value,
    (lo, hi): (usize, usize),
) -> Result<Value, Fault> {
    let mut made = parts(heap, view)?;
    made.start = made
        .start
        .checked_add(text::number(lo)?)
        .ok_or(Fault::Corrupt)?;
    made.len = text::number(hi.saturating_sub(lo))?;
    make(heap, made)
}

/// The owner of a view in the arena, `None` for a view of a shared buffer.
/// Every question whether a view is shared comes here.
pub(crate) fn owner(heap: &Heap<'_>, view: Value) -> Result<Option<Value>, Fault> {
    let owner = parts(heap, view)?.owner;
    Ok((!handle::is(heap, owner)?).then_some(owner))
}

pub(crate) fn is_shared(heap: &Heap<'_>, value: Value) -> Result<bool, Fault> {
    Ok(is(heap, value)? && owner(heap, value)?.is_none())
}

/// The owner of a view if items may be stored through it.
pub(crate) fn writable(heap: &Heap<'_>, view: Value) -> Result<Option<Value>, Fault> {
    Ok(match owner(heap, view)? {
        Some(owner) if bytearray::is(heap, owner)? => Some(owner),
        _ => None,
    })
}

/// The bytes to write of a `bytearray` or of a view of one. The caller has
/// asked [`refuse_unreadable`] that a view still has them all.
pub(crate) fn writable_contents<'a>(
    heap: &'a mut Heap<'_>,
    value: Value,
) -> Result<&'a mut [u8], Fault> {
    if !is(heap, value)? {
        return bytearray::contents_mut(heap, value);
    }
    let array = writable(heap, value)?.ok_or(Fault::Corrupt)?;
    let (start, len) = (start(heap, value)?, len(heap, value)?);
    let all = bytearray::contents_mut(heap, array)?;
    let end = start.checked_add(len).ok_or(Fault::Corrupt)?;
    all.get_mut(start..end).ok_or(Fault::Corrupt)
}

/// Where a view starts in its owner or in the shared buffer.
pub(crate) fn start(heap: &Heap<'_>, view: Value) -> Result<usize, Fault> {
    Ok(parts(heap, view)?.start as usize)
}

/// The length that the view was made with, which a change of the owner leaves.
pub(crate) fn len(heap: &Heap<'_>, view: Value) -> Result<usize, Fault> {
    Ok(parts(heap, view)?.len as usize)
}

/// Whether the owner has the first `end` bytes of the view now. A shared
/// buffer is written once, and the host says when it is gone.
fn reaches(heap: &Heap<'_>, view: Value, end: usize) -> Result<bool, Fault> {
    let Some(owner) = owner(heap, view)? else {
        return Ok(true);
    };
    let start = start(heap, view)?;
    let all = string::buffer(heap, owner)?.ok_or(Fault::Corrupt)?.len();
    Ok(start.saturating_add(end) <= all)
}

/// The start of the view, if the owner has the first `end` bytes of it.
pub(crate) fn reach(cx: &mut Context<'_, '_>, view: Value, end: usize) -> Result<usize, Fault> {
    match reaches(cx.heap, view, end)? {
        true => start(cx.heap, view),
        false => Err(cx.raise(Error::ViewGone)),
    }
}

/// The bytes of a view. `None` for a shared buffer, which is not in the arena,
/// and for a view whose owner has become too short for it.
pub(crate) fn contents<'a>(heap: &'a Heap<'_>, view: Value) -> Result<Option<&'a [u8]>, Fault> {
    let Some(owner) = owner(heap, view)? else {
        return Ok(None);
    };
    let (start, len) = (start(heap, view)?, len(heap, view)?);
    if !reaches(heap, view, len)? {
        return Ok(None);
    }
    let all = string::buffer(heap, owner)?.ok_or(Fault::Corrupt)?;
    let bytes = all.get(start..start + len);
    bytes.map(Some).ok_or(Fault::Corrupt)
}

/// The number of bytes of anything with a buffer, also of a view that cannot
/// be read in the arena.
pub(crate) fn source_len(heap: &Heap<'_>, value: Value) -> Result<Option<usize>, Fault> {
    if is(heap, value)? {
        return len(heap, value).map(Some);
    }
    Ok(string::buffer(heap, value)?.map(<[u8]>::len))
}

/// Copies bytes of anything with a buffer into a block. A shared buffer is
/// read from the host, in as many pieces as it gives. A view whose owner has
/// become too short for it raises.
pub(crate) fn copy(
    cx: &mut Context<'_, '_>,
    from: Value,
    at: usize,
    to: Value,
    to_at: usize,
    count: usize,
) -> Result<(), Fault> {
    // Nothing is read, and the owner may end before the view starts.
    if count == 0 {
        return Ok(());
    }
    if is(cx.heap, from)? {
        let all = len(cx.heap, from)?;
        reach(cx, from, all)?;
    }
    if !is_shared(cx.heap, from)? {
        return text::copy(cx.heap, from, at, to, to_at, count);
    }
    let (kind, number, start) = shared(cx, from)?;
    let from = start.checked_add(at).ok_or(Fault::Corrupt)?;
    let mut done = 0;
    while done < count {
        let target = cx.heap.bytes_mut(to)?.get_mut(to_at + done..to_at + count);
        let target = target.ok_or(Fault::Corrupt)?;
        let room = target.len();
        match cx.host.read_shared(kind, number, from + done, target) {
            Some(got) if got > 0 && got <= room => done += got,
            _ => return Err(cx.raise(Error::StaleShared)),
        }
    }
    Ok(())
}

/// What the host needs to read a shared view, and the start of the view. A
/// view whose handle was closed raises what a buffer that is gone does.
fn shared(cx: &mut Context<'_, '_>, view: Value) -> Result<(u16, NonZeroU64, usize), Fault> {
    let View { owner, start, .. } = parts(cx.heap, view)?;
    match handle::open(cx.heap, owner)? {
        Some((kind, number)) => Ok((kind, number, start as usize)),
        None => Err(cx.raise(Error::StaleShared)),
    }
}

/// The byte at `at`, which must be in the view.
pub(crate) fn byte(cx: &mut Context<'_, '_>, view: Value, at: usize) -> Result<u8, Fault> {
    let start = reach(cx, view, at + 1)?;
    if let Some(owner) = owner(cx.heap, view)? {
        let all = string::buffer(cx.heap, owner)?.ok_or(Fault::Corrupt)?;
        return all.get(start + at).copied().ok_or(Fault::Corrupt);
    }
    let (kind, number, start) = shared(cx, view)?;
    let mut byte = [0];
    match cx.host.read_shared(kind, number, start + at, &mut byte) {
        Some(1) => Ok(byte[0]),
        _ => Err(cx.raise(Error::StaleShared)),
    }
}

/// Raises for what code that reads bytes in the arena cannot read: a view of a
/// shared buffer, and one whose owner has become too short for it.
pub(crate) fn refuse_unreadable(cx: &mut Context<'_, '_>, value: Value) -> Result<(), Fault> {
    if !is(cx.heap, value)? {
        return Ok(());
    }
    if is_shared(cx.heap, value)? {
        return Err(cx.raise(Error::SharedView));
    }
    let all = len(cx.heap, value)?;
    reach(cx, value, all).map(drop)
}

/// [`refuse_unreadable`] for two values that would be compared by their bytes.
/// What has no bytes is unequal to any view without reading it.
pub(crate) fn refuse_compare(
    cx: &mut Context<'_, '_>,
    left: Value,
    right: Value,
) -> Result<(), Fault> {
    if source_len(cx.heap, left)?.is_some() && source_len(cx.heap, right)?.is_some() {
        refuse_unreadable(cx, left)?;
        refuse_unreadable(cx, right)?;
    }
    Ok(())
}

//! The traceback of an exception: for each frame that it left, the file, the
//! line and the function, the innermost frame first.

use super::{TRACE, TRACE_LEN, get, raw, set, set_raw};
use crate::heap::{Heap, Kind};
use crate::{Fault, Value};

/// The most entries that are kept. Further frames are left out.
pub(crate) const MAX_ENTRIES: usize = 32;
const ENTRY: usize = 3;

/// One frame that an exception has left.
#[derive(Clone, Copy)]
pub(crate) struct Entry {
    pub(crate) file: Value,
    pub(crate) line: u32,
    pub(crate) function: Value,
}

pub(crate) fn len(heap: &Heap<'_>, exception: Value) -> Result<usize, Fault> {
    Ok(raw(heap, exception, TRACE_LEN)? as usize)
}

/// Drops the entries and keeps their room.
pub(crate) fn clear(heap: &mut Heap<'_>, exception: Value) -> Result<(), Fault> {
    set_raw(heap, exception, TRACE_LEN, 0)
}

/// How many entries fit in the room that the exception has.
fn room(heap: &Heap<'_>, exception: Value) -> Result<usize, Fault> {
    Ok(match get(heap, exception, TRACE)? {
        Value::NULL => 0,
        block => heap.values(block)?.len() / ENTRY,
    })
}

/// Makes room for `entries`, keeping those that are there.
pub(crate) fn reserve(heap: &mut Heap<'_>, exception: Value, entries: usize) -> Result<(), Fault> {
    let kept = len(heap, exception)?;
    let entries = entries.min(MAX_ENTRIES).max(kept);
    let block = heap.alloc(Kind::Values, entries * ENTRY)?;
    if kept != 0 {
        let old = get(heap, exception, TRACE)?;
        heap.copy_values(old, 0, block, 0, kept * ENTRY)?;
    }
    set(heap, exception, TRACE, block)
}

/// Whether [`add`] needs more room first, and for how many entries.
pub(crate) fn grows(heap: &Heap<'_>, exception: Value) -> Result<Option<usize>, Fault> {
    let kept = len(heap, exception)?;
    Ok((kept < MAX_ENTRIES && kept == room(heap, exception)?).then(|| (kept * 2).max(2)))
}

/// Adds an entry if there is room for it. It allocates nothing.
pub(crate) fn add(heap: &mut Heap<'_>, exception: Value, entry: Entry) -> Result<(), Fault> {
    let kept = len(heap, exception)?;
    if kept >= room(heap, exception)? {
        return Ok(());
    }
    let block = get(heap, exception, TRACE)?;
    let line = i32::try_from(entry.line).ok().and_then(Value::int);
    let values = [entry.file, line.ok_or(Fault::Corrupt)?, entry.function];
    for (at, value) in values.into_iter().enumerate() {
        if !heap.values_mut(block)?.set(kept * ENTRY + at, value) {
            return Err(Fault::Corrupt);
        }
    }
    set_raw(heap, exception, TRACE_LEN, kept as u32 + 1)
}

pub(crate) fn entry(heap: &Heap<'_>, exception: Value, n: usize) -> Result<Entry, Fault> {
    if n >= len(heap, exception)? {
        return Err(Fault::Corrupt);
    }
    let values = heap.values(get(heap, exception, TRACE)?)?;
    let at = |i| values.get(n * ENTRY + i).ok_or(Fault::Corrupt);
    Ok(Entry {
        file: at(0)?,
        line: at(1)?
            .as_int()
            .and_then(|line| u32::try_from(line).ok())
            .ok_or(Fault::Corrupt)?,
        function: at(2)?,
    })
}

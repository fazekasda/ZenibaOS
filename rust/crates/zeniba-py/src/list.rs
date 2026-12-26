//! The storage of lists: a small block with the length, and a block of items
//! that is replaced by a larger one as the list grows.

use crate::heap::{Heap, Kind};
use crate::{Fault, Value};

/// Raw word: the length. Value: the block of items, `NULL` without room.
pub(crate) const RAW_WORDS: usize = 1;
const ITEMS: usize = 0;
pub(crate) const MIN_CAPACITY: usize = 4;

/// A list of these values.
pub fn new_list(heap: &mut Heap<'_>, items: &[Value]) -> Result<Value, Fault> {
    let list = heap.alloc(Kind::List, RAW_WORDS + 1)?;
    if !items.is_empty() {
        let block = heap.alloc_filling(Kind::Values, items.len())?;
        heap.fill(block, items)?;
        set_items(heap, list, block)?;
        set_len(heap, list, items.len())?;
    }
    Ok(list)
}

/// A list of `count` items of a tuple or list from `start` on, with a block of
/// that size at once.
pub(crate) fn copy_of(
    heap: &mut Heap<'_>,
    source: Value,
    start: usize,
    count: usize,
) -> Result<Value, Fault> {
    let list = new_list(heap, &[])?;
    if count != 0 {
        let from = match heap.kind(source)? {
            Kind::List => items(heap, source)?,
            Kind::Tuple => source,
            _ => return Err(Fault::Corrupt),
        };
        let block = heap.alloc(Kind::Values, count)?;
        heap.copy_values(from, start, block, 0, count)?;
        set_items(heap, list, block)?;
        set_len(heap, list, count)?;
    }
    Ok(list)
}

pub fn len(heap: &Heap<'_>, list: Value) -> Result<usize, Fault> {
    if heap.kind(list)? != Kind::List {
        return Err(Fault::Corrupt);
    }
    let &len = heap.payload(list)?.first().ok_or(Fault::Corrupt)?;
    Ok(len as usize)
}

/// Item `at`, `None` from the end on.
pub fn get(heap: &Heap<'_>, list: Value, at: usize) -> Result<Option<Value>, Fault> {
    if at >= len(heap, list)? {
        return Ok(None);
    }
    let item = heap.values(items(heap, list)?)?.get(at);
    item.map(Some).ok_or(Fault::Corrupt)
}

/// Replaces item `at`, which must exist.
pub fn set(heap: &mut Heap<'_>, list: Value, at: usize, value: Value) -> Result<(), Fault> {
    if at >= len(heap, list)? {
        return Err(Fault::Corrupt);
    }
    let block = items(heap, list)?;
    put(heap, block, at, value)
}

/// Adds an item at the end. A list that is full moves to a block twice as
/// large in one go, which the caller pays for with [`growth_cost`].
pub fn append(heap: &mut Heap<'_>, list: Value, value: Value) -> Result<(), Fault> {
    let len = len(heap, list)?;
    let mut block = items(heap, list)?;
    if len >= capacity(heap, block)? {
        let room = len.saturating_mul(2).max(MIN_CAPACITY);
        let new = heap.alloc(Kind::Values, room)?;
        if !block.is_null() {
            heap.copy_values(block, 0, new, 0, len)?;
            heap.free(block)?;
        }
        set_items(heap, list, new)?;
        block = new;
    }
    put(heap, block, len, value)?;
    set_len(heap, list, len + 1)
}

/// The words that the next [`append`] writes when the list has to move.
pub fn growth_cost(heap: &Heap<'_>, list: Value) -> Result<usize, Fault> {
    let len = len(heap, list)?;
    Ok(match len >= capacity(heap, items(heap, list)?)? {
        true => len.saturating_mul(3),
        false => 0,
    })
}

/// Removes item `at`, which must exist.
pub fn remove(heap: &mut Heap<'_>, list: Value, at: usize) -> Result<(), Fault> {
    let len = len(heap, list)?;
    let after = len.checked_sub(at + 1).ok_or(Fault::Corrupt)?;
    let block = items(heap, list)?;
    heap.copy_values(block, at + 1, block, at, after)?;
    put(heap, block, len - 1, Value::NULL)?;
    set_len(heap, list, len - 1)
}

pub(crate) fn items(heap: &Heap<'_>, list: Value) -> Result<Value, Fault> {
    heap.values(list)?.get(ITEMS).ok_or(Fault::Corrupt)
}

pub(crate) fn set_items(heap: &mut Heap<'_>, list: Value, block: Value) -> Result<(), Fault> {
    put(heap, list, ITEMS, block)
}

pub(crate) fn set_len(heap: &mut Heap<'_>, list: Value, len: usize) -> Result<(), Fault> {
    *heap.raw_mut(list)?.first_mut().ok_or(Fault::Corrupt)? = len as u32;
    Ok(())
}

fn capacity(heap: &Heap<'_>, block: Value) -> Result<usize, Fault> {
    if block.is_null() {
        return Ok(0);
    }
    Ok(heap.values(block)?.len())
}

fn put(heap: &mut Heap<'_>, block: Value, at: usize, value: Value) -> Result<(), Fault> {
    if heap.values_mut(block)?.set(at, value) {
        Ok(())
    } else {
        Err(Fault::Corrupt)
    }
}

//! Blocks of the compiler: records of values, and arrays that grow.

use crate::heap::{Heap, Kind};
use crate::{Fault, Value};

pub(super) fn get(heap: &Heap<'_>, block: Value, at: usize) -> Result<Value, Fault> {
    heap.values(block)?.get(at).ok_or(Fault::Corrupt)
}

pub(super) fn set(heap: &mut Heap<'_>, block: Value, at: usize, value: Value) -> Result<(), Fault> {
    if heap.values_mut(block)?.set(at, value) {
        Ok(())
    } else {
        Err(Fault::Corrupt)
    }
}

/// All numbers of the compiler are far below 2^30: a source fits an arena of
/// 8 MB.
pub(super) fn int(n: usize) -> Result<Value, Fault> {
    i32::try_from(n)
        .ok()
        .and_then(Value::int)
        .ok_or(Fault::Corrupt)
}

pub(super) fn number(heap: &Heap<'_>, block: Value, at: usize) -> Result<usize, Fault> {
    get(heap, block, at)?
        .as_int()
        .and_then(|n| usize::try_from(n).ok())
        .ok_or(Fault::Corrupt)
}

pub(super) fn set_number(
    heap: &mut Heap<'_>,
    block: Value,
    at: usize,
    n: usize,
) -> Result<(), Fault> {
    set(heap, block, at, int(n)?)
}

/// Makes an array of values hold at least `need` values, of which the first
/// `used` are kept. It gives the number of words that it cleared and copied,
/// for the caller to charge, and 0 if the array was large enough. It does so
/// in one step, as the stacks of the parser do. The caller keeps the new block
/// and ends its step.
pub(super) fn grow(
    heap: &mut Heap<'_>,
    array: &mut Value,
    used: usize,
    need: usize,
) -> Result<usize, Fault> {
    let len = heap.values(*array)?.len();
    if need <= len {
        return Ok(0);
    }
    let new_len = need.max(len * 2);
    let new = heap.alloc(Kind::Values, new_len)?;
    heap.copy_values(*array, 0, new, 0, used)?;
    heap.free(*array)?;
    *array = new;
    Ok(new_len + used)
}

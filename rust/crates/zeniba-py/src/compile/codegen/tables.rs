//! The names and constants of a module, in the order of their first use, which
//! is their order in the image.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/emitcommon.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

#[cfg(test)]
extern crate std;

use super::block::{self, get, set};
use super::error::{CompileError, Stop};
use crate::heap::{Heap, Kind};
use crate::{Class, Fault, Value, dict, float, string};

/// Tuples in tuples are compared to this depth, which is beyond what the loader
/// takes.
const MAX_TUPLE_DEPTH: usize = 32;

/// The tables. A name and a constant are found or added by a piece of work that
/// may run again, so an index never depends on anything but the blocks here.
#[derive(Clone, Copy)]
pub(super) struct Tables {
    /// A dictionary from a name to its index. MicroPython's null name, which no
    /// dictionary can hold, is under `None`.
    pub names: Value,
    /// A holder of three values: the array of the constants, so that it can
    /// grow at any point of a piece, for each constant the one before it with
    /// the same hash, and a dictionary from a hash to the last constant that
    /// has it.
    pub consts: Value,
    pub const_count: usize,
}

impl Tables {
    /// The tables of a module. The first name is the one of the source file.
    pub fn new(heap: &mut Heap<'_>, file: Value) -> Result<Self, Fault> {
        let names = dict::new_dict(heap)?;
        if !dict::set_step(heap, names, file, block::int(0)?)? {
            return Err(Fault::Corrupt);
        }
        let consts = heap.alloc(Kind::Values, 3)?;
        for at in [ARRAY, CHAIN] {
            let array = heap.alloc(Kind::Values, 8)?;
            set(heap, consts, at, array)?;
        }
        let hashes = dict::new_dict(heap)?;
        set(heap, consts, HASHES, hashes)?;
        Ok(Self {
            names,
            consts,
            const_count: 0,
        })
    }

    /// The index of a name. `NULL` is MicroPython's null name.
    pub fn name(&self, heap: &mut Heap<'_>, name: Value) -> Result<usize, Stop> {
        let key = if name.is_null() { Value::NONE } else { name };
        if let Some(index) = dict::get(heap, self.names, key)? {
            return usize::try_from(index.as_int().ok_or(Fault::Corrupt)?)
                .map_err(|_| Fault::Corrupt.into());
        }
        let index = dict::len(heap, self.names)?;
        if dict::set_step(heap, self.names, key, block::int(index)?)? {
            Ok(index)
        } else {
            Err(Stop::Again)
        }
    }

    pub fn name_count(&self, heap: &Heap<'_>) -> Result<usize, Fault> {
        dict::len(heap, self.names)
    }

    pub fn constant_at(&self, heap: &Heap<'_>, index: usize) -> Result<Value, Fault> {
        get(heap, get(heap, self.consts, ARRAY)?, index)
    }

    /// The index of a constant: of one that is strictly equal, else a new one.
    /// `cost` gets the fuel for the size of the constant, once for its hash and
    /// once for each constant with that hash that it is compared with.
    pub fn constant(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        cost: &mut u32,
    ) -> Result<usize, Stop> {
        let hashes = get(heap, self.consts, HASHES)?;
        // Before any look at the constant: a table that grows in steps would
        // otherwise do that again for every step.
        if !dict::reserve_step(heap, hashes)? {
            return Err(Stop::Again);
        }
        let (hash, size) = hash_of(heap, value)?;
        *cost = cost.saturating_add(size);
        let key = block::int(hash as usize)?;
        let head = match dict::get(heap, hashes, key)? {
            Some(last) => last.as_int().ok_or(Fault::Corrupt)?,
            None => -1,
        };
        let mut next = head;
        // A step that was taken back may have left its constant at the head.
        let mut last = -1;
        while let Ok(index) = usize::try_from(next) {
            let before = get(heap, get(heap, self.consts, CHAIN)?, index)?;
            next = before.as_int().ok_or(Fault::Corrupt)?;
            if index >= self.const_count {
                continue;
            }
            if last < 0 {
                last = index as i32;
            }
            *cost = cost.saturating_add(size);
            #[cfg(test)]
            COMPARED.with(|compared| compared.set(compared.get() + 1));
            if strictly_equal(heap, self.constant_at(heap, index)?, value)? {
                return Ok(index);
            }
        }
        let index = self.const_count;
        for (at, item) in [
            (ARRAY, value),
            (CHAIN, Value::int(last).ok_or(Fault::Corrupt)?),
        ] {
            let mut grown = get(heap, self.consts, at)?;
            let copied = block::grow(heap, &mut grown, index, index + 1)?;
            if copied > 0 {
                set(heap, self.consts, at, grown)?;
                *cost = cost.saturating_add((copied / 64) as u32);
            }
            set(heap, grown, index, item)?;
        }
        if !dict::set_step(heap, hashes, key, block::int(index)?)? {
            return Err(Fault::Corrupt.into());
        }
        self.const_count += 1;
        Ok(index)
    }
}

/// The values of [`Tables::consts`].
const ARRAY: usize = 0;
const CHAIN: usize = 1;
const HASHES: usize = 2;

// For the tests of the work of one step.
#[cfg(test)]
std::thread_local! {
    pub(super) static COMPARED: core::cell::Cell<usize> = const { core::cell::Cell::new(0) };
}

/// A hash that constants which are [`strictly_equal`] share, in the range of a
/// small integer, and the fuel for the size of the constant.
fn hash_of(heap: &Heap<'_>, value: Value) -> Result<(u32, u32), Stop> {
    let mut stack = [(Value::NULL, 0); MAX_TUPLE_DEPTH];
    let mut depth = 0;
    let (mut hash, mut len) = (0x811c_9dc5_u32, 0_usize);
    let mut next = Some(value);
    while let Some(value) = next {
        let mut add = |tag: u8, bytes: &[u8]| {
            for &byte in [tag].iter().chain(bytes) {
                hash = (hash ^ u32::from(byte)).wrapping_mul(0x0100_0193);
            }
            len = len.saturating_add(bytes.len() + 8);
        };
        if let Some(text) = text(heap, value)? {
            add(1, text);
        } else if !matches!(value.class(), Class::Ref(_)) {
            add(0, &value.bits().to_le_bytes());
        } else {
            match heap.kind(value)? {
                Kind::Bytes => add(2, heap.bytes(value)?),
                Kind::BigInt => {
                    add(3, &[heap.flags(value)?]);
                    for word in heap.payload(value)? {
                        add(3, &word.to_le_bytes());
                    }
                }
                Kind::Float => add(4, &float::get(heap, value)?.to_bits().to_le_bytes()),
                Kind::Tuple => {
                    let items = heap.values(value)?.len();
                    add(5, &items.to_le_bytes());
                    if items > 0 {
                        let top = stack.get_mut(depth).ok_or(CompileError::TooDeep)?;
                        *top = (value, 0);
                        depth += 1;
                    }
                }
                _ => return Err(Fault::Corrupt.into()),
            }
        }
        // The next item of the innermost tuple.
        next = None;
        while let Some(top) = depth.checked_sub(1).and_then(|at| stack.get_mut(at)) {
            let (tuple, at) = *top;
            if at < heap.values(tuple)?.len() {
                top.1 = at + 1;
                next = Some(get(heap, tuple, at)?);
                break;
            }
            depth -= 1;
        }
    }
    let cost = u32::try_from(len / 64).unwrap_or(u32::MAX);
    Ok((hash >> 2, cost))
}

/// The text of a `str`, which in a tree is also a name.
fn text<'a>(heap: &'a Heap<'_>, value: Value) -> Result<Option<&'a [u8]>, Fault> {
    Ok(match value.class() {
        Class::Name(_) => Some(string::str_bytes(heap, value)?),
        Class::Ref(_) if heap.kind(value)? == Kind::Str => Some(string::str_bytes(heap, value)?),
        _ => None,
    })
}

/// `strictly_equal` of `emitcommon.c`: the same type and equal, and `-0.0` is
/// not `0.0`.
pub(super) fn strictly_equal(heap: &Heap<'_>, a: Value, b: Value) -> Result<bool, Stop> {
    let mut stack = [(Value::NULL, Value::NULL, 0); MAX_TUPLE_DEPTH];
    let mut depth = 0;
    let (mut a, mut b) = (a, b);
    loop {
        let mut same = a == b;
        if !same {
            if let Some(x) = text(heap, a)? {
                same = text(heap, b)? == Some(x);
            } else if matches!(a.class(), Class::Ref(_)) && matches!(b.class(), Class::Ref(_)) {
                let kind = heap.kind(a)?;
                same = heap.kind(b)? == kind
                    && match kind {
                        Kind::Bytes => heap.bytes(a)? == heap.bytes(b)?,
                        Kind::BigInt => {
                            heap.flags(a)? == heap.flags(b)?
                                && heap.payload(a)? == heap.payload(b)?
                        }
                        Kind::Float => {
                            let x = float::get(heap, a)?;
                            let y = float::get(heap, b)?;
                            x == y && (x != 0.0 || x.to_bits() == y.to_bits())
                        }
                        Kind::Tuple => {
                            let len = heap.values(a)?.len();
                            same = heap.values(b)?.len() == len;
                            if same && len > 0 {
                                let top = stack.get_mut(depth).ok_or(CompileError::TooDeep)?;
                                *top = (a, b, 0);
                                depth += 1;
                            }
                            same
                        }
                        _ => return Err(Fault::Corrupt.into()),
                    };
            }
        }
        if !same {
            return Ok(false);
        }
        // The next pair of items of the innermost tuples.
        loop {
            let Some(top) = depth.checked_sub(1).and_then(|at| stack.get_mut(at)) else {
                return Ok(true);
            };
            let (x, y, at) = *top;
            if at < heap.values(x)?.len() {
                top.2 = at + 1;
                a = get(heap, x, at)?;
                b = get(heap, y, at)?;
                break;
            }
            depth -= 1;
        }
    }
}

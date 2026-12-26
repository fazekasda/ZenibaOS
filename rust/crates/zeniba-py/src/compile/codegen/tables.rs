//! The names and constants of a module, in the order of their first use, which
//! is their order in the image.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/emitcommon.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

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
    /// A holder of one value: the array of the constants, so that it can grow
    /// at any point of a piece.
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
        let consts = heap.alloc(Kind::Values, 1)?;
        let array = heap.alloc(Kind::Values, 8)?;
        set(heap, consts, 0, array)?;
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
        get(heap, get(heap, self.consts, 0)?, index)
    }

    /// The index of a constant: of one that is strictly equal, else a new one.
    /// The search takes time in proportion to the constants before it.
    pub fn constant(&mut self, heap: &mut Heap<'_>, value: Value) -> Result<usize, Stop> {
        let array = get(heap, self.consts, 0)?;
        for index in 0..self.const_count {
            if strictly_equal(heap, get(heap, array, index)?, value)? {
                return Ok(index);
            }
        }
        let index = self.const_count;
        let mut grown = array;
        if block::grow(heap, &mut grown, index, index + 1)? > 0 {
            set(heap, self.consts, 0, grown)?;
        }
        set(heap, grown, index, value)?;
        self.const_count += 1;
        Ok(index)
    }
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

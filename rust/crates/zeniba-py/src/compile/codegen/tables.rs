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

/// The work of one piece of a search for a constant, in bytes, of which 64 cost
/// a fuel.
const SEARCH_PIECE: usize = 4096;
/// The work for a constant or an item of a tuple that is compared, besides its
/// bytes.
const ITEM_WORK: usize = 64;
/// The constants that one piece compares at most.
#[cfg(test)]
pub(super) const COMPARED_PIECE: usize = SEARCH_PIECE / ITEM_WORK;

/// What the hash of a constant takes: this many bytes at each end of a text,
/// and this many values in all, the constant and items of tuples.
const HASHED_BYTES: usize = 32;
const HASHED_VALUES: usize = 32;

/// The tables. A name and a constant are found or added by a piece of work that
/// may run again, so an index never depends on anything but the blocks here.
#[derive(Clone, Copy)]
pub(super) struct Tables {
    /// A dictionary from a name to its index. MicroPython's null name, which no
    /// dictionary can hold, is under `None`.
    pub names: Value,
    /// A holder of four values: the array of the constants, so that it can
    /// grow at any point of a piece, for each constant the one before it with
    /// the same hash, a dictionary from a hash to the last constant that has
    /// it, and where the search for one is.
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
        let consts = heap.alloc(Kind::Values, 4)?;
        for at in [ARRAY, CHAIN] {
            let array = heap.alloc(Kind::Values, 8)?;
            set(heap, consts, at, array)?;
        }
        let hashes = dict::new_dict(heap)?;
        set(heap, consts, HASHES, hashes)?;
        let search = heap.alloc(Kind::Values, PATH + MAX_TUPLE_DEPTH)?;
        set(heap, consts, SEARCH, search)?;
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
    /// `cost` gets the fuel. [`Stop::Again`] means that a piece of the search
    /// is done and the call has to be repeated, with the same constant.
    pub fn constant(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
        cost: &mut u32,
    ) -> Result<usize, Stop> {
        let hashes = get(heap, self.consts, HASHES)?;
        if !dict::reserve_step(heap, hashes)? {
            return Err(Stop::Again);
        }
        let (hash, hashed) = hash_of(heap, value)?;
        // The hash is charged and not counted against the piece of the
        // search: it is taken again in every step, and may be a whole piece
        // by itself. So each step compares something.
        charge(cost, hashed);
        let mut work = 0;
        let key = block::int(hash as usize)?;
        let search = get(heap, self.consts, SEARCH)?;
        // A new search, unless this one is for the same constant.
        if get(heap, search, VALUE)? != value {
            let head = match dict::get(heap, hashes, key)? {
                Some(last) => last,
                None => signed(-1)?,
            };
            set(heap, search, VALUE, value)?;
            set(heap, search, NEXT, head)?;
            set(heap, search, LAST, signed(-1)?)?;
            set(heap, search, DEPTH, signed(0)?)?;
            set(heap, search, OFFSET, signed(0)?)?;
        }
        while let Ok(index) = usize::try_from(number(heap, search, NEXT)?) {
            if work >= SEARCH_PIECE {
                charge(cost, work);
                return Err(Stop::Again);
            }
            let before = get(heap, get(heap, self.consts, CHAIN)?, index)?;
            // A step that was taken back may have left its constant here.
            if index < self.const_count {
                if number(heap, search, LAST)? < 0 {
                    set(heap, search, LAST, block::int(index)?)?;
                }
                #[cfg(test)]
                if number(heap, search, DEPTH)? == 0 && number(heap, search, OFFSET)? == 0 {
                    COMPARED.with(|compared| compared.set(compared.get() + 1));
                }
                let other = self.constant_at(heap, index)?;
                let same = compare(heap, other, value, search, &mut work);
                match same.inspect_err(|_| charge(cost, work))? {
                    Some(true) => {
                        set(heap, search, VALUE, Value::NULL)?;
                        charge(cost, work);
                        return Ok(index);
                    }
                    Some(false) => {
                        set(heap, search, DEPTH, signed(0)?)?;
                        set(heap, search, OFFSET, signed(0)?)?;
                    }
                    None => {
                        charge(cost, work);
                        return Err(Stop::Again);
                    }
                }
            } else {
                work += ITEM_WORK;
            }
            set(heap, search, NEXT, before)?;
        }
        charge(cost, work);
        let index = self.const_count;
        let last = get(heap, search, LAST)?;
        for (at, item) in [(ARRAY, value), (CHAIN, last)] {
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
        set(heap, search, VALUE, Value::NULL)?;
        self.const_count += 1;
        Ok(index)
    }
}

/// The values of [`Tables::consts`].
const ARRAY: usize = 0;
const CHAIN: usize = 1;
const HASHES: usize = 2;
const SEARCH: usize = 3;

/// The values of a search: the constant that is looked for, the next one to
/// compare it with, the newest one that the new one would follow, how deep the
/// comparison is in tuples, how far it is in the bytes there, and from [`PATH`]
/// on the place in each tuple.
const VALUE: usize = 0;
const NEXT: usize = 1;
const LAST: usize = 2;
const DEPTH: usize = 3;
const OFFSET: usize = 4;
const PATH: usize = 5;

// For the tests of the work of one step.
#[cfg(test)]
std::thread_local! {
    pub(super) static COMPARED: core::cell::Cell<usize> = const { core::cell::Cell::new(0) };
}

fn charge(cost: &mut u32, work: usize) {
    let fuel = u32::try_from(work / 64).unwrap_or(u32::MAX);
    *cost = cost.saturating_add(fuel.max(1));
}

fn signed(number: i32) -> Result<Value, Fault> {
    Value::int(number).ok_or(Fault::Corrupt)
}

fn number(heap: &Heap<'_>, block: Value, at: usize) -> Result<i32, Fault> {
    get(heap, block, at)?.as_int().ok_or(Fault::Corrupt)
}

fn index_at(heap: &Heap<'_>, block: Value, at: usize) -> Result<usize, Fault> {
    usize::try_from(number(heap, block, at)?).map_err(|_| Fault::Corrupt)
}

/// A hash that constants which are strictly equal share, in the range of a
/// small integer, and the work for it. It looks at a bounded part of the
/// constant: tuples are taken level by level, from both ends, until there are
/// [`HASHED_VALUES`] values.
fn hash_of(heap: &Heap<'_>, value: Value) -> Result<(u32, usize), Fault> {
    let mut hash = 0x811c_9dc5_u32;
    let mut work = 0;
    let mut values = [value; HASHED_VALUES];
    let (mut at, mut len) = (0, 1);
    while at < len {
        let value = *values.get(at).ok_or(Fault::Corrupt)?;
        work += mix(heap, value, &mut hash)?;
        at += 1;
        if !matches!(value.class(), Class::Ref(_)) || heap.kind(value)? != Kind::Tuple {
            continue;
        }
        let items = heap.values(value)?.len();
        for taken in 0..items {
            let Some(free) = values.get_mut(len) else {
                break;
            };
            let from_end = taken / 2;
            let item = if taken % 2 == 0 {
                from_end
            } else {
                items - 1 - from_end
            };
            *free = get(heap, value, item)?;
            len += 1;
        }
    }
    Ok((hash >> 2, work))
}

/// Adds a value to a hash, of a tuple only its length. Gives the bytes taken.
fn mix(heap: &Heap<'_>, value: Value, hash: &mut u32) -> Result<usize, Fault> {
    let mut taken = 0;
    let mut add = |bytes: &[u8]| {
        taken += bytes.len();
        for &byte in bytes {
            *hash = (*hash ^ u32::from(byte)).wrapping_mul(0x0100_0193);
        }
    };
    let mut ends = |tag: u8, bytes: &[u8]| {
        add(&[tag]);
        add(&bytes.len().to_le_bytes());
        let first = bytes.len().min(HASHED_BYTES);
        add(bytes.get(..first).unwrap_or_default());
        let rest = first.max(bytes.len().saturating_sub(HASHED_BYTES));
        add(bytes.get(rest..).unwrap_or_default());
    };
    if let Some(text) = text(heap, value)? {
        ends(1, text);
    } else if !matches!(value.class(), Class::Ref(_)) {
        ends(0, &value.bits().to_le_bytes());
    } else {
        match heap.kind(value)? {
            Kind::Bytes => ends(2, heap.bytes(value)?),
            Kind::BigInt => {
                let words = heap.payload(value)?;
                ends(3, &[heap.flags(value)?]);
                ends(3, &words.len().to_le_bytes());
                let few = HASHED_BYTES / 4;
                let first = words.iter().take(few);
                for word in first.chain(words.iter().rev().take(few)) {
                    ends(3, &word.to_le_bytes());
                }
            }
            Kind::Float => ends(4, &float::get(heap, value)?.to_bits().to_le_bytes()),
            Kind::Tuple => ends(5, &heap.values(value)?.len().to_le_bytes()),
            _ => return Err(Fault::Corrupt),
        }
    }
    Ok(taken)
}

/// The text of a `str`, which in a tree is also a name.
fn text<'a>(heap: &'a Heap<'_>, value: Value) -> Result<Option<&'a [u8]>, Fault> {
    Ok(match value.class() {
        Class::Name(_) => Some(string::str_bytes(heap, value)?),
        Class::Ref(_) if heap.kind(value)? == Kind::Str => Some(string::str_bytes(heap, value)?),
        _ => None,
    })
}

/// A piece of the comparison of two runs of the same type, from `offset` on.
/// `None` means that the rest is equal so far and there is more.
fn run<T: PartialEq>(x: &[T], y: &[T], offset: &mut usize, work: &mut usize) -> Option<bool> {
    if x.len() != y.len() {
        return Some(false);
    }
    let size = size_of::<T>().max(1);
    let room = SEARCH_PIECE.saturating_sub(*work).max(ITEM_WORK) / size;
    let end = x.len().min(offset.saturating_add(room));
    *work = work.saturating_add((end.saturating_sub(*offset)) * size);
    if x.get(*offset..end) != y.get(*offset..end) {
        return Some(false);
    }
    *offset = end;
    (end >= x.len()).then_some(true)
}

/// `strictly_equal` of `emitcommon.c`: the same type and equal, and `-0.0` is
/// not `0.0`. It goes on from where `search` says, and `None` means that `work`
/// reached [`SEARCH_PIECE`] first, with the new place in `search`.
fn compare(
    heap: &mut Heap<'_>,
    a: Value,
    b: Value,
    search: Value,
    work: &mut usize,
) -> Result<Option<bool>, Stop> {
    // The tuples around the pair that is compared.
    let mut around = [(Value::NULL, Value::NULL); MAX_TUPLE_DEPTH];
    let mut depth = index_at(heap, search, DEPTH)?;
    let mut offset = index_at(heap, search, OFFSET)?;
    let (mut a, mut b) = (a, b);
    for (level, pair) in around.iter_mut().take(depth).enumerate() {
        let at = index_at(heap, search, PATH + level)?;
        *pair = (a, b);
        (a, b) = (get(heap, a, at)?, get(heap, b, at)?);
    }
    loop {
        if *work >= SEARCH_PIECE {
            set(heap, search, DEPTH, block::int(depth)?)?;
            set(heap, search, OFFSET, block::int(offset)?)?;
            return Ok(None);
        }
        *work += ITEM_WORK;
        let mut same = Some(a == b);
        if a != b {
            if let Some(x) = text(heap, a)? {
                same = match text(heap, b)? {
                    Some(y) => run(x, y, &mut offset, work),
                    None => Some(false),
                };
            } else if matches!(a.class(), Class::Ref(_)) && matches!(b.class(), Class::Ref(_)) {
                let kind = heap.kind(a)?;
                if heap.kind(b)? == kind {
                    same = match kind {
                        Kind::Bytes => run(heap.bytes(a)?, heap.bytes(b)?, &mut offset, work),
                        Kind::BigInt if heap.flags(a)? != heap.flags(b)? => Some(false),
                        Kind::BigInt => run(heap.payload(a)?, heap.payload(b)?, &mut offset, work),
                        Kind::Float => {
                            let x = float::get(heap, a)?;
                            let y = float::get(heap, b)?;
                            Some(x == y && (x != 0.0 || x.to_bits() == y.to_bits()))
                        }
                        Kind::Tuple => {
                            let len = heap.values(a)?.len();
                            if heap.values(b)?.len() == len && len > 0 {
                                let pair = around.get_mut(depth).ok_or(CompileError::TooDeep)?;
                                *pair = (a, b);
                                set(heap, search, PATH + depth, signed(0)?)?;
                                depth += 1;
                                (a, b) = (get(heap, a, 0)?, get(heap, b, 0)?);
                                continue;
                            }
                            Some(heap.values(b)?.len() == len)
                        }
                        _ => return Err(Fault::Corrupt.into()),
                    };
                }
            }
        }
        match same {
            // The same pair again, further on.
            None => continue,
            Some(false) => return Ok(Some(false)),
            Some(true) => offset = 0,
        }
        // The next pair of items of the innermost tuples.
        loop {
            let Some(level) = depth.checked_sub(1) else {
                return Ok(Some(true));
            };
            let (x, y) = *around.get(level).ok_or(Fault::Corrupt)?;
            let at = index_at(heap, search, PATH + level)? + 1;
            if at < heap.values(x)?.len() {
                set(heap, search, PATH + level, block::int(at)?)?;
                (a, b) = (get(heap, x, at)?, get(heap, y, at)?);
                break;
            }
            depth = level;
        }
    }
}

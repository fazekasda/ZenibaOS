//! The storage of dictionaries: Python `dict`, module globals, instances and
//! keyword arguments. It keeps the order of insertion.
//!
//! A dictionary is a fixed block that refers to a block of entries, each a key,
//! a value and a hash, and, when there are more than a few, to an index block:
//! a hash table of entry numbers. Removing an entry leaves a hole. The holes go
//! when a full block of entries is rebuilt. A rebuild goes in steps, and all its
//! state is in the dictionary, so the collector sees it.

mod key;
mod probe;
#[cfg(test)]
mod tests;

pub(crate) use key::identity_hash;
pub use key::{direct_equal, direct_hash, fold_hash};
pub use probe::{Probe, Search};

use crate::heap::{Heap, Kind};
use crate::string::HASH_MASK;
use crate::{Fault, Value};
use probe::{Look, scan, start_slot};

// Raw words of the dictionary block.
const LEN: usize = 0;
/// Entries taken, holes included.
const USED: usize = 1;
/// Changes when a key comes or goes or an entry moves.
const VERSION: usize = 2;
const PHASE: usize = 3;
/// How far the phase has got, and the entries that a rebuild has moved.
const CURSOR: usize = 4;
const COPIED: usize = 5;
pub(crate) const RAW_WORDS: usize = 6;

// Values of the dictionary block. The last two exist during a rebuild.
const ENTRIES: usize = 0;
const INDEX: usize = 1;
const NEXT_ENTRIES: usize = 2;
const NEXT_INDEX: usize = 3;
const VALUES: usize = 4;

const IDLE: u32 = 0;
const ZERO: u32 = 1;
const COPY: u32 = 2;
const PAD: u32 = 3;

pub(crate) const ENTRY_WORDS: usize = 3;
/// Blocks of up to this many entries are searched in order and have no index.
const LINEAR_MAX: usize = 8;
const MIN_ENTRIES: usize = 4;
const DELETED: u32 = u32::MAX;
/// Words that one step of a rebuild writes, about 32 units of fuel.
const STEP_WORDS: usize = 512;
/// What moving one entry costs, in those words.
const COPY_COST: usize = 4;
/// What reading one place costs, in words.
const PLACE_WORDS: usize = 4;
/// Words of reading that every operation may do for what its caller charges.
/// What it reads past them is counted for the running step to pay.
const FREE_WORDS: usize = 16;

pub fn new_dict(heap: &mut Heap<'_>) -> Result<Value, Fault> {
    heap.alloc(Kind::Dict, RAW_WORDS + VALUES)
}

/// The number of keys.
pub fn len(heap: &Heap<'_>, dict: Value) -> Result<usize, Fault> {
    Ok(field(heap, dict, LEN)? as usize)
}

/// Whether the dictionary had no entry since it was made or cleared.
pub(crate) fn never_filled(heap: &Heap<'_>, dict: Value) -> Result<bool, Fault> {
    Ok(len(heap, dict)? == 0 && block(heap, dict, ENTRIES)?.is_null())
}

/// The value of a key that needs no Python code. Stored keys that would need
/// `__eq__` count as different, which suits lookups by name.
pub fn get(heap: &Heap<'_>, dict: Value, key: Value) -> Result<Option<Value>, Fault> {
    let hash = direct_hash(heap, key)?.ok_or(Fault::Corrupt)?;
    get_hashed(heap, dict, key, hash)
}

/// [`get`] with the [`direct_hash`] of the key, for a caller that looks in many
/// dictionaries: a `str` is read once to hash it, not once for each.
pub(crate) fn get_hashed(
    heap: &Heap<'_>,
    dict: Value,
    key: Value,
    hash: u32,
) -> Result<Option<Value>, Fault> {
    Ok(match locate_hashed(heap, dict, key, hash)? {
        Some(entry) => Some(entry_at(heap, dict, entry)?.1),
        None => None,
    })
}

/// Counts what an operation read, past the words that are free.
fn note_read(heap: &Heap<'_>, words: usize) {
    heap.note_read(words.saturating_sub(FREE_WORDS));
}

/// Stores under a key that needs no Python code. `false` means that the
/// dictionary is being rebuilt and the call has to be repeated. Every store
/// that a program can repeat without bound goes through this or through
/// [`reserve_step`], so that a large dictionary grows in steps.
pub fn set_step(heap: &mut Heap<'_>, dict: Value, key: Value, value: Value) -> Result<bool, Fault> {
    if locate(heap, dict, key)?.is_some() {
        // A rebuild moves entries, so finish it before taking the number.
        finish(heap, dict)?;
        let entry = locate(heap, dict, key)?.ok_or(Fault::Corrupt)?;
        set_value(heap, dict, entry, value)?;
        return Ok(true);
    }
    if !reserve_step(heap, dict)? {
        return Ok(false);
    }
    let hash = direct_hash(heap, key)?.ok_or(Fault::Corrupt)?;
    if insert_new(heap, dict, key, hash, value)? {
        Ok(true)
    } else {
        Err(Fault::Corrupt)
    }
}

/// [`set_step`] in one go, for dictionaries that Rust fills to a known size,
/// such as keyword arguments.
pub fn set(heap: &mut Heap<'_>, dict: Value, key: Value, value: Value) -> Result<(), Fault> {
    while !set_step(heap, dict, key, value)? {}
    Ok(())
}

/// Removes a key that needs no Python code. `false` if it was not there.
pub fn delete(heap: &mut Heap<'_>, dict: Value, key: Value) -> Result<bool, Fault> {
    if locate(heap, dict, key)?.is_none() {
        return Ok(false);
    }
    finish(heap, dict)?;
    let entry = locate(heap, dict, key)?.ok_or(Fault::Corrupt)?;
    remove(heap, dict, entry)?;
    Ok(true)
}

/// The key and value of an entry that a search found.
pub fn entry_at(heap: &Heap<'_>, dict: Value, entry: usize) -> Result<(Value, Value), Fault> {
    let entries = block(heap, dict, ENTRIES)?;
    let [key, value, _] = triple(heap, entries, entry)?;
    if key.is_null() {
        return Err(Fault::Corrupt);
    }
    Ok((key, value))
}

/// Replaces the value of an entry that a search found in this step.
pub fn set_value(
    heap: &mut Heap<'_>,
    dict: Value,
    entry: usize,
    value: Value,
) -> Result<(), Fault> {
    check_stable(heap, dict)?;
    entry_at(heap, dict, entry)?;
    let entries = block(heap, dict, ENTRIES)?;
    put(heap, entries, entry * ENTRY_WORDS + 1, value)
}

/// Adds a key that a search in this step did not find. `false` means that
/// there is no room: repeat [`reserve_step`] until it is done, then search
/// again. It allocates nothing.
pub fn insert_new(
    heap: &mut Heap<'_>,
    dict: Value,
    key: Value,
    hash: u32,
    value: Value,
) -> Result<bool, Fault> {
    check_stable(heap, dict)?;
    if hash > HASH_MASK || key.is_null() {
        return Err(Fault::Corrupt);
    }
    let entries = block(heap, dict, ENTRIES)?;
    let used = field(heap, dict, USED)? as usize;
    if used >= capacity(heap, entries)? {
        return Ok(false);
    }
    let stored = Value::int(hash.cast_signed()).ok_or(Fault::Corrupt)?;
    let at = used * ENTRY_WORDS;
    put(heap, entries, at, key)?;
    put(heap, entries, at + 1, value)?;
    put(heap, entries, at + 2, stored)?;
    let index = block(heap, dict, INDEX)?;
    if !index.is_null() {
        place(heap, index, hash, used)?;
    }
    set_field(heap, dict, USED, used as u32 + 1)?;
    let len = field(heap, dict, LEN)?;
    set_field(heap, dict, LEN, len + 1)?;
    touch(heap, dict)?;
    Ok(true)
}

/// Removes an entry that a search found in this step.
pub fn remove(heap: &mut Heap<'_>, dict: Value, entry: usize) -> Result<(), Fault> {
    check_stable(heap, dict)?;
    entry_at(heap, dict, entry)?;
    let entries = block(heap, dict, ENTRIES)?;
    let index = block(heap, dict, INDEX)?;
    if !index.is_null() {
        let [_, _, hash] = triple(heap, entries, entry)?;
        let hash = hash.as_int().ok_or(Fault::Corrupt)?.cast_unsigned();
        let slots = heap.raw_mut(index)?;
        let mask = slots.len().checked_sub(1).ok_or(Fault::Corrupt)?;
        let start = start_slot(hash, slots.len());
        let n = (0..slots.len())
            .find(|&n| slots.get((start + n) & mask) == Some(&(entry as u32 + 1)))
            .ok_or(Fault::Corrupt)?;
        *slots.get_mut((start + n) & mask).ok_or(Fault::Corrupt)? = DELETED;
        note_read(heap, (n + 1) * PLACE_WORDS);
    }
    for word in 0..ENTRY_WORDS {
        put(heap, entries, entry * ENTRY_WORDS + word, Value::NULL)?;
    }
    let len = field(heap, dict, LEN)?;
    set_field(heap, dict, LEN, len.checked_sub(1).ok_or(Fault::Corrupt)?)?;
    touch(heap, dict)
}

/// A new dictionary with the keys and values of `source`. It hashes and
/// compares nothing, and takes one long step for a large dictionary.
pub fn copy(heap: &mut Heap<'_>, source: Value) -> Result<Value, Fault> {
    let made = new_dict(heap)?;
    for entry in 0..used(heap, source)? {
        let [key, value, hash] = triple(heap, block(heap, source, ENTRIES)?, entry)?;
        if key.is_null() {
            continue;
        }
        let hash = hash.as_int().ok_or(Fault::Corrupt)?.cast_unsigned();
        while !insert_new(heap, made, key, hash, value)? {
            while !reserve_step(heap, made)? {}
        }
    }
    Ok(made)
}

/// Gives `into` the keys of `from`, which is left empty. `into` stays the same
/// dictionary, so a search that is under way there begins again. It allocates
/// nothing.
pub(crate) fn take(heap: &mut Heap<'_>, into: Value, from: Value) -> Result<(), Fault> {
    finish(heap, from)?;
    clear(heap, into)?;
    for n in [ENTRIES, INDEX] {
        let moved = block(heap, from, n)?;
        set_block(heap, into, n, moved)?;
        set_block(heap, from, n, Value::NULL)?;
    }
    for n in [LEN, USED] {
        let word = field(heap, from, n)?;
        set_field(heap, into, n, word)?;
        set_field(heap, from, n, 0)?;
    }
    touch(heap, into)?;
    touch(heap, from)
}

/// The sum of the hashes of the keys, which does not depend on their order.
pub(crate) fn hash_sum(heap: &Heap<'_>, dict: Value) -> Result<u32, Fault> {
    let mut sum = 0u32;
    for entry in 0..used(heap, dict)? {
        let [key, _, hash] = triple(heap, block(heap, dict, ENTRIES)?, entry)?;
        if !key.is_null() {
            let hash = hash.as_int().ok_or(Fault::Corrupt)?;
            sum = sum.wrapping_add(hash.cast_unsigned());
        }
    }
    Ok(sum & HASH_MASK)
}

/// The last entry that is in use: its number, key and value.
pub fn last_entry(heap: &Heap<'_>, dict: Value) -> Result<Option<(usize, Value, Value)>, Fault> {
    let entries = block(heap, dict, ENTRIES)?;
    for entry in (0..used(heap, dict)?).rev() {
        let [key, value, _] = triple(heap, entries, entry)?;
        if !key.is_null() {
            return Ok(Some((entry, key, value)));
        }
    }
    Ok(None)
}

/// Completes a rebuild that is under way, so that an entry can be removed.
pub fn settle(heap: &mut Heap<'_>, dict: Value) -> Result<(), Fault> {
    finish(heap, dict)
}

/// Removes every key and gives the storage back.
pub fn clear(heap: &mut Heap<'_>, dict: Value) -> Result<(), Fault> {
    for n in 0..VALUES {
        let old = block(heap, dict, n)?;
        if !old.is_null() {
            set_block(heap, dict, n, Value::NULL)?;
            heap.free(old)?;
        }
    }
    for n in [LEN, USED, PHASE, CURSOR, COPIED] {
        set_field(heap, dict, n, 0)?;
    }
    touch(heap, dict)
}

/// Words that completing a rebuild under way writes at most, 0 without one. An
/// operation that completes it charges this much fuel.
pub fn rebuild_cost(heap: &Heap<'_>, dict: Value) -> Result<usize, Fault> {
    if field(heap, dict, PHASE)? == IDLE {
        return Ok(0);
    }
    let entries = capacity_for(len(heap, dict)?.saturating_add(1))?;
    Ok(entries.saturating_mul(ENTRY_WORDS + 2))
}

/// Words that [`set_step`] with this key writes at most: one piece of a
/// rebuild, or all that is left of it when the key is there already.
pub fn store_cost(heap: &Heap<'_>, dict: Value, key: Value) -> Result<usize, Fault> {
    let idle = field(heap, dict, PHASE)? == IDLE;
    if idle && (field(heap, dict, USED)? as usize) < capacity(heap, block(heap, dict, ENTRIES)?)? {
        return Ok(0);
    }
    if locate(heap, dict, key)?.is_some() {
        return rebuild_cost(heap, dict);
    }
    let entries = capacity_for(len(heap, dict)?.saturating_add(1))?;
    Ok(entries.saturating_mul(ENTRY_WORDS + 2).min(STEP_WORDS))
}

/// Words that [`set`] with this key writes at most: a new key that finds the
/// block full, or a rebuild under way, takes the whole rebuild.
pub fn set_cost(heap: &Heap<'_>, dict: Value, key: Value) -> Result<usize, Fault> {
    let idle = field(heap, dict, PHASE)? == IDLE;
    if idle && (field(heap, dict, USED)? as usize) < capacity(heap, block(heap, dict, ENTRIES)?)? {
        return Ok(0);
    }
    // A value of a key that is there is replaced without a rebuild.
    if idle && locate(heap, dict, key)?.is_some() {
        return Ok(0);
    }
    let entries = capacity_for(len(heap, dict)?.saturating_add(1))?;
    Ok(entries.saturating_mul(ENTRY_WORDS + 2))
}

/// Words that [`delete`] of this key writes at most to complete a rebuild.
pub fn delete_cost(heap: &Heap<'_>, dict: Value, key: Value) -> Result<usize, Fault> {
    match locate(heap, dict, key)? {
        Some(_) => rebuild_cost(heap, dict),
        None => Ok(0),
    }
}

/// The number of entries that a walk goes over, deleted ones included.
pub(crate) fn used(heap: &Heap<'_>, dict: Value) -> Result<usize, Fault> {
    Ok(field(heap, dict, USED)? as usize)
}

/// The first entry at or after `position`: the position to go on from, the key
/// and the value. Start at 0. Changes to the dictionary between two calls can
/// make it skip or repeat keys, as in MicroPython, but never fail. It ends,
/// unless the program keeps adding keys until memory runs out.
pub fn next_entry(
    heap: &Heap<'_>,
    dict: Value,
    position: usize,
) -> Result<Option<(usize, Value, Value)>, Fault> {
    next_entry_before(heap, dict, position, usize::MAX)
}

/// [`next_entry`] that goes over no entry at or after `end`, for a caller that
/// bounds its step: deleted entries count too.
pub(crate) fn next_entry_before(
    heap: &Heap<'_>,
    dict: Value,
    position: usize,
    end: usize,
) -> Result<Option<(usize, Value, Value)>, Fault> {
    let used = (field(heap, dict, USED)? as usize).min(end);
    let entries = block(heap, dict, ENTRIES)?;
    for entry in position..used {
        let [key, value, _] = triple(heap, entries, entry)?;
        if !key.is_null() {
            return Ok(Some((entry + 1, key, value)));
        }
    }
    Ok(None)
}

/// What [`next_entry_within`] found.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Stretch {
    /// The position to go on from, the key and the value.
    Entry(usize, Value, Value),
    /// Only deleted entries: go on from here, in a later step.
    More(usize),
    End,
}

/// [`next_entry`] that looks at no more than `count` entries, for a walk whose
/// steps have a bound however many keys were deleted. With it, the words it
/// has read, which the step charges.
///
/// The count is meant for a whole step: a caller that asks again in the same
/// step gives what is left of it.
pub(crate) fn next_entry_within(
    heap: &Heap<'_>,
    dict: Value,
    position: usize,
    count: usize,
) -> Result<(Stretch, usize), Fault> {
    let used = field(heap, dict, USED)? as usize;
    let end = position.saturating_add(count).min(used);
    let found = next_entry_before(heap, dict, position, end)?;
    let (stretch, next) = match found {
        Some((next, key, value)) => (Stretch::Entry(next, key, value), next),
        None if end < used => (Stretch::More(end), end),
        None => (Stretch::End, used),
    };
    let looked = next.saturating_sub(position);
    Ok((stretch, looked.saturating_mul(ENTRY_WORDS)))
}

/// Makes room for one more key. `false` means call again. `NoSpace` comes
/// from the first call of a rebuild and changes nothing. Do not search
/// between the calls: a search finishes the rebuild at once.
pub fn reserve_step(heap: &mut Heap<'_>, dict: Value) -> Result<bool, Fault> {
    if field(heap, dict, PHASE)? == IDLE {
        let entries = block(heap, dict, ENTRIES)?;
        if (field(heap, dict, USED)? as usize) < capacity(heap, entries)? {
            return Ok(true);
        }
        begin(heap, dict)?;
    }
    advance(heap, dict)
}

/// Completes a rebuild that is under way. It allocates nothing.
fn finish(heap: &mut Heap<'_>, dict: Value) -> Result<(), Fault> {
    if field(heap, dict, PHASE)? != IDLE {
        while !advance(heap, dict)? {}
    }
    Ok(())
}

/// Entries for a rebuild of a dictionary with `len` keys: a power of two with
/// room for half as many again, which may be fewer than before.
fn capacity_for(len: usize) -> Result<usize, Fault> {
    len.checked_add(len / 2 + 1)
        .and_then(usize::checked_next_power_of_two)
        .map(|n| n.max(MIN_ENTRIES))
        .ok_or(Fault::NoSpace)
}

/// Allocates the new blocks. Nothing has changed if it fails.
fn begin(heap: &mut Heap<'_>, dict: Value) -> Result<(), Fault> {
    let entries = capacity_for(len(heap, dict)?.saturating_add(1))?;
    let words = entries.checked_mul(ENTRY_WORDS).ok_or(Fault::NoSpace)?;
    let new_entries = heap.alloc_filling(Kind::Values, words)?;
    let new_index = if entries > LINEAR_MAX {
        // Twice as many slots as entries: a search always meets an empty one.
        heap.alloc_uninit(entries.checked_mul(2).ok_or(Fault::NoSpace)?)?
    } else {
        Value::NULL
    };
    set_block(heap, dict, NEXT_ENTRIES, new_entries)?;
    set_block(heap, dict, NEXT_INDEX, new_index)?;
    set_field(heap, dict, CURSOR, 0)?;
    set_field(heap, dict, COPIED, 0)?;
    set_field(heap, dict, PHASE, ZERO)
}

/// One step of a rebuild. `true` when the new blocks are in place.
fn advance(heap: &mut Heap<'_>, dict: Value) -> Result<bool, Fault> {
    #[cfg(test)]
    crate::host::largest::piece();
    let mut budget = STEP_WORDS;
    let new_entries = block(heap, dict, NEXT_ENTRIES)?;
    let new_index = block(heap, dict, NEXT_INDEX)?;

    if field(heap, dict, PHASE)? == ZERO {
        if !new_index.is_null() {
            let start = field(heap, dict, CURSOR)? as usize;
            let slots = heap.raw_mut(new_index)?;
            let end = slots.len().min(start + budget);
            slots.get_mut(start..end).ok_or(Fault::Corrupt)?.fill(0);
            budget -= end - start;
            if end < slots.len() {
                set_field(heap, dict, CURSOR, end as u32)?;
                return Ok(false);
            }
        }
        set_field(heap, dict, CURSOR, 0)?;
        set_field(heap, dict, PHASE, COPY)?;
    }

    if field(heap, dict, PHASE)? == COPY {
        let entries = block(heap, dict, ENTRIES)?;
        let used = field(heap, dict, USED)? as usize;
        let mut from = field(heap, dict, CURSOR)? as usize;
        let mut to = field(heap, dict, COPIED)? as usize;
        while from < used && budget >= COPY_COST {
            let entry = triple(heap, entries, from)?;
            let [key, _, hash] = entry;
            let mut cost = COPY_COST;
            if !key.is_null() {
                heap.fill(new_entries, &entry)?;
                if !new_index.is_null() {
                    let hash = hash.as_int().ok_or(Fault::Corrupt)?.cast_unsigned();
                    // Names with one hash make long runs of slots.
                    cost = cost.max(place(heap, new_index, hash, to)?);
                }
                to += 1;
            }
            from += 1;
            budget = budget.saturating_sub(cost);
        }
        set_field(heap, dict, COPIED, to as u32)?;
        if from < used {
            set_field(heap, dict, CURSOR, from as u32)?;
            return Ok(false);
        }
        // From here on the cursor counts the values written.
        set_field(heap, dict, CURSOR, (to * ENTRY_WORDS) as u32)?;
        set_field(heap, dict, PHASE, PAD)?;
    }

    if field(heap, dict, PHASE)? != PAD {
        return Err(Fault::Corrupt);
    }
    // The keys have not changed since `begin`, so this is the size it chose.
    let total = capacity_for(len(heap, dict)?.saturating_add(1))? * ENTRY_WORDS;
    let mut written = field(heap, dict, CURSOR)? as usize;
    let nulls = [Value::NULL; 32];
    while written < total && budget > 0 {
        let count = (total - written).min(budget).min(nulls.len());
        heap.fill(new_entries, nulls.get(..count).ok_or(Fault::Corrupt)?)?;
        written += count;
        budget -= count;
    }
    if written < total {
        set_field(heap, dict, CURSOR, written as u32)?;
        return Ok(false);
    }

    let old_entries = block(heap, dict, ENTRIES)?;
    let old_index = block(heap, dict, INDEX)?;
    set_block(heap, dict, ENTRIES, new_entries)?;
    set_block(heap, dict, INDEX, new_index)?;
    set_block(heap, dict, NEXT_ENTRIES, Value::NULL)?;
    set_block(heap, dict, NEXT_INDEX, Value::NULL)?;
    let copied = field(heap, dict, COPIED)?;
    set_field(heap, dict, USED, copied)?;
    set_field(heap, dict, PHASE, IDLE)?;
    // A step that goes on is charged by its caller. This one reports success.
    heap.note_read(STEP_WORDS.saturating_sub(budget));
    touch(heap, dict)?;
    for old in [old_entries, old_index] {
        if !old.is_null() {
            heap.free(old)?;
        }
    }
    Ok(true)
}

/// The entry of a key that needs no Python code.
fn locate(heap: &Heap<'_>, dict: Value, key: Value) -> Result<Option<usize>, Fault> {
    let hash = direct_hash(heap, key)?.ok_or(Fault::Corrupt)?;
    locate_hashed(heap, dict, key, hash)
}

fn locate_hashed(
    heap: &Heap<'_>,
    dict: Value,
    key: Value,
    hash: u32,
) -> Result<Option<usize>, Fault> {
    let (mut visited, mut read) = (0, 0);
    let found = loop {
        match scan(heap, dict, key, hash, &mut visited, u32::MAX, &mut read)? {
            Look::Same(entry) => break Some(entry),
            // A stored key that needs `__eq__` counts as different.
            Look::Ask(_) | Look::More => {}
            Look::Absent => break None,
        }
    };
    note_read(heap, read);
    Ok(found)
}

/// Whether a look-up of `key`, which needs no Python code itself, has to ask
/// Python: a stored key with its hash comes before any that is equal to it.
pub(crate) fn asks(heap: &Heap<'_>, dict: Value, key: Value) -> Result<bool, Fault> {
    let hash = direct_hash(heap, key)?.ok_or(Fault::Corrupt)?;
    let (mut visited, mut read) = (0, 0);
    let asks = loop {
        match scan(heap, dict, key, hash, &mut visited, u32::MAX, &mut read)? {
            Look::Ask(_) => break true,
            Look::More => {}
            Look::Same(_) | Look::Absent => break false,
        }
    };
    note_read(heap, read);
    Ok(asks)
}

/// The slot of an index of this size where the search for a key begins, for a
/// test that makes names collide.
#[cfg(test)]
pub(crate) fn home_slot(hash: u32, slots: usize) -> usize {
    start_slot(hash, slots)
}

/// Puts an entry number into the first free slot of an index, and says how
/// many slots it read.
fn place(heap: &mut Heap<'_>, index: Value, hash: u32, entry: usize) -> Result<usize, Fault> {
    let slots = heap.raw_mut(index)?;
    let mask = slots.len().checked_sub(1).ok_or(Fault::Corrupt)?;
    let start = start_slot(hash, slots.len());
    for n in 0..slots.len() {
        let slot = slots.get_mut((start + n) & mask).ok_or(Fault::Corrupt)?;
        if *slot == 0 || *slot == DELETED {
            *slot = entry as u32 + 1;
            note_read(heap, (n + 1) * PLACE_WORDS);
            return Ok(n + 1);
        }
    }
    Err(Fault::Corrupt)
}

fn check_stable(heap: &Heap<'_>, dict: Value) -> Result<(), Fault> {
    if field(heap, dict, PHASE)? == IDLE {
        Ok(())
    } else {
        Err(Fault::Corrupt)
    }
}

fn field(heap: &Heap<'_>, dict: Value, n: usize) -> Result<u32, Fault> {
    if heap.kind(dict)? != Kind::Dict {
        return Err(Fault::Corrupt);
    }
    heap.payload(dict)?.get(n).copied().ok_or(Fault::Corrupt)
}

fn set_field(heap: &mut Heap<'_>, dict: Value, n: usize, word: u32) -> Result<(), Fault> {
    *heap.raw_mut(dict)?.get_mut(n).ok_or(Fault::Corrupt)? = word;
    Ok(())
}

/// Marks the keys or their places as changed.
fn touch(heap: &mut Heap<'_>, dict: Value) -> Result<(), Fault> {
    let version = field(heap, dict, VERSION)?;
    set_field(heap, dict, VERSION, version.wrapping_add(1) & HASH_MASK)
}

fn block(heap: &Heap<'_>, dict: Value, n: usize) -> Result<Value, Fault> {
    heap.values(dict)?.get(n).ok_or(Fault::Corrupt)
}

fn set_block(heap: &mut Heap<'_>, dict: Value, n: usize, value: Value) -> Result<(), Fault> {
    put(heap, dict, n, value)
}

fn put(heap: &mut Heap<'_>, block: Value, n: usize, value: Value) -> Result<(), Fault> {
    if heap.values_mut(block)?.set(n, value) {
        Ok(())
    } else {
        Err(Fault::Corrupt)
    }
}

/// The number of entries that a block has room for, 0 for no block.
fn capacity(heap: &Heap<'_>, entries: Value) -> Result<usize, Fault> {
    if entries.is_null() {
        return Ok(0);
    }
    Ok(heap.values(entries)?.len() / ENTRY_WORDS)
}

fn triple(heap: &Heap<'_>, entries: Value, entry: usize) -> Result<[Value; 3], Fault> {
    let values = heap.values(entries)?;
    let at = entry.checked_mul(ENTRY_WORDS).ok_or(Fault::Corrupt)?;
    match (values.get(at), values.get(at + 1), values.get(at + 2)) {
        (Some(key), Some(value), Some(hash)) => Ok([key, value, hash]),
        _ => Err(Fault::Corrupt),
    }
}

//! Interned names that are not static, in the arena.
//!
//! A name is a `str` block with the flag [`INTERNED`]. The table is a raw block
//! of slots, each a reference and its hash, probed linearly. A raw block is not
//! traced, so the table is weak: a clean-up between mark and sweep turns the
//! slots of dead names into tombstones.

use super::find_static;
use crate::heap::{Heap, Kind};
use crate::string::{self, INTERNED, hash_bytes};
use crate::{Fault, Value};

const EMPTY: u32 = 0;
/// A removed name. It is no reference.
const DELETED: u32 = 1;
const SLOT_WORDS: usize = 2;
const MIN_SLOTS: usize = 64;
/// Slots that one unit of fuel pays for in the clean-up.
const SLOTS_PER_FUEL: u32 = 8;

/// The text of a name was not valid UTF-8.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct NotUtf8;

/// The table of interned names. The owner keeps it next to the heap, gives its
/// roots to each collection and calls [`Names::sweep_step`] at
/// [`Progress::Marked`](crate::heap::Progress::Marked).
pub struct Names {
    /// The block of slots, `NULL` before the first name.
    table: Value,
    /// Names in the table, and slots that are not empty.
    live: u32,
    filled: u32,
    /// The next slot of the clean-up.
    cursor: u32,
}

impl Default for Names {
    fn default() -> Self {
        Self::new()
    }
}

impl Names {
    pub const fn new() -> Self {
        Self {
            table: Value::NULL,
            live: 0,
            filled: 0,
            cursor: 0,
        }
    }

    /// The number of interned names, static ones not counted.
    pub fn len(&self) -> usize {
        self.live as usize
    }

    pub fn is_empty(&self) -> bool {
        self.live == 0
    }

    /// The one value for this text: the static name if there is one, else a
    /// `str` block that is shared by all. The inner error is for a text that is
    /// not UTF-8.
    ///
    /// `NoSpace` changes nothing. Growing the table is one step that takes time
    /// in proportion to the number of names. A call during a collection is
    /// [`Fault::Corrupt`]: the sweep may be about to free a name that a
    /// look-up would return.
    pub fn intern(
        &mut self,
        heap: &mut Heap<'_>,
        text: &[u8],
    ) -> Result<Result<Value, NotUtf8>, Fault> {
        heap.check_idle()?;
        if let Some(name) = find_static(text) {
            return Ok(Ok(name));
        }
        if core::str::from_utf8(text).is_err() {
            return Ok(Err(NotUtf8));
        }
        let hash = hash_bytes(text);
        if let Some(name) = self.find(heap, text, hash)? {
            return Ok(Ok(name));
        }

        // Everything is allocated before the table changes.
        let name = string::alloc_text(heap, Kind::Str, text)?;
        self.add(heap, name, hash)?;
        Ok(Ok(name))
    }

    /// As [`Self::intern`] for a `str` that already lies in the arena, such as
    /// a name that a program computed. If there is no name with this text yet,
    /// the block itself becomes the name. Any other value is
    /// [`Fault::Corrupt`].
    pub fn intern_value(
        &mut self,
        heap: &mut Heap<'_>,
        value: Value,
    ) -> Result<Result<Value, NotUtf8>, Fault> {
        heap.check_idle()?;
        let text = string::str_bytes(heap, value)?;
        if let Some(name) = find_static(text) {
            return Ok(Ok(name));
        }
        if core::str::from_utf8(text).is_err() {
            return Ok(Err(NotUtf8));
        }
        let hash = hash_bytes(text);
        if let Some(name) = self.find(heap, text, hash)? {
            return Ok(Ok(name));
        }
        self.add(heap, value, hash)?;
        Ok(Ok(value))
    }

    /// Puts a `str` block whose text is in no name into the table.
    fn add(&mut self, heap: &mut Heap<'_>, name: Value, hash: u32) -> Result<(), Fault> {
        let slots = slot_count(heap, self.table)?;
        if (self.filled as usize + 1) * 4 > slots * 3 {
            self.rebuild(heap)?;
        }
        heap.set_flags(name, INTERNED)?;
        self.insert(heap, name, hash)
    }

    /// Gives the table itself to a collection, after `gc_start`.
    pub fn mark_roots(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        self.cursor = 0;
        heap.mark_root(self.table)
    }

    /// Drops names that nothing refers to, between mark and sweep. `false`
    /// means call again; the collection must not go on before `true`.
    pub fn sweep_step(&mut self, heap: &mut Heap<'_>, fuel: u32) -> Result<bool, Fault> {
        let slots = slot_count(heap, self.table)?;
        let mut budget = fuel.max(1).saturating_mul(SLOTS_PER_FUEL);
        while (self.cursor as usize) < slots {
            if budget == 0 {
                return Ok(false);
            }
            budget -= 1;
            let at = self.cursor as usize * SLOT_WORDS;
            let word = *heap.payload(self.table)?.get(at).ok_or(Fault::Corrupt)?;
            if word != EMPTY && word != DELETED && !heap.is_marked(Value::from_bits(word))? {
                *heap
                    .raw_mut(self.table)?
                    .get_mut(at)
                    .ok_or(Fault::Corrupt)? = DELETED;
                self.live = self.live.checked_sub(1).ok_or(Fault::Corrupt)?;
            }
            self.cursor += 1;
        }
        Ok(true)
    }

    fn find(&self, heap: &Heap<'_>, text: &[u8], hash: u32) -> Result<Option<Value>, Fault> {
        let slots = slot_count(heap, self.table)?;
        if slots == 0 {
            return Ok(None);
        }
        let table = heap.payload(self.table)?;
        let start = start_slot(hash, slots);
        for n in 0..slots {
            let at = ((start + n) & (slots - 1)) * SLOT_WORDS;
            let Some(&[word, stored]) = table.get(at..at + SLOT_WORDS) else {
                return Err(Fault::Corrupt);
            };
            if word == EMPTY {
                break;
            }
            if word != DELETED && stored == hash {
                let name = Value::from_bits(word);
                if heap.bytes(name)? == text {
                    return Ok(Some(name));
                }
            }
        }
        Ok(None)
    }

    /// Puts a name that is not in the table into its first free slot.
    fn insert(&mut self, heap: &mut Heap<'_>, name: Value, hash: u32) -> Result<(), Fault> {
        let slots = slot_count(heap, self.table)?;
        let empty = place(heap.raw_mut(self.table)?, slots, name.bits(), hash)?;
        self.live += 1;
        self.filled += u32::from(empty);
        Ok(())
    }

    /// Moves the names to a new table with room to grow and no tombstones.
    fn rebuild(&mut self, heap: &mut Heap<'_>) -> Result<(), Fault> {
        let slots = (self.live as usize + 1)
            .checked_mul(2)
            .and_then(usize::checked_next_power_of_two)
            .ok_or(Fault::NoSpace)?
            .max(MIN_SLOTS);
        let words = slots.checked_mul(SLOT_WORDS).ok_or(Fault::NoSpace)?;
        let new = heap.alloc(Kind::Raw, words)?;
        let old_slots = slot_count(heap, self.table)?;
        for n in 0..old_slots {
            let at = n * SLOT_WORDS;
            let Some(&[word, hash]) = heap.payload(self.table)?.get(at..at + SLOT_WORDS) else {
                return Err(Fault::Corrupt);
            };
            if word != EMPTY && word != DELETED {
                place(heap.raw_mut(new)?, slots, word, hash)?;
            }
        }
        if !self.table.is_null() {
            heap.free(self.table)?;
        }
        self.table = new;
        self.filled = self.live;
        Ok(())
    }
}

fn slot_count(heap: &Heap<'_>, table: Value) -> Result<usize, Fault> {
    if table.is_null() {
        return Ok(0);
    }
    let slots = heap.payload(table)?.len() / SLOT_WORDS;
    if slots.is_power_of_two() {
        Ok(slots)
    } else {
        Err(Fault::Corrupt)
    }
}

/// Fibonacci hashing: the high bits of the product depend on all of the hash.
fn start_slot(hash: u32, slots: usize) -> usize {
    let bits = slots.trailing_zeros();
    hash.wrapping_mul(0x9e37_79b1)
        .checked_shr(u32::BITS - bits)
        .unwrap_or(0) as usize
}

/// Writes a slot. `true` if it was empty and not a tombstone.
fn place(table: &mut [u32], slots: usize, word: u32, hash: u32) -> Result<bool, Fault> {
    let start = start_slot(hash, slots);
    for n in 0..slots {
        let at = ((start + n) & (slots - 1)) * SLOT_WORDS;
        let Some([slot, stored]) = table.get_mut(at..at + SLOT_WORDS) else {
            return Err(Fault::Corrupt);
        };
        if *slot == EMPTY || *slot == DELETED {
            let empty = *slot == EMPTY;
            *slot = word;
            *stored = hash;
            return Ok(empty);
        }
    }
    Err(Fault::Corrupt)
}

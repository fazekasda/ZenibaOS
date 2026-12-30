//! Looking a key up, in steps, also when Python has to compare.

use super::key::compared_words;
use super::{
    DELETED, ENTRIES, INDEX, PLACE_WORDS, USED, VERSION, block, direct_equal, field, finish,
    note_read, triple,
};
use crate::heap::Heap;
use crate::string::HASH_MASK;
use crate::{Fault, Value};

/// Places that one step of a search looks at.
const STEP_PLACES: u32 = 64;
/// How often a search begins again because the dictionary changed.
const MAX_RESTARTS: u32 = 8;
const NOT_STARTED: i32 = -1;
const NONE: i32 = -1;

/// What a step of a [`Search`] ended with.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Probe {
    /// The key is in this entry.
    Found(usize),
    Absent,
    /// Call `__eq__` for the key of this entry and the key that is sought, then
    /// give the outcome to [`Search::answer`].
    Compare(usize),
    /// Call [`Search::next`] again.
    More,
    /// The dictionary kept changing. The VM raises `RuntimeError`.
    Changed,
}

/// The state of one search. A frame keeps it in its slots with
/// [`Search::save`] and [`Search::load`].
///
/// A change of the keys, for example by an `__eq__` method, makes the search
/// begin again, a few times at most.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Search {
    hash: u32,
    /// The version of the dictionary that `visited` belongs to.
    version: i32,
    visited: u32,
    restarts: u32,
    /// The entry that Python is comparing.
    pending: i32,
}

impl Search {
    /// `hash` comes from [`direct_hash`](super::direct_hash) or from
    /// [`fold_hash`](super::fold_hash) of what `__hash__` returned.
    pub fn new(hash: u32) -> Self {
        Self {
            hash: hash & HASH_MASK,
            version: NOT_STARTED,
            visited: 0,
            restarts: 0,
            pending: NONE,
        }
    }

    pub fn hash(&self) -> u32 {
        self.hash
    }

    /// Looks further. A rebuild that is under way is completed first, so that
    /// an entry that is returned stays put until the next step.
    pub fn next(&mut self, heap: &mut Heap<'_>, dict: Value, key: Value) -> Result<Probe, Fault> {
        finish(heap, dict)?;
        self.pending = NONE;
        let version = field(heap, dict, VERSION)?.cast_signed();
        if version != self.version {
            if self.version != NOT_STARTED {
                if self.restarts >= MAX_RESTARTS {
                    return Ok(Probe::Changed);
                }
                self.restarts += 1;
            }
            self.version = version;
            self.visited = 0;
        }
        let (mut visited, mut read) = (self.visited, 0);
        let look = scan(
            heap,
            dict,
            key,
            self.hash,
            &mut visited,
            STEP_PLACES,
            &mut read,
        )?;
        self.visited = visited;
        note_read(heap, read);
        Ok(match look {
            Look::Same(entry) => Probe::Found(entry),
            Look::Ask(entry) => {
                self.pending = entry as i32;
                Probe::Compare(entry)
            }
            Look::Absent => Probe::Absent,
            Look::More => Probe::More,
        })
    }

    /// Goes on after [`Probe::Compare`], with what `__eq__` said. If the
    /// dictionary has changed since, the answer is dropped and the search
    /// begins again.
    pub fn answer(
        &mut self,
        heap: &mut Heap<'_>,
        dict: Value,
        key: Value,
        equal: bool,
    ) -> Result<Probe, Fault> {
        let entry = usize::try_from(self.pending).map_err(|_| Fault::Corrupt)?;
        finish(heap, dict)?;
        if equal && field(heap, dict, VERSION)?.cast_signed() == self.version {
            self.pending = NONE;
            return Ok(Probe::Found(entry));
        }
        self.next(heap, dict, key)
    }

    pub fn save(&self) -> [Value; 5] {
        let int = |n: i32| Value::int(n).unwrap_or(Value::NULL);
        [
            int(self.hash.cast_signed()),
            int(self.version),
            int(self.visited.cast_signed()),
            int(self.restarts.cast_signed()),
            int(self.pending),
        ]
    }

    pub fn load(slots: &[Value]) -> Result<Self, Fault> {
        let &[hash, version, visited, restarts, pending] = slots else {
            return Err(Fault::Corrupt);
        };
        let int = |value: Value| value.as_int().ok_or(Fault::Corrupt);
        Ok(Self {
            hash: int(hash)?.cast_unsigned(),
            version: int(version)?,
            visited: int(visited)?.cast_unsigned(),
            restarts: int(restarts)?.cast_unsigned(),
            pending: int(pending)?,
        })
    }
}

/// What a look at some places of a dictionary found.
pub(super) enum Look {
    Same(usize),
    /// An entry with the same hash that only Python can compare.
    Ask(usize),
    Absent,
    More,
}

/// The slot of an index where the search for a hash begins: the high bits of a
/// product with all of the hash in them.
pub(super) fn start_slot(hash: u32, slots: usize) -> usize {
    let bits = slots.trailing_zeros();
    hash.wrapping_mul(0x9e37_79b1)
        .checked_shr(u32::BITS - bits)
        .unwrap_or(0) as usize
}

/// Looks at up to `limit` places from `visited` on: entries in order where
/// there is no index, else slots from the hash's first one.
pub(super) fn scan(
    heap: &Heap<'_>,
    dict: Value,
    key: Value,
    hash: u32,
    visited: &mut u32,
    limit: u32,
    read: &mut usize,
) -> Result<Look, Fault> {
    let entries = block(heap, dict, ENTRIES)?;
    let index = block(heap, dict, INDEX)?;
    let slots = if index.is_null() {
        None
    } else {
        Some(heap.payload(index)?)
    };
    let places = match slots {
        Some(slots) if slots.len().is_power_of_two() => slots.len(),
        Some(_) => return Err(Fault::Corrupt),
        None => field(heap, dict, USED)? as usize,
    };
    let mut left = limit;
    while (*visited as usize) < places {
        if left == 0 {
            return Ok(Look::More);
        }
        left -= 1;
        *read = read.saturating_add(PLACE_WORDS);
        let n = *visited as usize;
        *visited += 1;
        let entry = match slots {
            None => n,
            Some(slots) => {
                let at = (start_slot(hash, places) + n) & (places - 1);
                match slots.get(at).copied().ok_or(Fault::Corrupt)? {
                    0 => return Ok(Look::Absent),
                    DELETED => continue,
                    entry => entry as usize - 1,
                }
            }
        };
        let [stored, _, stored_hash] = triple(heap, entries, entry)?;
        if stored.is_null() || stored_hash.as_int() != Some(hash.cast_signed()) {
            continue;
        }
        *read = read.saturating_add(compared_words(heap, stored, key)?);
        match direct_equal(heap, stored, key)? {
            Some(true) => return Ok(Look::Same(entry)),
            Some(false) => {}
            None => return Ok(Look::Ask(entry)),
        }
    }
    Ok(Look::Absent)
}

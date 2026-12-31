//! Process identities, wake-ups and the per-process storage that checks them.

use core::num::NonZeroU32;

use crate::Error;

/// The size of the process table: one foreground, two background and the REPL.
pub const PROCESSES: usize = 4;

/// A place in the process table.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Slot {
    Foreground,
    Background0,
    Background1,
    Repl,
}

impl Slot {
    pub const ALL: [Self; PROCESSES] = [
        Self::Foreground,
        Self::Background0,
        Self::Background1,
        Self::Repl,
    ];

    /// The element of a per-slot array. It cannot be out of range.
    pub(crate) fn of<T>(self, items: &[T; PROCESSES]) -> &T {
        let [a, b, c, d] = items;
        match self {
            Self::Foreground => a,
            Self::Background0 => b,
            Self::Background1 => c,
            Self::Repl => d,
        }
    }

    pub(crate) fn of_mut<T>(self, items: &mut [T; PROCESSES]) -> &mut T {
        let [a, b, c, d] = items;
        match self {
            Self::Foreground => a,
            Self::Background0 => b,
            Self::Background1 => c,
            Self::Repl => d,
        }
    }
}

/// One life of a slot. An id of an ended process never matches a later one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ProcessId {
    slot: Slot,
    generation: NonZeroU32,
}

impl ProcessId {
    pub const fn slot(self) -> Slot {
        self.slot
    }

    pub const fn generation(self) -> NonZeroU32 {
        self.generation
    }
}

/// The next number after `last`. It skips 0 when it wraps around.
pub(crate) fn following(last: u32) -> NonZeroU32 {
    NonZeroU32::new(last.wrapping_add(1)).unwrap_or(NonZeroU32::MIN)
}

/// Issues process ids. There is one for the whole system.
pub struct Generations {
    last: [u32; PROCESSES],
}

impl Generations {
    pub const fn new() -> Self {
        Self {
            last: [0; PROCESSES],
        }
    }

    pub fn issue(&mut self, slot: Slot) -> ProcessId {
        let last = slot.of_mut(&mut self.last);
        let generation = following(*last);
        *last = generation.get();
        ProcessId { slot, generation }
    }
}

impl Default for Generations {
    fn default() -> Self {
        Self::new()
    }
}

/// The processes that may go on. The caller of a method that returns one wakes
/// them. A woken process looks again, so a needless wake-up does no harm.
#[must_use = "wake these processes"]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct WakeSet(u8);

impl WakeSet {
    pub const EMPTY: Self = Self(0);

    pub const fn of(slot: Slot) -> Self {
        Self(1 << slot as u8)
    }

    pub fn insert(&mut self, slot: Slot) {
        self.0 |= Self::of(slot).0;
    }

    pub const fn contains(self, slot: Slot) -> bool {
        self.0 & Self::of(slot).0 != 0
    }

    pub const fn is_empty(self) -> bool {
        self.0 == 0
    }

    pub const fn union(self, other: Self) -> Self {
        Self(self.0 | other.0)
    }
}

/// State of each live process. Every access names the process, so the check for
/// a stale id is made here and nowhere else.
pub(crate) struct PerProcess<T> {
    cells: [Option<(NonZeroU32, T)>; PROCESSES],
}

impl<T> PerProcess<T> {
    pub(crate) const fn new() -> Self {
        Self {
            cells: [const { None }; PROCESSES],
        }
    }

    /// `Busy` while the slot holds a process that was not closed.
    pub(crate) fn start(&mut self, process: ProcessId, value: T) -> Result<(), Error> {
        let cell = process.slot.of_mut(&mut self.cells);
        if cell.is_some() {
            return Err(Error::Busy);
        }
        *cell = Some((process.generation, value));
        Ok(())
    }

    pub(crate) fn get(&self, process: ProcessId) -> Result<&T, Error> {
        match process.slot.of(&self.cells) {
            Some((generation, value)) if *generation == process.generation => Ok(value),
            _ => Err(Error::Stale),
        }
    }

    pub(crate) fn get_mut(&mut self, process: ProcessId) -> Result<&mut T, Error> {
        match process.slot.of_mut(&mut self.cells) {
            Some((generation, value)) if *generation == process.generation => Ok(value),
            _ => Err(Error::Stale),
        }
    }

    /// Frees the slot and hands back what the process had.
    pub(crate) fn close(&mut self, process: ProcessId) -> Result<T, Error> {
        self.get(process)?;
        let cell = process.slot.of_mut(&mut self.cells).take();
        cell.map(|(_, value)| value).ok_or(Error::Stale)
    }

    pub(crate) fn values(&self) -> impl Iterator<Item = &T> {
        self.cells.iter().flatten().map(|(_, value)| value)
    }

    pub(crate) fn iter_mut(&mut self) -> impl Iterator<Item = (Slot, &mut T)> {
        Slot::ALL
            .into_iter()
            .zip(self.cells.iter_mut())
            .filter_map(|(slot, cell)| cell.as_mut().map(|(_, value)| (slot, value)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn generations_differ_and_skip_zero() {
        let mut generations = Generations::new();
        let first = generations.issue(Slot::Repl);
        assert_eq!(first.generation().get(), 1);
        assert_ne!(generations.issue(Slot::Repl), first);
        assert_eq!(generations.issue(Slot::Foreground).generation().get(), 1);

        *Slot::Repl.of_mut(&mut generations.last) = u32::MAX - 1;
        assert_eq!(generations.issue(Slot::Repl).generation().get(), u32::MAX);
        assert_eq!(generations.issue(Slot::Repl).generation().get(), 1);
    }

    #[test]
    fn a_wake_set_holds_each_slot_on_its_own() {
        for slot in Slot::ALL {
            let set = WakeSet::of(slot);
            for other in Slot::ALL {
                assert_eq!(set.contains(other), other == slot);
            }
        }
        let mut set = WakeSet::EMPTY;
        assert!(set.is_empty());
        set.insert(Slot::Repl);
        set.insert(Slot::Foreground);
        assert!(set.contains(Slot::Repl) && set.contains(Slot::Foreground));
        assert!(!set.contains(Slot::Background0));
    }

    #[test]
    fn a_stale_id_reaches_nothing() {
        let mut generations = Generations::new();
        let old = generations.issue(Slot::Background0);
        let new = generations.issue(Slot::Background0);
        let mut table = PerProcess::new();
        assert_eq!(table.get(old), Err(Error::Stale));
        assert_eq!(table.start(old, 1), Ok(()));
        assert_eq!(table.start(new, 2), Err(Error::Busy));
        assert_eq!(table.close(new), Err(Error::Stale));
        assert_eq!(table.close(old), Ok(1));
        assert_eq!(table.start(new, 2), Ok(()));
        assert_eq!(table.get(old), Err(Error::Stale));
        assert_eq!(table.get_mut(old), Err(Error::Stale));
        assert_eq!(table.close(old), Err(Error::Stale));
        assert_eq!(table.get(new), Ok(&2));
    }
}

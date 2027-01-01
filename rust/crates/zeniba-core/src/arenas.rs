//! Where the arenas lie, without an allocator.
//!
//! The REPL has the first [`REPL_ARENA_KB`]. The arenas of the apps lie behind
//! it: one background arena at the start of that room, one at its end, and the
//! foreground arena between them, or at the side where no background arena is.
//! So every app that fits by the sum, which is what the supervisor asks, also
//! fits in one piece, in whatever order apps start and end.

use crate::id::Slot;
use crate::supervisor::REPL_ARENA_KB;

/// The arena of a background process. The placing holds only while all of them
/// have one size.
pub const BACKGROUND_ARENA_KB: u32 = 1024;

/// A piece of the room for arenas, in KB from its start.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Region {
    pub offset_kb: u32,
    pub kb: u32,
}

impl Region {
    fn overlaps(self, other: Self) -> bool {
        self.offset_kb < other.offset_kb.saturating_add(other.kb)
            && other.offset_kb < self.offset_kb.saturating_add(self.kb)
    }
}

/// Why an arena has no place.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Unplaced {
    /// This slot cannot have an arena of this size.
    Size,
    /// There is no room, or the slot has an arena.
    Full,
}

/// The places of the arenas.
pub struct Arenas {
    apps_kb: u32,
    /// Of the foreground and the two background slots, counted from the start
    /// of the room of the apps.
    taken: [Option<Region>; 3],
}

impl Arenas {
    /// `apps_kb` is what [`crate::supervisor::Supervisor::new`] takes.
    pub const fn new(apps_kb: u32) -> Self {
        Self {
            apps_kb,
            taken: [None; 3],
        }
    }

    /// The room that all arenas need together.
    pub const fn total_kb(&self) -> u32 {
        self.apps_kb.saturating_add(REPL_ARENA_KB)
    }

    /// A place for the arena of the process in `slot`.
    pub fn place(&mut self, slot: Slot, kb: u32) -> Result<Region, Unplaced> {
        let [foreground, first, second] = &mut self.taken;
        let (own, others) = match slot {
            Slot::Repl => {
                return match kb == REPL_ARENA_KB {
                    true => Ok(Region { offset_kb: 0, kb }),
                    false => Err(Unplaced::Size),
                };
            }
            Slot::Foreground => (foreground, [*first, *second]),
            Slot::Background0 => (first, [*foreground, *second]),
            Slot::Background1 => (second, [*foreground, *first]),
        };
        if kb == 0 || (slot != Slot::Foreground && kb != BACKGROUND_ARENA_KB) {
            return Err(Unplaced::Size);
        }
        if own.is_some() {
            return Err(Unplaced::Full);
        }
        let end = self.apps_kb.checked_sub(kb).ok_or(Unplaced::Full)?;
        let fits = |offset_kb: u32| {
            let region = Region { offset_kb, kb };
            let free = !others.iter().flatten().any(|&o| region.overlaps(o));
            (offset_kb <= end && free).then_some(region)
        };
        let region = match slot {
            Slot::Foreground => {
                // Room for a background arena in front, unless that takes the
                // room that the one at the end has.
                let at_end = self.apps_kb.checked_sub(BACKGROUND_ARENA_KB);
                let used = at_end.filter(|&at| others.iter().flatten().any(|o| o.offset_kb == at));
                let last = used.map_or(Some(end), |at| at.checked_sub(kb));
                last.and_then(|last| fits(last.min(BACKGROUND_ARENA_KB)))
            }
            _ => fits(0).or_else(|| fits(end)),
        };
        let region = region.ok_or(Unplaced::Full)?;
        *own = Some(region);
        Ok(Region {
            offset_kb: region.offset_kb.saturating_add(REPL_ARENA_KB),
            kb,
        })
    }

    /// The process of `slot` has been dropped.
    pub fn release(&mut self, slot: Slot) {
        let [foreground, first, second] = &mut self.taken;
        match slot {
            Slot::Foreground => *foreground = None,
            Slot::Background0 => *first = None,
            Slot::Background1 => *second = None,
            Slot::Repl => {}
        }
    }
}

#[cfg(test)]
mod tests;

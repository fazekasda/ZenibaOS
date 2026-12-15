// SPDX-License-Identifier: Apache-2.0
//! Network resource handles: which resource indices are in use, by which owner,
//! and whether an identity still names the resource it was issued for.
//!
//! The table stores identities only. A service keeps its own state in an array
//! of the same length and uses the index that a successful check returns.
//!
//! The table has no lock. The caller serializes access to it, and must check
//! an identity again whenever it has given up that exclusive access.
//!
//! Status rules for a presented identity, in the order they apply:
//!
//! - `STATUS_INVALID`: `reserved` is not zero or the index is outside the table.
//! - `STATUS_INVALID`: the identity belongs to another owner than the caller
//!   (`check_owned` only). This is decided from the two arguments alone, so the
//!   answer is the same whether or not the foreign resource is live.
//! - `STATUS_STALE`: any field differs from the live identity at that index, or
//!   the index holds no live resource.

use super::abi::{Identity, STATUS_INVALID, STATUS_NO_SPACE, STATUS_STALE, Status};

/// The process instance a resource belongs to. A binding takes it from the
/// runtime, never from a guest argument.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Owner {
    /// Life of the MicroPython VM.
    pub vm_epoch: u32,
    /// Process slot.
    pub slot: u8,
    /// Process instance within the slot.
    pub generation: u32,
}

impl Owner {
    fn of(identity: &Identity) -> Self {
        Self {
            vm_epoch: identity.vm_epoch,
            slot: identity.slot,
            generation: identity.generation,
        }
    }
}

#[derive(Copy, Clone)]
struct Entry {
    /// Sequence of the latest use. Zero before the first use, so an issued
    /// sequence is never zero. A free entry at `u32::MAX` is retired.
    sequence: u32,
    /// The identity issued for the current use, if any.
    live: Option<Identity>,
}

const UNUSED: Entry = Entry {
    sequence: 0,
    live: None,
};

/// A fixed table of `N` resource indices.
pub struct Handles<const N: usize> {
    vm_epoch: u32,
    entries: [Entry; N],
}

impl<const N: usize> Handles<N> {
    /// An empty table for one VM epoch. Does not compile if an index of the
    /// table would not fit `Identity::index`.
    pub const fn new(vm_epoch: u32) -> Self {
        const { assert!(N > 0 && N <= u16::MAX as usize + 1) };
        Self {
            vm_epoch,
            entries: [UNUSED; N],
        }
    }

    /// Take a free index for `owner`. `interface_epoch` is the current one.
    ///
    /// Gives `STATUS_STALE` if the owner is from another VM epoch, and
    /// `STATUS_NO_SPACE` if every index is live or retired.
    pub fn acquire(&mut self, owner: Owner, interface_epoch: u32) -> Result<Identity, Status> {
        if owner.vm_epoch != self.vm_epoch {
            return Err(STATUS_STALE);
        }
        for (index, entry) in self.entries.iter_mut().enumerate() {
            if entry.live.is_some() {
                continue;
            }
            // Wrapping could repeat an identity, so a used up index is skipped.
            let Some(sequence) = entry.sequence.checked_add(1) else {
                continue;
            };
            let identity = Identity {
                vm_epoch: owner.vm_epoch,
                generation: owner.generation,
                interface_epoch,
                sequence,
                // `new` checks that every index fits.
                index: index as u16,
                slot: owner.slot,
                reserved: 0,
            };
            entry.sequence = sequence;
            entry.live = Some(identity);
            return Ok(identity);
        }
        Err(STATUS_NO_SPACE)
    }

    /// Check an identity held by the service itself, such as the one that came
    /// back with a completion. Returns its index, which is below `N`.
    pub fn check(&self, identity: Identity) -> Result<usize, Status> {
        let index = usize::from(identity.index);
        let entry = self.entries.get(index).ok_or(STATUS_INVALID)?;
        if identity.reserved != 0 {
            return Err(STATUS_INVALID);
        }
        // The whole record is compared, so no field can be left out.
        if entry.live != Some(identity) {
            return Err(STATUS_STALE);
        }
        Ok(index)
    }

    /// Check an identity presented by a guest. `caller` is the calling
    /// instance. Every guest operation, closing included, must pass this first.
    pub fn check_owned(&self, caller: Owner, identity: Identity) -> Result<usize, Status> {
        if Owner::of(&identity) != caller {
            return Err(STATUS_INVALID);
        }
        self.check(identity)
    }

    /// End one use and free its index, which is returned for cleanup. A
    /// repeated release gives `STATUS_STALE` and changes nothing, also when the
    /// index is in use again.
    pub fn release(&mut self, identity: Identity) -> Result<usize, Status> {
        let index = self.check(identity)?;
        if let Some(entry) = self.entries.get_mut(index) {
            entry.live = None;
        }
        Ok(index)
    }

    /// Release everything `owner` holds, for an instance that stopped. `visit`
    /// receives each released identity once, in index order.
    pub fn release_owner(&mut self, owner: Owner, visit: impl FnMut(Identity)) {
        self.release_where(|identity| Owner::of(identity) == owner, visit);
    }

    /// Release everything acquired under an interface epoch other than
    /// `current`. `visit` receives each released identity once, in index order,
    /// so the caller can give its owner one terminal reason.
    ///
    /// Epochs compare by equality only. Call this at every epoch change, before
    /// any `acquire` with the new epoch.
    pub fn release_old_interface(&mut self, current: u32, visit: impl FnMut(Identity)) {
        self.release_where(|identity| identity.interface_epoch != current, visit);
    }

    /// Drop everything and start a new VM epoch. Retired indices become usable
    /// again. Nothing is visited: the caller clears all of its own state.
    ///
    /// Sequences start over, so only the epoch tells old identities from new
    /// ones. The caller must pass an epoch that no identity still held anywhere
    /// carries. The table can only check the previous one: an equal epoch gives
    /// `STATUS_INVALID` and changes nothing.
    pub fn reset(&mut self, vm_epoch: u32) -> Result<(), Status> {
        if vm_epoch == self.vm_epoch {
            return Err(STATUS_INVALID);
        }
        self.vm_epoch = vm_epoch;
        self.entries.fill(UNUSED);
        Ok(())
    }

    fn release_where(
        &mut self,
        matches: impl Fn(&Identity) -> bool,
        mut visit: impl FnMut(Identity),
    ) {
        for entry in &mut self.entries {
            if let Some(identity) = entry.live.take_if(|identity| matches(identity)) {
                visit(identity);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    const FOREGROUND: Owner = Owner {
        vm_epoch: 7,
        slot: 0,
        generation: 3,
    };
    const WORKER: Owner = Owner {
        vm_epoch: 7,
        slot: 1,
        generation: 3,
    };
    const LINK: u32 = 20;

    fn table<const N: usize>() -> Handles<N> {
        Handles::new(7)
    }

    #[test]
    fn acquire_returns_the_full_identity() {
        let mut handles = table::<2>();
        let first = handles.acquire(WORKER, LINK).unwrap();
        assert_eq!(
            first,
            Identity {
                vm_epoch: 7,
                generation: 3,
                interface_epoch: LINK,
                sequence: 1,
                index: 0,
                slot: 1,
                reserved: 0,
            }
        );
        let second = handles.acquire(WORKER, LINK).unwrap();
        assert_eq!(second.index, 1);
        assert_eq!(handles.check(first), Ok(0));
        assert_eq!(handles.check_owned(WORKER, second), Ok(1));
    }

    #[test]
    fn acquire_refuses_an_owner_of_another_vm() {
        let mut handles = table::<1>();
        let old = Owner {
            vm_epoch: 6,
            ..WORKER
        };
        assert_eq!(handles.acquire(old, LINK), Err(STATUS_STALE));
        assert_eq!(handles.acquire(WORKER, LINK).unwrap().sequence, 1);
    }

    #[test]
    fn reused_index_gets_a_new_identity() {
        let mut handles = table::<1>();
        let old = handles.acquire(WORKER, LINK).unwrap();
        assert_eq!(handles.release(old), Ok(0));
        assert_eq!(handles.check(old), Err(STATUS_STALE));

        let new = handles.acquire(WORKER, LINK).unwrap();
        assert_eq!(new.index, old.index);
        assert_eq!(new.sequence, old.sequence + 1);
        assert_eq!(handles.check(old), Err(STATUS_STALE));
        assert_eq!(handles.check_owned(WORKER, old), Err(STATUS_STALE));
        assert_eq!(handles.check(new), Ok(0));
    }

    #[test]
    fn second_release_is_stale_and_spares_the_reused_index() {
        let mut handles = table::<1>();
        let old = handles.acquire(WORKER, LINK).unwrap();
        assert_eq!(handles.release(old), Ok(0));
        assert_eq!(handles.release(old), Err(STATUS_STALE));
        let new = handles.acquire(WORKER, LINK).unwrap();
        assert_eq!(handles.release(old), Err(STATUS_STALE));
        assert_eq!(handles.check(new), Ok(0));
    }

    #[test]
    fn every_identity_field_is_compared() {
        let mut handles = table::<2>();
        let live = handles.acquire(WORKER, LINK).unwrap();
        let altered = [
            (
                "vm_epoch",
                Identity {
                    vm_epoch: live.vm_epoch + 1,
                    ..live
                },
                STATUS_STALE,
            ),
            (
                "generation",
                Identity {
                    generation: live.generation + 1,
                    ..live
                },
                STATUS_STALE,
            ),
            (
                "interface_epoch",
                Identity {
                    interface_epoch: live.interface_epoch + 1,
                    ..live
                },
                STATUS_STALE,
            ),
            (
                "sequence",
                Identity {
                    sequence: live.sequence + 1,
                    ..live
                },
                STATUS_STALE,
            ),
            (
                "slot",
                Identity {
                    slot: live.slot + 1,
                    ..live
                },
                STATUS_STALE,
            ),
            (
                "index in the table",
                Identity { index: 1, ..live },
                STATUS_STALE,
            ),
            (
                "first index outside",
                Identity { index: 2, ..live },
                STATUS_INVALID,
            ),
            (
                "last index",
                Identity {
                    index: u16::MAX,
                    ..live
                },
                STATUS_INVALID,
            ),
            (
                "reserved",
                Identity {
                    reserved: 1,
                    ..live
                },
                STATUS_INVALID,
            ),
        ];
        for (field, identity, status) in altered {
            assert_eq!(handles.check(identity), Err(status), "check: {field}");
            assert_eq!(handles.release(identity), Err(status), "release: {field}");
            // Even when the caller matches the altered owner fields.
            let caller = Owner::of(&identity);
            assert_eq!(
                handles.check_owned(caller, identity),
                Err(status),
                "check_owned: {field}"
            );
        }
        assert_eq!(handles.check(live), Ok(0));
    }

    #[test]
    fn foreign_handle_is_invalid_whether_live_or_not() {
        let mut handles = table::<2>();
        let identity = handles.acquire(WORKER, LINK).unwrap();
        let strangers = [
            Owner { slot: 0, ..WORKER },
            Owner {
                generation: 4,
                ..WORKER
            },
            Owner {
                vm_epoch: 8,
                ..WORKER
            },
        ];
        for stranger in strangers {
            let answer = handles.check_owned(stranger, identity);
            assert_eq!(answer, Err(STATUS_INVALID), "live, {stranger:?}");
        }
        assert_eq!(handles.check_owned(WORKER, identity), Ok(0));
        handles.release(identity).unwrap();
        for stranger in strangers {
            let answer = handles.check_owned(stranger, identity);
            assert_eq!(answer, Err(STATUS_INVALID), "released, {stranger:?}");
        }
        assert_eq!(handles.check_owned(WORKER, identity), Err(STATUS_STALE));
    }

    #[test]
    fn full_table_has_no_space_until_a_release() {
        let mut handles = table::<3>();
        let held = [(); 3].map(|()| handles.acquire(FOREGROUND, LINK).unwrap());
        assert_eq!(handles.acquire(WORKER, LINK), Err(STATUS_NO_SPACE));
        for identity in held {
            assert!(handles.check(identity).is_ok());
        }
        handles.release(held[1]).unwrap();
        assert_eq!(handles.acquire(WORKER, LINK).unwrap().index, 1);
        assert_eq!(handles.acquire(WORKER, LINK), Err(STATUS_NO_SPACE));
    }

    #[test]
    fn used_up_index_is_retired_and_the_others_still_serve() {
        let mut handles = table::<2>();
        handles.entries[0].sequence = u32::MAX - 2;
        for sequence in [u32::MAX - 1, u32::MAX] {
            let identity = handles.acquire(WORKER, LINK).unwrap();
            assert_eq!((identity.index, identity.sequence), (0, sequence));
            assert_eq!(handles.check(identity), Ok(0));
            handles.release(identity).unwrap();
            assert_eq!(handles.check(identity), Err(STATUS_STALE));
        }
        let other = handles.acquire(WORKER, LINK).unwrap();
        assert_eq!((other.index, other.sequence), (1, 1));
        assert_eq!(handles.acquire(WORKER, LINK), Err(STATUS_NO_SPACE));
        handles.release(other).unwrap();
        assert_eq!(handles.acquire(WORKER, LINK).unwrap().index, 1);
    }

    #[test]
    fn reset_makes_a_fully_retired_table_usable() {
        let mut handles = table::<2>();
        for entry in &mut handles.entries {
            entry.sequence = u32::MAX;
        }
        assert_eq!(handles.acquire(WORKER, LINK), Err(STATUS_NO_SPACE));

        handles.reset(8).unwrap();
        let owner = Owner {
            vm_epoch: 8,
            ..WORKER
        };
        for index in 0..2 {
            let identity = handles.acquire(owner, LINK).unwrap();
            assert_eq!((identity.index, identity.sequence), (index, 1));
        }
    }

    #[test]
    fn reset_drops_live_resources_and_refuses_the_same_epoch() {
        let mut handles = table::<1>();
        let old = handles.acquire(WORKER, LINK).unwrap();
        assert_eq!(handles.reset(7), Err(STATUS_INVALID));
        assert_eq!(handles.check(old), Ok(0));

        handles.reset(8).unwrap();
        assert_eq!(handles.check(old), Err(STATUS_STALE));
        assert_eq!(handles.acquire(WORKER, LINK), Err(STATUS_STALE));
        // Same index, sequence, slot and generation: only the epoch differs.
        let owner = Owner {
            vm_epoch: 8,
            ..WORKER
        };
        let new = handles.acquire(owner, LINK).unwrap();
        assert_eq!(new, Identity { vm_epoch: 8, ..old });
        assert_eq!(handles.release(old), Err(STATUS_STALE));
        assert_eq!(handles.check(new), Ok(0));
    }

    #[test]
    fn vm_epoch_and_generation_may_wrap() {
        let mut handles = Handles::<2>::new(u32::MAX);
        let last = Owner {
            vm_epoch: u32::MAX,
            slot: 1,
            generation: u32::MAX,
        };
        let next = Owner {
            generation: 0,
            ..last
        };
        let old = handles.acquire(last, LINK).unwrap();
        let replacement = handles.acquire(next, LINK).unwrap();
        assert_eq!(handles.check_owned(next, old), Err(STATUS_INVALID));
        handles.release_owner(last, |identity| assert_eq!(identity, old));
        assert_eq!(handles.check_owned(next, replacement), Ok(1));

        handles.reset(0).unwrap();
        assert_eq!(handles.check(replacement), Err(STATUS_STALE));
        let first = Owner {
            vm_epoch: 0,
            ..next
        };
        let new = handles.acquire(first, LINK).unwrap();
        assert_eq!(handles.check_owned(first, new), Ok(0));
    }

    #[test]
    fn release_owner_leaves_every_other_owner_alone() {
        let mut handles = table::<6>();
        let replacement = Owner {
            generation: 4,
            ..WORKER
        };
        let owners = [WORKER, FOREGROUND, replacement, WORKER, FOREGROUND, WORKER];
        let held = owners.map(|owner| handles.acquire(owner, LINK).unwrap());

        let old_vm = Owner {
            vm_epoch: 6,
            ..WORKER
        };
        handles.release_owner(old_vm, |_| panic!("owner of another VM"));

        let mut released = Vec::new();
        handles.release_owner(WORKER, |identity| released.push(identity));
        assert_eq!(released, [held[0], held[3], held[5]]);
        for (owner, identity) in owners.into_iter().zip(held) {
            let expected = if owner == WORKER {
                Err(STATUS_STALE)
            } else {
                Ok(usize::from(identity.index))
            };
            assert_eq!(handles.check_owned(owner, identity), expected);
        }
        handles.release_owner(WORKER, |_| panic!("released twice"));
    }

    #[test]
    fn interface_change_releases_the_old_epoch_once() {
        // The wrapped value is numerically lower, so order must not matter.
        for (old, new) in [(LINK, LINK + 1), (u32::MAX, 0)] {
            let mut handles = table::<3>();
            let closed = handles.acquire(WORKER, old).unwrap();
            let first = handles.acquire(FOREGROUND, old).unwrap();
            let second = handles.acquire(WORKER, old).unwrap();
            handles.release(closed).unwrap();

            let mut released = Vec::new();
            handles.release_old_interface(new, |identity| released.push(identity));
            assert_eq!(released, [first, second]);
            assert_eq!(handles.check_owned(FOREGROUND, first), Err(STATUS_STALE));
            assert_eq!(handles.release(second), Err(STATUS_STALE));

            let reopened = handles.acquire(WORKER, new).unwrap();
            assert_eq!(reopened.interface_epoch, new);
            handles.release_old_interface(new, |_| panic!("released twice"));
            assert_eq!(handles.check(reopened), Ok(0));
        }
    }

    #[test]
    fn largest_table_uses_the_whole_index_range() {
        // Too large for the stack of a test thread.
        static TABLE: Mutex<Handles<65536>> = Mutex::new(Handles::new(7));
        let mut handles = TABLE.lock().unwrap();
        for entry in handles.entries.iter_mut().take(65535) {
            entry.sequence = u32::MAX;
        }
        let identity = handles.acquire(WORKER, LINK).unwrap();
        assert_eq!(identity.index, u16::MAX);
        assert_eq!(handles.check(identity), Ok(65535));
    }
}

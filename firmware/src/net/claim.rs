// SPDX-License-Identifier: Apache-2.0
//! Radio claims: which process instance holds exclusive configuration
//! authority over the radio, and whether it may interrupt ordinary traffic.
//!
//! See "Radio control" in `docs/network-design.md`. The rules:
//!
//! - No claim is needed to read status, share a compatible scan or use
//!   sockets. Nothing here asks the user: there are no prompts and no manifest
//!   permission.
//! - Acquisition is atomic. A repeated claim by the holder returns its current
//!   grant unchanged, including its takeover flag. A claim by any other
//!   instance gets `ClaimError::Busy`, with or without takeover. Nothing
//!   steals a claim.
//! - A claim alone changes nothing. A change that would interrupt ordinary
//!   users is authorized only for a grant made with `takeover = true`;
//!   without it the check gives `ClaimError::Busy` before anything changes.
//! - Only the holder releases. A foreign release gives `ClaimError::NotOwner`
//!   (the binding reports it as `EPERM`) and changes nothing.
//! - Each grant carries a sequence, so a grant that was released, or replaced
//!   by a new claim of the same instance, no longer authorizes anything.
//!
//! Caller duties:
//!
//! - **Serialization.** The table has no lock. Core 0 owns it, or the caller
//!   serializes every call. A check is valid only while that exclusive access
//!   lasts: validate with `authorize` before disrupting anything, and call
//!   `commit` again when the command is applied, after any point where the
//!   lock was given up. Rechecking live resources, configuration, a Settings
//!   trial or an active write is the caller's job.
//! - **Owner.** `Owner` comes from the runtime, never from a guest argument.
//!   A new generation of a slot is a different owner, so a claim never passes
//!   between process generations.
//! - **Lifecycle.** When an instance stops, for any reason, call
//!   `release_owner`; the process manager needs no guest approval. On a VM
//!   reset call `reset`. Both report whether the claim had committed a
//!   configuration change, so the caller knows whether to reapply the saved
//!   selection. A read-only claim releases without a reconnect.
//! - **System priority.** Shutdown, USB handoff, Sleep and recovery do not go
//!   through this table. They act directly and then call `release_owner` or
//!   `reset` for the instances they stop.
//! - **Settings.** `holder` names the owner so Settings can show it and stop
//!   it through the process controls. An unrelated profile save does not touch
//!   the claim. After an explicit Settings disable or forget, the caller must
//!   not reapply old credentials when the claim is released.

use super::handles::Owner;

/// Why a claim operation was refused. Nothing changed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum ClaimError {
    /// Another instance holds the claim, or the change would interrupt
    /// ordinary traffic and the grant has no takeover.
    Busy,
    /// The caller does not hold the claim it tried to release.
    NotOwner,
    /// The grant is not the live one: it was released, replaced or never
    /// issued, or nothing is claimed.
    Stale,
    /// Every grant sequence was used. Only `reset` makes claims possible again.
    Exhausted,
}

/// One claim, as returned to its holder.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Grant {
    pub owner: Owner,
    /// The holder may interrupt ordinary traffic.
    pub takeover: bool,
    /// Never zero. Distinguishes grants of the same owner.
    pub sequence: u32,
}

/// What a released claim left behind.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Released {
    pub grant: Grant,
    /// The holder committed at least one configuration change. The caller
    /// stops the holder's temporary settings and reapplies the latest saved
    /// selection, or stays offline if none is usable.
    pub configured: bool,
}

#[derive(Copy, Clone)]
struct Held {
    grant: Grant,
    configured: bool,
}

/// The single radio claim.
pub struct Claims {
    held: Option<Held>,
    /// Sequence of the latest grant. Zero before the first.
    sequence: u32,
}

impl Default for Claims {
    fn default() -> Self {
        Self::new()
    }
}

impl Claims {
    pub const fn new() -> Self {
        Self {
            held: None,
            sequence: 0,
        }
    }

    /// Claim the radio for `owner`. A repeated claim by the holder returns its
    /// current grant and ignores `takeover`; release first to change it.
    pub fn claim(&mut self, owner: Owner, takeover: bool) -> Result<Grant, ClaimError> {
        if let Some(held) = self.held {
            return if held.grant.owner == owner {
                Ok(held.grant)
            } else {
                Err(ClaimError::Busy)
            };
        }
        let sequence = self.sequence.checked_add(1).ok_or(ClaimError::Exhausted)?;
        self.sequence = sequence;
        let grant = Grant {
            owner,
            takeover,
            sequence,
        };
        self.held = Some(Held {
            grant,
            configured: false,
        });
        Ok(grant)
    }

    /// The live grant, for Settings to show and stop its owner.
    pub fn holder(&self) -> Option<Grant> {
        self.held.map(|held| held.grant)
    }

    /// Check that `grant` may apply a change. `disruptive` is true when the
    /// change would interrupt ordinary users of the radio. Changes nothing.
    pub fn authorize(&self, grant: Grant, disruptive: bool) -> Result<(), ClaimError> {
        let held = self.held.ok_or(ClaimError::Stale)?;
        if held.grant != grant {
            return Err(if held.grant.owner == grant.owner {
                ClaimError::Stale
            } else {
                ClaimError::Busy
            });
        }
        if disruptive && !held.grant.takeover {
            return Err(ClaimError::Busy);
        }
        Ok(())
    }

    /// Recheck `grant` as `authorize` does, at the moment the change is
    /// applied, and record that the holder changed the configuration.
    pub fn commit(&mut self, grant: Grant, disruptive: bool) -> Result<(), ClaimError> {
        self.authorize(grant, disruptive)?;
        if let Some(held) = self.held.as_mut() {
            held.configured = true;
        }
        Ok(())
    }

    /// Release the claim at the holder's request.
    pub fn release(&mut self, caller: Owner) -> Result<Released, ClaimError> {
        let held = self.held.ok_or(ClaimError::Stale)?;
        if held.grant.owner != caller {
            return Err(ClaimError::NotOwner);
        }
        self.held = None;
        Ok(Released {
            grant: held.grant,
            configured: held.configured,
        })
    }

    /// Release whatever `owner` holds, for an instance that stopped.
    pub fn release_owner(&mut self, owner: Owner) -> Option<Released> {
        self.release(owner).ok()
    }

    /// Drop the claim for a new VM. Sequences continue, so no old grant can
    /// match a new one.
    pub fn reset(&mut self) -> Option<Released> {
        self.held.take().map(|held| Released {
            grant: held.grant,
            configured: held.configured,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Barrier, Mutex};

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

    #[test]
    fn first_claim_is_granted() {
        let mut claims = Claims::new();
        let grant = claims.claim(WORKER, false).unwrap();
        assert_eq!(
            grant,
            Grant {
                owner: WORKER,
                takeover: false,
                sequence: 1
            }
        );
        assert_eq!(claims.holder(), Some(grant));
    }

    #[test]
    fn repeated_claim_returns_the_current_grant() {
        let mut claims = Claims::new();
        let grant = claims.claim(WORKER, false).unwrap();
        // The takeover flag of the repeat is ignored.
        assert_eq!(claims.claim(WORKER, true), Ok(grant));
        assert_eq!(claims.authorize(grant, true), Err(ClaimError::Busy));
    }

    #[test]
    fn competing_claim_is_busy_even_with_takeover() {
        let mut claims = Claims::new();
        let grant = claims.claim(FOREGROUND, false).unwrap();
        assert_eq!(claims.claim(WORKER, false), Err(ClaimError::Busy));
        assert_eq!(claims.claim(WORKER, true), Err(ClaimError::Busy));
        assert_eq!(claims.holder(), Some(grant));
    }

    #[test]
    fn next_generation_of_the_same_slot_is_another_owner() {
        let mut claims = Claims::new();
        claims.claim(WORKER, true).unwrap();
        let next = Owner {
            generation: 4,
            ..WORKER
        };
        assert_eq!(claims.claim(next, true), Err(ClaimError::Busy));
        assert_eq!(claims.release(next), Err(ClaimError::NotOwner));
        assert!(claims.release_owner(WORKER).is_some());
        assert_eq!(claims.claim(next, true).unwrap().sequence, 2);
    }

    #[test]
    fn ordinary_claim_is_nondisruptive() {
        let mut claims = Claims::new();
        let grant = claims.claim(FOREGROUND, false).unwrap();
        assert_eq!(claims.authorize(grant, false), Ok(()));
        assert_eq!(claims.authorize(grant, true), Err(ClaimError::Busy));
        assert_eq!(claims.commit(grant, true), Err(ClaimError::Busy));
        // The refused commit recorded nothing.
        assert!(!claims.release(FOREGROUND).unwrap().configured);
    }

    #[test]
    fn takeover_permits_disruption() {
        let mut claims = Claims::new();
        let grant = claims.claim(FOREGROUND, true).unwrap();
        assert_eq!(claims.authorize(grant, true), Ok(()));
        assert_eq!(claims.commit(grant, true), Ok(()));
        assert!(claims.release(FOREGROUND).unwrap().configured);
    }

    #[test]
    fn foreign_grant_is_busy() {
        let mut claims = Claims::new();
        claims.claim(FOREGROUND, true).unwrap();
        let forged = Grant {
            owner: WORKER,
            takeover: true,
            sequence: 1,
        };
        assert_eq!(claims.authorize(forged, false), Err(ClaimError::Busy));
        assert_eq!(claims.commit(forged, true), Err(ClaimError::Busy));
    }

    #[test]
    fn released_grant_is_stale() {
        let mut claims = Claims::new();
        let old = claims.claim(FOREGROUND, true).unwrap();
        claims.release(FOREGROUND).unwrap();
        assert_eq!(claims.authorize(old, false), Err(ClaimError::Stale));
        // A new claim of the same instance does not revive the old grant.
        let new = claims.claim(FOREGROUND, true).unwrap();
        assert_eq!(new.sequence, old.sequence + 1);
        assert_eq!(claims.authorize(old, true), Err(ClaimError::Stale));
        assert_eq!(claims.commit(old, false), Err(ClaimError::Stale));
        assert_eq!(claims.authorize(new, true), Ok(()));
    }

    #[test]
    fn upgraded_flag_on_a_forged_grant_is_refused() {
        let mut claims = Claims::new();
        let grant = claims.claim(FOREGROUND, false).unwrap();
        let forged = Grant {
            takeover: true,
            ..grant
        };
        assert_eq!(claims.authorize(forged, true), Err(ClaimError::Stale));
    }

    #[test]
    fn only_the_owner_releases() {
        let mut claims = Claims::new();
        let grant = claims.claim(FOREGROUND, false).unwrap();
        assert_eq!(claims.release(WORKER), Err(ClaimError::NotOwner));
        assert_eq!(claims.holder(), Some(grant));
        assert_eq!(claims.release_owner(WORKER), None);
        assert_eq!(claims.holder(), Some(grant));
        assert_eq!(
            claims.release(FOREGROUND),
            Ok(Released {
                grant,
                configured: false
            })
        );
        assert_eq!(claims.release(FOREGROUND), Err(ClaimError::Stale));
        assert_eq!(claims.holder(), None);
    }

    #[test]
    fn release_owner_reports_configuration() {
        let mut claims = Claims::new();
        let grant = claims.claim(WORKER, false).unwrap();
        claims.commit(grant, false).unwrap();
        assert_eq!(
            claims.release_owner(WORKER),
            Some(Released {
                grant,
                configured: true
            })
        );
        assert_eq!(claims.release_owner(WORKER), None);
    }

    #[test]
    fn configured_is_per_grant() {
        let mut claims = Claims::new();
        let first = claims.claim(WORKER, false).unwrap();
        claims.commit(first, false).unwrap();
        claims.release(WORKER).unwrap();
        claims.claim(WORKER, false).unwrap();
        assert!(!claims.release(WORKER).unwrap().configured);
    }

    #[test]
    fn reset_drops_the_claim_and_keeps_sequences() {
        let mut claims = Claims::new();
        let old = claims.claim(WORKER, true).unwrap();
        claims.commit(old, true).unwrap();
        assert_eq!(
            claims.reset(),
            Some(Released {
                grant: old,
                configured: true
            })
        );
        assert_eq!(claims.reset(), None);
        let new = claims.claim(WORKER, true).unwrap();
        assert_eq!(new.sequence, 2);
        assert_eq!(claims.authorize(old, true), Err(ClaimError::Stale));
    }

    #[test]
    fn exhausted_sequence_refuses_new_claims() {
        let mut claims = Claims {
            held: None,
            sequence: u32::MAX - 1,
        };
        let last = claims.claim(WORKER, false).unwrap();
        assert_eq!(last.sequence, u32::MAX);
        // The holder still gets its grant back.
        assert_eq!(claims.claim(WORKER, false), Ok(last));
        claims.release(WORKER).unwrap();
        assert_eq!(claims.claim(WORKER, false), Err(ClaimError::Exhausted));
        assert_eq!(claims.holder(), None);
    }

    #[test]
    fn both_slots_race_and_exactly_one_wins() {
        for round in 0..200 {
            let claims = Arc::new(Mutex::new(Claims::new()));
            let start = Arc::new(Barrier::new(2));
            let racers: Vec<_> = [FOREGROUND, WORKER]
                .into_iter()
                .map(|owner| {
                    let claims = Arc::clone(&claims);
                    let start = Arc::clone(&start);
                    std::thread::spawn(move || {
                        start.wait();
                        let takeover = round % 2 == 0;
                        claims.lock().unwrap().claim(owner, takeover)
                    })
                })
                .collect();
            let results: Vec<_> = racers.into_iter().map(|r| r.join().unwrap()).collect();
            let winners: Vec<_> = results.iter().filter_map(|r| r.ok()).collect();
            assert_eq!(winners.len(), 1, "round {round}: {results:?}");
            assert!(results.contains(&Err(ClaimError::Busy)));
            let claims = claims.lock().unwrap();
            assert_eq!(claims.holder(), Some(winners[0]));
            assert_eq!(winners[0].sequence, 1);
        }
    }
}

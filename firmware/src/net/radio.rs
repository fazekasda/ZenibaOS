// SPDX-License-Identifier: Apache-2.0
//! The typed radio operations behind the `znr_service` table (plan row N84).
//!
//! One [`Radio`] owns the claim table ([`Claims`], N47) and the mode machine
//! ([`Mode`], N51). Its methods are the calls the production service adapter
//! makes: one per entry of `znr_service_t` in `firmware/runtime/znet_radio.h`,
//! plus the lifecycle and step calls of the mode machine. Nothing here decides
//! a rule that the two machines do not decide. It adds three things:
//!
//! - **Owner from the runtime.** The VM epoch of every owner is the one the
//!   radio was created or reset for. A grant names a process instance by slot
//!   and generation, never by a VM epoch from a guest.
//! - **Whole-grant checks.** A grant presented by its holder must equal the
//!   live claim in every field: owner, takeover flag and sequence. A grant that
//!   was released, or replaced by a new claim of the same instance, is
//!   [`ClaimError::Stale`]. [`Claims::release`] takes only the owner, so
//!   [`Radio::release`] checks the whole grant first.
//! - **Split configuration checks.** [`Radio::authorize_configure`] checks
//!   before anything is disrupted, and [`Radio::commit_configure`] records the
//!   change once it is applied, as `claim.rs` requires.
//!
//! Each call is one step under the caller's exclusive access (core 0, or the
//! static cell of `ffi/radio.rs`). Carry out the returned [`Action`] before the
//! next call. The SSID and the key never reach this module: a target carries
//! only the kind, the protection and the two checks the caller has made.

use super::abi::{LinkCause, LinkSnapshot};
use super::claim::{ClaimError, Claims, Grant};
use super::handles::Owner;
use super::mode::{Action, Event, Mode, Probe, Refused, Report, Request};
use super::station::Link;

/// The result of a claim call.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Claimed {
    pub grant: Grant,
    /// This call created the grant. A repeat by the holder gives `false`.
    pub fresh: bool,
}

/// The radio state of the process: the claim table and the mode machine.
///
/// Lifetime. [`Radio::uninit`] is the static starting value. [`Radio::init`]
/// may succeed once, and it is the only way the sequence and the epochs start.
/// After that the state is kept for the life of the process: a second `init`
/// is refused and changes nothing, so no sequence of a released grant can be
/// handed out again. A new VM goes through [`Radio::vm_reset`] with a new epoch.
pub struct Radio {
    vm_epoch: u32,
    ready: bool,
    claims: Claims,
    mode: Mode,
}

impl Radio {
    /// The starting value before [`Radio::init`]. Every call that depends on
    /// the owner's VM epoch is refused until `init` succeeds.
    pub const fn uninit() -> Self {
        Self {
            vm_epoch: 0,
            ready: false,
            claims: Claims::new(),
            mode: Mode::new(1, 0),
        }
    }

    /// An initialized radio for the VM with `vm_epoch`. Tests use this.
    pub const fn new(vm_epoch: u32) -> Self {
        let mut radio = Self::uninit();
        radio.vm_epoch = vm_epoch;
        radio.ready = true;
        radio
    }

    /// Start the radio for the first VM. Returns `false`, and changes nothing,
    /// if the radio is already initialized.
    pub fn init(&mut self, vm_epoch: u32) -> bool {
        if self.ready {
            return false;
        }
        self.vm_epoch = vm_epoch;
        self.ready = true;
        true
    }

    /// Whether [`Radio::init`] has succeeded.
    pub fn is_ready(&self) -> bool {
        self.ready
    }

    /// The owner of process instance `slot`/`generation` in this VM.
    pub const fn owner(&self, slot: u8, generation: u32) -> Owner {
        Owner {
            vm_epoch: self.vm_epoch,
            slot,
            generation,
        }
    }

    /// The grant a holder presents, rebuilt from its record. It is not live
    /// until it passes [`Radio::check_live`].
    pub const fn grant(&self, slot: u8, generation: u32, takeover: bool, sequence: u32) -> Grant {
        Grant {
            owner: self.owner(slot, generation),
            takeover,
            sequence,
        }
    }

    /// Claim the radio for process instance `slot`/`generation`. A repeat by
    /// the holder returns its live grant and ignores `takeover`, as in
    /// [`Claims::claim`].
    pub fn claim(
        &mut self,
        slot: u8,
        generation: u32,
        takeover: bool,
    ) -> Result<Claimed, ClaimError> {
        let owner = self.owner(slot, generation);
        let fresh = self.claims.holder().is_none();
        let grant = self.claims.claim(owner, takeover)?;
        Ok(Claimed { grant, fresh })
    }

    /// The live grant, for Settings to show and stop its owner.
    pub fn holder(&self) -> Option<Grant> {
        self.claims.holder()
    }

    /// Whether `grant` is the live claim in every field. Otherwise the reason:
    /// a grant of another owner is [`ClaimError::NotOwner`], and a grant of
    /// the holder that is released, replaced or has another takeover flag is
    /// [`ClaimError::Stale`]. Changes nothing.
    pub fn check_live(&self, grant: Grant) -> Result<(), ClaimError> {
        match self.claims.holder() {
            Some(live) if live == grant => Ok(()),
            Some(live) if live.owner != grant.owner => Err(ClaimError::NotOwner),
            _ => Err(ClaimError::Stale),
        }
    }

    /// Release the claim at the holder's request. `grant` must be live.
    pub fn release(&mut self, now: u32, probe: &Probe, grant: Grant) -> Result<Action, ClaimError> {
        self.check_live(grant)?;
        self.mode.release(now, probe, &mut self.claims, grant.owner)
    }

    /// Check that a configuration change may be applied now. It is refused
    /// while a switch runs or a trial or write is active, and then follows
    /// [`Claims::authorize`]. Changes nothing.
    pub fn authorize_configure(
        &self,
        probe: &Probe,
        grant: Grant,
        disruptive: bool,
    ) -> Result<(), Refused> {
        if !self.mode.admitting() {
            return Err(Refused::Switching);
        }
        if probe.trial || probe.writing {
            return Err(Refused::Busy);
        }
        self.claims
            .authorize(grant, disruptive)
            .map_err(Refused::Claim)
    }

    /// Record a configuration change once it has been applied. The checks of
    /// [`Radio::authorize_configure`] run again first.
    pub fn commit_configure(
        &mut self,
        probe: &Probe,
        grant: Grant,
        disruptive: bool,
    ) -> Result<(), Refused> {
        self.authorize_configure(probe, grant, disruptive)?;
        self.claims
            .commit(grant, disruptive)
            .map_err(Refused::Claim)
    }

    /// Ask for a switch. The request is checked and, if accepted, the first
    /// action comes back. Nothing changes on `Err`.
    pub fn switch(&mut self, now: u32, probe: &Probe, request: Request) -> Result<Action, Refused> {
        self.mode.request(now, probe, &mut self.claims, request)
    }

    /// Feed the result of the action in progress.
    pub fn event(&mut self, now: u32, probe: &Probe, event: Event) -> Action {
        self.mode.event(now, probe, &mut self.claims, event)
    }

    /// Time has passed: a deadline may end the action in progress.
    pub fn tick(&mut self, now: u32, probe: &Probe) -> Action {
        self.mode.tick(now, probe, &mut self.claims)
    }

    /// The process manager stopped instance `slot`/`generation`, for any
    /// reason. Releases its claim, if it holds one.
    pub fn owner_stopped(&mut self, now: u32, probe: &Probe, slot: u8, generation: u32) -> Action {
        let owner = self.owner(slot, generation);
        self.mode.owner_stopped(now, probe, &mut self.claims, owner)
    }

    /// A new VM starts with `vm_epoch`. The claim is dropped, and every grant
    /// of the old VM is stale. `vm_epoch` must differ from the current one and
    /// the radio must be initialized; otherwise nothing changes and this
    /// returns `None`. The runtime picks each epoch once and never reuses it.
    pub fn vm_reset(&mut self, now: u32, probe: &Probe, vm_epoch: u32) -> Option<Action> {
        if !self.ready || vm_epoch == self.vm_epoch {
            return None;
        }
        self.vm_epoch = vm_epoch;
        Some(self.mode.reset(now, probe, &mut self.claims))
    }

    /// System priority: shutdown, Sleep, USB handoff and recovery. Needs no
    /// claim and ends offline.
    pub fn force_stop(&mut self, now: u32, probe: &Probe, cause: LinkCause) -> Action {
        self.mode.force_stop(now, probe, cause)
    }

    /// The result of the switch that ended last, once.
    pub fn take_report(&mut self) -> Option<Report> {
        self.mode.take_report()
    }

    /// The owned link fields, as [`Mode::link`].
    pub fn link(&self) -> Link {
        self.mode.link()
    }

    /// Write the owned link fields into `snapshot`, as [`Mode::fill`].
    pub fn fill(&self, snapshot: &mut LinkSnapshot) {
        self.mode.fill(snapshot)
    }

    /// Take the link the station machine published, as [`Mode::sync`].
    pub fn sync(&mut self, link: Link) {
        self.mode.sync(link)
    }

    /// New operations may start. False while a switch runs.
    pub fn admitting(&self) -> bool {
        self.mode.admitting()
    }

    /// The old station must not retry, as [`Mode::retries_suppressed`].
    pub fn retries_suppressed(&self) -> bool {
        self.mode.retries_suppressed()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::net::abi::LINK_MODE_OFF;
    use crate::net::mode::{ApReport, Interfaces, Outcome, Target, Torn};

    const IDLE: Probe = Probe {
        traffic: false,
        trial: false,
        writing: false,
        scan_busy: false,
        saved: false,
    };
    const TRAFFIC: Probe = Probe {
        traffic: true,
        ..IDLE
    };
    const HOTSPOT: Target = Target::Hotspot { protected: true };

    fn request(grant: Grant, target: Target) -> Request {
        Request {
            target,
            grant,
            checked: true,
            reserved: true,
        }
    }

    /// Answer each action the way a successful driver would, until the
    /// machine waits. Returns the actions in order.
    fn drive(radio: &mut Radio, now: u32, probe: &Probe, first: Action) -> Vec<Action> {
        let mut seen = Vec::new();
        let mut next = first;
        while next != Action::None {
            seen.push(next);
            assert!(seen.len() < 16, "the switch does not settle: {seen:?}");
            next = match next {
                Action::ResetScan => radio.event(now, probe, Event::ScanIdle),
                Action::Retire => radio.event(now, probe, Event::Retired),
                Action::StopStation | Action::StopAp => {
                    radio.event(now, probe, Event::Stopped(true))
                }
                Action::Clear { .. } => radio.event(now, probe, Event::Cleared(Torn::default())),
                Action::StartStation { epoch } => radio.event(
                    now,
                    probe,
                    Event::StationUp {
                        epoch,
                        interfaces: Interfaces {
                            station: true,
                            ap: false,
                        },
                    },
                ),
                Action::StartAp { epoch, protected } => radio.event(
                    now,
                    probe,
                    Event::ApUp {
                        epoch,
                        report: ApReport {
                            interfaces: Interfaces {
                                station: false,
                                ap: true,
                            },
                            protected,
                            dhcp_status: 0,
                            dhcp_ap_only: true,
                        },
                    },
                ),
                Action::Reboot => panic!("unexpected reboot: {seen:?}"),
                Action::None => unreachable!(),
            };
        }
        seen
    }

    #[test]
    fn claim_is_exclusive_and_a_repeat_keeps_its_grant() {
        let mut radio = Radio::new(1);
        let app = radio.claim(0, 1, false).unwrap();
        assert!(app.fresh);
        // Another instance is refused, with or without takeover.
        assert_eq!(radio.claim(1, 1, false), Err(ClaimError::Busy));
        assert_eq!(radio.claim(1, 1, true), Err(ClaimError::Busy));
        // The holder's repeat returns the same grant, takeover unchanged.
        let again = radio.claim(0, 1, true).unwrap();
        assert!(!again.fresh);
        assert_eq!(again.grant, app.grant);
        assert!(!again.grant.takeover);
        assert_eq!(radio.holder(), Some(app.grant));
    }

    #[test]
    fn a_foreign_grant_cannot_release_or_configure() {
        let mut radio = Radio::new(1);
        let app = radio.claim(0, 1, true).unwrap().grant;
        let intruder = radio.grant(1, 1, true, app.sequence);
        assert_eq!(radio.release(0, &IDLE, intruder), Err(ClaimError::NotOwner));
        assert_eq!(
            radio.authorize_configure(&IDLE, intruder, false),
            Err(Refused::Claim(ClaimError::Busy))
        );
        assert_eq!(radio.holder(), Some(app));
    }

    #[test]
    fn a_new_generation_is_another_owner() {
        let mut radio = Radio::new(1);
        let old = radio.claim(0, 1, false).unwrap().grant;
        // The same slot with a new generation is refused while the old one holds.
        assert_eq!(radio.claim(0, 2, false), Err(ClaimError::Busy));
        // The old instance stops: the claim goes, and the new one claims fresh.
        assert_eq!(radio.owner_stopped(0, &IDLE, 0, 1), Action::None);
        assert_eq!(radio.holder(), None);
        let new = radio.claim(0, 2, false).unwrap();
        assert!(new.fresh);
        assert!(new.grant.sequence > old.sequence);
        // A late stop of the old generation leaves the new claim alone.
        assert_eq!(radio.owner_stopped(0, &IDLE, 0, 1), Action::None);
        assert_eq!(radio.holder(), Some(new.grant));
        assert_eq!(radio.check_live(old), Err(ClaimError::NotOwner));
    }

    #[test]
    fn a_stale_grant_of_the_same_instance_is_refused() {
        let mut radio = Radio::new(1);
        let first = radio.claim(0, 1, true).unwrap().grant;
        radio.release(0, &IDLE, first).unwrap();
        let second = radio.claim(0, 1, true).unwrap().grant;
        assert!(second.sequence > first.sequence);

        // Same owner, old sequence: refused on every path, live claim untouched.
        assert_eq!(radio.check_live(first), Err(ClaimError::Stale));
        assert_eq!(radio.release(0, &IDLE, first), Err(ClaimError::Stale));
        assert_eq!(
            radio.authorize_configure(&IDLE, first, false),
            Err(Refused::Claim(ClaimError::Stale))
        );
        assert_eq!(
            radio.switch(0, &IDLE, request(first, HOTSPOT)),
            Err(Refused::Claim(ClaimError::Stale))
        );
        assert_eq!(radio.holder(), Some(second));

        // The takeover flag is part of the grant: a weaker copy is stale too.
        let weaker = Grant {
            takeover: false,
            ..second
        };
        assert_eq!(radio.check_live(weaker), Err(ClaimError::Stale));
        assert_eq!(radio.check_live(second), Ok(()));
    }

    #[test]
    fn a_disruptive_change_needs_takeover_and_is_checked_at_commit() {
        let mut radio = Radio::new(1);
        let plain = radio.claim(0, 1, false).unwrap().grant;
        assert_eq!(
            radio.authorize_configure(&IDLE, plain, true),
            Err(Refused::Claim(ClaimError::Busy))
        );
        assert_eq!(
            radio.switch(0, &TRAFFIC, request(plain, Target::Station)),
            Err(Refused::Claim(ClaimError::Busy))
        );
        // A plain change is allowed and recorded.
        assert_eq!(radio.commit_configure(&IDLE, plain, false), Ok(()));
        // Settings and writes block the change, even for the holder.
        let trial = Probe {
            trial: true,
            ..IDLE
        };
        let writing = Probe {
            writing: true,
            ..IDLE
        };
        assert_eq!(
            radio.authorize_configure(&trial, plain, false),
            Err(Refused::Busy)
        );
        assert_eq!(
            radio.commit_configure(&writing, plain, false),
            Err(Refused::Busy)
        );
    }

    #[test]
    fn a_switch_is_checked_and_runs_one_at_a_time() {
        let mut radio = Radio::new(1);
        let g = radio.claim(0, 1, true).unwrap().grant;

        let unchecked = Request {
            checked: false,
            ..request(g, Target::Station)
        };
        assert_eq!(radio.switch(0, &IDLE, unchecked), Err(Refused::Invalid));
        let unreserved = Request {
            reserved: false,
            ..request(g, Target::Station)
        };
        assert_eq!(radio.switch(0, &IDLE, unreserved), Err(Refused::NoSpace));
        let trial = Probe {
            trial: true,
            ..IDLE
        };
        assert_eq!(
            radio.switch(0, &trial, request(g, Target::Station)),
            Err(Refused::Busy)
        );
        assert!(radio.admitting());

        let first = radio.switch(0, &IDLE, request(g, HOTSPOT)).unwrap();
        assert_ne!(first, Action::None);
        assert!(!radio.admitting());
        assert_eq!(
            radio.switch(0, &IDLE, request(g, Target::Off)),
            Err(Refused::Switching)
        );
    }

    #[test]
    fn a_protected_hotspot_comes_up_and_releases_back_to_off() {
        let mut radio = Radio::new(1);
        let g = radio.claim(0, 1, true).unwrap().grant;

        let first = radio.switch(0, &IDLE, request(g, HOTSPOT)).unwrap();
        drive(&mut radio, 0, &IDLE, first);
        let report = radio.take_report().expect("the switch reports");
        assert_eq!(report.outcome, Outcome::Ready);
        assert_eq!(report.mode, crate::net::abi::LINK_MODE_HOTSPOT);
        assert!(radio.admitting());
        assert!(radio.take_report().is_none(), "a report is taken once");

        // The holder releases: the change made under the claim is undone.
        let release = radio.release(0, &IDLE, g).unwrap();
        let undone = drive(&mut radio, 0, &IDLE, release);
        assert!(!undone.is_empty());
        assert_eq!(radio.link().mode, LINK_MODE_OFF);
        assert_eq!(radio.holder(), None);
        assert_eq!(radio.check_live(g), Err(ClaimError::Stale));
    }

    #[test]
    fn a_vm_reset_drops_the_claim_and_makes_old_grants_stale() {
        let mut radio = Radio::new(1);
        let old = radio.claim(0, 1, true).unwrap().grant;
        assert_eq!(radio.vm_reset(0, &IDLE, 2), Some(Action::None));
        assert_eq!(radio.holder(), None);
        assert_eq!(radio.check_live(old), Err(ClaimError::Stale));
        assert_eq!(radio.release(0, &IDLE, old), Err(ClaimError::Stale));

        let new = radio.claim(0, 1, true).unwrap();
        assert!(new.fresh);
        assert!(new.grant.sequence > old.sequence);
        assert_ne!(new.grant.owner, old.owner, "the owner moved to the new VM");
        // The old VM's grant is another owner now, so it is refused as foreign.
        assert_eq!(radio.check_live(old), Err(ClaimError::NotOwner));
        assert_eq!(radio.release(0, &IDLE, old), Err(ClaimError::NotOwner));
    }

    /// Regression: a second `init` used to restart the claim sequence, so a
    /// grant released before it became live again. The second `init` must be
    /// refused, and the released grant must stay stale.
    #[test]
    fn a_second_init_cannot_revive_a_released_grant() {
        let mut radio = Radio::uninit();
        assert!(!radio.is_ready());
        assert!(radio.init(1));
        let first = radio.claim(0, 1, false).unwrap().grant;
        radio.release(0, &IDLE, first).unwrap();

        // Refused, with nothing changed: the sequence and the owner's epoch stay.
        assert!(!radio.init(1));
        assert!(!radio.init(2));
        assert_eq!(radio.holder(), None);
        let again = radio.claim(0, 1, false).unwrap();
        assert!(again.fresh);
        assert!(again.grant.sequence > first.sequence);
        assert_eq!(again.grant.owner, first.owner, "the epoch is still VM 1");
        assert_eq!(radio.check_live(first), Err(ClaimError::Stale));
        assert_eq!(radio.release(0, &IDLE, first), Err(ClaimError::Stale));
        assert_eq!(radio.holder(), Some(again.grant));
    }

    /// Regression: a second `init` while a claim is live must not drop it.
    #[test]
    fn a_second_init_keeps_a_live_claim() {
        let mut radio = Radio::uninit();
        radio.init(1);
        let held = radio.claim(0, 1, true).unwrap().grant;
        assert!(!radio.init(7));
        assert_eq!(radio.holder(), Some(held));
        assert_eq!(radio.check_live(held), Ok(()));
    }

    #[test]
    fn an_uninitialized_radio_has_no_epoch_to_reset_into() {
        let mut radio = Radio::uninit();
        assert_eq!(radio.vm_reset(0, &IDLE, 2), None);
        assert!(!radio.is_ready());
        assert!(radio.init(2));
        assert_eq!(
            radio.vm_reset(0, &IDLE, 2),
            None,
            "the same epoch is not a new VM"
        );
        assert_eq!(radio.vm_reset(0, &IDLE, 3), Some(Action::None));
    }
}

// SPDX-License-Identifier: Apache-2.0
//! The scan lifecycle: who reads a scan, when the station interface is
//! brought up for it and when it is taken down again. Plan row N26. It
//! replaces the `Scanner` class of `experiment/network-service/zeniba_wifiscan.py`
//! (SET05, `docs/wifi-scan.md` "Radio activation and cleanup") and adds the
//! shared readers of `znet.scan()` (`docs/network-design.md`, "Radio
//! control").
//!
//! The physical scan and its table are `firmware/net/scan.c` (N25). This
//! module never talks to the driver. It decides, and `firmware/net/scan_service.c`
//! carries out the decision: activate the station, start, cancel or reset
//! the table, deactivate the station, notify readers.
//!
//! Rules:
//!
//! - One physical scan at a time. Up to [`READERS`] readers share it. A
//!   reader that asks while a compatible scan runs (same [`Kind`]) gets its
//!   own token and the same result. A reader that asks for the other kind
//!   gets [`Refused::Busy`].
//! - A request is refused, in this order and before the radio is touched:
//!   while the station joins (link status 1 or 2, V1 `R_JOINING`), while the
//!   access point is up (also when a compatible scan already runs), and
//!   while the table runs or drains an abandoned scan (V1 `R_BUSY`). A retry loop after a cancel therefore never switches
//!   the radio on and off.
//! - If the station interface is down the request asks the caller to bring
//!   it up. The interface epoch read right after that is remembered. When
//!   the physical scan ends, by any outcome, the interface goes down again
//!   only if this module brought it up, the link status is
//!   idle (0, as V1 `_release`) and the epoch is the remembered one. Like V1,
//!   it is switched off even if something already took it down. A join,
//!   a leave or a mode change in between leaves the interface to its new
//!   owner.
//! - A failed reader keeps its reason until it cancels or the next
//!   physical scan starts; that start frees its slot and its token goes
//!   stale.
//! - The end of a physical scan reaches every waiting reader at once. Its
//!   rows stay readable through each reader's token until that reader
//!   cancels, every reader of it is gone, or a new physical scan starts.
//! - A reader that cancels leaves the others alone. When the last reader of
//!   a running scan cancels, the scan is cancelled and the table drains (see
//!   `scan.h`). When the last reader of a finished scan cancels, the rows are
//!   forgotten.
//! - An end for any table token but the running one is late and changes
//!   nothing.
//! - Reset (new VM, Sleep, USB disk mode) ends every reader as cancelled,
//!   resets the table and restores the station by the rule above.
//!
//! V1 behaviour kept on purpose: the refusal order, the idle-status check
//! before deactivation, deactivation after a failed start, and a start
//! refused by the table as busy rather than as a radio error. Differences:
//! the epoch check (V1 has none, so a join and leave during the scan let V1
//! take the interface down), the shared readers (V1 has one `Scanner`), and
//! [`Refused::Ap`] (V1 has no access point).
//!
//! Caller duties: core 0 owns the value, or the caller serializes every
//! call. Pass a fresh [`Station`] reading to each call. Carry out the
//! returned [`Effects`] in the order of its fields before the next call.
//! Tokens come from this module; never accept one from a guest without
//! checking that its owner made it.

/// Readers that may share one physical scan.
pub const READERS: usize = 4;
/// Deadline of one physical scan, V1 `DEFAULT_TIMEOUT_MS`.
pub const TIMEOUT_MS: u32 = 8000;

/// Bits of a reader token below the sequence.
const SLOT_BITS: u32 = 2;
const _: () = assert!(READERS <= 1 << SLOT_BITS);

/// Active or passive probing. Readers of different kinds are not compatible.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Kind {
    Active,
    Passive,
}

/// What the caller reads from the station interface right before a call.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Station {
    /// The access point interface is up.
    pub ap: bool,
    /// The station interface is up (`WLAN.active()`).
    pub active: bool,
    /// CYW43 link status (`WLAN.status()`): 0 idle, 1 and 2 joining.
    pub status: i32,
    /// Interface epoch. It advances on every join, leave and mode change.
    pub epoch: u32,
}

impl Station {
    fn joining(&self) -> bool {
        self.status == 1 || self.status == 2
    }
}

/// Why a request was refused. Nothing changed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Refused {
    /// A conflicting scan runs, or the table runs or drains one. Retry.
    Busy,
    /// The station is joining; a scan could break the join.
    Joining,
    /// The access point is up.
    Ap,
    /// Every reader slot is taken.
    Full,
}

/// How a reader's scan ended without rows.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Reason {
    /// The table refused the start as busy (V1 `R_BUSY` after `EBUSY`).
    Busy,
    /// The station could not be brought up, or the driver refused the start
    /// (V1 `R_RADIO`). Carries the driver's negated errno or the caller's
    /// error.
    Radio(i32),
    /// No completion before the deadline.
    Timeout,
    /// Cancelled, or reset.
    Cancelled,
    /// Another user of the driver replaced the scan.
    Lost,
    /// Any other table error.
    Error,
}

/// The end of a physical scan, as `zn_scan_poll()` reports it.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Outcome {
    Done,
    Timeout,
    Cancelled,
    Lost,
    Other,
}

/// A reader's view.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum State {
    /// The physical scan runs.
    Waiting,
    /// Rows are readable with this table token.
    Done(u32),
    Failed(Reason),
    /// The token names no live reader.
    Stale,
}

/// A request that was accepted.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Accepted {
    /// The reader joined the running scan. Nothing to do.
    Joined(u32),
    /// Start a physical scan for this reader, then call
    /// [`Scan::started`]. With `activate`, bring the station interface up
    /// first.
    Start { reader: u32, activate: bool },
}

/// What the caller does after a call, in field order.
#[derive(Copy, Clone, Debug, Default, Eq, PartialEq)]
pub struct Effects {
    /// `zn_scan_cancel(token)`: end the scan or forget its rows.
    pub cancel: Option<u32>,
    /// `zn_scan_reset()`.
    pub reset: bool,
    /// Bring the station interface down.
    pub deactivate: bool,
    /// Readers to notify; `notify[..notified]`.
    pub notify: [u32; READERS],
    pub notified: usize,
}

impl Effects {
    fn notify(&mut self, reader: u32) {
        if self.notified < READERS {
            self.notify[self.notified] = reader;
            self.notified += 1;
        }
    }
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Slot {
    Free,
    /// Waiting for a start or the running scan.
    Waiting(u32),
    Done(u32, u32),
    Failed(u32, Reason),
}

impl Slot {
    fn token(&self) -> Option<u32> {
        match *self {
            Slot::Free => None,
            Slot::Waiting(t) | Slot::Done(t, _) | Slot::Failed(t, _) => Some(t),
        }
    }
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Phys {
    Idle,
    /// A start was handed out; `started` follows.
    Starting {
        kind: Kind,
        activate: bool,
    },
    Running {
        kind: Kind,
        table: u32,
    },
    /// Rows of a finished scan are held by at least one reader.
    Held {
        table: u32,
    },
}

/// The lifecycle. See the module comment.
pub struct Scan {
    phys: Phys,
    slots: [Slot; READERS],
    /// The epoch after this module brought the station up, if it did.
    activated: Option<u32>,
    sequence: u32,
}

impl Default for Scan {
    fn default() -> Self {
        Self::new()
    }
}

impl Scan {
    pub const fn new() -> Self {
        Scan {
            phys: Phys::Idle,
            slots: [Slot::Free; READERS],
            activated: None,
            sequence: 0,
        }
    }

    fn slot_of(&self, reader: u32) -> Option<usize> {
        let i = (reader & ((1 << SLOT_BITS) - 1)) as usize;
        (i < READERS && reader != 0 && self.slots[i].token() == Some(reader)).then_some(i)
    }

    fn issue(&mut self, i: usize) -> u32 {
        // Sequences wrap; 0 is skipped so a token is never 0.
        self.sequence = self.sequence.wrapping_add(1) & (u32::MAX >> SLOT_BITS);
        if self.sequence == 0 {
            self.sequence = 1;
        }
        let t = self.sequence << SLOT_BITS | i as u32;
        self.slots[i] = Slot::Waiting(t);
        t
    }

    fn free_slot(&self) -> Option<usize> {
        self.slots.iter().position(|s| *s == Slot::Free)
    }

    /// The table token of the running scan, for `zn_scan_poll()`.
    pub fn running(&self) -> Option<u32> {
        match self.phys {
            Phys::Running { table, .. } => Some(table),
            _ => None,
        }
    }

    /// A reader asks for a scan. `table_busy` is `zn_scan_active()`.
    pub fn request(
        &mut self,
        kind: Kind,
        st: &Station,
        table_busy: bool,
    ) -> Result<Accepted, Refused> {
        // The design rejects every request while the station joins or the
        // access point is up, also one that could share a running scan.
        if st.joining() {
            return Err(Refused::Joining);
        }
        if st.ap {
            return Err(Refused::Ap);
        }
        if let Phys::Running { kind: k, .. } = self.phys {
            if k != kind {
                return Err(Refused::Busy);
            }
            let i = self.free_slot().ok_or(Refused::Full)?;
            return Ok(Accepted::Joined(self.issue(i)));
        }
        if matches!(self.phys, Phys::Starting { .. }) {
            return Err(Refused::Busy);
        }
        if table_busy {
            return Err(Refused::Busy);
        }
        // A new physical scan forgets the held rows (zn_scan_start does), so
        // their readers go stale. Failed readers end here too: a failure
        // stays readable until the next physical scan starts, never longer,
        // so readers that never cancel cannot fill every slot for good.
        for s in self.slots.iter_mut() {
            if matches!(s, Slot::Done(..) | Slot::Failed(..)) {
                *s = Slot::Free;
            }
        }
        self.phys = Phys::Idle;
        let i = self.free_slot().ok_or(Refused::Full)?;
        let reader = self.issue(i);
        let activate = !st.active;
        self.phys = Phys::Starting { kind, activate };
        Ok(Accepted::Start { reader, activate })
    }

    /// The result of the start for `reader`: `Ok(table token)` or
    /// `Err(reason)`. `st` is read after any activation.
    pub fn started(&mut self, reader: u32, result: Result<u32, Reason>, st: &Station) -> Effects {
        let mut fx = Effects::default();
        let Phys::Starting { kind, activate } = self.phys else {
            return fx;
        };
        let Some(i) = self.slot_of(reader) else {
            return fx;
        };
        // The activation is ours even if the start failed; release below.
        if activate && st.active {
            self.activated = Some(st.epoch);
        }
        match result {
            Ok(table) if table != 0 => {
                self.phys = Phys::Running { kind, table };
            }
            Ok(_) => {
                self.phys = Phys::Idle;
                self.slots[i] = Slot::Failed(reader, Reason::Error);
                fx.notify(reader);
                self.restore(st, &mut fx);
            }
            Err(r) => {
                self.phys = Phys::Idle;
                self.slots[i] = Slot::Failed(reader, r);
                fx.notify(reader);
                self.restore(st, &mut fx);
            }
        }
        fx
    }

    /// The table reported the end of `table`. A token that is not the
    /// running scan's is late and ignored.
    pub fn ended(&mut self, table: u32, outcome: Outcome, st: &Station) -> Effects {
        let mut fx = Effects::default();
        if self.running() != Some(table) || table == 0 {
            return fx;
        }
        let reason = match outcome {
            Outcome::Done => None,
            Outcome::Timeout => Some(Reason::Timeout),
            Outcome::Cancelled => Some(Reason::Cancelled),
            Outcome::Lost => Some(Reason::Lost),
            Outcome::Other => Some(Reason::Error),
        };
        for s in self.slots.iter_mut() {
            if let Slot::Waiting(t) = *s {
                *s = match reason {
                    None => Slot::Done(t, table),
                    Some(r) => Slot::Failed(t, r),
                };
                fx.notify(t);
            }
        }
        self.phys = match reason {
            None => Phys::Held { table },
            Some(_) => Phys::Idle,
        };
        self.restore(st, &mut fx);
        fx
    }

    /// A reader leaves. Unknown tokens change nothing.
    pub fn cancel(&mut self, reader: u32, st: &Station) -> Effects {
        let mut fx = Effects::default();
        let Some(i) = self.slot_of(reader) else {
            return fx;
        };
        self.slots[i] = Slot::Free;
        let others = self
            .slots
            .iter()
            .any(|s| matches!(s, Slot::Waiting(_) | Slot::Done(..)));
        match self.phys {
            Phys::Running { table, .. } if !others => {
                fx.cancel = Some(table);
                self.phys = Phys::Idle;
                self.restore(st, &mut fx);
            }
            Phys::Held { table } if !self.slots.iter().any(|s| matches!(s, Slot::Done(..))) => {
                fx.cancel = Some(table);
                self.phys = Phys::Idle;
            }
            _ => {}
        }
        fx
    }

    /// Ends everything for a new VM, Sleep or USB disk mode.
    pub fn reset(&mut self, st: &Station) -> Effects {
        let mut fx = Effects {
            reset: true,
            ..Effects::default()
        };
        for s in self.slots.iter_mut() {
            if let Slot::Waiting(t) = *s {
                fx.notify(t);
            }
            *s = Slot::Free;
        }
        self.phys = Phys::Idle;
        self.restore(st, &mut fx);
        fx
    }

    /// The reader's state.
    pub fn state(&self, reader: u32) -> State {
        match self.slot_of(reader).map(|i| self.slots[i]) {
            Some(Slot::Waiting(_)) => State::Waiting,
            Some(Slot::Done(_, table)) => State::Done(table),
            Some(Slot::Failed(_, r)) => State::Failed(r),
            _ => State::Stale,
        }
    }

    /// Readers holding a slot: waiting, done or failed.
    pub fn readers(&self) -> usize {
        self.slots.iter().filter(|s| **s != Slot::Free).count()
    }

    fn restore(&mut self, st: &Station, fx: &mut Effects) {
        if let Some(epoch) = self.activated.take() {
            if st.status == 0 && st.epoch == epoch && !st.ap {
                fx.deactivate = true;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const DOWN: Station = Station {
        ap: false,
        active: false,
        status: 0,
        epoch: 5,
    };
    const UP: Station = Station {
        ap: false,
        active: true,
        status: 0,
        epoch: 5,
    };

    fn start(s: &mut Scan, st: &Station) -> (u32, bool) {
        match s.request(Kind::Active, st, false) {
            Ok(Accepted::Start { reader, activate }) => (reader, activate),
            other => panic!("{other:?}"),
        }
    }

    // V1 test_wifiscan: start activates a down interface, done releases it.
    #[test]
    fn activates_and_restores() {
        let mut s = Scan::new();
        let (r, act) = start(&mut s, &DOWN);
        assert!(act);
        assert!(s.started(r, Ok(7), &UP) == Effects::default());
        assert_eq!(s.state(r), State::Waiting);
        let fx = s.ended(7, Outcome::Done, &UP);
        assert!(fx.deactivate);
        assert_eq!(&fx.notify[..fx.notified], &[r]);
        assert_eq!(s.state(r), State::Done(7));
    }

    // V1: an interface that was up stays up.
    #[test]
    fn leaves_an_active_station() {
        let mut s = Scan::new();
        let (r, act) = start(&mut s, &UP);
        assert!(!act);
        s.started(r, Ok(7), &UP);
        assert!(!s.ended(7, Outcome::Done, &UP).deactivate);
    }

    // V1 _release: a join started meanwhile keeps the interface.
    #[test]
    fn status_or_epoch_change_keeps_station() {
        for later in [
            Station { status: 1, ..UP },
            Station { status: 3, ..UP },
            Station { epoch: 6, ..UP },
            Station { ap: true, ..UP },
        ] {
            let mut s = Scan::new();
            let (r, _) = start(&mut s, &DOWN);
            s.started(r, Ok(7), &UP);
            assert!(!s.ended(7, Outcome::Done, &later).deactivate, "{later:?}");
            // The claim to the interface is gone for good.
            assert!(!s.reset(&UP).deactivate);
        }
        // V1 switches off even an interface something already took down.
        let mut s = Scan::new();
        let (r, _) = start(&mut s, &DOWN);
        s.started(r, Ok(7), &UP);
        assert!(s.ended(7, Outcome::Done, &DOWN).deactivate);
    }

    // V1 refusal order: joining, then busy; neither touches the radio.
    #[test]
    fn refusals() {
        let mut s = Scan::new();
        let joining = Station { status: 2, ..DOWN };
        assert_eq!(
            s.request(Kind::Active, &joining, true),
            Err(Refused::Joining)
        );
        assert_eq!(
            s.request(Kind::Active, &Station { status: 1, ..UP }, false),
            Err(Refused::Joining)
        );
        assert_eq!(
            s.request(Kind::Active, &Station { ap: true, ..UP }, false),
            Err(Refused::Ap)
        );
        assert_eq!(s.request(Kind::Active, &DOWN, true), Err(Refused::Busy));
        assert_eq!(s.readers(), 0);
        // Status 3 (joined) may scan.
        assert!(
            s.request(Kind::Active, &Station { status: 3, ..UP }, false)
                .is_ok()
        );
    }

    #[test]
    fn compatible_readers_share() {
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &DOWN);
        assert_eq!(s.request(Kind::Active, &UP, true), Err(Refused::Busy)); // still starting
        s.started(a, Ok(9), &UP);
        let Ok(Accepted::Joined(b)) = s.request(Kind::Active, &UP, true) else {
            panic!()
        };
        assert_eq!(s.request(Kind::Passive, &UP, true), Err(Refused::Busy));
        let Ok(Accepted::Joined(c)) = s.request(Kind::Active, &UP, true) else {
            panic!()
        };
        let Ok(Accepted::Joined(d)) = s.request(Kind::Active, &UP, true) else {
            panic!()
        };
        assert_eq!(s.request(Kind::Active, &UP, true), Err(Refused::Full));
        let toks = [a, b, c, d];
        for (i, x) in toks.iter().enumerate() {
            assert!(toks[i + 1..].iter().all(|y| y != x));
        }
        // One leaves; the scan goes on.
        assert_eq!(s.cancel(b, &UP), Effects::default());
        assert_eq!(s.state(b), State::Stale);
        let fx = s.ended(9, Outcome::Done, &UP);
        assert_eq!(&fx.notify[..fx.notified], &[a, c, d]);
        assert!(fx.deactivate);
        for r in [a, c, d] {
            assert_eq!(s.state(r), State::Done(9));
        }
        // Rows are forgotten when the last holder leaves.
        assert_eq!(s.cancel(a, &UP).cancel, None);
        assert_eq!(s.cancel(c, &UP).cancel, None);
        assert_eq!(s.cancel(d, &UP).cancel, Some(9));
    }

    #[test]
    fn last_reader_cancels_running_scan() {
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &DOWN);
        s.started(a, Ok(9), &UP);
        let Ok(Accepted::Joined(b)) = s.request(Kind::Active, &UP, true) else {
            panic!()
        };
        assert_eq!(s.cancel(a, &UP).cancel, None);
        let fx = s.cancel(b, &UP);
        assert_eq!(fx.cancel, Some(9));
        assert!(fx.deactivate);
        assert_eq!(s.running(), None);
        // The table drains: a new request is refused before the radio.
        assert_eq!(s.request(Kind::Active, &DOWN, true), Err(Refused::Busy));
    }

    #[test]
    fn late_end_is_ignored() {
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &UP);
        s.started(a, Ok(9), &UP);
        assert_eq!(s.ended(8, Outcome::Done, &UP), Effects::default());
        assert_eq!(s.ended(0, Outcome::Done, &UP), Effects::default());
        assert_eq!(s.state(a), State::Waiting);
        s.cancel(a, &UP);
        assert_eq!(s.ended(9, Outcome::Done, &UP), Effects::default());
        assert_eq!(s.state(a), State::Stale);
    }

    #[test]
    fn failures_reach_every_reader_and_restore() {
        for (o, r) in [
            (Outcome::Timeout, Reason::Timeout),
            (Outcome::Cancelled, Reason::Cancelled),
            (Outcome::Lost, Reason::Lost),
            (Outcome::Other, Reason::Error),
        ] {
            let mut s = Scan::new();
            let (a, _) = start(&mut s, &DOWN);
            s.started(a, Ok(9), &UP);
            let Ok(Accepted::Joined(b)) = s.request(Kind::Active, &UP, false) else {
                panic!()
            };
            let fx = s.ended(9, o, &UP);
            assert!(fx.deactivate);
            assert_eq!(fx.notified, 2);
            assert_eq!(s.state(a), State::Failed(r));
            assert_eq!(s.state(b), State::Failed(r));
            // A failed scan holds no rows: cancel needs no table call.
            assert_eq!(s.cancel(a, &UP).cancel, None);
        }
    }

    // V1 _fail after a refused start releases the interface it brought up.
    #[test]
    fn failed_start_restores() {
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &DOWN);
        let fx = s.started(a, Err(Reason::Radio(-1)), &UP);
        assert!(fx.deactivate);
        assert_eq!(s.state(a), State::Failed(Reason::Radio(-1)));
        // Activation itself failed: nothing to restore.
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &DOWN);
        let fx = s.started(a, Err(Reason::Radio(-5)), &DOWN);
        assert!(!fx.deactivate);
        assert_eq!(fx.notified, 1);
        // Busy from the table.
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &UP);
        s.started(a, Err(Reason::Busy), &UP);
        assert_eq!(s.state(a), State::Failed(Reason::Busy));
        // Token 0 is not a scan.
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &UP);
        s.started(a, Ok(0), &UP);
        assert_eq!(s.state(a), State::Failed(Reason::Error));
    }

    #[test]
    fn started_for_another_reader_is_ignored() {
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &UP);
        assert_eq!(s.started(a ^ 4, Ok(9), &UP), Effects::default());
        assert_eq!(s.running(), None);
        s.started(a, Ok(9), &UP);
        assert_eq!(s.started(a, Ok(10), &UP), Effects::default());
        assert_eq!(s.running(), Some(9));
    }

    #[test]
    fn reset_ends_all_and_restores() {
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &DOWN);
        s.started(a, Ok(9), &UP);
        let Ok(Accepted::Joined(b)) = s.request(Kind::Active, &UP, false) else {
            panic!()
        };
        let fx = s.reset(&UP);
        assert!(fx.reset && fx.deactivate);
        assert_eq!(&fx.notify[..fx.notified], &[a, b]);
        assert_eq!(s.state(a), State::Stale);
        assert_eq!(s.readers(), 0);
        assert_eq!(s.ended(9, Outcome::Done, &UP), Effects::default());
        // Reset with nothing running still resets the table.
        let fx = s.reset(&UP);
        assert!(fx.reset && !fx.deactivate && fx.notified == 0);
    }

    #[test]
    fn new_scan_makes_held_rows_stale() {
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &UP);
        s.started(a, Ok(9), &UP);
        s.ended(9, Outcome::Done, &UP);
        let (b, _) = start(&mut s, &UP);
        assert_eq!(s.state(a), State::Stale);
        assert_eq!(s.state(b), State::Waiting);
        // A failed reader keeps its reason until the next start.
        s.started(b, Err(Reason::Busy), &UP);
        assert_eq!(s.state(b), State::Failed(Reason::Busy));
        let (c, _) = start(&mut s, &UP);
        assert_eq!(s.state(b), State::Stale);
        assert_ne!(b, c);
    }

    #[test]
    fn tokens_are_never_zero_and_wrap() {
        let mut s = Scan::new();
        s.sequence = u32::MAX >> SLOT_BITS;
        let (a, _) = start(&mut s, &UP);
        assert_ne!(a, 0);
        assert_eq!(a >> SLOT_BITS, 1);
        assert_eq!(s.state(0), State::Stale);
        assert_eq!(s.state(a + (1 << SLOT_BITS)), State::Stale);
        assert_eq!(s.state(a | 3), State::Stale);
    }

    // Design: joining or AP refuses even a reader that could share.
    #[test]
    fn joining_or_ap_refuses_sharing() {
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &UP);
        s.started(a, Ok(9), &UP);
        for st in [Station { status: 1, ..UP }, Station { status: 2, ..UP }] {
            assert_eq!(s.request(Kind::Active, &st, true), Err(Refused::Joining));
        }
        assert_eq!(
            s.request(Kind::Active, &Station { ap: true, ..UP }, true),
            Err(Refused::Ap)
        );
        assert_eq!(s.readers(), 1);
        assert_eq!(s.running(), Some(9));
        assert!(matches!(
            s.request(Kind::Active, &UP, true),
            Ok(Accepted::Joined(_))
        ));
    }

    // Four failures nobody cancels do not block the next scan.
    #[test]
    fn failures_are_reclaimed_by_the_next_start() {
        let mut s = Scan::new();
        let (a, _) = start(&mut s, &DOWN);
        s.started(a, Ok(9), &UP);
        let mut failed = [a; READERS];
        for f in failed.iter_mut().skip(1) {
            let Ok(Accepted::Joined(r)) = s.request(Kind::Active, &UP, true) else {
                panic!()
            };
            *f = r;
        }
        assert!(s.ended(9, Outcome::Timeout, &UP).deactivate);
        assert_eq!(s.readers(), READERS);
        for f in failed {
            assert_eq!(s.state(f), State::Failed(Reason::Timeout));
        }
        // Refusals keep the failures and touch nothing.
        assert_eq!(s.request(Kind::Active, &UP, true), Err(Refused::Busy));
        assert_eq!(
            s.request(Kind::Active, &Station { status: 2, ..UP }, false),
            Err(Refused::Joining)
        );
        assert_eq!(s.state(failed[0]), State::Failed(Reason::Timeout));
        let (r, act) = start(&mut s, &DOWN);
        assert!(act);
        for f in failed {
            assert_eq!(s.state(f), State::Stale);
            assert_eq!(s.cancel(f, &UP), Effects::default());
        }
        s.started(r, Ok(9), &UP);
        assert_eq!(s.readers(), 1);
    }
}

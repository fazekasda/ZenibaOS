// SPDX-License-Identifier: Apache-2.0
//! Station association: the transitions for joining, retry pauses, recovery,
//! single attempts and explicit leave. Plan row N21.
//!
//! The rules are those of the V1 service, `Service.join()`, `leave()`,
//! `shutdown()` and `_poll_link()` in `experiment/network-service/zeniba_net.py`,
//! and the failed start handling of `experiment/netconfig/zeniba_wifi.py`.
//!
//! The machine is pure. The caller passes one [`Input`] per step with the
//! current time and runs the [`RadioAction`] it gets back before the next
//! input. It never sees an SSID or a key: the caller keeps the configuration
//! and must leave or shut down before it drops it, because a link that is not
//! left is retried.
//!
//! Times are wrapping `u32` milliseconds and are compared by wrap-safe
//! difference, like MicroPython's `ticks_diff`. A difference is only
//! meaningful while it is below 2^31 ms.
//!
//! # States
//!
//! | State | Phase | Left by |
//! | --- | --- | --- |
//! | off | DOWN | join |
//! | joining | STARTING | up reading, deadline, driver failure, refused start, join, shutdown |
//! | up | UP | down reading, leave, join, shutdown |
//! | stopping | STOPPING | down reading, join, shutdown |
//! | lost | LOST | up reading, retry after the pause, join, shutdown |
//! | failed | FAILED | up reading, retry after the pause, join, shutdown |
//!
//! Stopping is V1's `up` after `leave()`: V1 keeps the link up until the driver
//! reports it down. It goes to lost, as in V1, and V1's `link_lost` counts it.
//!
//! # Interface epoch
//!
//! The epoch advances by one, wrapping, in exactly these steps:
//!
//! - a step that returns an action other than [`RadioAction::None`]: a join, a
//!   leave, a shutdown, a retry, a failed first join and a refused first join;
//! - a step that sees the link or its address go down while up or stopping,
//!   and an `Off` or `Fail` input while up or stopping.
//!
//! It never advances twice in one step. It is compared only by equality. The
//! new value is in place when `step` returns, so the caller can retire what
//! the old epoch holds (`Handles::release_old_interface`) before it runs the
//! action, and nothing of the new link can be acquired under the old epoch. A
//! changed address while the link stays up must be reported as one
//! observation without an address, so that it advances the epoch.
//!
//! # Snapshot
//!
//! This module owns `interface_epoch`, `sequence`, `mode`, `phase` and `cause`
//! of [`LinkSnapshot`]. The station adapter (N22) fills `valid`, the readings
//! and `dhcp`, because only it knows whether DHCP or a static address is used.
//! `sequence` advances by one in every step that changes one of the five
//! owned fields. A reading that changes alone does not move it.

use super::abi::{
    LINK_CAUSE_ADDRESS_LOST, LINK_CAUSE_AUTH, LINK_CAUSE_DRIVER, LINK_CAUSE_LINK_LOST,
    LINK_CAUSE_NONE, LINK_CAUSE_NOT_FOUND, LINK_CAUSE_REQUESTED, LINK_CAUSE_SHUTDOWN,
    LINK_CAUSE_TIMEOUT, LINK_MODE_OFF, LINK_MODE_STATION, LINK_PHASE_DOWN, LINK_PHASE_FAILED,
    LINK_PHASE_LOST, LINK_PHASE_STARTING, LINK_PHASE_STOPPING, LINK_PHASE_UP, LinkCause, LinkMode,
    LinkPhase, LinkSnapshot,
};

/// Pauses before each automatic retry, counted from the moment the link went
/// lost or failed. The last one repeats. V1 `RETRY_PAUSES_MS`.
pub const RETRY_PAUSES_MS: [u32; 4] = [5000, 15000, 30000, 60000];

/// Deadline of a retry, and the usual one of a join. V1 `JOIN_TIMEOUT_MS`.
pub const JOIN_TIMEOUT_MS: u32 = 30000;

/// The longest join timeout. A longer one is cut to this, so that the
/// deadline stays within wrap-safe reach.
pub const MAX_JOIN_TIMEOUT_MS: u32 = i32::MAX as u32;

/// A join requested by system code.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct JoinRequest {
    /// Time from the start to the deadline.
    pub timeout_ms: u32,
    /// A single attempt: if it fails, the radio is left and nothing retries
    /// it. Once the link has been up, a later loss is retried as usual.
    pub once: bool,
    /// The driver reports the link up with an address right now, read after
    /// any leave the caller ran and before the join starts. After a leave
    /// such a link is the old one and does not count until a down is seen.
    pub reads_up: bool,
}

/// What the driver reports about the link, one value per observation. These
/// are the CYW43 link states V1 reads with `WLAN.status()`. A driver without
/// a reason reports `Failed` for a failure and `Idle` otherwise.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Reading {
    /// Not joined and not joining (0).
    Idle,
    /// Joining (1).
    Joining,
    /// Associated, no address yet (2).
    NoAddress,
    /// Associated with an address (3). The only reading that is up.
    Up,
    /// The join failed, no reason given (-1).
    Failed,
    /// No access point with that name answered (-2).
    NotFound,
    /// The access point refused the join (-3). The key may be wrong.
    Rejected,
}

/// One observation of the driver.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Observation {
    /// The link now.
    pub reading: Reading,
    /// Whether the driver refused the join or rejoin of the previous step,
    /// and which call refused it. The caller reports it in the observation
    /// that directly follows that step, at the same time if it can. Ignored
    /// when no start is outstanding.
    pub refused: Refused,
}

/// Which driver call refused the start of the previous step.
///
/// The two differ only for a rejoin, the leave and join of an automatic
/// retry. V1 `_port_leave()` marks the leave before it calls the port, and
/// `_start_join()` clears that mark before it calls `port.join()`. So after
/// a refused leave the mark stays and the next join does not take a link
/// that still reads up for the old one; after a refused join it is clear.
///
/// The badge port cannot refuse a leave: V1 `zeniba_net_device.Port.leave()`
/// catches `OSError` from `disconnect()` and from the DHCP restart, and the
/// adapter (`firmware/net/station.c`, REJOIN) ignores the leave result and
/// runs the join. `Leave` is reached only by a port that can raise there,
/// such as V1's test ports.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Refused {
    /// Nothing was refused.
    None,
    /// The join was refused, after any leave of the step had run.
    Join,
    /// The leave of a rejoin was refused, so its join never ran.
    Leave,
    /// The radio chip did not answer the start (K08). Unlike a refused join, a
    /// join that system code asked for keeps being retried after the usual
    /// pause, unless it was a single attempt.
    Silent,
}

/// One input of a step.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Input {
    /// Start an association. Clears an earlier leave.
    Join(JoinRequest),
    /// Leave the association and retry nothing until the next join. The phase
    /// stays as it is, except that up becomes stopping.
    Leave,
    /// Leave the association, retry nothing and go off at once.
    Shutdown,
    /// System code turned the link off after it ran a leave: no network is
    /// selected, a trial was cancelled, or Wi-Fi was disabled or forgotten.
    /// Retries nothing and goes off at once with cause REQUESTED. No radio
    /// action, because the caller has already left. V1 `_set_link(LINK_OFF)`
    /// in `zeniba_wifi`. [`Input::Shutdown`] is the service shutting down.
    Off,
    /// System code marks the link failed after a change of network raised
    /// part way. Retries nothing until the next join. `Some` also sets the
    /// failure, `None` keeps it. No radio action, because the caller has
    /// already left. V1 `_set_link(LINK_FAILED)` in `zeniba_wifi`.
    Fail(Option<Failure>),
    /// The radio chip stopped answering and the caller powers it off (K08).
    /// The link fails with [`Failure::Radio`] and is retried after the usual
    /// pause, unless system code left it or asked for a single attempt that
    /// has not come up. No radio action: the next join starts the radio.
    RadioLost,
    /// What the driver reports now.
    Observe(Observation),
}

/// The driver work one step asks for. At most one per step.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum RadioAction {
    /// Nothing.
    None,
    /// Leave the association. Keeps the radio and the configuration.
    Leave,
    /// Start a join with the configuration the caller keeps.
    Join,
    /// Leave, then start a join: an automatic retry.
    Rejoin,
}

/// Why the last join ended in failed. V1 `FAIL_` values.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Failure {
    /// No answer before the deadline (`timeout`).
    Timeout,
    /// No access point with that name answered (`not-found`).
    NotFound,
    /// The access point refused the join (`rejected`).
    Rejected,
    /// Associated, but no address before the deadline (`no-address`).
    NoAddress,
    /// The driver reported a failure without a reason (`failed`).
    Join,
    /// The driver refused to start the join (`radio`).
    Radio,
}

/// The counters V1 reports. All wrap.
#[derive(Copy, Clone, Debug, Default, Eq, PartialEq)]
pub struct Counters {
    /// Joins the driver started, retries included (`stats["joins"]`).
    pub joins: u32,
    /// Automatic retries started (`stats["retries"]`).
    pub retries: u32,
    /// Times the link went down while up or stopping (`stats["link_lost"]`).
    pub link_lost: u32,
    /// Time from the start of joining to the step that saw the link up
    /// (`join_ms`). A join while already joining does not restart it, as in V1.
    pub join_ms: u32,
}

/// The link fields of [`LinkSnapshot`] that this module owns.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Link {
    pub interface_epoch: u32,
    pub sequence: u32,
    pub mode: LinkMode,
    pub phase: LinkPhase,
    pub cause: LinkCause,
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum State {
    Off,
    Joining,
    Up,
    Stopping,
    Lost,
    Failed,
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Attempt {
    /// A join that system code asked for.
    First,
    /// A single attempt that system code asked for.
    Once,
    /// An automatic retry.
    Retry,
}

/// The station association.
#[derive(Clone, Debug)]
pub struct Station {
    state: State,
    cause: LinkCause,
    /// When the state last changed. Joining to joining keeps it, as in V1.
    since: u32,
    deadline: u32,
    attempt: Attempt,
    /// Leave or shutdown since the last join: no automatic retry.
    left: bool,
    /// The link read down since the current join started.
    seen_down: bool,
    /// The driver was told to leave since the last join started.
    after_leave: bool,
    /// A join or rejoin was returned and its refusal could still be reported.
    start_pending: bool,
    /// Automatic retries since the link was last up.
    retry_n: u32,
    failure: Option<Failure>,
    counters: Counters,
    interface_epoch: u32,
    sequence: u32,
}

/// The epoch and sequence a restarted machine starts from, given those of the
/// last snapshot published: both move on, and neither is 0 (N45).
pub const fn resume(epoch: u32, sequence: u32) -> (u32, u32) {
    let next_epoch = if epoch == u32::MAX { 1 } else { epoch + 1 };
    let next_sequence = if sequence == u32::MAX { 1 } else { sequence + 1 };
    (next_epoch, next_sequence)
}

impl Station {
    /// An off station. `interface_epoch` and `sequence` continue the values of
    /// the snapshot published before, so that a restarted machine or a mode
    /// change repeats neither.
    pub const fn new(now: u32, interface_epoch: u32, sequence: u32) -> Self {
        Self {
            state: State::Off,
            cause: LINK_CAUSE_NONE,
            since: now,
            deadline: now,
            attempt: Attempt::First,
            left: false,
            seen_down: true,
            after_leave: false,
            start_pending: false,
            retry_n: 0,
            failure: None,
            counters: Counters {
                joins: 0,
                retries: 0,
                link_lost: 0,
                join_ms: 0,
            },
            interface_epoch,
            sequence,
        }
    }

    /// One step at time `now`. The caller runs the returned action before the
    /// next step.
    #[must_use]
    pub fn step(&mut self, now: u32, input: Input) -> RadioAction {
        let before = self.link();
        let was_up = matches!(self.state, State::Up | State::Stopping);
        let action = match input {
            Input::Join(request) => self.join(now, request),
            Input::Leave => self.leave(),
            Input::Shutdown => self.shutdown(now),
            Input::Off => self.halt(now, State::Off, None),
            Input::Fail(failure) => self.halt(now, State::Failed, failure),
            Input::RadioLost => self.radio_lost(now),
            Input::Observe(observation) => self.observe(now, observation),
        };
        // Up or stopping to any other state retires the link, also without an
        // action: `Off` or `Fail` after a leave the driver refused.
        let lost = was_up && !matches!(self.state, State::Up | State::Stopping);
        if action != RadioAction::None || lost {
            self.interface_epoch = self.interface_epoch.wrapping_add(1);
        }
        let after = self.link();
        if (after.interface_epoch, after.mode, after.phase, after.cause)
            != (
                before.interface_epoch,
                before.mode,
                before.phase,
                before.cause,
            )
        {
            self.sequence = self.sequence.wrapping_add(1);
        }
        action
    }

    /// The owned link fields.
    pub fn link(&self) -> Link {
        let phase = match self.state {
            State::Off => LINK_PHASE_DOWN,
            State::Joining => LINK_PHASE_STARTING,
            State::Up => LINK_PHASE_UP,
            // The epoch has already advanced here, while the mode is still
            // station: the link that is being left keeps its mode.
            State::Stopping => LINK_PHASE_STOPPING,
            State::Lost => LINK_PHASE_LOST,
            State::Failed => LINK_PHASE_FAILED,
        };
        let mode = if self.state == State::Off {
            LINK_MODE_OFF
        } else {
            LINK_MODE_STATION
        };
        Link {
            interface_epoch: self.interface_epoch,
            sequence: self.sequence,
            mode,
            phase,
            cause: self.cause,
        }
    }

    /// Write the owned fields into `snapshot` and leave the others alone.
    pub fn fill(&self, snapshot: &mut LinkSnapshot) {
        let link = self.link();
        snapshot.interface_epoch = link.interface_epoch;
        snapshot.sequence = link.sequence;
        snapshot.mode = link.mode;
        snapshot.phase = link.phase;
        snapshot.cause = link.cause;
    }

    /// Why the last join failed. Cleared when a join starts, kept otherwise.
    pub fn failure(&self) -> Option<Failure> {
        self.failure
    }

    pub fn counters(&self) -> Counters {
        self.counters
    }

    fn set_state(&mut self, state: State, now: u32) {
        if state != self.state {
            self.state = state;
            self.since = now;
        }
    }

    fn join(&mut self, now: u32, request: JoinRequest) -> RadioAction {
        self.left = false;
        self.retry_n = 0;
        self.attempt = if request.once {
            Attempt::Once
        } else {
            Attempt::First
        };
        self.cause = LINK_CAUSE_REQUESTED;
        self.start(now, request.timeout_ms, request.reads_up);
        RadioAction::Join
    }

    fn start(&mut self, now: u32, timeout_ms: u32, reads_up: bool) {
        self.seen_down = !(self.after_leave && reads_up);
        self.after_leave = false;
        self.failure = None;
        self.start_pending = true;
        self.counters.joins = self.counters.joins.wrapping_add(1);
        self.set_state(State::Joining, now);
        self.deadline = now.wrapping_add(timeout_ms.min(MAX_JOIN_TIMEOUT_MS));
    }

    fn leave(&mut self) -> RadioAction {
        self.left = true;
        self.after_leave = true;
        if self.state == State::Up {
            self.state = State::Stopping;
            self.cause = LINK_CAUSE_REQUESTED;
        }
        RadioAction::Leave
    }

    fn shutdown(&mut self, now: u32) -> RadioAction {
        self.left = true;
        self.after_leave = true;
        self.start_pending = false;
        self.set_state(State::Off, now);
        self.cause = LINK_CAUSE_SHUTDOWN;
        RadioAction::Leave
    }

    fn halt(&mut self, now: u32, state: State, failure: Option<Failure>) -> RadioAction {
        self.left = true;
        self.start_pending = false;
        if failure.is_some() {
            self.failure = failure;
        }
        self.cause = if state == State::Off {
            LINK_CAUSE_REQUESTED
        } else {
            LINK_CAUSE_DRIVER
        };
        self.set_state(state, now);
        RadioAction::None
    }

    fn radio_lost(&mut self, now: u32) -> RadioAction {
        if self.state == State::Off {
            return RadioAction::None;
        }
        if self.left {
            // A link that system code left does not become failed. One still
            // being left is gone now.
            if self.state == State::Stopping {
                self.cause = LINK_CAUSE_REQUESTED;
                self.set_state(State::Lost, now);
            }
            return RadioAction::None;
        }
        self.left = self.state == State::Joining && self.attempt == Attempt::Once;
        self.start_pending = false;
        self.after_leave = true;
        self.failure = Some(Failure::Radio);
        self.cause = LINK_CAUSE_DRIVER;
        // The pause counts from here, also when the link had failed before.
        self.state = State::Failed;
        self.since = now;
        RadioAction::None
    }

    fn observe(&mut self, now: u32, observation: Observation) -> RadioAction {
        let pending = core::mem::replace(&mut self.start_pending, false);
        if observation.refused != Refused::None && pending && self.state == State::Joining {
            return self.refused(now, observation.refused);
        }
        let up = observation.reading == Reading::Up;
        match self.state {
            State::Off => RadioAction::None,
            State::Joining => self.observe_joining(now, observation.reading),
            State::Up | State::Stopping => {
                if !up {
                    self.counters.link_lost = self.counters.link_lost.wrapping_add(1);
                    self.cause = if self.state == State::Stopping {
                        LINK_CAUSE_REQUESTED
                    } else if observation.reading == Reading::NoAddress {
                        LINK_CAUSE_ADDRESS_LOST
                    } else {
                        LINK_CAUSE_LINK_LOST
                    };
                    self.set_state(State::Lost, now);
                }
                RadioAction::None
            }
            State::Lost | State::Failed => {
                if up {
                    // The driver joined again by itself. No join, no counter.
                    self.retry_n = 0;
                    self.cause = LINK_CAUSE_NONE;
                    self.set_state(State::Up, now);
                    RadioAction::None
                } else if !self.left && elapsed(now, self.since) >= retry_pause(self.retry_n) {
                    self.retry(now)
                } else {
                    RadioAction::None
                }
            }
        }
    }

    fn observe_joining(&mut self, now: u32, reading: Reading) -> RadioAction {
        let up = reading == Reading::Up;
        if !up {
            self.seen_down = true;
        }
        if up && self.seen_down {
            self.counters.join_ms = now.wrapping_sub(self.since);
            self.retry_n = 0;
            self.cause = LINK_CAUSE_NONE;
            self.set_state(State::Up, now);
            return RadioAction::None;
        }
        let timed_out = elapsed(self.deadline, now) <= 0;
        let failed = matches!(
            reading,
            Reading::Failed | Reading::NotFound | Reading::Rejected
        );
        if !timed_out && !failed {
            return RadioAction::None;
        }
        let failure = match reading {
            Reading::Rejected => Failure::Rejected,
            Reading::NotFound => Failure::NotFound,
            Reading::Failed => Failure::Join,
            Reading::NoAddress => Failure::NoAddress,
            Reading::Idle | Reading::Joining | Reading::Up => Failure::Timeout,
        };
        self.failure = Some(failure);
        self.cause = failure_cause(failure);
        self.set_state(State::Failed, now);
        // A first join leaves the radio. A retry does not, so the driver's own
        // recovery keeps running until the next retry, which leaves right
        // before it joins. A single attempt is not retried at all.
        match self.attempt {
            Attempt::Retry => RadioAction::None,
            Attempt::First => {
                self.after_leave = true;
                RadioAction::Leave
            }
            Attempt::Once => {
                self.left = true;
                self.after_leave = true;
                RadioAction::Leave
            }
        }
    }

    fn retry(&mut self, now: u32) -> RadioAction {
        self.retry_n = self.retry_n.saturating_add(1);
        self.counters.retries = self.counters.retries.wrapping_add(1);
        self.attempt = Attempt::Retry;
        // The rejoin leaves first. The link read down in this step, so it
        // has been seen down for the new join.
        self.after_leave = true;
        self.start(now, JOIN_TIMEOUT_MS, false);
        RadioAction::Rejoin
    }

    fn refused(&mut self, now: u32, refused: Refused) -> RadioAction {
        // The join never started, so it does not count.
        self.counters.joins = self.counters.joins.wrapping_sub(1);
        self.failure = Some(Failure::Radio);
        self.cause = LINK_CAUSE_DRIVER;
        // Only reached while joining.
        self.state = State::Failed;
        self.since = now;
        if self.attempt == Attempt::Retry
            || (refused == Refused::Silent && self.attempt == Attempt::First)
        {
            // V1 `_retry`: the leave mark survives a refused leave and was
            // cleared by `_start_join` before a refused join. The next pause
            // applies either way.
            self.after_leave = refused != Refused::Join;
            return RadioAction::None;
        }
        // A refused join that system code asked for is left and not retried,
        // as `zeniba_wifi` does after `Service.join()` raised.
        self.left = true;
        self.after_leave = true;
        RadioAction::Leave
    }
}

/// `a - b` as V1's `ticks_diff`: negative when `a` is before `b`.
fn elapsed(a: u32, b: u32) -> i32 {
    a.wrapping_sub(b) as i32
}

fn retry_pause(retry_n: u32) -> i32 {
    let last = RETRY_PAUSES_MS.len() - 1;
    let index = usize::try_from(retry_n).map_or(last, |n| n.min(last));
    // Every pause is far below `i32::MAX`.
    RETRY_PAUSES_MS[index] as i32
}

fn failure_cause(failure: Failure) -> LinkCause {
    match failure {
        Failure::Timeout | Failure::NoAddress => LINK_CAUSE_TIMEOUT,
        Failure::NotFound => LINK_CAUSE_NOT_FOUND,
        Failure::Rejected => LINK_CAUSE_AUTH,
        Failure::Join | Failure::Radio => LINK_CAUSE_DRIVER,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::vec::Vec;

    // N45: a service restart in one VM continues the published values.
    #[test]
    fn restart_continues_epoch_and_sequence() {
        let mut first = Station::new(0, 1, 1);
        first.step(10, Input::Join(JoinRequest { timeout_ms: 1000, once: false, reads_up: false }));
        first.step(20, Input::Shutdown);
        let last = first.link();
        let (e, s) = resume(last.interface_epoch, last.sequence);
        let again = Station::new(30, e, s).link();
        assert!(again.interface_epoch > last.interface_epoch);
        assert!(again.sequence > last.sequence);
        assert_eq!(resume(u32::MAX, u32::MAX), (1, 1));
        assert_ne!(resume(u32::MAX - 1, 0).0, 0);
    }

    /// A driver like V1's `StatusPort` in `test_service.py`: a join brings the
    /// link up only while `answer` is set, `stale` keeps it up after a leave,
    /// and `status` is the driver status while the link is down.
    struct Rig {
        st: Station,
        now: u32,
        up: bool,
        answer: bool,
        stale: bool,
        status: i8,
        /// The next "join" or "leave" call of the driver is refused.
        refuse: Option<&'static str>,
        calls: Vec<(&'static str, u32)>,
    }

    impl Rig {
        fn at(now: u32) -> Self {
            Self {
                st: Station::new(now, 100, 0),
                now,
                up: false,
                answer: false,
                stale: false,
                status: 0,
                refuse: None,
                calls: Vec::new(),
            }
        }

        fn new() -> Self {
            Self::at(1000)
        }

        fn reading(&self) -> Reading {
            if self.up {
                return Reading::Up;
            }
            match self.status {
                1 => Reading::Joining,
                2 => Reading::NoAddress,
                -1 => Reading::Failed,
                -2 => Reading::NotFound,
                -3 => Reading::Rejected,
                _ => Reading::Idle,
            }
        }

        fn call(&mut self, name: &'static str) -> bool {
            self.calls.push((name, self.now));
            if self.refuse == Some(name) {
                self.refuse = None;
                return false;
            }
            true
        }

        fn driver_leave(&mut self) -> bool {
            let ok = self.call("leave");
            if ok && !self.stale {
                self.up = false;
            }
            ok
        }

        fn driver_join(&mut self) -> bool {
            let ok = self.call("join");
            if ok && self.answer {
                self.up = true;
            }
            ok
        }

        fn input(&mut self, input: Input) -> RadioAction {
            let action = self.st.step(self.now, input);
            let refused = match action {
                RadioAction::None => Refused::None,
                RadioAction::Leave => {
                    self.driver_leave();
                    Refused::None
                }
                RadioAction::Join if !self.driver_join() => Refused::Join,
                RadioAction::Rejoin if !self.driver_leave() => Refused::Leave,
                RadioAction::Rejoin if !self.driver_join() => Refused::Join,
                RadioAction::Join | RadioAction::Rejoin => Refused::None,
            };
            if refused != Refused::None {
                let observation = Observation {
                    reading: self.reading(),
                    refused,
                };
                let next = self.st.step(self.now, Input::Observe(observation));
                if next == RadioAction::Leave {
                    self.driver_leave();
                }
            }
            action
        }

        fn poll(&mut self) -> RadioAction {
            let reading = self.reading();
            self.input(Input::Observe(Observation {
                reading,
                refused: Refused::None,
            }))
        }

        /// V1 `run(port, svc, steps)`: poll, then 10 ms pass.
        fn run(&mut self, steps: u32) {
            for _ in 0..steps {
                self.poll();
                self.now = self.now.wrapping_add(10);
            }
        }

        fn join_with(&mut self, timeout_ms: u32, once: bool) -> RadioAction {
            let reads_up = self.up;
            self.input(Input::Join(JoinRequest {
                timeout_ms,
                once,
                reads_up,
            }))
        }

        fn join(&mut self) -> RadioAction {
            self.join_with(JOIN_TIMEOUT_MS, false)
        }

        fn leave(&mut self) -> RadioAction {
            self.input(Input::Leave)
        }

        fn shutdown(&mut self) -> RadioAction {
            self.input(Input::Shutdown)
        }

        fn phase(&self) -> LinkPhase {
            self.st.link().phase
        }

        fn joins_at(&self) -> Vec<u32> {
            self.calls
                .iter()
                .filter(|(name, _)| *name == "join")
                .map(|(_, t)| *t)
                .collect()
        }

        /// V1 `up_and_drop`: join, up, then the link drops. Returns the time
        /// of the drop.
        fn up_and_drop(&mut self) -> u32 {
            self.answer = true;
            self.join();
            self.run(2);
            assert_eq!(self.phase(), LINK_PHASE_UP);
            self.answer = false;
            self.calls.clear();
            self.up = false;
            self.poll();
            assert_eq!(self.phase(), LINK_PHASE_LOST);
            let t0 = self.now;
            self.now += 10;
            t0
        }
    }

    // V1 test_service.py ServiceTests.test_join_time_is_measured.
    #[test]
    fn join_time_is_measured() {
        let mut rig = Rig::new();
        rig.join_with(10000, false);
        let start = rig.now;
        rig.now = start + 2100;
        rig.poll();
        assert_eq!(rig.phase(), LINK_PHASE_STARTING);
        rig.now = start + 2340;
        rig.up = true;
        rig.poll();
        assert_eq!(rig.phase(), LINK_PHASE_UP);
        assert_eq!(rig.st.counters().join_ms, 2340);
    }

    // V1 ServiceTests.test_join_timeout.
    #[test]
    fn join_timeout() {
        let mut rig = Rig::new();
        rig.join_with(100, false);
        assert_eq!(rig.phase(), LINK_PHASE_STARTING);
        rig.run(20);
        assert_eq!(rig.phase(), LINK_PHASE_FAILED);
        assert_eq!(rig.st.failure(), Some(Failure::Timeout));
        assert_eq!(rig.st.link().cause, LINK_CAUSE_TIMEOUT);
    }

    // V1 LinkRecoveryTests.test_link_returns_by_itself.
    #[test]
    fn link_returns_by_itself() {
        let mut rig = Rig::new();
        rig.up_and_drop();
        let joins = rig.st.counters().joins;
        rig.run(100);
        assert_eq!(rig.phase(), LINK_PHASE_LOST);
        rig.up = true;
        rig.poll();
        assert_eq!(rig.phase(), LINK_PHASE_UP);
        assert!(rig.calls.is_empty());
        let counters = rig.st.counters();
        assert_eq!(counters.joins, joins);
        assert_eq!(counters.link_lost, 1);
        assert_eq!(counters.retries, 0);
    }

    // V1 LinkRecoveryTests.test_failed_link_returns_by_itself.
    #[test]
    fn failed_link_returns_by_itself() {
        let mut rig = Rig::new();
        rig.join_with(1000, false);
        rig.run(101);
        assert_eq!(rig.phase(), LINK_PHASE_FAILED);
        rig.up = true;
        rig.poll();
        assert_eq!(rig.phase(), LINK_PHASE_UP);
        assert_eq!(rig.st.counters().joins, 1);
    }

    // V1 LinkRecoveryTests.test_retry_schedule.
    #[test]
    fn retry_schedule() {
        let mut rig = Rig::new();
        let t0 = rig.up_and_drop();
        let joins = rig.st.counters().joins;
        rig.run(499);
        assert!(rig.calls.is_empty(), "no join before 5 s");
        rig.run(1);
        assert_eq!(rig.calls, [("leave", t0 + 5000), ("join", t0 + 5000)]);
        assert_eq!(rig.phase(), LINK_PHASE_STARTING);
        rig.run(33000);
        let mut expected = Vec::new();
        let mut t = t0;
        for pause in [5000, 15000, 30000, 60000, 60000, 60000] {
            t += pause;
            if t > rig.now {
                break;
            }
            expected.push(("leave", t));
            expected.push(("join", t));
            t += JOIN_TIMEOUT_MS;
        }
        // A retry that times out does not leave.
        assert_eq!(rig.calls, expected);
        assert!(expected.len() >= 10);
        let counters = rig.st.counters();
        assert_eq!(counters.joins - joins, expected.len() as u32 / 2);
        assert_eq!(counters.retries, expected.len() as u32 / 2);
        assert_eq!(counters.link_lost, 1);
    }

    // V1 LinkRecoveryTests.test_no_retry_after_leave.
    #[test]
    fn no_retry_after_leave() {
        for when in [0, 2000, 6000] {
            let mut rig = Rig::new();
            rig.up_and_drop();
            rig.run(when / 10);
            rig.leave();
            rig.calls.clear();
            rig.run(30000);
            assert!(rig.joins_at().is_empty(), "{when}");
        }
    }

    // V1 LinkRecoveryTests.test_no_retry_after_shutdown.
    #[test]
    fn no_retry_after_shutdown() {
        let mut rig = Rig::new();
        rig.up_and_drop();
        rig.shutdown();
        rig.calls.clear();
        rig.run(30000);
        assert!(rig.calls.is_empty());
        assert_eq!(rig.phase(), LINK_PHASE_DOWN);
        assert_eq!(rig.st.link().mode, LINK_MODE_OFF);
        assert_eq!(rig.st.link().cause, LINK_CAUSE_SHUTDOWN);
    }

    // V1 LinkRecoveryTests.test_no_retry_from_off_or_unconfigured, the off
    // part. The caller keeps the configuration and leaves before it drops it.
    #[test]
    fn no_retry_from_off() {
        let mut rig = Rig::new();
        rig.run(30000);
        assert!(rig.calls.is_empty());
        assert_eq!(rig.phase(), LINK_PHASE_DOWN);
    }

    // V1 LinkRecoveryTests.test_first_join_failure_is_retried.
    #[test]
    fn first_join_failure_is_retried() {
        let mut rig = Rig::new();
        rig.join();
        let mut phases = Vec::new();
        for _ in 0..3600 {
            rig.poll();
            phases.push(rig.phase());
            rig.now += 10;
        }
        assert_eq!(
            rig.calls,
            [
                ("join", 1000),
                ("leave", 31000),
                ("leave", 36000),
                ("join", 36000)
            ]
        );
        let first = phases.iter().position(|&p| p == LINK_PHASE_FAILED).unwrap();
        assert_eq!(phases[first - 1], LINK_PHASE_STARTING);
        rig.run(3100);
        assert_eq!(rig.calls.len(), 4);
        assert_eq!(rig.phase(), LINK_PHASE_FAILED);
        rig.answer = true;
        rig.run(1500);
        assert_eq!(rig.calls[4..], [("leave", 81000), ("join", 81000)]);
        assert_eq!(rig.phase(), LINK_PHASE_UP);
        assert_eq!(rig.st.counters().retries, 2);
        assert_eq!(rig.st.counters().joins, 3);
    }

    // V1 LinkRecoveryTests.test_retry_that_raises and
    // SingleAttemptTests.test_raising_retry_reports_radio.
    /// `zeniba_wifi` turns the link off after a leave when no network is
    /// selected, a trial is cancelled or Wi-Fi is disabled. The cause is
    /// REQUESTED, not SHUTDOWN, and nothing is retried (#106 note for N24).
    #[test]
    fn requested_off_is_not_shutdown() {
        let mut rig = Rig::new();
        rig.answer = true;
        rig.join();
        rig.run(2);
        let epoch = rig.st.link().interface_epoch;
        assert_eq!(rig.leave(), RadioAction::Leave);
        assert_eq!(rig.phase(), LINK_PHASE_STOPPING);
        assert_eq!(rig.input(Input::Off), RadioAction::None);
        let link = rig.st.link();
        assert_eq!(
            (link.mode, link.phase, link.cause),
            (LINK_MODE_OFF, LINK_PHASE_DOWN, LINK_CAUSE_REQUESTED)
        );
        assert_eq!(link.interface_epoch, epoch.wrapping_add(2));
        // Off ignores readings, up or down, and retries nothing.
        rig.answer = false;
        rig.calls.clear();
        rig.run(1000);
        rig.up = false;
        rig.run(1000);
        assert!(rig.calls.is_empty());
        assert_eq!(rig.phase(), LINK_PHASE_DOWN);
        // A join starts over as usual.
        rig.answer = true;
        rig.join();
        rig.run(2);
        assert_eq!(rig.phase(), LINK_PHASE_UP);
        rig.shutdown();
        assert_eq!(rig.st.link().cause, LINK_CAUSE_SHUTDOWN);
    }

    /// `zeniba_wifi` marks the link failed after a change raised part way:
    /// `failure = FAIL_RADIO` for a trial, unchanged for a reconnect.
    #[test]
    fn requested_fail_keeps_or_sets_failure_and_is_not_retried() {
        let mut rig = Rig::new();
        rig.status = -2;
        rig.join_with(1000, true);
        rig.run(2);
        assert_eq!(rig.st.failure(), Some(Failure::NotFound));
        rig.leave();
        assert_eq!(rig.input(Input::Fail(None)), RadioAction::None);
        assert_eq!(rig.st.failure(), Some(Failure::NotFound));
        assert_eq!(rig.st.link().cause, LINK_CAUSE_DRIVER);
        rig.leave();
        rig.input(Input::Fail(Some(Failure::Radio)));
        assert_eq!(rig.st.failure(), Some(Failure::Radio));
        assert_eq!(rig.phase(), LINK_PHASE_FAILED);
        rig.calls.clear();
        rig.run(10000);
        assert!(rig.calls.is_empty());
        // From up, after a leave the driver refused, the old link retires.
        let mut rig = Rig::new();
        rig.answer = true;
        rig.join();
        rig.run(2);
        let epoch = rig.st.link().interface_epoch;
        rig.refuse = Some("leave");
        rig.input(Input::Fail(None));
        assert_eq!(rig.st.link().interface_epoch, epoch.wrapping_add(1));
    }

    #[test]
    fn refused_retry() {
        for (step, calls) in [("join", 2), ("leave", 1)] {
            let mut rig = Rig::new();
            let t0 = rig.up_and_drop();
            rig.run(499);
            rig.refuse = Some(step);
            rig.poll();
            assert_eq!(rig.calls.len(), calls, "{step}");
            assert_eq!(rig.phase(), LINK_PHASE_FAILED, "{step}");
            assert_eq!(rig.st.failure(), Some(Failure::Radio), "{step}");
            assert_eq!(rig.st.link().cause, LINK_CAUSE_DRIVER, "{step}");
            assert_eq!(rig.st.counters().retries, 1);
            // The refused join is not counted.
            assert_eq!(rig.st.counters().joins, 1);
            rig.now += 10;
            rig.answer = true;
            rig.run(1499);
            assert_eq!(rig.joins_at().len(), calls - 1, "{step}");
            rig.run(1);
            assert_eq!(*rig.joins_at().last().unwrap(), t0 + 5000 + 15000);
            rig.run(1);
            assert_eq!(rig.phase(), LINK_PHASE_UP, "{step}");
            assert_eq!(rig.st.counters().retries, 2);
        }
    }

    /// V1 `_retry` with a refused leave keeps `_after_leave`, so the next
    /// join does not take a link that still reads up for the old network.
    /// A refused join had cleared it in `_start_join`, so the next join takes
    /// such a link at once. Checked against V1 `Service` with a port whose
    /// leave or join raises (N24 follow-up of #106, `station.rs:415`).
    #[test]
    fn refused_rejoin_leave_keeps_the_leave_mark_for_the_next_join() {
        for (step, refused, next_phase) in [
            ("leave", Refused::Leave, LINK_PHASE_STARTING),
            ("join", Refused::Join, LINK_PHASE_UP),
        ] {
            let mut rig = Rig::new();
            rig.up_and_drop();
            rig.run(499);
            rig.refuse = Some(step);
            rig.poll();
            assert_eq!(rig.phase(), LINK_PHASE_FAILED, "{step}");
            assert_eq!(rig.st.after_leave, refused == Refused::Leave, "{step}");
            assert_eq!(rig.st.failure(), Some(Failure::Radio), "{step}");
            assert_eq!(rig.st.counters().joins, 1, "{step}");
            // The driver reads the old link up again; system code joins.
            rig.up = true;
            rig.stale = true;
            assert_eq!(rig.join(), RadioAction::Join, "{step}");
            rig.poll();
            assert_eq!(rig.phase(), next_phase, "{step}");
            if refused == Refused::Leave {
                // Up only once the driver has read down since the join.
                rig.up = false;
                rig.poll();
                rig.up = true;
                rig.poll();
                assert_eq!(rig.phase(), LINK_PHASE_UP, "{step}");
            }
        }
    }

    // V1 LinkRecoveryTests.test_success_resets_the_schedule.
    #[test]
    fn success_resets_the_schedule() {
        let mut rig = Rig::new();
        let t0 = rig.up_and_drop();
        rig.run(3500);
        rig.answer = true;
        rig.run(1501);
        assert_eq!(rig.joins_at(), [t0 + 5000, t0 + 50000]);
        assert_eq!(rig.phase(), LINK_PHASE_UP);
        rig.answer = false;
        rig.calls.clear();
        rig.up = false;
        rig.poll();
        let t1 = rig.now;
        assert_eq!(rig.st.counters().link_lost, 2);
        rig.run(501);
        assert_eq!(rig.joins_at(), [t1 + 5000]);
    }

    // V1 SingleAttemptTests.test_failed_single_attempt_is_not_retried.
    #[test]
    fn failed_single_attempt_is_not_retried() {
        for (status, failure, cause) in [
            (-3, Failure::Rejected, LINK_CAUSE_AUTH),
            (-2, Failure::NotFound, LINK_CAUSE_NOT_FOUND),
            (-1, Failure::Join, LINK_CAUSE_DRIVER),
        ] {
            let mut rig = Rig::new();
            rig.join_with(JOIN_TIMEOUT_MS, true);
            rig.run(5);
            rig.status = status;
            rig.poll();
            assert_eq!(rig.phase(), LINK_PHASE_FAILED, "{status}");
            assert_eq!(rig.st.failure(), Some(failure));
            assert_eq!(rig.st.link().cause, cause);
            assert_eq!(rig.calls.last().unwrap().0, "leave");
            rig.status = 0;
            rig.run(30000);
            assert_eq!(rig.joins_at().len(), 1);
            assert_eq!(rig.st.counters().retries, 0);
            assert_eq!(rig.phase(), LINK_PHASE_FAILED);
        }
    }

    // V1 SingleAttemptTests.test_single_attempt_timeout.
    #[test]
    fn single_attempt_timeout() {
        for (status, failure) in [
            (1, Failure::Timeout),
            (2, Failure::NoAddress),
            (0, Failure::Timeout),
        ] {
            let mut rig = Rig::new();
            rig.status = status;
            rig.join_with(1000, true);
            rig.run(99);
            assert_eq!(rig.phase(), LINK_PHASE_STARTING);
            rig.run(2);
            assert_eq!(rig.phase(), LINK_PHASE_FAILED);
            assert_eq!(rig.st.failure(), Some(failure));
            assert_eq!(rig.st.link().cause, LINK_CAUSE_TIMEOUT);
            rig.run(30000);
            assert_eq!(rig.joins_at().len(), 1);
        }
    }

    // V1 SingleAttemptTests.test_ordinary_join_failure_still_retried.
    #[test]
    fn ordinary_join_failure_still_retried() {
        let mut rig = Rig::new();
        rig.join();
        rig.run(2);
        rig.status = -3;
        rig.poll();
        assert_eq!(rig.st.failure(), Some(Failure::Rejected));
        rig.status = 0;
        rig.run(600);
        assert_eq!(rig.joins_at().len(), 2);
        assert_eq!(rig.st.failure(), None, "a new attempt clears the reason");
    }

    // V1 SingleAttemptTests.test_successful_single_attempt_retries_after_loss.
    #[test]
    fn successful_single_attempt_retries_after_loss() {
        let mut rig = Rig::new();
        rig.answer = true;
        rig.join_with(JOIN_TIMEOUT_MS, true);
        rig.run(2);
        assert_eq!(rig.phase(), LINK_PHASE_UP);
        rig.answer = false;
        rig.up = false;
        rig.poll();
        assert_eq!(rig.phase(), LINK_PHASE_LOST);
        rig.run(501);
        assert_eq!(rig.joins_at().len(), 2);
        assert_eq!(rig.st.counters().retries, 1);
    }

    // V1 SingleAttemptTests.test_stale_link_after_leave_is_not_the_new_join.
    #[test]
    fn stale_link_after_leave_is_not_the_new_join() {
        let mut rig = Rig::new();
        rig.answer = true;
        rig.join();
        rig.run(2);
        assert_eq!(rig.phase(), LINK_PHASE_UP);
        rig.stale = true;
        rig.answer = false;
        rig.leave();
        rig.join_with(2000, true);
        rig.run(100);
        assert_eq!(
            rig.phase(),
            LINK_PHASE_STARTING,
            "the old link does not count"
        );
        rig.up = false;
        rig.poll();
        assert_eq!(rig.phase(), LINK_PHASE_STARTING);
        rig.up = true;
        rig.poll();
        assert_eq!(rig.phase(), LINK_PHASE_UP);

        // A stale link that never drops ends the attempt at its deadline.
        let mut rig = Rig::new();
        rig.answer = true;
        rig.join();
        rig.run(2);
        rig.stale = true;
        rig.answer = false;
        rig.leave();
        rig.join_with(1000, true);
        rig.run(101);
        assert_eq!(rig.phase(), LINK_PHASE_FAILED);
        assert_eq!(rig.st.failure(), Some(Failure::Timeout));
        rig.run(30000);
        assert_eq!(rig.joins_at().len(), 2);
    }

    // V1 SingleAttemptTests.test_first_join_without_leave_accepts_an_up_link.
    #[test]
    fn first_join_without_leave_accepts_an_up_link() {
        let mut rig = Rig::new();
        rig.up = true;
        rig.join();
        rig.poll();
        assert_eq!(rig.phase(), LINK_PHASE_UP);
    }

    // zeniba_wifi.join_network() and _apply(): Service.join() raised.
    #[test]
    fn refused_first_join_is_left_and_not_retried() {
        for once in [false, true] {
            let mut rig = Rig::new();
            rig.refuse = Some("join");
            rig.join_with(JOIN_TIMEOUT_MS, once);
            assert_eq!(rig.calls, [("join", 1000), ("leave", 1000)]);
            assert_eq!(rig.phase(), LINK_PHASE_FAILED);
            assert_eq!(rig.st.failure(), Some(Failure::Radio));
            assert_eq!(rig.st.counters().joins, 0);
            rig.run(30000);
            assert_eq!(rig.calls.len(), 2);
        }
    }

    #[test]
    fn refusal_without_a_start_is_ignored() {
        let mut rig = Rig::new();
        let observe = Input::Observe(Observation {
            reading: Reading::Idle,
            refused: Refused::Join,
        });
        assert_eq!(rig.input(observe), RadioAction::None);
        assert_eq!(rig.phase(), LINK_PHASE_DOWN);
        rig.join();
        rig.poll();
        // Too late: the observation after the join has passed.
        assert_eq!(rig.input(observe), RadioAction::None);
        assert_eq!(rig.phase(), LINK_PHASE_STARTING);
        assert_eq!(rig.st.failure(), None);
    }

    #[test]
    fn clock_wraps_during_a_join() {
        let mut rig = Rig::at(u32::MAX - 15000);
        rig.join();
        rig.run(3000);
        assert_eq!(rig.phase(), LINK_PHASE_STARTING);
        rig.run(1);
        assert_eq!(rig.phase(), LINK_PHASE_FAILED);
        assert_eq!(
            rig.calls[1],
            ("leave", (u32::MAX - 15000).wrapping_add(30000))
        );

        let mut rig = Rig::at(u32::MAX - 1000);
        rig.join();
        rig.now = rig.now.wrapping_add(2340);
        rig.up = true;
        rig.poll();
        assert_eq!(rig.st.counters().join_ms, 2340);
    }

    #[test]
    fn clock_wraps_during_a_pause() {
        let mut rig = Rig::at(u32::MAX - 3000 - 30);
        let t0 = rig.up_and_drop();
        rig.run(499);
        assert!(rig.calls.is_empty());
        rig.run(1);
        assert_eq!(rig.joins_at(), [t0.wrapping_add(5000)]);
        assert!(t0.wrapping_add(5000) < t0);
    }

    #[test]
    fn long_timeout_is_cut() {
        let mut rig = Rig::new();
        rig.join_with(u32::MAX, false);
        rig.run(10);
        assert_eq!(rig.phase(), LINK_PHASE_STARTING);
        rig.now = rig.now.wrapping_add(MAX_JOIN_TIMEOUT_MS);
        rig.poll();
        assert_eq!(rig.phase(), LINK_PHASE_FAILED);
    }

    #[test]
    fn up_reading_right_after_a_leave() {
        let mut rig = Rig::new();
        rig.answer = true;
        rig.join();
        rig.run(2);
        let epoch = rig.st.link().interface_epoch;
        rig.stale = true;
        assert_eq!(rig.leave(), RadioAction::Leave);
        let link = rig.st.link();
        assert_eq!(
            (link.phase, link.mode, link.cause),
            (LINK_PHASE_STOPPING, LINK_MODE_STATION, LINK_CAUSE_REQUESTED)
        );
        assert_eq!(link.interface_epoch, epoch.wrapping_add(1));
        rig.run(1000);
        assert_eq!(rig.phase(), LINK_PHASE_STOPPING);
        assert_eq!(rig.calls.len(), 2, "no retry");
        rig.up = false;
        rig.poll();
        let link = rig.st.link();
        assert_eq!(
            (link.phase, link.cause),
            (LINK_PHASE_LOST, LINK_CAUSE_REQUESTED)
        );
        assert_eq!(link.interface_epoch, epoch.wrapping_add(2));
        assert_eq!(rig.st.counters().link_lost, 1);
        rig.run(30000);
        assert_eq!(rig.calls.len(), 2);
    }

    #[test]
    fn repeated_leave_and_shutdown() {
        let mut rig = Rig::new();
        rig.up_and_drop();
        for _ in 0..3 {
            let epoch = rig.st.link().interface_epoch;
            assert_eq!(rig.leave(), RadioAction::Leave);
            assert_eq!(rig.phase(), LINK_PHASE_LOST);
            assert_eq!(rig.st.link().interface_epoch, epoch.wrapping_add(1));
        }
        for _ in 0..3 {
            assert_eq!(rig.shutdown(), RadioAction::Leave);
            assert_eq!(rig.phase(), LINK_PHASE_DOWN);
        }
        rig.run(30000);
        assert_eq!(rig.joins_at().len(), 0);
        // A join after them works as usual.
        rig.answer = true;
        rig.join();
        rig.run(1);
        assert_eq!(rig.phase(), LINK_PHASE_UP);
    }

    #[test]
    fn address_loss_has_its_own_cause() {
        let mut rig = Rig::new();
        rig.answer = true;
        rig.join();
        rig.run(1);
        let epoch = rig.st.link().interface_epoch;
        rig.up = false;
        rig.status = 2;
        rig.poll();
        let link = rig.st.link();
        assert_eq!(
            (link.phase, link.cause),
            (LINK_PHASE_LOST, LINK_CAUSE_ADDRESS_LOST)
        );
        assert_eq!(link.interface_epoch, epoch.wrapping_add(1));
    }

    #[test]
    fn join_while_joining_keeps_the_join_time_start() {
        let mut rig = Rig::new();
        rig.join();
        rig.now += 1000;
        rig.join();
        rig.now += 500;
        rig.up = true;
        rig.poll();
        assert_eq!(rig.st.counters().join_ms, 1500);
    }

    #[test]
    fn fill_writes_only_the_owned_fields() {
        let mut rig = Rig::new();
        rig.answer = true;
        rig.join();
        rig.run(1);
        let mut snapshot = LinkSnapshot {
            interface_epoch: 0,
            sequence: 0,
            valid: 32,
            address: [192, 0, 2, 7],
            netmask: [255; 4],
            gateway: [0; 4],
            dns: [0; 4],
            ssid: [0; 32],
            mac: [1; 6],
            bssid: [0; 6],
            rssi: -61,
            ssid_length: 0,
            channel: 6,
            mode: 0,
            phase: 0,
            cause: 9,
            dhcp: 2,
            power_save: 0,
            reserved: [0; 3],
        };
        let expected = LinkSnapshot {
            interface_epoch: 101,
            sequence: 2,
            mode: LINK_MODE_STATION,
            phase: LINK_PHASE_UP,
            cause: LINK_CAUSE_NONE,
            ..snapshot
        };
        rig.st.fill(&mut snapshot);
        assert_eq!(snapshot, expected);
    }

    // K08: a radio that stopped answering fails the link, and the usual
    // retries bring it back.
    #[test]
    fn lost_radio_is_retried_after_the_pause() {
        let mut rig = Rig::new();
        rig.answer = true;
        rig.join();
        rig.run(2);
        assert_eq!(rig.phase(), LINK_PHASE_UP);
        let epoch = rig.st.link().interface_epoch;
        rig.up = false;
        rig.answer = false;
        rig.calls.clear();
        assert_eq!(rig.input(Input::RadioLost), RadioAction::None);
        assert_eq!(rig.phase(), LINK_PHASE_FAILED);
        assert_eq!(rig.st.failure(), Some(Failure::Radio));
        assert_eq!(rig.st.link().cause, LINK_CAUSE_DRIVER);
        assert_eq!(rig.st.link().interface_epoch, epoch + 1);
        let t0 = rig.now;
        rig.run(499);
        assert!(rig.calls.is_empty());
        rig.run(2);
        assert_eq!(rig.joins_at(), [t0 + 5000]);
    }

    #[test]
    fn lost_radio_is_not_retried_after_a_leave_or_in_a_single_attempt() {
        let mut once = Rig::new();
        once.join_with(30000, true);
        let mut left = Rig::new();
        left.up_and_drop();
        left.leave();
        for (rig, phase) in [(&mut once, LINK_PHASE_FAILED), (&mut left, LINK_PHASE_LOST)] {
            rig.input(Input::RadioLost);
            assert_eq!(rig.phase(), phase);
            rig.calls.clear();
            rig.run(2000);
            assert!(rig.calls.is_empty());
        }
        let mut off = Rig::new();
        let before = off.st.link();
        off.input(Input::RadioLost);
        assert_eq!(off.st.link(), before);
    }

    #[test]
    fn join_refused_by_a_silent_radio_is_retried() {
        for (once, retried) in [(false, true), (true, false)] {
            let mut st = Station::new(0, 1, 1);
            let request = JoinRequest {
                timeout_ms: 1000,
                once,
                reads_up: false,
            };
            assert_eq!(st.step(0, Input::Join(request)), RadioAction::Join);
            let silent = Input::Observe(Observation {
                reading: Reading::Idle,
                refused: Refused::Silent,
            });
            let _ = st.step(0, silent);
            assert_eq!(st.link().phase, LINK_PHASE_FAILED);
            assert_eq!(st.failure(), Some(Failure::Radio));
            let idle = Input::Observe(Observation {
                reading: Reading::Idle,
                refused: Refused::None,
            });
            let expected = if retried {
                RadioAction::Rejoin
            } else {
                RadioAction::None
            };
            assert_eq!(st.step(5000, idle), expected);
        }
    }

    #[test]
    fn epoch_and_sequence_wrap() {
        let mut st = Station::new(0, u32::MAX, u32::MAX);
        let request = JoinRequest {
            timeout_ms: 100,
            once: false,
            reads_up: false,
        };
        assert_eq!(st.step(0, Input::Join(request)), RadioAction::Join);
        assert_eq!(st.link().interface_epoch, 0);
        assert_eq!(st.link().sequence, 0);
    }

    fn requests() -> Vec<Input> {
        let mut inputs = Vec::new();
        for once in [false, true] {
            for reads_up in [false, true] {
                inputs.push(Input::Join(JoinRequest {
                    timeout_ms: 1000,
                    once,
                    reads_up,
                }));
            }
        }
        inputs.push(Input::Leave);
        inputs.push(Input::Shutdown);
        inputs.push(Input::Off);
        inputs.push(Input::Fail(None));
        inputs.push(Input::Fail(Some(Failure::Radio)));
        inputs.push(Input::RadioLost);
        for reading in [
            Reading::Idle,
            Reading::Joining,
            Reading::NoAddress,
            Reading::Up,
            Reading::Failed,
            Reading::NotFound,
            Reading::Rejected,
        ] {
            for refused in [Refused::None, Refused::Join, Refused::Leave, Refused::Silent] {
                inputs.push(Input::Observe(Observation { reading, refused }));
            }
        }
        inputs
    }

    /// Rigs in every state, with the paths that lead there.
    fn every_state() -> Vec<Rig> {
        let mut rigs = Vec::new();
        rigs.push(Rig::new());
        for once in [false, true] {
            let mut rig = Rig::new();
            rig.join_with(1000, once);
            rigs.push(rig);
            let mut rig = Rig::new();
            rig.join_with(1000, once);
            rig.run(101);
            rigs.push(rig);
        }
        let mut rig = Rig::new();
        rig.answer = true;
        rig.join();
        rig.run(1);
        rigs.push(rig);
        let mut rig = Rig::new();
        rig.answer = true;
        rig.stale = true;
        rig.join();
        rig.run(1);
        rig.leave();
        rigs.push(rig);
        let mut rig = Rig::new();
        rig.up_and_drop();
        rigs.push(rig);
        let mut rig = Rig::new();
        rig.up_and_drop();
        rig.run(500);
        rigs.push(rig);
        let mut rig = Rig::new();
        rig.up_and_drop();
        rig.leave();
        rigs.push(rig);
        rigs
    }

    #[test]
    fn every_input_in_every_state() {
        let mut phases = Vec::new();
        for rig in every_state() {
            phases.push(rig.phase());
        }
        for phase in [
            LINK_PHASE_DOWN,
            LINK_PHASE_STARTING,
            LINK_PHASE_UP,
            LINK_PHASE_STOPPING,
            LINK_PHASE_LOST,
            LINK_PHASE_FAILED,
        ] {
            assert!(phases.contains(&phase), "{phase}");
        }
        for (n, input) in requests().into_iter().enumerate() {
            for (k, base) in every_state().into_iter().enumerate() {
                // Every time, also one far from the last.
                for delta in [0, 10, 70000, 1 << 31] {
                    let mut st = base.st.clone();
                    let before = st.link();
                    let now = base.now.wrapping_add(delta);
                    let action = st.step(now, input);
                    let after = st.link();
                    let lost = matches!(before.phase, LINK_PHASE_UP | LINK_PHASE_STOPPING)
                        && !matches!(after.phase, LINK_PHASE_UP | LINK_PHASE_STOPPING);
                    let advanced = action != RadioAction::None || lost;
                    assert_eq!(
                        after.interface_epoch,
                        before.interface_epoch.wrapping_add(u32::from(advanced)),
                        "{n} {k}"
                    );
                    let changed = (after.interface_epoch, after.mode, after.phase, after.cause)
                        != (
                            before.interface_epoch,
                            before.mode,
                            before.phase,
                            before.cause,
                        );
                    assert_eq!(
                        after.sequence,
                        before.sequence.wrapping_add(u32::from(changed)),
                        "{n} {k}"
                    );
                    assert_eq!(
                        after.mode == LINK_MODE_OFF,
                        after.phase == LINK_PHASE_DOWN,
                        "{n} {k}"
                    );
                    let allowed: &[(LinkPhase, RadioAction)] = match input {
                        Input::Join(_) => &[(LINK_PHASE_STARTING, RadioAction::Join)],
                        Input::Shutdown => &[(LINK_PHASE_DOWN, RadioAction::Leave)],
                        Input::Off => &[(LINK_PHASE_DOWN, RadioAction::None)],
                        Input::Fail(_) => &[(LINK_PHASE_FAILED, RadioAction::None)],
                        Input::RadioLost => match before.phase {
                            LINK_PHASE_DOWN => &[(LINK_PHASE_DOWN, RadioAction::None)],
                            LINK_PHASE_UP => &[(LINK_PHASE_FAILED, RadioAction::None)],
                            LINK_PHASE_STOPPING => &[(LINK_PHASE_LOST, RadioAction::None)],
                            // Kept when system code left the link.
                            _ => &[
                                (before.phase, RadioAction::None),
                                (LINK_PHASE_FAILED, RadioAction::None),
                            ],
                        },
                        Input::Leave => match before.phase {
                            LINK_PHASE_UP | LINK_PHASE_STOPPING => {
                                &[(LINK_PHASE_STOPPING, RadioAction::Leave)]
                            }
                            phase => &[(phase, RadioAction::Leave)][..],
                        },
                        Input::Observe(_) => match before.phase {
                            LINK_PHASE_DOWN => &[(LINK_PHASE_DOWN, RadioAction::None)],
                            LINK_PHASE_STARTING => &[
                                (LINK_PHASE_STARTING, RadioAction::None),
                                (LINK_PHASE_UP, RadioAction::None),
                                (LINK_PHASE_FAILED, RadioAction::None),
                                (LINK_PHASE_FAILED, RadioAction::Leave),
                            ],
                            LINK_PHASE_UP => &[
                                (LINK_PHASE_UP, RadioAction::None),
                                (LINK_PHASE_LOST, RadioAction::None),
                            ],
                            LINK_PHASE_STOPPING => &[
                                (LINK_PHASE_STOPPING, RadioAction::None),
                                (LINK_PHASE_LOST, RadioAction::None),
                            ],
                            _ => &[
                                (before.phase, RadioAction::None),
                                (LINK_PHASE_UP, RadioAction::None),
                                (LINK_PHASE_STARTING, RadioAction::Rejoin),
                            ],
                        },
                    };
                    assert!(
                        allowed.contains(&(after.phase, action)),
                        "{n} {k} {before:?} {input:?} -> {after:?} {action:?}"
                    );
                }
            }
        }
    }
}

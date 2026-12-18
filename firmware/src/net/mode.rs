// SPDX-License-Identifier: Apache-2.0
//! The exclusive radio mode transition: station, hotspot or off, one at a
//! time. Plan row N51. See "Exclusive mode transition" and "Radio control" in
//! `docs/network-design.md`.
//!
//! The machine is pure, like `station.rs`. The caller passes one call per
//! step with the current time and a [`Probe`], runs the [`Action`] it gets
//! back and reports the result as an [`Event`]. It never sees an SSID, a key
//! or an address. The adapters it directs are `firmware/net/ap.c` (N49, the
//! access point and, through the driver's TCP/IP hooks, the N50 DHCP server),
//! `firmware/net/station.c` and `ipconfig.c` (N22, N48), the resolver (N23),
//! the scan service (N26) and the transfer interrupt (N42).
//!
//! # Sequence
//!
//! A request that passes its checks becomes one switch. Nothing is touched
//! before the checks pass, and an early abort leaves the old mode as it was.
//!
//! 1. **Checks, at the request.** The target is validated and its resources
//!    are reserved (`Request::checked`, `Request::reserved`: for a hotspot,
//!    `zn_ap_check`, the DHCP server's UDP PCB and the endpoints it needs).
//!    The claim must authorize it (N47). A change that interrupts traffic
//!    (`Probe::traffic`) needs a grant with takeover, else the request gives
//!    `Claim(Busy)`. A Settings trial or an active write gives `Busy`. Only
//!    one switch runs at a time.
//! 2. **Pause.** From acceptance new operations are refused
//!    ([`Mode::admitting`] is false) and, when the station is left,
//!    automatic retries are suppressed ([`Mode::retries_suppressed`]). A scan
//!    that runs or drains is reset ([`Action::ResetScan`]) and the switch
//!    waits for [`Event::ScanIdle`] up to [`SCAN_DRAIN_MS`]. If the scan does
//!    not drain, an ordinary request aborts with [`Abort::ScanStalled`] and
//!    nothing has changed: the old mode resumes. A release, owner stop or VM
//!    reset has already removed the claim, so it does not abort: at the
//!    deadline it goes on with the teardown, which has its own deadlines and
//!    reboot. A scan is never started over a drain.
//! 3. **Commit.** The claim is checked again, with the Settings and write
//!    state ([`Claims::commit`]). A grant released meanwhile, a new trial or
//!    a write abort the switch, still untouched. Only after this point is the
//!    switch disruptive, and the claim records that it changed the
//!    configuration.
//! 4. **Retire** ([`Action::Retire`]): stop admission, end each affected
//!    request with one link-change result (N42 `interrupt`, exactly once per
//!    switch), retire memberships, listeners, accepted sockets, the portal and
//!    advertisements, and cancel SNTP, DNS and UDP work. Nothing migrates to
//!    another LAN. The snapshot is STOPPING with the old mode and cause
//!    MODE_SWITCH.
//! 5. **Stop** ([`Action::StopStation`] or [`Action::StopAp`]): leave the
//!    association, or stop DHCP and the access point and wipe the key. After a
//!    station leave the retry machine has `left` set, so nothing retries.
//! 6. **Clear** ([`Action::Clear`]): release leases, clear the address,
//!    default route and DNS servers, and flush the resolver for the new
//!    interface epoch. The epoch advances here, once per clear, so a late
//!    lookup answer of the old network is stale. [`Event::Cleared`] must show
//!    both interface bits down and nothing left over. A leftover interface
//!    is stopped once more; if it is still there, or if any stop fails or
//!    exceeds [`TEARDOWN_MS`], the switch ends with [`Outcome::Reboot`], the
//!    controlled recovery. The driver never has both interface bits raised:
//!    no start is issued before a clear showed both down, and a start that
//!    reports both up is a setup failure.
//! 7. **Start**: [`Action::StartStation`] applies power and addressing and
//!    joins once (`JoinRequest::once`), so a failure is reported and not
//!    retried. It is ready only on [`Event::StationUp`] for the epoch of the
//!    action, which the caller sends when the link reads up with a fresh
//!    address (a stale GOT_IP does not count). [`Action::StartAp`] configures
//!    SSID, security and channel before activation. It is ready only on
//!    [`Event::ApUp`] with the access point as the only interface, the
//!    negotiated security equal to the request (a protected request never
//!    comes up open), and the DHCP server serving and bound to the access
//!    point only. A bind failure of the server, or any other report, is a
//!    setup failure.
//! 8. **Unwind.** A setup failure stops what the start raised, clears again
//!    (a new epoch) and ends at a safe mode. It never falls back to an open
//!    hotspot. If the old mode was the station and a saved selection exists
//!    (`Probe::saved`), the switch rolls back to the station with one
//!    single-attempt join; every other case ends offline. A failed rollback
//!    ends offline. The report says [`Outcome::Failed`] with the cause.
//!
//! # Release, reset and forced stop
//!
//! [`Mode::release`] (the owner), [`Mode::owner_stopped`] (the process
//! manager, no guest approval) and [`Mode::reset`] (new VM) release the claim.
//! A claim that never committed a change releases without a reconnect. One
//! that did switches to the station if a saved selection exists, else off,
//! with the same sequence. [`Mode::force_stop`] is the system priority path
//! for shutdown, Sleep, USB handoff and recovery: it needs no claim, takes
//! effect in any step and ends offline. Events of an action that was replaced
//! are ignored: an event counts only in the step that waits for it, and a
//! start event only for the epoch of its action.
//!
//! # Interface epoch and sequence
//!
//! This module owns the epoch and sequence of [`Link`] across modes and
//! publishes `mode`, `phase` and `cause` while it switches. While STOPPING the
//! epoch may already be the new one with the old mode, as `abi.rs` allows.
//! Between switches the station machine owns them: call [`Mode::sync`] with
//! its link after each of its steps, and build the next [`Station`] from
//! [`Mode::link`] (`Station::new(now, epoch, sequence)`) at
//! [`Action::StartStation`]. The hotspot adapter fills the readings and
//! `dhcp` (`LINK_DHCP_SERVER`).
//!
//! # Caller duties
//!
//! Core 0 owns the value, or the caller serializes every call. Carry out an
//! action completely before the next call. [`Action::None`] means wait for an
//! event or a [`Mode::tick`]. While [`Mode::retries_suppressed`] the caller
//! does not step the station with observations. A finished switch leaves its
//! [`Report`] to [`Mode::take_report`].
//!
//! # Hardware evidence still open
//!
//! Host tests prove this machine and its use of the other modules, not the
//! radio. H02 must still measure on the retail badge: the teardown and start
//! deadlines below (all are placeholders for the measured values), a clean
//! interface bit and netif state after each stop, the firmware's association
//! limit, negotiated protected and open mode on real clients, DHCP renewal
//! across a switch, channels the country rejects, the retire of a live
//! transfer by a deliberate takeover, the reboot path after a failed cleanup,
//! and a scan drain that delays a switch.

use super::abi::{
    LINK_CAUSE_DRIVER, LINK_CAUSE_MODE_SWITCH, LINK_CAUSE_REQUESTED, LINK_CAUSE_SHUTDOWN,
    LINK_CAUSE_TIMEOUT, LINK_MODE_HOTSPOT, LINK_MODE_OFF, LINK_MODE_STATION, LINK_PHASE_DOWN,
    LINK_PHASE_STARTING, LINK_PHASE_STOPPING, LINK_PHASE_UP, LinkCause, LinkMode, LinkPhase,
    LinkSnapshot,
};
use super::claim::{ClaimError, Claims, Released};
use super::handles::Owner;
use super::scan;
use super::station::{JOIN_TIMEOUT_MS, Link};

/// Longest wait for a reset scan to drain before the switch gives up.
pub const SCAN_DRAIN_MS: u32 = scan::TIMEOUT_MS;
/// Longest time for retire, stop and clear together with their waits, per
/// action. Exceeded: controlled reboot. Placeholder until H02.
pub const TEARDOWN_MS: u32 = 10_000;
/// Longest wait for an access point start. Placeholder until H02.
pub const AP_START_MS: u32 = 10_000;
/// Longest wait for a station join in a switch, as V1.
pub const STATION_START_MS: u32 = JOIN_TIMEOUT_MS;

/// What the radio becomes.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Target {
    Off,
    Station,
    /// `protected` is true when a password was supplied. An open request
    /// omitted it. Never changes on its own.
    Hotspot {
        protected: bool,
    },
}

impl Target {
    fn mode(self) -> LinkMode {
        match self {
            Target::Off => LINK_MODE_OFF,
            Target::Station => LINK_MODE_STATION,
            Target::Hotspot { .. } => LINK_MODE_HOTSPOT,
        }
    }
}

/// An app's request, from the binding. The grant comes from the claim table.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Request {
    pub target: Target,
    pub grant: super::claim::Grant,
    /// The target configuration passed its checks without touching the radio.
    pub checked: bool,
    /// Its resources are reserved: DHCP socket, endpoints, PCBs.
    pub reserved: bool,
}

/// What the caller reads right before a call.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Probe {
    /// Ordinary traffic would be interrupted: live transfers, listeners or
    /// accepted sockets.
    pub traffic: bool,
    /// A Settings trial runs.
    pub trial: bool,
    /// A profile or settings write is active.
    pub writing: bool,
    /// A scan runs or drains (`Scan::running`, `zn_scan_active`).
    pub scan_busy: bool,
    /// A usable saved selection exists, for a release or a rollback.
    pub saved: bool,
}

/// Why a request was refused. Nothing changed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Refused {
    /// The claim refused: busy, no takeover, stale or not the holder.
    Claim(ClaimError),
    /// A switch is already running.
    Switching,
    /// A Settings trial or an active write must finish or cancel first.
    Busy,
    /// The configuration did not pass its checks.
    Invalid,
    /// The target's resources are not reserved.
    NoSpace,
}

/// Why a switch ended before it touched anything.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Abort {
    /// A scan did not drain in time.
    ScanStalled,
    /// The claim no longer authorizes the change.
    Authority(ClaimError),
    /// A Settings trial or write began meanwhile.
    Busy,
}

/// How a switch ended.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Outcome {
    /// The target is up (or off, for an off target).
    Ready,
    /// Nothing changed. The old mode resumes.
    Aborted(Abort),
    /// Setup failed and was unwound. [`Report::mode`] is where it settled.
    Failed(LinkCause),
    /// System priority stopped the radio.
    Stopped,
    /// Cleanup failed: the caller reboots through the recovery path.
    Reboot,
}

/// The result of a finished switch.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Report {
    pub grant: Option<super::claim::Grant>,
    pub outcome: Outcome,
    /// The mode now, or the old one after an abort.
    pub mode: LinkMode,
}

/// The interface bits the driver shows. The driver must never show both.
#[derive(Copy, Clone, Debug, Default, Eq, PartialEq)]
pub struct Interfaces {
    pub station: bool,
    pub ap: bool,
}

/// What a clear found. Everything must be false.
#[derive(Copy, Clone, Debug, Default, Eq, PartialEq)]
pub struct Torn {
    pub interfaces: Interfaces,
    /// An address is still set.
    pub address: bool,
    /// A default route is still set.
    pub route: bool,
    /// A DNS server or cached answer is still set.
    pub dns: bool,
}

impl Torn {
    fn clean(&self) -> bool {
        *self == Torn::default()
    }
}

/// What the access point start found.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct ApReport {
    pub interfaces: Interfaces,
    /// The security that came up.
    pub protected: bool,
    /// `dhcp_server_status()`: 0 when serving.
    pub dhcp_status: i32,
    /// The DHCP server is bound to the access point netif only.
    pub dhcp_ap_only: bool,
}

/// The driver work a call asks for. At most one per call.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Action {
    /// Wait for an event or a tick.
    None,
    /// `Scan::reset` and carry out its effects, then send
    /// [`Event::ScanIdle`] once the table is idle.
    ResetScan,
    /// Retire services and end affected requests. Answer [`Event::Retired`].
    Retire,
    /// Leave the association. Answer [`Event::Stopped`] when the link reads
    /// down.
    StopStation,
    /// Stop DHCP and the access point, wipe the key. Answer
    /// [`Event::Stopped`].
    StopAp,
    /// Clear leases, address, route and DNS and flush the resolver for
    /// `epoch`. Answer [`Event::Cleared`].
    Clear { epoch: u32 },
    /// Power, addressing and a single-attempt join under `epoch`. Answer
    /// [`Event::StationUp`] or [`Event::StationFailed`].
    StartStation { epoch: u32 },
    /// Configure, activate, serve. Answer [`Event::ApUp`] or
    /// [`Event::ApFailed`].
    StartAp { epoch: u32, protected: bool },
    /// Cleanup failed. Reboot through the recovery path.
    Reboot,
}

/// The result of an action, or something that happened.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Event {
    /// The scan table is idle.
    ScanIdle,
    Retired,
    /// A stop finished: `true` if the driver shows the interface down.
    Stopped(bool),
    Cleared(Torn),
    /// The station reads up with a fresh address, for the action's epoch.
    StationUp {
        epoch: u32,
        interfaces: Interfaces,
    },
    /// The join ended without a link, with its cause.
    StationFailed {
        epoch: u32,
        cause: LinkCause,
    },
    ApUp {
        epoch: u32,
        report: ApReport,
    },
    ApFailed {
        epoch: u32,
        cause: LinkCause,
    },
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Kind {
    Request(super::claim::Grant),
    Release(super::claim::Grant),
    Forced,
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Step {
    Pause,
    Retire,
    Stop,
    Clear,
    Start,
    Reboot,
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Live {
    None,
    Station,
    Ap,
}

#[derive(Copy, Clone, Debug)]
struct Switch {
    kind: Kind,
    from: LinkMode,
    goal: Target,
    step: Step,
    deadline: u32,
    live: Live,
    /// The mode being left, for the STOPPING snapshot.
    leaving: LinkMode,
    retired: bool,
    cleared: bool,
    /// A leftover interface was already stopped once after a clear.
    swept: bool,
    /// The station stop was issued; the old station can no longer retry.
    stop_issued: bool,
    /// The goal is the rollback of a failed setup.
    rolling: bool,
    saved: bool,
    failure: Option<LinkCause>,
    cause: LinkCause,
}

#[derive(Copy, Clone, Debug)]
struct Steady {
    mode: LinkMode,
    phase: LinkPhase,
    cause: LinkCause,
}

/// The mode machine. See the module comment.
pub struct Mode {
    steady: Steady,
    epoch: u32,
    sequence: u32,
    /// The tuple last published, to count a change.
    last: (u32, LinkMode, LinkPhase, LinkCause),
    sw: Option<Switch>,
    report: Option<Report>,
}

fn reached(now: u32, deadline: u32) -> bool {
    (now.wrapping_sub(deadline) as i32) >= 0
}

fn later(a: u32, b: u32) -> u32 {
    if (b.wrapping_sub(a) as i32) > 0 { b } else { a }
}

impl Mode {
    /// An off radio. `epoch` and `sequence` continue the published values.
    pub const fn new(epoch: u32, sequence: u32) -> Self {
        Self {
            steady: Steady {
                mode: LINK_MODE_OFF,
                phase: LINK_PHASE_DOWN,
                cause: 0,
            },
            epoch,
            sequence,
            last: (epoch, LINK_MODE_OFF, LINK_PHASE_DOWN, 0),
            sw: None,
            report: None,
        }
    }

    /// The owned link fields.
    pub fn link(&self) -> Link {
        let (mode, phase, cause) = match &self.sw {
            None => (self.steady.mode, self.steady.phase, self.steady.cause),
            Some(sw) => match sw.step {
                Step::Pause => (self.steady.mode, self.steady.phase, self.steady.cause),
                Step::Retire | Step::Stop | Step::Clear | Step::Reboot => {
                    (sw.leaving, LINK_PHASE_STOPPING, sw.cause)
                }
                Step::Start => (sw.goal.mode(), LINK_PHASE_STARTING, LINK_CAUSE_REQUESTED),
            },
        };
        Link {
            interface_epoch: self.epoch,
            sequence: self.sequence,
            mode,
            phase,
            cause,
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

    /// Take the link the station machine published. Call after each of its
    /// steps while the station is the mode, and while it is being left.
    pub fn sync(&mut self, link: Link) {
        match &self.sw {
            None => {
                self.epoch = link.interface_epoch;
                self.sequence = link.sequence;
                self.steady = Steady {
                    mode: link.mode,
                    phase: link.phase,
                    cause: link.cause,
                };
                self.last = (link.interface_epoch, link.mode, link.phase, link.cause);
            }
            Some(sw)
                if sw.step == Step::Stop || sw.step == Step::Retire || sw.step == Step::Pause =>
            {
                self.epoch = later(self.epoch, link.interface_epoch);
                self.sequence = later(self.sequence, link.sequence);
                self.publish();
            }
            Some(_) => {}
        }
    }

    /// New operations may start. False from acceptance of a switch until it
    /// ends, and SNTP stays suspended meanwhile.
    pub fn admitting(&self) -> bool {
        self.sw.is_none()
    }

    /// The old station must not retry: do not step it with observations.
    /// True from acceptance until the station stop was issued.
    pub fn retries_suppressed(&self) -> bool {
        matches!(&self.sw, Some(sw) if sw.from == LINK_MODE_STATION && !sw.stop_issued)
    }

    /// The mode now, or the mode being left while a switch runs.
    pub fn mode(&self) -> LinkMode {
        self.link().mode
    }

    /// The result of the switch that ended last, once.
    pub fn take_report(&mut self) -> Option<Report> {
        self.report.take()
    }

    fn publish(&mut self) {
        let l = self.link();
        let now = (l.interface_epoch, l.mode, l.phase, l.cause);
        if now != self.last {
            self.sequence = self.sequence.wrapping_add(1);
            self.last = now;
        }
    }

    fn new_switch(&self, kind: Kind, goal: Target, saved: bool) -> Switch {
        let from = self.steady.mode;
        Switch {
            kind,
            from,
            goal,
            step: Step::Pause,
            deadline: 0,
            live: match from {
                LINK_MODE_STATION => Live::Station,
                LINK_MODE_HOTSPOT => Live::Ap,
                _ => Live::None,
            },
            leaving: from,
            retired: false,
            cleared: false,
            swept: false,
            stop_issued: false,
            rolling: false,
            saved,
            failure: None,
            cause: LINK_CAUSE_MODE_SWITCH,
        }
    }

    /// Ask for a switch. `Ok` carries the first action. Nothing changes on
    /// `Err`.
    pub fn request(
        &mut self,
        now: u32,
        probe: &Probe,
        claims: &mut Claims,
        req: Request,
    ) -> Result<Action, Refused> {
        if self.sw.is_some() {
            return Err(Refused::Switching);
        }
        if !req.checked {
            return Err(Refused::Invalid);
        }
        if !req.reserved {
            return Err(Refused::NoSpace);
        }
        claims
            .authorize(req.grant, probe.traffic)
            .map_err(Refused::Claim)?;
        if probe.trial || probe.writing {
            return Err(Refused::Busy);
        }
        if req.target == Target::Off && self.steady.mode == LINK_MODE_OFF && !probe.scan_busy {
            // Already off, nothing to disturb. The claim still records it.
            let _ = claims.commit(req.grant, false);
            self.report = Some(Report {
                grant: Some(req.grant),
                outcome: Outcome::Ready,
                mode: LINK_MODE_OFF,
            });
            return Ok(Action::None);
        }
        let sw = self.new_switch(Kind::Request(req.grant), req.target, probe.saved);
        self.sw = Some(sw);
        let action = self.begin(now, probe, claims);
        self.publish();
        Ok(action)
    }

    /// Pause for a scan, or commit and start the disruption.
    fn begin(&mut self, now: u32, probe: &Probe, claims: &mut Claims) -> Action {
        let Some(sw) = self.sw.as_mut() else {
            return Action::None;
        };
        if probe.scan_busy {
            sw.step = Step::Pause;
            sw.deadline = now.wrapping_add(SCAN_DRAIN_MS);
            return Action::ResetScan;
        }
        self.commit(now, probe, claims)
    }

    fn commit(&mut self, now: u32, probe: &Probe, claims: &mut Claims) -> Action {
        let Some(sw) = self.sw else {
            return Action::None;
        };
        if let Kind::Request(grant) = sw.kind {
            if probe.trial || probe.writing {
                return self.abort(Abort::Busy);
            }
            if let Err(e) = claims.commit(grant, probe.traffic) {
                return self.abort(Abort::Authority(e));
            }
        }
        self.advance(now)
    }

    fn abort(&mut self, why: Abort) -> Action {
        let Some(sw) = self.sw.take() else {
            return Action::None;
        };
        self.report = Some(Report {
            grant: match sw.kind {
                Kind::Request(g) | Kind::Release(g) => Some(g),
                Kind::Forced => None,
            },
            outcome: Outcome::Aborted(why),
            mode: self.steady.mode,
        });
        self.publish();
        Action::None
    }

    /// The next action of a disrupting switch.
    fn advance(&mut self, now: u32) -> Action {
        let Some(sw) = self.sw.as_mut() else {
            return Action::None;
        };
        if !sw.retired {
            sw.step = Step::Retire;
            sw.deadline = now.wrapping_add(TEARDOWN_MS);
            return Action::Retire;
        }
        if sw.live != Live::None {
            sw.step = Step::Stop;
            sw.deadline = now.wrapping_add(TEARDOWN_MS);
            sw.leaving = match sw.live {
                Live::Station => LINK_MODE_STATION,
                _ => LINK_MODE_HOTSPOT,
            };
            return if sw.live == Live::Station {
                sw.stop_issued = true;
                Action::StopStation
            } else {
                Action::StopAp
            };
        }
        if !sw.cleared {
            sw.step = Step::Clear;
            sw.deadline = now.wrapping_add(TEARDOWN_MS);
            self.epoch = self.epoch.wrapping_add(1);
            return Action::Clear { epoch: self.epoch };
        }
        let epoch = self.epoch;
        match sw.goal {
            Target::Off => {
                self.finish(Steady {
                    mode: LINK_MODE_OFF,
                    phase: LINK_PHASE_DOWN,
                    cause: LINK_CAUSE_REQUESTED,
                });
                Action::None
            }
            Target::Station => {
                sw.step = Step::Start;
                sw.live = Live::Station;
                sw.stop_issued = true;
                sw.deadline = now.wrapping_add(STATION_START_MS);
                Action::StartStation { epoch }
            }
            Target::Hotspot { protected } => {
                sw.step = Step::Start;
                sw.live = Live::Ap;
                sw.deadline = now.wrapping_add(AP_START_MS);
                Action::StartAp { epoch, protected }
            }
        }
    }

    fn finish(&mut self, mut steady: Steady) {
        let Some(sw) = self.sw.take() else { return };
        let grant = match sw.kind {
            Kind::Request(g) | Kind::Release(g) => Some(g),
            Kind::Forced => None,
        };
        let outcome = match (sw.kind, sw.failure) {
            (Kind::Forced, _) => Outcome::Stopped,
            (_, Some(c)) => Outcome::Failed(c),
            _ => Outcome::Ready,
        };
        if let (Some(c), true) = (sw.failure, steady.mode == LINK_MODE_OFF) {
            steady.cause = c;
        }
        if sw.kind == Kind::Forced {
            steady.cause = sw.cause;
        }
        self.steady = steady;
        self.report = Some(Report {
            grant,
            outcome,
            mode: steady.mode,
        });
        self.publish();
    }

    fn reboot(&mut self) -> Action {
        let Some(sw) = self.sw.as_mut() else {
            return Action::None;
        };
        sw.step = Step::Reboot;
        self.report = Some(Report {
            grant: match sw.kind {
                Kind::Request(g) | Kind::Release(g) => Some(g),
                Kind::Forced => None,
            },
            outcome: Outcome::Reboot,
            mode: LINK_MODE_OFF,
        });
        self.publish();
        Action::Reboot
    }

    /// Unwind a failed start, then settle at the rollback or off.
    fn setup_failed(&mut self, now: u32, cause: LinkCause) -> Action {
        let Some(sw) = self.sw.as_mut() else {
            return Action::None;
        };
        if sw.failure.is_none() {
            sw.failure = Some(cause);
        }
        let rollback = sw.from == LINK_MODE_STATION
            && sw.saved
            && !sw.rolling
            && sw.goal != Target::Station
            && sw.kind != Kind::Forced;
        sw.rolling = true;
        sw.goal = if rollback {
            Target::Station
        } else {
            Target::Off
        };
        sw.cause = cause;
        sw.cleared = false;
        sw.swept = false;
        self.advance(now)
    }

    /// Something happened. Returns the next action.
    pub fn event(&mut self, now: u32, probe: &Probe, claims: &mut Claims, ev: Event) -> Action {
        let Some(sw) = self.sw else {
            return Action::None;
        };
        let action = match (sw.step, ev) {
            (Step::Pause, Event::ScanIdle) => self.commit(now, probe, claims),
            (Step::Retire, Event::Retired) => {
                if let Some(s) = self.sw.as_mut() {
                    s.retired = true;
                }
                self.advance(now)
            }
            (Step::Stop, Event::Stopped(ok)) => {
                if !ok {
                    self.reboot()
                } else {
                    if let Some(s) = self.sw.as_mut() {
                        s.live = Live::None;
                        s.cleared = false;
                    }
                    self.advance(now)
                }
            }
            (Step::Clear, Event::Cleared(torn)) => self.cleared(now, torn),
            (Step::Start, Event::StationUp { epoch, interfaces })
                if epoch == self.epoch && sw.live == Live::Station =>
            {
                if interfaces.ap {
                    self.setup_failed(now, LINK_CAUSE_DRIVER)
                } else {
                    self.finish(Steady {
                        mode: LINK_MODE_STATION,
                        phase: LINK_PHASE_UP,
                        cause: LINK_CAUSE_REQUESTED,
                    });
                    Action::None
                }
            }
            (Step::Start, Event::StationFailed { epoch, cause })
                if epoch == self.epoch && sw.live == Live::Station =>
            {
                self.setup_failed(now, cause)
            }
            (Step::Start, Event::ApUp { epoch, report })
                if epoch == self.epoch && sw.live == Live::Ap =>
            {
                let protected = matches!(sw.goal, Target::Hotspot { protected: true });
                let only_ap = report.interfaces
                    == Interfaces {
                        station: false,
                        ap: true,
                    };
                if only_ap
                    && report.protected == protected
                    && report.dhcp_status == 0
                    && report.dhcp_ap_only
                {
                    self.finish(Steady {
                        mode: LINK_MODE_HOTSPOT,
                        phase: LINK_PHASE_UP,
                        cause: LINK_CAUSE_REQUESTED,
                    });
                    Action::None
                } else {
                    self.setup_failed(now, LINK_CAUSE_DRIVER)
                }
            }
            (Step::Start, Event::ApFailed { epoch, cause })
                if epoch == self.epoch && sw.live == Live::Ap =>
            {
                self.setup_failed(now, cause)
            }
            // Late, replaced or unexpected: nothing changes.
            _ => Action::None,
        };
        self.publish();
        action
    }

    fn cleared(&mut self, now: u32, torn: Torn) -> Action {
        let Some(sw) = self.sw.as_mut() else {
            return Action::None;
        };
        if torn.clean() {
            sw.cleared = true;
            return self.advance(now);
        }
        // Stop what is left once; a second failure is a failed cleanup.
        if sw.swept
            || torn.interfaces
                == (Interfaces {
                    station: true,
                    ap: true,
                })
        {
            return self.reboot();
        }
        sw.swept = true;
        sw.live = if torn.interfaces.ap {
            Live::Ap
        } else if torn.interfaces.station {
            Live::Station
        } else {
            // An address, route or DNS entry without an interface.
            return self.reboot();
        };
        sw.cleared = false;
        self.advance(now)
    }

    /// A deadline passed? Call regularly while a switch runs.
    pub fn tick(&mut self, now: u32, probe: &Probe, claims: &mut Claims) -> Action {
        let _ = (probe, claims);
        let Some(sw) = self.sw else {
            return Action::None;
        };
        if sw.step == Step::Reboot || !reached(now, sw.deadline) {
            return Action::None;
        }
        let action = match sw.step {
            // An ordinary request aborts untouched. A release or a forced
            // stop already took the claim or has system priority: the link
            // is torn down anyway, the scan was reset and cannot hold it.
            Step::Pause => match sw.kind {
                Kind::Request(_) => self.abort(Abort::ScanStalled),
                Kind::Release(_) | Kind::Forced => self.advance(now),
            },
            Step::Retire | Step::Stop | Step::Clear => self.reboot(),
            Step::Start => self.setup_failed(now, LINK_CAUSE_TIMEOUT),
            Step::Reboot => Action::None,
        };
        self.publish();
        action
    }

    /// The holder releases its claim.
    pub fn release(
        &mut self,
        now: u32,
        probe: &Probe,
        claims: &mut Claims,
        caller: Owner,
    ) -> Result<Action, ClaimError> {
        let released = claims.release(caller)?;
        Ok(self.released(now, probe, claims, Some(released)))
    }

    /// An instance stopped, for any reason.
    pub fn owner_stopped(
        &mut self,
        now: u32,
        probe: &Probe,
        claims: &mut Claims,
        owner: Owner,
    ) -> Action {
        let released = claims.release_owner(owner);
        self.released(now, probe, claims, released)
    }

    /// A new VM drops the claim.
    pub fn reset(&mut self, now: u32, probe: &Probe, claims: &mut Claims) -> Action {
        let released = claims.reset();
        self.released(now, probe, claims, released)
    }

    fn released(
        &mut self,
        now: u32,
        probe: &Probe,
        claims: &mut Claims,
        released: Option<Released>,
    ) -> Action {
        let Some(rel) = released else {
            return Action::None;
        };
        let goal = if probe.saved {
            Target::Station
        } else {
            Target::Off
        };
        let action = match self.sw {
            Some(sw) => {
                let mine = matches!(sw.kind, Kind::Request(g) if g.owner == rel.grant.owner);
                if !mine {
                    Action::None
                } else if sw.step == Step::Pause && !rel.configured {
                    // Not committed and nothing changed before: nothing to
                    // restore.
                    self.abort(Abort::Authority(ClaimError::Stale))
                } else {
                    // Committed: the switch becomes the release.
                    if let Some(s) = self.sw.as_mut() {
                        s.kind = Kind::Release(rel.grant);
                        s.goal = goal;
                        s.saved = probe.saved;
                        s.rolling = true;
                    }
                    // A paused switch keeps waiting for the drain, up to its
                    // deadline; then the release runs (see `tick`).
                    if sw.step == Step::Pause {
                        Action::None
                    } else {
                        self.redirect(now)
                    }
                }
            }
            None => {
                if !rel.configured || (goal == Target::Off && self.steady.mode == LINK_MODE_OFF) {
                    self.report = Some(Report {
                        grant: Some(rel.grant),
                        outcome: Outcome::Ready,
                        mode: self.steady.mode,
                    });
                    Action::None
                } else {
                    let sw = self.new_switch(Kind::Release(rel.grant), goal, probe.saved);
                    self.sw = Some(Switch {
                        rolling: true,
                        ..sw
                    });
                    self.begin(now, probe, claims)
                }
            }
        };
        self.publish();
        action
    }

    /// System priority: shutdown, Sleep, USB handoff and recovery. Ends
    /// offline from any step, with `cause` (SHUTDOWN, REQUESTED).
    pub fn force_stop(&mut self, now: u32, probe: &Probe, cause: LinkCause) -> Action {
        let cause = if cause == LINK_CAUSE_REQUESTED {
            cause
        } else {
            LINK_CAUSE_SHUTDOWN
        };
        let action = match self.sw {
            None => {
                if self.steady.mode == LINK_MODE_OFF && !probe.scan_busy {
                    self.steady.cause = cause;
                    Action::None
                } else {
                    let mut sw = self.new_switch(Kind::Forced, Target::Off, false);
                    sw.cause = cause;
                    sw.rolling = true;
                    self.sw = Some(sw);
                    // System priority does not wait for a scan to drain.
                    self.advance(now)
                }
            }
            Some(sw) if sw.step == Step::Reboot => Action::None,
            Some(_) => {
                if let Some(s) = self.sw.as_mut() {
                    s.kind = Kind::Forced;
                    s.goal = Target::Off;
                    s.rolling = true;
                    s.cause = cause;
                    s.failure = None;
                }
                self.redirect(now)
            }
        };
        self.publish();
        action
    }

    /// Change the goal of a running switch. A step that waits is replaced; a
    /// stop in flight is left to finish.
    fn redirect(&mut self, now: u32) -> Action {
        let Some(sw) = self.sw.as_mut() else {
            return Action::None;
        };
        match sw.step {
            Step::Pause => self.advance(now),
            Step::Start => {
                sw.cleared = false;
                sw.swept = false;
                self.advance(now)
            }
            _ => Action::None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::net::abi::{LINK_CAUSE_AUTH, LINK_CAUSE_NONE, LINK_CAUSE_NOT_FOUND};
    use crate::net::scan::{Kind as ScanKind, Scan, Station as ScanStation};
    use crate::net::station::{
        self, Input, JoinRequest, Observation, RadioAction, Reading, Station,
    };

    const APP: Owner = Owner {
        vm_epoch: 1,
        slot: 0,
        generation: 1,
    };
    const OTHER: Owner = Owner {
        vm_epoch: 1,
        slot: 1,
        generation: 1,
    };
    const OPEN: Target = Target::Hotspot { protected: false };
    const KEYED: Target = Target::Hotspot { protected: true };

    #[derive(Copy, Clone, Debug, Eq, PartialEq)]
    enum ApFault {
        None,
        /// The DHCP server could not bind.
        DhcpBind,
        /// The server answers on another interface too.
        DhcpNotApOnly,
        /// The access point came up open although a key was supplied.
        OpenInstead,
        /// The access point came up secured although none was supplied.
        KeyedInstead,
        /// The report shows both interface bits.
        BothBits,
        Driver,
        /// The start never reports.
        Pending,
    }

    #[derive(Copy, Clone, Debug, Eq, PartialEq)]
    enum Join {
        Up,
        Fail(LinkCause),
        Pending,
    }

    fn name(a: Action) -> &'static str {
        match a {
            Action::None => "none",
            Action::ResetScan => "reset_scan",
            Action::Retire => "retire",
            Action::StopStation => "stop_station",
            Action::StopAp => "stop_ap",
            Action::Clear { .. } => "clear",
            Action::StartStation { .. } => "start_station",
            Action::StartAp { .. } => "start_ap",
            Action::Reboot => "reboot",
        }
    }

    /// The driver, resolver, scan table and station machine around the mode.
    struct World {
        now: u32,
        mode: Mode,
        claims: Claims,
        station: Station,
        scan: Scan,
        probe: Probe,
        sta: bool,
        ap: bool,
        address: bool,
        route: bool,
        dns: bool,
        resolver_epoch: u32,
        cached_old: bool,
        scan_stalls: bool,
        ap_fault: ApFault,
        join: Join,
        stop_fails: bool,
        leak_dns: bool,
        leak_address_always: bool,
        rebooted: bool,
        retired: u32,
        log: Vec<&'static str>,
        links: Vec<Link>,
    }

    impl World {
        fn off() -> Self {
            World {
                now: 100,
                mode: Mode::new(1, 0),
                claims: Claims::new(),
                station: Station::new(100, 1, 0),
                scan: Scan::new(),
                probe: Probe {
                    traffic: false,
                    trial: false,
                    writing: false,
                    scan_busy: false,
                    saved: true,
                },
                sta: false,
                ap: false,
                address: false,
                route: false,
                dns: false,
                resolver_epoch: 1,
                cached_old: false,
                scan_stalls: false,
                ap_fault: ApFault::None,
                join: Join::Up,
                stop_fails: false,
                leak_dns: false,
                leak_address_always: false,
                rebooted: false,
                retired: 0,
                log: Vec::new(),
                links: Vec::new(),
            }
        }

        fn on_station() -> Self {
            let mut w = Self::off();
            let a = w.station.step(
                w.now,
                Input::Join(JoinRequest {
                    timeout_ms: 30_000,
                    once: false,
                    reads_up: false,
                }),
            );
            assert_eq!(a, RadioAction::Join);
            let _ = w.station.step(
                w.now,
                Input::Observe(Observation {
                    reading: Reading::Up,
                    refused: station::Refused::None,
                }),
            );
            w.sta = true;
            w.address = true;
            w.route = true;
            w.dns = true;
            w.cached_old = true;
            w.mode.sync(w.station.link());
            assert_eq!(w.mode.link().phase, LINK_PHASE_UP);
            w.claims.claim(APP, true).unwrap();
            w.log.clear();
            w
        }

        fn on_hotspot() -> Self {
            let mut w = Self::off();
            w.claims.claim(APP, true).unwrap();
            w.switch(OPEN).unwrap();
            assert_eq!(w.mode.mode(), LINK_MODE_HOTSPOT);
            w.mode.take_report();
            w.log.clear();
            w.links.clear();
            w
        }

        fn grant(&self) -> super::super::claim::Grant {
            self.claims.holder().unwrap()
        }

        fn request(&mut self, target: Target) -> Request {
            Request {
                target,
                grant: self.grant(),
                checked: true,
                reserved: true,
            }
        }

        fn record(&mut self) {
            assert!(!(self.sta && self.ap), "both interface bits raised");
            let l = self.mode.link();
            if self
                .links
                .last()
                .map(|p| (p.interface_epoch, p.sequence, p.mode, p.phase, p.cause))
                != Some((l.interface_epoch, l.sequence, l.mode, l.phase, l.cause))
            {
                self.links.push(l);
            }
        }

        fn switch(&mut self, target: Target) -> Result<(), Refused> {
            let req = self.request(target);
            let first = self
                .mode
                .request(self.now, &self.probe, &mut self.claims, req)?;
            self.record();
            self.pump(first);
            Ok(())
        }

        fn pump(&mut self, mut action: Action) {
            let mut guard = 0;
            while action != Action::None {
                guard += 1;
                assert!(guard < 40, "no end");
                self.log.push(name(action));
                let ev = self.exec(action);
                self.record();
                let Some(ev) = ev else { break };
                action = self.mode.event(self.now, &self.probe, &mut self.claims, ev);
                self.record();
            }
        }

        fn send(&mut self, ev: Event) {
            let a = self.mode.event(self.now, &self.probe, &mut self.claims, ev);
            self.record();
            self.pump(a);
        }

        fn advance(&mut self, ms: u32) {
            self.now = self.now.wrapping_add(ms);
            let a = self.mode.tick(self.now, &self.probe, &mut self.claims);
            self.record();
            self.pump(a);
        }

        fn interfaces(&self) -> Interfaces {
            Interfaces {
                station: self.sta,
                ap: self.ap,
            }
        }

        fn exec(&mut self, action: Action) -> Option<Event> {
            match action {
                Action::None => None,
                Action::ResetScan => {
                    let st = ScanStation {
                        ap: self.ap,
                        active: self.sta,
                        status: 0,
                        epoch: self.mode.link().interface_epoch,
                    };
                    let fx = self.scan.reset(&st);
                    if fx.deactivate {
                        self.sta = false;
                    }
                    self.probe.scan_busy = self.scan_stalls;
                    (!self.scan_stalls).then_some(Event::ScanIdle)
                }
                Action::Retire => {
                    self.retired += 1;
                    Some(Event::Retired)
                }
                Action::StopStation => {
                    let _ = self.station.step(self.now, Input::Leave);
                    self.sta = false;
                    let _ = self.station.step(
                        self.now,
                        Input::Observe(Observation {
                            reading: Reading::Idle,
                            refused: station::Refused::None,
                        }),
                    );
                    self.mode.sync(self.station.link());
                    Some(Event::Stopped(!self.stop_fails))
                }
                Action::StopAp => {
                    self.ap = false;
                    Some(Event::Stopped(!self.stop_fails))
                }
                Action::Clear { epoch } => {
                    self.address = self.leak_address_always;
                    self.route = false;
                    self.dns = self.leak_dns;
                    self.resolver_epoch = epoch;
                    self.cached_old = false;
                    Some(Event::Cleared(Torn {
                        interfaces: self.interfaces(),
                        address: self.address,
                        route: self.route,
                        dns: self.dns,
                    }))
                }
                Action::StartStation { epoch } => {
                    assert!(!self.ap, "station raised beside the access point");
                    assert_eq!(epoch, self.mode.link().interface_epoch);
                    self.sta = true;
                    self.station = Station::new(self.now, epoch, self.mode.link().sequence);
                    let a = self.station.step(
                        self.now,
                        Input::Join(JoinRequest {
                            timeout_ms: STATION_START_MS,
                            once: true,
                            reads_up: false,
                        }),
                    );
                    assert_eq!(a, RadioAction::Join);
                    match self.join {
                        Join::Up => {
                            self.address = true;
                            self.route = true;
                            self.dns = true;
                            Some(Event::StationUp {
                                epoch,
                                interfaces: self.interfaces(),
                            })
                        }
                        Join::Fail(cause) => Some(Event::StationFailed { epoch, cause }),
                        Join::Pending => None,
                    }
                }
                Action::StartAp { epoch, protected } => {
                    assert!(!self.sta, "access point raised beside the station");
                    self.ap = true;
                    self.address = true;
                    let mut report = ApReport {
                        interfaces: self.interfaces(),
                        protected,
                        dhcp_status: 0,
                        dhcp_ap_only: true,
                    };
                    match self.ap_fault {
                        ApFault::None => {}
                        ApFault::DhcpBind => report.dhcp_status = -98,
                        ApFault::DhcpNotApOnly => report.dhcp_ap_only = false,
                        ApFault::OpenInstead => report.protected = false,
                        ApFault::KeyedInstead => report.protected = true,
                        ApFault::BothBits => report.interfaces.station = true,
                        ApFault::Driver => {
                            return Some(Event::ApFailed {
                                epoch,
                                cause: LINK_CAUSE_DRIVER,
                            });
                        }
                        ApFault::Pending => return None,
                    }
                    Some(Event::ApUp { epoch, report })
                }
                Action::Reboot => {
                    self.rebooted = true;
                    None
                }
            }
        }

        fn report(&mut self) -> Report {
            self.mode.take_report().expect("a report")
        }

        fn quiet(&self) {
            assert!(self.mode.admitting());
            assert!(!self.mode.retries_suppressed());
        }
    }

    // ---- both directions --------------------------------------------------

    #[test]
    fn station_to_hotspot_in_order() {
        let mut w = World::on_station();
        let old_epoch = w.mode.link().interface_epoch;
        w.switch(KEYED).unwrap();
        assert_eq!(w.log, ["retire", "stop_station", "clear", "start_ap"]);
        let r = w.report();
        assert_eq!(r.outcome, Outcome::Ready);
        assert_eq!(r.mode, LINK_MODE_HOTSPOT);
        assert_eq!(w.retired, 1, "one link-change pass per switch");
        assert!(w.ap && !w.sta);
        assert!(w.mode.link().interface_epoch != old_epoch);
        assert_eq!(w.mode.link().phase, LINK_PHASE_UP);
        assert_eq!(w.mode.link().mode, LINK_MODE_HOTSPOT);
        assert_eq!(w.resolver_epoch, w.mode.link().interface_epoch);
        w.quiet();
    }

    #[test]
    fn hotspot_to_station_waits_for_a_fresh_address() {
        let mut w = World::on_hotspot();
        w.join = Join::Pending;
        let old = w.mode.link().interface_epoch;
        w.switch(Target::Station).unwrap();
        assert_eq!(w.log, ["retire", "stop_ap", "clear", "start_station"]);
        assert_eq!(w.mode.link().phase, LINK_PHASE_STARTING);
        assert_eq!(w.mode.link().mode, LINK_MODE_STATION);
        let epoch = w.mode.link().interface_epoch;
        assert!(epoch != old);
        // The stale GOT_IP of the old network names the old epoch.
        w.send(Event::StationUp {
            epoch: old,
            interfaces: w.interfaces(),
        });
        assert_eq!(w.mode.link().phase, LINK_PHASE_STARTING);
        w.send(Event::StationUp {
            epoch,
            interfaces: Interfaces {
                station: true,
                ap: false,
            },
        });
        assert_eq!(w.report().outcome, Outcome::Ready);
        assert_eq!(w.mode.link().phase, LINK_PHASE_UP);
        assert!(!w.ap);
        w.quiet();
    }

    #[test]
    fn off_to_each_and_back_to_off() {
        for target in [Target::Station, OPEN, KEYED] {
            let mut w = World::off();
            w.claims.claim(APP, false).unwrap();
            w.switch(target).unwrap();
            assert_eq!(w.report().outcome, Outcome::Ready, "{target:?}");
            assert_eq!(w.mode.mode(), target.mode());
            // A quiet radio may be switched off without takeover.
            w.switch(Target::Off).unwrap();
            assert_eq!(w.report().mode, LINK_MODE_OFF);
        }
    }

    #[test]
    fn off_target_clears_and_stays_off() {
        let mut w = World::on_hotspot();
        w.switch(Target::Off).unwrap();
        assert_eq!(w.log, ["retire", "stop_ap", "clear"]);
        let r = w.report();
        assert_eq!((r.outcome, r.mode), (Outcome::Ready, LINK_MODE_OFF));
        assert!(!w.ap && !w.sta && !w.address);
        assert_eq!(w.mode.link().phase, LINK_PHASE_DOWN);
        // Off to off is a no-op.
        w.log.clear();
        w.switch(Target::Off).unwrap();
        assert!(w.log.is_empty());
        assert_eq!(w.report().outcome, Outcome::Ready);
    }

    #[test]
    fn snapshots_keep_the_old_mode_until_nothing_of_it_is_left() {
        let mut w = World::on_station();
        w.links.clear();
        w.record();
        w.switch(OPEN).unwrap();
        let seq: Vec<(LinkMode, LinkPhase)> = w.links.iter().map(|l| (l.mode, l.phase)).collect();
        let first_hot = seq
            .iter()
            .position(|(m, _)| *m == LINK_MODE_HOTSPOT)
            .unwrap();
        // Every snapshot before the first hotspot one is the station, up or
        // stopping, and the hotspot appears as STARTING.
        assert!(
            seq[..first_hot]
                .iter()
                .all(|(m, _)| *m == LINK_MODE_STATION)
        );
        assert_eq!(seq[first_hot], (LINK_MODE_HOTSPOT, LINK_PHASE_STARTING));
        assert_eq!(*seq.last().unwrap(), (LINK_MODE_HOTSPOT, LINK_PHASE_UP));
        assert!(seq.contains(&(LINK_MODE_STATION, LINK_PHASE_STOPPING)));
        // The sequence strictly advances and no epoch repeats an older one
        // after the clear.
        for pair in w.links.windows(2) {
            assert_eq!(
                pair[1].sequence.wrapping_sub(pair[0].sequence) as i32 > 0,
                true
            );
        }
        let clear_epoch = w.resolver_epoch;
        assert!(
            w.links
                .iter()
                .filter(|l| l.interface_epoch == clear_epoch)
                .all(|l| l.phase != LINK_PHASE_UP || l.mode == LINK_MODE_HOTSPOT)
        );
    }

    // ---- stalled scan -----------------------------------------------------

    fn running_scan(w: &mut World) {
        let st = ScanStation {
            ap: false,
            active: true,
            status: 0,
            epoch: w.mode.link().interface_epoch,
        };
        let acc = w.scan.request(ScanKind::Active, &st, false).unwrap();
        let scan::Accepted::Start { reader, .. } = acc else {
            panic!("start expected")
        };
        w.scan.started(reader, Ok(7), &st);
        w.probe.scan_busy = true;
    }

    #[test]
    fn stalled_scan_aborts_before_touching_the_link() {
        let mut w = World::on_station();
        running_scan(&mut w);
        w.scan_stalls = true;
        let epoch = w.mode.link().interface_epoch;
        w.switch(OPEN).unwrap();
        assert_eq!(w.log, ["reset_scan"]);
        // Pending: fenced, retries suppressed, no scan may start over it.
        assert!(!w.mode.admitting());
        assert!(w.mode.retries_suppressed());
        assert_eq!(w.mode.link().phase, LINK_PHASE_UP, "still the old link");
        w.advance(SCAN_DRAIN_MS - 1);
        assert!(w.mode.take_report().is_none());
        w.advance(1);
        let r = w.report();
        assert_eq!(r.outcome, Outcome::Aborted(Abort::ScanStalled));
        assert_eq!(r.mode, LINK_MODE_STATION);
        assert!(w.sta && !w.ap && w.address, "nothing was touched");
        assert_eq!(w.mode.link().interface_epoch, epoch);
        assert_eq!(w.retired, 0);
        w.quiet();
        // The claim records no change, so a release does not reconnect.
        assert!(!w.claims.release(APP).unwrap().configured);
    }

    #[test]
    fn scan_that_drains_in_time_lets_the_switch_go_on() {
        let mut w = World::on_station();
        running_scan(&mut w);
        w.scan_stalls = true;
        w.switch(OPEN).unwrap();
        w.advance(SCAN_DRAIN_MS - 1);
        w.probe.scan_busy = false;
        w.send(Event::ScanIdle);
        assert_eq!(w.report().outcome, Outcome::Ready);
        assert_eq!(
            w.log,
            ["reset_scan", "retire", "stop_station", "clear", "start_ap"]
        );
        assert!(w.scan.readers() == 0, "readers ended by the reset");
    }

    #[test]
    fn scan_activated_station_is_taken_down_and_cleared() {
        let mut w = World::off();
        w.claims.claim(APP, false).unwrap();
        w.sta = true; // the scan service brought it up
        let st = ScanStation {
            ap: false,
            active: true,
            status: 0,
            epoch: 1,
        };
        let acc = w.scan.request(
            ScanKind::Active,
            &ScanStation {
                active: false,
                ..st
            },
            false,
        );
        let scan::Accepted::Start { reader, .. } = acc.unwrap() else {
            panic!()
        };
        w.scan.started(reader, Ok(3), &st);
        w.probe.scan_busy = true;
        w.switch(OPEN).unwrap();
        assert_eq!(w.report().outcome, Outcome::Ready);
        assert!(w.ap && !w.sta);
    }

    #[test]
    fn late_event_of_a_cancelled_step_changes_nothing() {
        let mut w = World::on_station();
        running_scan(&mut w);
        w.scan_stalls = true;
        w.switch(OPEN).unwrap();
        w.advance(SCAN_DRAIN_MS);
        w.report();
        let link = w.mode.link();
        w.send(Event::ScanIdle);
        w.send(Event::Retired);
        w.send(Event::Cleared(Torn::default()));
        assert_eq!(w.mode.link(), link);
        assert!(w.log.len() == 1);
    }

    // ---- claims and checks ------------------------------------------------

    #[test]
    fn traffic_needs_takeover_and_refusal_changes_nothing() {
        let mut w = World::on_station();
        w.claims.release(APP).unwrap();
        w.claims.claim(APP, false).unwrap();
        w.probe.traffic = true;
        let link = w.mode.link();
        assert_eq!(w.switch(OPEN), Err(Refused::Claim(ClaimError::Busy)));
        assert_eq!(w.mode.link(), link);
        assert!(w.mode.admitting() && !w.mode.retries_suppressed());
        assert!(w.log.is_empty() && w.sta && w.address);
        // Quiet radio: the same claim may switch.
        w.probe.traffic = false;
        w.switch(OPEN).unwrap();
        assert_eq!(w.report().outcome, Outcome::Ready);
    }

    #[test]
    fn takeover_switches_with_traffic() {
        let mut w = World::on_station();
        w.probe.traffic = true;
        w.switch(OPEN).unwrap();
        assert_eq!(w.report().outcome, Outcome::Ready);
        assert_eq!(w.retired, 1);
    }

    #[test]
    fn refusals_leave_everything_alone() {
        let mut w = World::on_station();
        let link = w.mode.link();
        let mut bad = w.request(OPEN);
        bad.checked = false;
        let probe = w.probe;
        assert_eq!(
            w.mode.request(w.now, &probe, &mut w.claims, bad),
            Err(Refused::Invalid)
        );
        let mut bad = w.request(OPEN);
        bad.reserved = false;
        assert_eq!(
            w.mode.request(w.now, &probe, &mut w.claims, bad),
            Err(Refused::NoSpace)
        );
        w.probe.trial = true;
        assert_eq!(w.switch(OPEN), Err(Refused::Busy));
        w.probe.trial = false;
        w.probe.writing = true;
        assert_eq!(w.switch(OPEN), Err(Refused::Busy));
        w.probe.writing = false;
        // A grant that is not the live one.
        let old = w.grant();
        w.claims.release(APP).unwrap();
        let req = Request {
            grant: old,
            ..w.request_with(old, OPEN)
        };
        assert_eq!(
            w.mode.request(w.now, &probe, &mut w.claims, req),
            Err(Refused::Claim(ClaimError::Stale))
        );
        w.claims.claim(OTHER, true).unwrap();
        let req = w.request_with(old, OPEN);
        assert_eq!(
            w.mode.request(w.now, &probe, &mut w.claims, req),
            Err(Refused::Claim(ClaimError::Busy))
        );
        assert_eq!(w.mode.link(), link);
        assert!(w.log.is_empty() && w.sta);
        w.quiet();
    }

    impl World {
        fn request_with(&self, grant: super::super::claim::Grant, target: Target) -> Request {
            Request {
                target,
                grant,
                checked: true,
                reserved: true,
            }
        }
    }

    #[test]
    fn second_request_waits_for_the_first() {
        let mut w = World::on_station();
        w.ap_fault = ApFault::Pending;
        w.switch(OPEN).unwrap();
        assert_eq!(w.switch(Target::Station), Err(Refused::Switching));
        assert_eq!(w.switch(Target::Off), Err(Refused::Switching));
    }

    #[test]
    fn claim_lost_while_paused_aborts_untouched() {
        let mut w = World::on_station();
        running_scan(&mut w);
        w.scan_stalls = true;
        w.switch(OPEN).unwrap();
        // The owner stops during the pause: its pending switch dies.
        let a = w.mode.owner_stopped(w.now, &w.probe, &mut w.claims, APP);
        assert_eq!(a, Action::None);
        assert_eq!(
            w.report().outcome,
            Outcome::Aborted(Abort::Authority(ClaimError::Stale))
        );
        assert!(w.sta && w.address && w.retired == 0);
        w.quiet();
    }

    #[test]
    fn trial_or_write_starting_during_the_pause_aborts() {
        for writing in [false, true] {
            let mut w = World::on_station();
            running_scan(&mut w);
            w.scan_stalls = true;
            w.switch(OPEN).unwrap();
            w.probe.trial = !writing;
            w.probe.writing = writing;
            w.probe.scan_busy = false;
            w.send(Event::ScanIdle);
            assert_eq!(w.report().outcome, Outcome::Aborted(Abort::Busy));
            assert!(w.sta && w.retired == 0);
            w.quiet();
        }
    }

    #[test]
    fn traffic_appearing_during_the_pause_needs_takeover() {
        let mut w = World::on_station();
        w.claims.release(APP).unwrap();
        w.claims.claim(APP, false).unwrap();
        running_scan(&mut w);
        w.scan_stalls = true;
        w.switch(OPEN).unwrap();
        w.probe.traffic = true;
        w.probe.scan_busy = false;
        w.send(Event::ScanIdle);
        assert_eq!(
            w.report().outcome,
            Outcome::Aborted(Abort::Authority(ClaimError::Busy))
        );
        assert!(w.sta && w.retired == 0);
    }

    // ---- failed setup and rollback ---------------------------------------

    const AP_FAULTS: [ApFault; 6] = [
        ApFault::DhcpBind,
        ApFault::DhcpNotApOnly,
        ApFault::OpenInstead,
        ApFault::KeyedInstead,
        ApFault::BothBits,
        ApFault::Driver,
    ];

    fn target_for(fault: ApFault) -> Target {
        if fault == ApFault::KeyedInstead {
            OPEN
        } else {
            KEYED
        }
    }

    #[test]
    fn failed_hotspot_unwinds_and_rolls_back_to_the_saved_station() {
        for fault in AP_FAULTS {
            let mut w = World::on_station();
            w.ap_fault = fault;
            let old = w.mode.link().interface_epoch;
            w.switch(target_for(fault)).unwrap();
            assert_eq!(
                w.log,
                [
                    "retire",
                    "stop_station",
                    "clear",
                    "start_ap",
                    "stop_ap",
                    "clear",
                    "start_station"
                ],
                "{fault:?}"
            );
            let r = w.report();
            assert!(matches!(r.outcome, Outcome::Failed(_)), "{fault:?}");
            assert_eq!(r.mode, LINK_MODE_STATION, "{fault:?}");
            assert!(w.sta && !w.ap, "{fault:?}");
            assert!(w.mode.link().interface_epoch != old);
            // Never an open hotspot at any published point after the failure.
            let last_up_ap = w
                .links
                .iter()
                .rposition(|l| l.mode == LINK_MODE_HOTSPOT && l.phase == LINK_PHASE_UP);
            assert!(last_up_ap.is_none(), "{fault:?} reached a hotspot UP");
            w.quiet();
        }
    }

    #[test]
    fn failed_hotspot_without_a_saved_station_ends_offline() {
        for fault in AP_FAULTS {
            let mut w = World::on_station();
            w.probe.saved = false;
            w.ap_fault = fault;
            w.switch(target_for(fault)).unwrap();
            assert_eq!(
                w.log,
                [
                    "retire",
                    "stop_station",
                    "clear",
                    "start_ap",
                    "stop_ap",
                    "clear"
                ],
                "{fault:?}"
            );
            let r = w.report();
            assert!(matches!(r.outcome, Outcome::Failed(_)));
            assert_eq!(r.mode, LINK_MODE_OFF);
            assert!(!w.sta && !w.ap && !w.address);
            assert_eq!(w.mode.link().phase, LINK_PHASE_DOWN);
            assert!(w.mode.link().cause != LINK_CAUSE_NONE);
            w.quiet();
        }
    }

    #[test]
    fn failed_hotspot_from_a_hotspot_ends_offline_never_open() {
        let mut w = World::on_hotspot();
        w.ap_fault = ApFault::DhcpBind;
        w.switch(KEYED).unwrap();
        let r = w.report();
        assert_eq!(r.mode, LINK_MODE_OFF);
        assert!(matches!(r.outcome, Outcome::Failed(LINK_CAUSE_DRIVER)));
        assert!(!w.ap);
    }

    #[test]
    fn failed_station_start_from_a_hotspot_ends_offline() {
        for cause in [LINK_CAUSE_AUTH, LINK_CAUSE_NOT_FOUND, LINK_CAUSE_TIMEOUT] {
            let mut w = World::on_hotspot();
            w.join = Join::Fail(cause);
            w.switch(Target::Station).unwrap();
            let r = w.report();
            assert_eq!((r.outcome, r.mode), (Outcome::Failed(cause), LINK_MODE_OFF));
            assert!(!w.sta && !w.ap && !w.address);
            assert_eq!(w.mode.link().cause, cause);
        }
    }

    #[test]
    fn failed_rollback_ends_offline_with_the_first_cause() {
        let mut w = World::on_station();
        w.ap_fault = ApFault::DhcpBind;
        w.join = Join::Fail(LINK_CAUSE_AUTH);
        w.switch(KEYED).unwrap();
        let r = w.report();
        assert_eq!(
            (r.outcome, r.mode),
            (Outcome::Failed(LINK_CAUSE_DRIVER), LINK_MODE_OFF)
        );
        assert_eq!(w.log.iter().filter(|a| **a == "start_station").count(), 1);
        assert!(!w.sta && !w.ap);
    }

    #[test]
    fn start_deadline_is_a_setup_failure() {
        let mut w = World::on_station();
        w.ap_fault = ApFault::Pending;
        w.join = Join::Pending;
        w.switch(OPEN).unwrap();
        assert_eq!(w.mode.link().phase, LINK_PHASE_STARTING);
        w.advance(AP_START_MS - 1);
        assert!(w.mode.take_report().is_none());
        w.advance(1);
        // Back to the saved station, whose join waits too.
        assert_eq!(w.mode.link().mode, LINK_MODE_STATION);
        assert_eq!(w.mode.link().phase, LINK_PHASE_STARTING);
        w.advance(STATION_START_MS);
        let r = w.report();
        assert_eq!(
            (r.outcome, r.mode),
            (Outcome::Failed(LINK_CAUSE_TIMEOUT), LINK_MODE_OFF)
        );
        assert!(!w.sta && !w.ap);
    }

    // ---- cleanup failures -------------------------------------------------

    #[test]
    fn failed_stop_reboots() {
        for from in 0..2 {
            let mut w = if from == 0 {
                World::on_station()
            } else {
                World::on_hotspot()
            };
            w.stop_fails = true;
            w.switch(if from == 0 { OPEN } else { Target::Station })
                .unwrap();
            assert!(w.rebooted);
            assert_eq!(w.report().outcome, Outcome::Reboot);
            assert!(!w.mode.admitting(), "no new work after a failed cleanup");
            // Late events change nothing and a new request is refused.
            w.send(Event::Stopped(true));
            assert_eq!(w.switch(Target::Off), Err(Refused::Switching));
        }
    }

    #[test]
    fn teardown_deadline_reboots() {
        let mut w = World::on_station();
        // Hold the stop open: a station leave that never reads down.
        let probe = w.probe;
        let req = w.request(OPEN);
        let a = w.mode.request(w.now, &probe, &mut w.claims, req).unwrap();
        assert_eq!(a, Action::Retire);
        w.now += TEARDOWN_MS - 1;
        assert_eq!(w.mode.tick(w.now, &probe, &mut w.claims), Action::None);
        w.now += 1;
        assert_eq!(w.mode.tick(w.now, &probe, &mut w.claims), Action::Reboot);
        assert_eq!(w.report().outcome, Outcome::Reboot);
    }

    #[test]
    fn leftover_dns_without_an_interface_is_a_failed_cleanup() {
        let mut w = World::on_station();
        w.leak_dns = true;
        w.switch(OPEN).unwrap();
        assert!(w.rebooted);
        assert_eq!(w.report().outcome, Outcome::Reboot);
        assert!(!w.ap, "the target was never started");
    }

    #[test]
    fn leftover_interface_is_stopped_once_more() {
        let mut w = World::on_station();
        let probe = w.probe;
        let req = w.request(OPEN);
        let a = w.mode.request(w.now, &probe, &mut w.claims, req).unwrap();
        w.pump(a);
        // The ap is up now. Replay: a clear that finds the station bit still
        // raised makes one more stop, not a start.
        let mut w = World::on_station();
        let req = w.request(OPEN);
        let a = w.mode.request(w.now, &probe, &mut w.claims, req).unwrap();
        assert_eq!(a, Action::Retire);
        assert_eq!(
            w.mode.event(w.now, &probe, &mut w.claims, Event::Retired),
            Action::StopStation
        );
        let a = w
            .mode
            .event(w.now, &probe, &mut w.claims, Event::Stopped(true));
        assert!(matches!(a, Action::Clear { .. }));
        let a = w.mode.event(
            w.now,
            &probe,
            &mut w.claims,
            Event::Cleared(Torn {
                interfaces: Interfaces {
                    station: true,
                    ap: false,
                },
                ..Torn::default()
            }),
        );
        assert_eq!(a, Action::StopStation);
        let a = w
            .mode
            .event(w.now, &probe, &mut w.claims, Event::Stopped(true));
        assert!(matches!(a, Action::Clear { .. }));
        // Still there: reboot.
        let a = w.mode.event(
            w.now,
            &probe,
            &mut w.claims,
            Event::Cleared(Torn {
                interfaces: Interfaces {
                    station: true,
                    ap: false,
                },
                ..Torn::default()
            }),
        );
        assert_eq!(a, Action::Reboot);
    }

    #[test]
    fn both_interface_bits_after_a_clear_reboot_and_never_start() {
        let mut w = World::on_hotspot();
        let probe = w.probe;
        let req = w.request(Target::Station);
        let _ = w.mode.request(w.now, &probe, &mut w.claims, req).unwrap();
        w.mode.event(w.now, &probe, &mut w.claims, Event::Retired);
        w.mode
            .event(w.now, &probe, &mut w.claims, Event::Stopped(true));
        let a = w.mode.event(
            w.now,
            &probe,
            &mut w.claims,
            Event::Cleared(Torn {
                interfaces: Interfaces {
                    station: true,
                    ap: true,
                },
                ..Torn::default()
            }),
        );
        assert_eq!(a, Action::Reboot);
    }

    // ---- station retry suppression ---------------------------------------

    #[test]
    fn a_lost_station_does_not_retry_during_the_switch() {
        let mut w = World::on_station();
        // The link drops: lost, a retry due after the first pause.
        let _ = w.station.step(
            w.now,
            Input::Observe(Observation {
                reading: Reading::Idle,
                refused: station::Refused::None,
            }),
        );
        w.mode.sync(w.station.link());
        // Control: left alone, the machine retries when the pause is over.
        let mut control = w.station.clone();
        let later = w.now + station::RETRY_PAUSES_MS[0];
        let idle = Input::Observe(Observation {
            reading: Reading::Idle,
            refused: station::Refused::None,
        });
        assert_eq!(control.step(later, idle), RadioAction::Rejoin);
        // The switch pauses on a draining scan for longer than the pause.
        running_scan(&mut w);
        w.scan_stalls = true;
        w.switch(OPEN).unwrap();
        assert!(w.mode.retries_suppressed());
        let before = w.station.counters();
        w.advance(station::RETRY_PAUSES_MS[0] - 1);
        // The caller obeys: no observations while suppressed.
        assert_eq!(w.station.counters(), before);
        w.probe.scan_busy = false;
        w.send(Event::ScanIdle);
        assert_eq!(w.report().outcome, Outcome::Ready);
        assert_eq!(w.station.counters().retries, before.retries);
        assert!(!w.mode.retries_suppressed());
    }

    #[test]
    fn retries_resume_after_an_abort() {
        let mut w = World::on_station();
        running_scan(&mut w);
        w.scan_stalls = true;
        w.switch(OPEN).unwrap();
        assert!(w.mode.retries_suppressed());
        w.advance(SCAN_DRAIN_MS);
        assert_eq!(w.report().outcome, Outcome::Aborted(Abort::ScanStalled));
        assert!(!w.mode.retries_suppressed() && w.mode.admitting());
    }

    #[test]
    fn hotspot_and_off_origins_have_no_station_to_pause() {
        let w = World::on_hotspot();
        assert!(!w.mode.retries_suppressed());
        let mut w = World::on_hotspot();
        w.join = Join::Pending;
        w.switch(Target::Station).unwrap();
        assert!(!w.mode.retries_suppressed());
    }

    #[test]
    fn the_retry_pause_ends_with_the_stop_of_the_station() {
        let mut w = World::on_station();
        let probe = w.probe;
        let req = w.request(OPEN);
        let a = w.mode.request(w.now, &probe, &mut w.claims, req).unwrap();
        assert_eq!(a, Action::Retire);
        assert!(w.mode.retries_suppressed());
        let a = w.mode.event(w.now, &probe, &mut w.claims, Event::Retired);
        assert_eq!(a, Action::StopStation);
        assert!(
            !w.mode.retries_suppressed(),
            "left: the machine retries nothing"
        );
    }

    // ---- old DNS and the fresh epoch -------------------------------------

    #[test]
    fn old_network_state_cannot_answer_on_the_new_one() {
        let mut w = World::on_station();
        assert!(w.cached_old && w.dns && w.route);
        let old = w.mode.link().interface_epoch;
        w.switch(OPEN).unwrap();
        assert!(!w.cached_old && !w.dns && !w.route);
        let new = w.mode.link().interface_epoch;
        assert!(new != old);
        assert_eq!(w.resolver_epoch, new, "resolver flushed for the new epoch");
        // A late answer for the same name carries the old epoch: stale.
        assert!(old != w.resolver_epoch);
        // And once more back to the station: yet another epoch.
        w.switch(Target::Station).unwrap();
        let again = w.mode.link().interface_epoch;
        assert!(again != new && again != old);
        assert_eq!(w.resolver_epoch, again);
    }

    #[test]
    fn epoch_never_repeats_across_many_switches() {
        let mut w = World::on_station();
        let mut seen = vec![w.mode.link().interface_epoch];
        for i in 0..24 {
            let t = match i % 3 {
                0 => OPEN,
                1 => Target::Station,
                _ => Target::Off,
            };
            w.switch(t).unwrap();
            w.report();
            for l in &w.links {
                if !seen.contains(&l.interface_epoch) {
                    seen.push(l.interface_epoch);
                }
            }
            w.links.clear();
        }
        let mut sorted = seen.clone();
        sorted.sort_unstable();
        sorted.dedup();
        assert_eq!(sorted.len(), seen.len());
        assert!(seen.len() >= 24);
    }

    // ---- forced stop ------------------------------------------------------

    fn forced_at(mut w: World, target: Target, k: usize, cause: LinkCause) {
        // Run the switch step by step and force the stop before action `k`.
        let probe = w.probe;
        let req = w.request(target);
        let mut action = w.mode.request(w.now, &probe, &mut w.claims, req).unwrap();
        let mut n = 0;
        loop {
            if n == k {
                let a = w.mode.force_stop(w.now, &probe, cause);
                w.record();
                // A synchronous action that was handed out still runs.
                let a = if a == Action::None { action } else { a };
                w.pump(a);
                break;
            }
            if action == Action::None {
                // Waiting: force while it waits.
                let a = w.mode.force_stop(w.now, &probe, cause);
                w.record();
                w.pump(a);
                break;
            }
            n += 1;
            let ev = w.exec(action);
            w.record();
            let Some(ev) = ev else {
                let a = w.mode.force_stop(w.now, &probe, cause);
                w.record();
                w.pump(a);
                break;
            };
            action = w.mode.event(w.now, &probe, &mut w.claims, ev);
            w.record();
        }
        // It may still wait for a stop that reads down; finish it.
        let r = w.mode.take_report();
        let r = r.unwrap_or_else(|| {
            panic!(
                "no report: k={k} cause={cause} log={:?} link={:?}",
                w.log,
                w.mode.link()
            )
        });
        assert_eq!(r.outcome, Outcome::Stopped, "k={k}");
        assert_eq!(r.mode, LINK_MODE_OFF);
        assert!(!w.sta && !w.ap && !w.address && !w.route && !w.dns, "k={k}");
        assert_eq!(w.mode.link().phase, LINK_PHASE_DOWN);
        assert_eq!(w.mode.link().cause, cause);
        assert!(w.mode.admitting());
    }

    #[test]
    fn forced_stop_ends_offline_at_every_step() {
        for cause in [LINK_CAUSE_SHUTDOWN, LINK_CAUSE_REQUESTED] {
            for k in 0..7 {
                let mut w = World::on_station();
                w.join = Join::Pending;
                w.ap_fault = ApFault::Pending;
                forced_at(w, OPEN, k, cause);
                let mut w = World::on_hotspot();
                w.join = Join::Pending;
                forced_at(w, Target::Station, k, cause);
                let mut w = World::off();
                w.claims.claim(APP, false).unwrap();
                w.ap_fault = ApFault::Pending;
                forced_at(w, KEYED, k, cause);
            }
        }
    }

    #[test]
    fn forced_stop_during_a_paused_scan_does_not_wait() {
        let mut w = World::on_station();
        running_scan(&mut w);
        w.scan_stalls = true;
        w.switch(OPEN).unwrap();
        let a = w.mode.force_stop(w.now, &w.probe, LINK_CAUSE_SHUTDOWN);
        w.pump(a);
        assert_eq!(w.report().outcome, Outcome::Stopped);
        assert!(!w.sta && !w.ap);
    }

    #[test]
    fn forced_stop_of_a_quiet_hotspot_and_of_an_off_radio() {
        let mut w = World::on_hotspot();
        let a = w.mode.force_stop(w.now, &w.probe, LINK_CAUSE_SHUTDOWN);
        assert_eq!(a, Action::Retire);
        w.pump(a);
        assert_eq!(w.report().outcome, Outcome::Stopped);
        assert!(!w.ap && !w.address);
        let a = w.mode.force_stop(w.now, &w.probe, LINK_CAUSE_SHUTDOWN);
        assert_eq!(a, Action::None);
        assert!(w.mode.take_report().is_none());
    }

    #[test]
    fn late_start_event_after_a_forced_stop_does_not_resurrect_the_link() {
        let mut w = World::on_hotspot();
        w.join = Join::Pending;
        w.switch(Target::Station).unwrap();
        let epoch = w.mode.link().interface_epoch;
        let a = w.mode.force_stop(w.now, &w.probe, LINK_CAUSE_SHUTDOWN);
        w.pump(a);
        assert_eq!(w.report().outcome, Outcome::Stopped);
        w.send(Event::StationUp {
            epoch,
            interfaces: Interfaces {
                station: true,
                ap: false,
            },
        });
        assert_eq!(w.mode.link().phase, LINK_PHASE_DOWN);
        assert_eq!(w.mode.link().mode, LINK_MODE_OFF);
    }

    // ---- release ----------------------------------------------------------

    #[test]
    fn read_only_claim_releases_without_a_reconnect() {
        let mut w = World::on_station();
        w.claims.release(APP).unwrap();
        w.claims.claim(APP, false).unwrap();
        let link = w.mode.link();
        let a = w.mode.release(w.now, &w.probe, &mut w.claims, APP).unwrap();
        assert_eq!(a, Action::None);
        assert_eq!(w.mode.link(), link);
        assert!(w.sta && w.address);
    }

    #[test]
    fn release_after_a_change_rejoins_the_saved_selection() {
        let mut w = World::on_station();
        w.switch(OPEN).unwrap();
        w.report();
        w.log.clear();
        let a = w.mode.release(w.now, &w.probe, &mut w.claims, APP).unwrap();
        w.pump(a);
        assert_eq!(w.log, ["retire", "stop_ap", "clear", "start_station"]);
        let r = w.report();
        assert_eq!((r.outcome, r.mode), (Outcome::Ready, LINK_MODE_STATION));
        assert!(w.claims.holder().is_none());
        assert!(w.sta && !w.ap);
    }

    #[test]
    fn release_without_a_usable_selection_stays_offline() {
        let mut w = World::on_station();
        w.switch(OPEN).unwrap();
        w.report();
        w.probe.saved = false;
        let a = w.mode.release(w.now, &w.probe, &mut w.claims, APP).unwrap();
        w.pump(a);
        let r = w.report();
        assert_eq!((r.outcome, r.mode), (Outcome::Ready, LINK_MODE_OFF));
        assert!(!w.sta && !w.ap);
    }

    #[test]
    fn release_by_a_stranger_changes_nothing() {
        let mut w = World::on_hotspot();
        let link = w.mode.link();
        assert_eq!(
            w.mode.release(w.now, &w.probe, &mut w.claims, OTHER),
            Err(ClaimError::NotOwner)
        );
        assert_eq!(w.mode.link(), link);
        assert!(w.ap);
        assert!(w.claims.holder().is_some());
    }

    #[test]
    fn owner_stop_and_vm_reset_restore_the_station() {
        for reset in [false, true] {
            let mut w = World::on_hotspot();
            let a = if reset {
                w.mode.reset(w.now, &w.probe, &mut w.claims)
            } else {
                w.mode.owner_stopped(w.now, &w.probe, &mut w.claims, APP)
            };
            w.pump(a);
            let r = w.report();
            assert_eq!(
                (r.outcome, r.mode),
                (Outcome::Ready, LINK_MODE_STATION),
                "{reset}"
            );
            assert!(w.claims.holder().is_none());
        }
        // A stranger stopping does nothing.
        let mut w = World::on_hotspot();
        let a = w.mode.owner_stopped(w.now, &w.probe, &mut w.claims, OTHER);
        assert_eq!(a, Action::None);
        assert!(w.ap);
    }

    #[test]
    fn owner_stop_in_the_middle_of_a_switch_ends_at_the_saved_station() {
        let mut w = World::on_station();
        w.ap_fault = ApFault::Pending;
        w.switch(OPEN).unwrap();
        assert_eq!(w.mode.link().phase, LINK_PHASE_STARTING);
        let a = w.mode.owner_stopped(w.now, &w.probe, &mut w.claims, APP);
        w.pump(a);
        assert_eq!(w.log.last(), Some(&"start_station"));
        let r = w.report();
        assert_eq!((r.outcome, r.mode), (Outcome::Ready, LINK_MODE_STATION));
        assert!(w.sta && !w.ap);
    }

    #[test]
    fn failed_release_cleanup_reboots() {
        let mut w = World::on_hotspot();
        w.stop_fails = true;
        let a = w.mode.release(w.now, &w.probe, &mut w.claims, APP).unwrap();
        w.pump(a);
        assert!(w.rebooted);
        assert_eq!(w.report().outcome, Outcome::Reboot);
    }

    // ---- committed teardown behind a stalled scan ------------------------

    /// A hotspot whose owner is gone, with a scan that never drains.
    fn stalled_release(entry: u8, saved: bool) -> World {
        let mut w = World::on_hotspot();
        w.probe.saved = saved;
        w.probe.scan_busy = true;
        w.scan_stalls = true;
        let a = match entry {
            0 => w.mode.release(w.now, &w.probe, &mut w.claims, APP).unwrap(),
            1 => w.mode.owner_stopped(w.now, &w.probe, &mut w.claims, APP),
            _ => w.mode.reset(w.now, &w.probe, &mut w.claims),
        };
        assert_eq!(a, Action::ResetScan, "entry {entry}");
        w.pump(a);
        w
    }

    #[test]
    fn stalled_scan_does_not_orphan_the_hotspot_of_a_released_claim() {
        for entry in 0..3 {
            for saved in [true, false] {
                let mut w = stalled_release(entry, saved);
                // The claim is gone and the AP still up: the pause is open.
                assert!(w.claims.holder().is_none());
                assert!(w.ap);
                assert!(!w.mode.admitting());
                w.advance(SCAN_DRAIN_MS - 1);
                assert!(w.ap && w.mode.take_report().is_none(), "entry {entry}");
                w.advance(1);
                let r = w.report();
                let mode = if saved {
                    LINK_MODE_STATION
                } else {
                    LINK_MODE_OFF
                };
                assert_eq!(r.outcome, Outcome::Ready, "entry {entry} saved {saved}");
                assert_eq!(r.mode, mode);
                assert!(!w.ap && w.claims.holder().is_none());
                assert_eq!(w.sta, saved);
                assert_eq!(
                    w.log,
                    [
                        "reset_scan",
                        "retire",
                        "stop_ap",
                        "clear",
                        if saved { "start_station" } else { "clear" },
                    ][..if saved { 5 } else { 4 }]
                );
                assert!(!w.rebooted);
                w.quiet();
            }
        }
    }

    #[test]
    fn released_claim_continues_when_the_scan_drains_in_time() {
        for entry in 0..3 {
            let mut w = stalled_release(entry, true);
            w.advance(SCAN_DRAIN_MS - 1);
            w.probe.scan_busy = false;
            w.send(Event::ScanIdle);
            assert_eq!(w.report().mode, LINK_MODE_STATION, "entry {entry}");
            assert!(!w.ap && w.sta && w.claims.holder().is_none());
        }
    }

    #[test]
    fn a_released_teardown_that_then_fails_reboots_by_its_deadline() {
        for entry in 0..3 {
            let mut w = stalled_release(entry, true);
            w.stop_fails = true;
            w.advance(SCAN_DRAIN_MS);
            assert!(w.rebooted, "entry {entry}");
            assert_eq!(w.report().outcome, Outcome::Reboot);
        }
    }

    #[test]
    fn owner_stop_of_a_paused_request_on_a_changed_radio_still_releases_it() {
        // The claim changed the radio earlier (a hotspot), then asks for the
        // station behind a scan that never drains, and its owner stops.
        for entry in 0..3 {
            let mut w = World::on_hotspot();
            w.probe.scan_busy = true;
            w.scan_stalls = true;
            w.switch(Target::Station).unwrap();
            assert_eq!(w.log, ["reset_scan"]);
            let a = match entry {
                0 => w.mode.release(w.now, &w.probe, &mut w.claims, APP).unwrap(),
                1 => w.mode.owner_stopped(w.now, &w.probe, &mut w.claims, APP),
                _ => w.mode.reset(w.now, &w.probe, &mut w.claims),
            };
            assert_eq!(a, Action::None);
            assert!(w.claims.holder().is_none() && w.ap);
            w.advance(SCAN_DRAIN_MS);
            let r = w.report();
            assert_eq!(
                (r.outcome, r.mode),
                (Outcome::Ready, LINK_MODE_STATION),
                "entry {entry}"
            );
            assert!(!w.ap && w.sta, "entry {entry}");
        }
    }

    #[test]
    fn ordinary_request_still_aborts_on_a_stalled_scan_and_keeps_its_claim() {
        let mut w = World::on_hotspot();
        w.probe.scan_busy = true;
        w.scan_stalls = true;
        w.switch(Target::Station).unwrap();
        w.advance(SCAN_DRAIN_MS);
        assert_eq!(w.report().outcome, Outcome::Aborted(Abort::ScanStalled));
        assert!(w.ap && w.claims.holder().is_some());
        w.quiet();
    }

    #[test]
    fn forced_stop_behind_a_stalled_scan_is_unchanged() {
        let mut w = World::on_hotspot();
        w.probe.scan_busy = true;
        w.scan_stalls = true;
        let a = w.mode.force_stop(w.now, &w.probe, LINK_CAUSE_SHUTDOWN);
        assert_eq!(a, Action::Retire, "no pause");
        w.pump(a);
        assert_eq!(w.report().outcome, Outcome::Stopped);
        assert!(!w.ap);
    }

    // ---- random walk ------------------------------------------------------

    #[test]
    fn random_operations_keep_the_invariants() {
        let mut x: u32 = 0x1234_5678;
        let mut rnd = move |n: u32| {
            x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            (x >> 8) % n
        };
        let mut finished = 0;
        for round in 0..300 {
            let mut w = if round % 2 == 0 {
                World::on_station()
            } else {
                World::on_hotspot()
            };
            for _ in 0..12 {
                w.ap_fault = [
                    ApFault::None,
                    ApFault::None,
                    ApFault::DhcpBind,
                    ApFault::OpenInstead,
                    ApFault::Pending,
                ][rnd(5) as usize];
                w.join = [
                    Join::Up,
                    Join::Up,
                    Join::Fail(LINK_CAUSE_AUTH),
                    Join::Pending,
                ][rnd(4) as usize];
                w.probe.saved = rnd(2) == 0;
                w.probe.traffic = rnd(3) == 0;
                w.stop_fails = rnd(40) == 0;
                w.leak_dns = rnd(40) == 0;
                w.scan_stalls = false;
                let target = [OPEN, KEYED, Target::Station, Target::Off][rnd(4) as usize];
                match rnd(6) {
                    0 | 1 | 2 => {
                        if w.claims.holder().is_none() {
                            w.claims.claim(APP, rnd(4) != 0).unwrap();
                        }
                        let _ = w.switch(target);
                    }
                    3 => w.advance(rnd(40_000)),
                    4 => {
                        let a = w.mode.force_stop(w.now, &w.probe, LINK_CAUSE_SHUTDOWN);
                        w.pump(a);
                    }
                    _ => {
                        let a = w.mode.owner_stopped(w.now, &w.probe, &mut w.claims, APP);
                        w.pump(a);
                    }
                }
                w.record();
                if w.rebooted {
                    break;
                }
                // Invariants at every rest point.
                assert!(!(w.sta && w.ap));
                if w.mode.admitting() {
                    let l = w.mode.link();
                    assert!(!(l.mode == LINK_MODE_HOTSPOT && w.sta));
                    assert!(!(l.mode == LINK_MODE_STATION && w.ap));
                    assert!(!(l.mode == LINK_MODE_OFF && (w.sta || w.ap) && !w.scan_stalls));
                }
                if w.mode.take_report().is_some() {
                    finished += 1;
                }
            }
        }
        assert!(finished > 300);
    }
}

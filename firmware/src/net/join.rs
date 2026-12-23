// SPDX-License-Identifier: Apache-2.0
//! Trial joins and the reconnect queue: the decisions of V1
//! `experiment/netconfig/zeniba_wifi.py` that sit between the saved profiles
//! and the network service. Plan row N24.
//!
//! - `start`, `attach`: the boot join from the saved selection.
//! - `reconnect`, `request`, `result`, `poll`: V1 `_apply`, `_run`, `poll`,
//!   `_request` and `_result`. Guests queue numbered requests. One poll
//!   serves every request queued before it with one operation, and the last
//!   [`HISTORY`] operations keep their result.
//! - `join_network`, `cancel_join`, `trial` and the trial half of `poll`: V1
//!   SET03 trial joins (Join once and Join & save).
//! - `disable`, `forget_network`, `forget_all`: V1's applied forms, which
//!   turn the link off with no fallback.
//!
//! # The service
//!
//! The caller passes its network service as a [`Service`]. Its methods are
//! the V1 `Service` calls `zeniba_wifi` makes. The binding (N43) implements it
//! over [`super::station::Station`], the transfer table and the driver:
//! `interrupt` is the system operation of N42, `off` steps the station with
//! `Input::Off` and `fail` with `Input::Fail`. A service that is not attached
//! is `None`. This module never sees a transfer, a socket or a driver.
//!
//! # Caller duties
//!
//! - Call everything on core 0, between dispatcher runs, as V1 does. One
//!   `Wifi` and one `Profiles` per badge, each behind its own lock when
//!   shared. `request` and `result` may run on another core under the lock of
//!   the [`Queue`]; `poll` holds that lock only inside `Queue::begin` and
//!   `Queue::finish`, so requests issued while an operation runs stay
//!   pending for the next poll.
//! - Run `poll` beside the service's own poll, after it, so that a trial sees
//!   the link state of this pass.
//! - Keep every reason and outcome away from logs that a host can read
//!   without the screen: none of them holds a key or an SSID, but a trial
//!   holds its SSID for the screen.
//!
//! # Differences from V1
//!
//! - V1 raises `WifiError`, `ValueError` and friends. Here each call returns a
//!   typed result; [`Reason`] prints V1's text.
//! - V1 type errors (an SSID that is not a `str`) are the binding's job.
//! - The trial keeps its key in a [`Key`], which erases itself when the trial
//!   closes, as V1 sets `t["key"] = None`.
//! - V1's `_run` also catches an exception that `load()` itself raised and
//!   reports `reconnect raised ...`. The Rust load cannot fail that way.
//!
//! V1 oddities kept on purpose:
//!
//! - `join_network(timeout_ms=0)` uses the default deadline (V1
//!   `timeout_ms or JOIN_TIMEOUT_MS`).
//! - `forget_all` checks `confirm` before it checks for system code, and
//!   `join_network` checks the SSID and key before it.
//! - `disable`, `forget_network` and `forget_all` refuse a guest caller
//!   only when a service is attached; without one they change the file.
//! - `disable` writes the file before it goes offline.
//! - A reconnect cancels a joining trial before it ends any transfer, and a
//!   refused reconnect cancels nothing.
//! - A failure part way through `_go_offline` still turns the link off; the
//!   error is then returned without the count of ended transfers, as V1
//!   raises it.

use core::fmt;

use super::profile::{Key, NetworkProblem, Reason as SettingsReason, Ssid, State};
use super::profile_edit::{EditError, Forgotten, Profiles};
use super::profile_store::Volume;
use super::station::{Failure, JOIN_TIMEOUT_MS};

/// Reconnect results kept. V1 `HISTORY`.
pub const HISTORY: usize = 4;

/// V1 `LINK_RECONNECT`: the detail of `ERR_LINK` for a transfer that a
/// reconnect, a trial or a disable ended.
pub const LINK_RECONNECT: u8 = 5;

/// The service's link state, V1 `LINK_*`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Link {
    Off,
    Joining,
    Up,
    Lost,
    Failed,
}

/// An error a service call raised: its class and errno, never its message,
/// which a driver could have filled with an SSID.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Raised {
    /// The class name V1 would print, such as `OSError`.
    pub kind: &'static str,
    pub errno: Option<i32>,
}

/// The step of a change that raised. V1 `_redact`'s `step`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Step {
    EndingTransfers,
    Leave,
    Configure,
    Join,
    Save,
}

impl Step {
    pub const fn name(self) -> &'static str {
        match self {
            Self::EndingTransfers => "ending transfers",
            Self::Leave => "leave",
            Self::Configure => "configure",
            Self::Join => "join",
            Self::Save => "save",
        }
    }
}

/// The network service, as `zeniba_wifi` uses it.
pub trait Service {
    /// The caller is system code: V1 `svc.sv.current() is None`.
    fn system(&self) -> bool;
    /// V1 `_interrupt`: ends every live transfer once, with `ERR_LINK` and
    /// [`LINK_RECONNECT`] for a live owner, silently for a stopped one. Adds
    /// each `ERR_LINK` end to `ended` as it happens, so `ended` is right also
    /// when it raises part way.
    fn interrupt(&mut self, ended: &mut u32) -> Result<(), Raised>;
    /// V1 `leave()`. Stops automatic rejoining even when it raises.
    fn leave(&mut self) -> Result<(), Raised>;
    /// V1 `configure(config)`: the credentials of the next join, or none.
    fn configure(&mut self, network: Option<(&Ssid, &Key)>) -> Result<(), Raised>;
    /// V1 `join(timeout_ms, once)`.
    fn join(&mut self, timeout_ms: u32, once: bool) -> Result<(), Raised>;
    /// V1 `_set_link(LINK_OFF)` after a leave.
    fn off(&mut self);
    /// V1 `_set_link(LINK_FAILED)` after a leave. With `radio` also V1
    /// `failure = FAIL_RADIO`.
    fn fail(&mut self, radio: bool);
    fn link(&self) -> Link;
    /// V1 `stats["joins"]`.
    fn joins(&self) -> u32;
    /// V1 `network()`: the SSID the service is configured for.
    fn network(&self) -> Option<&[u8]>;
    /// V1 `failure`.
    fn failure(&self) -> Option<Failure>;
}

/// Why a call refused, or what an outcome says. Prints V1's text. Never an
/// SSID or a key.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Reason {
    /// `""`
    None,
    /// A fixed text, such as `no network service attached`.
    Fixed(&'static str),
    /// `saved settings <state>: <reason>`
    Settings(State, SettingsReason),
    /// `<step> raised <class>[ errno <n>]`
    Raised(Step, Raised),
    /// V1 `_save_reason`: a `ValueError` prints its rule, anything else as
    /// `save raised ...`.
    Save(EditError),
}

impl Reason {
    pub const fn is_empty(&self) -> bool {
        matches!(self, Self::None)
    }
}

const NO_SERVICE: &str = "no network service attached";
const NOT_SYSTEM: &str = "network changes run in system code";
const RECONNECT_NOT_SYSTEM: &str = "reconnect runs in system code";

impl fmt::Display for Reason {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::None => Ok(()),
            Self::Fixed(text) => f.write_str(text),
            Self::Settings(state, reason) => {
                write!(f, "saved settings {}: {reason}", state.name())
            }
            Self::Raised(step, raised) => redact(f, step.name(), *raised),
            Self::Save(e) => match e.kind() {
                "ValueError" | "MalformedError" | "FullError" => write!(f, "{e}"),
                kind => redact(
                    f,
                    "save",
                    Raised {
                        kind,
                        errno: e.errno(),
                    },
                ),
            },
        }
    }
}

/// V1 `_redact`.
fn redact(f: &mut fmt::Formatter<'_>, step: &str, raised: Raised) -> fmt::Result {
    write!(f, "{step} raised {}", raised.kind)?;
    match raised.errno {
        Some(n) => write!(f, " errno {n}"),
        None => Ok(()),
    }
}

/// V1 reconnect states.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Applied {
    /// Left the old association and started joining the selected network.
    Joining,
    /// No network selected: left the association, radio off.
    Off,
    /// The saved settings are not usable or the caller may not reconnect;
    /// nothing changed.
    Refused,
    /// The service or radio raised after transfers were ended; link failed.
    Failed,
    /// The result is no longer kept.
    Expired,
}

impl Applied {
    pub const fn name(self) -> &'static str {
        match self {
            Self::Joining => "joining",
            Self::Off => "off",
            Self::Refused => "refused",
            Self::Failed => "failed",
            Self::Expired => "expired",
        }
    }
}

/// V1 `(state, interrupted, reason)`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Outcome {
    pub state: Applied,
    /// Transfers ended with `ERR_LINK`.
    pub interrupted: u32,
    pub reason: Reason,
}

impl Outcome {
    const fn refused(reason: Reason) -> Self {
        Self {
            state: Applied::Refused,
            interrupted: 0,
            reason,
        }
    }

    const EXPIRED: Self = Self {
        state: Applied::Expired,
        interrupted: 0,
        reason: Reason::None,
    };
}

/// One applied operation and the requests it served: V1's
/// `(first, last, state, interrupted, reason)`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Op {
    pub first: u32,
    pub last: u32,
    pub outcome: Outcome,
}

/// `result` of a number never handed out. V1 `ValueError("no such
/// reconnect request")`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct NoSuchRequest;

impl fmt::Display for NoSuchRequest {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("no such reconnect request")
    }
}

/// The reconnect queue: V1 `_s["issued"]`, `_s["applied"]` and `_s["ops"]`.
/// Numbers start at 1 and wrap after `u32::MAX` requests, far beyond a
/// session.
#[derive(Clone, Debug, Default)]
pub struct Queue {
    issued: u32,
    applied: u32,
    /// Oldest first.
    ops: [Option<Op>; HISTORY],
}

impl Queue {
    pub const fn new() -> Self {
        Self {
            issued: 0,
            applied: 0,
            ops: [None; HISTORY],
        }
    }

    /// V1 `_request`: queue a reconnect and return its number.
    pub fn request(&mut self) -> u32 {
        self.issued = self.issued.wrapping_add(1);
        self.issued
    }

    /// V1 `_result`: `None` while request `n` is queued or being applied.
    pub fn result(&self, n: u32) -> Result<Option<Outcome>, NoSuchRequest> {
        if n == 0 || n > self.issued {
            return Err(NoSuchRequest);
        }
        if n > self.applied {
            return Ok(None);
        }
        let kept = self
            .ops
            .iter()
            .flatten()
            .find(|op| op.first <= n && n <= op.last);
        Ok(Some(kept.map_or(Outcome::EXPIRED, |op| op.outcome)))
    }

    /// The requests the next operation serves, or `None`.
    pub fn begin(&self) -> Option<(u32, u32)> {
        (self.issued != self.applied).then(|| (self.applied.wrapping_add(1), self.issued))
    }

    /// Publish the operation that served `begin`'s requests.
    pub fn finish(&mut self, op: Op) {
        if self.ops.iter().all(Option::is_some) {
            self.ops.rotate_left(1);
            self.ops[HISTORY - 1] = None;
        }
        if let Some(slot) = self.ops.iter_mut().find(|slot| slot.is_none()) {
            *slot = Some(op);
        }
        self.applied = op.last;
    }
}

/// Where the service's network came from. V1 `status()["source"]`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Source {
    /// The saved selection: `start`, `reconnect` or a trial that saved.
    Saved,
    /// A trial that joined without saving, until the service is replaced.
    Once,
    /// A trial still joining.
    Trial,
}

/// V1 trial modes.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Mode {
    /// Join once: nothing is written.
    Once,
    /// Join & save: saved and selected once the link has an address.
    Saved,
}

/// V1 trial phases.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Phase {
    Joining,
    /// Join once joined; nothing written, by request.
    Connected,
    /// Join & save joined, then saved and selected.
    Saved,
    /// Join & save joined, but the save failed. The link stays up.
    ConnectedNotSaved,
    /// The join failed or timed out; see `failure`.
    Failed,
    /// Cancelled, or replaced by a later join or reconnect.
    Cancelled,
}

impl Phase {
    pub const fn name(self) -> &'static str {
        match self {
            Self::Joining => "joining",
            Self::Connected => "connected",
            Self::Saved => "saved",
            Self::ConnectedNotSaved => "connected-not-saved",
            Self::Failed => "failed",
            Self::Cancelled => "cancelled",
        }
    }
}

/// The current or last trial join. It gives no key.
pub struct Trial {
    n: u32,
    mode: Mode,
    ssid: Ssid,
    /// Dropped, and so erased, when the trial closes.
    key: Option<Key>,
    replace: Option<Ssid>,
    discard: bool,
    phase: Phase,
    failure: Option<Failure>,
    reason: Reason,
    interrupted: u32,
    /// The service's join count right after its join, V1 `t["join"]`.
    join: Option<u32>,
}

impl Trial {
    /// Joining, with an empty name.
    const BLANK: Self = Self {
        n: 0,
        mode: Mode::Once,
        ssid: Ssid::BLANK,
        key: None,
        replace: None,
        discard: false,
        phase: Phase::Joining,
        failure: None,
        reason: Reason::None,
        interrupted: 0,
        join: None,
    };

    /// 1 for the first trial since boot.
    pub fn n(&self) -> u32 {
        self.n
    }

    pub fn mode(&self) -> Mode {
        self.mode
    }

    /// For the screen only.
    pub fn ssid(&self) -> &Ssid {
        &self.ssid
    }

    pub fn phase(&self) -> Phase {
        self.phase
    }

    pub fn failure(&self) -> Option<Failure> {
        self.failure
    }

    pub fn reason(&self) -> Reason {
        self.reason
    }

    /// Transfers its start ended with `ERR_LINK`.
    pub fn interrupted(&self) -> u32 {
        self.interrupted
    }

    /// Whether the key is still held: only while joining.
    pub fn holds_key(&self) -> bool {
        self.key.is_some()
    }

    fn close(&mut self, phase: Phase, failure: Option<Failure>, reason: Reason) {
        self.phase = phase;
        self.failure = failure;
        self.reason = reason;
        self.key = None;
    }
}

impl fmt::Debug for Trial {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Trial")
            .field("n", &self.n)
            .field("mode", &self.mode)
            .field("phase", &self.phase)
            .field("failure", &self.failure)
            .field("reason", &self.reason)
            .field("interrupted", &self.interrupted)
            .finish_non_exhaustive()
    }
}

/// A change that did not start. Nothing changed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Refusal {
    /// V1 `ValueError` or a profile error, before anything changed.
    Edit(EditError),
    /// V1 `WifiError` with state `refused`.
    Refused(Reason),
}

impl fmt::Display for Refusal {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Edit(e) => write!(f, "{e}"),
            Self::Refused(reason) => write!(f, "{reason}"),
        }
    }
}

/// What `disable` did. V1 `{"interrupted", "saved", "reason"}`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Disabled {
    pub interrupted: u32,
    /// The next boot stays offline too.
    pub saved: bool,
    pub reason: Reason,
}

/// What `forget_network` and `forget_all` did. V1 `{"summary",
/// "disconnected", "interrupted"}`.
#[derive(Clone, Debug)]
pub struct Forgot {
    pub forgotten: Forgotten,
    pub disconnected: bool,
    pub interrupted: u32,
}

/// An applied change whose file half succeeded or was not needed, but whose
/// transfers could not all be ended. The link is off anyway. V1 raises the
/// exception out of `_go_offline` after its `finally`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum OfflineError {
    Refused(Refusal),
    /// `ending transfers` raised. The radio was left and the link is off.
    Raised(Raised),
}

impl From<Refusal> for OfflineError {
    fn from(refusal: Refusal) -> Self {
        Self::Refused(refusal)
    }
}

/// The arguments of `join_network`.
#[derive(Copy, Clone, Debug)]
pub struct JoinArgs<'a> {
    pub ssid: &'a [u8],
    pub key: &'a [u8],
    /// Join & save instead of Join once.
    pub save: bool,
    /// The saved network to replace when four are saved.
    pub replace: Option<&'a [u8]>,
    /// The wearer confirmed replacing a malformed file.
    pub discard_malformed: bool,
    /// 0 for the default deadline.
    pub timeout_ms: u32,
}

/// `zeniba_wifi`'s module state, without the profiles: V1 `_s["trial"]`,
/// `_s["trials"]`, `_s["live"]` and the queue.
#[derive(Debug, Default)]
pub struct Wifi {
    trial: Option<Trial>,
    trials: u32,
    live: Option<Source>,
    pub queue: Queue,
}

fn system_svc<S: Service + ?Sized>(svc: Option<&mut S>) -> Result<&mut S, Refusal> {
    let svc = svc.ok_or(Refusal::Refused(Reason::Fixed(NO_SERVICE)))?;
    if !svc.system() {
        return Err(Refusal::Refused(Reason::Fixed(NOT_SYSTEM)));
    }
    Ok(svc)
}

/// V1 `_offline_svc`: the service if attached, after checking the caller.
fn offline_svc<S: Service + ?Sized>(svc: Option<&mut S>) -> Result<Option<&mut S>, Refusal> {
    match svc {
        Some(svc) if !svc.system() => Err(Refusal::Refused(Reason::Fixed(NOT_SYSTEM))),
        svc => Ok(svc),
    }
}

impl Wifi {
    pub const fn new() -> Self {
        Self {
            trial: None,
            trials: 0,
            live: None,
            queue: Queue::new(),
        }
    }

    /// V1 `trial()`: the current or last trial, `None` before the first.
    pub fn trial(&self) -> Option<&Trial> {
        self.trial.as_ref()
    }

    /// V1 `_s["live"]`.
    pub fn source(&self) -> Option<Source> {
        self.live
    }

    fn cancel_trial(&mut self, reason: &'static str) {
        if let Some(t) = &mut self.trial
            && t.phase == Phase::Joining
        {
            t.close(Phase::Cancelled, None, Reason::Fixed(reason));
        }
    }

    /// V1 `attach`: a new service starts from the saved settings, so a trial
    /// or a Join once session ends here.
    pub fn attach(&mut self) {
        self.cancel_trial("network service replaced");
        self.live = None;
    }

    /// V1 `start`: configure the service from the selection of the last
    /// load and join. `Ok(false)` when none is selected.
    pub fn start<S: Service + ?Sized>(
        &mut self,
        svc: Option<&mut S>,
        profiles: &Profiles,
    ) -> Result<bool, Reason> {
        let svc = svc.ok_or(Reason::Fixed(NO_SERVICE))?;
        let Some(network) = profiles.selected() else {
            return Ok(false);
        };
        svc.configure(Some((network.ssid(), network.key())))
            .map_err(|e| Reason::Raised(Step::Configure, e))?;
        svc.join(JOIN_TIMEOUT_MS, false)
            .map_err(|e| Reason::Raised(Step::Join, e))?;
        self.live = Some(Source::Saved);
        Ok(true)
    }

    /// V1 `reconnect()` from system code, and `_run`: reread the file, end
    /// every live transfer, leave and join the selected network, or turn the
    /// link off when none is selected.
    pub fn reconnect<S: Service + ?Sized>(
        &mut self,
        svc: Option<&mut S>,
        profiles: &mut Profiles,
        volume: &mut impl Volume,
    ) -> Outcome {
        let Some(svc) = svc else {
            return Outcome::refused(Reason::Fixed(NO_SERVICE));
        };
        if !svc.system() {
            return Outcome::refused(Reason::Fixed(RECONNECT_NOT_SYSTEM));
        }
        let summary = profiles.load(volume);
        if !matches!(summary.state(), State::Ok | State::Absent) {
            return Outcome::refused(Reason::Settings(summary.state(), summary.reason()));
        }
        self.cancel_trial("replaced by a reconnect");
        self.live = None;
        let mut ended = 0;
        let mut step = Step::EndingTransfers;
        let mut run = |svc: &mut S, step: &mut Step| -> Result<Applied, Raised> {
            svc.interrupt(&mut ended)?;
            *step = Step::Leave;
            svc.leave()?;
            let Some(network) = profiles.selected() else {
                svc.off();
                return Ok(Applied::Off);
            };
            *step = Step::Configure;
            svc.configure(Some((network.ssid(), network.key())))?;
            *step = Step::Join;
            svc.join(JOIN_TIMEOUT_MS, false)?;
            Ok(Applied::Joining)
        };
        match run(svc, &mut step) {
            Ok(state) => {
                if state == Applied::Joining {
                    self.live = Some(Source::Saved);
                }
                Outcome {
                    state,
                    interrupted: ended,
                    reason: Reason::None,
                }
            }
            Err(e) => {
                // Transfers already ended keep their one END. Leave again and
                // mark the link failed, so another reconnect starts from a
                // known state.
                let _ = svc.leave();
                svc.fail(false);
                Outcome {
                    state: Applied::Failed,
                    interrupted: ended,
                    reason: Reason::Raised(step, e),
                }
            }
        }
    }

    /// A guest's `Facade.reconnect()`. V1 `_request`.
    pub fn request(&mut self) -> u32 {
        self.queue.request()
    }

    /// A guest's `Facade.result(n)`. V1 `_result`.
    pub fn result(&self, n: u32) -> Result<Option<Outcome>, NoSuchRequest> {
        self.queue.result(n)
    }

    /// V1 `poll`: finish a trial whose link came up or failed, then serve
    /// every queued reconnect request with one operation. Returns that
    /// operation, or `None` when nothing was queued.
    pub fn poll<S: Service + ?Sized>(
        &mut self,
        mut svc: Option<&mut S>,
        profiles: &mut Profiles,
        volume: &mut impl Volume,
    ) -> Option<Op> {
        self.poll_trial(svc.as_deref_mut(), profiles, volume);
        let (first, last) = self.queue.begin()?;
        let outcome = self.reconnect(svc, profiles, volume);
        let op = Op {
            first,
            last,
            outcome,
        };
        self.queue.finish(op);
        Some(op)
    }

    /// V1 `join_network`: start one join with credentials that need not be
    /// saved. Returns the new trial; `poll` finishes it. Once the attempt has
    /// started nothing is refused: a failure shows in the trial.
    pub fn join_network<S: Service + ?Sized>(
        &mut self,
        svc: Option<&mut S>,
        profiles: &mut Profiles,
        volume: &mut impl Volume,
        args: JoinArgs<'_>,
    ) -> Result<&Trial, Refusal> {
        Ssid::check(args.ssid).map_err(invalid)?;
        Key::check(args.key).map_err(invalid)?;
        let svc = system_svc(svc)?;
        if args.save {
            profiles
                .check_join(
                    volume,
                    args.ssid,
                    args.key,
                    args.replace,
                    args.discard_malformed,
                )
                .map_err(Refusal::Edit)?;
        }
        self.cancel_trial("replaced by a new join");
        self.trials = self.trials.wrapping_add(1);
        self.live = Some(Source::Trial);
        // Nothing below refuses, so the new trial takes the place of the old
        // one now. Its key goes straight there and not over the stack.
        let t = self.trial.insert(Trial::BLANK);
        t.n = self.trials;
        t.mode = if args.save { Mode::Saved } else { Mode::Once };
        t.ssid.set(args.ssid);
        t.key.insert(Key::BLANK).set(args.key);
        // Only a saved trial uses it, and its plan check passed, so a name
        // that is not a valid SSID never reaches here with `save`.
        t.replace = args.replace.and_then(|r| Ssid::new(r).ok());
        t.discard = args.discard_malformed;
        let mut ended = 0;
        let mut step = Step::EndingTransfers;
        let timeout_ms = if args.timeout_ms == 0 {
            JOIN_TIMEOUT_MS
        } else {
            args.timeout_ms
        };
        let started = (|| {
            svc.interrupt(&mut ended)?;
            step = Step::Leave;
            svc.leave()?;
            step = Step::Configure;
            svc.configure(t.key.as_ref().map(|key| (&t.ssid, key)))?;
            step = Step::Join;
            svc.join(timeout_ms, true)?;
            Ok::<(), Raised>(())
        })();
        match started {
            Ok(()) => t.join = Some(svc.joins()),
            Err(e) => {
                let _ = svc.leave();
                let _ = svc.configure(None);
                svc.fail(true);
                self.live = None;
                t.close(Phase::Failed, Some(Failure::Radio), Reason::Raised(step, e));
            }
        }
        t.interrupted = ended;
        Ok(t)
    }

    /// V1 `_poll_trial`.
    fn poll_trial<S: Service + ?Sized>(
        &mut self,
        svc: Option<&mut S>,
        profiles: &mut Profiles,
        volume: &mut impl Volume,
    ) {
        let Some(t) = &mut self.trial else {
            return;
        };
        if t.phase != Phase::Joining {
            return;
        }
        let Some(svc) = svc
            .filter(|svc| Some(svc.joins()) == t.join && svc.network() == Some(t.ssid.as_bytes()))
        else {
            t.close(
                Phase::Cancelled,
                None,
                Reason::Fixed("another join replaced it"),
            );
            return;
        };
        match svc.link() {
            Link::Up => match t.mode {
                Mode::Saved => {
                    // The key is held while joining.
                    let key = t.key.as_ref().map_or(&[][..], Key::secret);
                    let replace = t.replace.as_ref().map(Ssid::as_bytes);
                    match profiles.save_joined(volume, t.ssid.as_bytes(), key, replace, t.discard) {
                        Ok(_) => {
                            self.live = Some(Source::Saved);
                            t.close(Phase::Saved, None, Reason::None);
                        }
                        Err(e) => {
                            self.live = Some(Source::Once);
                            t.close(Phase::ConnectedNotSaved, None, Reason::Save(e));
                        }
                    }
                }
                Mode::Once => {
                    self.live = Some(Source::Once);
                    t.close(Phase::Connected, None, Reason::None);
                }
            },
            Link::Failed => {
                // The service left the radio and does not retry a single
                // attempt.
                let failure = svc.failure().unwrap_or(Failure::Join);
                let _ = svc.configure(None);
                self.live = None;
                t.close(Phase::Failed, Some(failure), Reason::None);
            }
            Link::Off => {
                let _ = svc.configure(None);
                self.live = None;
                t.close(
                    Phase::Cancelled,
                    None,
                    Reason::Fixed("network service stopped"),
                );
            }
            Link::Joining | Link::Lost => {}
        }
    }

    /// V1 `cancel_join`: end a trial that is still joining, leave the radio,
    /// drop its credentials and turn the link off. No retry, no fallback.
    pub fn cancel_join<S: Service + ?Sized>(
        &mut self,
        svc: Option<&mut S>,
    ) -> Result<Option<&Trial>, Refusal> {
        if self.trial.as_ref().map(Trial::phase) != Some(Phase::Joining) {
            return Ok(self.trial.as_ref());
        }
        let svc = system_svc(svc)?;
        let _ = svc.leave();
        let _ = svc.configure(None);
        svc.off();
        self.live = None;
        if let Some(t) = &mut self.trial {
            t.close(Phase::Cancelled, None, Reason::Fixed("cancelled"));
        }
        Ok(self.trial.as_ref())
    }

    /// V1 `_go_offline`. The link is off when it returns, also on error.
    fn go_offline<S: Service + ?Sized>(&mut self, svc: &mut S) -> Result<u32, Raised> {
        self.cancel_trial("the network was turned off");
        let mut ended = 0;
        let result = svc.interrupt(&mut ended);
        let _ = svc.leave();
        let _ = svc.configure(None);
        svc.off();
        self.live = None;
        result.map(|()| ended)
    }

    /// V1 `disable`: select no network in the file, then end every live
    /// transfer, leave and turn the link off. The radio goes off even when
    /// the file could not be written; `saved` and `reason` say so.
    pub fn disable<S: Service + ?Sized>(
        &mut self,
        svc: Option<&mut S>,
        profiles: &mut Profiles,
        volume: &mut impl Volume,
    ) -> Result<Disabled, OfflineError> {
        let svc = offline_svc(svc)?;
        let (saved, reason) = match profiles.disable(volume) {
            Ok(_) => (true, Reason::None),
            Err(EditError::Unreadable) => (false, Reason::Fixed("saved settings unreadable")),
            Err(e) => (false, Reason::Save(e)),
        };
        let interrupted = match svc {
            Some(svc) => self.go_offline(svc).map_err(OfflineError::Raised)?,
            None => 0,
        };
        Ok(Disabled {
            interrupted,
            saved,
            reason,
        })
    }

    /// V1 `_forget_applied`.
    fn forget_applied<S: Service + ?Sized>(
        &mut self,
        svc: Option<&mut S>,
        forgotten: Forgotten,
    ) -> Result<Forgot, OfflineError> {
        let live = svc.filter(|svc| svc.network().is_some_and(|n| forgotten.gone.contains(n)));
        let (disconnected, interrupted) = match live {
            Some(svc) => (true, self.go_offline(svc).map_err(OfflineError::Raised)?),
            None => (false, 0),
        };
        Ok(Forgot {
            forgotten,
            disconnected,
            interrupted,
        })
    }

    /// V1 `forget_network`: forget one network (strict) and, if the service
    /// is configured for it, go offline with no fallback.
    pub fn forget_network<S: Service + ?Sized>(
        &mut self,
        svc: Option<&mut S>,
        profiles: &mut Profiles,
        volume: &mut impl Volume,
        ssid: &[u8],
    ) -> Result<Forgot, OfflineError> {
        let svc = offline_svc(svc)?;
        let forgotten = profiles
            .forget_network(volume, ssid)
            .map_err(Refusal::Edit)?;
        self.forget_applied(svc, forgotten)
    }

    /// V1 `forget_all`: forget every network after the wearer confirmed and,
    /// if the service is configured for one of them, go offline.
    pub fn forget_all<S: Service + ?Sized>(
        &mut self,
        svc: Option<&mut S>,
        profiles: &mut Profiles,
        volume: &mut impl Volume,
        confirm: bool,
    ) -> Result<Forgot, OfflineError> {
        if !confirm {
            return Err(Refusal::Edit(EditError::NotConfirmed).into());
        }
        let svc = offline_svc(svc)?;
        let forgotten = profiles.forget_all(volume, true).map_err(Refusal::Edit)?;
        self.forget_applied(svc, forgotten)
    }
}

fn invalid(problem: NetworkProblem) -> Refusal {
    Refusal::Edit(EditError::Invalid(problem))
}

#[cfg(test)]
mod tests {
    //! A fake service over the real [`Station`] with a scripted driver, and a
    //! small in-memory volume. Test names follow the sections of V1's SET03
    //! fixture `experiment/netconfig/test/wifi_trial.py`, the S06 reconnect
    //! fixture `wifi_network.py` and `docs/network-config.md`. All SSIDs and
    //! keys are synthetic.

    use super::*;
    use crate::net::profile_codec::{Scratch, decode};
    use crate::net::profile_store::{Name, VfsError};
    use crate::net::station::{
        Input, JoinRequest, Observation, RadioAction, Reading, Refused, Station,
    };
    use std::boxed::Box;
    use std::format;
    use std::string::{String, ToString};
    use std::vec::Vec;

    const A: (&[u8], &[u8]) = (b"lab-a", b"synthetic-key-a");
    const B: (&[u8], &[u8]) = (b"lab-b", b"synthetic-key-b");
    const C: (&[u8], &[u8]) = (b"lab-c", b"");
    const D: (&[u8], &[u8]) = (b"lab-d", b"synthetic-key-d");
    const E: (&[u8], &[u8]) = (b"lab-e", b"synthetic-key-e");
    const WRONG: &[u8] = b"synthetic-wrong-9";
    const MALFORMED: &[u8] = br#"{"v":2,"networks":[]}"#;
    const EIO: Raised = Raised {
        kind: "OSError",
        errno: Some(5),
    };

    // ---- the volume ----

    struct Vol {
        files: [Option<Vec<u8>>; 2],
        state: Option<&'static str>,
        /// Fail every read of `wifi.json`.
        unreadable: bool,
        /// Fail the next write.
        fail_write: bool,
        writes: usize,
    }

    impl Vol {
        fn mount(file: Option<&[u8]>, temp: Option<&[u8]>) -> Self {
            Self {
                files: [file.map(<[u8]>::to_vec), temp.map(<[u8]>::to_vec)],
                state: None,
                unreadable: false,
                fail_write: false,
                writes: 0,
            }
        }

        fn with(selected: Option<&[u8]>, nets: &[(&[u8], &[u8])]) -> Self {
            Self::mount(Some(json(selected, nets).as_bytes()), None)
        }

        /// (selected, names) of `wifi.json`.
        fn saved(&self) -> (Option<Vec<u8>>, Vec<Vec<u8>>) {
            let data = self.files[0].as_ref().expect("wifi.json");
            let record = decode(data, &mut Scratch::new()).expect("valid");
            (
                record.selected().map(|n| n.ssid().as_bytes().to_vec()),
                record
                    .networks()
                    .map(|n| n.ssid().as_bytes().to_vec())
                    .collect(),
            )
        }
    }

    fn slot(name: Name) -> usize {
        match name {
            Name::File => 0,
            Name::Temp => 1,
        }
    }

    impl Volume for Vol {
        fn unavailable(&self) -> Option<&'static str> {
            self.state
        }
        fn begin(&mut self) -> Result<(), VfsError> {
            Ok(())
        }
        fn end(&mut self) {}
        fn read(&mut self, name: Name, buf: &mut [u8]) -> Result<usize, VfsError> {
            if self.unreadable && name == Name::File {
                return Err(VfsError::Io);
            }
            let data = self.files[slot(name)].as_ref().ok_or(VfsError::NotFound)?;
            let len = data.len().min(buf.len());
            buf[..len].copy_from_slice(&data[..len]);
            Ok(len)
        }
        fn write(&mut self, name: Name, data: &[u8]) -> Result<(), VfsError> {
            if core::mem::take(&mut self.fail_write) {
                return Err(VfsError::Io);
            }
            self.writes += 1;
            self.files[slot(name)] = Some(data.to_vec());
            Ok(())
        }
        fn rename(&mut self, from: Name, to: Name) -> Result<(), VfsError> {
            self.writes += 1;
            let data = self.files[slot(from)].take().ok_or(VfsError::NotFound)?;
            self.files[slot(to)] = Some(data);
            Ok(())
        }
    }

    fn json(selected: Option<&[u8]>, nets: &[(&[u8], &[u8])]) -> String {
        let s = |b: &[u8]| String::from_utf8(b.to_vec()).unwrap();
        let nets: Vec<String> = nets
            .iter()
            .map(|(n, k)| format!(r#"{{"ssid":"{}","key":"{}"}}"#, s(n), s(k)))
            .collect();
        let sel = selected.map_or("null".into(), |n| format!(r#""{}""#, s(n)));
        format!(
            r#"{{"v":1,"selected":{sel},"networks":[{}]}}"#,
            nets.join(",")
        )
    }

    // ---- the service ----

    /// V1's service over a scripted driver. An access point in `aps` answers
    /// a join with its key at once; a wrong key reads -3, an unknown name -2.
    struct Svc {
        st: Station,
        now: u32,
        system: bool,
        aps: Vec<(&'static [u8], &'static [u8])>,
        /// Joins never answer.
        silent: bool,
        /// Associates without an address.
        noip: bool,
        up: bool,
        status: i8,
        config: Option<(Vec<u8>, Vec<u8>)>,
        /// The network the driver is associated with.
        on: Option<Vec<u8>>,
        /// Transfers of live owners and of stopped ones.
        live: u32,
        stopped: u32,
        /// Transfers ended with ERR_LINK and LINK_RECONNECT.
        ended: u32,
        /// The next call of this name raises.
        raise: Option<&'static str>,
        /// Driver joins, by SSID.
        joined: Vec<Vec<u8>>,
    }

    impl Svc {
        fn new() -> Box<Self> {
            Box::new(Self {
                st: Station::new(0, 0, 0),
                now: 0,
                system: true,
                aps: std::vec![A, B, C, E],
                silent: false,
                noip: false,
                up: false,
                status: 0,
                config: None,
                on: None,
                live: 0,
                stopped: 0,
                ended: 0,
                raise: None,
                joined: Vec::new(),
            })
        }

        fn raises(&mut self, name: &'static str) -> bool {
            if self.raise == Some(name) {
                self.raise = None;
                return true;
            }
            false
        }

        fn reading(&self) -> Reading {
            if self.up {
                return Reading::Up;
            }
            match self.status {
                1 => Reading::Joining,
                2 => Reading::NoAddress,
                -2 => Reading::NotFound,
                -3 => Reading::Rejected,
                _ => Reading::Idle,
            }
        }

        fn driver_leave(&mut self) {
            self.up = false;
            self.on = None;
            self.status = 0;
        }

        fn driver_join(&mut self) {
            let (ssid, key) = self.config.clone().expect("configured");
            self.joined.push(ssid.clone());
            self.up = false;
            self.status = match self.aps.iter().find(|ap| ap.0 == ssid.as_slice()) {
                _ if self.silent => 1,
                None => -2,
                Some(ap) if ap.1 != key.as_slice() => -3,
                Some(_) if self.noip => 2,
                Some(_) => {
                    self.up = true;
                    self.on = Some(ssid);
                    3
                }
            };
        }

        fn run(&mut self, action: RadioAction) {
            match action {
                RadioAction::None => {}
                RadioAction::Leave => self.driver_leave(),
                RadioAction::Join => self.driver_join(),
                RadioAction::Rejoin => {
                    self.driver_leave();
                    self.driver_join();
                }
            }
        }

        fn input(&mut self, input: Input) {
            let action = self.st.step(self.now, input);
            self.run(action);
        }

        /// V1 `svc.poll()` after `ms` passed.
        fn poll(&mut self, ms: u32) {
            self.now = self.now.wrapping_add(ms);
            let reading = self.reading();
            self.input(Input::Observe(Observation {
                reading,
                refused: Refused::None,
            }));
        }

        /// The access point goes away.
        fn drop_link(&mut self) {
            self.up = false;
            self.on = None;
            self.status = 0;
        }

        fn cause(&self) -> u8 {
            self.st.link().cause
        }
    }

    impl Service for Svc {
        fn system(&self) -> bool {
            self.system
        }
        fn interrupt(&mut self, ended: &mut u32) -> Result<(), Raised> {
            self.stopped = 0;
            while self.live > 0 {
                self.live -= 1;
                self.ended += 1;
                *ended += 1;
                // Raises part way, after the first transfer ended.
                if self.raises("interrupt") {
                    return Err(EIO);
                }
            }
            Ok(())
        }
        fn leave(&mut self) -> Result<(), Raised> {
            // V1 sets `_left` before the port call that raises.
            let action = self.st.step(self.now, Input::Leave);
            if self.raises("leave") {
                return Err(EIO);
            }
            self.run(action);
            Ok(())
        }
        fn configure(&mut self, network: Option<(&Ssid, &Key)>) -> Result<(), Raised> {
            if self.raises("configure") {
                return Err(EIO);
            }
            self.config = network.map(|(s, k)| (s.as_bytes().to_vec(), k.secret().to_vec()));
            Ok(())
        }
        fn join(&mut self, timeout_ms: u32, once: bool) -> Result<(), Raised> {
            if self.config.is_none() {
                return Err(Raised {
                    kind: "NetError",
                    errno: None,
                });
            }
            let reads_up = self.up;
            let action = self.st.step(
                self.now,
                Input::Join(JoinRequest {
                    timeout_ms,
                    once,
                    reads_up,
                }),
            );
            if self.raises("join") {
                let observation = Observation {
                    reading: self.reading(),
                    refused: Refused::Join,
                };
                let next = self.st.step(self.now, Input::Observe(observation));
                self.run(next);
                return Err(EIO);
            }
            self.run(action);
            Ok(())
        }
        fn off(&mut self) {
            self.input(Input::Off);
        }
        fn fail(&mut self, radio: bool) {
            self.input(Input::Fail(radio.then_some(Failure::Radio)));
        }
        fn link(&self) -> Link {
            use crate::net::abi::{
                LINK_PHASE_DOWN, LINK_PHASE_FAILED, LINK_PHASE_LOST, LINK_PHASE_STARTING,
            };
            match self.st.link().phase {
                LINK_PHASE_DOWN => Link::Off,
                LINK_PHASE_STARTING => Link::Joining,
                LINK_PHASE_LOST => Link::Lost,
                LINK_PHASE_FAILED => Link::Failed,
                _ => Link::Up,
            }
        }
        fn joins(&self) -> u32 {
            self.st.counters().joins
        }
        fn network(&self) -> Option<&[u8]> {
            self.config.as_ref().map(|c| c.0.as_slice())
        }
        fn failure(&self) -> Option<Failure> {
            self.st.failure()
        }
    }

    // ---- the rig ----

    struct Rig {
        wifi: Wifi,
        p: Box<Profiles>,
        v: Vol,
        svc: Box<Svc>,
    }

    impl Rig {
        /// Network A saved and joined by `start`, as at boot.
        fn booted() -> Self {
            let mut rig = Self::with(Vol::with(Some(A.0), &[A]));
            assert_eq!(rig.start(), Ok(true));
            rig.pump(100);
            assert_eq!(rig.svc.link(), Link::Up);
            rig
        }

        fn with(v: Vol) -> Self {
            let mut rig = Self {
                wifi: Wifi::new(),
                p: Box::new(Profiles::new()),
                v,
                svc: Svc::new(),
            };
            rig.p.load(&mut rig.v);
            rig.wifi.attach();
            rig
        }

        fn start(&mut self) -> Result<bool, Reason> {
            self.wifi.start(Some(&mut *self.svc), &self.p)
        }

        /// The shell loop: the service's poll, then `zeniba_wifi.poll()`,
        /// every 10 ms.
        fn pump(&mut self, ms: u32) -> Option<Op> {
            let mut last = None;
            for _ in 0..ms / 10 {
                self.svc.poll(10);
                if let Some(op) = self.poll() {
                    last = Some(op);
                }
            }
            last
        }

        fn poll(&mut self) -> Option<Op> {
            self.wifi
                .poll(Some(&mut *self.svc), &mut self.p, &mut self.v)
        }

        fn join(&mut self, args: JoinArgs<'_>) -> Result<(Phase, u32), Refusal> {
            self.wifi
                .join_network(Some(&mut *self.svc), &mut self.p, &mut self.v, args)
                .map(|t| (t.phase(), t.interrupted()))
        }

        fn join_once(&mut self, net: (&[u8], &[u8])) -> Result<(Phase, u32), Refusal> {
            self.join(args(net, false))
        }

        fn reconnect(&mut self) -> Outcome {
            self.wifi
                .reconnect(Some(&mut *self.svc), &mut self.p, &mut self.v)
        }

        fn trial(&self) -> &Trial {
            self.wifi.trial().expect("a trial")
        }

        fn phase(&self) -> Phase {
            self.trial().phase()
        }

        fn finish_trial(&mut self) {
            for _ in 0..4000 {
                if self.phase() != Phase::Joining {
                    return;
                }
                self.pump(10);
            }
            panic!("the trial did not end");
        }

        /// V1 `no_retry`: past the first pause nothing joins.
        fn no_retry(&mut self) {
            let n = self.svc.joined.len();
            self.pump(7000);
            assert_eq!(self.svc.joined.len(), n, "no automatic retry");
            assert!(self.svc.on.is_none());
        }
    }

    fn args<'a>(net: (&'a [u8], &'a [u8]), save: bool) -> JoinArgs<'a> {
        JoinArgs {
            ssid: net.0,
            key: net.1,
            save,
            replace: None,
            discard_malformed: false,
            timeout_ms: 0,
        }
    }

    fn text(reason: Reason) -> String {
        reason.to_string()
    }

    // ---- boot ----

    #[test]
    fn start_joins_the_saved_selection() {
        let rig = Rig::booted();
        assert_eq!(rig.wifi.source(), Some(Source::Saved));
        assert_eq!(rig.svc.on.as_deref(), Some(A.0));
        assert!(rig.wifi.trial().is_none());
        // Nothing selected: no join.
        let mut rig = Rig::with(Vol::with(None, &[A]));
        assert_eq!(rig.start(), Ok(false));
        assert!(rig.svc.joined.is_empty());
        assert_eq!(rig.wifi.source(), None);
        // No service.
        assert_eq!(
            rig.wifi.start(None::<&mut Svc>, &rig.p).map_err(text),
            Err("no network service attached".into())
        );
    }

    // ---- guest context, bad arguments ----

    #[test]
    fn guest_and_bad_arguments_are_refused_and_change_nothing() {
        let mut rig = Rig::booted();
        rig.svc.live = 1;
        rig.svc.system = false;
        let refused = |r: Result<(Phase, u32), Refusal>| r.map_err(|e| e.to_string());
        assert_eq!(
            refused(rig.join_once(B)),
            Err("network changes run in system code".into())
        );
        // The key is checked before the caller.
        assert_eq!(
            refused(rig.join_once((B.0, b"short"))),
            Err("key is not empty, 8 to 63 printable ASCII characters or 64 hex digits".into())
        );
        let out = rig.reconnect();
        assert_eq!(out.state, Applied::Refused);
        assert_eq!(text(out.reason), "reconnect runs in system code");
        assert!(matches!(
            rig.wifi
                .disable(Some(&mut *rig.svc), &mut rig.p, &mut rig.v),
            Err(OfflineError::Refused(Refusal::Refused(_)))
        ));
        assert!(matches!(
            rig.wifi
                .forget_network(Some(&mut *rig.svc), &mut rig.p, &mut rig.v, A.0),
            Err(OfflineError::Refused(Refusal::Refused(_)))
        ));
        // Confirmation comes first, as in V1.
        assert!(matches!(
            rig.wifi
                .forget_all(Some(&mut *rig.svc), &mut rig.p, &mut rig.v, false),
            Err(OfflineError::Refused(Refusal::Edit(
                EditError::NotConfirmed
            )))
        ));
        rig.svc.system = true;
        // Without a service.
        assert!(matches!(
            rig.wifi
                .join_network(None::<&mut Svc>, &mut rig.p, &mut rig.v, args(B, false)),
            Err(Refusal::Refused(Reason::Fixed(
                "no network service attached"
            )))
        ));
        assert_eq!(
            text(
                rig.wifi
                    .reconnect(None::<&mut Svc>, &mut rig.p, &mut rig.v)
                    .reason
            ),
            "no network service attached"
        );
        assert_eq!(rig.svc.link(), Link::Up);
        assert_eq!((rig.svc.live, rig.svc.ended, rig.v.writes), (1, 0, 0));
        assert!(rig.wifi.trial().is_none());
    }

    // ---- Join once with a wrong key: one attempt, then off ----

    #[test]
    fn join_once_wrong_key_fails_once_and_drops_the_credentials() {
        let mut rig = Rig::booted();
        rig.svc.live = 1;
        rig.svc.stopped = 1;
        let joins = rig.svc.joined.len();
        assert_eq!(rig.join_once((B.0, WRONG)), Ok((Phase::Joining, 1)));
        assert_eq!(rig.trial().mode(), Mode::Once);
        assert!(rig.trial().holds_key());
        assert_eq!(rig.wifi.source(), Some(Source::Trial));
        assert_eq!(
            rig.svc.stopped, 0,
            "a stopped owner's transfer ends silently"
        );
        rig.finish_trial();
        let t = rig.trial();
        assert_eq!(
            (t.phase(), t.failure()),
            (Phase::Failed, Some(Failure::Rejected))
        );
        assert!(!t.holds_key());
        assert_eq!(t.interrupted(), 1);
        assert_eq!(rig.svc.link(), Link::Failed);
        assert_eq!(rig.svc.network(), None);
        assert_eq!(rig.wifi.source(), None);
        assert_eq!(rig.svc.joined.len(), joins + 1);
        assert_eq!(rig.v.writes, 0);
        rig.no_retry();
    }

    // ---- not found, timeout, no address ----

    #[test]
    fn not_found_timeout_and_no_address() {
        let mut rig = Rig::booted();
        rig.join_once(D).unwrap();
        rig.finish_trial();
        assert_eq!(rig.trial().failure(), Some(Failure::NotFound));
        rig.no_retry();
        rig.svc.silent = true;
        let mut a = args(E, false);
        a.timeout_ms = 300;
        rig.join(a).unwrap();
        rig.pump(250);
        assert_eq!(rig.phase(), Phase::Joining);
        rig.finish_trial();
        assert_eq!(rig.trial().failure(), Some(Failure::Timeout));
        rig.no_retry();
        rig.svc.silent = false;
        rig.svc.noip = true;
        rig.join(a).unwrap();
        rig.finish_trial();
        assert_eq!(rig.trial().failure(), Some(Failure::NoAddress));
        rig.no_retry();
    }

    #[test]
    fn zero_timeout_is_the_default_deadline() {
        let mut rig = Rig::booted();
        rig.svc.silent = true;
        rig.join_once(E).unwrap();
        rig.pump(JOIN_TIMEOUT_MS - 20);
        assert_eq!(rig.phase(), Phase::Joining);
        rig.pump(40);
        assert_eq!(rig.trial().failure(), Some(Failure::Timeout));
    }

    // ---- cancel ----

    #[test]
    fn cancel_join_turns_the_link_off_with_cause_requested() {
        let mut rig = Rig::booted();
        rig.svc.silent = true;
        rig.svc.live = 1;
        rig.join_once(B).unwrap();
        rig.pump(100);
        let t = rig.wifi.cancel_join(Some(&mut *rig.svc)).unwrap().unwrap();
        assert_eq!(t.phase(), Phase::Cancelled);
        assert_eq!(text(t.reason()), "cancelled");
        assert!(!t.holds_key());
        assert_eq!(rig.svc.link(), Link::Off);
        assert_eq!(rig.svc.cause(), crate::net::abi::LINK_CAUSE_REQUESTED);
        assert_eq!(rig.svc.network(), None);
        assert_eq!(rig.wifi.source(), None);
        rig.svc.silent = false;
        rig.no_retry();
        // A second cancel changes nothing and needs no service.
        let t = rig.wifi.cancel_join(None::<&mut Svc>).unwrap().unwrap();
        assert_eq!(t.phase(), Phase::Cancelled);
        let mut fresh = Wifi::new();
        assert!(fresh.cancel_join(None::<&mut Svc>).unwrap().is_none());
    }

    // ---- Join once succeeds on B ----

    #[test]
    fn join_once_connects_writes_nothing_and_rejoins_after_an_outage() {
        let mut rig = Rig::booted();
        rig.svc.live = 2;
        assert_eq!(rig.join_once(B), Ok((Phase::Joining, 2)));
        rig.finish_trial();
        assert_eq!(rig.phase(), Phase::Connected);
        assert!(!rig.trial().holds_key());
        assert_eq!(rig.wifi.source(), Some(Source::Once));
        assert_eq!(rig.svc.on.as_deref(), Some(B.0));
        assert_eq!(rig.v.writes, 0);
        assert_eq!(rig.v.saved().0.as_deref(), Some(A.0));
        // The session rejoins B after an outage.
        let n = rig.svc.joined.len();
        rig.svc.drop_link();
        rig.pump(6000);
        assert_eq!(rig.svc.joined.len(), n + 1);
        assert_eq!(rig.svc.on.as_deref(), Some(B.0));
        assert_eq!(rig.phase(), Phase::Connected);
        // A new service starts from the saved settings.
        rig.svc = Svc::new();
        rig.wifi.attach();
        assert_eq!(rig.wifi.source(), None);
        assert_eq!(
            rig.phase(),
            Phase::Connected,
            "a closed trial stays as it was"
        );
        assert_eq!(rig.start(), Ok(true));
        rig.pump(20);
        assert_eq!(rig.svc.on.as_deref(), Some(A.0));
    }

    #[test]
    fn attach_cancels_a_joining_trial() {
        let mut rig = Rig::booted();
        rig.svc.silent = true;
        rig.join_once(B).unwrap();
        rig.wifi.attach();
        assert_eq!(rig.phase(), Phase::Cancelled);
        assert_eq!(text(rig.trial().reason()), "network service replaced");
    }

    // ---- Join & save ----

    #[test]
    fn join_and_save_saves_only_after_the_address() {
        let mut rig = Rig::booted();
        let before = rig.v.files.clone();
        rig.join(args((B.0, WRONG), true)).unwrap();
        rig.finish_trial();
        assert_eq!(rig.phase(), Phase::Failed);
        assert_eq!(rig.v.files, before, "a failed Join & save writes nothing");
        rig.svc.noip = true;
        rig.join(args(B, true)).unwrap();
        rig.pump(200);
        assert_eq!(rig.v.files, before, "nothing is saved before the address");
        rig.finish_trial();
        assert_eq!(rig.trial().failure(), Some(Failure::NoAddress));
        assert_eq!(rig.v.files, before, "nor after a join without one");
        rig.svc.noip = false;
        rig.join(args(B, true)).unwrap();
        assert_eq!(rig.v.files, before);
        rig.finish_trial();
        assert_eq!(rig.phase(), Phase::Saved);
        assert_eq!(rig.wifi.source(), Some(Source::Saved));
        assert_eq!(
            rig.v.saved(),
            (Some(B.0.to_vec()), std::vec![A.0.to_vec(), B.0.to_vec()])
        );
        assert_eq!(rig.p.selected().unwrap().key().secret(), B.1);
    }

    #[test]
    fn join_and_save_with_four_saved_names_one_to_replace() {
        let mut rig = Rig::with(Vol::with(Some(A.0), &[A, B, C, D]));
        rig.start().unwrap();
        rig.svc.live = 1;
        let e = rig.join(args(E, true)).unwrap_err();
        assert_eq!(e, Refusal::Edit(EditError::FullNameOne));
        assert_eq!(
            (rig.svc.live, rig.svc.joined.len()),
            (1, 1),
            "nothing changed"
        );
        assert!(rig.wifi.trial().is_none());
        let mut a = args(E, true);
        a.replace = Some(b"lab-x");
        assert_eq!(
            rig.join(a).unwrap_err(),
            Refusal::Edit(EditError::ReplaceNotSaved)
        );
        a.replace = Some(A.0);
        rig.join(a).unwrap();
        rig.finish_trial();
        assert_eq!(rig.phase(), Phase::Saved);
        assert_eq!(
            rig.v.saved(),
            (
                Some(E.0.to_vec()),
                std::vec![E.0.to_vec(), B.0.to_vec(), C.0.to_vec(), D.0.to_vec()]
            )
        );
    }

    #[test]
    fn connected_but_not_saved_keeps_the_link_and_the_file() {
        let mut rig = Rig::booted();
        rig.join(args(B, true)).unwrap();
        rig.v.state = Some("released");
        rig.finish_trial();
        let t = rig.trial();
        assert_eq!(t.phase(), Phase::ConnectedNotSaved);
        assert_eq!(text(t.reason()), "save raised OSError errno 19");
        assert!(!t.holds_key());
        assert_eq!(rig.svc.link(), Link::Up);
        assert_eq!(rig.wifi.source(), Some(Source::Once));
        rig.v.state = None;
        assert_eq!(rig.v.saved().0.as_deref(), Some(A.0));
        // A write that fails, and a file that became full meanwhile.
        let mut rig = Rig::booted();
        rig.join(args(B, true)).unwrap();
        rig.v.fail_write = true;
        rig.finish_trial();
        assert_eq!(text(rig.trial().reason()), "save raised OSError errno 5");
        let mut rig = Rig::booted();
        rig.join(args(B, true)).unwrap();
        rig.v = Vol::with(Some(A.0), &[A, C, D, E]);
        rig.finish_trial();
        assert_eq!(rig.phase(), Phase::ConnectedNotSaved);
        assert_eq!(
            text(rig.trial().reason()),
            "4 networks saved; name one to replace"
        );
    }

    // ---- malformed file ----

    #[test]
    fn malformed_file_needs_the_discard_confirmation() {
        let mut rig = Rig::with(Vol::mount(Some(MALFORMED), None));
        rig.svc.live = 1;
        assert_eq!(
            rig.join(args(B, true)).unwrap_err(),
            Refusal::Edit(EditError::Malformed)
        );
        assert_eq!(rig.svc.live, 1);
        // Join once never reads the file.
        rig.join_once(B).unwrap();
        rig.finish_trial();
        assert_eq!(rig.phase(), Phase::Connected);
        assert_eq!(rig.v.files[0].as_deref(), Some(MALFORMED));
        let mut a = args(E, true);
        a.discard_malformed = true;
        rig.join(a).unwrap();
        rig.finish_trial();
        assert_eq!(rig.phase(), Phase::Saved);
        assert_eq!(rig.v.saved(), (Some(E.0.to_vec()), std::vec![E.0.to_vec()]));
    }

    // ---- a join that raises ----

    #[test]
    fn a_step_that_raises_fails_the_trial_as_radio() {
        for (step, name) in [
            ("interrupt", "ending transfers"),
            ("leave", "leave"),
            ("configure", "configure"),
            ("join", "join"),
        ] {
            let mut rig = Rig::booted();
            rig.svc.live = 2;
            rig.svc.raise = Some(step);
            let (phase, interrupted) = rig.join_once(B).unwrap();
            assert_eq!(phase, Phase::Failed, "{step}");
            let want = if step == "interrupt" { 1 } else { 2 };
            assert_eq!(interrupted, want, "{step}");
            let t = rig.trial();
            assert_eq!(t.failure(), Some(Failure::Radio), "{step}");
            assert_eq!(text(t.reason()), format!("{name} raised OSError errno 5"));
            assert!(!t.holds_key());
            assert_eq!(rig.svc.link(), Link::Failed, "{step}");
            assert_eq!(rig.svc.failure(), Some(Failure::Radio), "{step}");
            assert_eq!(rig.svc.network(), None, "{step}");
            assert_eq!(rig.wifi.source(), None, "{step}");
            rig.no_retry();
        }
    }

    // ---- trials replaced or stopped ----

    #[test]
    fn a_trial_replaced_or_stopped_is_cancelled() {
        // Another join of the service.
        let mut rig = Rig::booted();
        rig.svc.silent = true;
        rig.join_once(B).unwrap();
        rig.svc.join(JOIN_TIMEOUT_MS, false).unwrap();
        rig.poll();
        assert_eq!(rig.phase(), Phase::Cancelled);
        assert_eq!(text(rig.trial().reason()), "another join replaced it");
        // Configured for another network.
        let mut rig = Rig::booted();
        rig.svc.silent = true;
        rig.join_once(B).unwrap();
        rig.svc.config = Some((C.0.to_vec(), C.1.to_vec()));
        rig.poll();
        assert_eq!(text(rig.trial().reason()), "another join replaced it");
        // No service.
        let mut rig = Rig::booted();
        rig.svc.silent = true;
        rig.join_once(B).unwrap();
        rig.wifi.poll(None::<&mut Svc>, &mut rig.p, &mut rig.v);
        assert_eq!(text(rig.trial().reason()), "another join replaced it");
        // The service went off.
        let mut rig = Rig::booted();
        rig.svc.silent = true;
        rig.join(args(B, true)).unwrap();
        rig.svc.input(Input::Shutdown);
        rig.poll();
        assert_eq!(rig.phase(), Phase::Cancelled);
        assert_eq!(text(rig.trial().reason()), "network service stopped");
        assert_eq!(rig.svc.network(), None);
        assert_eq!(rig.v.saved().0.as_deref(), Some(A.0));
        // A new join replaces the old one.
        let mut rig = Rig::booted();
        rig.svc.silent = true;
        rig.join_once(B).unwrap();
        rig.join_once(E).unwrap();
        assert_eq!(rig.trial().n(), 2);
    }

    // ---- reconnect ----

    #[test]
    fn reconnect_replaces_a_trial_and_counts_interrupted_transfers() {
        let mut rig = Rig::booted();
        rig.svc.silent = true;
        rig.join(args(B, true)).unwrap();
        rig.svc.silent = false;
        rig.svc.live = 3;
        rig.svc.stopped = 2;
        let out = rig.reconnect();
        assert_eq!(
            out,
            Outcome {
                state: Applied::Joining,
                interrupted: 3,
                reason: Reason::None
            }
        );
        assert_eq!(rig.phase(), Phase::Cancelled);
        assert_eq!(text(rig.trial().reason()), "replaced by a reconnect");
        assert_eq!(rig.wifi.source(), Some(Source::Saved));
        rig.pump(20);
        assert_eq!(rig.svc.on.as_deref(), Some(A.0));
        assert_eq!(
            rig.v.saved().0.as_deref(),
            Some(A.0),
            "the cancelled trial saved nothing"
        );
        // A reconnect with no transfers ends none.
        assert_eq!(rig.reconnect().interrupted, 0);
    }

    #[test]
    fn reconnect_with_nothing_selected_turns_the_link_off() {
        let mut rig = Rig::booted();
        rig.svc.live = 1;
        rig.v = Vol::with(None, &[A]);
        let out = rig.reconnect();
        assert_eq!((out.state, out.interrupted), (Applied::Off, 1));
        assert_eq!(rig.svc.link(), Link::Off);
        assert_eq!(rig.svc.cause(), crate::net::abi::LINK_CAUSE_REQUESTED);
        assert_eq!(rig.wifi.source(), None);
        rig.no_retry();
        // An absent file is the same.
        rig.v = Vol::mount(None, None);
        assert_eq!(rig.reconnect().state, Applied::Off);
    }

    #[test]
    fn refused_reconnect_changes_nothing() {
        let mut rig = Rig::booted();
        rig.svc.live = 1;
        rig.svc.silent = true;
        rig.join_once(B).unwrap();
        rig.svc.live = 1;
        for (v, reason) in [
            (
                Vol::mount(Some(MALFORMED), None),
                "saved settings malformed: wifi.json: v is not 1",
            ),
            (
                Vol {
                    unreadable: true,
                    ..Vol::with(Some(A.0), &[A])
                },
                "saved settings unreadable: wifi.json unreadable after 3 attempts (OSError)",
            ),
            (
                Vol {
                    state: Some("released"),
                    ..Vol::with(Some(A.0), &[A])
                },
                "saved settings unavailable: public volume released",
            ),
        ] {
            rig.v = v;
            let out = rig.reconnect();
            assert_eq!((out.state, out.interrupted), (Applied::Refused, 0));
            assert_eq!(text(out.reason), reason);
            assert_eq!(rig.svc.live, 1);
            assert_eq!(
                rig.phase(),
                Phase::Joining,
                "a refused reconnect cancels nothing"
            );
        }
    }

    #[test]
    fn failed_reconnect_leaves_the_link_failed_and_not_retried() {
        for (step, name, interrupted) in [
            ("interrupt", "ending transfers", 1),
            ("leave", "leave", 2),
            ("configure", "configure", 2),
            ("join", "join", 2),
        ] {
            let mut rig = Rig::booted();
            rig.svc.live = 2;
            rig.svc.raise = Some(step);
            let out = rig.reconnect();
            assert_eq!(out.state, Applied::Failed, "{step}");
            assert_eq!(text(out.reason), format!("{name} raised OSError errno 5"));
            assert_eq!(out.interrupted, interrupted, "{step}");
            assert_eq!(rig.svc.link(), Link::Failed, "{step}");
            assert_eq!(rig.wifi.source(), None, "{step}");
            rig.no_retry();
            // Another reconnect starts from there and can succeed.
            assert_eq!(rig.reconnect().state, Applied::Joining, "{step}");
            rig.pump(20);
            assert_eq!(rig.svc.link(), Link::Up, "{step}");
        }
    }

    #[test]
    fn a_reconnect_join_that_fails_later_is_retried() {
        let mut rig = Rig::booted();
        rig.svc.aps = std::vec![(A.0, WRONG)];
        rig.reconnect();
        rig.pump(100);
        assert_eq!(rig.svc.link(), Link::Failed);
        let n = rig.svc.joined.len();
        rig.pump(6000);
        assert!(
            rig.svc.joined.len() > n,
            "the service's own schedule retries it"
        );
    }

    // ---- the queue (docs/network-config.md fixture case 9) ----

    #[test]
    fn grouped_requests_share_one_operation() {
        let mut rig = Rig::booted();
        rig.svc.live = 2;
        let a = rig.wifi.request();
        let b = rig.wifi.request();
        assert_eq!((a, b), (1, 2));
        assert_eq!(rig.wifi.result(a), Ok(None));
        let op = rig.poll().unwrap();
        assert_eq!((op.first, op.last), (1, 2));
        let want = Outcome {
            state: Applied::Joining,
            interrupted: 2,
            reason: Reason::None,
        };
        assert_eq!(op.outcome, want);
        assert_eq!(rig.wifi.result(a), Ok(Some(want)));
        assert_eq!(rig.wifi.result(b), Ok(Some(want)));
        assert!(rig.poll().is_none(), "nothing queued, nothing applied");
        assert_eq!(rig.svc.ended, 2, "one operation, each transfer ended once");
        // A refused operation reports refused.
        rig.v = Vol::mount(Some(MALFORMED), None);
        let c = rig.wifi.request();
        rig.poll();
        let out = rig.wifi.result(c).unwrap().unwrap();
        assert_eq!((out.state, out.interrupted), (Applied::Refused, 0));
        assert_eq!(rig.wifi.result(0), Err(NoSuchRequest));
        assert_eq!(rig.wifi.result(4), Err(NoSuchRequest));
        assert_eq!(NoSuchRequest.to_string(), "no such reconnect request");
    }

    #[test]
    fn requests_issued_during_an_operation_wait_for_the_next() {
        let mut q = Queue::new();
        let a = q.request();
        let b = q.request();
        let (first, last) = q.begin().unwrap();
        // Another core issues one while core 0 applies the batch.
        let c = q.request();
        assert_eq!([q.result(a), q.result(b), q.result(c)], [Ok(None); 3]);
        let outcome = Outcome {
            state: Applied::Joining,
            interrupted: 0,
            reason: Reason::None,
        };
        q.finish(Op {
            first,
            last,
            outcome,
        });
        assert_eq!(q.result(a), Ok(Some(outcome)));
        assert_eq!(q.result(b), Ok(Some(outcome)));
        assert_eq!(q.result(c), Ok(None));
        assert_eq!(q.begin(), Some((3, 3)));
    }

    #[test]
    fn four_results_are_kept_then_expired() {
        let mut rig = Rig::booted();
        let mut first = Vec::new();
        for i in 0..6u32 {
            first.push(rig.wifi.request());
            if i == 2 {
                rig.wifi.request();
            }
            rig.poll();
        }
        // Six operations; the batch of op 3 served two requests.
        let expired = Outcome {
            state: Applied::Expired,
            interrupted: 0,
            reason: Reason::None,
        };
        assert_eq!(rig.wifi.result(1), Ok(Some(expired)));
        assert_eq!(rig.wifi.result(2), Ok(Some(expired)));
        for n in 3..=7 {
            assert_eq!(
                rig.wifi.result(n).unwrap().unwrap().state,
                Applied::Joining,
                "{n}"
            );
        }
        assert_eq!(rig.wifi.queue.ops.iter().flatten().count(), HISTORY);
        assert_eq!(first, std::vec![1, 2, 3, 5, 6, 7]);
    }

    // ---- disable ----

    #[test]
    fn disable_writes_then_goes_offline() {
        let mut rig = Rig::booted();
        rig.svc.live = 2;
        let d = rig
            .wifi
            .disable(Some(&mut *rig.svc), &mut rig.p, &mut rig.v)
            .unwrap();
        assert_eq!(
            d,
            Disabled {
                interrupted: 2,
                saved: true,
                reason: Reason::None
            }
        );
        assert_eq!(rig.v.saved(), (None, std::vec![A.0.to_vec()]));
        assert_eq!(rig.svc.link(), Link::Off);
        assert_eq!(rig.svc.cause(), crate::net::abi::LINK_CAUSE_REQUESTED);
        assert_eq!(rig.svc.network(), None);
        rig.no_retry();
    }

    #[test]
    fn disable_leaves_absent_malformed_and_unselected_files_untouched() {
        let unselected = json(None, &[A]);
        for file in [None, Some(MALFORMED), Some(unselected.as_bytes())] {
            let mut rig = Rig::booted();
            rig.v = Vol::mount(file, None);
            let d = rig
                .wifi
                .disable(Some(&mut *rig.svc), &mut rig.p, &mut rig.v)
                .unwrap();
            assert!(d.saved && d.reason.is_empty());
            assert_eq!(rig.v.writes, 0);
            assert_eq!(rig.v.files[0].as_deref(), file);
            assert_eq!(rig.svc.link(), Link::Off);
        }
    }

    #[test]
    fn disable_promotes_a_temporary_only_record() {
        let temp = json(None, &[A, B]);
        let mut rig = Rig::booted();
        rig.v = Vol::mount(None, Some(temp.as_bytes()));
        let d = rig
            .wifi
            .disable(Some(&mut *rig.svc), &mut rig.p, &mut rig.v)
            .unwrap();
        assert!(d.saved);
        assert!(rig.v.files[1].is_none());
        assert_eq!(rig.v.saved(), (None, std::vec![A.0.to_vec(), B.0.to_vec()]));
    }

    #[test]
    fn disable_turns_the_radio_off_despite_a_storage_failure() {
        let cases: [(Vol, &str); 3] = [
            (
                Vol {
                    unreadable: true,
                    ..Vol::with(Some(A.0), &[A])
                },
                "saved settings unreadable",
            ),
            (
                Vol {
                    state: Some("released"),
                    ..Vol::with(Some(A.0), &[A])
                },
                "save raised OSError errno 19",
            ),
            (
                Vol {
                    fail_write: true,
                    ..Vol::with(Some(A.0), &[A])
                },
                "save raised OSError errno 5",
            ),
        ];
        for (v, reason) in cases {
            let mut rig = Rig::booted();
            rig.svc.live = 1;
            rig.v = v;
            let d = rig
                .wifi
                .disable(Some(&mut *rig.svc), &mut rig.p, &mut rig.v)
                .unwrap();
            assert!(!d.saved);
            assert_eq!(text(d.reason), reason);
            assert_eq!(d.interrupted, 1);
            assert_eq!(rig.svc.link(), Link::Off);
            rig.no_retry();
        }
        // Without a service only the file changes.
        let mut wifi = Wifi::new();
        let mut p = Box::new(Profiles::new());
        let mut v = Vol::with(Some(A.0), &[A]);
        let d = wifi.disable(None::<&mut Svc>, &mut p, &mut v).unwrap();
        assert_eq!((d.interrupted, d.saved), (0, true));
        assert_eq!(v.saved().0, None);
    }

    #[test]
    fn disable_cancels_a_trial_and_still_goes_off_when_ending_transfers_raises() {
        let mut rig = Rig::booted();
        rig.svc.silent = true;
        rig.join_once(B).unwrap();
        rig.svc.live = 1;
        rig.svc.raise = Some("interrupt");
        let e = rig
            .wifi
            .disable(Some(&mut *rig.svc), &mut rig.p, &mut rig.v)
            .unwrap_err();
        assert_eq!(e, OfflineError::Raised(EIO));
        assert_eq!(rig.phase(), Phase::Cancelled);
        assert_eq!(text(rig.trial().reason()), "the network was turned off");
        assert_eq!(rig.svc.link(), Link::Off);
        assert_eq!(rig.svc.network(), None);
    }

    // ---- forget ----

    #[test]
    fn forget_network_disconnects_only_the_live_network() {
        let mut rig = Rig::with(Vol::with(Some(A.0), &[A, B]));
        rig.start().unwrap();
        rig.pump(20);
        rig.svc.live = 1;
        let f = rig
            .wifi
            .forget_network(Some(&mut *rig.svc), &mut rig.p, &mut rig.v, B.0)
            .unwrap();
        assert!(!f.disconnected);
        assert_eq!((f.interrupted, rig.svc.live), (0, 1));
        assert_eq!(rig.svc.link(), Link::Up);
        let f = rig
            .wifi
            .forget_network(Some(&mut *rig.svc), &mut rig.p, &mut rig.v, A.0)
            .unwrap();
        assert!(f.disconnected);
        assert_eq!(f.interrupted, 1);
        assert_eq!(rig.svc.link(), Link::Off);
        assert_eq!(rig.v.saved(), (None, std::vec![]));
        rig.no_retry();
        assert!(matches!(
            rig.wifi
                .forget_network(Some(&mut *rig.svc), &mut rig.p, &mut rig.v, A.0),
            Err(OfflineError::Refused(Refusal::Edit(EditError::NotSaved)))
        ));
    }

    #[test]
    fn forget_all_promotes_and_disconnects_a_saved_live_network() {
        let temp = json(Some(A.0), &[A, B]);
        let mut rig = Rig::with(Vol::mount(None, Some(temp.as_bytes())));
        rig.start().unwrap();
        rig.pump(20);
        rig.svc.live = 1;
        let f = rig
            .wifi
            .forget_all(Some(&mut *rig.svc), &mut rig.p, &mut rig.v, true)
            .unwrap();
        assert!(f.disconnected);
        assert_eq!(f.interrupted, 1);
        assert_eq!(f.forgotten.gone.len(), 2);
        assert!(rig.v.files[1].is_none());
        assert_eq!(rig.v.saved(), (None, std::vec![]));
        assert_eq!(rig.svc.link(), Link::Off);
        // A Join once session on a network that was never saved stays.
        let mut rig = Rig::booted();
        rig.join_once(E).unwrap();
        rig.finish_trial();
        let f = rig
            .wifi
            .forget_all(Some(&mut *rig.svc), &mut rig.p, &mut rig.v, true)
            .unwrap();
        assert!(!f.disconnected);
        assert_eq!(rig.svc.link(), Link::Up);
        // A malformed file is replaced after confirmation.
        let mut rig = Rig::with(Vol::mount(Some(MALFORMED), None));
        rig.wifi
            .forget_all(Some(&mut *rig.svc), &mut rig.p, &mut rig.v, true)
            .unwrap();
        assert_eq!(rig.v.saved(), (None, std::vec![]));
    }

    // ---- reasons and redaction ----

    #[test]
    fn reasons_print_v1_text_and_nothing_secret() {
        assert_eq!(text(Reason::None), "");
        assert_eq!(
            text(Reason::Raised(
                Step::Join,
                Raised {
                    kind: "MemoryError",
                    errno: None
                }
            )),
            "join raised MemoryError"
        );
        assert_eq!(
            text(Reason::Save(EditError::Commit(
                crate::net::profile_store::CommitError::Vfs(VfsError::NoMemory)
            ))),
            "save raised MemoryError"
        );
        assert_eq!(
            text(Reason::Save(EditError::Malformed)),
            "saved settings malformed; confirm to replace them"
        );
        let mut rig = Rig::booted();
        rig.join(args(B, true)).unwrap();
        let debug = format!("{:?} {:?}", rig.trial(), rig.wifi);
        for secret in [A.0, A.1, B.0, B.1] {
            let s = String::from_utf8(secret.to_vec()).unwrap();
            assert!(!debug.contains(&s), "{debug}");
        }
        assert_eq!(rig.trial().ssid().as_bytes(), B.0);
        assert_eq!(Phase::ConnectedNotSaved.name(), "connected-not-saved");
        assert_eq!(Applied::Expired.name(), "expired");
    }
}

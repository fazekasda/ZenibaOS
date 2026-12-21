// SPDX-License-Identifier: Apache-2.0
//! The C entry points of the radio rules (plan row N84): `znx_radio_*` over
//! the one [`Radio`] of `net/radio.rs`. Each function converts its records,
//! forwards one call and writes the result. The contract is
//! `firmware/net/radio_rules.h`, which declares the same records and values.
//!
//! Lifetime. The radio starts uninitialized. `znx_radio_init` succeeds once,
//! and every other call before that returns `ZNX_RADIO_E_INVAL` (or 0 for
//! the report and holder reads) and writes no output. After `init` the state
//! lives for the process. A second `init` is refused and changes nothing, so a
//! released claim sequence is never handed out again. A new VM goes through
//! `znx_radio_vm_reset` with an epoch different from the current one.
//!
//! Locking. The table is one [`sync::Cell`]. Each call is atomic on it, but
//! a sequence of calls is not: `configure_check` then the applied change then
//! `configure_commit`, or `check_live` then a read, must run under the
//! caller's exclusive access (core 0), or the caller must check again.
//!
//! Ownership. The owner's slot and generation come from the caller's runtime,
//! and the VM epoch is the one the radio was initialized or reset with.
//! Nothing here takes an SSID, a key or an address, so nothing here logs one.
//!
//! Status results. `ZNX_RADIO_OK` is 0. The refusals are the `ZNR_E_*` values
//! of `firmware/runtime/znet_radio.h`, so the service adapter passes them on.
//! Which refusal a grant gets is decided in `radio.rs`; `radio_rules.h` lists
//! it per call.

use super::sync::Cell;
use crate::net::abi::{
    LINK_CAUSE_REQUESTED, LINK_CAUSE_SHUTDOWN, LINK_MODE_HOTSPOT, LINK_MODE_OFF, LINK_MODE_STATION,
    LINK_PHASE_STOPPING, LinkCause, LinkSnapshot,
};
use crate::net::claim::{ClaimError, Grant};
use crate::net::mode::{
    Abort, Action, ApReport, Event, Interfaces, Outcome, Probe, Refused, Report, Request, Target,
    Torn,
};
use crate::net::radio::Radio;
use crate::net::station::Link;

static RADIO: Cell<Radio> = Cell::new(Radio::uninit());

/// Run `f` on the initialized radio, or return `unready` before `init`.
fn with<R>(unready: R, f: impl FnOnce(&mut Radio) -> R) -> R {
    RADIO.with(|r| if r.is_ready() { f(r) } else { unready })
}

// Status results. These equal ZNR_OK and ZNR_E_* of znet_radio.h.
pub const OK: i32 = 0;
pub const E_BUSY: i32 = -1;
pub const E_PERM: i32 = -2;
pub const E_INVAL: i32 = -3;
pub const E_NOMEM: i32 = -4;

// Probe bits, the caller's reading right before a call.
pub const PROBE_TRAFFIC: u32 = 1;
pub const PROBE_TRIAL: u32 = 2;
pub const PROBE_WRITING: u32 = 4;
pub const PROBE_SCAN_BUSY: u32 = 8;
pub const PROBE_SAVED: u32 = 16;

// Target kinds, as ZNR_TARGET_* of znet_radio.h.
pub const TARGET_OFF: u8 = 0;
pub const TARGET_STATION: u8 = 1;
pub const TARGET_HOTSPOT: u8 = 2;

// Action kinds.
pub const ACT_NONE: u8 = 0;
pub const ACT_RESET_SCAN: u8 = 1;
pub const ACT_RETIRE: u8 = 2;
pub const ACT_STOP_STATION: u8 = 3;
pub const ACT_STOP_AP: u8 = 4;
pub const ACT_CLEAR: u8 = 5;
pub const ACT_START_STATION: u8 = 6;
pub const ACT_START_AP: u8 = 7;
pub const ACT_REBOOT: u8 = 8;

// Event kinds.
pub const EV_SCAN_IDLE: u8 = 1;
pub const EV_RETIRED: u8 = 2;
pub const EV_STOPPED: u8 = 3;
pub const EV_CLEARED: u8 = 4;
pub const EV_STATION_UP: u8 = 5;
pub const EV_STATION_FAILED: u8 = 6;
pub const EV_AP_UP: u8 = 7;
pub const EV_AP_FAILED: u8 = 8;

// Outcomes and abort details of a report.
pub const OUT_READY: u8 = 0;
pub const OUT_ABORTED: u8 = 1;
pub const OUT_FAILED: u8 = 2;
pub const OUT_STOPPED: u8 = 3;
pub const OUT_REBOOT: u8 = 4;
pub const ABORT_SCAN_STALLED: u8 = 0;
pub const ABORT_AUTHORITY: u8 = 1;
pub const ABORT_BUSY: u8 = 2;

/// `znx_radio_grant_t`: the same layout as `znr_grant_t`.
#[repr(C)]
#[derive(Copy, Clone)]
pub struct CGrant {
    pub slot: u8,
    pub takeover: u8,
    pub generation: u32,
    pub sequence: u32,
}

/// `znx_radio_action_t`: the driver work of one call.
#[repr(C)]
#[derive(Copy, Clone)]
pub struct CAction {
    pub kind: u8,
    pub protected: u8,
    pub epoch: u32,
}

/// `znx_radio_event_t`: one driver result, read by its `kind`.
#[repr(C)]
#[derive(Copy, Clone)]
pub struct CEvent {
    pub kind: u8,
    pub station: u8,
    pub ap: u8,
    /// `Stopped`: the driver shows the interface down.
    pub flag: u8,
    /// `ApUp`: the security that came up.
    pub protected: u8,
    /// `ApUp`: the DHCP server is bound to the access point only.
    pub dhcp_ap_only: u8,
    /// `StationFailed` and `ApFailed`: a `ZN_LINK_CAUSE_*` in 1..=9.
    pub cause: u8,
    /// `Cleared`: what the clear still found.
    pub torn_address: u8,
    pub torn_route: u8,
    pub torn_dns: u8,
    pub epoch: u32,
    /// `ApUp`: `dhcp_server_status()`.
    pub dhcp_status: i32,
}

/// `znx_radio_report_t`: the last finished switch.
#[repr(C)]
#[derive(Copy, Clone)]
pub struct CReport {
    pub outcome: u8,
    /// `Aborted`: why. Otherwise 0.
    pub detail: u8,
    /// `Failed`: the cause. Otherwise 0.
    pub cause: u8,
    /// The mode the report leaves the radio in.
    pub mode: u8,
    /// Nonzero when `grant` is set.
    pub has_grant: u8,
    pub grant: CGrant,
}

// The records are shared with the C header. A change to a size or an offset
// must change `radio_rules.h` too; the C ABI test checks both.
const _: () = assert!(core::mem::size_of::<CGrant>() == 12);
const _: () = assert!(core::mem::size_of::<CAction>() == 8);
const _: () = assert!(core::mem::size_of::<CEvent>() == 20);
const _: () = assert!(core::mem::size_of::<CReport>() == 20);

/// A failure cause a driver may report: any `ZN_LINK_CAUSE_*` but NONE.
fn failure_cause(c: u8) -> Option<LinkCause> {
    (c >= 1 && c <= LINK_CAUSE_SHUTDOWN).then_some(c)
}

fn probe_of(bits: u32) -> Probe {
    Probe {
        traffic: bits & PROBE_TRAFFIC != 0,
        trial: bits & PROBE_TRIAL != 0,
        writing: bits & PROBE_WRITING != 0,
        scan_busy: bits & PROBE_SCAN_BUSY != 0,
        saved: bits & PROBE_SAVED != 0,
    }
}

fn target_of(kind: u8, protected: u8) -> Option<Target> {
    match kind {
        TARGET_OFF => Some(Target::Off),
        TARGET_STATION => Some(Target::Station),
        TARGET_HOTSPOT => Some(Target::Hotspot {
            protected: protected != 0,
        }),
        _ => None,
    }
}

fn grant_of(radio: &Radio, g: &CGrant) -> Grant {
    radio.grant(g.slot, g.generation, g.takeover != 0, g.sequence)
}

fn c_grant(g: Grant) -> CGrant {
    CGrant {
        slot: g.owner.slot,
        takeover: g.takeover as u8,
        generation: g.owner.generation,
        sequence: g.sequence,
    }
}

fn status_claim(e: ClaimError) -> i32 {
    match e {
        ClaimError::Busy => E_BUSY,
        ClaimError::NotOwner | ClaimError::Stale => E_PERM,
        ClaimError::Exhausted => E_NOMEM,
    }
}

fn status_refused(r: Refused) -> i32 {
    match r {
        Refused::Claim(e) => status_claim(e),
        Refused::Switching | Refused::Busy => E_BUSY,
        Refused::Invalid => E_INVAL,
        Refused::NoSpace => E_NOMEM,
    }
}

fn c_action(a: Action) -> CAction {
    let (kind, protected, epoch) = match a {
        Action::None => (ACT_NONE, 0, 0),
        Action::ResetScan => (ACT_RESET_SCAN, 0, 0),
        Action::Retire => (ACT_RETIRE, 0, 0),
        Action::StopStation => (ACT_STOP_STATION, 0, 0),
        Action::StopAp => (ACT_STOP_AP, 0, 0),
        Action::Clear { epoch } => (ACT_CLEAR, 0, epoch),
        Action::StartStation { epoch } => (ACT_START_STATION, 0, epoch),
        Action::StartAp { epoch, protected } => (ACT_START_AP, protected as u8, epoch),
        Action::Reboot => (ACT_REBOOT, 0, 0),
    };
    CAction {
        kind,
        protected,
        epoch,
    }
}

/// `None` for an unknown kind or a failure cause outside 1..=9.
fn event_of(e: &CEvent) -> Option<Event> {
    let interfaces = Interfaces {
        station: e.station != 0,
        ap: e.ap != 0,
    };
    Some(match e.kind {
        EV_SCAN_IDLE => Event::ScanIdle,
        EV_RETIRED => Event::Retired,
        EV_STOPPED => Event::Stopped(e.flag != 0),
        EV_CLEARED => Event::Cleared(Torn {
            interfaces,
            address: e.torn_address != 0,
            route: e.torn_route != 0,
            dns: e.torn_dns != 0,
        }),
        EV_STATION_UP => Event::StationUp {
            epoch: e.epoch,
            interfaces,
        },
        EV_STATION_FAILED => Event::StationFailed {
            epoch: e.epoch,
            cause: failure_cause(e.cause)?,
        },
        EV_AP_UP => Event::ApUp {
            epoch: e.epoch,
            report: ApReport {
                interfaces,
                protected: e.protected != 0,
                dhcp_status: e.dhcp_status,
                dhcp_ap_only: e.dhcp_ap_only != 0,
            },
        },
        EV_AP_FAILED => Event::ApFailed {
            epoch: e.epoch,
            cause: failure_cause(e.cause)?,
        },
        _ => return None,
    })
}

fn c_report(r: Report) -> CReport {
    let (outcome, detail, cause) = match r.outcome {
        Outcome::Ready => (OUT_READY, 0, 0),
        Outcome::Aborted(a) => (
            OUT_ABORTED,
            match a {
                Abort::ScanStalled => ABORT_SCAN_STALLED,
                Abort::Authority(_) => ABORT_AUTHORITY,
                Abort::Busy => ABORT_BUSY,
            },
            0,
        ),
        Outcome::Failed(cause) => (OUT_FAILED, 0, cause),
        Outcome::Stopped => (OUT_STOPPED, 0, 0),
        Outcome::Reboot => (OUT_REBOOT, 0, 0),
    };
    CReport {
        outcome,
        detail,
        cause,
        mode: r.mode,
        has_grant: r.grant.is_some() as u8,
        grant: r.grant.map(c_grant).unwrap_or(CGrant {
            slot: 0,
            takeover: 0,
            generation: 0,
            sequence: 0,
        }),
    }
}

/// Initialize the radio for the first VM. Succeeds once. A second call
/// returns `ZNX_RADIO_E_INVAL` and changes nothing.
#[unsafe(no_mangle)]
pub extern "C" fn znx_radio_init(vm_epoch: u32) -> i32 {
    RADIO.with(|r| if r.init(vm_epoch) { OK } else { E_INVAL })
}

/// Claim the radio for `slot`/`generation`. `fresh` is 1 if this call created
/// the grant, 0 for a repeat by the holder.
///
/// # Safety
/// `out` and `fresh` are valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_claim(
    slot: u8,
    generation: u32,
    takeover: u8,
    out: *mut CGrant,
    fresh: *mut u8,
) -> i32 {
    with(E_INVAL, |r| {
        match r.claim(slot, generation, takeover != 0) {
            Ok(claimed) => {
                unsafe {
                    *out = c_grant(claimed.grant);
                    *fresh = claimed.fresh as u8;
                }
                OK
            }
            Err(e) => status_claim(e),
        }
    })
}

/// Release the claim. `g` must be the live grant: otherwise `ZNX_RADIO_E_PERM`
/// and nothing changes.
///
/// # Safety
/// `g` and `out` are valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_release(
    g: *const CGrant,
    now: u32,
    probe: u32,
    out: *mut CAction,
) -> i32 {
    let g = unsafe { *g };
    with(E_INVAL, |r| {
        let grant = grant_of(r, &g);
        match r.release(now, &probe_of(probe), grant) {
            Ok(a) => {
                unsafe { *out = c_action(a) };
                OK
            }
            Err(e) => status_claim(e),
        }
    })
}

/// Ask for a switch. `kind` is `ZNX_RADIO_TARGET_*`, and `protected` is set for
/// a protected hotspot. `checked` and `reserved` are the caller's results of
/// the target checks and the reservations. On success `out` holds the first
/// action. On refusal nothing changed.
///
/// # Safety
/// `g` and `out` are valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_switch(
    g: *const CGrant,
    kind: u8,
    protected: u8,
    checked: u8,
    reserved: u8,
    now: u32,
    probe: u32,
    out: *mut CAction,
) -> i32 {
    let g = unsafe { *g };
    let Some(target) = target_of(kind, protected) else {
        return E_INVAL;
    };
    with(E_INVAL, |r| {
        let request = Request {
            target,
            grant: grant_of(r, &g),
            checked: checked != 0,
            reserved: reserved != 0,
        };
        match r.switch(now, &probe_of(probe), request) {
            Ok(a) => {
                unsafe { *out = c_action(a) };
                OK
            }
            Err(e) => status_refused(e),
        }
    })
}

/// Check that a configuration change may be applied, before anything is
/// disrupted. Changes nothing. `disruptive` is nonzero when the change would
/// interrupt ordinary users.
///
/// # Safety
/// `g` is valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_configure_check(
    g: *const CGrant,
    disruptive: u8,
    probe: u32,
) -> i32 {
    let g = unsafe { *g };
    with(E_INVAL, |r| {
        let grant = grant_of(r, &g);
        match r.authorize_configure(&probe_of(probe), grant, disruptive != 0) {
            Ok(()) => OK,
            Err(e) => status_refused(e),
        }
    })
}

/// Record an applied configuration change. The checks of
/// `znx_radio_configure_check` run again first.
///
/// # Safety
/// `g` is valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_configure_commit(
    g: *const CGrant,
    disruptive: u8,
    probe: u32,
) -> i32 {
    let g = unsafe { *g };
    with(E_INVAL, |r| {
        let grant = grant_of(r, &g);
        match r.commit_configure(&probe_of(probe), grant, disruptive != 0) {
            Ok(()) => OK,
            Err(e) => status_refused(e),
        }
    })
}

/// Check that `g` is the live grant in every field. Otherwise `ZNX_RADIO_E_PERM`.
/// A grant of another owner is also `ZNX_RADIO_E_PERM`.
///
/// # Safety
/// `g` is valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_check_live(g: *const CGrant) -> i32 {
    let g = unsafe { *g };
    with(E_INVAL, |r| {
        let grant = grant_of(r, &g);
        match r.check_live(grant) {
            Ok(()) => OK,
            Err(e) => status_claim(e),
        }
    })
}

/// Write the live grant to `out`. Returns 1 if there is one, 0 if none or if
/// the radio is not initialized.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_holder(out: *mut CGrant) -> i32 {
    with(0, |r| match r.holder() {
        Some(g) => {
            unsafe { *out = c_grant(g) };
            1
        }
        None => 0,
    })
}

/// Feed one driver result. Writes the next action to `out`. Returns
/// `ZNX_RADIO_E_INVAL` for an unknown kind, or a failure cause outside 1..=9,
/// and changes nothing then.
///
/// # Safety
/// `ev` and `out` are valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_event(
    ev: *const CEvent,
    now: u32,
    probe: u32,
    out: *mut CAction,
) -> i32 {
    let ev = unsafe { *ev };
    let Some(event) = event_of(&ev) else {
        return E_INVAL;
    };
    with(E_INVAL, |r| {
        let a = r.event(now, &probe_of(probe), event);
        unsafe { *out = c_action(a) };
        OK
    })
}

/// Time has passed. Writes the next action to `out`.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_tick(now: u32, probe: u32, out: *mut CAction) -> i32 {
    with(E_INVAL, |r| {
        let a = r.tick(now, &probe_of(probe));
        unsafe { *out = c_action(a) };
        OK
    })
}

/// An instance stopped, for any reason. Releases its claim if it holds one,
/// and writes the next action to `out`.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_owner_stopped(
    slot: u8,
    generation: u32,
    now: u32,
    probe: u32,
    out: *mut CAction,
) -> i32 {
    with(E_INVAL, |r| {
        let a = r.owner_stopped(now, &probe_of(probe), slot, generation);
        unsafe { *out = c_action(a) };
        OK
    })
}

/// A new VM starts with `vm_epoch`. Drops the claim and writes the next action
/// to `out`. `vm_epoch` must differ from the current epoch, and the radio must
/// be initialized. Otherwise `ZNX_RADIO_E_INVAL`, and nothing changes.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_vm_reset(
    vm_epoch: u32,
    now: u32,
    probe: u32,
    out: *mut CAction,
) -> i32 {
    with(E_INVAL, |r| {
        match r.vm_reset(now, &probe_of(probe), vm_epoch) {
            Some(a) => {
                unsafe { *out = c_action(a) };
                OK
            }
            None => E_INVAL,
        }
    })
}

/// System priority: stop offline from any step. `cause` must be a
/// `ZN_LINK_CAUSE_*` in 1..=9, otherwise `ZNX_RADIO_E_INVAL`. The rules keep
/// `ZN_LINK_CAUSE_REQUESTED` and report every other cause as
/// `ZN_LINK_CAUSE_SHUTDOWN`.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_force_stop(
    cause: u8,
    now: u32,
    probe: u32,
    out: *mut CAction,
) -> i32 {
    if !(LINK_CAUSE_REQUESTED..=LINK_CAUSE_SHUTDOWN).contains(&cause) {
        return E_INVAL;
    }
    with(E_INVAL, |r| {
        let a = r.force_stop(now, &probe_of(probe), cause);
        unsafe { *out = c_action(a) };
        OK
    })
}

/// Write the finished switch's report to `out`, once. Returns 1 if there was
/// one, 0 if not or if the radio is not initialized.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_take_report(out: *mut CReport) -> i32 {
    with(0, |r| match r.take_report() {
        Some(report) => {
            unsafe { *out = c_report(report) };
            1
        }
        None => 0,
    })
}

/// Write the owned link fields into `snapshot`. The other fields are left as
/// they are.
///
/// # Safety
/// `snapshot` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_fill_link(snapshot: *mut LinkSnapshot) -> i32 {
    with(E_INVAL, |r| {
        r.fill(unsafe { &mut *snapshot });
        OK
    })
}

/// Take the link the station machine published, after one of its steps.
/// `mode` must be `ZN_LINK_MODE_*`, `phase` a `ZN_LINK_PHASE_*` up to
/// STOPPING, and `cause` a `ZN_LINK_CAUSE_*` up to SHUTDOWN. Otherwise
/// `ZNX_RADIO_E_INVAL`, and nothing changes.
#[unsafe(no_mangle)]
pub extern "C" fn znx_radio_sync(
    interface_epoch: u32,
    sequence: u32,
    mode: u8,
    phase: u8,
    cause: u8,
) -> i32 {
    let valid = matches!(mode, LINK_MODE_OFF | LINK_MODE_STATION | LINK_MODE_HOTSPOT)
        && phase <= LINK_PHASE_STOPPING
        && cause <= LINK_CAUSE_SHUTDOWN;
    if !valid {
        return E_INVAL;
    }
    with(E_INVAL, |r| {
        r.sync(Link {
            interface_epoch,
            sequence,
            mode,
            phase,
            cause,
        });
        OK
    })
}

/// Write the flags: bit 0 when new operations may start, bit 1 when the
/// station must not retry. Before `init` the flags are 0 and the result is
/// `ZNX_RADIO_E_INVAL`.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_flags(out: *mut u32) -> i32 {
    with(E_INVAL, |r| {
        let bits = (r.admitting() as u32) | ((r.retries_suppressed() as u32) << 1);
        unsafe { *out = bits };
        OK
    })
}

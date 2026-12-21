// SPDX-License-Identifier: Apache-2.0
//! The C entry points of the radio rules (plan row N84): `znx_radio_*` over
//! the one [`Radio`] of `net/radio.rs`. Each function converts its records,
//! forwards one call and writes the result. The contract is
//! `firmware/net/radio_rules.h`, which declares the same records and values.
//!
//! Locking and ownership follow `ffi/mod.rs`: the table is a [`sync::Cell`],
//! the owner's slot and generation come from the caller's runtime, and the
//! VM epoch is the one the radio was initialized or reset with. Nothing here
//! takes an SSID, a key or an address, so nothing here can log one.
//!
//! Status results: `ZNX_RADIO_OK` is 0 and the refusals are the `ZNR_E_*`
//! values of `firmware/runtime/znet_radio.h`, so the service adapter passes
//! them on unchanged.

use super::sync::Cell;
use crate::net::abi::{LinkCause, LinkSnapshot};
use crate::net::claim::{ClaimError, Grant};
use crate::net::mode::{
    Abort, Action, ApReport, Event, Interfaces, Outcome, Probe, Refused, Report, Request, Target,
    Torn,
};
use crate::net::radio::Radio;
use crate::net::station::Link;

static RADIO: Cell<Radio> = Cell::new(Radio::new(0));

fn with<R>(f: impl FnOnce(&mut Radio) -> R) -> R {
    RADIO.with(f)
}

// Status results. These equal ZNR_OK and ZNR_E_* of znet_radio.h.
const OK: i32 = 0;
const E_BUSY: i32 = -1;
const E_PERM: i32 = -2;
const E_INVAL: i32 = -3;
const E_NOMEM: i32 = -4;

// Probe bits, the caller's reading right before a call.
const PROBE_TRAFFIC: u32 = 1;
const PROBE_TRIAL: u32 = 2;
const PROBE_WRITING: u32 = 4;
const PROBE_SCAN_BUSY: u32 = 8;
const PROBE_SAVED: u32 = 16;

// Target kinds, as ZNR_TARGET_* of znet_radio.h.
const TARGET_OFF: u8 = 0;
const TARGET_STATION: u8 = 1;
const TARGET_HOTSPOT: u8 = 2;

// Action kinds.
const ACT_NONE: u8 = 0;
const ACT_RESET_SCAN: u8 = 1;
const ACT_RETIRE: u8 = 2;
const ACT_STOP_STATION: u8 = 3;
const ACT_STOP_AP: u8 = 4;
const ACT_CLEAR: u8 = 5;
const ACT_START_STATION: u8 = 6;
const ACT_START_AP: u8 = 7;
const ACT_REBOOT: u8 = 8;

// Event kinds.
const EV_SCAN_IDLE: u8 = 1;
const EV_RETIRED: u8 = 2;
const EV_STOPPED: u8 = 3;
const EV_CLEARED: u8 = 4;
const EV_STATION_UP: u8 = 5;
const EV_STATION_FAILED: u8 = 6;
const EV_AP_UP: u8 = 7;
const EV_AP_FAILED: u8 = 8;

// Outcomes and abort details of a report.
const OUT_READY: u8 = 0;
const OUT_ABORTED: u8 = 1;
const OUT_FAILED: u8 = 2;
const OUT_STOPPED: u8 = 3;
const OUT_REBOOT: u8 = 4;
const ABORT_SCAN_STALLED: u8 = 0;
const ABORT_AUTHORITY: u8 = 1;
const ABORT_BUSY: u8 = 2;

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
    /// `StationFailed` and `ApFailed`: the cause.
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

// The records are shared with the C header. A change to a size must change
// `radio_rules.h` too.
const _: () = assert!(core::mem::size_of::<CGrant>() == 12);
const _: () = assert!(core::mem::size_of::<CAction>() == 8);
const _: () = assert!(core::mem::size_of::<CEvent>() == 20);
const _: () = assert!(core::mem::size_of::<CReport>() == 20);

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
            cause: e.cause as LinkCause,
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
            cause: e.cause as LinkCause,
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

/// Start the radio of a VM with `vm_epoch`: no claim, mode off.
#[unsafe(no_mangle)]
pub extern "C" fn znx_radio_init(vm_epoch: u32) {
    with(|r| *r = Radio::new(vm_epoch));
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
    with(|r| match r.claim(slot, generation, takeover != 0) {
        Ok(claimed) => {
            unsafe {
                *out = c_grant(claimed.grant);
                *fresh = claimed.fresh as u8;
            }
            OK
        }
        Err(e) => status_claim(e),
    })
}

/// Release the claim. `g` must be the live grant.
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
    with(|r| {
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

/// Ask for a switch. `kind` is `ZNX_RADIO_TARGET_*`; `checked` and `reserved`
/// are the caller's results of the target checks and the reservations. On
/// success `out` holds the first action. On refusal nothing changed.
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
    with(|r| {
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
/// disrupted. Changes nothing.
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
    with(|r| {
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
    with(|r| {
        let grant = grant_of(r, &g);
        match r.commit_configure(&probe_of(probe), grant, disruptive != 0) {
            Ok(()) => OK,
            Err(e) => status_refused(e),
        }
    })
}

/// Check that `g` is the live grant in every field. `ZNX_RADIO_E_PERM` if not.
/// The caller reads clients or settings on the same core after this.
///
/// # Safety
/// `g` is valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_check_live(g: *const CGrant) -> i32 {
    let g = unsafe { *g };
    with(|r| {
        let grant = grant_of(r, &g);
        match r.check_live(grant) {
            Ok(()) => OK,
            Err(e) => status_claim(e),
        }
    })
}

/// Write the live grant to `out`. Returns 1 if there is one, 0 if none.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_holder(out: *mut CGrant) -> i32 {
    with(|r| match r.holder() {
        Some(g) => {
            unsafe { *out = c_grant(g) };
            1
        }
        None => 0,
    })
}

/// Feed one driver result. Writes the next action to `out`. Returns
/// `ZNX_RADIO_E_INVAL` for an unknown kind, and changes nothing then.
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
    with(|r| {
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
pub unsafe extern "C" fn znx_radio_tick(now: u32, probe: u32, out: *mut CAction) {
    with(|r| {
        let a = r.tick(now, &probe_of(probe));
        unsafe { *out = c_action(a) };
    });
}

/// An instance stopped. Releases its claim if it holds one, and writes the
/// next action to `out`.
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
) {
    with(|r| {
        let a = r.owner_stopped(now, &probe_of(probe), slot, generation);
        unsafe { *out = c_action(a) };
    });
}

/// A new VM starts with `vm_epoch`. Drops the claim and writes the next
/// action to `out`.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_vm_reset(
    vm_epoch: u32,
    now: u32,
    probe: u32,
    out: *mut CAction,
) {
    with(|r| {
        let a = r.vm_reset(now, &probe_of(probe), vm_epoch);
        unsafe { *out = c_action(a) };
    });
}

/// System priority: stop offline from any step. `cause` is a `ZN_LINK_CAUSE_*`.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_force_stop(cause: u8, now: u32, probe: u32, out: *mut CAction) {
    with(|r| {
        let a = r.force_stop(now, &probe_of(probe), cause as LinkCause);
        unsafe { *out = c_action(a) };
    });
}

/// Write the finished switch's report to `out`, once. Returns 1 if there was
/// one, 0 if not.
///
/// # Safety
/// `out` is valid for writes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_radio_take_report(out: *mut CReport) -> i32 {
    with(|r| match r.take_report() {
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
pub unsafe extern "C" fn znx_radio_fill_link(snapshot: *mut LinkSnapshot) {
    with(|r| r.fill(unsafe { &mut *snapshot }));
}

/// Take the link the station machine published (`interface_epoch`,
/// `sequence`, `mode`, `phase`, `cause`), after one of its steps.
#[unsafe(no_mangle)]
pub extern "C" fn znx_radio_sync(
    interface_epoch: u32,
    sequence: u32,
    mode: u8,
    phase: u8,
    cause: u8,
) {
    with(|r| {
        r.sync(Link {
            interface_epoch,
            sequence,
            mode,
            phase,
            cause,
        })
    });
}

/// Bit 0: new operations may start. Bit 1: the station must not retry.
#[unsafe(no_mangle)]
pub extern "C" fn znx_radio_flags() -> u32 {
    with(|r| (r.admitting() as u32) | ((r.retries_suppressed() as u32) << 1))
}

// SPDX-License-Identifier: Apache-2.0
//! The scan rules of `scan.rs` (N26) as the C table `zn_scan_rules_t` of
//! `firmware/net/scan_service.h`. Plan rows N26 and N45. One `Scan` per
//! badge. Each function forwards one `Scan` method and decides nothing.

use super::sync::Cell;
use crate::net::scan::{Accepted, Effects, Kind, Outcome, Reason, Refused, Scan, State, Station};
use core::ffi::c_void;

static SCAN: Cell<Scan> = Cell::new(Scan::new());

fn with<R>(f: impl FnOnce(&mut Scan) -> R) -> R {
    SCAN.with(f)
}

#[repr(C)]
pub struct CStation {
    ap: u8,
    active: u8,
    status: i32,
    epoch: u32,
}

#[repr(C)]
pub struct CEffects {
    cancel: u32,
    reset: u8,
    deactivate: u8,
    notified: u8,
    pad: u8,
    notify: [u32; 4],
}

fn st(p: *const CStation) -> Station {
    // SAFETY: the C service passes a valid pointer.
    let c = unsafe { &*p };
    Station {
        ap: c.ap != 0,
        active: c.active != 0,
        status: c.status,
        epoch: c.epoch,
    }
}

fn out(fx: Effects, p: *mut CEffects) {
    // SAFETY: the C service passes a valid pointer.
    let c = unsafe { &mut *p };
    c.cancel = fx.cancel.unwrap_or(0);
    c.reset = fx.reset as u8;
    c.deactivate = fx.deactivate as u8;
    c.notified = fx.notified as u8;
    c.notify = fx.notify;
}

const BUSY: i32 = 1;
const JOINING: i32 = 2;
const AP: i32 = 3;
const FULL: i32 = 4;
const RADIO: i32 = 6;
const TIMEOUT: i32 = 7;
const CANCELLED: i32 = 8;
const LOST: i32 = 9;
const ERROR: i32 = 10;

#[unsafe(no_mangle)]
pub extern "C" fn znx_scan_reinit() {
    with(|s| *s = Scan::new());
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_scan_request(
    _c: *mut c_void,
    passive: i32,
    p: *const CStation,
    busy: i32,
    reader: *mut u32,
) -> i32 {
    let kind = if passive != 0 {
        Kind::Passive
    } else {
        Kind::Active
    };
    let r = with(|s| s.request(kind, &st(p), busy != 0));
    // SAFETY: valid out pointer.
    let reader = unsafe { &mut *reader };
    match r {
        Ok(Accepted::Joined(t)) => {
            *reader = t;
            0
        }
        Ok(Accepted::Start {
            reader: t,
            activate,
        }) => {
            *reader = t;
            if activate { 2 } else { 1 }
        }
        Err(Refused::Busy) => -BUSY,
        Err(Refused::Joining) => -JOINING,
        Err(Refused::Ap) => -AP,
        Err(Refused::Full) => -FULL,
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_scan_started(
    _c: *mut c_void,
    reader: u32,
    rc: i32,
    err: i32,
    table: u32,
    p: *const CStation,
    fx: *mut CEffects,
) {
    let result = match -rc {
        0 => Ok(table),
        BUSY => Err(Reason::Busy),
        RADIO => Err(Reason::Radio(err)),
        _ => Err(Reason::Error),
    };
    out(with(|s| s.started(reader, result, &st(p))), fx);
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_scan_ended(
    _c: *mut c_void,
    table: u32,
    outcome: i32,
    p: *const CStation,
    fx: *mut CEffects,
) {
    let o = match outcome {
        1 => Outcome::Done,
        -103 => Outcome::Timeout,
        -104 => Outcome::Cancelled,
        -105 => Outcome::Lost,
        _ => Outcome::Other,
    };
    out(with(|s| s.ended(table, o, &st(p))), fx);
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_scan_cancel(
    _c: *mut c_void,
    reader: u32,
    p: *const CStation,
    fx: *mut CEffects,
) {
    out(with(|s| s.cancel(reader, &st(p))), fx);
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_scan_reset(_c: *mut c_void, p: *const CStation, fx: *mut CEffects) {
    out(with(|s| s.reset(&st(p))), fx);
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_scan_state(
    _c: *mut c_void,
    reader: u32,
    table: *mut u32,
    err: *mut i32,
) -> i32 {
    // SAFETY: valid out pointers.
    let (table, err) = unsafe { (&mut *table, &mut *err) };
    match with(|s| s.state(reader)) {
        State::Waiting => 0,
        State::Done(t) => {
            *table = t;
            1
        }
        State::Failed(r) => match r {
            Reason::Busy => -BUSY,
            Reason::Radio(e) => {
                *err = e;
                -RADIO
            }
            Reason::Timeout => -TIMEOUT,
            Reason::Cancelled => -CANCELLED,
            Reason::Lost => -LOST,
            Reason::Error => -ERROR,
        },
        State::Stale => -100,
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_scan_running(_c: *mut c_void) -> u32 {
    with(|s| s.running().unwrap_or(0))
}

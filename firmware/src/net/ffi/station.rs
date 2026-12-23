// SPDX-License-Identifier: Apache-2.0
//! The station association rules of `station.rs` (N21) as C calls. Plan rows
//! N21 and N45. One `Station` per badge.
//!
//! The C service keeps the configuration and runs the radio action each step
//! returns. The machine never sees an SSID or a key.
//!
//! Inputs, by `kind` of [`znx_station_step`]:
//!
//! | kind | input | `a` | `b` | `c` |
//! | --- | --- | --- | --- | --- |
//! | 0 | Join | timeout in ms | once | the driver reads up now |
//! | 1 | Leave | | | |
//! | 2 | Shutdown | | | |
//! | 3 | Off | | | |
//! | 4 | Fail, keep the failure | | | |
//! | 5 | Fail with a failure | failure, 0 to 5 | | |
//! | 6 | Observe | reading, `ZN_STATION_*` | refusal: 0 none, 1 join, 2 leave, 3 silent | |
//! | 7 | RadioLost | | | |
//!
//! The action returned is `ZN_STATION_ACTION_*`.

use super::sync::Cell;
use crate::net::abi::LinkSnapshot;
use crate::net::station::{
    Failure, Input, JoinRequest, Observation, RadioAction, Reading, Refused, Station,
};

static STATION: Cell<Station> = Cell::new(Station::new(0, 0, 0));

/// The five fields the machine owns, `znx_link_t` in the C service.
#[repr(C)]
pub struct ZLink {
    interface_epoch: u32,
    sequence: u32,
    mode: u8,
    phase: u8,
    cause: u8,
    failure: i8,
}

/// The counters V1 reports, `znx_counters_t`.
#[repr(C)]
pub struct ZCounters {
    joins: u32,
    retries: u32,
    link_lost: u32,
    join_ms: u32,
}

/// A new machine, off. `epoch` and `sequence` continue the published
/// snapshot, so a restarted machine repeats neither.
#[unsafe(no_mangle)]
pub extern "C" fn znx_station_reset(now: u32, epoch: u32, sequence: u32) {
    STATION.with(|s| *s = Station::new(now, epoch, sequence));
}

/// A new machine after a service restart in the same VM. `have` is nonzero
/// when a snapshot was published: the machine continues it (`resume`), so
/// the new service repeats neither the epoch nor the sequence. With none
/// published it starts at 1 and 1.
#[unsafe(no_mangle)]
pub extern "C" fn znx_station_resume(now: u32, have: i32, epoch: u32, sequence: u32) {
    let (e, s) = if have != 0 {
        crate::net::station::resume(epoch, sequence)
    } else {
        (1, 1)
    };
    znx_station_reset(now, e, s);
}

fn reading(r: i32) -> Reading {
    match r {
        1 => Reading::Joining,
        2 => Reading::NoAddress,
        3 => Reading::Up,
        -1 => Reading::Failed,
        -2 => Reading::NotFound,
        -3 => Reading::Rejected,
        _ => Reading::Idle,
    }
}

fn failure(n: i32) -> Option<Failure> {
    match n {
        0 => Some(Failure::Timeout),
        1 => Some(Failure::NotFound),
        2 => Some(Failure::Rejected),
        3 => Some(Failure::NoAddress),
        4 => Some(Failure::Join),
        5 => Some(Failure::Radio),
        _ => None,
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_station_step(now: u32, kind: i32, a: i32, b: i32, c: i32) -> i32 {
    let input = match kind {
        0 => Input::Join(JoinRequest {
            timeout_ms: a as u32,
            once: b != 0,
            reads_up: c != 0,
        }),
        1 => Input::Leave,
        2 => Input::Shutdown,
        3 => Input::Off,
        4 => Input::Fail(None),
        5 => Input::Fail(failure(a)),
        7 => Input::RadioLost,
        _ => Input::Observe(Observation {
            reading: reading(a),
            refused: match b {
                1 => Refused::Join,
                2 => Refused::Leave,
                3 => Refused::Silent,
                _ => Refused::None,
            },
        }),
    };
    match STATION.with(|s| s.step(now, input)) {
        RadioAction::None => 0,
        RadioAction::Leave => 1,
        RadioAction::Join => 2,
        RadioAction::Rejoin => 3,
    }
}

/// # Safety
/// `out` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_station_link(out: *mut ZLink) {
    STATION.with(|s| {
        let l = s.link();
        // SAFETY: the C service passes a writable record.
        let out = unsafe { &mut *out };
        out.interface_epoch = l.interface_epoch;
        out.sequence = l.sequence;
        out.mode = l.mode as u8;
        out.phase = l.phase as u8;
        out.cause = l.cause as u8;
        out.failure = match s.failure() {
            Some(Failure::Timeout) => 0,
            Some(Failure::NotFound) => 1,
            Some(Failure::Rejected) => 2,
            Some(Failure::NoAddress) => 3,
            Some(Failure::Join) => 4,
            Some(Failure::Radio) => 5,
            None => -1,
        };
    })
}

/// Writes the five owned fields into the snapshot and leaves the rest.
///
/// # Safety
/// `out` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_station_fill(out: *mut LinkSnapshot) {
    // SAFETY: the C service passes a writable snapshot.
    STATION.with(|s| s.fill(unsafe { &mut *out }));
}

/// # Safety
/// `out` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_station_counters(out: *mut ZCounters) {
    STATION.with(|s| {
        let c = s.counters();
        // SAFETY: the C service passes a writable record.
        let out = unsafe { &mut *out };
        out.joins = c.joins;
        out.retries = c.retries;
        out.link_lost = c.link_lost;
        out.join_ms = c.join_ms;
    })
}

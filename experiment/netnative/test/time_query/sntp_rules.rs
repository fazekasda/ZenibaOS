// SPDX-License-Identifier: Apache-2.0
//! Test-only C calls over firmware/src/net/sntp.rs (N28), for the N29
//! harness. run.sh copies sntp.rs next to this file and builds both as one
//! static library. Nothing in the firmware crate changes: the production
//! export of these calls belongs to the row that links Rust into the native
//! image.
//!
//! One Sntp per process. The harness forks every case, so each case starts
//! from `Sntp::new()`. `QueryId` has no public constructor, so the C ids are
//! this file's own counter: the id of the last query maps to its QueryId,
//! and any other id maps to the query before it, which the rules ignore.

#![allow(dead_code)]

#[path = "sntp.rs"]
mod sntp;

use core::net::{Ipv4Addr, SocketAddrV4};
use sntp::{End, QueryId, Refused, Sntp};
use std::ffi::c_void;
use std::sync::Mutex;

struct State {
    sntp: Sntp,
    current: Option<(u32, QueryId)>,
    previous: Option<QueryId>,
    next: u32,
}

static STATE: Mutex<State> = Mutex::new(State {
    sntp: Sntp::new(),
    current: None,
    previous: None,
    next: 0,
});

fn with<R>(f: impl FnOnce(&mut State) -> R) -> R {
    let mut guard = STATE.lock().unwrap_or_else(|e| e.into_inner());
    f(&mut guard)
}

impl State {
    /// The QueryId for a C id, or None when no query is known for it.
    fn id(&self, c: u32) -> Option<QueryId> {
        match self.current {
            Some((n, q)) if n == c => Some(q),
            _ => self.previous,
        }
    }
}

fn addr(be: u32) -> Ipv4Addr {
    Ipv4Addr::from(u32::from_be(be))
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_sntp_wait_ms(_ctx: *mut c_void, now: u32) -> u32 {
    with(|s| s.sntp.wait_ms(now))
}

/// # Safety
/// `id` and `wait` point to writable u32s.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zt_sntp_query(
    _ctx: *mut c_void,
    port: u16,
    now: u32,
    id: *mut u32,
    wait: *mut u32,
) -> i32 {
    with(|s| match s.sntp.query(port, now) {
        Ok(q) => {
            s.previous = s.current.map(|(_, q)| q);
            s.next = s.next.wrapping_add(1).max(1);
            s.current = Some((s.next, q));
            unsafe { *id = s.next };
            0
        }
        Err(Refused::Port) => 1,
        Err(Refused::Running) => 2,
        Err(Refused::TooSoon(left)) => {
            unsafe { *wait = left };
            3
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_sntp_poll(_ctx: *mut c_void, now: u32, link_down: i32) -> u32 {
    with(|s| {
        let down = (link_down >= 0).then_some(link_down as u8);
        match (s.sntp.poll(now, down), s.current) {
            (Some(q), Some((n, cq))) if q == cq => n,
            _ => 0,
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_sntp_lookup_refused(_ctx: *mut c_void, id: u32, error: u32) {
    with(|s| {
        if let Some(q) = s.id(id) {
            s.sntp.lookup_refused(q, error)
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_sntp_lookup_failed(_ctx: *mut c_void, id: u32, error: u32, now: u32) {
    with(|s| {
        if let Some(q) = s.id(id) {
            s.sntp.lookup_failed(q, error, now)
        }
    })
}

/// # Safety
/// `cookie` points to 8 bytes, `request` to 48 writable bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zt_sntp_resolved(
    _ctx: *mut c_void,
    id: u32,
    address: u32,
    cookie: *const u8,
    now: u32,
    request: *mut u8,
) -> bool {
    let mut c = [0u8; sntp::COOKIE_SIZE];
    unsafe { core::ptr::copy_nonoverlapping(cookie, c.as_mut_ptr(), c.len()) };
    with(|s| {
        let Some(q) = s.id(id) else { return false };
        match s.sntp.resolved(q, addr(address), c, now) {
            Some(m) => {
                unsafe { core::ptr::copy_nonoverlapping(m.as_ptr(), request, m.len()) };
                true
            }
            None => false,
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_sntp_io_failed(_ctx: *mut c_void, id: u32, error: u32, now: u32) {
    with(|s| {
        if let Some(q) = s.id(id) {
            s.sntp.io_failed(q, error, now)
        }
    })
}

/// # Safety
/// `data` points to `length` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zt_sntp_datagram(
    _ctx: *mut c_void,
    id: u32,
    address: u32,
    port: u16,
    data: *const u8,
    length: usize,
    now: u32,
) {
    let bytes = if length == 0 {
        &[][..]
    } else {
        unsafe { core::slice::from_raw_parts(data, length) }
    };
    with(|s| {
        if let Some(q) = s.id(id) {
            s.sntp
                .datagram(q, SocketAddrV4::new(addr(address), port), bytes, now)
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_sntp_cancel(_ctx: *mut c_void, id: u32) {
    with(|s| {
        if let Some(q) = s.id(id) {
            s.sntp.cancel(q)
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_sntp_link_ended(_ctx: *mut c_void, link: u8) {
    with(|s| s.sntp.link_ended(link))
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_sntp_shutdown(_ctx: *mut c_void) {
    with(|s| s.sntp.shutdown())
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_sntp_running(_ctx: *mut c_void, id: u32) -> bool {
    with(|s| s.id(id).is_some_and(|q| s.sntp.running(q)))
}

/// # Safety
/// `code` and `detail` are writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zt_sntp_result(
    _ctx: *mut c_void,
    id: u32,
    code: *mut u8,
    detail: *mut u32,
) -> bool {
    with(|s| {
        let end: Option<End> = s.id(id).and_then(|q| s.sntp.result(q));
        match end {
            Some(e) => {
                let (c, d) = e.v1_result();
                unsafe {
                    *code = c;
                    *detail = d;
                }
                true
            }
            None => false,
        }
    })
}

/// # Safety
/// `seconds` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zt_sntp_utc(_ctx: *mut c_void, id: u32, now: u32, seconds: *mut u32) -> bool {
    with(|s| match s.id(id).and_then(|q| s.sntp.utc(q, now)) {
        Some(v) => {
            unsafe { *seconds = v };
            true
        }
        None => false,
    })
}

/// # Safety
/// `rtt` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zt_sntp_rtt_ms(_ctx: *mut c_void, id: u32, rtt: *mut i32) -> bool {
    with(|s| match s.id(id).and_then(|q| s.sntp.rtt_ms(q)) {
        Some(v) => {
            unsafe { *rtt = v };
            true
        }
        None => false,
    })
}

/// # Safety
/// `count` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zt_sntp_ignored(_ctx: *mut c_void, id: u32, count: *mut u32) -> bool {
    with(|s| match s.id(id).and_then(|q| s.sntp.ignored(q)) {
        Some(v) => {
            unsafe { *count = v };
            true
        }
        None => false,
    })
}

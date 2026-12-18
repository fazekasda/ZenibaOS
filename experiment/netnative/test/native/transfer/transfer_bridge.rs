// SPDX-License-Identifier: Apache-2.0
//! Test-only C calls over firmware/src/net/transfer.rs (N40), for the
//! transfer integration harness. run.sh copies transfer.rs and the leaves it
//! uses (abi.rs, schedule.rs, http/body.rs, http/head.rs, http/legacy.rs)
//! unchanged into net/ next to this file and builds them as one static
//! library. Nothing in the firmware crate changes: the production export
//! belongs to the row that links Rust into the native image.
//!
//! The harness implements `Net` in C (`zb_*`) over the real N36 client, N35
//! transport and the N30 to N33 stream files on the pinned lwIP core. This
//! file only forwards: every decision is transfer.rs's.

#![allow(dead_code)]

mod net {
    pub mod abi;
    pub mod schedule;
    pub mod transfer;
    pub mod http {
        pub mod body;
        pub mod head;
        pub mod legacy;
    }
}

use net::http::legacy::{EV_END, EV_READABLE, EndCode, MAX_TRANSFERS, Options, Url};
use net::schedule::Schedule;
use net::transfer::{
    Delivery, Eof, Fault, FaultKind, Io, Link, Net, Op, Pending, Post, READ_STEP, Transfer, Want,
    poll,
};
use std::sync::Mutex;

/// One stream call result, filled by the C side.
#[repr(C)]
#[derive(Default)]
pub struct ZbIo {
    /// 0 done, 1 eof, 2 would block, 3 busy, 4 failed.
    kind: i32,
    count: u32,
    /// 0 none, 1 read, 2 write (N35 ZN_TLS_BIO_WANT_*).
    want: i32,
    /// N35 ZN_TLS_BIO_OP_* of the holder.
    hold: i32,
    hold_want: i32,
    /// 1 notify, 2 transport (N35 ZN_TLS_BIO_EOF_*).
    eof: i32,
    /// 0 transport, 1 no memory, 2 N36 code in `code`.
    fault: i32,
    code: i32,
    detail: u32,
}

unsafe extern "C" {
    fn zb_utc_year() -> i32;
    fn zb_dns_start(slot: u32) -> i32;
    fn zb_dns_poll(slot: u32, addr: *mut u32) -> i32;
    fn zb_dns_cancel(slot: u32);
    fn zb_connect(slot: u32, addr: u32, port: u16) -> i32;
    fn zb_connect_poll(slot: u32) -> i32;
    fn zb_tls_start(
        slot: u32,
        host: *const u8,
        len: u32,
        check_clock: i32,
        year: i32,
        io: *mut ZbIo,
    ) -> i32;
    fn zb_handshake(slot: u32, io: *mut ZbIo);
    fn zb_write(slot: u32, data: *const u8, len: u32, io: *mut ZbIo);
    fn zb_read(slot: u32, out: *mut u8, len: u32, io: *mut ZbIo);
    fn zb_close(slot: u32);
}

fn want(w: i32) -> Want {
    match w {
        1 => Want::Read,
        2 => Want::Write,
        _ => Want::None,
    }
}

fn op(o: i32) -> Op {
    match o {
        1 => Op::Handshake,
        2 => Op::Write,
        3 => Op::Read,
        _ => Op::Close,
    }
}

fn fault(io: &ZbIo) -> Fault {
    let kind = match io.fault {
        1 => FaultKind::NoMemory,
        2 => FaultKind::Tls(EndCode::from_number(io.code as u8).unwrap_or(EndCode::Tls)),
        _ => FaultKind::Transport,
    };
    Fault {
        kind,
        detail: io.detail,
    }
}

fn io(io: ZbIo) -> Io {
    match io.kind {
        0 => Io::Done(io.count as usize),
        1 => Io::Eof(if io.eof == 1 {
            Eof::Notify
        } else {
            Eof::Transport
        }),
        2 => Io::WouldBlock(want(io.want)),
        3 => Io::Busy {
            hold: op(io.hold),
            hold_want: want(io.hold_want),
        },
        _ => Io::Failed(fault(&io)),
    }
}

fn pending<T>(rc: i32, value: T) -> Pending<T> {
    match rc {
        0 => Pending::Waiting,
        1 => Pending::Ready(value),
        e => Pending::Failed(e.unsigned_abs()),
    }
}

struct CNet;

impl Net for CNet {
    type Addr = u32;

    fn utc_year(&mut self) -> i32 {
        unsafe { zb_utc_year() }
    }
    fn dns_start(&mut self, slot: usize, _host: &[u8]) -> Result<(), u32> {
        match unsafe { zb_dns_start(slot as u32) } {
            0 => Ok(()),
            e => Err(e.unsigned_abs()),
        }
    }
    fn dns_poll(&mut self, slot: usize) -> Pending<u32> {
        let mut addr = 0;
        let rc = unsafe { zb_dns_poll(slot as u32, &mut addr) };
        pending(rc, addr)
    }
    fn dns_cancel(&mut self, slot: usize) {
        unsafe { zb_dns_cancel(slot as u32) }
    }
    fn connect(&mut self, slot: usize, addr: u32, port: u16) -> Result<(), u32> {
        match unsafe { zb_connect(slot as u32, addr, port) } {
            0 => Ok(()),
            e => Err(e.unsigned_abs()),
        }
    }
    fn connect_poll(&mut self, slot: usize) -> Pending<()> {
        pending(unsafe { zb_connect_poll(slot as u32) }, ())
    }
    fn tls_start(&mut self, slot: usize, host: &[u8], check: bool, year: i32) -> Result<(), Fault> {
        let mut out = ZbIo::default();
        let rc = unsafe {
            zb_tls_start(
                slot as u32,
                host.as_ptr(),
                host.len() as u32,
                check as i32,
                year,
                &mut out,
            )
        };
        if rc == 0 { Ok(()) } else { Err(fault(&out)) }
    }
    fn handshake(&mut self, slot: usize) -> Io {
        let mut out = ZbIo::default();
        unsafe { zb_handshake(slot as u32, &mut out) };
        io(out)
    }
    fn write(&mut self, slot: usize, data: &[u8]) -> Io {
        let mut out = ZbIo::default();
        unsafe { zb_write(slot as u32, data.as_ptr(), data.len() as u32, &mut out) };
        io(out)
    }
    fn read(&mut self, slot: usize, buf: &mut [u8]) -> Io {
        let mut out = ZbIo::default();
        unsafe { zb_read(slot as u32, buf.as_mut_ptr(), buf.len() as u32, &mut out) };
        io(out)
    }
    fn close(&mut self, slot: usize) {
        unsafe { zb_close(slot as u32) }
    }
}

struct State {
    schedule: Schedule<MAX_TRANSFERS>,
    slots: [Option<Transfer<'static>>; MAX_TRANSFERS],
    scratch: [u8; READ_STEP],
    readable: [u32; MAX_TRANSFERS],
    ends: [u32; MAX_TRANSFERS],
    end_arg: [u32; MAX_TRANSFERS],
}

static STATE: Mutex<Option<Box<State>>> = Mutex::new(None);

fn with<R>(f: impl FnOnce(&mut State) -> R) -> R {
    let mut guard = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let state = guard.get_or_insert_with(|| {
        Box::new(State {
            schedule: Schedule::new(),
            slots: [const { None }; MAX_TRANSFERS],
            scratch: [0; READ_STEP],
            readable: [0; MAX_TRANSFERS],
            ends: [0; MAX_TRANSFERS],
            end_arg: [0; MAX_TRANSFERS],
        })
    });
    f(state)
}

/// Drops every transfer without calling the network. The harness frees the
/// streams itself between cases.
#[unsafe(no_mangle)]
pub extern "C" fn zt_reset() {
    *STATE.lock().unwrap_or_else(|e| e.into_inner()) = None;
}

/// Opens a transfer in `slot`. 0 on success, -1 for a refused argument.
#[unsafe(no_mangle)]
pub extern "C" fn zt_open(
    slot: u32,
    id: u16,
    url: *const u8,
    url_len: u32,
    buffer: i32,
    deadline_ms: i32,
    idle_ms: i32,
    check_clock: i32,
    now: u32,
) -> i32 {
    let bytes = unsafe { std::slice::from_raw_parts(url, url_len as usize) };
    let Ok(text) = std::str::from_utf8(bytes) else {
        return -1;
    };
    let Ok(url) = Url::parse(text) else { return -1 };
    let Ok(options) = Options::check(buffer, deadline_ms, idle_ms) else {
        return -1;
    };
    let ring: &'static mut [u8] = Box::leak(vec![0u8; options.buffer as usize].into_boxed_slice());
    let Some(t) = Transfer::new(id, &url, options, check_clock != 0, false, ring, now) else {
        return -1;
    };
    with(|s| match s.slots.get_mut(slot as usize) {
        Some(entry @ None) => {
            *entry = Some(t);
            0
        }
        _ => -1,
    })
}

/// One schedule pass, then delivery for every slot. `link` is V1's number.
#[unsafe(no_mangle)]
pub extern "C" fn zt_poll(link: i32, now: u32) {
    let link = match link {
        0 => Link::Off,
        1 => Link::Joining,
        2 => Link::Up,
        3 => Link::Lost,
        _ => Link::Failed,
    };
    with(|s| {
        let mut net = CNet;
        poll(
            &mut s.schedule,
            &mut s.slots,
            &mut net,
            link,
            now,
            &mut s.scratch,
        );
        for index in 0..MAX_TRANSFERS {
            let Some(t) = s.slots[index].as_mut() else {
                continue;
            };
            let (readable, ends, arg) = (
                &mut s.readable[index],
                &mut s.ends[index],
                &mut s.end_arg[index],
            );
            let mut post = |kind: u16, value: u32| {
                if kind == EV_READABLE {
                    *readable += 1;
                } else if kind == EV_END {
                    *ends += 1;
                    *arg = value;
                }
                Post::Ok
            };
            if t.deliver(&mut net, index, &mut post) == Delivery::Forget {
                s.slots[index] = None;
            }
        }
    })
}

/// The owner reads. Returns the count, or -1 after close or without a
/// transfer.
#[unsafe(no_mangle)]
pub extern "C" fn zt_read(slot: u32, out: *mut u8, len: u32) -> i32 {
    let buf = unsafe { std::slice::from_raw_parts_mut(out, len as usize) };
    with(
        |s| match s.slots.get_mut(slot as usize).and_then(Option::as_mut) {
            Some(t) => t.read_into(buf).map_or(-1, |n| n as i32),
            None => -1,
        },
    )
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_close(slot: u32) {
    with(|s| {
        if let Some(t) = s.slots.get_mut(slot as usize).and_then(Option::as_mut) {
            t.close();
        }
    })
}

/// What the harness checks. Returns 0 when the slot is empty.
#[repr(C)]
pub struct ZtState {
    phase: i32,
    code: i32,
    detail: u64,
    available: u32,
    received: u64,
    delivered: u64,
    readable_events: u32,
    end_events: u32,
    end_arg: u32,
}

#[unsafe(no_mangle)]
pub extern "C" fn zt_state(slot: u32, out: *mut ZtState) -> i32 {
    with(|s| {
        let index = slot as usize;
        let Some(t) = s.slots.get(index).and_then(Option::as_ref) else {
            return 0;
        };
        let (code, detail) = t.result().map_or((-1, 0), |(c, d)| (c.number() as i32, d));
        let state = ZtState {
            phase: t.phase() as i32,
            code,
            detail,
            available: t.available() as u32,
            received: t.received(),
            delivered: t.delivered(),
            readable_events: s.readable[index],
            end_events: s.ends[index],
            end_arg: s.end_arg[index],
        };
        unsafe { out.write(state) };
        1
    })
}

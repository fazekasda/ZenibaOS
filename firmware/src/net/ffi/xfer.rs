// SPDX-License-Identifier: Apache-2.0
//! The legacy transfers as C calls: the table `znlg_service_t` of
//! `firmware/runtime/zeniba_net_legacy.h` over `transfer.rs` (N40), the URL
//! and option rules of `http/legacy.rs` (N39) and the reconnect operation of
//! `interrupt.rs` (N42). Plan rows N41, N42 and N45.
//!
//! This file owns what the rules do not: the two transfer slots, who opened
//! each, the sequence number that tells a reused record apart, the final state
//! of the last forgotten transfers and the body rings. Every decision about a
//! transfer is `transfer.rs`'s.
//!
//! The network is the C service (`zeniba_net_service.c`): it implements the
//! `zns_net_*` calls below over the resolver, the TCP files and the verified
//! TLS client, one lookup and one stream per slot.
//!
//! Storage. The rings are two static buffers of `MAX_BUFFER` bytes, slot `i`
//! using ring `i`. V1 allocated each body buffer on the garbage collected
//! heap; here the 16 KiB is part of the static SRAM the N06 budget reports.
//!
//! Locks. Everything runs behind one [`Cell`]. The poll pass holds it while
//! the network steps run, a TLS step included, so a guest `read` on the other
//! core waits at most one pass. The pass is bounded by the schedule: at most
//! one stream step of `READ_STEP` bytes per transfer and one handshake step.
//! The C calls under the lock never call back into this file.

use super::sync::Cell;
use crate::net::handles::Owner;
use crate::net::http::legacy::{
    ArgumentError, EndCode, MAX_BUFFER, MAX_HOST, MAX_TRANSFERS, MAX_URL, Options, TransferIds,
    Url, has_room,
};
use crate::net::interrupt::{Holder, Instances, interrupt};
use crate::net::schedule::Schedule;
use crate::net::transfer::{
    Delivery, Eof, Fault, FaultKind, Io, Link, Net, Op, Pending, Post, READ_STEP, Transfer, Want,
    end_all, poll,
};

const OK: i32 = 0;
const E_ARGUMENT: i32 = -1;
const E_FULL: i32 = -2;
const E_MEMORY: i32 = -3;
const E_STALE: i32 = -4;
const E_CLOSED: i32 = -5;

/// Final states kept for forgotten transfers: `ZNLG_TOMBSTONES`.
const TOMBS: usize = 8;

// ---- the C records ---------------------------------------------------------

/// `znx_live_t` of the C service, field for field.
#[repr(C)]
#[derive(Default, Clone, Copy)]
pub struct ZLive {
    detail: u64,
    received: u64,
    delivered: u64,
    phase: u32,
    ended: u32,
    closed: u32,
    code: i32,
    status: u32,
    length: i32,
    available: u32,
}

/// `znx_info_t`: everything that does not change after the open, and the live
/// state.
#[repr(C)]
pub struct ZInfo {
    index: u32,
    sequence: u32,
    id: u32,
    slot: u32,
    generation: u32,
    op: u32,
    created: u32,
    deadline_ms: i32,
    idle_ms: i32,
    check_clock: u32,
    port: u32,
    host_len: u32,
    path_len: u32,
    host: [u8; 256],
    path: [u8; 260],
    live: ZLive,
}

/// One stream call result, filled by the C service. `zns_io_t`.
#[repr(C)]
#[derive(Default)]
pub struct ZIo {
    /// 0 done, 1 eof, 2 would block, 3 busy, 4 failed.
    kind: i32,
    count: u32,
    /// 0 none, 1 read, 2 write (N35 `ZN_TLS_BIO_WANT_*`).
    want: i32,
    /// N35 `ZN_TLS_BIO_OP_*` of the holder.
    hold: i32,
    hold_want: i32,
    /// 1 notify, 2 transport (N35 `ZN_TLS_BIO_EOF_*`).
    eof: i32,
    /// 0 transport, 1 no memory, 2 an N36 code in `code`.
    fault: i32,
    code: i32,
    detail: u32,
}

unsafe extern "C" {
    fn zns_utc_year() -> i32;
    fn zns_dns_start(slot: u32, host: *const u8, len: u32) -> i32;
    fn zns_dns_poll(slot: u32, addr: *mut u32) -> i32;
    fn zns_dns_cancel(slot: u32);
    fn zns_connect(slot: u32, addr: u32, port: u16) -> i32;
    fn zns_connect_poll(slot: u32) -> i32;
    fn zns_tls_start(
        slot: u32,
        host: *const u8,
        len: u32,
        check_clock: i32,
        year: i32,
        io: *mut ZIo,
    ) -> i32;
    fn zns_handshake(slot: u32, io: *mut ZIo);
    fn zns_write(slot: u32, data: *const u8, len: u32, io: *mut ZIo);
    fn zns_read(slot: u32, out: *mut u8, len: u32, io: *mut ZIo);
    fn zns_close(slot: u32);
    /// Whether the instance is the running one of its slot in this VM epoch.
    fn zns_alive(vm_epoch: u32, slot: u32, generation: u32) -> i32;
    /// `znlg_notify`: 0 ok, 1 full, 2 stale.
    fn zns_notify(slot: u32, generation: u32, op: u32, kind: u32, arg: u32) -> i32;
}

// ---- the network over C ----------------------------------------------------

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

fn fault(io: &ZIo) -> Fault {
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

fn io(io: ZIo) -> Io {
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
        // SAFETY: plain call.
        unsafe { zns_utc_year() }
    }
    fn dns_start(&mut self, slot: usize, host: &[u8]) -> Result<(), u32> {
        // SAFETY: the host slice is valid for the call.
        match unsafe { zns_dns_start(slot as u32, host.as_ptr(), host.len() as u32) } {
            0 => Ok(()),
            e => Err(e.unsigned_abs()),
        }
    }
    fn dns_poll(&mut self, slot: usize) -> Pending<u32> {
        let mut addr = 0;
        // SAFETY: addr is valid for the call.
        let rc = unsafe { zns_dns_poll(slot as u32, &mut addr) };
        pending(rc, addr)
    }
    fn dns_cancel(&mut self, slot: usize) {
        // SAFETY: plain call.
        unsafe { zns_dns_cancel(slot as u32) }
    }
    fn connect(&mut self, slot: usize, addr: u32, port: u16) -> Result<(), u32> {
        // SAFETY: plain call.
        match unsafe { zns_connect(slot as u32, addr, port) } {
            0 => Ok(()),
            e => Err(e.unsigned_abs()),
        }
    }
    fn connect_poll(&mut self, slot: usize) -> Pending<()> {
        // SAFETY: plain call.
        pending(unsafe { zns_connect_poll(slot as u32) }, ())
    }
    fn tls_start(
        &mut self,
        slot: usize,
        host: &[u8],
        check_clock: bool,
        utc_year: i32,
    ) -> Result<(), Fault> {
        let mut out = ZIo::default();
        // SAFETY: host and out are valid for the call.
        let rc = unsafe {
            zns_tls_start(
                slot as u32,
                host.as_ptr(),
                host.len() as u32,
                check_clock as i32,
                utc_year,
                &mut out,
            )
        };
        if rc == 0 { Ok(()) } else { Err(fault(&out)) }
    }
    fn handshake(&mut self, slot: usize) -> Io {
        let mut out = ZIo::default();
        // SAFETY: out is valid for the call.
        unsafe { zns_handshake(slot as u32, &mut out) };
        io(out)
    }
    fn write(&mut self, slot: usize, data: &[u8]) -> Io {
        let mut out = ZIo::default();
        // SAFETY: data and out are valid for the call.
        unsafe { zns_write(slot as u32, data.as_ptr(), data.len() as u32, &mut out) };
        io(out)
    }
    fn read(&mut self, slot: usize, buf: &mut [u8]) -> Io {
        let mut out = ZIo::default();
        // SAFETY: buf and out are valid for the call.
        unsafe { zns_read(slot as u32, buf.as_mut_ptr(), buf.len() as u32, &mut out) };
        io(out)
    }
    fn close(&mut self, slot: usize) {
        // SAFETY: plain call.
        unsafe { zns_close(slot as u32) }
    }
}

struct Alive;

impl Instances for Alive {
    fn alive(&self, owner: Owner) -> bool {
        // SAFETY: plain call.
        unsafe { zns_alive(owner.vm_epoch, u32::from(owner.slot), owner.generation) != 0 }
    }
}

// ---- state -----------------------------------------------------------------

struct Meta {
    slot: u8,
    generation: u32,
    op: u32,
    sequence: u32,
    created: u32,
    deadline_ms: i32,
    idle_ms: i32,
    check_clock: bool,
    port: u16,
    host_len: usize,
    host: [u8; MAX_HOST],
    path_len: usize,
    path: [u8; MAX_URL],
}

struct State {
    schedule: Schedule<MAX_TRANSFERS>,
    slots: [Option<Transfer<'static>>; MAX_TRANSFERS],
    meta: [Option<Meta>; MAX_TRANSFERS],
    holders: [Holder; MAX_TRANSFERS],
    sequences: [u32; MAX_TRANSFERS],
    ids: TransferIds,
    scratch: [u8; READ_STEP],
    /// (index, sequence, final state) of the last forgotten transfers.
    tombs: [Option<(u32, u32, ZLive)>; TOMBS],
    tomb_next: usize,
}

static STATE: Cell<State> = Cell::new(State {
    schedule: Schedule::new(),
    slots: [const { None }; MAX_TRANSFERS],
    meta: [const { None }; MAX_TRANSFERS],
    holders: [Holder::System; MAX_TRANSFERS],
    sequences: [0; MAX_TRANSFERS],
    ids: TransferIds::new(),
    scratch: [0; READ_STEP],
    tombs: [None; TOMBS],
    tomb_next: 0,
});

/// The body rings. Ring `i` belongs to slot `i`, which holds at most one
/// transfer. Touched only through [`ring`].
static mut RINGS: [[u8; MAX_BUFFER as usize]; MAX_TRANSFERS] =
    [[0; MAX_BUFFER as usize]; MAX_TRANSFERS];

/// The ring of slot `index`.
///
/// # Safety
/// The slot must hold no transfer: its old ring borrow ended when the slot
/// was emptied.
unsafe fn ring(index: usize) -> &'static mut [u8] {
    // SAFETY: the caller upholds the exclusive use of the slot's ring.
    unsafe { &mut *core::ptr::addr_of_mut!(RINGS[index]) }
}

fn with<R>(f: impl FnOnce(&mut State) -> R) -> R {
    STATE.with(f)
}

// ---- helpers ---------------------------------------------------------------

fn message(error: ArgumentError) -> *const u8 {
    // V1's ValueError texts, NUL terminated.
    match error {
        ArgumentError::Url => b"url\0".as_ptr(),
        ArgumentError::Scheme => b"only https:// URLs\0".as_ptr(),
        ArgumentError::Ipv6 => b"IPv6 literals are not supported\0".as_ptr(),
        ArgumentError::Port => b"port\0".as_ptr(),
        ArgumentError::Host => b"host\0".as_ptr(),
        ArgumentError::Path => b"path\0".as_ptr(),
        ArgumentError::Buffer => b"buffer\0".as_ptr(),
        ArgumentError::Deadline => b"deadline\0".as_ptr(),
    }
}

fn parse<'a>(
    url: &'a [u8],
    buffer: i32,
    deadline_ms: i32,
    idle_ms: i32,
) -> Result<(Url<'a>, Options), ArgumentError> {
    // V1: a URL that is not text is "url".
    let text = core::str::from_utf8(url).map_err(|_| ArgumentError::Url)?;
    let parsed = Url::parse(text)?;
    let options = Options::check(buffer, deadline_ms, idle_ms)?;
    Ok((parsed, options))
}

fn bytes<'a>(p: *const u8, n: u32) -> &'a [u8] {
    if p.is_null() || n == 0 {
        &[]
    } else {
        // SAFETY: the C service passes a valid slice.
        unsafe { core::slice::from_raw_parts(p, n as usize) }
    }
}

fn live_of(t: &Transfer<'_>) -> ZLive {
    let (code, detail) = t
        .result()
        .map_or((-1, 0), |(c, d)| (i32::from(c.number()), d));
    let length = t
        .header(b"content-length")
        .and_then(|v| core::str::from_utf8(v).ok())
        .and_then(|v| v.parse::<i32>().ok())
        .unwrap_or(-1);
    ZLive {
        detail,
        received: t.received(),
        delivered: t.delivered(),
        phase: t.phase() as u32,
        ended: t.ended() as u32,
        closed: t.closed() as u32,
        code,
        status: u32::from(t.status()),
        length,
        available: t.available() as u32,
    }
}

fn describe(s: &State, index: usize, out: &mut ZInfo) {
    let (Some(t), Some(m)) = (&s.slots[index], &s.meta[index]) else {
        return;
    };
    out.index = index as u32;
    out.sequence = m.sequence;
    out.id = u32::from(t.id());
    out.slot = u32::from(m.slot);
    out.generation = m.generation;
    out.op = m.op;
    out.created = m.created;
    out.deadline_ms = m.deadline_ms;
    out.idle_ms = m.idle_ms;
    out.check_clock = m.check_clock as u32;
    out.port = u32::from(m.port);
    out.host_len = m.host_len as u32;
    out.path_len = m.path_len as u32;
    out.host = [0; 256];
    out.host[..m.host_len].copy_from_slice(&m.host[..m.host_len]);
    out.path = [0; 260];
    out.path[..m.path_len].copy_from_slice(&m.path[..m.path_len]);
    out.live = live_of(t);
}

fn locate(s: &State, index: u32, sequence: u32) -> Option<usize> {
    let index = index as usize;
    match (s.slots.get(index), s.meta.get(index)) {
        (Some(Some(_)), Some(Some(m))) if m.sequence == sequence => Some(index),
        _ => None,
    }
}

fn forget_empty(s: &mut State) {
    for index in 0..MAX_TRANSFERS {
        if s.slots[index].is_none() {
            s.meta[index] = None;
            s.holders[index] = Holder::System;
        }
    }
}

/// What a transfer is when the service forgets it: its own state if it had
/// ended, else ended with `code` (V1 `_finish` does nothing to a transfer
/// that ended already). Nothing is left to read.
fn final_live(before: &ZLive, code: EndCode) -> ZLive {
    let mut live = *before;
    if live.ended == 0 {
        live.phase = 8;
        live.ended = 1;
        live.code = i32::from(code.number());
        live.detail = 0;
    }
    live.available = 0;
    live
}

fn tombstone(s: &mut State, index: usize, live: ZLive) {
    if let Some(m) = &s.meta[index] {
        let at = s.tomb_next;
        s.tombs[at] = Some((index as u32, m.sequence, live));
        s.tomb_next = (at + 1) % TOMBS;
    }
}

/// The states of all records before a call that may forget some of them.
fn snapshot(s: &State) -> [Option<ZLive>; MAX_TRANSFERS] {
    let mut out = [None; MAX_TRANSFERS];
    for (i, t) in s.slots.iter().enumerate() {
        out[i] = t.as_ref().map(live_of);
    }
    out
}

/// Records the final state of every record the call forgot. Run before
/// `forget_empty`, which drops the sequence numbers.
fn record_forgotten(s: &mut State, before: &[Option<ZLive>; MAX_TRANSFERS], code: EndCode) {
    for index in 0..MAX_TRANSFERS {
        if let (None, Some(live)) = (&s.slots[index], &before[index]) {
            let live = final_live(live, code);
            tombstone(s, index, live);
        }
    }
}

// ---- the service table -----------------------------------------------------

/// The V1 argument checks. 0, or -1 with the ValueError text in `msg`.
///
/// # Safety
/// `url` points to `url_len` bytes and `msg` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_xfer_validate(
    url: *const u8,
    url_len: u32,
    buffer: i32,
    deadline_ms: i32,
    idle_ms: i32,
    msg: *mut *const u8,
) -> i32 {
    match parse(bytes(url, url_len), buffer, deadline_ms, idle_ms) {
        Ok(_) => OK,
        Err(e) => {
            // SAFETY: the caller passes a writable pointer.
            unsafe { *msg = message(e) };
            E_ARGUMENT
        }
    }
}

/// Creates a transfer for the instance, or for system code with `slot` 0xFF.
/// 0, -1 (message), -2 full or -3 memory.
///
/// # Safety
/// `url` points to `url_len` bytes. `out` and `msg` are writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_xfer_open(
    slot: u32,
    generation: u32,
    vm_epoch: u32,
    url: *const u8,
    url_len: u32,
    buffer: i32,
    deadline_ms: i32,
    idle_ms: i32,
    check_clock: u32,
    op: u32,
    now: u32,
    out: *mut ZInfo,
    msg: *mut *const u8,
) -> i32 {
    let (url, options) = match parse(bytes(url, url_len), buffer, deadline_ms, idle_ms) {
        Ok(v) => v,
        Err(e) => {
            // SAFETY: the caller passes a writable pointer.
            unsafe { *msg = message(e) };
            return E_ARGUMENT;
        }
    };
    with(|s| {
        let held = s.slots.iter().filter(|t| t.is_some()).count();
        let mine = s
            .slots
            .iter()
            .zip(&s.meta)
            .filter(|(t, m)| {
                matches!((t, m), (Some(t), Some(m)) if !t.closed()
                    && u32::from(m.slot) == slot && m.generation == generation)
            })
            .count();
        if !has_room(held, mine) {
            return E_FULL;
        }
        let Some(index) = s.slots.iter().position(Option::is_none) else {
            return E_FULL;
        };
        let slots = &s.slots;
        let Some(id) = s
            .ids
            .allocate(|id| slots.iter().flatten().any(|t| t.id() == id))
        else {
            return E_FULL;
        };
        // SAFETY: the slot is empty, so nothing borrows its ring.
        let ring = unsafe { ring(index) };
        let Some(t) = Transfer::new(id, &url, options, check_clock != 0, false, ring, now) else {
            return E_MEMORY;
        };
        let mut meta = Meta {
            slot: slot as u8,
            generation,
            op,
            sequence: 0,
            created: now,
            deadline_ms: options.deadline_ms as i32,
            idle_ms: options.idle_ms as i32,
            check_clock: check_clock != 0,
            port: url.port(),
            host_len: 0,
            host: [0; MAX_HOST],
            path_len: 0,
            path: [0; MAX_URL],
        };
        meta.host_len = url.write_host(&mut meta.host);
        let path = url.path().as_bytes();
        meta.path_len = path.len().min(MAX_URL);
        meta.path[..meta.path_len].copy_from_slice(&path[..meta.path_len]);
        s.sequences[index] = s.sequences[index].wrapping_add(1).max(1);
        meta.sequence = s.sequences[index];
        s.holders[index] = if slot == 0xFF {
            Holder::System
        } else {
            Holder::Instance(Owner {
                vm_epoch,
                slot: slot as u8,
                generation,
            })
        };
        s.slots[index] = Some(t);
        s.meta[index] = Some(meta);
        // SAFETY: the caller passes a writable record.
        describe(s, index, unsafe { &mut *out });
        OK
    })
}

/// The open transfer with this id of the instance, or of any owner with
/// `slot` 0xFF.
///
/// # Safety
/// `out` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_xfer_find(
    slot: u32,
    generation: u32,
    id: u32,
    out: *mut ZInfo,
) -> i32 {
    with(|s| {
        for index in 0..MAX_TRANSFERS {
            if let (Some(t), Some(m)) = (&s.slots[index], &s.meta[index]) {
                if u32::from(t.id()) == id
                    && !t.closed()
                    && (slot == 0xFF || (u32::from(m.slot) == slot && m.generation == generation))
                {
                    // SAFETY: the caller passes a writable record.
                    describe(s, index, unsafe { &mut *out });
                    return OK;
                }
            }
        }
        E_STALE
    })
}

/// The live state of a record, or its final state while a tombstone holds it.
///
/// # Safety
/// `out` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_xfer_live(index: u32, sequence: u32, out: *mut ZLive) -> i32 {
    with(|s| match locate(s, index, sequence) {
        Some(i) => {
            if let Some(t) = s.slots[i].as_ref() {
                // SAFETY: the caller passes a writable record.
                unsafe { *out = live_of(t) };
            }
            OK
        }
        None => match s
            .tombs
            .iter()
            .flatten()
            .find(|(i, q, _)| *i == index && *q == sequence)
        {
            Some((_, _, live)) => {
                // SAFETY: as above.
                unsafe { *out = *live };
                OK
            }
            None => E_STALE,
        },
    })
}

/// Body bytes. The count, `E_CLOSED` after the owner closed, `E_STALE` when
/// the record is gone.
///
/// # Safety
/// `buf` is writable for `len` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_xfer_read(index: u32, sequence: u32, buf: *mut u8, len: u32) -> i32 {
    with(|s| match locate(s, index, sequence) {
        Some(i) => {
            let out = if len == 0 {
                &mut [][..]
            } else {
                // SAFETY: the caller passes a writable buffer.
                unsafe { core::slice::from_raw_parts_mut(buf, len as usize) }
            };
            match s.slots[i].as_mut().and_then(|t| t.read_into(out)) {
                Some(n) => n as i32,
                None => E_CLOSED,
            }
        }
        None => E_STALE,
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_xfer_close(index: u32, sequence: u32) -> i32 {
    with(|s| match locate(s, index, sequence) {
        Some(i) => {
            if let Some(t) = s.slots[i].as_mut() {
                t.close();
            }
            OK
        }
        None => E_STALE,
    })
}

/// A remembered header. The length written, `-1` for none, `E_STALE` when the
/// record is gone.
///
/// # Safety
/// `name` and `out` are valid for `name_len` and `cap` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_xfer_header(
    index: u32,
    sequence: u32,
    name: *const u8,
    name_len: u32,
    out: *mut u8,
    cap: u32,
) -> i32 {
    with(|s| match locate(s, index, sequence) {
        Some(i) => {
            let name = bytes(name, name_len);
            match s.slots[i].as_ref().and_then(|t| t.header(name)) {
                Some(v) => {
                    let n = v.len().min(cap as usize);
                    if n != 0 {
                        // SAFETY: the caller passes a writable buffer.
                        unsafe { core::slice::from_raw_parts_mut(out, n).copy_from_slice(&v[..n]) };
                    }
                    n as i32
                }
                None => -1,
            }
        }
        None => E_STALE,
    })
}

/// V1 `instance_stopped`: the instance's transfers end with `Stopped`,
/// silently, and their records are freed. Works with nothing queued.
#[unsafe(no_mangle)]
pub extern "C" fn znx_xfer_owner_stopped(slot: u32, generation: u32) {
    with(|s| {
        // By ID: `end_all` calls the closure for the held slots only, so a
        // count of the calls is not a slot number.
        let mut mine = [None; MAX_TRANSFERS];
        for (i, m) in s.meta.iter().enumerate() {
            if matches!(m, Some(m) if u32::from(m.slot) == slot && m.generation == generation) {
                mine[i] = s.slots[i].as_ref().map(Transfer::id);
            }
        }
        let before = snapshot(s);
        end_all(&mut s.slots, &mut CNet, EndCode::Stopped, |t| {
            mine.contains(&Some(t.id()))
        });
        record_forgotten(s, &before, EndCode::Stopped);
        forget_empty(s);
    })
}

/// V1 `shutdown`: every transfer ends with `Shutdown`, silently.
#[unsafe(no_mangle)]
pub extern "C" fn znx_xfer_shutdown() {
    with(|s| {
        let before = snapshot(s);
        end_all(&mut s.slots, &mut CNet, EndCode::Shutdown, |_| true);
        record_forgotten(s, &before, EndCode::Shutdown);
        forget_empty(s);
    })
}

/// A new service: forgets the tombstones and the sequence numbers. Every
/// transfer must be gone already (`znx_xfer_shutdown`); a record that is
/// still here is dropped without calling the network and counted in the
/// return value, so the caller can tell.
#[unsafe(no_mangle)]
pub extern "C" fn znx_xfer_reset() -> u32 {
    with(|s| {
        let dropped = s.slots.iter().filter(|t| t.is_some()).count() as u32;
        for slot in s.slots.iter_mut() {
            *slot = None;
        }
        s.meta = [const { None }; MAX_TRANSFERS];
        s.holders = [Holder::System; MAX_TRANSFERS];
        s.tombs = [None; TOMBS];
        s.tomb_next = 0;
        s.schedule = Schedule::new();
        // The sequence numbers and the ID counter go on: a new service never
        // repeats a reference or an ID an old one handed out.
        dropped
    })
}

/// One schedule pass, then delivery for every slot. `link` is the V1 link
/// state, `now` the wrapping millisecond clock.
#[unsafe(no_mangle)]
pub extern "C" fn znx_xfer_poll(link: i32, now: u32) {
    let link = match link {
        0 => Link::Off,
        1 => Link::Joining,
        2 => Link::Up,
        3 => Link::Lost,
        _ => Link::Failed,
    };
    with(|s| {
        let before = snapshot(s);
        {
            let State {
                schedule,
                slots,
                scratch,
                ..
            } = &mut *s;
            poll(schedule, slots, &mut CNet, link, now, scratch);
        }
        record_forgotten(s, &before, EndCode::Cancelled);
        forget_empty(s);
        for index in 0..MAX_TRANSFERS {
            let (Some(m), true) = (&s.meta[index], s.slots[index].is_some()) else {
                continue;
            };
            let (slot, generation, op) = (u32::from(m.slot), m.generation, m.op);
            let mut post = |kind: u16, value: u32| {
                // SAFETY: plain call.
                match unsafe { zns_notify(slot, generation, op, u32::from(kind), value) } {
                    0 => Post::Ok,
                    1 => Post::Full,
                    _ => Post::Stale,
                }
            };
            let Some(t) = s.slots[index].as_mut() else {
                continue;
            };
            let forget = t.deliver(&mut CNet, index, &mut post) == Delivery::Forget;
            let live = live_of(t);
            if forget {
                s.slots[index] = None;
                tombstone(
                    s,
                    index,
                    ZLive {
                        available: 0,
                        ..live
                    },
                );
            }
        }
        forget_empty(s);
    })
}

/// N42: ends every live transfer for a reconnect, once. Adds each
/// `EndCode::Link` end to `*ended` as it happens. The ends are posted by the
/// next `znx_xfer_poll`.
///
/// # Safety
/// `ended` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_xfer_interrupt(ended: *mut u32) {
    with(|s| {
        let before = snapshot(s);
        let State {
            schedule,
            slots,
            holders,
            ..
        } = &mut *s;
        // SAFETY: the caller passes a writable counter.
        let ended = unsafe { &mut *ended };
        interrupt(slots, holders, &Alive, &mut CNet, schedule, ended);
        record_forgotten(s, &before, EndCode::Stopped);
        forget_empty(s);
    })
}

/// Records the service holds.
#[unsafe(no_mangle)]
pub extern "C" fn znx_xfer_held() -> u32 {
    with(|s| s.slots.iter().filter(|t| t.is_some()).count() as u32)
}

/// Transfers that are neither ended nor closed: V1 `live_transfers`.
#[unsafe(no_mangle)]
pub extern "C" fn znx_xfer_live_count() -> u32 {
    with(|s| {
        s.slots
            .iter()
            .flatten()
            .filter(|t| !t.ended() && !t.closed())
            .count() as u32
    })
}

const _: () = {
    assert!(MAX_TRANSFERS <= 32);
    assert!(READ_STEP <= 4096);
};

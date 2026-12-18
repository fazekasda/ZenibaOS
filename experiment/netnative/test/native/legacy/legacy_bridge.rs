// SPDX-License-Identifier: Apache-2.0
//! Test-only service for the N41 facade host test: the core 0 side that N45
//! will write, in miniature, over the real N40 engine.
//!
//! run.sh copies transfer.rs and the leaves it uses (abi.rs, schedule.rs,
//! http/body.rs, http/head.rs, http/legacy.rs) unchanged into net/ next to
//! this file and builds them as one static library, which the unix port
//! links. Nothing in the firmware crate changes.
//!
//! What this file decides: only what the service of zeniba_net_legacy.h
//! needs around the engine. The slot table, the owner of each transfer, the
//! sequence numbers of records, the transfer ids (`TransferIds`), the room
//! rule (`has_room`) and the argument checks (`Url`, `Options`) are the real
//! functions of legacy.rs. The poll, the deliveries, the stop and the
//! shutdown are `poll`, `Transfer::deliver` and `end_all` of transfer.rs.
//! The network is a scripted fake behind `Net`, because the TLS transfer
//! has its own integration row (N40); this one proves the facade over the
//! actual state machine.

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

use net::http::legacy::{
    ArgumentError, EV_END, EV_READABLE, EndCode, MAX_TRANSFERS, Options, TransferIds, Url, has_room,
};
use net::schedule::Schedule;
use net::transfer::{
    Delivery, Eof, Fault, Io, Link, Net, Pending, Post, READ_STEP, Transfer, Want, end_all, poll,
};
use std::sync::Mutex;

const OK: i32 = 0;
const E_ARGUMENT: i32 = -1;
const E_FULL: i32 = -2;
const E_MEMORY: i32 = -3;
const E_STALE: i32 = -4;
const E_CLOSED: i32 = -5;

/// What the C side keeps: `znlg_live_t`.
#[repr(C)]
#[derive(Default, Clone, Copy)]
pub struct ZlbLive {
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

/// What the C side keeps: `znlg_info_t` minus the live state.
#[repr(C)]
pub struct ZlbInfo {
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
    live: ZlbLive,
}

/// The script one transfer's fake network follows.
#[derive(Clone)]
struct Script {
    response: Vec<u8>,
    /// Plaintext bytes one read returns at most.
    pace: usize,
    dns_wait: u32,
    dns_fail: u32,
    connect_wait: u32,
    connect_fail: u32,
    /// After this many response bytes the peer goes silent. Never reached
    /// when it is larger than the response.
    stall_at: usize,
    /// End the stream with a close_notify after the response (else FIN
    /// without it).
    notify: bool,
}

impl Default for Script {
    fn default() -> Self {
        Self {
            response: Vec::new(),
            pace: 700,
            dns_wait: 0,
            dns_fail: 0,
            connect_wait: 0,
            connect_fail: 0,
            stall_at: usize::MAX,
            notify: true,
        }
    }
}

#[derive(Default)]
struct Conn {
    script: Script,
    dns_polls: u32,
    connect_polls: u32,
    handshaken: bool,
    off: usize,
    written: Vec<u8>,
    requests: u32,
    closes: u32,
    dns_cancels: u32,
    dns_started: u32,
}

struct FakeNet {
    year: i32,
    conns: [Conn; MAX_TRANSFERS],
}

impl Net for FakeNet {
    type Addr = u32;

    fn utc_year(&mut self) -> i32 {
        self.year
    }
    fn dns_start(&mut self, slot: usize, _host: &[u8]) -> Result<(), u32> {
        self.conns[slot].dns_started += 1;
        self.conns[slot].dns_polls = 0;
        Ok(())
    }
    fn dns_poll(&mut self, slot: usize) -> Pending<u32> {
        let c = &mut self.conns[slot];
        if c.dns_polls < c.script.dns_wait {
            c.dns_polls += 1;
            return Pending::Waiting;
        }
        if c.script.dns_fail != 0 {
            return Pending::Failed(c.script.dns_fail);
        }
        Pending::Ready(0x7f00_0001)
    }
    fn dns_cancel(&mut self, slot: usize) {
        self.conns[slot].dns_cancels += 1;
    }
    fn connect(&mut self, slot: usize, _addr: u32, _port: u16) -> Result<(), u32> {
        self.conns[slot].connect_polls = 0;
        Ok(())
    }
    fn connect_poll(&mut self, slot: usize) -> Pending<()> {
        let c = &mut self.conns[slot];
        if c.connect_polls < c.script.connect_wait {
            c.connect_polls += 1;
            return Pending::Waiting;
        }
        if c.script.connect_fail != 0 {
            return Pending::Failed(c.script.connect_fail);
        }
        Pending::Ready(())
    }
    fn tls_start(&mut self, _slot: usize, _host: &[u8], _check: bool, _year: i32) -> Result<(), Fault> {
        Ok(())
    }
    fn handshake(&mut self, slot: usize) -> Io {
        self.conns[slot].handshaken = true;
        Io::Done(0)
    }
    fn write(&mut self, slot: usize, data: &[u8]) -> Io {
        let c = &mut self.conns[slot];
        if !c.handshaken {
            return Io::Failed(Fault {
                kind: net::transfer::FaultKind::Transport,
                detail: 99,
            });
        }
        c.written.extend_from_slice(data);
        c.requests += 1;
        Io::Done(data.len())
    }
    fn read(&mut self, slot: usize, out: &mut [u8]) -> Io {
        let c = &mut self.conns[slot];
        let limit = c.script.response.len().min(c.script.stall_at);
        if c.off >= c.script.response.len() {
            return Io::Eof(if c.script.notify { Eof::Notify } else { Eof::Transport });
        }
        if c.off >= limit {
            return Io::WouldBlock(Want::Read);
        }
        let n = out.len().min(c.script.pace).min(limit - c.off);
        out[..n].copy_from_slice(&c.script.response[c.off..c.off + n]);
        c.off += n;
        Io::Done(n)
    }
    fn close(&mut self, slot: usize) {
        self.conns[slot].closes += 1;
    }
}

struct Meta {
    slot: u8,
    generation: u32,
    op: u32,
    sequence: u32,
    created: u32,
    deadline_ms: i32,
    idle_ms: i32,
    check_clock: bool,
    host: Vec<u8>,
    port: u16,
    path: Vec<u8>,
}

struct State {
    schedule: Schedule<MAX_TRANSFERS>,
    slots: [Option<Transfer<'static>>; MAX_TRANSFERS],
    meta: [Option<Meta>; MAX_TRANSFERS],
    sequences: [u32; MAX_TRANSFERS],
    ids: TransferIds,
    scratch: [u8; READ_STEP],
    net: FakeNet,
    scripts: std::collections::VecDeque<Script>,
    now: u32,
    /// Opens that fail with E_MEMORY, counted down.
    fail_open: u32,
    /// Final states of the last forgotten transfers: (index, sequence, state).
    tombs: [Option<(u32, u32, ZlbLive)>; 8],
    tomb_next: usize,
}

static STATE: Mutex<Option<Box<State>>> = Mutex::new(None);

fn with<R>(f: impl FnOnce(&mut State) -> R) -> R {
    let mut guard = STATE.lock().unwrap_or_else(|e| e.into_inner());
    let state = guard.get_or_insert_with(|| {
        Box::new(State {
            schedule: Schedule::new(),
            slots: [const { None }; MAX_TRANSFERS],
            meta: [const { None }; MAX_TRANSFERS],
            sequences: [0; MAX_TRANSFERS],
            ids: TransferIds::new(),
            scratch: [0; READ_STEP],
            net: FakeNet {
                year: 2026,
                conns: [const { Conn::default_const() }; MAX_TRANSFERS],
            },
            scripts: Default::default(),
            now: 1000,
            fail_open: 0,
            tombs: [None; 8],
            tomb_next: 0,
        })
    });
    f(state)
}

impl Conn {
    const fn default_const() -> Self {
        Self {
            script: Script {
                response: Vec::new(),
                pace: 700,
                dns_wait: 0,
                dns_fail: 0,
                connect_wait: 0,
                connect_fail: 0,
                stall_at: usize::MAX,
                notify: true,
            },
            dns_polls: 0,
            connect_polls: 0,
            handshaken: false,
            off: 0,
            written: Vec::new(),
            requests: 0,
            closes: 0,
            dns_cancels: 0,
            dns_started: 0,
        }
    }
}

unsafe extern "C" {
    /// znlg_notify() of the facade, through the test binding. 0 ok, 1 full,
    /// 2 stale.
    fn zlb_notify(slot: u32, generation: u32, op: u32, kind: u32, arg: u32) -> i32;
}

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

fn check(
    url: *const u8,
    url_len: u32,
    buffer: i32,
    deadline_ms: i32,
    idle_ms: i32,
) -> Result<(String, Options), ArgumentError> {
    let bytes = unsafe { std::slice::from_raw_parts(url, url_len as usize) };
    // V1: a URL that is not text is "url".
    let text = std::str::from_utf8(bytes).map_err(|_| ArgumentError::Url)?;
    let parsed = Url::parse(text)?;
    let options = Options::check(buffer, deadline_ms, idle_ms)?;
    let _ = parsed;
    Ok((text.to_string(), options))
}

/// Checks the arguments. 0, or -1 with the message text.
#[unsafe(no_mangle)]
pub extern "C" fn zlb_validate(
    url: *const u8,
    url_len: u32,
    buffer: i32,
    deadline_ms: i32,
    idle_ms: i32,
    msg: *mut *const u8,
) -> i32 {
    match check(url, url_len, buffer, deadline_ms, idle_ms) {
        Ok(_) => OK,
        Err(e) => {
            unsafe { *msg = message(e) };
            E_ARGUMENT
        }
    }
}

fn describe(s: &State, index: usize, out: &mut ZlbInfo) {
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
    out.host_len = m.host.len() as u32;
    out.path_len = m.path.len() as u32;
    out.host = [0; 256];
    out.host[..m.host.len()].copy_from_slice(&m.host);
    out.path = [0; 260];
    out.path[..m.path.len()].copy_from_slice(&m.path);
    out.live = live_of(t);
}

fn live_of(t: &Transfer<'_>) -> ZlbLive {
    let (code, detail) = t.result().map_or((-1, 0), |(c, d)| (i32::from(c.number()), d));
    let length = t
        .header(b"content-length")
        .and_then(|v| std::str::from_utf8(v).ok())
        .and_then(|v| v.parse::<i32>().ok())
        .unwrap_or(-1);
    ZlbLive {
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

/// Creates a transfer for the owner. The script queue gives its network.
/// 0, -1 (message), -2 full or -3 memory.
#[unsafe(no_mangle)]
pub extern "C" fn zlb_open(
    slot: u32,
    generation: u32,
    url: *const u8,
    url_len: u32,
    buffer: i32,
    deadline_ms: i32,
    idle_ms: i32,
    check_clock: u32,
    op: u32,
    out: *mut ZlbInfo,
    msg: *mut *const u8,
) -> i32 {
    let (text, options) = match check(url, url_len, buffer, deadline_ms, idle_ms) {
        Ok(v) => v,
        Err(e) => {
            unsafe { *msg = message(e) };
            return E_ARGUMENT;
        }
    };
    let url = Url::parse(&text).expect("checked");
    with(|s| {
        let held = s.slots.iter().filter(|t| t.is_some()).count();
        let mine = s
            .slots
            .iter()
            .zip(&s.meta)
            .filter(|(t, m)| {
                matches!((t, m), (Some(t), Some(m)) if !t.closed()
                    && m.slot == slot as u8 && m.generation == generation)
            })
            .count();
        if !has_room(held, mine) {
            return E_FULL;
        }
        if s.fail_open > 0 {
            s.fail_open -= 1;
            if s.fail_open == 0 {
                return E_MEMORY;
            }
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
        let ring: &'static mut [u8] = Box::leak(vec![0u8; options.buffer as usize].into_boxed_slice());
        let now = s.now;
        let Some(t) = Transfer::new(id, &url, options, check_clock != 0, false, ring, now) else {
            return E_MEMORY;
        };
        let mut host = [0u8; net::http::legacy::MAX_HOST];
        let host_len = url.write_host(&mut host);
        s.sequences[index] = s.sequences[index].wrapping_add(1).max(1);
        s.net.conns[index] = Conn {
            script: s.scripts.pop_front().unwrap_or_default(),
            ..Conn::default()
        };
        s.slots[index] = Some(t);
        s.meta[index] = Some(Meta {
            slot: slot as u8,
            generation,
            op,
            sequence: s.sequences[index],
            created: now,
            deadline_ms: options.deadline_ms as i32,
            idle_ms: options.idle_ms as i32,
            check_clock: check_clock != 0,
            host: host[..host_len].to_vec(),
            port: url.port(),
            path: url.path().as_bytes().to_vec(),
        });
        describe(s, index, unsafe { &mut *out });
        OK
    })
}

/// The owner's open transfer with this id.
#[unsafe(no_mangle)]
pub extern "C" fn zlb_find(slot: u32, generation: u32, id: u32, out: *mut ZlbInfo) -> i32 {
    with(|s| {
        for index in 0..MAX_TRANSFERS {
            if let (Some(t), Some(m)) = (&s.slots[index], &s.meta[index]) {
                if u32::from(t.id()) == id
                    && !t.closed()
                    && (slot == 0xFF || (u32::from(m.slot) == slot && m.generation == generation))
                {
                    describe(s, index, unsafe { &mut *out });
                    return OK;
                }
            }
        }
        E_STALE
    })
}

fn locate(s: &mut State, index: u32, sequence: u32) -> Option<usize> {
    let index = index as usize;
    match (s.slots.get(index), s.meta.get(index)) {
        (Some(Some(_)), Some(Some(m))) if m.sequence == sequence => Some(index),
        _ => None,
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn zlb_live(index: u32, sequence: u32, out: *mut ZlbLive) -> i32 {
    with(|s| match locate(s, index, sequence) {
        Some(i) => {
            unsafe { *out = live_of(s.slots[i].as_ref().expect("located")) };
            OK
        }
        None => match s.tombs.iter().flatten().find(|(i, q, _)| *i == index && *q == sequence) {
            Some((_, _, live)) => {
                unsafe { *out = *live };
                OK
            }
            None => E_STALE,
        },
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zlb_read(index: u32, sequence: u32, buf: *mut u8, len: u32) -> i32 {
    with(|s| match locate(s, index, sequence) {
        Some(i) => {
            let out = unsafe { std::slice::from_raw_parts_mut(buf, len as usize) };
            match s.slots[i].as_mut().expect("located").read_into(out) {
                Some(n) => n as i32,
                None => E_CLOSED,
            }
        }
        None => E_STALE,
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zlb_close(index: u32, sequence: u32) -> i32 {
    with(|s| match locate(s, index, sequence) {
        Some(i) => {
            s.slots[i].as_mut().expect("located").close();
            OK
        }
        None => E_STALE,
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zlb_header(
    index: u32,
    sequence: u32,
    name: *const u8,
    name_len: u32,
    out: *mut u8,
    cap: u32,
) -> i32 {
    with(|s| match locate(s, index, sequence) {
        Some(i) => {
            let name = unsafe { std::slice::from_raw_parts(name, name_len as usize) };
            match s.slots[i].as_ref().expect("located").header(name) {
                Some(v) => {
                    let n = v.len().min(cap as usize);
                    unsafe { std::slice::from_raw_parts_mut(out, n).copy_from_slice(&v[..n]) };
                    n as i32
                }
                None => -1,
            }
        }
        None => E_STALE,
    })
}

fn forget_empty(s: &mut State) {
    for index in 0..MAX_TRANSFERS {
        if s.slots[index].is_none() {
            s.meta[index] = None;
        }
    }
}

/// V1 `instance_stopped`: the owner's transfers end with Stopped, silently,
/// and their records are freed. Works with nothing queued for the owner.
#[unsafe(no_mangle)]
pub extern "C" fn zlb_owner_stopped(slot: u32, generation: u32) {
    with(|s| {
        let owners: Vec<(u16, bool)> = (0..MAX_TRANSFERS)
            .map(|i| {
                let mine = matches!(&s.meta[i], Some(m) if u32::from(m.slot) == slot && m.generation == generation);
                (s.slots[i].as_ref().map_or(0, |t| t.id()), mine)
            })
            .collect();
        let before = snapshot(s);
        end_all(&mut s.slots, &mut s.net, EndCode::Stopped, |t| {
            owners.iter().any(|(id, mine)| *mine && *id == t.id())
        });
        record_forgotten(s, &before, EndCode::Stopped);
        forget_empty(s);
    })
}

/// V1 `shutdown`: every transfer ends with Shutdown, silently.
#[unsafe(no_mangle)]
pub extern "C" fn zlb_shutdown() {
    with(|s| {
        let before = snapshot(s);
        end_all(&mut s.slots, &mut s.net, EndCode::Shutdown, |_| true);
        record_forgotten(s, &before, EndCode::Shutdown);
        forget_empty(s);
    })
}

/// One schedule pass, then delivery for every slot, as N45 will run it.
#[unsafe(no_mangle)]
pub extern "C" fn zlb_poll(link: i32, now: u32) {
    let link = match link {
        0 => Link::Off,
        1 => Link::Joining,
        2 => Link::Up,
        3 => Link::Lost,
        _ => Link::Failed,
    };
    with(|s| {
        s.now = now;
        let before = snapshot(s);
        let State { schedule, slots, scratch, net, .. } = &mut *s;
        poll(schedule, slots, net, link, now, scratch);
        record_forgotten(s, &before, EndCode::Cancelled);
        forget_empty(s);
        for index in 0..MAX_TRANSFERS {
            let (Some(m), true) = (&s.meta[index], s.slots[index].is_some()) else {
                continue;
            };
            let (slot, generation, op) = (u32::from(m.slot), m.generation, m.op);
            let mut post = |kind: u16, value: u32| {
                match unsafe { zlb_notify(slot, generation, op, u32::from(kind), value) } {
                    0 => Post::Ok,
                    1 => Post::Full,
                    _ => Post::Stale,
                }
            };
            let State { slots, net, .. } = &mut *s;
            let t = slots[index].as_mut().expect("checked");
            let forget = t.deliver(net, index, &mut post) == Delivery::Forget;
            let live = live_of(t);
            if forget {
                slots[index] = None;
                tombstone(s, index, ZlbLive { available: 0, ..live });
            }
        }
        forget_empty(s);
    })
}

// ---- test controls --------------------------------------------------------

#[unsafe(no_mangle)]
pub extern "C" fn zlb_reset() {
    *STATE.lock().unwrap_or_else(|e| e.into_inner()) = None;
}

/// Queues the script of the next transfer to open.
#[unsafe(no_mangle)]
pub extern "C" fn zlb_script(
    response: *const u8,
    len: u32,
    pace: u32,
    dns_wait: u32,
    dns_fail: u32,
    connect_wait: u32,
    connect_fail: u32,
    stall_at: u32,
    notify: u32,
) {
    let response = unsafe { std::slice::from_raw_parts(response, len as usize) }.to_vec();
    with(|s| {
        s.scripts.push_back(Script {
            response,
            pace: pace as usize,
            dns_wait,
            dns_fail,
            connect_wait,
            connect_fail,
            stall_at: if stall_at == u32::MAX { usize::MAX } else { stall_at as usize },
            notify: notify != 0,
        })
    });
}

#[unsafe(no_mangle)]
pub extern "C" fn zlb_set_year(year: i32) {
    with(|s| s.net.year = year);
}

/// Makes the n-th open from now fail with E_MEMORY.
#[unsafe(no_mangle)]
pub extern "C" fn zlb_fail_open(n: u32) {
    with(|s| s.fail_open = n);
}

/// What the fake network of record `index` saw.
#[repr(C)]
pub struct ZlbConn {
    requests: u32,
    closes: u32,
    dns_cancels: u32,
    dns_started: u32,
    request_len: u32,
}

#[unsafe(no_mangle)]
pub extern "C" fn zlb_conn(index: u32, out: *mut ZlbConn, request: *mut u8, cap: u32) -> i32 {
    with(|s| {
        let Some(c) = s.net.conns.get(index as usize) else {
            return E_STALE;
        };
        let n = c.written.len().min(cap as usize);
        unsafe { std::slice::from_raw_parts_mut(request, n).copy_from_slice(&c.written[..n]) };
        unsafe {
            *out = ZlbConn {
                requests: c.requests,
                closes: c.closes,
                dns_cancels: c.dns_cancels,
                dns_started: c.dns_started,
                request_len: c.written.len() as u32,
            }
        };
        OK
    })
}

/// Records the service holds.
#[unsafe(no_mangle)]
pub extern "C" fn zlb_held() -> u32 {
    with(|s| s.slots.iter().filter(|t| t.is_some()).count() as u32)
}

/// The record index of transfer `id`, or -1.
#[unsafe(no_mangle)]
pub extern "C" fn zlb_index_of(id: u32) -> i32 {
    with(|s| {
        s.slots
            .iter()
            .position(|t| matches!(t, Some(t) if u32::from(t.id()) == id))
            .map_or(-1, |i| i as i32)
    })
}

const _: () = {
    let _ = (EV_END, EV_READABLE);
};

// ---- final states of forgotten transfers -----------------------------------

/// What a transfer is when the service forgets it: its own state if it had
/// ended, else ended with `code` (V1 `_finish` does nothing to a transfer that
/// ended already). Nothing is left to read.
fn final_live(before: &ZlbLive, code: EndCode) -> ZlbLive {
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

fn tombstone(s: &mut State, index: usize, live: ZlbLive) {
    if let Some(m) = &s.meta[index] {
        let at = s.tomb_next;
        s.tombs[at] = Some((index as u32, m.sequence, live));
        s.tomb_next = (at + 1) % s.tombs.len();
    }
}

/// The states of all records before a call that may forget some of them.
fn snapshot(s: &State) -> [Option<ZlbLive>; MAX_TRANSFERS] {
    let mut out = [None; MAX_TRANSFERS];
    for (i, t) in s.slots.iter().enumerate() {
        out[i] = t.as_ref().map(live_of);
    }
    out
}

/// Records the final state of every record the call forgot. Run before
/// `forget_empty`, which drops the sequence numbers.
fn record_forgotten(s: &mut State, before: &[Option<ZlbLive>; MAX_TRANSFERS], code: EndCode) {
    for index in 0..MAX_TRANSFERS {
        if let (None, Some(live)) = (&s.slots[index], &before[index]) {
            let live = final_live(live, code);
            tombstone(s, index, live);
        }
    }
}

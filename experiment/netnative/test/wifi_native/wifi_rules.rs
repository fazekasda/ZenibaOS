// SPDX-License-Identifier: Apache-2.0
//! Test-only C calls over the profile, trial and reconnect rules of
//! firmware/src/net (N16 to N20, N24) for the N43 binding
//! (firmware/runtime/zeniba_wifi_native.c). The Nix check copies the Rust
//! files below into net/ next to this file, unchanged, and builds them as one
//! static library for the unix test port. The production export of this table
//! belongs to the row that links Rust into the native image (N45).
//!
//! Every function only forwards: the rules are those of join.rs and
//! profile_edit.rs. The two pieces this file adds are the `Volume` over the
//! N18 adapter (firmware/net/profile_vfs.c, linked into the port) and the
//! `Service` over the C service table of zeniba_wifi_native.h. One `Wifi`
//! and one `Profiles` per process, behind one lock, as the module's caller
//! duties require.

#![allow(dead_code)]

mod net {
    pub mod abi;
    pub mod join;
    pub mod profile;
    pub mod profile_codec;
    pub mod profile_edit;
    pub mod profile_store;
    pub mod station;
}

use net::join::{
    Applied, Disabled, Forgot, JoinArgs, Link, OfflineError, Op, Outcome, Phase, Raised, Reason,
    Refusal, Service, Source, Step, Trial, Wifi,
};
use net::profile::{Key, Ssid, Summary};
use net::profile_edit::{EditError, Profiles};
use net::profile_store::{Name, VfsError, Volume};
use net::station::Failure;
use std::fmt::{self, Write};
use std::sync::Mutex;
use std::sync::atomic::{AtomicPtr, Ordering};

const NETS: usize = 4;
const SSID_MAX: usize = 32;
const TEXT: usize = 192;

// ---- the C records of zeniba_wifi_native.h ----

#[repr(C)]
#[derive(Copy, Clone)]
pub struct ZNet {
    len: u8,
    secured: u8,
    ssid: [u8; SSID_MAX],
}

#[repr(C)]
pub struct ZSummary {
    state: u8,
    source: u8,
    selected: u8,
    count: u8,
    reason_len: u16,
    reason: [u8; TEXT],
    nets: [ZNet; NETS],
}

#[repr(C)]
pub struct ZErr {
    kind: u8,
    err: i32,
    len: u16,
    text: [u8; TEXT],
}

#[repr(C)]
pub struct ZOutcome {
    state: u8,
    interrupted: u32,
    reason_len: u16,
    reason: [u8; TEXT],
}

#[repr(C)]
pub struct ZOp {
    first: u32,
    last: u32,
    outcome: ZOutcome,
}

#[repr(C)]
pub struct ZTrial {
    n: u32,
    interrupted: u32,
    mode: u8,
    phase: u8,
    failure: u8,
    ssid_len: u8,
    ssid: [u8; SSID_MAX],
    reason_len: u16,
    reason: [u8; TEXT],
}

#[repr(C)]
pub struct ZDisabled {
    interrupted: u32,
    saved: u8,
    reason_len: u16,
    reason: [u8; TEXT],
}

#[repr(C)]
pub struct ZForgot {
    summary: ZSummary,
    disconnected: u8,
    interrupted: u32,
}

/// `zwn_service_t`, field for field.
#[repr(C)]
pub struct ZService {
    system: unsafe extern "C" fn() -> i32,
    interrupt: unsafe extern "C" fn(*mut u32, *mut i32) -> i32,
    leave: unsafe extern "C" fn(*mut i32) -> i32,
    configure: unsafe extern "C" fn(*const u8, usize, *const u8, usize, *mut i32) -> i32,
    join: unsafe extern "C" fn(u32, i32, *mut i32) -> i32,
    off: unsafe extern "C" fn(),
    fail: unsafe extern "C" fn(i32),
    link: unsafe extern "C" fn() -> i32,
    joins: unsafe extern "C" fn() -> u32,
    network: unsafe extern "C" fn(*mut u8, usize) -> i32,
    failure: unsafe extern "C" fn() -> i32,
}

// ---- text ----

/// A fixed buffer that truncates instead of failing.
struct Text<'a> {
    buf: &'a mut [u8],
    len: usize,
}

impl Write for Text<'_> {
    fn write_str(&mut self, s: &str) -> fmt::Result {
        let room = self.buf.len() - self.len;
        let n = s.len().min(room);
        self.buf[self.len..self.len + n].copy_from_slice(&s.as_bytes()[..n]);
        self.len += n;
        Ok(())
    }
}

fn text(buf: &mut [u8; TEXT], what: impl fmt::Display) -> u16 {
    let mut t = Text { buf, len: 0 };
    let _ = write!(t, "{what}");
    t.len as u16
}

// ---- the volume over firmware/net/profile_vfs.c ----

#[repr(C)]
#[derive(Default)]
struct Txn {
    generation: u32,
    last_errno: i32,
    open: u8,
}

unsafe extern "C" {
    fn zpv_attached() -> i32;
    fn zpv_begin(t: *mut Txn) -> i32;
    fn zpv_end(t: *mut Txn);
    fn zpv_read(t: *mut Txn, name: i32, buf: *mut u8, cap: usize, len: *mut usize) -> i32;
    fn zpv_write(t: *mut Txn, name: i32, data: *const u8, len: usize) -> i32;
    fn zpv_rename(t: *mut Txn, from: i32, to: i32) -> i32;
}

struct CVol {
    txn: Txn,
}

fn vfs(rc: i32) -> Result<(), VfsError> {
    Err(match rc {
        0 => return Ok(()),
        1 => VfsError::NotFound,
        2 => VfsError::Io,
        3 => VfsError::NoDevice,
        4 => VfsError::Stale,
        5 => VfsError::Busy,
        6 => VfsError::NoMemory,
        _ => VfsError::Invalid,
    })
}

const fn file(name: Name) -> i32 {
    match name {
        Name::File => 0,
        Name::Temp => 1,
    }
}

impl Volume for CVol {
    fn unavailable(&self) -> Option<&'static str> {
        // SAFETY: plain query.
        if unsafe { zpv_attached() } != 0 {
            None
        } else {
            Some("released")
        }
    }
    fn begin(&mut self) -> Result<(), VfsError> {
        // SAFETY: the transaction lives as long as this value.
        vfs(unsafe { zpv_begin(&mut self.txn) })
    }
    fn end(&mut self) {
        // SAFETY: as begin.
        unsafe { zpv_end(&mut self.txn) }
    }
    fn read(&mut self, name: Name, buf: &mut [u8]) -> Result<usize, VfsError> {
        let mut len = 0usize;
        // SAFETY: buf and len are valid for the call.
        vfs(unsafe {
            zpv_read(
                &mut self.txn,
                file(name),
                buf.as_mut_ptr(),
                buf.len(),
                &mut len,
            )
        })?;
        Ok(len)
    }
    fn write(&mut self, name: Name, data: &[u8]) -> Result<(), VfsError> {
        // SAFETY: data is valid for the call.
        vfs(unsafe { zpv_write(&mut self.txn, file(name), data.as_ptr(), data.len()) })
    }
    fn rename(&mut self, from: Name, to: Name) -> Result<(), VfsError> {
        // SAFETY: plain call.
        vfs(unsafe { zpv_rename(&mut self.txn, file(from), file(to)) })
    }
}

// ---- the service over zwn_service_t ----

fn raised(rc: i32, err: i32) -> Result<(), Raised> {
    match rc {
        0 => Ok(()),
        1 => Err(Raised {
            kind: "OSError",
            errno: Some(err),
        }),
        3 => Err(Raised {
            kind: "MemoryError",
            errno: None,
        }),
        _ => Err(Raised {
            kind: "RuntimeError",
            errno: None,
        }),
    }
}

struct CSvc {
    p: &'static ZService,
    net: [u8; SSID_MAX],
    net_len: Option<usize>,
}

impl CSvc {
    fn new(p: &'static ZService) -> Self {
        let mut s = Self {
            p,
            net: [0; SSID_MAX],
            net_len: None,
        };
        s.refresh();
        s
    }
    fn refresh(&mut self) {
        // SAFETY: the buffer holds SSID_MAX bytes.
        let n = unsafe { (self.p.network)(self.net.as_mut_ptr(), SSID_MAX) };
        self.net_len = usize::try_from(n).ok().filter(|&n| n <= SSID_MAX);
    }
}

impl Service for CSvc {
    fn system(&self) -> bool {
        // SAFETY: plain call.
        unsafe { (self.p.system)() != 0 }
    }
    fn interrupt(&mut self, ended: &mut u32) -> Result<(), Raised> {
        let mut err = 0;
        // SAFETY: both pointers are valid for the call.
        let rc = unsafe { (self.p.interrupt)(ended, &mut err) };
        raised(rc, err)
    }
    fn leave(&mut self) -> Result<(), Raised> {
        let mut err = 0;
        // SAFETY: valid pointer.
        let rc = unsafe { (self.p.leave)(&mut err) };
        raised(rc, err)
    }
    fn configure(&mut self, network: Option<(&Ssid, &Key)>) -> Result<(), Raised> {
        let mut err = 0;
        let rc = match network {
            // SAFETY: the slices are valid for the call.
            Some((s, k)) => unsafe {
                (self.p.configure)(
                    s.as_bytes().as_ptr(),
                    s.as_bytes().len(),
                    k.secret().as_ptr(),
                    k.secret().len(),
                    &mut err,
                )
            },
            None => unsafe {
                (self.p.configure)(std::ptr::null(), 0, std::ptr::null(), 0, &mut err)
            },
        };
        self.refresh();
        raised(rc, err)
    }
    fn join(&mut self, timeout_ms: u32, once: bool) -> Result<(), Raised> {
        let mut err = 0;
        // SAFETY: valid pointer.
        let rc = unsafe { (self.p.join)(timeout_ms, once as i32, &mut err) };
        raised(rc, err)
    }
    fn off(&mut self) {
        // SAFETY: plain call.
        unsafe { (self.p.off)() }
    }
    fn fail(&mut self, radio: bool) {
        // SAFETY: plain call.
        unsafe { (self.p.fail)(radio as i32) }
    }
    fn link(&self) -> Link {
        // SAFETY: plain call.
        match unsafe { (self.p.link)() } {
            1 => Link::Joining,
            2 => Link::Up,
            3 => Link::Lost,
            4 => Link::Failed,
            _ => Link::Off,
        }
    }
    fn joins(&self) -> u32 {
        // SAFETY: plain call.
        unsafe { (self.p.joins)() }
    }
    fn network(&self) -> Option<&[u8]> {
        self.net_len.map(|n| &self.net[..n])
    }
    fn failure(&self) -> Option<Failure> {
        // SAFETY: plain call.
        match unsafe { (self.p.failure)() } {
            0 => Some(Failure::Timeout),
            1 => Some(Failure::NotFound),
            2 => Some(Failure::Rejected),
            3 => Some(Failure::NoAddress),
            4 => Some(Failure::Join),
            5 => Some(Failure::Radio),
            _ => None,
        }
    }
}

// ---- state ----

struct Shim {
    wifi: Wifi,
    profiles: Profiles,
}

static SHIM: Mutex<Shim> = Mutex::new(Shim {
    wifi: Wifi::new(),
    profiles: Profiles::new(),
});
static SERVICE: AtomicPtr<ZService> = AtomicPtr::new(std::ptr::null_mut());

fn service() -> Option<CSvc> {
    // SAFETY: the binding passes a table that outlives its attachment.
    let p = unsafe { SERVICE.load(Ordering::Acquire).as_ref() };
    p.map(CSvc::new)
}

fn with<R>(f: impl FnOnce(&mut Shim, Option<&mut CSvc>, &mut CVol) -> R) -> R {
    let mut g = SHIM.lock().unwrap_or_else(|e| e.into_inner());
    let mut svc = service();
    let mut vol = CVol {
        txn: Txn::default(),
    };
    f(&mut g, svc.as_mut(), &mut vol)
}

// ---- conversions ----

fn bytes<'a>(p: *const u8, n: usize) -> &'a [u8] {
    if p.is_null() {
        &[]
    } else {
        // SAFETY: the binding passes a valid slice.
        unsafe { std::slice::from_raw_parts(p, n) }
    }
}

fn opt<'a>(p: *const u8, n: usize) -> Option<&'a [u8]> {
    if p.is_null() { None } else { Some(bytes(p, n)) }
}

fn put_summary(s: &Summary, out: &mut ZSummary) {
    use net::profile::{Source as Src, State};
    out.state = match s.state() {
        State::Ok => 0,
        State::Absent => 1,
        State::Malformed => 2,
        State::Unreadable => 3,
        State::Unavailable => 4,
    };
    out.source = match s.source() {
        None => 0,
        Some(Src::Saved) => 1,
        Some(Src::Temporary) => 2,
    };
    out.reason_len = text(&mut out.reason, s.reason());
    out.selected = 0xFF;
    out.count = 0;
    for (i, n) in s.networks().enumerate() {
        let b = n.ssid().as_bytes();
        out.nets[i].len = b.len() as u8;
        out.nets[i].secured = n.secured() as u8;
        out.nets[i].ssid = [0; SSID_MAX];
        out.nets[i].ssid[..b.len()].copy_from_slice(b);
        out.count += 1;
        if s.selected().is_some_and(|sel| sel.ssid().as_bytes() == b) {
            out.selected = i as u8;
        }
    }
}

fn put_edit(e: EditError, err: &mut ZErr) -> i32 {
    let (kind, no) = (e.kind(), e.errno());
    err.kind = match kind {
        "MalformedError" => 2,
        "FullError" => 3,
        "OSError" => 4,
        "MemoryError" => 5,
        _ => 1,
    };
    err.err = no.unwrap_or(0);
    err.len = text(&mut err.text, e);
    err.kind as i32
}

fn put_refusal(r: Refusal, err: &mut ZErr) -> i32 {
    match r {
        Refusal::Edit(e) => put_edit(e, err),
        Refusal::Refused(reason) => {
            err.kind = 6;
            err.err = 0;
            err.len = text(&mut err.text, reason);
            6
        }
    }
}

fn put_offline(e: OfflineError, err: &mut ZErr) -> i32 {
    match e {
        OfflineError::Refused(r) => put_refusal(r, err),
        OfflineError::Raised(r) => {
            err.kind = match (r.kind, r.errno) {
                ("OSError", _) => 4,
                ("MemoryError", _) => 5,
                _ => 6,
            };
            err.err = r.errno.unwrap_or(0);
            err.len = text(&mut err.text, Reason::Raised(Step::EndingTransfers, r));
            err.kind as i32
        }
    }
}

fn put_outcome(o: &Outcome, out: &mut ZOutcome) {
    out.state = match o.state {
        Applied::Joining => 0,
        Applied::Off => 1,
        Applied::Refused => 2,
        Applied::Failed => 3,
        Applied::Expired => 4,
    };
    out.interrupted = o.interrupted;
    out.reason_len = text(&mut out.reason, o.reason);
}

fn put_trial(t: &Trial, out: &mut ZTrial) {
    use net::join::Mode;
    out.n = t.n();
    out.interrupted = t.interrupted();
    out.mode = match t.mode() {
        Mode::Once => 1,
        Mode::Saved => 2,
    };
    out.phase = match t.phase() {
        Phase::Joining => 0,
        Phase::Connected => 1,
        Phase::Saved => 2,
        Phase::ConnectedNotSaved => 3,
        Phase::Failed => 4,
        Phase::Cancelled => 5,
    };
    out.failure = match t.failure() {
        Some(Failure::Timeout) => 0,
        Some(Failure::NotFound) => 1,
        Some(Failure::Rejected) => 2,
        Some(Failure::NoAddress) => 3,
        Some(Failure::Join) => 4,
        Some(Failure::Radio) => 5,
        None => 0xFF,
    };
    let b = t.ssid().as_bytes();
    out.ssid_len = b.len() as u8;
    out.ssid = [0; SSID_MAX];
    out.ssid[..b.len()].copy_from_slice(b);
    out.reason_len = text(&mut out.reason, t.reason());
}

fn put_forgot(f: &Forgot, out: &mut ZForgot) {
    put_summary(&f.forgotten.summary, &mut out.summary);
    out.disconnected = f.disconnected as u8;
    out.interrupted = f.interrupted;
}

// ---- the table of zwn_rules_t ----

#[unsafe(no_mangle)]
pub extern "C" fn zr_reset() {
    let mut g = SHIM.lock().unwrap_or_else(|e| e.into_inner());
    g.wifi = Wifi::new();
    g.profiles = Profiles::new();
    SERVICE.store(std::ptr::null_mut(), Ordering::Release);
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_attach(service: *const ZService) {
    SERVICE.store(service as *mut ZService, Ordering::Release);
    with(|g, _, _| g.wifi.attach());
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_load(current: i32, out: *mut ZSummary) {
    // SAFETY: the binding passes a valid record.
    let out = unsafe { &mut *out };
    with(|g, _, v| {
        let s = if current != 0 {
            g.profiles.current(v)
        } else {
            g.profiles.load(v)
        };
        put_summary(&s, out);
    });
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_valid(which: i32, t: *const u8, n: usize) -> i32 {
    let t = bytes(t, n);
    (if which == 0 {
        Ssid::new(t).is_ok()
    } else {
        Key::new(t).is_ok()
    }) as i32
}

fn edit_result(r: Result<Summary, EditError>, out: *mut ZSummary, err: *mut ZErr) -> i32 {
    // SAFETY: the binding passes valid records.
    let (out, err) = unsafe { (&mut *out, &mut *err) };
    match r {
        Ok(s) => {
            put_summary(&s, out);
            0
        }
        Err(e) => put_edit(e, err),
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_save(
    s: *const u8,
    sl: usize,
    k: *const u8,
    kl: usize,
    select: i32,
    out: *mut ZSummary,
    err: *mut ZErr,
) -> i32 {
    let r = with(|g, _, v| g.profiles.save(v, bytes(s, sl), bytes(k, kl), select != 0));
    edit_result(r, out, err)
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_select(s: *const u8, sl: usize, out: *mut ZSummary, err: *mut ZErr) -> i32 {
    let r = with(|g, _, v| g.profiles.select(v, opt(s, sl)));
    edit_result(r, out, err)
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_forget(s: *const u8, sl: usize, out: *mut ZSummary, err: *mut ZErr) -> i32 {
    let r = with(|g, _, v| g.profiles.forget(v, bytes(s, sl)));
    edit_result(r, out, err)
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_replace(
    o: *const u8,
    ol: usize,
    s: *const u8,
    sl: usize,
    k: *const u8,
    kl: usize,
    select: i32,
    out: *mut ZSummary,
    err: *mut ZErr,
) -> i32 {
    let r = with(|g, _, v| {
        g.profiles
            .replace(v, bytes(o, ol), bytes(s, sl), bytes(k, kl), select != 0)
    });
    edit_result(r, out, err)
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_edit(
    s: *const u8,
    sl: usize,
    n: *const u8,
    nl: usize,
    k: *const u8,
    kl: usize,
    out: *mut ZSummary,
    err: *mut ZErr,
) -> i32 {
    let r = with(|g, _, v| g.profiles.edit(v, bytes(s, sl), opt(n, nl), opt(k, kl)));
    edit_result(r, out, err)
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_start(err: *mut ZErr) -> i32 {
    // SAFETY: valid record.
    let err = unsafe { &mut *err };
    with(|g, svc, _| match g.wifi.start(svc, &g.profiles) {
        Ok(started) => started as i32,
        Err(reason) => {
            err.kind = 6;
            err.err = 0;
            err.len = text(&mut err.text, reason);
            6
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_reconnect(out: *mut ZOutcome) {
    // SAFETY: valid record.
    let out = unsafe { &mut *out };
    with(|g, svc, v| put_outcome(&g.wifi.reconnect(svc, &mut g.profiles, v), out));
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_request() -> u32 {
    with(|g, _, _| g.wifi.request())
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_result(n: u32, out: *mut ZOutcome) -> i32 {
    // SAFETY: valid record.
    let out = unsafe { &mut *out };
    with(|g, _, _| match g.wifi.result(n) {
        Ok(Some(o)) => {
            put_outcome(&o, out);
            1
        }
        Ok(None) => 0,
        Err(_) => -1,
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_poll(op: *mut ZOp) -> i32 {
    // SAFETY: valid record.
    let op = unsafe { &mut *op };
    with(|g, svc, v| {
        let got: Option<Op> = g.wifi.poll(svc, &mut g.profiles, v);
        match got {
            Some(o) => {
                op.first = o.first;
                op.last = o.last;
                put_outcome(&o.outcome, &mut op.outcome);
                1
            }
            None => 0,
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_join_network(
    s: *const u8,
    sl: usize,
    k: *const u8,
    kl: usize,
    save: i32,
    r: *const u8,
    rl: usize,
    discard: i32,
    timeout_ms: u32,
    out: *mut ZTrial,
    err: *mut ZErr,
) -> i32 {
    // SAFETY: valid records.
    let (out, err) = unsafe { (&mut *out, &mut *err) };
    with(|g, svc, v| {
        let args = JoinArgs {
            ssid: bytes(s, sl),
            key: bytes(k, kl),
            save: save != 0,
            replace: opt(r, rl),
            discard_malformed: discard != 0,
            timeout_ms,
        };
        match g.wifi.join_network(svc, &mut g.profiles, v, args) {
            Ok(t) => {
                put_trial(t, out);
                0
            }
            Err(e) => put_refusal(e, err),
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_cancel_join(out: *mut ZTrial, err: *mut ZErr) -> i32 {
    // SAFETY: valid records.
    let (out, err) = unsafe { (&mut *out, &mut *err) };
    with(|g, svc, _| match g.wifi.cancel_join(svc) {
        Ok(Some(t)) => {
            put_trial(t, out);
            1
        }
        Ok(None) => 0,
        Err(e) => -put_refusal(e, err),
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_trial(out: *mut ZTrial) -> i32 {
    // SAFETY: valid record.
    let out = unsafe { &mut *out };
    with(|g, _, _| match g.wifi.trial() {
        Some(t) => {
            put_trial(t, out);
            1
        }
        None => 0,
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_disable(out: *mut ZDisabled, err: *mut ZErr) -> i32 {
    // SAFETY: valid records.
    let (out, err) = unsafe { (&mut *out, &mut *err) };
    with(|g, svc, v| match g.wifi.disable(svc, &mut g.profiles, v) {
        Ok(Disabled {
            interrupted,
            saved,
            reason,
        }) => {
            out.interrupted = interrupted;
            out.saved = saved as u8;
            out.reason_len = text(&mut out.reason, reason);
            0
        }
        Err(e) => put_offline(e, err),
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_forget_network(
    s: *const u8,
    sl: usize,
    out: *mut ZForgot,
    err: *mut ZErr,
) -> i32 {
    // SAFETY: valid records.
    let (out, err) = unsafe { (&mut *out, &mut *err) };
    with(
        |g, svc, v| match g.wifi.forget_network(svc, &mut g.profiles, v, bytes(s, sl)) {
            Ok(f) => {
                put_forgot(&f, out);
                0
            }
            Err(e) => put_offline(e, err),
        },
    )
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_forget_all(confirm: i32, out: *mut ZForgot, err: *mut ZErr) -> i32 {
    // SAFETY: valid records.
    let (out, err) = unsafe { (&mut *out, &mut *err) };
    with(
        |g, svc, v| match g.wifi.forget_all(svc, &mut g.profiles, v, confirm != 0) {
            Ok(f) => {
                put_forgot(&f, out);
                0
            }
            Err(e) => put_offline(e, err),
        },
    )
}

#[unsafe(no_mangle)]
pub extern "C" fn zr_source() -> i32 {
    with(|g, _, _| match g.wifi.source() {
        None => 0,
        Some(Source::Saved) => 1,
        Some(Source::Once) => 2,
        Some(Source::Trial) => 3,
    })
}

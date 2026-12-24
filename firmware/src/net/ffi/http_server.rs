// SPDX-License-Identifier: Apache-2.0
//! The app HTTP server session scheduler of `http/session.rs` (N67) as C
//! calls. Plan row N68. One `Sessions` table per network service, in a
//! [`Cell`].
//!
//! The C binding (`firmware/runtime/znet_http_server.c`) owns the guest
//! objects, the transport callbacks and the event queue. This file decides
//! nothing: every call forwards to `Sessions` or to the parser and reply
//! modules. It adds one thing the rules do not have: a nonzero service
//! generation that changes on every reset, so a request token from before a
//! service restart cannot name a peer of the new table even though the slots
//! and generations start over. The 32-bit counter wraps only after 2^32
//! resets (then repeats from 1), a limit documented rather than reachable.
//!
//! Tokens cross as flat fields: peer = (slot, generation), request = peer plus
//! request sequence. Errors are negative `ZNH_E_*` values defined in
//! `znet_http_server.h`.

use super::sync::Cell;
use crate::net::admission::Class;
use crate::net::http::reply::{Body, End, Reply};
use crate::net::http::server_parse::RequestParser;
use crate::net::http::session::{CloseReason, Event, PeerId, RequestId, Sent, Sessions, State};

const OK: i32 = 0;
const E_INVAL: i32 = -1;
const E_FULL: i32 = -2;
const E_STALE: i32 = -3;
const E_STATE: i32 = -4;
const E_REPLY: i32 = -5;
const E_OUTPUT: i32 = -6;
const E_IO: i32 = -7;
const E_NOTFOUND: i32 = -8;

struct Http {
    sessions: Sessions,
    service: u32,
}

static HTTP: Cell<Http> = Cell::new(Http {
    sessions: Sessions::new(),
    service: 0,
});

#[repr(C)]
#[derive(Default, Copy, Clone)]
pub struct ZEvent {
    kind: u32,     // 0 none, 1 head, 2 request, 3 rejected, 4 close
    slot: u32,     // peer slot for request/close events
    generation: u32,
    sequence: u32, // request sequence for request events
    status: u32,   // rejected status
    reason: u32,   // close reason, ZNH_REASON_*
}

#[repr(C)]
#[derive(Default, Copy, Clone)]
pub struct ZReceived {
    consumed: u32,
    body_written: u32,
    event: ZEvent,
}

#[repr(C)]
#[derive(Default, Copy, Clone)]
pub struct ZSent {
    sent: u32,
    end: u32, // 0 none, 1 keep-alive, 2 close
    event: ZEvent,
}

#[repr(C)]
#[derive(Default, Copy, Clone)]
pub struct ZWritten {
    taken: u32,
    end: u32,
    event: ZEvent,
}

fn event(e: Option<Event>) -> ZEvent {
    match e {
        None => ZEvent::default(),
        Some(Event::Head(r)) => ZEvent {
            kind: 1,
            slot: u32::from(r.peer().slot()),
            generation: r.peer().generation(),
            sequence: r.sequence(),
            ..ZEvent::default()
        },
        Some(Event::Request(r)) => ZEvent {
            kind: 2,
            slot: u32::from(r.peer().slot()),
            generation: r.peer().generation(),
            sequence: r.sequence(),
            ..ZEvent::default()
        },
        Some(Event::Rejected { request, status }) => ZEvent {
            kind: 3,
            slot: u32::from(request.peer().slot()),
            generation: request.peer().generation(),
            sequence: request.sequence(),
            status: u32::from(status),
            reason: 0,
        },
        Some(Event::Close { peer, reason }) => ZEvent {
            kind: 4,
            slot: u32::from(peer.slot()),
            generation: peer.generation(),
            sequence: 0,
            status: 0,
            reason: reason_code(reason),
        },
    }
}

fn reason_code(r: CloseReason) -> u32 {
    match r {
        CloseReason::HeadTimeout => 1,
        CloseReason::BodyIdle => 2,
        CloseReason::RequestTimeout => 3,
        CloseReason::KeepAliveIdle => 4,
        CloseReason::Rejected(_) => 5,
        CloseReason::ReplyClose => 6,
        CloseReason::PeerClosed => 7,
    }
}

fn end_code(e: Option<End>) -> u32 {
    match e {
        None => 0,
        Some(End::KeepAlive) => 1,
        Some(End::Close) => 2,
    }
}

fn check(st: &Http, service: u32) -> Result<(), i32> {
    if service == 0 || st.service != service {
        Err(E_STALE)
    } else {
        Ok(())
    }
}

fn peer_of(slot: u32, generation: u32) -> Result<PeerId, i32> {
    if slot > u8::MAX as u32 || generation == 0 {
        return Err(E_INVAL);
    }
    Ok(PeerId::new(slot as u8, generation))
}

fn request_of(slot: u32, generation: u32, sequence: u32) -> Result<RequestId, i32> {
    if sequence == 0 {
        return Err(E_INVAL);
    }
    Ok(RequestId::new(peer_of(slot, generation)?, sequence))
}

/// Runs `f` with the parser of a live request token (plan row N72). The
/// WebSocket handshake check reads the request head through this; it never
/// changes the session state.
#[allow(dead_code)]
pub(crate) fn with_parser<R>(
    service: u32,
    slot: u32,
    generation: u32,
    sequence: u32,
    f: impl FnOnce(&RequestParser) -> R,
) -> Result<R, i32> {
    let req = request_of(slot, generation, sequence)?;
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return Err(e);
        }
        match h.sessions.parser(req) {
            Some(parser) => Ok(f(parser)),
            None => Err(E_STALE),
        }
    })
}

fn map_session(e: crate::net::http::session::Error) -> i32 {
    use crate::net::http::session::Error as E;
    match e {
        E::StalePeer | E::StaleRequest => E_STALE,
        E::InvalidClass | E::State => E_STATE,
        E::Full(_) => E_FULL,
        E::Reply(_) => E_REPLY,
        E::Output(_) => E_OUTPUT,
    }
}

fn class_of(class: u32) -> Result<Class, i32> {
    match class {
        1 => Ok(Class::Durable),
        2 => Ok(Class::Transient),
        _ => Err(E_INVAL),
    }
}

fn slices<'a>(ptr: *const u8, len: u32) -> &'a [u8] {
    if len == 0 || ptr.is_null() {
        &[]
    } else {
        // SAFETY: the caller passes a readable buffer of len bytes.
        unsafe { core::slice::from_raw_parts(ptr, len as usize) }
    }
}

fn slice_mut<'a>(ptr: *mut u8, len: u32) -> &'a mut [u8] {
    if len == 0 || ptr.is_null() {
        &mut []
    } else {
        // SAFETY: the caller passes a writable buffer of len bytes.
        unsafe { core::slice::from_raw_parts_mut(ptr, len as usize) }
    }
}

/// A fresh session table and a nonzero service generation. The first reset
/// gives generation 1; the 32-bit counter wraps and repeats after 2^32 resets.
#[unsafe(no_mangle)]
pub extern "C" fn znx_http_server_reset() -> u32 {
    HTTP.with(|h| {
        h.sessions.reset();
        h.service = h.service.wrapping_add(1).max(1);
        h.service
    })
}

/// Open a peer in a durable (1) or transient (2) slot.
///
/// # Safety
/// The out pointers are writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_open(
    service: u32,
    class: u32,
    now: u32,
    out_slot: *mut u32,
    out_generation: *mut u32,
) -> i32 {
    let Ok(class) = class_of(class) else {
        return E_INVAL;
    };
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        match h.sessions.open(class, now) {
            Ok(peer) => {
                // SAFETY: valid out pointers.
                unsafe {
                    *out_slot = u32::from(peer.slot());
                    *out_generation = peer.generation();
                }
                OK
            }
            Err(e) => map_session(e),
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_http_server_closed(service: u32, slot: u32, generation: u32) -> i32 {
    let Ok(peer) = peer_of(slot, generation) else {
        return E_INVAL;
    };
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        match h.sessions.closed(peer) {
            Ok(()) => OK,
            Err(e) => map_session(e),
        }
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_http_server_count(service: u32, class: u32) -> i32 {
    let Ok(class) = class_of(class) else {
        return E_INVAL;
    };
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        h.sessions.count_class(class) as i32
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn znx_http_server_state(service: u32, slot: u32, generation: u32) -> i32 {
    let Ok(peer) = peer_of(slot, generation) else {
        return E_INVAL;
    };
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        match h.sessions.state(peer) {
            Some(State::ReadingHead) => 0,
            Some(State::ReadingBody) => 1,
            Some(State::AwaitingReply) => 2,
            Some(State::WritingReply) => 3,
            Some(State::KeepAliveIdle) => 4,
            Some(State::Closing) => 5,
            None => E_STALE,
        }
    })
}

/// One fair turn: writes the next peer, returns 1, or 0 when none is active.
///
/// # Safety
/// The out pointers are writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_next_turn(
    service: u32,
    out_slot: *mut u32,
    out_generation: *mut u32,
) -> i32 {
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        match h.sessions.next_turn() {
            Some(peer) => {
                // SAFETY: valid out pointers.
                unsafe {
                    *out_slot = u32::from(peer.slot());
                    *out_generation = peer.generation();
                }
                1
            }
            None => 0,
        }
    })
}

/// Feed received bytes. `body_out` receives decoded body bytes.
///
/// # Safety
/// The input and body_out buffers are valid for their lengths, and out is
/// writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_receive(
    service: u32,
    slot: u32,
    generation: u32,
    now: u32,
    input: *const u8,
    in_len: u32,
    body_out: *mut u8,
    body_cap: u32,
    out: *mut ZReceived,
) -> i32 {
    let Ok(peer) = peer_of(slot, generation) else {
        return E_INVAL;
    };
    let input = slices(input, in_len);
    let body = slice_mut(body_out, body_cap);
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        match h.sessions.receive(peer, now, input, body) {
            Ok(got) => {
                // SAFETY: valid out pointer.
                unsafe {
                    *out = ZReceived {
                        consumed: got.consumed as u32,
                        body_written: got.body_written as u32,
                        event: event(got.event),
                    };
                }
                OK
            }
            Err(e) => map_session(e),
        }
    })
}

/// # Safety
/// `out` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_eof(
    service: u32,
    slot: u32,
    generation: u32,
    out: *mut ZEvent,
) -> i32 {
    let Ok(peer) = peer_of(slot, generation) else {
        return E_INVAL;
    };
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        match h.sessions.eof(peer) {
            Ok(ev) => {
                // SAFETY: valid out pointer.
                unsafe { *out = event(ev) };
                OK
            }
            Err(e) => map_session(e),
        }
    })
}

/// Check every peer's deadlines. Returns the number of close events written,
/// up to `cap`.
///
/// # Safety
/// `out` points to `cap` writable ZEvent records.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_expire(
    service: u32,
    now: u32,
    out: *mut ZEvent,
    cap: u32,
) -> i32 {
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        let events = h.sessions.expire(now);
        let mut n = 0u32;
        if !out.is_null() {
            for ev in events.iter() {
                if n >= cap {
                    break;
                }
                // SAFETY: valid out buffer.
                unsafe { *out.add(n as usize) = event(Some(ev)) };
                n += 1;
            }
        }
        n as i32
    })
}

fn copy_out(src: &[u8], out: *mut u8, cap: u32) -> i32 {
    let cap = cap as usize;
    if src.len() > cap {
        return E_INVAL;
    }
    if !src.is_empty() && !out.is_null() {
        // SAFETY: valid out buffer of cap bytes.
        unsafe { core::ptr::copy_nonoverlapping(src.as_ptr(), out, src.len()) };
    }
    src.len() as i32
}

/// # Safety
/// `out` points to `cap` writable bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_method(
    service: u32,
    slot: u32,
    generation: u32,
    sequence: u32,
    out: *mut u8,
    cap: u32,
) -> i32 {
    let Ok(req) = request_of(slot, generation, sequence) else {
        return E_INVAL;
    };
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        let Some(parser) = h.sessions.parser(req) else {
            return E_STALE;
        };
        let Some(m) = parser.method() else {
            return E_STATE;
        };
        let text: &[u8] = match m {
            crate::net::http::server_parse::Method::Get => b"GET",
            crate::net::http::server_parse::Method::Head => b"HEAD",
            crate::net::http::server_parse::Method::Post => b"POST",
            crate::net::http::server_parse::Method::Put => b"PUT",
            crate::net::http::server_parse::Method::Patch => b"PATCH",
            crate::net::http::server_parse::Method::Delete => b"DELETE",
            crate::net::http::server_parse::Method::Options => b"OPTIONS",
        };
        copy_out(text, out, cap)
    })
}

/// # Safety
/// `out` points to `cap` writable bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_path(
    service: u32,
    slot: u32,
    generation: u32,
    sequence: u32,
    out: *mut u8,
    cap: u32,
) -> i32 {
    let Ok(req) = request_of(slot, generation, sequence) else {
        return E_INVAL;
    };
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        let Some(parser) = h.sessions.parser(req) else {
            return E_STALE;
        };
        let Some(path) = parser.path() else {
            return E_STATE;
        };
        copy_out(path, out, cap)
    })
}

/// The first header with this name, or E_NOTFOUND.
///
/// # Safety
/// `name` is valid for name_len bytes and `out` for cap bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_header(
    service: u32,
    slot: u32,
    generation: u32,
    sequence: u32,
    name: *const u8,
    name_len: u32,
    out: *mut u8,
    cap: u32,
) -> i32 {
    let Ok(req) = request_of(slot, generation, sequence) else {
        return E_INVAL;
    };
    let name = slices(name, name_len);
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        let Some(parser) = h.sessions.parser(req) else {
            return E_STALE;
        };
        match parser.header(name) {
            Some(value) => copy_out(value, out, cap),
            None => E_NOTFOUND,
        }
    })
}

/// Most app headers of one reply, equal to `ZNHT_APP_HEADERS_MAX`.
const MAX_APP_HEADERS: usize = 8;

/// One app header: its name and then its value in the header text.
#[repr(C)]
#[derive(Copy, Clone)]
pub struct ZHeader {
    name_len: u32,
    value_len: u32,
}

/// The names and values that `entries` cut from `text` in order, or `None` if
/// the text is too short or not UTF-8.
fn header_pairs<'a>(
    entries: &[ZHeader],
    mut text: &'a [u8],
    pairs: &mut [(&'a str, &'a str); MAX_APP_HEADERS],
) -> Option<()> {
    for (pair, entry) in pairs.iter_mut().zip(entries) {
        let (name, rest) = text.split_at_checked(entry.name_len as usize)?;
        let (value, rest) = rest.split_at_checked(entry.value_len as usize)?;
        text = rest;
        *pair = (
            core::str::from_utf8(name).ok()?,
            core::str::from_utf8(value).ok()?,
        );
    }
    Some(())
}

/// Queue a reply. `declared` is 0 for a body/None reply, 3 for a
/// `Body::Declared(declared_length)` reply, 2 for a bytes/None reply.
///
/// # Safety
/// The content type, body and header text buffers are valid for their lengths
/// and `headers` for `header_count` records.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_reply(
    service: u32,
    slot: u32,
    generation: u32,
    sequence: u32,
    status: u32,
    content_type: *const u8,
    content_type_len: u32,
    body: *const u8,
    body_len: u32,
    declared: u32,
    declared_length: u32,
    keep_alive: u32,
    headers: *const ZHeader,
    header_count: u32,
    header_text: *const u8,
    header_text_len: u32,
) -> i32 {
    let Ok(req) = request_of(slot, generation, sequence) else {
        return E_INVAL;
    };
    if status > u16::MAX as u32 {
        return E_REPLY;
    }
    let ctype = if content_type_len == 0 || content_type.is_null() {
        None
    } else {
        let bytes = slices(content_type, content_type_len);
        match core::str::from_utf8(bytes) {
            Ok(s) => Some(s),
            Err(_) => return E_REPLY,
        }
    };
    let body = if declared == 3 {
        Body::Declared(declared_length)
    } else if body_len > 0 {
        Body::Bytes(slices(body, body_len))
    } else {
        Body::None
    };
    let count = header_count as usize;
    if count > MAX_APP_HEADERS || (count != 0 && headers.is_null()) {
        return E_REPLY;
    }
    let entries: &[ZHeader] = if count == 0 {
        &[]
    } else {
        // SAFETY: the caller passes `header_count` valid records.
        unsafe { core::slice::from_raw_parts(headers, count) }
    };
    let mut pairs = [("", ""); MAX_APP_HEADERS];
    if header_pairs(entries, slices(header_text, header_text_len), &mut pairs).is_none() {
        return E_REPLY;
    }
    let reply = Reply {
        status: status as u16,
        method: crate::net::http::server_parse::Method::Get,
        content_type: ctype,
        headers: &pairs[..count],
        body,
        keep_alive: keep_alive != 0,
        request_close: false,
    };
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        match h.sessions.reply(req, &reply) {
            Ok(()) => OK,
            Err(e) => map_session(e),
        }
    })
}

/// Queue a reply with one caller header (`Location`), for the N78 portal
/// redirect. The same N66 checks apply; a non-UTF-8 or empty location is
/// refused as ZNH_E_REPLY and changes nothing.
///
/// # Safety
/// Every input pointer is valid for its length.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_reply_location(
    service: u32,
    slot: u32,
    generation: u32,
    sequence: u32,
    status: u32,
    location: *const u8,
    location_len: u32,
    content_type: *const u8,
    content_type_len: u32,
    body: *const u8,
    body_len: u32,
    keep_alive: u32,
) -> i32 {
    let Ok(req) = request_of(slot, generation, sequence) else {
        return E_INVAL;
    };
    if status > u16::MAX as u32 || location_len == 0 || location.is_null() {
        return E_REPLY;
    }
    let loc = match core::str::from_utf8(slices(location, location_len)) {
        Ok(s) => s,
        Err(_) => return E_REPLY,
    };
    let ctype = if content_type_len == 0 || content_type.is_null() {
        None
    } else {
        let bytes = slices(content_type, content_type_len);
        match core::str::from_utf8(bytes) {
            Ok(s) => Some(s),
            Err(_) => return E_REPLY,
        }
    };
    let body = if body_len > 0 {
        Body::Bytes(slices(body, body_len))
    } else {
        Body::None
    };
    let headers = [("Location", loc)];
    let reply = Reply {
        status: status as u16,
        method: crate::net::http::server_parse::Method::Get,
        content_type: ctype,
        headers: &headers,
        body,
        keep_alive: keep_alive != 0,
        request_close: false,
    };
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        match h.sessions.reply(req, &reply) {
            Ok(()) => OK,
            Err(e) => map_session(e),
        }
    })
}

/// # Safety
/// `data` is valid for len bytes, `out` for out_cap bytes and res writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_write_body(
    service: u32,
    slot: u32,
    generation: u32,
    sequence: u32,
    now: u32,
    data: *const u8,
    len: u32,
    out: *mut u8,
    out_cap: u32,
    res: *mut ZWritten,
) -> i32 {
    let Ok(req) = request_of(slot, generation, sequence) else {
        return E_INVAL;
    };
    let data = slices(data, len);
    let out = slice_mut(out, out_cap);
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        match h.sessions.write_body(req, now, data, out) {
            Ok(done) => {
                // SAFETY: valid out pointer.
                unsafe {
                    *res = ZWritten {
                        taken: done.taken as u32,
                        end: end_code(done.end),
                        event: event(done.event),
                    };
                }
                OK
            }
            Err(e) => map_session(e),
        }
    })
}

/// Fill `out` with reply bytes, at most `READ_STEP`, and report progress.
///
/// # Safety
/// `out` points to `cap` writable bytes and res writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_server_send(
    service: u32,
    slot: u32,
    generation: u32,
    now: u32,
    out: *mut u8,
    cap: u32,
    res: *mut ZSent,
) -> i32 {
    let Ok(peer) = peer_of(slot, generation) else {
        return E_INVAL;
    };
    let out = slice_mut(out, cap);
    HTTP.with(|h| {
        if let Err(e) = check(h, service) {
            return e;
        }
        match h.sessions.send(peer, now, out) {
            Ok(Sent { sent, end, event: ev }) => {
                // SAFETY: valid out pointer.
                unsafe {
                    *res = ZSent {
                        sent: sent as u32,
                        end: end_code(end),
                        event: event(ev),
                    };
                }
                OK
            }
            Err(e) => map_session(e),
        }
    })
}

#[allow(dead_code)]
fn io_error() -> i32 {
    E_IO
}

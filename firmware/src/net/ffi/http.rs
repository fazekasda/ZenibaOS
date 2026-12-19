// SPDX-License-Identifier: Apache-2.0
//! The general HTTP client serializer and response parser as C calls
//! (plan row N64). The rules are `http/request.rs` (N62) and
//! `http/response.rs` (N63); this file only forwards and owns the fixed
//! parser slots the C binding keeps between calls.
//!
//! It is gated behind `--cfg zeniba_net_http`, so the netnative image and the
//! V1 candidate keep their exact bytes until an image row links this binding.

use super::sync::Cell;
use crate::net::http::body::Ring;
use crate::net::http::request::{Body, Method, Request, Scheme};
use crate::net::http::response::{ResponseParser, ResponseState};

/// Parser slots the C binding may hold. Each is one in-flight response.
pub const PARSERS: usize = 4;
/// Body bytes buffered between the network and the owner.
pub const RING_CAP: usize = 1024;

/// One caller header line, as C passes it to `znx_http_request_head`.
#[repr(C)]
pub struct ZHeader {
    pub name: *const u8,
    pub name_len: u32,
    pub value: *const u8,
    pub value_len: u32,
}

fn method_of(n: u32) -> Option<Method> {
    match n {
        0 => Some(Method::Get),
        1 => Some(Method::Head),
        2 => Some(Method::Post),
        3 => Some(Method::Put),
        4 => Some(Method::Patch),
        5 => Some(Method::Delete),
        _ => None,
    }
}

fn bytes<'a>(p: *const u8, n: u32) -> &'a [u8] {
    if p.is_null() || n == 0 {
        &[]
    } else {
        // SAFETY: the caller passes a valid buffer for the call.
        unsafe { core::slice::from_raw_parts(p, n as usize) }
    }
}

fn text<'a>(p: *const u8, n: u32) -> Result<&'a str, i32> {
    core::str::from_utf8(bytes(p, n)).map_err(|_| -10)
}

/// Maps a method name to its number (0 GET, 1 HEAD, 2 POST, 3 PUT, 4 PATCH,
/// 5 DELETE), or -1 for any other name.
///
/// # Safety
/// `name` points to `len` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_method(name: *const u8, len: u32) -> i32 {
    match bytes(name, len) {
        b"GET" => 0,
        b"HEAD" => 1,
        b"POST" => 2,
        b"PUT" => 3,
        b"PATCH" => 4,
        b"DELETE" => 5,
        _ => -1,
    }
}

/// Splits a URL into host, port, scheme and origin-form target. Scheme is 0
/// for http and 1 for https. Returns 0, or a negative code:
/// -1 bad URL or scheme, -2 host, -3 port, -4 target, -5 userinfo,
/// -6 fragment.
///
/// # Safety
/// All pointers are valid for the given lengths and outputs are writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_parse_url(
    url: *const u8,
    url_len: u32,
    scheme: *mut u32,
    port: *mut u16,
    host: *mut u8,
    host_cap: u32,
    host_len: *mut u32,
    target: *mut u8,
    target_cap: u32,
    target_len: *mut u32,
) -> i32 {
    let raw = match core::str::from_utf8(bytes(url, url_len)) {
        Ok(text) => text,
        Err(_) => return -1,
    };
    let (kind, rest) = if let Some(rest) = raw.strip_prefix("http://") {
        (Scheme::Http, rest)
    } else if let Some(rest) = raw.strip_prefix("https://") {
        (Scheme::Https, rest)
    } else {
        return -1;
    };
    if rest.is_empty() {
        return -1;
    }
    let authority_end = rest
        .find(|c: char| c == '/' || c == '?' || c == '#')
        .unwrap_or(rest.len());
    let authority = &rest[..authority_end];
    let tail = &rest[authority_end..];
    if authority.is_empty() {
        return -2;
    }
    if authority.contains('@') {
        return -5;
    }
    if tail.contains('#') || raw.contains('#') {
        return -6;
    }
    let (host_text, port_value) = match authority.rsplit_once(':') {
        Some((h, p)) => {
            if p.is_empty() || p.len() > 5 || !p.bytes().all(|b| b.is_ascii_digit()) {
                return -3;
            }
            let value: u32 = p.parse().unwrap_or(0);
            if value == 0 || value > 65535 {
                return -3;
            }
            (h, value as u16)
        }
        None => (authority, kind.default_port()),
    };
    if host_text.is_empty()
        || host_text.len() > 253
        || !host_text
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'-')
    {
        return -2;
    }
    let target_text = if tail.is_empty() {
        "/"
    } else if tail.starts_with('/') {
        tail
    } else if tail.starts_with('?') {
        // Origin-form needs a path; keep the query behind "/".
        // The caller receives the pieces below without allocating.
        if tail.len() + 1 > 256 {
            return -4;
        }
        // Write directly below; use a small stack buffer.
        let mut tmp = [0u8; 257];
        tmp[0] = b'/';
        tmp[1..1 + tail.len()].copy_from_slice(tail.as_bytes());
        // Validate first.
        let candidate = &tmp[..1 + tail.len()];
        if !candidate.iter().all(|b| b.is_ascii_graphic()) {
            return -4;
        }
        if target_cap < candidate.len() as u32 || host_cap < host_text.len() as u32 {
            return -4;
        }
        // SAFETY: capacities were checked above.
        unsafe {
            core::ptr::copy_nonoverlapping(host_text.as_ptr(), host, host_text.len());
            *host_len = host_text.len() as u32;
            core::ptr::copy_nonoverlapping(candidate.as_ptr(), target, candidate.len());
            *target_len = candidate.len() as u32;
            *scheme = if kind == Scheme::Http { 0 } else { 1 };
            *port = port_value;
        }
        return 0;
    } else {
        return -4;
    };
    if target_text.len() > 256 || !target_text.bytes().all(|b| b.is_ascii_graphic()) {
        return -4;
    }
    if host_cap < host_text.len() as u32 || target_cap < target_text.len() as u32 {
        return -4;
    }
    // SAFETY: capacities were checked above.
    unsafe {
        core::ptr::copy_nonoverlapping(host_text.as_ptr(), host, host_text.len());
        *host_len = host_text.len() as u32;
        core::ptr::copy_nonoverlapping(target_text.as_ptr(), target, target_text.len());
        *target_len = target_text.len() as u32;
        *scheme = if kind == Scheme::Http { 0 } else { 1 };
        *port = port_value;
    }
    0
}

/// Serializes one request head. `body_kind` is 0 none, 1 bytes, 2 declared
/// length. Returns the head length, or a negative RequestError code:
/// -1 port, -2 host, -3 target, -4 body not allowed, -5 too many headers,
/// -6 header name, -7 reserved header, -8 header value, -9 too long,
/// -10 invalid UTF-8.
///
/// # Safety
/// Every pointer is valid for its length; `out` has `out_cap` writable bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_request_head(
    method: u32,
    scheme: u32,
    host: *const u8,
    host_len: u32,
    port: u16,
    target: *const u8,
    target_len: u32,
    headers: *const ZHeader,
    header_count: u32,
    body_kind: u32,
    body_len: u32,
    out: *mut u8,
    out_cap: u32,
) -> i32 {
    let Some(method) = method_of(method) else {
        return -1;
    };
    let scheme = match scheme {
        0 => Scheme::Http,
        1 => Scheme::Https,
        _ => return -1,
    };
    let host = match text(host, host_len) {
        Ok(h) => h,
        Err(e) => return e,
    };
    let target = match text(target, target_len) {
        Ok(t) => t,
        Err(e) => return e,
    };
    const MAX_HEADERS_: usize = crate::net::http::request::MAX_HEADERS;
    if header_count as usize > MAX_HEADERS_ {
        return -5;
    }
    // SAFETY: the caller passes `header_count` valid entries.
    let entries: &[ZHeader] = if header_count == 0 || headers.is_null() {
        &[]
    } else {
        unsafe { core::slice::from_raw_parts(headers, header_count as usize) }
    };
    let mut pairs: [(&str, &str); MAX_HEADERS_] = [("", ""); MAX_HEADERS_];
    for (i, entry) in entries.iter().enumerate() {
        // SAFETY: fields point to the lengths the caller supplied.
        let name = match text(entry.name, entry.name_len) {
            Ok(n) => n,
            Err(_) => return -6,
        };
        // SAFETY: as above.
        let value = match text(entry.value, entry.value_len) {
            Ok(v) => v,
            Err(_) => return -8,
        };
        pairs[i] = (name, value);
    }
    let body = match body_kind {
        0 => Body::None,
        1 if body_len == 0 => Body::Bytes(&[]),
        1 | 2 => Body::Declared(body_len),
        _ => return -4,
    };
    let request = Request {
        method,
        scheme,
        host,
        port,
        target,
        headers: &pairs[..entries.len()],
        body,
    };
    let mut out_slice = if out.is_null() || out_cap == 0 {
        &mut []
    } else {
        // SAFETY: the caller provides `out_cap` writable bytes.
        unsafe { core::slice::from_raw_parts_mut(out, out_cap as usize) }
    };
    match request.write_head(&mut out_slice) {
        Ok(length) => length as i32,
        Err(error) => {
            use crate::net::http::request::RequestError::*;
            match error {
                Port => -1,
                Host => -2,
                Target => -3,
                BodyNotAllowed => -4,
                TooManyHeaders => -5,
                HeaderName => -6,
                ReservedHeader => -7,
                HeaderValue => -8,
                TooLong => -9,
            }
        }
    }
}

struct ParserSlot {
    parser: ResponseParser,
    ring: Ring<'static>,
}

struct Table {
    slots: [Option<ParserSlot>; PARSERS],
}

static TABLE: Cell<Table> = Cell::new(Table {
    slots: [None, None, None, None],
});

static mut RINGS: [[u8; RING_CAP]; PARSERS] = [[0; RING_CAP]; PARSERS];

/// SAFETY: the caller holds the table lock and the slot is being allocated.
unsafe fn ring_of(index: usize) -> &'static mut [u8] {
    // SAFETY: one slot owns each ring; the lock serializes allocation.
    unsafe { &mut *core::ptr::addr_of_mut!(RINGS[index]) }
}

/// Allocates a parser for one response, or -1 when the table is full.
#[unsafe(no_mangle)]
pub extern "C" fn znx_http_parser_new(method: u32) -> i32 {
    let Some(method) = method_of(method) else {
        return -1;
    };
    TABLE.with(|table| {
        let Some(index) = table.slots.iter().position(Option::is_none) else {
            return -1;
        };
        // SAFETY: the slot is empty, so nothing borrows its ring.
        let ring = unsafe { ring_of(index) };
        table.slots[index] = Some(ParserSlot {
            parser: ResponseParser::new(method),
            ring: Ring::new(ring),
        });
        index as i32
    })
}

/// Frees one parser slot.
#[unsafe(no_mangle)]
pub extern "C" fn znx_http_parser_free(slot: u32) {
    TABLE.with(|table| {
        if let Some(entry) = table.slots.get_mut(slot as usize) {
            *entry = None;
        }
    });
}

fn with_slot<R>(slot: u32, default: R, f: impl FnOnce(&mut ParserSlot) -> R) -> R {
    TABLE.with(|table| {
        match table.slots.get_mut(slot as usize).and_then(Option::as_mut) {
            Some(entry) => f(entry),
            None => default,
        }
    })
}

/// Maximum bytes the next read may pass to `feed`.
#[unsafe(no_mangle)]
pub extern "C" fn znx_http_parser_want(slot: u32) -> u32 {
    with_slot(slot, 0, |s| s.parser.want(&s.ring) as u32)
}

/// 0 NeedMore, 1 Complete, 2 Failed, -1 no slot.
#[unsafe(no_mangle)]
pub extern "C" fn znx_http_parser_state(slot: u32) -> i32 {
    with_slot(slot, -1, |s| match s.parser.state() {
        ResponseState::NeedMore => 0,
        ResponseState::Complete => 1,
        ResponseState::Failed(_) => 2,
    })
}

/// Final status, or -1 before the head is complete.
#[unsafe(no_mangle)]
pub extern "C" fn znx_http_parser_status(slot: u32) -> i32 {
    with_slot(slot, -1, |s| match s.parser.status() {
        Some(status) => i32::from(status),
        None => -1,
    })
}

/// Bytes taken by `feed`, or -1 for no slot.
///
/// # Safety
/// `data` points to `len` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_parser_feed(slot: u32, data: *const u8, len: u32) -> i32 {
    let input = bytes(data, len);
    with_slot(slot, -1, |s| {
        let (taken, _) = s.parser.feed(input, &mut s.ring);
        taken as i32
    })
}

/// Calls `eof(clean)` and returns the state number.
#[unsafe(no_mangle)]
pub extern "C" fn znx_http_parser_eof(slot: u32, clean: u32) -> i32 {
    with_slot(slot, -1, |s| match s.parser.eof(clean != 0) {
        ResponseState::NeedMore => 0,
        ResponseState::Complete => 1,
        ResponseState::Failed(_) => 2,
    })
}

/// Whether the response is complete and every body byte was read.
#[unsafe(no_mangle)]
pub extern "C" fn znx_http_parser_drained(slot: u32) -> i32 {
    with_slot(slot, 0, |s| i32::from(s.parser.is_drained(&s.ring)))
}

/// Body bytes in the ring and not yet read.
#[unsafe(no_mangle)]
pub extern "C" fn znx_http_parser_available(slot: u32) -> u32 {
    with_slot(slot, 0, |s| s.ring.len() as u32)
}

/// Reads queued body bytes and returns the count.
///
/// # Safety
/// `out` points to `cap` writable bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_parser_read(slot: u32, out: *mut u8, cap: u32) -> u32 {
    let out_slice = if out.is_null() || cap == 0 {
        &mut []
    } else {
        // SAFETY: the caller provides `cap` writable bytes.
        unsafe { core::slice::from_raw_parts_mut(out, cap as usize) }
    };
    with_slot(slot, 0, |s| s.ring.read(out_slice) as u32)
}

/// Number of field lines in the final head.
#[unsafe(no_mangle)]
pub extern "C" fn znx_http_parser_header_count(slot: u32) -> u32 {
    with_slot(slot, 0, |s| s.parser.headers().count() as u32)
}

/// Copies the name and value of field `index`. Returns 0 when copied, -1
/// when there is no such field, -2 when a buffer is too small.
///
/// # Safety
/// Output pointers are writable for the given capacities.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_parser_header_at(
    slot: u32,
    index: u32,
    name_out: *mut u8,
    name_cap: u32,
    name_len: *mut u32,
    value_out: *mut u8,
    value_cap: u32,
    value_len: *mut u32,
) -> i32 {
    with_slot(slot, -1, |s| {
        let Some((name, value)) = s.parser.headers().nth(index as usize) else {
            return -1;
        };
        if name.len() > name_cap as usize || value.len() > value_cap as usize {
            return -2;
        }
        // SAFETY: capacities checked above and outputs are writable.
        unsafe {
            if !name_out.is_null() && !name.is_empty() {
                core::ptr::copy_nonoverlapping(name.as_ptr(), name_out, name.len());
            }
            if !value_out.is_null() && !value.is_empty() {
                core::ptr::copy_nonoverlapping(value.as_ptr(), value_out, value.len());
            }
            *name_len = name.len() as u32;
            *value_len = value.len() as u32;
        }
        0
    })
}

/// Looks up the last value of field `name`. Returns 0 with the value copied,
/// -1 when absent, -2 when `value_cap` is too small.
///
/// # Safety
/// Pointers are valid for their lengths; outputs are writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_http_parser_header(
    slot: u32,
    name: *const u8,
    name_len: u32,
    value_out: *mut u8,
    value_cap: u32,
    value_len: *mut u32,
) -> i32 {
    let wanted = bytes(name, name_len);
    with_slot(slot, -1, |s| match s.parser.header(wanted) {
        Some(value) => {
            if value.len() > value_cap as usize {
                return -2;
            }
            // SAFETY: capacity checked and output is writable.
            unsafe {
                if !value_out.is_null() && !value.is_empty() {
                    core::ptr::copy_nonoverlapping(value.as_ptr(), value_out, value.len());
                }
                *value_len = value.len() as u32;
            }
            0
        }
        None => -1,
    })
}

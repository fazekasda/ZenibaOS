// SPDX-License-Identifier: Apache-2.0
//! The inbound WebSocket server state of `ws/upgrade.rs`, `ws/frame.rs` and
//! `ws/output.rs` as C calls. Plan row N72.
//!
//! The C binding (`firmware/runtime/znet_ws.c`) owns the guest objects, the
//! event queue and the transport stepping; `znet_http_server.c` keeps the live
//! HTTP peer slot and runs the actual transport calls on core 0. This file
//! forwards to the three N69 to N71 state machines and adds only what they
//! need: a per-peer-slot token matching the HTTP peer generation, the stall
//! deadline for a peer that accepts nothing, and a small fixed table for the
//! handshake policy lists.
//!
//! Tokens cross as flat fields: service generation plus HTTP peer slot and
//! generation. Errors are negative `ZNWS_E_*` values defined in
//! `znet_ws.h`.

use super::http_server::with_parser;
use super::sync::Cell;
use crate::net::ws::digest::ACCEPT_LEN;
use crate::net::ws::frame::{Event, FrameError, FrameReader};
use crate::net::ws::output::{Output, Refused, Sent};
use crate::net::ws::upgrade::{self, Accepted, OriginPolicy, Policy};

const OK: i32 = 0;
const E_INVAL: i32 = -1;
const E_STALE: i32 = -2;
const E_FULL: i32 = -3;
const E_STATE: i32 = -4;
const E_TOO_BIG: i32 = -5;
const E_OUT: i32 = -6;

const MAX_PEERS: usize = 5;
const MESSAGE_MAX: usize = 2048;
const OUT_N: usize = MESSAGE_MAX + super::super::ws::output::HEADER_MAX;
const MAX_LIST: usize = 8;
const CONTROL_MAX: usize = super::super::ws::frame::CONTROL_MAX;

#[repr(C)]
#[derive(Copy, Clone)]
pub struct ZSlice {
    ptr: *const u8,
    len: u32,
}

#[repr(C)]
#[derive(Default, Copy, Clone)]
pub struct ZStep {
    consumed: u32,
    event: u32, // 0 none, 1 text, 2 binary
    len: u32,
    flags: u32, // bit 0: input closed after close frame or frame error
}

struct Slot {
    active: bool,
    service: u32,
    generation: u32,
    reader: FrameReader,
    message: [u8; MESSAGE_MAX],
    output: Option<Output<OUT_N>>,
    stall_since: Option<u32>,
    stall_ms: u32,
    input_done: bool,
}

impl Slot {
    const fn new() -> Self {
        Self {
            active: false,
            service: 0,
            generation: 0,
            reader: FrameReader::new(),
            message: [0; MESSAGE_MAX],
            output: None,
            stall_since: None,
            stall_ms: 0,
            input_done: false,
        }
    }

    fn reset(&mut self, service: u32, generation: u32, close_ms: u32, stall_ms: u32) -> Result<(), i32> {
        if close_ms == 0 || stall_ms == 0 {
            return Err(E_INVAL);
        }
        let output = match Output::<OUT_N>::new(close_ms) {
            Ok(output) => output,
            Err(_) => return Err(E_INVAL),
        };
        self.active = true;
        self.service = service;
        self.generation = generation;
        self.reader = FrameReader::new();
        self.message = [0; MESSAGE_MAX];
        self.output = Some(output);
        self.stall_since = None;
        self.stall_ms = stall_ms;
        self.input_done = false;
        Ok(())
    }
}

struct Ws {
    slots: [Slot; MAX_PEERS],
}

impl Ws {
    const fn new() -> Self {
        Self {
            slots: [
                Slot::new(),
                Slot::new(),
                Slot::new(),
                Slot::new(),
                Slot::new(),
            ],
        }
    }
}

static WS: Cell<Ws> = Cell::new(Ws::new());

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

fn slot_of(ws: &mut Ws, service: u32, slot: u32, generation: u32) -> Result<&mut Slot, i32> {
    let s = ws.slots.get_mut(slot as usize).ok_or(E_INVAL)?;
    if !s.active || s.service != service || s.generation != generation {
        return Err(E_STALE);
    }
    Ok(s)
}

/// Returns 0 if one WebSocket slot is free for a new peer, negative otherwise.
#[unsafe(no_mangle)]
pub extern "C" fn znx_ws_slot_free(slot: u32) -> i32 {
    WS.with(|ws| match ws.slots.get(slot as usize) {
        Some(s) if !s.active => OK,
        Some(_) => E_STATE,
        None => E_INVAL,
    })
}

/// Opens or resets one WebSocket peer slot after a successful handshake.
#[unsafe(no_mangle)]
pub extern "C" fn znx_ws_open(
    service: u32,
    slot: u32,
    generation: u32,
    close_ms: u32,
    stall_ms: u32,
) -> i32 {
    WS.with(|ws| {
        let s = match ws.slots.get_mut(slot as usize) {
            Some(s) => s,
            None => return E_INVAL,
        };
        if s.active {
            return E_STATE;
        }
        match s.reset(service, generation, close_ms, stall_ms) {
            Ok(()) => OK,
            Err(e) => e,
        }
    })
}

/// Marks a token stale and drops its protocol state. Returns 1 if it was
/// active for this token, 0 otherwise.
#[unsafe(no_mangle)]
pub extern "C" fn znx_ws_invalidate(service: u32, slot: u32, generation: u32) -> i32 {
    WS.with(|ws| {
        let s = match ws.slots.get_mut(slot as usize) {
            Some(s) => s,
            None => return 0,
        };
        if !s.active || s.service != service || s.generation != generation {
            return 0;
        }
        s.active = false;
        s.output = None;
        s.input_done = true;
        1
    })
}

fn map_refused(error: Refused) -> i32 {
    match error {
        Refused::Full => E_FULL,
        Refused::TooBig => E_TOO_BIG,
        Refused::Closing => E_STATE,
        Refused::CloseCode => E_INVAL,
    }
}

/// Queues a text message. The bytes must be valid UTF-8.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_ws_send_text(
    service: u32,
    slot: u32,
    generation: u32,
    text: *const u8,
    len: u32,
) -> i32 {
    let bytes = slices(text, len);
    let Ok(text) = core::str::from_utf8(bytes) else {
        return E_INVAL;
    };
    WS.with(|ws| {
        let Ok(s) = slot_of(ws, service, slot, generation) else {
            return E_STALE;
        };
        let Some(out) = s.output.as_mut() else {
            return E_STATE;
        };
        match out.send_text(text) {
            Ok(()) => OK,
            Err(e) => map_refused(e),
        }
    })
}

/// Queues a binary message.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_ws_send_binary(
    service: u32,
    slot: u32,
    generation: u32,
    data: *const u8,
    len: u32,
) -> i32 {
    let bytes = slices(data, len);
    WS.with(|ws| {
        let Ok(s) = slot_of(ws, service, slot, generation) else {
            return E_STALE;
        };
        let Some(out) = s.output.as_mut() else {
            return E_STATE;
        };
        match out.send_binary(bytes) {
            Ok(()) => OK,
            Err(e) => map_refused(e),
        }
    })
}

/// Starts a close handshake.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_ws_close(
    service: u32,
    slot: u32,
    generation: u32,
    code: u32,
    reason: *const u8,
    reason_len: u32,
    now: u32,
) -> i32 {
    if code > u16::MAX as u32 {
        return E_INVAL;
    }
    let reason = slices(reason, reason_len);
    let Ok(reason) = core::str::from_utf8(reason) else {
        return E_INVAL;
    };
    WS.with(|ws| {
        let Ok(s) = slot_of(ws, service, slot, generation) else {
            return E_STALE;
        };
        let Some(out) = s.output.as_mut() else {
            return E_STATE;
        };
        match out.close(code as u16, reason, now) {
            Ok(()) | Err(Refused::Closing) => OK,
            Err(e) => map_refused(e),
        }
    })
}

/// Feeds received bytes to the frame reader until one data event is complete,
/// the input ends, or the connection closes. Ping and close handling happens
/// natively. Text or binary payload is copied into `data_out`.
///
/// # Safety
/// The input and output buffers are valid for their lengths and `out` is
/// writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_ws_feed(
    service: u32,
    slot: u32,
    generation: u32,
    now: u32,
    input: *const u8,
    in_len: u32,
    data_out: *mut u8,
    data_cap: u32,
    out: *mut ZStep,
) -> i32 {
    let input = slices(input, in_len);
    let data_out = slice_mut(data_out, data_cap);
    WS.with(|ws| {
        let Ok(s) = slot_of(ws, service, slot, generation) else {
            return E_STALE;
        };
        let mut step = ZStep::default();
        if s.input_done || input.is_empty() {
            step.consumed = in_len;
            // SAFETY: valid out pointer.
            unsafe { *out = step };
            return OK;
        }
        let mut at = 0usize;
        while at < input.len() {
            let mut action = 0u32; // 0 none, 1 text, 2 binary, 3 close, 4 error, 5 ping
            let mut event_len = 0usize;
            let mut ping = [0u8; CONTROL_MAX];
            let mut ping_len = 0usize;
            let mut close_code: Option<u16> = None;
            let mut failure: Option<FrameError> = None;
            let consumed;
            {
                let rest = &input[at..];
                let step_read = s.reader.read(&mut s.message, rest);
                consumed = step_read.consumed;
                match step_read.result {
                    Ok(None) => {}
                    Ok(Some(Event::Text(data))) => {
                        action = 1;
                        event_len = data.len();
                        if data.len() > data_out.len() {
                            return E_OUT;
                        }
                        if !data.is_empty() && !data_out.is_empty() {
                            data_out[..data.len()].copy_from_slice(data);
                        }
                    }
                    Ok(Some(Event::Binary(data))) => {
                        action = 2;
                        event_len = data.len();
                        if data.len() > data_out.len() {
                            return E_OUT;
                        }
                        if !data.is_empty() && !data_out.is_empty() {
                            data_out[..data.len()].copy_from_slice(data);
                        }
                    }
                    Ok(Some(Event::Ping(payload))) => {
                        action = 5;
                        ping_len = payload.len().min(CONTROL_MAX);
                        ping[..ping_len].copy_from_slice(&payload[..ping_len]);
                    }
                    Ok(Some(Event::Pong(_))) => {}
                    Ok(Some(Event::Close { code, .. })) => {
                        action = 3;
                        close_code = code;
                    }
                    Err(error) => {
                        action = 4;
                        failure = Some(error);
                    }
                }
            }
            if consumed == 0 && action == 0 {
                break;
            }
            at += consumed;
            match action {
                1 | 2 => {
                    step.consumed = at as u32;
                    step.event = action;
                    step.len = event_len as u32;
                    // SAFETY: valid out pointer.
                    unsafe { *out = step };
                    return OK;
                }
                5 => {
                    if let Some(output) = s.output.as_mut() {
                        let _ = output.pong(&ping[..ping_len]);
                    }
                }
                3 => {
                    if let Some(output) = s.output.as_mut() {
                        let _ = output.peer_close(close_code, now);
                    }
                    s.input_done = true;
                    step.flags = 1;
                    break;
                }
                4 => {
                    if let Some(output) = s.output.as_mut() {
                        let _ = output.fail(failure.unwrap_or(FrameError::ReservedBits), now);
                    }
                    s.input_done = true;
                    step.flags = 1;
                    break;
                }
                _ => {}
            }
            if consumed == 0 {
                break;
            }
        }
        step.consumed = at as u32;
        // SAFETY: valid out pointer.
        unsafe { *out = step };
        OK
    })
}

/// Copies the next output chunk (at most `cap` bytes) and returns its length.
///
/// # Safety
/// `out` is valid for `cap` bytes and `out_len` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_ws_chunk(
    service: u32,
    slot: u32,
    generation: u32,
    out: *mut u8,
    cap: u32,
    out_len: *mut u32,
) -> i32 {
    let out = slice_mut(out, cap);
    WS.with(|ws| {
        let Ok(s) = slot_of(ws, service, slot, generation) else {
            return E_STALE;
        };
        let Some(output) = s.output.as_mut() else {
            return E_STATE;
        };
        let chunk = output.chunk();
        let n = chunk.len().min(out.len());
        if n > 0 {
            out[..n].copy_from_slice(&chunk[..n]);
        }
        // SAFETY: valid out pointer.
        unsafe { *out_len = n as u32 };
        OK
    })
}

/// Applies a transport write result. `flags` reports bit 0 when a message
/// frame completed and bit 1 when the output is writable afterwards.
///
/// # Safety
/// `flags` is writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_ws_advance(
    service: u32,
    slot: u32,
    generation: u32,
    took: u32,
    now: u32,
    flags: *mut u32,
) -> i32 {
    let _ = now;
    WS.with(|ws| {
        let Ok(s) = slot_of(ws, service, slot, generation) else {
            return E_STALE;
        };
        let Some(output) = s.output.as_mut() else {
            return E_STATE;
        };
        let sent = match output.advance(took as usize) {
            Ok(sent) => sent,
            Err(_) => return E_INVAL,
        };
        if took > 0 {
            s.stall_since = None;
        }
        let mut flags_out = 0u32;
        if matches!(sent, Some(Sent::Message)) {
            flags_out |= 1;
        }
        if output.is_writable() {
            flags_out |= 2;
        }
        // SAFETY: valid out pointer.
        unsafe { *flags = flags_out };
        OK
    })
}

/// Clears the stall clock after the transport accepted bytes.
#[unsafe(no_mangle)]
pub extern "C" fn znx_ws_progress(service: u32, slot: u32, generation: u32) -> i32 {
    WS.with(|ws| {
        let Ok(s) = slot_of(ws, service, slot, generation) else {
            return E_STALE;
        };
        s.stall_since = None;
        OK
    })
}

/// Records that a transport send accepted nothing while output was pending.
#[unsafe(no_mangle)]
pub extern "C" fn znx_ws_blocked(
    service: u32,
    slot: u32,
    generation: u32,
    now: u32,
) -> i32 {
    WS.with(|ws| {
        let Ok(s) = slot_of(ws, service, slot, generation) else {
            return E_STALE;
        };
        if s.stall_since.is_none() {
            s.stall_since = Some(now);
        }
        OK
    })
}

/// Checks the close and stall deadlines. Returns 0 while open, 1 when the
/// close handshake ended or expired, 2 when a stalled peer hit its deadline.
#[unsafe(no_mangle)]
pub extern "C" fn znx_ws_check(service: u32, slot: u32, generation: u32, now: u32) -> i32 {
    WS.with(|ws| {
        let Ok(s) = slot_of(ws, service, slot, generation) else {
            return E_STALE;
        };
        let Some(output) = s.output.as_mut() else {
            return E_STATE;
        };
        if output.check(now).is_some() {
            return 1;
        }
        if let Some(since) = s.stall_since {
            if s.stall_ms != 0 && now.wrapping_sub(since) >= s.stall_ms {
                return 2;
            }
        }
        OK
    })
}

unsafe fn fill_slices<'a>(
    ptr: *const ZSlice,
    n: u32,
    out: &mut [&'a [u8]; MAX_LIST],
) -> Result<usize, i32> {
    let n = n as usize;
    if n > MAX_LIST {
        return Err(E_INVAL);
    }
    if n == 0 || ptr.is_null() {
        if n != 0 {
            return Err(E_INVAL);
        }
        return Ok(0);
    }
    // SAFETY: the caller passes n readable ZSlice records.
    let list = unsafe { core::slice::from_raw_parts(ptr, n) };
    for (i, item) in list.iter().enumerate() {
        if item.len == 0 {
            out[i] = &[];
            continue;
        }
        if item.ptr.is_null() {
            return Err(E_INVAL);
        }
        // SAFETY: each slice points to a readable buffer of len bytes.
        out[i] = unsafe { core::slice::from_raw_parts(item.ptr, item.len as usize) };
    }
    Ok(n)
}

/// Judges a complete request head for an upgrade and writes either the 101
/// response or the refusal into `out`. Returns 0 with an accept response, 1
/// with a refusal response, or a negative error.
///
/// # Safety
/// All pointer arguments are valid for their stated lengths and the out
/// pointers are writable.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_ws_upgrade_check(
    service: u32,
    slot: u32,
    generation: u32,
    sequence: u32,
    path: *const u8,
    path_len: u32,
    use_request_path: u32,
    hosts: *const ZSlice,
    hosts_n: u32,
    origin_kind: u32,
    origins: *const ZSlice,
    origins_n: u32,
    protocols: *const ZSlice,
    protocols_n: u32,
    out: *mut u8,
    out_cap: u32,
    out_len: *mut u32,
    proto_out: *mut u8,
    proto_cap: u32,
    proto_len: *mut u32,
) -> i32 {
    let mut hosts_arr: [&[u8]; MAX_LIST] = [&[]; MAX_LIST];
    let mut origins_arr: [&[u8]; MAX_LIST] = [&[]; MAX_LIST];
    let mut protocols_arr: [&[u8]; MAX_LIST] = [&[]; MAX_LIST];
    let hn = match unsafe { fill_slices(hosts, hosts_n, &mut hosts_arr) } {
        Ok(n) => n,
        Err(e) => return e,
    };
    let on = match unsafe { fill_slices(origins, origins_n, &mut origins_arr) } {
        Ok(n) => n,
        Err(e) => return e,
    };
    let pn = match unsafe { fill_slices(protocols, protocols_n, &mut protocols_arr) } {
        Ok(n) => n,
        Err(e) => return e,
    };
    let request_path = slices(path, path_len);
    let out = slice_mut(out, out_cap);
    let proto_out = slice_mut(proto_out, proto_cap);
    let result = with_parser(service, slot, generation, sequence, |parser| {
        let route = if use_request_path != 0 {
            match parser.path() {
                Some(path) => path,
                None => return E_STATE,
            }
        } else {
            request_path
        };
        let origins_policy = match origin_kind {
            0 => OriginPolicy::Any,
            1 => OriginPolicy::Listed(&origins_arr[..on]),
            2 => OriginPolicy::ListedOrAbsent(&origins_arr[..on]),
            _ => return E_INVAL,
        };
        let policy = Policy {
            path: route,
            hosts: &hosts_arr[..hn],
            origins: origins_policy,
            protocols: &protocols_arr[..pn],
        };
        match upgrade::check(parser, &policy) {
            Ok(accepted) => {
                let written = match upgrade::write_accept(&accepted, out) {
                    Some(n) => n,
                    None => return E_OUT,
                };
                // SAFETY: valid out pointers.
                unsafe {
                    *out_len = written as u32;
                    *proto_len = 0;
                }
                if let Some(protocol) = accepted.protocol {
                    if protocol.len() > proto_out.len() {
                        return E_OUT;
                    }
                    if !protocol.is_empty() && !proto_out.is_empty() {
                        proto_out[..protocol.len()].copy_from_slice(protocol);
                    }
                    // SAFETY: valid out pointer.
                    unsafe { *proto_len = protocol.len() as u32 };
                }
                OK
            }
            Err(error) => {
                let written = match upgrade::write_refusal(error, out) {
                    Some(n) => n,
                    None => return E_OUT,
                };
                // SAFETY: valid out pointers.
                unsafe {
                    *out_len = written as u32;
                    *proto_len = 0;
                }
                1
            }
        }
    });
    match result {
        Ok(code) => code,
        Err(e) => e,
    }
}

#[allow(dead_code)]
fn accept_len() -> usize {
    ACCEPT_LEN
}

#[allow(dead_code)]
fn accepted_is_used(_: &Accepted<'_>) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fill_slices_guards_empty_null() {
        let empty = ZSlice {
            ptr: core::ptr::null(),
            len: 0,
        };
        let mut out: [&[u8]; MAX_LIST] = [&[]; MAX_LIST];
        // SAFETY: valid local array of one zero-length slice.
        assert_eq!(unsafe { fill_slices(&empty, 1, &mut out) }, Ok(1));
        assert!(out[0].is_empty());
        let bad = ZSlice {
            ptr: core::ptr::null(),
            len: 1,
        };
        // SAFETY: fill_slices must reject a null pointer with non-zero length.
        assert_eq!(unsafe { fill_slices(&bad, 1, &mut out) }, Err(E_INVAL));
    }
}

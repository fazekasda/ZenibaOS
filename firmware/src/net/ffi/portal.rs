// SPDX-License-Identifier: Apache-2.0
//! The portal rules of `portal.rs` (N78) as C calls. The C binding
//! (`firmware/runtime/znet_portal.c`) owns the HTTP server, the N77 portal
//! DNS endpoint and the N50 DHCP hook. This file only stores the active
//! portal path and answers the pure decisions, so no allocation, formatting
//! or service call runs here.
//!
//! The configuration is kept behind a spin lock. The HTTP request hook runs
//! under the binding's port lock and takes this lock only for the decision
//! and fixed destination; no callback into C runs while it is held.

use super::sync::Cell;
use crate::net::portal::{self, Decision, Portal};

static STATE: Cell<Portal> = Cell::new(Portal::new());

fn bytes<'a>(ptr: *const u8, len: u32) -> &'a [u8] {
    if len == 0 || ptr.is_null() {
        &[]
    } else {
        // SAFETY: the caller passes a readable buffer of len bytes.
        unsafe { core::slice::from_raw_parts(ptr, len as usize) }
    }
}

fn bytes_mut<'a>(ptr: *mut u8, len: u32) -> &'a mut [u8] {
    if len == 0 || ptr.is_null() {
        &mut []
    } else {
        // SAFETY: the caller passes a writable buffer of len bytes.
        unsafe { core::slice::from_raw_parts_mut(ptr, len as usize) }
    }
}

/// Clears the portal path and disarms probe handling.
#[unsafe(no_mangle)]
pub extern "C" fn znx_portal_reset() {
    STATE.with(|p| p.clear());
}

/// Validates one enable request before the binding touches the network. The
/// arguments are booleans as 0/1. Returns 0 or a negative `ZNP_E_*` code.
///
/// # Safety
/// `path` is readable for `path_len` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_portal_check_enable(
    port: u32,
    open: u32,
    owned: u32,
    ap_active: u32,
    path: *const u8,
    path_len: u32,
) -> i32 {
    let path = bytes(path, path_len);
    let port = if port <= u16::MAX as u32 {
        port as u16
    } else {
        return portal::E_INVAL;
    };
    match portal::check_enable(port, open != 0, owned != 0, ap_active != 0, path) {
        Ok(()) => 0,
        Err(e) => e,
    }
}

/// Stores the validated portal path and arms probe handling after every
/// service reservation succeeded. Returns 0 or `ZNP_E_INVAL`.
///
/// # Safety
/// `path` is readable for `path_len` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_portal_configure(path: *const u8, path_len: u32) -> i32 {
    let path = bytes(path, path_len);
    STATE.with(|p| match p.configure(path) {
        Ok(()) => 0,
        Err(e) => e,
    })
}

/// Stops probe handling and clears the stored path.
#[unsafe(no_mangle)]
pub extern "C" fn znx_portal_disable() {
    STATE.with(|p| p.clear());
}

/// Whether probe handling is armed.
#[unsafe(no_mangle)]
pub extern "C" fn znx_portal_active() -> u32 {
    STATE.with(|p| u32::from(p.active()))
}

/// Classifies one request for the active portal. Returns 0 when the request
/// passes to the app, the positive Location length when it is redirected, or
/// a negative error when the destination does not fit.
///
/// # Safety
/// All input slices are readable for their lengths; `out` is writable for
/// `out_cap` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn znx_portal_classify(
    method: *const u8,
    method_len: u32,
    path: *const u8,
    path_len: u32,
    host: *const u8,
    host_len: u32,
    out: *mut u8,
    out_cap: u32,
) -> i32 {
    let method = bytes(method, method_len);
    let path = bytes(path, path_len);
    let host = bytes(host, host_len);
    let out = bytes_mut(out, out_cap);
    STATE.with(|p| {
        if p.decide(method, path, host) != Decision::Redirect {
            return 0;
        }
        match portal::fixed_location(p.path(), out) {
            Some(n) => n as i32,
            None => portal::E_INVAL,
        }
    })
}

/// One-member wrapper matching the C `znp_steps_t`. In C it is a distinct
/// type, so a `znp_error_t` cannot be passed as a step bit.
#[repr(C)]
#[derive(Copy, Clone)]
pub struct ZnpSteps {
    pub bits: u32,
}

const _: () = {
    use core::mem::{offset_of, size_of};
    assert!(size_of::<ZnpSteps>() == 4);
    assert!(offset_of!(ZnpSteps, bits) == 0);
};

/// The steps to undo after `failed_step` failed given `done` completed. Both
/// arguments are bit masks of `ZNP_STEP_*` values (never an error code).
/// Returns a bit mask of `ZNP_STEP_*` values.
#[unsafe(no_mangle)]
pub extern "C" fn znx_portal_rollback(done: ZnpSteps, failed_step: ZnpSteps) -> ZnpSteps {
    ZnpSteps {
        bits: portal::rollback_plan(done.bits, failed_step.bits),
    }
}

/// Whether an active portal must tear down for a trigger. Returns 1 or 0.
#[unsafe(no_mangle)]
pub extern "C" fn znx_portal_should_teardown(
    trigger: u32,
    mode: u32,
    phase: u32,
    current_epoch: u32,
    portal_epoch: u32,
) -> u32 {
    u32::from(portal::should_teardown(
        trigger,
        mode as u8,
        phase as u8,
        current_epoch,
        portal_epoch,
    ))
}

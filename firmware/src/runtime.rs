// SPDX-License-Identifier: Apache-2.0
//! C entry points of the supervisor for the threaded MicroPython runtime.
//!
//! The C runtime adapter (`firmware/runtime/zeniba_runtime.c`) owns the VM,
//! both dispatch loops and every Python call. It reaches the supervisor only
//! through the `zeniba_sv_*` functions below, and only from core 0, between
//! foreground callbacks. Every argument and result is an integer or one of the
//! 16-byte structs from [`abi`](crate::supervisor::abi), so no Rust enum or
//! reference crosses the boundary. `firmware/runtime/zeniba_supervisor.h`
//! declares the same functions and constants for C.
//!
//! The functions never call back into C, so a MicroPython non-local return can
//! never unwind through a Rust frame.
//!
//! The [`ops`] functions hold the logic and take the supervisor explicitly, so
//! host tests can drive them without the firmware's static instance.

use crate::supervisor::abi::{RawAck, RawCommand};
use crate::supervisor::{
    AckError, AppRef, Event, ForegroundLaunch, InstanceId, Notice, Phase, PostError, Requester,
    Slot, SpawnError, StopError, StopReason, Supervisor,
};

/// Requester slot value meaning "the system", not a guest instance.
pub const REQUESTER_SYSTEM: u8 = 0xff;

/// Result codes. Zero is success, negative values are errors.
pub const OK: i32 = 0;
/// `launch_foreground` reserved the app for later.
pub const QUEUED: i32 = 1;
pub const ERR_BUSY: i32 = -1;
pub const ERR_DENIED: i32 = -2;
pub const ERR_STALE: i32 = -3;
pub const ERR_STOPPING: i32 = -4;
pub const ERR_FULL: i32 = -5;
pub const ERR_UNEXPECTED: i32 = -6;
pub const ERR_MALFORMED: i32 = -7;
/// A slot, requester or generation argument is out of range.
pub const ERR_ARGUMENT: i32 = -8;

pub const NOTICE_STARTED: u8 = 1;
pub const NOTICE_STOPPED: u8 = 2;

pub const REASON_NONE: u8 = 0;
pub const REASON_REQUESTED: u8 = 1;
pub const REASON_STOPPED_BY_OWNER: u8 = 2;
pub const REASON_OWNER_STOPPED: u8 = 3;
pub const REASON_REPLACED: u8 = 4;
pub const REASON_EXITED: u8 = 5;
pub const REASON_START_FAILED: u8 = 6;
pub const REASON_RAISED: u8 = 7;

/// Slot phases reported by [`ops::phase`].
pub const PHASE_FREE: i32 = 0;
pub const PHASE_STARTING: i32 = 1;
pub const PHASE_RUNNING: i32 = 2;
pub const PHASE_HELD: i32 = 3;
/// Stop requested. The slot frees when its dispatcher acknowledges the stop.
pub const PHASE_STOPPING: i32 = 4;

/// A lifecycle notice for C. 16 bytes, 4-byte aligned, integers only.
///
/// `detail` carries the adapter's error code for `REASON_START_FAILED` and
/// `REASON_RAISED`, otherwise 0.
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RawNotice {
    pub kind: u8,
    pub slot: u8,
    pub reason: u8,
    pub reserved: u8,
    pub generation: u32,
    pub detail: u32,
    pub reserved2: u32,
}

const _: () = {
    assert!(core::mem::size_of::<RawNotice>() == 16);
    assert!(core::mem::align_of::<RawNotice>() == 4);
};

impl From<Notice> for RawNotice {
    fn from(notice: Notice) -> Self {
        let (kind, id, reason, detail) = match notice {
            Notice::Started(id) => (NOTICE_STARTED, id, REASON_NONE, 0),
            Notice::Stopped { instance, reason } => {
                let (reason, detail) = match reason {
                    StopReason::Requested => (REASON_REQUESTED, 0),
                    StopReason::StoppedByOwner => (REASON_STOPPED_BY_OWNER, 0),
                    StopReason::OwnerStopped => (REASON_OWNER_STOPPED, 0),
                    StopReason::Replaced => (REASON_REPLACED, 0),
                    StopReason::Exited => (REASON_EXITED, 0),
                    StopReason::StartFailed(code) => (REASON_START_FAILED, code),
                    StopReason::Raised(code) => (REASON_RAISED, code),
                };
                (NOTICE_STOPPED, instance, reason, detail)
            }
        };
        Self {
            kind,
            slot: id.slot as u8,
            reason,
            reserved: 0,
            generation: id.generation,
            detail,
            reserved2: 0,
        }
    }
}

/// Supervisor operations with C-shaped arguments and results.
pub mod ops {
    use super::*;

    fn instance(slot: u8, generation: u32) -> Result<InstanceId, i32> {
        match Slot::from_raw(slot) {
            Some(slot) if generation != 0 => Ok(InstanceId { slot, generation }),
            _ => Err(ERR_ARGUMENT),
        }
    }

    fn requester(slot: u8, generation: u32) -> Result<Requester, i32> {
        if slot == REQUESTER_SYSTEM {
            return Ok(Requester::System);
        }
        instance(slot, generation).map(Requester::Instance)
    }

    /// Returns `OK` and the new generation, or `QUEUED` with generation 0.
    pub fn launch_foreground(sup: &mut Supervisor, app: u32) -> (i32, u32) {
        match sup.launch_foreground(AppRef(app)) {
            ForegroundLaunch::Started(id) => (OK, id.generation),
            ForegroundLaunch::Queued => (QUEUED, 0),
        }
    }

    pub fn spawn_worker(
        sup: &mut Supervisor,
        requester_slot: u8,
        requester_generation: u32,
        app: u32,
    ) -> (i32, u32) {
        let requester = match requester(requester_slot, requester_generation) {
            Ok(requester) => requester,
            Err(code) => return (code, 0),
        };
        match sup.spawn_worker(requester, AppRef(app)) {
            Ok(id) => (OK, id.generation),
            Err(SpawnError::Busy) => (ERR_BUSY, 0),
            Err(SpawnError::Denied) => (ERR_DENIED, 0),
            Err(SpawnError::Stale) => (ERR_STALE, 0),
        }
    }

    pub fn stop(
        sup: &mut Supervisor,
        requester_slot: u8,
        requester_generation: u32,
        slot: u8,
        generation: u32,
    ) -> i32 {
        let (requester, target) = match (
            requester(requester_slot, requester_generation),
            instance(slot, generation),
        ) {
            (Ok(requester), Ok(target)) => (requester, target),
            _ => return ERR_ARGUMENT,
        };
        match sup.stop(requester, target) {
            Ok(()) => OK,
            Err(StopError::Stale) => ERR_STALE,
            Err(StopError::Denied) => ERR_DENIED,
        }
    }

    pub fn post_event(sup: &mut Supervisor, slot: u8, generation: u32, kind: u16, arg: u32) -> i32 {
        let target = match instance(slot, generation) {
            Ok(target) => target,
            Err(code) => return code,
        };
        match sup.post_event(target, Event { kind, arg }) {
            Ok(()) => OK,
            Err(PostError::Stale) => ERR_STALE,
            Err(PostError::Stopping) => ERR_STOPPING,
            Err(PostError::Full) => ERR_FULL,
        }
    }

    pub fn next_command(sup: &mut Supervisor, slot: u8) -> Result<Option<RawCommand>, i32> {
        let slot = Slot::from_raw(slot).ok_or(ERR_ARGUMENT)?;
        Ok(sup.next_command(slot).map(RawCommand::from))
    }

    pub fn acknowledge(sup: &mut Supervisor, raw: RawAck) -> i32 {
        match sup.acknowledge_raw(raw) {
            Ok(()) => OK,
            Err(AckError::Stale) => ERR_STALE,
            Err(AckError::Unexpected) => ERR_UNEXPECTED,
            Err(AckError::Malformed(_)) => ERR_MALFORMED,
        }
    }

    pub fn take_notice(sup: &mut Supervisor) -> Option<RawNotice> {
        sup.take_notice().map(RawNotice::from)
    }

    /// Generation of the slot's live or stopping occupant, or 0.
    pub fn occupant(sup: &Supervisor, slot: u8) -> u32 {
        Slot::from_raw(slot)
            .and_then(|slot| sup.instance(slot))
            .map_or(0, |info| info.id.generation)
    }

    /// Generation of the foreground instance that owns the slot's occupant,
    /// or 0 when the slot is free, its occupant is independent or the slot
    /// is out of range. Only a worker can have an owner.
    pub fn owner(sup: &Supervisor, slot: u8) -> u32 {
        Slot::from_raw(slot)
            .and_then(|slot| sup.instance(slot))
            .and_then(|info| info.owner)
            .map_or(0, |id| id.generation)
    }

    /// Events queued for the slot's occupant and not yet handed to its
    /// dispatcher: 0 when the slot is free, or `ERR_ARGUMENT`. A held
    /// foreground's events wait here until it resumes or stops.
    pub fn queued(sup: &Supervisor, slot: u8) -> i32 {
        let Some(slot) = Slot::from_raw(slot) else {
            return ERR_ARGUMENT;
        };
        sup.instance(slot).map_or(0, |info| {
            i32::try_from(info.queued_events).unwrap_or(i32::MAX)
        })
    }

    /// Latches a Home press. It takes effect once the foreground has no
    /// callback outstanding, and a full event queue cannot discard it.
    pub fn press_home(sup: &mut Supervisor) {
        sup.press_home();
    }

    /// Clears a Home hold so the held foreground receives its queued events
    /// again. Returns false when there is no live foreground to resume.
    pub fn resume_foreground(sup: &mut Supervisor) -> bool {
        sup.resume_foreground()
    }

    /// The Home request once it has taken effect: `Some` with the held
    /// foreground's generation, or `Some(0)` if no foreground was live.
    /// `None` while no request is ready. Each request is reported once.
    pub fn take_home(sup: &mut Supervisor) -> Option<u32> {
        sup.take_home()
            .map(|home| home.foreground.map_or(0, |id| id.generation))
    }

    /// 1 while a launch may still read the app registry, else 0. See
    /// [`Supervisor::launch_pending`].
    pub fn launch_pending(sup: &Supervisor) -> i32 {
        i32::from(sup.launch_pending())
    }

    /// The slot's `PHASE_*` value, or `ERR_ARGUMENT`.
    pub fn phase(sup: &Supervisor, slot: u8) -> i32 {
        let Some(slot) = Slot::from_raw(slot) else {
            return ERR_ARGUMENT;
        };
        match sup.instance(slot).map(|info| info.phase) {
            None => PHASE_FREE,
            Some(Phase::Starting) => PHASE_STARTING,
            Some(Phase::Running) => PHASE_RUNNING,
            Some(Phase::Held) => PHASE_HELD,
            Some(Phase::Stopping) => PHASE_STOPPING,
        }
    }
}

/// The firmware's supervisor and its exported C functions.
#[cfg(all(feature = "vm", not(test)))]
mod exports {
    use super::*;
    use core::cell::UnsafeCell;

    /// The firmware's only supervisor.
    ///
    /// The C adapter calls `zeniba_sv_*` from core 0 only and never from an
    /// interrupt handler, and every call returns before the next one starts.
    /// `zeniba_runtime.c` checks the core on each call and refuses calls from
    /// core 1. That rule is what makes this shared mutable static sound.
    struct CoreZero(UnsafeCell<Supervisor>);

    // SAFETY: see the type documentation. Access is confined to one core.
    unsafe impl Sync for CoreZero {}

    static SUPERVISOR: CoreZero = CoreZero(UnsafeCell::new(Supervisor::new()));

    fn supervisor() -> &'static mut Supervisor {
        // SAFETY: calls are serialized on core 0 (see `CoreZero`), and no
        // function below keeps the reference past its return.
        unsafe { &mut *SUPERVISOR.0.get() }
    }

    /// Discards all state. Called by the adapter when the VM (re)starts.
    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_reset() {
        *supervisor() = Supervisor::new();
    }

    /// # Safety
    /// `generation` must be valid for a `u32` write.
    #[unsafe(no_mangle)]
    pub unsafe extern "C" fn zeniba_sv_launch_foreground(app: u32, generation: *mut u32) -> i32 {
        let (code, id) = ops::launch_foreground(supervisor(), app);
        // SAFETY: guaranteed by the caller.
        unsafe { generation.write(id) };
        code
    }

    /// # Safety
    /// `generation` must be valid for a `u32` write.
    #[unsafe(no_mangle)]
    pub unsafe extern "C" fn zeniba_sv_spawn_worker(
        requester_slot: u8,
        requester_generation: u32,
        app: u32,
        generation: *mut u32,
    ) -> i32 {
        let (code, id) = ops::spawn_worker(supervisor(), requester_slot, requester_generation, app);
        // SAFETY: guaranteed by the caller.
        unsafe { generation.write(id) };
        code
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_stop(
        requester_slot: u8,
        requester_generation: u32,
        slot: u8,
        generation: u32,
    ) -> i32 {
        ops::stop(
            supervisor(),
            requester_slot,
            requester_generation,
            slot,
            generation,
        )
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_post_event(slot: u8, generation: u32, kind: u16, arg: u32) -> i32 {
        ops::post_event(supervisor(), slot, generation, kind, arg)
    }

    /// Writes the slot's next command and returns 1, or returns 0 when the
    /// slot has nothing to do, or `ERR_ARGUMENT`.
    ///
    /// # Safety
    /// `command` must be valid for a `RawCommand` write.
    #[unsafe(no_mangle)]
    pub unsafe extern "C" fn zeniba_sv_next_command(slot: u8, command: *mut RawCommand) -> i32 {
        match ops::next_command(supervisor(), slot) {
            Ok(Some(raw)) => {
                // SAFETY: guaranteed by the caller.
                unsafe { command.write(raw) };
                1
            }
            Ok(None) => 0,
            Err(code) => code,
        }
    }

    /// # Safety
    /// `ack` must be valid for a `RawAck` read. Every bit pattern is accepted
    /// and validated.
    #[unsafe(no_mangle)]
    pub unsafe extern "C" fn zeniba_sv_acknowledge(ack: *const RawAck) -> i32 {
        // SAFETY: guaranteed by the caller. RawAck has no invalid values.
        let raw = unsafe { ack.read() };
        ops::acknowledge(supervisor(), raw)
    }

    /// Writes the oldest notice and returns 1, or returns 0.
    ///
    /// # Safety
    /// `notice` must be valid for a `RawNotice` write.
    #[unsafe(no_mangle)]
    pub unsafe extern "C" fn zeniba_sv_take_notice(notice: *mut RawNotice) -> i32 {
        match ops::take_notice(supervisor()) {
            Some(raw) => {
                // SAFETY: guaranteed by the caller.
                unsafe { notice.write(raw) };
                1
            }
            None => 0,
        }
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_notices_dropped() -> u32 {
        supervisor().notices_dropped()
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_occupant(slot: u8) -> u32 {
        ops::occupant(supervisor(), slot)
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_phase(slot: u8) -> i32 {
        ops::phase(supervisor(), slot)
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_owner(slot: u8) -> u32 {
        ops::owner(supervisor(), slot)
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_queued(slot: u8) -> i32 {
        ops::queued(supervisor(), slot)
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_launch_pending() -> i32 {
        ops::launch_pending(supervisor())
    }

    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_press_home() {
        ops::press_home(supervisor());
    }

    /// Returns 1 if a live foreground was resumed after Home, otherwise 0.
    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_resume_foreground() -> i32 {
        i32::from(ops::resume_foreground(supervisor()))
    }

    /// Writes the held foreground's generation (0 if none was live) and
    /// returns 1 once a Home press has taken effect, or returns 0.
    ///
    /// # Safety
    /// `generation` must be valid for a `u32` write.
    #[unsafe(no_mangle)]
    pub unsafe extern "C" fn zeniba_sv_take_home(generation: *mut u32) -> i32 {
        match ops::take_home(supervisor()) {
            Some(id) => {
                // SAFETY: guaranteed by the caller.
                unsafe { generation.write(id) };
                1
            }
            None => 0,
        }
    }

    /// 1 while a queued or unacknowledged launch uses the registry entry
    /// `app`. For the native network images; last in this module so that the
    /// V1 build keeps its line numbers.
    #[cfg(feature = "net_native")]
    #[unsafe(no_mangle)]
    pub extern "C" fn zeniba_sv_launch_pending_for(app: u32) -> i32 {
        i32::from(supervisor().launch_pending_for(Some(AppRef(app))))
    }
}

#[cfg(test)]
mod tests;

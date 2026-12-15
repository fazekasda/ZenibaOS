// SPDX-License-Identifier: Apache-2.0
//! The Rust side of the native network ABI. `firmware/net/net_abi.h` declares
//! the same records and values in C. Both files assert the record layout when
//! they compile. A change to a record or value must change both files and the
//! version, which stays 1 while the ABI is first being defined.

use core::mem::{align_of, offset_of, size_of};

/// Version of the C/Rust native network ABI. Equal to `ZN_ABI_VERSION` in
/// `firmware/net/net_abi.h`.
pub const ABI_VERSION: u32 = 1;

/// The full identity of a network resource, `zn_identity_t` in C.
///
/// An asynchronous operation copies all of it when it starts, never changes
/// the copy, and hands it back with the result. A result belongs to a resource
/// only if every field matches: slots and indices are reused, so neither they
/// nor an address prove identity.
#[repr(C)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Identity {
    /// Life of the MicroPython VM.
    pub vm_epoch: u32,
    /// Process instance within the slot.
    pub generation: u32,
    /// Life of the link and address the operation used.
    pub interface_epoch: u32,
    /// Use of the resource index.
    pub sequence: u32,
    /// Resource index.
    pub index: u16,
    /// Process slot.
    pub slot: u8,
    /// Must be zero.
    pub reserved: u8,
}

/// The kind of action a core 0 transition returns. A receiver must reject a
/// value that is not listed here and must not treat it as NONE.
pub type ActionKind = u8;

/// No action.
pub const ACTION_NONE: ActionKind = 0;
/// Start a DNS lookup.
pub const ACTION_DNS_START: ActionKind = 1;
/// Write bytes to a TCP connection.
pub const ACTION_TCP_WRITE: ActionKind = 2;
/// Arm a deadline.
pub const ACTION_ARM_DEADLINE: ActionKind = 3;
/// Signal readiness to the owner.
pub const ACTION_NOTIFY: ActionKind = 4;

/// The completion status of a native operation. A receiver must reject a value
/// that is not listed here. These values are internal to the native network
/// code. They are not guest errno values, supervisor results or legacy network
/// service errors, and must be mapped explicitly at those boundaries.
pub type Status = i32;

/// The operation succeeded.
pub const STATUS_OK: Status = 0;
/// No progress is possible now; try again later.
pub const STATUS_WOULD_BLOCK: Status = -1;
/// An argument, tag or state is not valid.
pub const STATUS_INVALID: Status = -2;
/// The identity no longer names a live resource.
pub const STATUS_STALE: Status = -3;
/// Another operation holds the resource.
pub const STATUS_BUSY: Status = -4;
/// A bounded queue, table or buffer is full.
pub const STATUS_NO_SPACE: Status = -5;
/// The resource or its connection is closed.
pub const STATUS_CLOSED: Status = -6;
/// The driver or transport failed.
pub const STATUS_IO: Status = -7;
/// The operation was cancelled before it finished.
pub const STATUS_CANCELLED: Status = -8;

// The field sizes add up to 20 bytes, so there is no implicit padding.
const _: () = {
    assert!(size_of::<Identity>() == 20);
    assert!(align_of::<Identity>() == 4);
    assert!(offset_of!(Identity, vm_epoch) == 0);
    assert!(offset_of!(Identity, generation) == 4);
    assert!(offset_of!(Identity, interface_epoch) == 8);
    assert!(offset_of!(Identity, sequence) == 12);
    assert!(offset_of!(Identity, index) == 16);
    assert!(offset_of!(Identity, slot) == 18);
    assert!(offset_of!(Identity, reserved) == 19);
};

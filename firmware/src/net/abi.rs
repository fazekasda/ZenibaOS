// SPDX-License-Identifier: Apache-2.0
//! The Rust side of the native network ABI. `firmware/net/net_abi.h` declares
//! the same records in C. Both files assert the layout when they compile, so
//! a change to a record must change both and the version.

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

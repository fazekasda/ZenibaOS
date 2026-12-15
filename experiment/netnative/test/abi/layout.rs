// SPDX-License-Identifier: Apache-2.0
//! Compile-only probe of `firmware/src/net/abi.rs`. It emits what the compiler
//! computed into `.zn_layout`. `layout.c` emits the same words in the same
//! order, so the two sections must be byte-identical for one target.

#![no_std]

#[path = "../../../../firmware/src/net/abi.rs"]
pub mod abi;

use abi::{
    ABI_VERSION, ACTION_ARM_DEADLINE, ACTION_DNS_START, ACTION_NONE, ACTION_NOTIFY,
    ACTION_TCP_WRITE, ActionKind, Identity, STATUS_BUSY, STATUS_CANCELLED, STATUS_CLOSED,
    STATUS_INVALID, STATUS_IO, STATUS_NO_SPACE, STATUS_OK, STATUS_STALE, STATUS_WOULD_BLOCK,
    Status,
};
use core::mem::{align_of, offset_of, size_of};

// The words below show size and value. These show signedness.
const _: () = {
    assert!(ActionKind::MIN == 0, "ActionKind is unsigned");
    assert!(Status::MIN < 0, "Status is signed");
};

#[used]
#[unsafe(link_section = ".zn_layout")]
static ZN_LAYOUT: [u32; 26] = [
    ABI_VERSION,
    size_of::<Identity>() as u32,
    align_of::<Identity>() as u32,
    offset_of!(Identity, vm_epoch) as u32,
    offset_of!(Identity, generation) as u32,
    offset_of!(Identity, interface_epoch) as u32,
    offset_of!(Identity, sequence) as u32,
    offset_of!(Identity, index) as u32,
    offset_of!(Identity, slot) as u32,
    offset_of!(Identity, reserved) as u32,
    size_of::<ActionKind>() as u32,
    ACTION_NONE as u32,
    ACTION_DNS_START as u32,
    ACTION_TCP_WRITE as u32,
    ACTION_ARM_DEADLINE as u32,
    ACTION_NOTIFY as u32,
    size_of::<Status>() as u32,
    STATUS_OK as u32,
    STATUS_WOULD_BLOCK as u32,
    STATUS_INVALID as u32,
    STATUS_STALE as u32,
    STATUS_BUSY as u32,
    STATUS_NO_SPACE as u32,
    STATUS_CLOSED as u32,
    STATUS_IO as u32,
    STATUS_CANCELLED as u32,
];

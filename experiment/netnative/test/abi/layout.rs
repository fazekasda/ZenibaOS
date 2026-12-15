// SPDX-License-Identifier: Apache-2.0
//! Compile-only probe of `firmware/src/net/abi.rs`. It emits what the compiler
//! computed into `.zn_layout`. `layout.c` emits the same words in the same
//! order, so the two sections must be byte-identical for one target.

#![no_std]

#[path = "../../../../firmware/src/net/abi.rs"]
pub mod abi;

use abi::{ABI_VERSION, Identity};
use core::mem::{align_of, offset_of, size_of};

#[used]
#[unsafe(link_section = ".zn_layout")]
static ZN_LAYOUT: [u32; 10] = [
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
];

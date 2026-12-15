// SPDX-License-Identifier: Apache-2.0
//
// Compile-only probe of firmware/net/net_abi.h, as C11 or C++11. It emits what
// the compiler computed into .zn_layout. layout.rs emits the same words in the
// same order, so the two sections must be byte-identical for one target.

#include <stdalign.h>
#include <stddef.h>
#include <stdint.h>

#include "net_abi.h"

__attribute__((used, section(".zn_layout"))) static const uint32_t zn_layout[] = {
    ZN_ABI_VERSION,
    sizeof(zn_identity_t),
    alignof(zn_identity_t),
    offsetof(zn_identity_t, vm_epoch),
    offsetof(zn_identity_t, generation),
    offsetof(zn_identity_t, interface_epoch),
    offsetof(zn_identity_t, sequence),
    offsetof(zn_identity_t, index),
    offsetof(zn_identity_t, slot),
    offsetof(zn_identity_t, reserved),
};

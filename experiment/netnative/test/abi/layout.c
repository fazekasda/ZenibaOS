// SPDX-License-Identifier: Apache-2.0
//
// Compile-only probe of firmware/net/net_abi.h, as C11 or C++11. It emits what
// the compiler computed into .zn_layout. layout.rs emits the same words in the
// same order, so the two sections must be byte-identical for one target.

#include <assert.h>
#include <stdalign.h>
#include <stddef.h>
#include <stdint.h>

#include "net_abi.h"

// The words below show size and value. These show signedness.
static_assert((zn_action_kind_t)-1 > 0, "zn_action_kind_t is unsigned");
static_assert((zn_status_t)-1 < 0, "zn_status_t is signed");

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
    sizeof(zn_action_kind_t),
    ZN_ACTION_NONE,
    ZN_ACTION_DNS_START,
    ZN_ACTION_TCP_WRITE,
    ZN_ACTION_ARM_DEADLINE,
    ZN_ACTION_NOTIFY,
    sizeof(zn_status_t),
    (uint32_t)ZN_STATUS_OK,
    (uint32_t)ZN_STATUS_WOULD_BLOCK,
    (uint32_t)ZN_STATUS_INVALID,
    (uint32_t)ZN_STATUS_STALE,
    (uint32_t)ZN_STATUS_BUSY,
    (uint32_t)ZN_STATUS_NO_SPACE,
    (uint32_t)ZN_STATUS_CLOSED,
    (uint32_t)ZN_STATUS_IO,
    (uint32_t)ZN_STATUS_CANCELLED,
};

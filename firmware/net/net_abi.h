// SPDX-License-Identifier: Apache-2.0
//
// The C side of the native network ABI. firmware/src/net/abi.rs declares the
// same records in Rust. Both files assert the layout when they compile, so a
// change to a record must change both and the version. Usable from C11 and
// C++11. Types only: this header declares no functions.

#ifndef ZENIBA_NET_ABI_H
#define ZENIBA_NET_ABI_H

#include <stddef.h>
#include <stdint.h>

// Equal to ABI_VERSION in firmware/src/net/abi.rs.
#define ZN_ABI_VERSION 1u

// The full identity of a network resource. An asynchronous operation copies
// all of it when it starts, never changes the copy, and hands it back with
// the result. A result belongs to a resource only if every field matches:
// slots and indices are reused, so neither they nor an address prove identity.
typedef struct {
    uint32_t vm_epoch;        // life of the MicroPython VM
    uint32_t generation;      // process instance within the slot
    uint32_t interface_epoch; // life of the link and address the operation used
    uint32_t sequence;        // use of the resource index
    uint16_t index;           // resource index
    uint8_t slot;             // process slot
    uint8_t reserved;         // must be zero
} zn_identity_t;

#ifdef __cplusplus
#define ZN_ABI_ASSERT(cond, msg) static_assert(cond, msg)
#define ZN_ABI_ALIGNOF(type) alignof(type)
#else
#define ZN_ABI_ASSERT(cond, msg) _Static_assert(cond, msg)
#define ZN_ABI_ALIGNOF(type) _Alignof(type)
#endif

// The field sizes add up to 20 bytes, so there is no implicit padding.
ZN_ABI_ASSERT(sizeof(zn_identity_t) == 20, "zn_identity_t size");
ZN_ABI_ASSERT(ZN_ABI_ALIGNOF(zn_identity_t) == 4, "zn_identity_t alignment");
ZN_ABI_ASSERT(offsetof(zn_identity_t, vm_epoch) == 0, "zn_identity_t.vm_epoch");
ZN_ABI_ASSERT(offsetof(zn_identity_t, generation) == 4, "zn_identity_t.generation");
ZN_ABI_ASSERT(offsetof(zn_identity_t, interface_epoch) == 8, "zn_identity_t.interface_epoch");
ZN_ABI_ASSERT(offsetof(zn_identity_t, sequence) == 12, "zn_identity_t.sequence");
ZN_ABI_ASSERT(offsetof(zn_identity_t, index) == 16, "zn_identity_t.index");
ZN_ABI_ASSERT(offsetof(zn_identity_t, slot) == 18, "zn_identity_t.slot");
ZN_ABI_ASSERT(offsetof(zn_identity_t, reserved) == 19, "zn_identity_t.reserved");

#undef ZN_ABI_ALIGNOF
#undef ZN_ABI_ASSERT

#endif // ZENIBA_NET_ABI_H

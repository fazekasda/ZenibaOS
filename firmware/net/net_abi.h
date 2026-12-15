// SPDX-License-Identifier: Apache-2.0
//
// The C side of the native network ABI. firmware/src/net/abi.rs declares the
// same records and values in Rust. Both files assert the record layout when
// they compile. A change to a record or value must change both files and the
// version, which stays 1 while the ABI is first being defined. Usable from C11
// and C++11. Types and constants only: this header declares no functions.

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

// The kind of action a core 0 transition returns. A receiver must reject a
// value that is not listed here and must not treat it as NONE.
typedef uint8_t zn_action_kind_t;

#define ZN_ACTION_NONE         0u // No action.
#define ZN_ACTION_DNS_START    1u // Start a DNS lookup.
#define ZN_ACTION_TCP_WRITE    2u // Write bytes to a TCP connection.
#define ZN_ACTION_ARM_DEADLINE 3u // Arm a deadline.
#define ZN_ACTION_NOTIFY       4u // Signal readiness to the owner.

// One bounded action for the driver. It carries no pointer: bytes are named by
// a range in reserved storage that the resource owns and that stays in place
// and unchanged until the operation completes or is retired. It is never guest
// memory. Before using a range, the receiver checks it against the storage
// size without wrapping arithmetic: offset <= size and length <= size - offset.
//
//   NONE          Every field is zero, identity and operation included.
//   DNS_START     offset and length name the host name; length is not zero.
//   TCP_WRITE     offset and length name the bytes to send; length is not zero.
//   ARM_DEADLINE  value is an absolute time in wrapping monotonic milliseconds.
//                 Compare it by wrap-safe difference. Zero is a valid time.
//   NOTIFY        value holds the readiness bits.
//
// Every kind except NONE sets identity and operation. Fields a kind does not
// use are zero.
typedef struct {
    zn_identity_t identity; // resource the action is for
    uint32_t operation;     // nonzero, per resource; completions echo it
    uint32_t offset;        // byte offset in the resource's reserved storage
    uint32_t length;        // length in bytes
    uint32_t value;         // deadline or readiness bits
    zn_action_kind_t kind;  // ZN_ACTION_*
    uint8_t reserved[3];    // must be zero
} zn_action_t;

// The completion status of a native operation. A receiver must reject a value
// that is not listed here. These values are internal to the native network
// code. They are not guest errno values, supervisor results or legacy network
// service errors, and must be mapped explicitly at those boundaries.
typedef int32_t zn_status_t;

#define ZN_STATUS_OK          0    // The operation succeeded.
#define ZN_STATUS_WOULD_BLOCK (-1) // No progress is possible now; try again later.
#define ZN_STATUS_INVALID     (-2) // An argument, tag or state is not valid.
#define ZN_STATUS_STALE       (-3) // The identity no longer names a live resource.
#define ZN_STATUS_BUSY        (-4) // Another operation holds the resource.
#define ZN_STATUS_NO_SPACE    (-5) // A bounded queue, table or buffer is full.
#define ZN_STATUS_CLOSED      (-6) // The resource or its connection is closed.
#define ZN_STATUS_IO          (-7) // The driver or transport failed.
#define ZN_STATUS_CANCELLED   (-8) // The operation was cancelled before it finished.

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

// The field sizes add up to 40 bytes, so there is no implicit padding.
ZN_ABI_ASSERT(sizeof(zn_action_t) == 40, "zn_action_t size");
ZN_ABI_ASSERT(ZN_ABI_ALIGNOF(zn_action_t) == 4, "zn_action_t alignment");
ZN_ABI_ASSERT(offsetof(zn_action_t, identity) == 0, "zn_action_t.identity");
ZN_ABI_ASSERT(offsetof(zn_action_t, operation) == 20, "zn_action_t.operation");
ZN_ABI_ASSERT(offsetof(zn_action_t, offset) == 24, "zn_action_t.offset");
ZN_ABI_ASSERT(offsetof(zn_action_t, length) == 28, "zn_action_t.length");
ZN_ABI_ASSERT(offsetof(zn_action_t, value) == 32, "zn_action_t.value");
ZN_ABI_ASSERT(offsetof(zn_action_t, kind) == 36, "zn_action_t.kind");
ZN_ABI_ASSERT(offsetof(zn_action_t, reserved) == 37, "zn_action_t.reserved");

#undef ZN_ABI_ALIGNOF
#undef ZN_ABI_ASSERT

#endif // ZENIBA_NET_ABI_H

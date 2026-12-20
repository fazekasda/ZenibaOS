// SPDX-License-Identifier: Apache-2.0
//
// The MicroPython side of S01 IPC: the `zeniba_ipc` module, the value codec
// and the delivery of IPC operation events. See zeniba_ipc.h and
// docs/ipc.md. Include after py/obj.h.

#ifndef ZENIBA_IPC_PY_H
#define ZENIBA_IPC_PY_H

#include <stdbool.h>
#include <stdint.h>

// Port functions.
// The instance whose callback runs on the calling thread. Raises
// RuntimeError when none is bound.
void zi_port_bound(uint8_t *slot, uint32_t *generation);
// The slot's ZO_PER_SLOT operation callback roots.
mp_obj_t *zi_port_roots(uint8_t slot);
// True while the calling thread runs on core 0 (the foreground dispatcher).
bool zi_port_core0(void);
// zi_port_now_us() is declared in zeniba_ipc.h.

// Encodes `value` into `buf` (ZI_MSG_MAX bytes) and returns its length.
// Raises TypeError for an unsupported type or a non-str dict key,
// ValueError for a cycle, excess nesting or more than ZI_MSG_MAX bytes, and
// OverflowError for an int outside the signed 64-bit range.
uint32_t zi_encode(mp_obj_t value, uint8_t *buf);
// Builds new objects from an encoded value.
mp_obj_t zi_decode(const uint8_t *buf, uint32_t len);

// Runs the guest side of an operation event of kind ZO_KIND_IPC_SERVICE or
// ZO_KIND_IPC_REQUEST that zo_deliver() accepted, with the slot's instance
// bound to the calling thread. Returns the callback's result, or None when
// nothing was waiting. May raise.
mp_obj_t zi_deliver(uint8_t kind, uint8_t slot, uint32_t generation, uint32_t handle, mp_obj_t callback,
    mp_obj_t ctx);

#endif // ZENIBA_IPC_PY_H

// SPDX-License-Identifier: Apache-2.0
//
// Readiness watches for native network resources (task N12).
//
// An owner is one process instance: a slot and its generation. It may hold
// one watch, which is an ordinary operation handle of kind ZO_KIND_NATIVE.
// zno_reserve_watch() opens that handle itself, so its kind is known without
// asking zeniba_ops: zno_watch() accepts only the handle reserved for that
// owner and refuses a timer, an IPC request or service handle, or a handle
// from _zeniba.listen(), as INVALID. The binding roots the callback in the
// operation callback slot of the handle, as zr_open_operation() does, and
// then calls zno_watch(). No new root and no new event kind.
//
// Caller duties:
//  - Close order: zno_unwatch() first, then zo_close() and clear the root.
//    A handle closed first is released at its next signal, as a stale one.
//  - The take is the acknowledgement. If the guest callback raises before it
//    takes, no further signal comes until something takes: the binding must
//    take, or the next events() call does.
//  - A notification can arrive with nothing to take, when a poll took the
//    bits after the signal was raised. Callers must accept an empty batch.
//  - N14: if building the handle int or rooting the callback raises after
//    zno_reserve_watch(), call zno_unwatch() and zo_close() before the
//    exception propagates. If it does not, the next reservation for the
//    owner finds the dead handle and reclaims the record.
//  - Reset: call zno_reset() whenever zo_reset() runs (VM init) and after
//    zo_shutdown(), with no guest code running. Watches cancelled through
//    the hook, or whose handle died, never block a new reservation, and
//    pending bits of tracked resources survive a reclaimed watch.
//
// Core 0 reports readiness per resource with zno_ready(). The bits stay set
// until the owner takes them with zno_take(), with or without a watch. The
// first report after an acknowledgement signals the watch once through
// zo_signal(); later reports merge into the same signal until the owner takes
// them. zno_take() is the acknowledgement: if bits remain afterwards, because
// the batch was full or a report arrived during dispatch, it signals again.
// So no arrival between the delivered event and the take is lost.
//
// A full supervisor event queue needs nothing here: the runtime unposts the
// operation (zo_unpost) and posts it again later, and the bits stay set.
// A zo_signal() that finds the handle stale releases the watch.
//
// Identity. A resource is tracked by its full zn_identity_t. zno_ready() and
// zno_untrack() for any other identity at the index return STALE and change
// nothing. Resource events carry the identity, never payload bytes.
//
// Cancellation. zo_set_cancel_hook() holds one hook. zno_hook_add()
// multiplexes up to ZNO_HOOKS users behind it; zno_install() registers the
// multiplexer. The watch hook, zno_cancelled(), filters on the handle and
// only marks the watch cancelled: it calls nothing in zeniba_ops and takes
// only this module's lock. Cancelling an unrelated timer, IPC or native
// operation leaves every watch alone.
//
// Locking. This module's lock guards the watch and resource records. It is
// never held while zeniba_ops is called, and zeniba_ops never holds its own
// lock while it calls the cancel hooks, so the two locks never nest.

#ifndef ZENIBA_NET_OPS_H
#define ZENIBA_NET_OPS_H

#include <stdbool.h>
#include <stdint.h>

#include "net_abi.h"
#include "zeniba_ops.h"

// Resource indices tracked; equal to ZN_QUEUE_INDICES in firmware/net.
#define ZNO_RESOURCES 32u
// Cancel hook users the multiplexer holds.
#define ZNO_HOOKS 4u

// Port functions: a short lock shared by both cores. The host tests supply
// a mutex.
uint32_t zno_port_lock(void);
void zno_port_unlock(uint32_t state);

typedef struct {
    zn_identity_t identity;
    uint32_t bits; // readiness bits, the caller's own meaning; nonzero
} zno_event_t;

typedef struct {
    uint32_t signals;          // zo_signal() calls made
    uint32_t coalesced;        // reports merged into a pending signal
    uint32_t stale_released;   // watches released because zo_signal() was STALE
    uint32_t cancelled;        // watches marked cancelled by the hook
    uint32_t stale_reports;    // zno_ready() for an identity not tracked
    uint32_t reclaimed;        // dead watch records cleared by a new reservation
} zno_stats_t;

// Forgets every watch and resource and clears the counters. The hooks stay.
void zno_reset(void);

// Tracks a resource for its owner (identity.slot, identity.generation).
// OK, also when the same identity is tracked. BUSY if another identity holds
// the index, INVALID for a bad identity.
zn_status_t zno_track(const zn_identity_t *id);
// Stops tracking and drops its pending bits. STALE for any other identity.
zn_status_t zno_untrack(const zn_identity_t *id);

// Opens a ZO_KIND_NATIVE operation for the owner and reserves it as the
// owner's watch. BUSY if the owner has a live or reserved watch whose handle
// is still live; a record whose handle died is reclaimed. NO_SPACE if
// the operation table is full, CLOSED while it is closed. A watch of an
// older generation, or one cancelled or released, is replaced. Nothing is
// signalled until zno_watch(). To give up a reservation call zno_unwatch()
// and zo_close().
zn_status_t zno_reserve_watch(uint8_t slot, uint32_t generation, uint32_t *handle);
// Makes the reserved handle the owner's live watch, once its callback is
// rooted. INVALID for any handle that zno_reserve_watch() did not reserve
// for this owner or that is no longer live; that changes nothing and
// signals nothing, even with bits pending. BUSY if it is already live. If
// bits are pending the watch is signalled at once.
zn_status_t zno_watch(uint8_t slot, uint32_t generation, uint32_t handle);
// The owner drops its watch, live or reserved. STALE if `handle` is not its
// watch. Call it before closing the handle (zo_close).
zn_status_t zno_unwatch(uint8_t slot, uint32_t generation, uint32_t handle);

// Core 0: sets readiness bits of a tracked resource and signals the owner's
// watch if no signal is pending. STALE for an identity not tracked, INVALID
// for zero bits.
zn_status_t zno_ready(const zn_identity_t *id, uint32_t bits);

// The owner takes up to `max` events, lowest index first, and clears them.
// This acknowledges the watch's signal; if bits remain the watch is signalled
// again. Returns the number of events written.
uint32_t zno_take(uint8_t slot, uint32_t generation, zno_event_t *out, uint32_t max);

// Cancel hook multiplexer. add: false when full or fn is NULL.
bool zno_hook_add(zo_cancel_fn fn, void *ctx);
// Registers the multiplexer with zo_set_cancel_hook() and adds the watch
// hook. Call once at boot before any instance runs.
void zno_install(void);
// The watch hook: marks the live or reserved watch with this handle
// cancelled.
void zno_cancelled(uint32_t handle, uint8_t kind, void *ctx);

// Whether the owner has a live watch, and which.
bool zno_watching(uint8_t slot, uint32_t generation, uint32_t *handle);
// No resource tracked and no watch record in any state. N13 checks it after
// a reset.
bool zno_empty(void);
zno_stats_t zno_stats(void);

#endif // ZENIBA_NET_OPS_H

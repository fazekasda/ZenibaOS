// SPDX-License-Identifier: Apache-2.0
//
// Per-instance outstanding operations (task P05): timers now, native service
// completions such as P07's transfers later. Each slot has a small fixed
// table. An operation belongs to one instance generation, and its handle
// carries a sequence number that changes whenever the entry is freed, so a
// completion that arrives after a cancel or after the slot was reused finds
// a stale handle and is dropped instead of reaching the replacement.
//
// Completions reach Python as supervisor events of kind
// ZENIBA_EVENT_OPERATION with the handle as the argument. Core 0 posts them
// through zeniba_sv_post_event(), which checks the instance generation, and
// the slot's dispatcher calls zo_deliver() before it runs any guest code.
//
// The table does not depend on MicroPython. zeniba_runtime.c supplies the
// lock on the badge and tests/host_ops.c on the host.

#ifndef ZENIBA_OPS_H
#define ZENIBA_OPS_H

#include <stdbool.h>
#include <stdint.h>

#define ZO_SLOTS 2
#define ZO_PER_SLOT 8

#define ZO_KIND_TIMER 1
// Completed by a native service through zo_signal().
#define ZO_KIND_NATIVE 2
// Completed through zo_signal() like a native operation, but delivered by the
// IPC binding (zeniba_ipc.h): a client's outstanding request and a server's
// registration.
#define ZO_KIND_IPC_REQUEST 3
#define ZO_KIND_IPC_SERVICE 4
// Kinds that zo_signal() completes: every kind except the timer.
#define ZO_KIND_SIGNALLED(kind) ((kind) >= ZO_KIND_NATIVE && (kind) <= ZO_KIND_IPC_SERVICE)

#define ZO_OK 0
#define ZO_FULL (-1)
#define ZO_STALE (-2)
#define ZO_ARGUMENT (-3)
// The table is closed: the VM is tearing down or not yet initialised.
#define ZO_CLOSED (-4)

// Handle layout: bits 31-8 sequence (never 0), bits 7-4 slot, bits 3-0 index.
#define ZO_HANDLE_SLOT(h) (((uint32_t)(h) >> 4) & 0xfu)
#define ZO_HANDLE_INDEX(h) ((uint32_t)(h) & 0xfu)

typedef struct {
    uint32_t opened;
    uint32_t closed;        // closed by the instance or delivered as one-shot
    uint32_t cancelled;     // cancelled by a stop
    uint32_t posted;
    uint32_t delivered;
    uint32_t stale;         // deliveries dropped: handle no longer live
    uint32_t signals_stale; // native completions dropped: handle no longer live
    uint32_t full;
    uint32_t coalesced;     // periodic ticks merged because delivery lagged
} zo_stats_t;

// Called for each live operation a stop cancels, with the lock released, so
// a native service can abort its work. The handle is already stale.
typedef void (*zo_cancel_fn)(uint32_t handle, uint8_t kind, void *ctx);

// Port functions. The lock guards the whole table and is never held while
// guest code or a cancel hook runs.
uint32_t zo_port_lock(void);
void zo_port_unlock(uint32_t state);

// The table starts closed: zo_open() refuses with ZO_CLOSED until zo_reset().
//
// Cancels every live operation of both slots through the registered hook,
// clears the counters and opens the table. The runtime's init() calls it.
void zo_reset(void);
// Cancels every live operation of both slots through the registered hook and
// closes the table until the next zo_reset(). Every handle goes stale before
// the lock is released, so a zo_signal() racing it, or arriving any time
// before the next zo_reset(), is dropped and counted, and a hook or late
// caller cannot open a new operation. Each live handle reaches the hook
// exactly once: a second call finds nothing live. The runtime calls it when
// the VM ends, before it clears the operation callbacks.
uint32_t zo_shutdown(void);
// Whether zo_open() currently accepts operations.
bool zo_accepting(void);
// Opens an operation for the instance. Writes its handle. ZO_CLOSED while
// the table is closed.
int zo_open(uint8_t slot, uint32_t generation, uint8_t kind, uint32_t *handle);
// Arms a timer `delay_us` from `now_us`, repeating every `period_us` if it is
// nonzero. Rearming replaces the previous schedule.
int zo_arm(uint32_t handle, uint32_t generation, uint32_t now_us, uint32_t delay_us, uint32_t period_us);
// The instance closes its own operation. A pending completion is dropped.
int zo_close(uint32_t handle, uint8_t slot, uint32_t generation);
// Cancels every operation of the slot. Returns how many were live.
uint32_t zo_cancel_slot(uint8_t slot, zo_cancel_fn fn, void *ctx);
// The native service hook (P07 and later). Register it once at boot, before
// any instance runs; zo_reset() keeps it. It runs with no table lock held and
// no guest code running, once for each live handle that ends without the
// instance closing it:
//  - a Stop, through zo_stop_slot(), on the stopping slot's dispatcher
//    thread, which may be either core;
//  - the end of the VM (soft reset), through zo_shutdown(), on core 0 after
//    core 1 has stopped and before the old heap is swept;
//  - init(), through zo_reset(), for anything still live.
// The hook must not allocate on the MicroPython heap or block. It marks the
// native work aborted and lets the service release it from its own context.
// The handle is already stale; zo_open() from the hook gets ZO_CLOSED during
// zo_shutdown().
void zo_set_cancel_hook(zo_cancel_fn fn, void *ctx);
// zo_cancel_slot() with the registered hook. The runtime's Stop uses it.
uint32_t zo_stop_slot(uint8_t slot);
// A native service reports a completion. ZO_STALE if the handle is no longer
// live, in which case the service only releases its own resources.
int zo_signal(uint32_t handle);
// Core 0: finds a ready operation of `slot` that has no event in flight and
// marks it posted. Returns false when none is ready.
bool zo_next_ready(uint8_t slot, uint32_t now_us, uint32_t *generation, uint32_t *handle);
// The post failed. A still-live operation becomes ready again.
void zo_unpost(uint32_t handle);
// The slot's dispatcher received the completion event. ZO_OK and the
// operation kind if the guest callback should run, ZO_STALE otherwise. A
// one-shot timer is freed, a periodic timer rearmed, and a native
// completion cleared.
int zo_deliver(uint32_t handle, uint8_t slot, uint32_t generation, uint32_t now_us, uint8_t *kind);
bool zo_live(uint32_t handle, uint8_t slot, uint32_t generation);
uint32_t zo_count(uint8_t slot);
zo_stats_t zo_stats(void);

#endif // ZENIBA_OPS_H

// SPDX-License-Identifier: Apache-2.0
//
// Stop and soft reset of native network resources (task N13).
//
// This module keeps, per resource index, the identity the native service
// holds there and whether it is open or closing. It gives the runtime two
// points to end them:
//
//  - znl_stop_slot(): the Stop of an instance, from teardown() on the
//    slot's dispatcher, either core. Every resource of the slot is
//    cancelled, whether or not its owner has a watch. Each one goes to the
//    service's cancel hook, which must not block, and stays CLOSING until
//    core 0 confirms with znl_released(). The index is not reused before
//    that (the N09 rule: Handles::release frees the index at once, so the
//    storage is only handed back after core 0 is done with it).
//  - znl_reset(): the end of the VM, on core 0, with core 1 stopped and no
//    guest code running, before gc_sweep_all(). No service poll follows, so
//    every open or closing resource goes to the service's reap hook, which
//    must release it before returning. Then the watch table is reset
//    (zno_reset, the pairing N12 asks for) and the VM epoch advances, so no
//    identity of the old VM is accepted again. When it returns nothing of
//    the old VM is held: znl_clean() is true.
//
// The runtime calls them from experiment/netnative/patches; the V1 runtime
// is unchanged. Those call sites follow the existing ones:
//
//   teardown()                  zi_stop_slot, zo_stop_slot, znl_stop_slot
//   zeniba_soft_reset_begin()   zo_shutdown, znl_reset
//   vm_roots_clear()            zo_shutdown, znl_reset (finds nothing)
//   zeniba_init()               zo_reset, znl_reset
//   dispatch() Launch           teardown if anything is held, znl_begin
//
// Cancel hooks. zo_stop_slot() and zo_shutdown() run the operation cancel
// hook, which N12 multiplexes (zno_install, zno_hook_add). That reaches the
// owner's watch handle only. Resources have no operation handle of their
// own, so a resource without a watch would never be cancelled through it.
// This module reaches every resource by its index instead, and registers
// no operation cancel hook of its own.
//
// Generation and epoch. znl_begin() records the live generation of a slot
// at Launch; znl_stop_slot() clears it. znl_open() refuses an identity of
// another generation or of another VM epoch as STALE, so a late call from
// a stopped instance or an earlier VM opens nothing. znl_close() and
// znl_released() compare the full identity and change nothing for another.
//
// Locking. The table is guarded by zno_port_lock(), the short lock of
// zeniba_net_ops. It is never held while a service hook, zeniba_net_ops or
// zeniba_ops is called.
//
// Service duties (the N14 binding supplies the hooks with znl_bind()):
//  - cancel(identity): mark the resource aborted and let core 0 release
//    it, for example with zn_queue_close() of N11. No allocation on the
//    MicroPython heap, no blocking, no guest code. Either core.
//  - reap(identity): core 0 at the end of the VM. Release everything of the
//    resource now, including storage on the MicroPython heap and anything
//    core 0 would otherwise release at its next poll. There is no next poll.
//  - core 0 calls znl_released(identity) once it holds nothing of a
//    resource that znl_close() or znl_stop_slot() cancelled.

#ifndef ZENIBA_NET_LIFE_H
#define ZENIBA_NET_LIFE_H

#include <stdbool.h>
#include <stdint.h>

#include "net_abi.h"
#include "zeniba_net_ops.h"

#define ZNL_RESOURCES ZNO_RESOURCES

typedef struct {
    void (*cancel)(void *ctx, const zn_identity_t *id);
    void (*reap)(void *ctx, const zn_identity_t *id);
    void *ctx;
} znl_ops_t;

typedef struct {
    uint32_t opened;
    uint32_t closed;       // znl_close() of an open resource
    uint32_t stop_cancels; // resources cancelled by znl_stop_slot()
    uint32_t released;     // znl_released() that ended a closing resource
    uint32_t reaped;       // resources znl_reset() handed to reap
    uint32_t resets;
    uint32_t stale;        // calls refused as STALE
} znl_stats_t;

// Installs the service hooks. NULL hooks are allowed: then a cancel or reap
// only changes the table. Keeps the table.
void znl_bind(const znl_ops_t *ops);

// The VM epoch identities must carry. Never zero.
uint32_t znl_epoch(void);

// Launch: the slot's instance is now `generation`. INVALID for a bad slot
// or generation 0.
zn_status_t znl_begin(uint8_t slot, uint32_t generation);

// Registers a resource the service created and tracks it for readiness
// (zno_track). OK; INVALID for a bad identity; STALE if its epoch or
// generation is not the live one; BUSY if the index is open or closing for
// any other identity, or still closing for this one. On any of these the
// service still owns the resource and releases it itself. CANCELLED if a
// stop or reset ran during the call: cancel or reap already has it.
zn_status_t znl_open(const zn_identity_t *id);

// The owner closes one resource: its pending readiness is dropped, it
// becomes CLOSING and goes to cancel. OK; STALE for any identity that is
// not open at its index.
zn_status_t znl_close(const zn_identity_t *id);

// Core 0: the service holds nothing of a closing resource any more; the
// index is free. OK; STALE for any identity that is not closing there.
zn_status_t znl_released(const zn_identity_t *id);

// Stop of the slot's instance: every open resource of the slot is cancelled
// and becomes CLOSING. Resources already closing stay so. The slot's live
// generation is cleared. Returns the number cancelled now.
uint32_t znl_stop_slot(uint8_t slot);

// End of the VM, core 0, no guest code, before the heap sweep. Every open or
// closing resource goes to reap, then the table and the watches are cleared
// and the epoch advances. Returns the number reaped.
uint32_t znl_reset(void);

// Resources of the slot that are open or closing. ZO_SLOTS counts all.
uint32_t znl_held(uint8_t slot);

// Nothing open or closing here, and zno_empty(): no tracked resource and no
// watch record of any owner.
bool znl_clean(void);

znl_stats_t znl_stats(void);

#endif // ZENIBA_NET_LIFE_H

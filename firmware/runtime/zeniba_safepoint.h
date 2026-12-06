// SPDX-License-Identifier: Apache-2.0
//
// Decisions of the stop-the-world collector that do not depend on MicroPython
// or the Pico SDK. zeniba_runtime.c applies them to the live VM, and
// tests/host_safepoint.c runs them on synthetic heaps and core states.
// docs/threaded-vm.md#garbage-collection explains the protocol.

#ifndef ZENIBA_SAFEPOINT_H
#define ZENIBA_SAFEPOINT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// Life cycle of core 1, as the collector sees it. Only core 0 moves core 1
// out of OFF (launch). Core 1 moves itself to RUNNING once its park interrupt
// is enabled and back to OFF only while it holds the GC mutex, after its
// thread has returned. A collector, which holds the GC mutex for the whole
// collection, therefore never sees core 1 leave RUNNING.
//
// OFF alone does not make core 1 reusable: core 1 releases the GC mutex after
// it publishes OFF. Its last shared store clears the port's core1_entry.
// From then on it runs only a RAM loop with interrupts masked that holds no
// lock and touches nothing but the SIO FIFO. Core 0 resets core 1 or starts a
// new thread there only when zs_core1_reusable() holds.
#define ZS_CORE1_OFF 0u
#define ZS_CORE1_STARTING 1u
#define ZS_CORE1_RUNNING 2u

// Whether core 0 may reset core 1 and launch a new thread on it. `entry_set`
// is the port's `core1_entry != NULL`.
static inline bool zs_core1_reusable(bool entry_set, uint32_t core1_state) {
    return !entry_set && core1_state == ZS_CORE1_OFF;
}

// Whether a new core 1 thread may start, by the life cycle of the VM on core
// 0. Zero-initialised storage reads BOOT, so launches stay closed from reset
// until the first VM is initialised.
//
//   BOOT      cold boot, before the first mp_init() returns
//   LIVE      a VM runs; the only phase that accepts a launch
//   TEARDOWN  from the first statement of a soft reset until the next VM's
//             mp_init() returns. Old-VM Python still runs in this phase:
//             dupterm writes during the banner, callbacks that
//             mp_usbd_deinit() dispatches while it waits, and finalisers
//             in gc_sweep_all().
//
// Only zs_vm_event(ZS_VM_READY) opens, and only with core 1 reusable.
#define ZS_VM_BOOT 0u
#define ZS_VM_LIVE 1u
#define ZS_VM_TEARDOWN 2u

// Events, in the order the pinned ports/rp2/main.c raises them.
#define ZS_VM_RESET_BEGIN 0u  // zeniba_soft_reset_begin(), before the banner
#define ZS_VM_THREAD_DEINIT 1u // mp_thread_deinit() has reset core 1
#define ZS_VM_READY 2u        // zeniba_vm_ready(), right after mp_init()

static inline uint32_t zs_vm_event(uint32_t phase, uint32_t event, bool core1_reusable) {
    switch (event) {
        case ZS_VM_RESET_BEGIN:
        case ZS_VM_THREAD_DEINIT:
            return ZS_VM_TEARDOWN;
        case ZS_VM_READY:
            // A core 1 that is not reusable here would mean a thread started
            // during the teardown. Stay closed rather than reuse it.
            return core1_reusable ? ZS_VM_LIVE : phase;
        default:
            return phase;
    }
}

// Whether `caller` (0 or 1) may start a core 1 thread now. Core 1 threads
// never may: core 1 is the core being replaced.
static inline bool zs_launch_allowed(uint32_t phase, unsigned caller) {
    return phase == ZS_VM_LIVE && caller == 0;
}

// Core 1's departure after its thread function returns, in the order
// zeniba_core1_entry() performs it. tests/host_safepoint.c checks each step
// against core 0's collections, resets and flash lockouts, and the experiment
// audit checks the order of the stores in the linked code.
enum {
    ZS_DEPART_RUNNING,      // the thread function runs
    ZS_DEPART_RETURNED,     // it has returned; flash code, interrupts on
    ZS_DEPART_GC_LOCKED,    // holds the GC mutex, parking while it waits
    ZS_DEPART_UNPARKABLE,   // park interrupt off, thread state cleared
    ZS_DEPART_OFF,          // core1_state = OFF
    ZS_DEPART_MASKED,       // interrupts masked; RAM code only from here
    ZS_DEPART_GC_RELEASED,  // GC mutex released
    ZS_DEPART_ENTRY_CLEAR,  // core1_entry = NULL, the last shared store
    ZS_DEPART_IDLE,         // RAM loop echoing FIFO lockout requests
    ZS_DEPART_STEPS
};

// What a collection does about the other core.
#define ZS_COLLECT_ALONE 0u   // the other core runs no thread
#define ZS_COLLECT_PARK 1u    // park the other core first
#define ZS_COLLECT_REFUSE 2u  // the other core cannot be parked: collect nothing

// `collector` is the collecting core (0 or 1). Core 0 is always running and
// can be parked whenever core 1 runs a thread, because the launch enables its
// park interrupt before core 1 starts. A collection never relies on scanning
// the stack of a core that keeps running.
static inline unsigned zs_collect_plan(unsigned collector, uint32_t core1_state) {
    if (collector == 1) {
        return ZS_COLLECT_PARK;
    }
    switch (core1_state) {
        case ZS_CORE1_OFF:
            return ZS_COLLECT_ALONE;
        case ZS_CORE1_RUNNING:
            return ZS_COLLECT_PARK;
        default:
            return ZS_COLLECT_REFUSE;
    }
}

// The pinned MicroPython allocation table: two bits per block, four blocks a
// byte. The finaliser table: one bit per block, eight blocks a byte. The
// experiment derivation checks these against py/gc.c so a vendor change fails
// the build.
#define ZS_AT_FREE 0u
#define ZS_AT_HEAD 1u
#define ZS_AT_TAIL 2u
#define ZS_AT_MARK 3u

static inline unsigned zs_atb_kind(const volatile uint8_t *atb, size_t block) {
    return (atb[block / 4] >> (2 * (block & 3))) & 3u;
}

static inline bool zs_ftb_get(const volatile uint8_t *ftb, size_t block) {
    return (ftb[block / 8] >> (block & 7)) & 1u;
}

static inline void zs_ftb_clear(volatile uint8_t *ftb, size_t block) {
    ftb[block / 8] &= (uint8_t)~(1u << (block & 7));
}

typedef struct {
    const volatile uint8_t *atb;
    const volatile uint8_t *ftb;
    // The no-scan table, laid out like the finaliser table, or NULL.
    const volatile uint8_t *ntb;
    // Highest block ever allocated, inclusive, as in mp_state_mem_area_t.
    // Every head and tail lies at or below it.
    size_t last_used_block;
} zs_heap_t;

// Finishes a mark whose stack overflowed, as py/gc.c's static
// gc_deal_with_stack_overflow() does at the start of gc_collect_end(). While
// `*overflow` is set, it clears the flag and rescans the children of every
// marked head that is not no-scan. `rescan` passes the head and its length
// in blocks to gc_collect_root(), which may overflow again and set the flag.
// Each round that overflows marks at least one more block, so the loop ends.
// Returns the number of rounds.
static inline uint32_t zs_finish_mark(const zs_heap_t *heap, volatile int *overflow,
    void (*rescan)(void *ctx, size_t block, size_t n_blocks), void *ctx) {
    uint32_t rounds = 0;
    while (*overflow) {
        *overflow = 0;
        rounds++;
        for (size_t block = 0; block <= heap->last_used_block; ++block) {
            if (zs_atb_kind(heap->atb, block) != ZS_AT_MARK) {
                continue;
            }
            if (heap->ntb != NULL && zs_ftb_get(heap->ntb, block)) {
                continue;
            }
            size_t n = 1;
            while (block + n <= heap->last_used_block && zs_atb_kind(heap->atb, block + n) == ZS_AT_TAIL) {
                ++n;
            }
            rescan(ctx, block, n);
        }
    }
    return rounds;
}

typedef struct {
    // Unreachable objects with a finaliser, queued to run it after the
    // collection.
    uint32_t queued;
    // Unreachable objects with a finaliser kept for a later collection
    // because the queue was full or the mark stack had overflowed.
    uint32_t retained;
} zs_harvest_t;

// Runs between the mark phase and the sweep while the world is stopped.
// Every block whose finaliser bit is set and that the mark left unmarked is
// unreachable. Each one is offered to the queue (`offer` returns false when
// full) and then marked with `mark`, which marks it and everything it
// references. Afterwards no unmarked block has its finaliser bit set, so the
// sweep runs no finaliser and frees nothing a queued object needs. The
// objects stay alive until their finaliser has run outside the collection.
//
// The root mark must be complete, so call zs_finish_mark() first and pass
// its flag as `overflowed`. If the flag were still set, an unmarked block
// would not be known to be garbage, and every candidate would only be
// marked. Marking the candidates may overflow the stack again.
// gc_collect_end() finishes that mark before the sweep, so everything a
// queued object references survives.
static inline zs_harvest_t zs_harvest(const zs_heap_t *heap, bool overflowed,
    bool (*offer)(void *ctx, size_t block), void (*mark)(void *ctx, size_t block), void *ctx) {
    zs_harvest_t r = {0, 0};
    size_t last_byte = heap->last_used_block / 8;
    for (size_t i = 0; i <= last_byte; ++i) {
        uint8_t bits = heap->ftb[i];
        for (size_t block = i * 8; bits != 0; bits >>= 1, ++block) {
            // Marking an earlier candidate may have marked this one, so read
            // the allocation table now, not before the loop.
            if ((bits & 1u) == 0 || zs_atb_kind(heap->atb, block) != ZS_AT_HEAD) {
                continue;
            }
            if (!overflowed && offer(ctx, block)) {
                r.queued++;
            } else {
                r.retained++;
            }
            mark(ctx, block);
        }
    }
    return r;
}

// The queue of objects whose finaliser waits to run, oldest first. The
// collector appends, core 0 takes from the front, and an explicit free or
// resize removes an entry. The caller holds the GC mutex for each call.
//
// An entry is an address in one heap's lifetime. A soft reset's
// gc_sweep_all() finalises and frees every queued object, and the next VM
// reuses the same addresses. The queue's static scheduler node may still be
// on the scheduler list at that point: mp_init() keeps static nodes queued
// across a soft reset and marks them pending. So the queue is cleared after
// the sweep and before the next VM can run its scheduler (zeniba_vm_ready()),
// and a node that fires then finds only entries of the new heap.
static inline bool zs_finq_push(void **q, volatile uint32_t *count, uint32_t capacity, void *ptr) {
    if (*count >= capacity) {
        return false;
    }
    q[*count] = ptr;
    *count = *count + 1;
    return true;
}

// Removes `ptr`. Returns whether it was queued.
static inline bool zs_finq_forget(void **q, volatile uint32_t *count, const void *ptr) {
    uint32_t n = *count;
    for (uint32_t i = 0; i < n; ++i) {
        if (q[i] == ptr) {
            for (uint32_t j = i; j + 1 < n; ++j) {
                q[j] = q[j + 1];
            }
            q[n - 1] = NULL;
            *count = n - 1;
            return true;
        }
    }
    return false;
}

// Takes the oldest entry, or NULL.
static inline void *zs_finq_take(void **q, volatile uint32_t *count) {
    uint32_t n = *count;
    if (n == 0) {
        return NULL;
    }
    void *ptr = q[0];
    for (uint32_t j = 0; j + 1 < n; ++j) {
        q[j] = q[j + 1];
    }
    q[n - 1] = NULL;
    *count = n - 1;
    return ptr;
}

static inline void zs_finq_clear(void **q, volatile uint32_t *count, uint32_t capacity) {
    for (uint32_t i = 0; i < capacity; ++i) {
        q[i] = NULL;
    }
    *count = 0;
}

// Whether a taken entry is still an allocated head with its finaliser bit.
// It is not when the object was freed, or freed and reallocated without a
// finaliser, after the collector queued it. Sets `*block` when it is.
static inline bool zs_fin_runnable(const zs_heap_t *heap, const uint8_t *pool_start, const uint8_t *pool_end,
    size_t bytes_per_block, const void *ptr, size_t *block) {
    const uint8_t *p = (const uint8_t *)ptr;
    if (p < pool_start || p >= pool_end) {
        return false;
    }
    size_t b = (size_t)(p - pool_start) / bytes_per_block;
    if (zs_atb_kind(heap->atb, b) != ZS_AT_HEAD || !zs_ftb_get(heap->ftb, b)) {
        return false;
    }
    *block = b;
    return true;
}

#endif // ZENIBA_SAFEPOINT_H

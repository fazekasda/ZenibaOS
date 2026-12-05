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
#define ZS_CORE1_OFF 0u
#define ZS_CORE1_STARTING 1u
#define ZS_CORE1_RUNNING 2u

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
    // Highest block ever allocated, inclusive, as in mp_state_mem_area_t.
    size_t last_used_block;
} zs_heap_t;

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
// If the mark stack overflowed, MicroPython has not yet marked everything
// reachable, so an unmarked block is not known to be garbage. Then every
// candidate is only marked, and a later collection queues the ones that are
// still unreachable.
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

#endif // ZENIBA_SAFEPOINT_H

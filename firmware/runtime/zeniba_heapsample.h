// SPDX-License-Identifier: Apache-2.0
//
// When the runtime samples the GC heap, without MicroPython or the Pico SDK.
// zeniba_runtime.c applies it with gc_info() as the walk, and
// tests/host_heapsample.c runs it on a fake clock and counts the walks.
//
// gc_info() walks the allocation table of the whole heap under the GC lock.
// On the badge's 8 MB PSRAM heap one walk takes about 45 ms, so the runtime
// walks at most once every ZH_SAMPLE_US: at init() and then from run(). A
// stats() call reads the last sample and never walks.

#ifndef ZENIBA_HEAPSAMPLE_H
#define ZENIBA_HEAPSAMPLE_H

#include <stdbool.h>
#include <stdint.h>

// Minimum time between the starts of two walks from run().
#define ZH_SAMPLE_US 2000000u

// Fills in the heap's total and used bytes. Each call is one walk.
typedef void (*zh_walk_fn)(void *ctx, uint32_t *total, uint32_t *used);

typedef struct {
    uint32_t total; // heap size at the last sample
    uint32_t used;  // bytes used at the last sample
    uint32_t peak;  // largest `used` of any sample since zh_reset()
    uint32_t start; // clock at the start of the last walk
} zh_heap_t;

static inline void zh_walk(zh_heap_t *h, uint32_t now, zh_walk_fn walk, void *ctx) {
    uint32_t total = 0, used = 0;
    walk(ctx, &total, &used);
    h->total = total;
    h->used = used;
    if (used > h->peak) {
        h->peak = used;
    }
    h->start = now;
}

// init(): forget the old peak and take a first sample, so that stats() has
// real figures before run() first walks.
static inline void zh_reset(zh_heap_t *h, uint32_t now, zh_walk_fn walk, void *ctx) {
    h->total = 0;
    h->used = 0;
    h->peak = 0;
    zh_walk(h, now, walk, ctx);
}

// One step of run(). Walks when ZH_SAMPLE_US have passed since the start of
// the last walk, so a slow walk does not stretch the period. Returns whether
// it walked. `now` wraps like time_us_32().
static inline bool zh_poll(zh_heap_t *h, uint32_t now, zh_walk_fn walk, void *ctx) {
    if (now - h->start < ZH_SAMPLE_US) {
        return false;
    }
    zh_walk(h, now, walk, ctx);
    return true;
}

// stats(): the last sample. It takes no walk function, so it cannot walk.
static inline zh_heap_t zh_last(const zh_heap_t *h) {
    return *h;
}

#endif

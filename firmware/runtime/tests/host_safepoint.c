// SPDX-License-Identifier: Apache-2.0
//
// Host test of the collector decisions in zeniba_safepoint.h: which
// collections may run given core 1's state, and which unreachable objects
// with a finaliser the stopped collector queues, keeps or leaves.

#include <stdio.h>
#include <string.h>

#include "zeniba_safepoint.h"

static int failures;

#define CHECK(cond) do { \
        if (!(cond)) { \
            fprintf(stderr, "%s:%d: check failed: %s\n", __FILE__, __LINE__, #cond); \
            failures++; \
        } \
} while (0)

#define BLOCKS 32

typedef struct {
    uint8_t atb[BLOCKS / 4];
    uint8_t ftb[BLOCKS / 8];
    size_t queue[8];
    size_t queued;
    size_t capacity;
    size_t marks;
} heap_t;

static void set_kind(heap_t *h, size_t block, unsigned kind) {
    unsigned shift = 2 * (block & 3);
    h->atb[block / 4] = (uint8_t)((h->atb[block / 4] & ~(3u << shift)) | (kind << shift));
}

static void set_ftb(heap_t *h, size_t block) {
    h->ftb[block / 8] |= (uint8_t)(1u << (block & 7));
}

static bool offer(void *ctx, size_t block) {
    heap_t *h = ctx;
    if (h->queued == h->capacity) {
        return false;
    }
    h->queue[h->queued++] = block;
    return true;
}

// Marks the block and, as gc_collect_root() would, what it references:
// block 0 references block 4.
static void mark(void *ctx, size_t block) {
    heap_t *h = ctx;
    h->marks++;
    set_kind(h, block, ZS_AT_MARK);
    if (block == 0) {
        set_kind(h, 4, ZS_AT_MARK);
    }
}

static void build(heap_t *h, size_t capacity) {
    memset(h, 0, sizeof(*h));
    h->capacity = capacity;
    set_kind(h, 0, ZS_AT_HEAD);  // garbage with a finaliser, references 4
    set_kind(h, 1, ZS_AT_TAIL);
    set_ftb(h, 0);
    set_kind(h, 2, ZS_AT_MARK);  // reachable, has a finaliser
    set_ftb(h, 2);
    set_kind(h, 3, ZS_AT_HEAD);  // garbage without a finaliser
    set_kind(h, 4, ZS_AT_HEAD);  // garbage with a finaliser, reachable from 0
    set_ftb(h, 4);
    set_kind(h, 8, ZS_AT_HEAD);
    set_ftb(h, 8);
    set_kind(h, 9, ZS_AT_HEAD);
    set_ftb(h, 9);
    set_kind(h, 30, ZS_AT_HEAD);  // beyond the queue's capacity in the first case
    set_ftb(h, 30);
    set_ftb(h, 31);  // a stale bit on a free block
}

// After a harvest the sweep's finaliser pass must find nothing to run.
static bool no_finaliser_left(const heap_t *h) {
    for (size_t b = 0; b < BLOCKS; ++b) {
        if (zs_ftb_get(h->ftb, b) && zs_atb_kind(h->atb, b) == ZS_AT_HEAD) {
            return false;
        }
    }
    return true;
}

static void test_plan(void) {
    CHECK(zs_collect_plan(0, ZS_CORE1_OFF) == ZS_COLLECT_ALONE);
    CHECK(zs_collect_plan(0, ZS_CORE1_RUNNING) == ZS_COLLECT_PARK);
    // A core 1 thread that cannot be parked yet blocks collection rather
    // than letting the collector rely on a stack scan of a running core.
    CHECK(zs_collect_plan(0, ZS_CORE1_STARTING) == ZS_COLLECT_REFUSE);
    CHECK(zs_collect_plan(0, 7) == ZS_COLLECT_REFUSE);
    CHECK(zs_collect_plan(1, ZS_CORE1_RUNNING) == ZS_COLLECT_PARK);
}

static void test_harvest(void) {
    heap_t h;
    build(&h, 2);
    zs_heap_t view = {h.atb, h.ftb, 30};
    zs_harvest_t r = zs_harvest(&view, false, offer, mark, &h);
    // 0 and 8 are queued, 4 stays alive through 0, 9 and 30 wait for room.
    CHECK(r.queued == 2 && r.retained == 2);
    CHECK(h.queued == 2 && h.queue[0] == 0 && h.queue[1] == 8);
    CHECK(h.marks == 4);
    CHECK(zs_atb_kind(h.atb, 3) == ZS_AT_HEAD);  // plain garbage is swept
    CHECK(zs_atb_kind(h.atb, 31) == ZS_AT_FREE);
    CHECK(zs_ftb_get(h.ftb, 0) && zs_ftb_get(h.ftb, 8));  // bits stay until __del__ starts
    CHECK(no_finaliser_left(&h));

    build(&h, 8);
    view = (zs_heap_t){h.atb, h.ftb, 30};
    r = zs_harvest(&view, false, offer, mark, &h);
    CHECK(r.queued == 4 && r.retained == 0);
    CHECK(h.queue[0] == 0 && h.queue[1] == 8 && h.queue[2] == 9 && h.queue[3] == 30);
    CHECK(no_finaliser_left(&h));

    // An overflowed mark stack means unmarked is not yet garbage: keep all.
    build(&h, 8);
    view = (zs_heap_t){h.atb, h.ftb, 30};
    r = zs_harvest(&view, true, offer, mark, &h);
    CHECK(r.queued == 0 && r.retained == 4 && h.queued == 0);
    CHECK(no_finaliser_left(&h));

    // Only blocks up to the last used one are examined.
    build(&h, 8);
    view = (zs_heap_t){h.atb, h.ftb, 7};
    r = zs_harvest(&view, false, offer, mark, &h);
    CHECK(r.queued == 1 && h.queue[0] == 0);
    CHECK(zs_atb_kind(h.atb, 8) == ZS_AT_HEAD);

    // The finaliser bit helpers match py/gc.c's FTB_GET and FTB_CLEAR.
    uint8_t ftb[2] = {0x81, 0x02};
    CHECK(zs_ftb_get(ftb, 0) && zs_ftb_get(ftb, 7) && zs_ftb_get(ftb, 9) && !zs_ftb_get(ftb, 8));
    zs_ftb_clear(ftb, 7);
    CHECK(ftb[0] == 0x01 && ftb[1] == 0x02);
}

int main(void) {
    test_plan();
    test_harvest();
    if (failures) {
        fprintf(stderr, "host_safepoint: %d failures\n", failures);
        return 1;
    }
    printf("host_safepoint: ok\n");
    return 0;
}

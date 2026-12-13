// SPDX-License-Identifier: Apache-2.0
//
// Host test of the heap sampling rule in zeniba_heapsample.h (HF14). A fake
// clock drives the shell's loop: z.run(5) again and again, each run() step
// waiting 1 ms, and a z.stats() call every 100 ms. Every gc_info() walk
// advances the clock by 45 ms, as on the badge's 8 MB heap. Over T seconds
// the walks must stay within T / 2 s + 1 and stats() must not walk. The same
// loop with the previous rule (a walk 50 ms after the last one ended, and
// one at every stats() call) must fail that bound.

#include <stdio.h>
#include <string.h>

#include "zeniba_heapsample.h"

static int failures;

#define CHECK(cond) do { \
        if (!(cond)) { \
            fprintf(stderr, "%s:%d: check failed: %s\n", __FILE__, __LINE__, #cond); \
            failures++; \
        } \
} while (0)

#define WALK_US 45000u
#define STEP_US 1000u
#define TICK_US 5000u
#define STATS_EVERY_US 100000u
#define HEAP_TOTAL 8259072u

typedef struct {
    uint32_t now;
    uint32_t used;
    uint32_t walks;
} board_t;

static void fake_walk(void *ctx, uint32_t *total, uint32_t *used) {
    board_t *b = ctx;
    *total = HEAP_TOTAL;
    *used = b->used;
    b->walks++;
    b->now += WALK_US;
}

// How a runtime samples: at init(), at each run() step, at each stats().
typedef struct {
    const char *name;
    void (*init)(zh_heap_t *h, board_t *b);
    void (*step)(zh_heap_t *h, board_t *b);
    zh_heap_t (*stats)(zh_heap_t *h, board_t *b);
} rule_t;

// The rule as zeniba_runtime.c applies it.
static void now_init(zh_heap_t *h, board_t *b) {
    zh_reset(h, b->now, fake_walk, b);
}

static void now_step(zh_heap_t *h, board_t *b) {
    zh_poll(h, b->now, fake_walk, b);
}

static zh_heap_t now_stats(zh_heap_t *h, board_t *b) {
    (void)b;
    return zh_last(h);
}

// The rule before HF14: sample_heap() set heap_last_sample after the walk,
// run() walked 50 ms after that, and stats() walked at every call.
#define OLD_SAMPLE_US 50000u

static void old_walk(zh_heap_t *h, board_t *b) {
    uint32_t total, used;
    fake_walk(b, &total, &used);
    h->total = total;
    h->used = used;
    if (used > h->peak) {
        h->peak = used;
    }
    h->start = b->now;
}

static void old_init(zh_heap_t *h, board_t *b) {
    memset(h, 0, sizeof(*h));
    old_walk(h, b);
}

static void old_step(zh_heap_t *h, board_t *b) {
    if (b->now - h->start >= OLD_SAMPLE_US) {
        old_walk(h, b);
    }
}

static zh_heap_t old_stats(zh_heap_t *h, board_t *b) {
    old_walk(h, b);
    return *h;
}

static const rule_t current = {"current", now_init, now_step, now_stats};
static const rule_t previous = {"previous", old_init, old_step, old_stats};

typedef struct {
    uint32_t walks;       // all walks, init() included
    uint32_t stats_walks; // walks during stats() calls
    uint32_t stats_calls;
    bool figures_ok;      // every stats() reported a sample taken so far
} run_t;

// The shell's loop for `seconds` of fake time from clock `start`. The used
// bytes change at every step, so a sample shows which walk it came from.
static run_t shell(const rule_t *r, uint32_t start, uint32_t seconds) {
    board_t b = {.now = start, .used = 4096};
    zh_heap_t h;
    run_t out = {.figures_ok = true};
    r->init(&h, &b);
    uint32_t began = b.now;
    uint32_t next_stats = b.now + STATS_EVERY_US;
    uint32_t span = seconds * 1000000u;
    while (b.now - began < span) {
        // One z.run(TICK_MS): steps until 5 ms have passed.
        uint32_t run_began = b.now;
        while (b.now - run_began < TICK_US) {
            r->step(&h, &b);
            b.now += STEP_US;
            b.used = 4096 + (b.now / STEP_US) % 1000u * 64u;
        }
        if ((int32_t)(b.now - next_stats) >= 0) {
            next_stats += STATS_EVERY_US;
            uint32_t before = b.walks;
            zh_heap_t s = r->stats(&h, &b);
            out.stats_walks += b.walks - before;
            out.stats_calls++;
            if (s.total != HEAP_TOTAL || s.used == 0 || s.used > s.peak || s.peak >= s.total) {
                out.figures_ok = false;
            }
        }
    }
    out.walks = b.walks;
    return out;
}

static bool within_rule(run_t r, uint32_t seconds) {
    return r.walks <= seconds / 2 + 1 && r.stats_walks == 0;
}

static void test_bound(void) {
    static const uint32_t starts[] = {0u, 123457u, 0xffffffffu - 3000000u};
    static const uint32_t spans[] = {1u, 7u, 60u, 600u};
    for (size_t i = 0; i < sizeof(starts) / sizeof(starts[0]); i++) {
        for (size_t j = 0; j < sizeof(spans) / sizeof(spans[0]); j++) {
            run_t r = shell(&current, starts[i], spans[j]);
            CHECK(within_rule(r, spans[j]));
            CHECK(r.stats_calls > 0 && r.stats_walks == 0);
            CHECK(r.figures_ok);
            // Sampling continues: one walk per 2 s, give or take the first.
            CHECK(r.walks + 1 >= spans[j] / 2);
        }
    }
    // The previous rule walks about every 95 ms and at every stats() call.
    run_t old = shell(&previous, 0, 60);
    CHECK(!within_rule(old, 60));
    CHECK(old.walks > 600 && old.stats_walks == old.stats_calls);
}

// The walk takes 45 ms, and the period counts from its start: the next walk
// is due 2 s after the last one began, not 2.045 s.
static void test_period_from_start(void) {
    board_t b = {.now = 1000, .used = 100};
    zh_heap_t h;
    zh_reset(&h, b.now, fake_walk, &b);
    CHECK(b.walks == 1 && h.start == 1000 && b.now == 1000 + WALK_US);
    CHECK(!zh_poll(&h, 1000 + ZH_SAMPLE_US - 1, fake_walk, &b));
    CHECK(b.walks == 1);
    CHECK(zh_poll(&h, 1000 + ZH_SAMPLE_US, fake_walk, &b));
    CHECK(b.walks == 2 && h.start == 1000 + ZH_SAMPLE_US);
    // Across the wrap of time_us_32().
    zh_reset(&h, 0xffffff00u, fake_walk, &b);
    CHECK(!zh_poll(&h, 0x00000100u, fake_walk, &b));
    CHECK(zh_poll(&h, 0xffffff00u + ZH_SAMPLE_US, fake_walk, &b));
}

// init() leaves a sample behind (P04 checks 0 < heap_peak_used <
// heap_total right after it), forgets the previous VM's peak, and stats()
// returns the last sample's used bytes, which may be below the peak.
static void test_figures(void) {
    board_t b = {.now = 0, .used = 5000};
    zh_heap_t h;
    zh_reset(&h, b.now, fake_walk, &b);
    zh_heap_t s = zh_last(&h);
    CHECK(s.total == HEAP_TOTAL && s.used == 5000 && s.peak == 5000);
    CHECK(0 < s.peak && s.peak < s.total);

    b.used = 9000;
    CHECK(zh_poll(&h, ZH_SAMPLE_US, fake_walk, &b));
    b.used = 7000;
    CHECK(zh_poll(&h, 2 * ZH_SAMPLE_US, fake_walk, &b));
    b.used = 1; // allocated after the last sample: stats() does not see it
    uint32_t walks = b.walks;
    s = zh_last(&h);
    CHECK(b.walks == walks);
    CHECK(s.used == 7000 && s.peak == 9000 && s.start == 2 * ZH_SAMPLE_US);

    b.used = 300;
    zh_reset(&h, 3 * ZH_SAMPLE_US, fake_walk, &b);
    s = zh_last(&h);
    CHECK(s.used == 300 && s.peak == 300);
}

int main(void) {
    test_bound();
    test_period_from_start();
    test_figures();
    if (failures) {
        fprintf(stderr, "host_heapsample: %d failures\n", failures);
        return 1;
    }
    printf("host_heapsample: ok\n");
    return 0;
}

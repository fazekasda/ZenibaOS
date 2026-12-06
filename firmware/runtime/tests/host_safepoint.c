// SPDX-License-Identifier: Apache-2.0
//
// Host test of the collector decisions in zeniba_safepoint.h: which
// collections may run given core 1's state, which unreachable objects with a
// finaliser the stopped collector queues, keeps or leaves, how it finishes
// an overflowed mark first, core 1's departure order, and the park
// handshake against the SDK's flash lockout, from threads and hard IRQs,
// the core 1 launch gate across cold boot and soft resets, and the
// finaliser queue across a soft reset.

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
    zs_heap_t view = {h.atb, h.ftb, NULL, 30};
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
    view = (zs_heap_t){h.atb, h.ftb, NULL, 30};
    r = zs_harvest(&view, false, offer, mark, &h);
    CHECK(r.queued == 4 && r.retained == 0);
    CHECK(h.queue[0] == 0 && h.queue[1] == 8 && h.queue[2] == 9 && h.queue[3] == 30);
    CHECK(no_finaliser_left(&h));

    // An overflowed mark stack means unmarked is not yet garbage: keep all.
    build(&h, 8);
    view = (zs_heap_t){h.atb, h.ftb, NULL, 30};
    r = zs_harvest(&view, true, offer, mark, &h);
    CHECK(r.queued == 0 && r.retained == 4 && h.queued == 0);
    CHECK(no_finaliser_left(&h));

    // Only blocks up to the last used one are examined.
    build(&h, 8);
    view = (zs_heap_t){h.atb, h.ftb, NULL, 7};
    r = zs_harvest(&view, false, offer, mark, &h);
    CHECK(r.queued == 1 && h.queue[0] == 0);
    CHECK(zs_atb_kind(h.atb, 8) == ZS_AT_HEAD);

    // The finaliser bit helpers match py/gc.c's FTB_GET and FTB_CLEAR.
    uint8_t ftb[2] = {0x81, 0x02};
    CHECK(zs_ftb_get(ftb, 0) && zs_ftb_get(ftb, 7) && zs_ftb_get(ftb, 9) && !zs_ftb_get(ftb, 8));
    zs_ftb_clear(ftb, 7);
    CHECK(ftb[0] == 0x01 && ftb[1] == 0x02);
}

// ---- mark-stack overflow ----
//
// A heap whose marker behaves like py/gc.c's gc_collect_root() and
// gc_mark_subtree() with a mark stack of one entry, so almost every fan-out
// overflows. Children are listed per head. A no-scan head's children are
// never traced.

#define SIM_BLOCKS 64
#define SIM_STACK 1

typedef struct {
    uint8_t atb[SIM_BLOCKS / 4];
    uint8_t ftb[SIM_BLOCKS / 8];
    uint8_t ntb[SIM_BLOCKS / 8];
    int children[SIM_BLOCKS][3];
    size_t n_children[SIM_BLOCKS];
    volatile int overflow;
    size_t queue[16];
    size_t queued;
    size_t rescans_with_tail;
} sim_t;

static void sim_set_kind(sim_t *s, size_t block, unsigned kind) {
    unsigned shift = 2 * (block & 3);
    s->atb[block / 4] = (uint8_t)((s->atb[block / 4] & ~(3u << shift)) | (kind << shift));
}

static void sim_bit(uint8_t *table, size_t block) {
    table[block / 8] |= (uint8_t)(1u << (block & 7));
}

static void sim_alloc(sim_t *s, size_t block, size_t tails, bool finaliser) {
    sim_set_kind(s, block, ZS_AT_HEAD);
    for (size_t t = 1; t <= tails; ++t) {
        sim_set_kind(s, block + t, ZS_AT_TAIL);
    }
    if (finaliser) {
        sim_bit(s->ftb, block);
    }
}

static void sim_link(sim_t *s, size_t from, size_t to) {
    s->children[from][s->n_children[from]++] = (int)to;
}

static void sim_subtree(sim_t *s, size_t block) {
    size_t stack[SIM_STACK];
    size_t sp = 0;
    for (;;) {
        if (!zs_ftb_get(s->ntb, block)) {
            for (size_t i = 0; i < s->n_children[block]; ++i) {
                size_t c = (size_t)s->children[block][i];
                if (zs_atb_kind(s->atb, c) != ZS_AT_HEAD) {
                    continue;
                }
                sim_set_kind(s, c, ZS_AT_MARK);
                if (sp < SIM_STACK) {
                    stack[sp++] = c;
                } else {
                    s->overflow = 1;
                }
            }
        }
        if (sp == 0) {
            break;
        }
        block = stack[--sp];
    }
}

// gc_collect_root() on one pointer to `block`.
static void sim_root(sim_t *s, size_t block) {
    if (zs_atb_kind(s->atb, block) == ZS_AT_HEAD) {
        sim_set_kind(s, block, ZS_AT_MARK);
        sim_subtree(s, block);
    }
}

// gc_collect_root() over the contents of a marked head.
static void sim_rescan(void *ctx, size_t block, size_t n_blocks) {
    sim_t *s = ctx;
    if (n_blocks > 1) {
        s->rescans_with_tail++;
    }
    for (size_t i = 0; i < s->n_children[block]; ++i) {
        sim_root(s, (size_t)s->children[block][i]);
    }
}

static bool sim_offer(void *ctx, size_t block) {
    sim_t *s = ctx;
    if (s->queued == 16) {
        return false;
    }
    s->queue[s->queued++] = block;
    return true;
}

static void sim_mark(void *ctx, size_t block) {
    sim_root(ctx, block);
}

// Everything reachable from `from` with unlimited stack, ignoring no-scan
// heads' contents.
static void sim_reach(const sim_t *s, size_t from, bool *seen) {
    if (seen[from]) {
        return;
    }
    seen[from] = true;
    if (zs_ftb_get(s->ntb, from)) {
        return;
    }
    for (size_t i = 0; i < s->n_children[from]; ++i) {
        sim_reach(s, (size_t)s->children[from][i], seen);
    }
}

// The sweep: unmarked heads and their tails are freed, marked heads go back
// to unmarked. Returns false if it would have to run a finaliser.
static bool sim_sweep(sim_t *s) {
    bool clean = true;
    for (size_t b = 0; b < SIM_BLOCKS; ++b) {
        unsigned kind = zs_atb_kind(s->atb, b);
        if (kind == ZS_AT_HEAD) {
            if (zs_ftb_get(s->ftb, b)) {
                clean = false;
            }
            sim_set_kind(s, b, ZS_AT_FREE);
            for (size_t t = b + 1; t < SIM_BLOCKS && zs_atb_kind(s->atb, t) == ZS_AT_TAIL; ++t) {
                sim_set_kind(s, t, ZS_AT_FREE);
            }
            s->n_children[b] = 0;
        } else if (kind == ZS_AT_MARK) {
            sim_set_kind(s, b, ZS_AT_HEAD);
        }
    }
    return clean;
}

// One collection as collect_stopped() and gc_collect_end() run it: mark the
// root and the queue, finish the mark, harvest, finish the mark again, sweep.
static void sim_collect(sim_t *s, size_t root, zs_harvest_t *h, uint32_t *rounds) {
    zs_heap_t view = {s->atb, s->ftb, s->ntb, SIM_BLOCKS - 1};
    s->overflow = 0;
    sim_root(s, root);
    for (size_t i = 0; i < s->queued; ++i) {
        sim_root(s, s->queue[i]);
    }
    *rounds = zs_finish_mark(&view, &s->overflow, sim_rescan, s);
    CHECK(s->overflow == 0);
    // Every block reachable from a root is marked before the harvest.
    bool seen[SIM_BLOCKS] = {false};
    sim_reach(s, root, seen);
    for (size_t i = 0; i < s->queued; ++i) {
        sim_reach(s, s->queue[i], seen);
    }
    for (size_t b = 0; b < SIM_BLOCKS; ++b) {
        if (seen[b]) {
            CHECK(zs_atb_kind(s->atb, b) == ZS_AT_MARK);
        }
    }
    *h = zs_harvest(&view, s->overflow != 0, sim_offer, sim_mark, s);
    // gc_collect_end() finishes any overflow the harvest's marking caused.
    zs_finish_mark(&view, &s->overflow, sim_rescan, s);
    // Everything a queued object references survives the sweep.
    memset(seen, 0, sizeof(seen));
    for (size_t i = 0; i < s->queued; ++i) {
        sim_reach(s, s->queue[i], seen);
    }
    for (size_t b = 0; b < SIM_BLOCKS; ++b) {
        if (seen[b]) {
            CHECK(zs_atb_kind(s->atb, b) == ZS_AT_MARK);
        }
    }
    CHECK(sim_sweep(s));
}

static bool sim_queued(const sim_t *s, size_t block) {
    for (size_t i = 0; i < s->queued; ++i) {
        if (s->queue[i] == block) {
            return true;
        }
    }
    return false;
}

static void test_mark_overflow(void) {
    static sim_t s;
    memset(&s, 0, sizeof(s));
    // Root 0 -> 1 -> {2, 10}; 2 -> 3 -> 4; 10 -> 12. With a one-entry stack
    // the fan-out at 1 overflows, so 12 stays unmarked after the root mark
    // although it is reachable. 4 -> 11. 5 is a no-scan head reachable from
    // 0 whose bytes look like a pointer to 41.
    sim_alloc(&s, 0, 0, false);
    sim_alloc(&s, 1, 0, false);
    sim_alloc(&s, 2, 0, false);
    sim_alloc(&s, 3, 0, false);
    sim_alloc(&s, 4, 0, false);
    sim_alloc(&s, 5, 0, false);
    sim_bit(s.ntb, 5);
    sim_alloc(&s, 10, 0, true);
    sim_alloc(&s, 11, 0, true);
    sim_alloc(&s, 12, 0, true);
    sim_link(&s, 0, 1);
    sim_link(&s, 0, 5);
    sim_link(&s, 1, 2);
    sim_link(&s, 1, 10);
    sim_link(&s, 2, 3);
    sim_link(&s, 3, 4);
    sim_link(&s, 4, 11);
    sim_link(&s, 10, 12);
    sim_link(&s, 5, 41);
    // Garbage. 20 has a finaliser and references 21 (two blocks) and 24,
    // which has a finaliser and references 25; marking 20 overflows again.
    // 30 and 41 are lone garbage with finalisers.
    sim_alloc(&s, 20, 0, true);
    sim_alloc(&s, 21, 1, false);
    sim_alloc(&s, 24, 0, true);
    sim_alloc(&s, 25, 0, false);
    sim_alloc(&s, 30, 0, true);
    sim_alloc(&s, 41, 0, true);
    sim_link(&s, 20, 21);
    sim_link(&s, 20, 24);
    sim_link(&s, 21, 25);
    sim_link(&s, 24, 25);

    // The old harvest treated an overflowed mark as unknown and queued
    // nothing. With a mark stack that overflows on every collection, no
    // finaliser would ever run.
    {
        static sim_t old;
        old = s;
        old.overflow = 0;
        sim_root(&old, 0);
        CHECK(old.overflow == 1);
        zs_heap_t view = {old.atb, old.ftb, old.ntb, SIM_BLOCKS - 1};
        zs_harvest_t h = zs_harvest(&view, old.overflow != 0, sim_offer, sim_mark, &old);
        CHECK(h.queued == 0 && h.retained == 4);
    }

    zs_harvest_t h;
    uint32_t rounds;
    sim_collect(&s, 0, &h, &rounds);
    CHECK(rounds >= 1);
    CHECK(s.rescans_with_tail >= 1);
    // Reachable objects are not queued, 12 included.
    CHECK(!sim_queued(&s, 10) && !sim_queued(&s, 11) && !sim_queued(&s, 12));
    // Unreachable ones are, on the first collection.
    CHECK(sim_queued(&s, 20) && sim_queued(&s, 30) && sim_queued(&s, 41));
    CHECK(s.queued == 3 && h.queued == 3);
    // 24 is garbage only reachable through 20; it was marked while 20 was
    // harvested, so it waits for the next collection.
    CHECK(h.retained == 0 && zs_atb_kind(s.atb, 24) == ZS_AT_HEAD && zs_atb_kind(s.atb, 25) == ZS_AT_HEAD);
    CHECK(zs_atb_kind(s.atb, 21) == ZS_AT_HEAD && zs_atb_kind(s.atb, 22) == ZS_AT_TAIL);

    // The finalisers run: bits cleared, queue emptied. The next collection,
    // which overflows again, queues 24 and frees 20, 21, 30 and 41.
    for (size_t i = 0; i < s.queued; ++i) {
        s.ftb[s.queue[i] / 8] &= (uint8_t)~(1u << (s.queue[i] & 7));
    }
    s.queued = 0;
    sim_collect(&s, 0, &h, &rounds);
    CHECK(rounds >= 1);
    CHECK(s.queued == 1 && s.queue[0] == 24);
    CHECK(zs_atb_kind(s.atb, 20) == ZS_AT_FREE && zs_atb_kind(s.atb, 21) == ZS_AT_FREE);
    CHECK(zs_atb_kind(s.atb, 22) == ZS_AT_FREE && zs_atb_kind(s.atb, 30) == ZS_AT_FREE);
    CHECK(zs_atb_kind(s.atb, 41) == ZS_AT_FREE);
    // 25, referenced by queued 24, survives this sweep.
    CHECK(zs_atb_kind(s.atb, 25) == ZS_AT_HEAD);

    s.ftb[24 / 8] &= (uint8_t)~(1u << (24 & 7));
    s.queued = 0;
    sim_collect(&s, 0, &h, &rounds);
    CHECK(s.queued == 0);
    CHECK(zs_atb_kind(s.atb, 24) == ZS_AT_FREE && zs_atb_kind(s.atb, 25) == ZS_AT_FREE);
    // The reachable graph is intact after three collections.
    CHECK(zs_atb_kind(s.atb, 12) == ZS_AT_HEAD && zs_atb_kind(s.atb, 11) == ZS_AT_HEAD);
    CHECK(zs_ftb_get(s.ftb, 12) && zs_ftb_get(s.ftb, 11) && zs_ftb_get(s.ftb, 10));
}

// ---- core 1 departure ----
//
// What core 1 does at each departure step, and what core 0 may do meanwhile:
// collect (holding the GC mutex), reset core 1 to start a new thread, or
// write flash with the SDK lockout, which rp2_flash.c requests only while
// core1_entry is set.

typedef struct {
    const char *name;
    bool holds_gc;         // core 1 holds the GC mutex
    bool parkable;         // the park doorbell would be taken now
    bool answers_lockout;  // SDK lockout handler enabled, or the echo loop
    bool waits;            // may wait for something core 0 does
    bool flash;            // may execute from flash
    bool thread;           // thread code that can move heap pointers
    bool stack_rooted;     // core 1's stack block is a GC root
    uint32_t state;        // core1_state
    bool entry_set;        // core1_entry != NULL
} depart_t;

// zeniba_core1_entry(), one row per ZS_DEPART_* step.
static const depart_t depart_new[ZS_DEPART_STEPS] = {
    [ZS_DEPART_RUNNING] = {"running", false, true, true, true, true, true, true, ZS_CORE1_RUNNING, true},
    [ZS_DEPART_RETURNED] = {"returned", false, true, true, true, true, false, true, ZS_CORE1_RUNNING, true},
    [ZS_DEPART_GC_LOCKED] = {"gc locked", true, true, true, false, true, false, true, ZS_CORE1_RUNNING, true},
    [ZS_DEPART_UNPARKABLE] = {"unparkable", true, false, true, false, true, false, true, ZS_CORE1_RUNNING, true},
    [ZS_DEPART_OFF] = {"off", true, false, true, false, true, false, true, ZS_CORE1_OFF, true},
    [ZS_DEPART_MASKED] = {"masked", true, false, false, false, false, false, true, ZS_CORE1_OFF, true},
    [ZS_DEPART_GC_RELEASED] = {"gc released", false, false, false, false, false, false, true, ZS_CORE1_OFF, true},
    [ZS_DEPART_ENTRY_CLEAR] = {"entry clear", false, false, false, false, false, false, true, ZS_CORE1_OFF, false},
    [ZS_DEPART_IDLE] = {"idle", false, false, true, false, false, false, true, ZS_CORE1_OFF, false},
};

// The previous design: mpthreadport's core1_entry_wrapper cleared
// core1_entry as soon as the thread function returned, and the port's
// mp_thread_gc_others() roots core 1's stack only while it is set. Core 1
// then took the GC mutex in the adapter and returned to the boot ROM.
static const depart_t depart_old[] = {
    {"running", false, true, true, true, true, true, true, ZS_CORE1_RUNNING, true},
    {"wrapper cleared entry", false, true, true, true, true, false, false, ZS_CORE1_RUNNING, false},
    {"gc locked", true, true, true, false, true, false, false, ZS_CORE1_RUNNING, false},
    {"unparkable", true, false, true, false, true, false, false, ZS_CORE1_RUNNING, false},
    {"off", true, false, true, false, true, false, false, ZS_CORE1_OFF, false},
    {"gc released", false, false, true, false, true, false, false, ZS_CORE1_OFF, false},
    {"boot rom", false, false, true, false, false, false, false, ZS_CORE1_OFF, false},
};

static bool reuse_new(bool entry_set, uint32_t state) {
    return zs_core1_reusable(entry_set, state);
}

// The port's mp_thread_create() checks only core1_entry.
static bool reuse_old(bool entry_set, uint32_t state) {
    (void)state;
    return !entry_set;
}

static int departure_violations(const depart_t *steps, size_t n, bool (*reusable)(bool, uint32_t), bool verbose) {
    int bad = 0;
#define VIOLATION(what) do { \
            bad++; \
            if (verbose) { \
                fprintf(stderr, "  departure step '%s': %s\n", d->name, what); \
            } \
} while (0)
    for (size_t i = 0; i < n; ++i) {
        const depart_t *d = &steps[i];
        if (!d->holds_gc) {
            // Core 0 may take the GC mutex and collect here, for example in
            // the m_new() of an immediate restart.
            switch (zs_collect_plan(0, d->state)) {
                case ZS_COLLECT_PARK:
                    if (!d->parkable) {
                        VIOLATION("a collector would wait for a park that cannot come");
                    }
                    break;
                case ZS_COLLECT_ALONE:
                    if (d->thread) {
                        VIOLATION("a collection runs alone beside thread code");
                    }
                    break;
                default:
                    break;
            }
            if (!d->stack_rooted) {
                VIOLATION("a collection frees the stack core 1 runs on");
            }
        }
        if (reusable(d->entry_set, d->state)) {
            if (d->holds_gc) {
                VIOLATION("a new thread resets core 1 while it holds the GC mutex");
            }
            if (d->flash || d->waits) {
                VIOLATION("a new thread resets core 1 before it is idle");
            }
        }
        if (d->entry_set) {
            // A flash write locks core 1 out and waits for its answer.
            size_t j = i;
            while (j < n && !steps[j].answers_lockout) {
                if (steps[j].waits) {
                    VIOLATION("a flash lockout waits for a core that waits for core 0");
                    break;
                }
                ++j;
            }
            if (j == n) {
                VIOLATION("a flash lockout is never answered");
            }
        } else if (d->flash) {
            VIOLATION("core 1 executes flash while flash writes skip the lockout");
        }
    }
    if (!reusable(steps[n - 1].entry_set, steps[n - 1].state)) {
        bad++;
        if (verbose) {
            fprintf(stderr, "  departure: core 1 never becomes reusable\n");
        }
    }
#undef VIOLATION
    return bad;
}

static void test_departure(void) {
    CHECK(zs_core1_reusable(false, ZS_CORE1_OFF));
    CHECK(!zs_core1_reusable(true, ZS_CORE1_OFF));
    CHECK(!zs_core1_reusable(false, ZS_CORE1_RUNNING));
    CHECK(!zs_core1_reusable(false, ZS_CORE1_STARTING));
    CHECK(departure_violations(depart_new, ZS_DEPART_STEPS, reuse_new, true) == 0);
    // The rows follow the enum, and the departure ends reusable and idle.
    CHECK(depart_new[ZS_DEPART_OFF].state == ZS_CORE1_OFF && depart_new[ZS_DEPART_UNPARKABLE].state == ZS_CORE1_RUNNING);
    CHECK(!depart_new[ZS_DEPART_ENTRY_CLEAR].entry_set && depart_new[ZS_DEPART_GC_RELEASED].entry_set);
    // The previous order fails the same checks: a reset while core 1 holds
    // the GC mutex, a skipped stack, and flash code without a lockout.
    CHECK(departure_violations(depart_old, sizeof(depart_old) / sizeof(depart_old[0]), reuse_old, false) >= 3);
    // Swapping the last two stores of the new order lets a reset hit core 1
    // while it still holds the mutex.
    depart_t swapped[ZS_DEPART_STEPS];
    memcpy(swapped, depart_new, sizeof(swapped));
    swapped[ZS_DEPART_MASKED].entry_set = false;
    swapped[ZS_DEPART_GC_RELEASED].entry_set = false;
    CHECK(departure_violations(swapped, ZS_DEPART_STEPS, reuse_new, false) > 0);
}

// ---- park and flash lockout ----
//
// Both cores run the same code, so the model is symmetric: each core's
// thread collects once and then writes flash once, and each core may also
// take one hard IRQ that writes flash, in any interleaving with the other
// core doing the same. That covers a core 0 collector against a core 1
// flash write and the reverse, both at once, and a flash write from a
// handler on either side of a collection.
//
// Collection (__wrap_gc_collect, park_and_collect): take the GC mutex, mask
// interrupts, ring the peer, wait for its park or time out and withdraw,
// collect, release the peer, unmask, drop the mutex. The previous image
// also disabled its SIO FIFO interrupt around the park but masked only the
// collection, so handlers ran during the wait and before the release.
//
// Flash write (rp2_flash.c with the SDK's multicore_lockout_*): take the
// lockout mutex, push the request into the peer's FIFO with this core's own
// FIFO interrupt off, wait for the acknowledgement, write with interrupts
// masked, end the lockout, drop the mutex. A hard IRQ does the same from
// handler mode, where neither the park doorbell (lowest priority) nor the
// FIFO handler (same priority) can preempt it. A handler whose write finds
// the lockout mutex held by the other core's thread deadlocks in the vendor
// code whatever the collector does: that thread waits for this core's FIFO
// handler, which cannot run. The model therefore fires the IRQ only while
// the lockout mutex is free.
//
// Handlers: the park doorbell parks a core that has interrupts enabled until
// the request is withdrawn. The FIFO handler acknowledges a lockout request
// and spins with interrupts masked until the lockout ends. No handler is
// taken inside another, inside a masked section, or, for the FIFO handler,
// while the FIFO interrupt is off.

enum {
    LP_GC_LOCK,      // waits for the GC mutex, interrupts on
    LP_GC_FIFO_OFF,  // previous image: disables its own FIFO interrupt
    LP_GC_RING,      // writes park_request[peer] and rings
    LP_GC_WAIT,      // waits for the park; may time out and withdraw
    LP_GC_COLLECT,
    LP_GC_RELEASE,   // clears park_request[peer]
    LP_GC_FIFO_ON,   // previous image: re-enables its FIFO interrupt
    LP_GC_UNLOCK,
    LP_FL_LOCK,      // waits for the lockout mutex, interrupts on
    LP_FL_PUSH,      // pushes the request, own FIFO interrupt off
    LP_FL_WAIT,      // waits for the acknowledgement, interrupts on
    LP_FL_WRITE,     // interrupts masked
    LP_FL_END,       // ends the lockout
    LP_FL_UNLOCK,
    LP_DONE,
};

// The hard IRQ's flash write.
enum {
    LP_IRQ_IDLE,     // not taken yet
    LP_IRQ_WAIT,     // holds the lockout mutex, request pushed, waits
    LP_IRQ_WRITE,    // interrupts masked; then ends the lockout and returns
    LP_IRQ_DONE,
};

typedef struct {
    // The collector masks its interrupts from mask_from to mask_to
    // inclusive. fifo_off disables the FIFO interrupt around the park, and
    // fifo_on_early re-enables it before the release instead of after.
    uint8_t mask_from, mask_to;
    bool fifo_off;
    bool fifo_on_early;
    // Hard IRQs may write flash.
    bool irq_flash;
} lp_rules_t;

typedef struct {
    uint8_t pc[2];
    uint8_t irq[2];
    bool parked[2];   // in the park handler
    bool victim[2];   // in the lockout handler
    bool request[2];  // park_request[core]
    bool pending[2];  // a lockout request waits in this core's FIFO
    bool fifo_on[2];  // the collector's own enable of this core's FIFO interrupt
    bool acked[2];    // this core's lockout request was acknowledged
    uint8_t gc;       // GC mutex owner + 1, or 0
    uint8_t lockout;  // lockout mutex owner + 1, or 0
} lp_t;

// lp_key() uses 28 bits.
#define LP_STATES (1u << 28)

static uint32_t lp_key(const lp_t *s) {
    uint32_t k = 0;
    for (int c = 0; c < 2; ++c) {
        k = k << 4 | s->pc[c];
        k = k << 2 | s->irq[c];
        k = k << 6 | (uint32_t)s->parked[c] << 5 | (uint32_t)s->victim[c] << 4 | (uint32_t)s->request[c] << 3
            | (uint32_t)s->pending[c] << 2 | (uint32_t)s->fifo_on[c] << 1 | (uint32_t)s->acked[c];
    }
    k = k << 2 | s->gc;
    k = k << 2 | s->lockout;
    return k;
}

static bool lp_masked(const lp_t *s, const lp_rules_t *r, int c) {
    uint8_t pc = s->pc[c];
    return pc == LP_FL_WRITE || s->irq[c] == LP_IRQ_WRITE || (pc >= r->mask_from && pc <= r->mask_to);
}

static bool lp_in_handler(const lp_t *s, int c) {
    return s->parked[c] || s->victim[c] || s->irq[c] == LP_IRQ_WAIT || s->irq[c] == LP_IRQ_WRITE;
}

// The FIFO interrupt line is on: the collector has not turned it off, and
// the SDK's handshake has not either.
static bool lp_fifo_enabled(const lp_t *s, int c) {
    return s->fifo_on[c] && s->pc[c] != LP_FL_PUSH && s->pc[c] != LP_FL_WAIT;
}

static size_t lp_next(const lp_t *s, const lp_rules_t *r, lp_t *out) {
    size_t n = 0;
    for (int c = 0; c < 2; ++c) {
        int p = 1 - c;
        bool in_handler = lp_in_handler(s, c);
        lp_t t;
        // Leaving the park handler.
        if (s->parked[c] && !s->request[c]) {
            t = *s;
            t.parked[c] = false;
            out[n++] = t;
        }
        // The hard IRQ's flash write.
        if (s->irq[c] == LP_IRQ_WAIT && s->acked[c]) {
            t = *s;
            t.acked[c] = false;
            t.irq[c] = LP_IRQ_WRITE;
            out[n++] = t;
        }
        if (s->irq[c] == LP_IRQ_WRITE) {
            t = *s;
            t.victim[p] = false;
            t.lockout = 0;
            t.irq[c] = LP_IRQ_DONE;
            out[n++] = t;
        }
        // Entering the handlers.
        if (!in_handler && !lp_masked(s, r, c)) {
            if (s->request[c]) {
                t = *s;
                t.parked[c] = true;
                out[n++] = t;
            }
            if (s->pending[c] && lp_fifo_enabled(s, c)) {
                t = *s;
                t.pending[c] = false;
                t.acked[p] = true;
                t.victim[c] = true;
                out[n++] = t;
            }
            if (r->irq_flash && s->irq[c] == LP_IRQ_IDLE && s->lockout == 0) {
                t = *s;
                t.lockout = (uint8_t)(c + 1);
                t.pending[p] = true;
                t.irq[c] = LP_IRQ_WAIT;
                out[n++] = t;
            }
        }
        if (in_handler) {
            continue;
        }
        // The thread.
        t = *s;
        switch (s->pc[c]) {
            case LP_GC_LOCK:
                if (s->gc != 0) {
                    continue;
                }
                t.gc = (uint8_t)(c + 1);
                t.pc[c] = r->fifo_off ? LP_GC_FIFO_OFF : LP_GC_RING;
                break;
            case LP_GC_FIFO_OFF:
                t.fifo_on[c] = false;
                t.pc[c] = LP_GC_RING;
                break;
            case LP_GC_RING:
                t.request[p] = true;
                t.pc[c] = LP_GC_WAIT;
                break;
            case LP_GC_WAIT:
                if (s->parked[p]) {
                    t.pc[c] = LP_GC_COLLECT;
                    out[n++] = t;
                }
                // park_peer() gives up after PARK_TIMEOUT_US and withdraws.
                t = *s;
                t.request[p] = false;
                t.pc[c] = r->fifo_on_early ? LP_GC_FIFO_ON : LP_GC_RELEASE;
                break;
            case LP_GC_COLLECT:
                t.pc[c] = r->fifo_on_early ? LP_GC_FIFO_ON : LP_GC_RELEASE;
                break;
            case LP_GC_RELEASE:
                t.request[p] = false;
                t.pc[c] = r->fifo_on_early || !r->fifo_off ? LP_GC_UNLOCK : LP_GC_FIFO_ON;
                break;
            case LP_GC_FIFO_ON:
                t.fifo_on[c] = true;
                t.pc[c] = r->fifo_on_early ? LP_GC_RELEASE : LP_GC_UNLOCK;
                break;
            case LP_GC_UNLOCK:
                t.gc = 0;
                t.pc[c] = LP_FL_LOCK;
                break;
            case LP_FL_LOCK:
                if (s->lockout != 0) {
                    continue;
                }
                t.lockout = (uint8_t)(c + 1);
                t.pc[c] = LP_FL_PUSH;
                break;
            case LP_FL_PUSH:
                t.pending[p] = true;
                t.pc[c] = LP_FL_WAIT;
                break;
            case LP_FL_WAIT:
                if (!s->acked[c]) {
                    continue;
                }
                t.acked[c] = false;
                t.pc[c] = LP_FL_WRITE;
                break;
            case LP_FL_WRITE:
                t.pc[c] = LP_FL_END;
                break;
            case LP_FL_END:
                t.victim[p] = false;
                t.pc[c] = LP_FL_UNLOCK;
                break;
            case LP_FL_UNLOCK:
                t.lockout = 0;
                t.pc[c] = LP_DONE;
                break;
            default:
                continue;
        }
        out[n++] = t;
    }
    return n;
}

typedef struct {
    // States in which core c collects while the other core, parked, waits
    // for the acknowledgement of its own flash lockout.
    uint32_t overlap[2];
    // States in which core c waits for a park while the other core's hard
    // IRQ waits for core c's lockout acknowledgement.
    uint32_t irq_vs_wait[2];
    // States in which core c is between ringing and releasing, with its
    // own hard IRQ not taken yet and the lockout mutex free: the IRQ is
    // pending behind the mask.
    uint32_t irq_held[2];
} lp_cover_t;

// Explores every interleaving. Returns the number of reachable states in
// which neither core can move before both have finished.
static int lockout_deadlocks(const lp_rules_t *r, lp_cover_t *cover) {
    static uint8_t seen[LP_STATES / 8];
    static lp_t stack[1u << 20];
    memset(seen, 0, sizeof(seen));
    memset(cover, 0, sizeof(*cover));
    size_t sp = 0;
    int deadlocks = 0;
    lp_t start;
    memset(&start, 0, sizeof(start));
    start.fifo_on[0] = start.fifo_on[1] = true;
    stack[sp++] = start;
    uint32_t k0 = lp_key(&start);
    seen[k0 / 8] |= (uint8_t)(1u << (k0 & 7));
    while (sp > 0) {
        lp_t s = stack[--sp];
        for (int c = 0; c < 2; ++c) {
            int p = 1 - c;
            if (s.pc[c] == LP_GC_COLLECT && s.pc[p] == LP_FL_WAIT && s.parked[p]) {
                cover->overlap[c]++;
            }
            if (s.pc[c] == LP_GC_WAIT && s.irq[p] == LP_IRQ_WAIT) {
                cover->irq_vs_wait[c]++;
            }
            if (s.pc[c] >= LP_GC_WAIT && s.pc[c] <= LP_GC_RELEASE && s.request[p] && s.irq[c] == LP_IRQ_IDLE && s.lockout == 0) {
                cover->irq_held[c]++;
            }
        }
        lp_t next[16];
        size_t n = lp_next(&s, r, next);
        // A finished core still takes interrupts. A state is stuck when
        // nothing can move before both threads are done and no handler is
        // left halfway.
        bool finished = s.pc[0] == LP_DONE && s.pc[1] == LP_DONE && !lp_in_handler(&s, 0) && !lp_in_handler(&s, 1);
        if (n == 0 && !finished) {
            deadlocks++;
        }
        for (size_t i = 0; i < n; ++i) {
            uint32_t k = lp_key(&next[i]);
            if (seen[k / 8] & (1u << (k & 7))) {
                continue;
            }
            seen[k / 8] |= (uint8_t)(1u << (k & 7));
            if (sp == sizeof(stack) / sizeof(stack[0])) {
                fprintf(stderr, "lockout model: stack full\n");
                return -1;
            }
            stack[sp++] = next[i];
        }
    }
    return deadlocks;
}

static void test_park_lockout(void) {
    lp_cover_t cover;
    // The adapter: interrupts masked from the doorbell to the release.
    lp_rules_t adapter = {LP_GC_RING, LP_GC_RELEASE, false, false, true};
    CHECK(lockout_deadlocks(&adapter, &cover) == 0);
    // Both directions are reached: each core collects while the other
    // waits, parked, for the acknowledgement of its flash lockout; each
    // core waits for a park the other cannot give because its hard IRQ
    // waits for the collector, and then times out; and each collector holds
    // off its own hard IRQ while the other core may be parked.
    CHECK(cover.overlap[0] > 0 && cover.overlap[1] > 0);
    CHECK(cover.irq_vs_wait[0] > 0 && cover.irq_vs_wait[1] > 0);
    CHECK(cover.irq_held[0] > 0 && cover.irq_held[1] > 0);
    lp_rules_t thread_only = adapter;
    thread_only.irq_flash = false;
    CHECK(lockout_deadlocks(&thread_only, &cover) == 0);
    // The previous image: FIFO interrupt off around the park, interrupts
    // masked only for the collection. Thread flash writes alone pass, but a
    // hard IRQ that writes flash during the wait or before the release
    // pushes its request to a parked core and never gets the answer.
    lp_rules_t previous = {LP_GC_COLLECT, LP_GC_COLLECT, true, false, false};
    CHECK(lockout_deadlocks(&previous, &cover) == 0);
    previous.irq_flash = true;
    CHECK(lockout_deadlocks(&previous, &cover) > 0);
    // Masking the wait but unmasking before the release is not enough.
    lp_rules_t early_unmask = adapter;
    early_unmask.mask_to = LP_GC_COLLECT;
    CHECK(lockout_deadlocks(&early_unmask, &cover) > 0);
    // Without any mask during the wait, even thread flash writes deadlock:
    // the collector can become the lockout victim of a core that then
    // parks, and it never reaches its park timeout.
    lp_rules_t unmasked = {LP_GC_COLLECT, LP_GC_COLLECT, false, false, false};
    CHECK(lockout_deadlocks(&unmasked, &cover) > 0);
    // Re-enabling the FIFO interrupt before the release has the same
    // effect.
    lp_rules_t early_fifo = {LP_GC_COLLECT, LP_GC_COLLECT, true, true, false};
    CHECK(lockout_deadlocks(&early_fifo, &cover) > 0);
}

// ---- launch gate across VM life cycles ----
//
// The pinned ports/rp2/main.c from power-on through soft resets, as the steps
// the gate sees. Python steps are points where guest code runs and may call
// _thread.start_new_thread() from core 0 or from a core 1 thread. The old VM
// still runs Python during the teardown: a dupterm write() during the
// banner, a scheduled callback that mp_usbd_deinit() dispatches from its
// mp_hal_delay_ms(50), and finalisers in gc_sweep_all().

enum {
    LG_INIT,          // mp_init() then zeniba_vm_ready()
    LG_LIVE,          // the VM's own Python (boot.py, main.py, REPL)
    LG_RESET_BEGIN,   // zeniba_soft_reset_begin(): retire core 1
    LG_BANNER,        // dupterm write() during "MPY: soft reboot"
    LG_THREAD_DEINIT, // mp_thread_deinit(): retire and reset core 1
    LG_USBD_DEINIT,   // scheduled callback dispatched by mp_usbd_deinit()
    LG_SWEEP,         // finaliser in gc_sweep_all()
    LG_DEINIT,        // mp_deinit()
};

static const uint8_t lg_boot[] = {LG_INIT, LG_LIVE};
static const uint8_t lg_soft_reset[] = {
    LG_RESET_BEGIN, LG_BANNER, LG_THREAD_DEINIT, LG_USBD_DEINIT, LG_SWEEP, LG_DEINIT, LG_INIT, LG_LIVE,
};

typedef struct {
    uint32_t phase;    // new gate
    bool closed;       // previous gate (16b19ba), false at cold boot
    bool core1_thread; // a core 1 thread runs (not yet retired or reset)
    uint32_t vm;       // VM generation, 1 for the first
    uint32_t core1_vm; // VM whose Python started the core 1 thread
} lg_t;

typedef struct {
    uint32_t teardown_accepted; // launches by old-VM Python after reset began
    uint32_t live_refused;      // launches by a live VM from core 0 refused
    uint32_t core1_accepted;    // launches from a core 1 thread accepted
    uint32_t stale_at_ready;    // VM opened with an old VM's thread on core 1
} lg_result_t;

static bool lg_allowed(const lg_t *s, bool previous, unsigned caller) {
    if (previous) {
        return caller == 0 && !s->closed;
    }
    return zs_launch_allowed(s->phase, caller);
}

// One launch attempt from `caller`. A launch also needs core 1 reusable
// (__wrap_mp_thread_create's core1_wait_reusable()).
static void lg_launch(lg_t *s, bool previous, unsigned caller, bool teardown, lg_result_t *r) {
    bool ok = lg_allowed(s, previous, caller) && !s->core1_thread;
    if (ok) {
        s->core1_thread = true;
        s->core1_vm = s->vm;
        r->teardown_accepted += teardown;
        r->core1_accepted += caller == 1;
    } else if (!teardown && caller == 0) {
        r->live_refused++;
    }
}

static void lg_step(lg_t *s, bool previous, uint8_t step, lg_result_t *r) {
    switch (step) {
        case LG_INIT:
            s->vm++;
            if (s->core1_thread && s->core1_vm != s->vm) {
                r->stale_at_ready++;
            }
            s->phase = zs_vm_event(s->phase, ZS_VM_READY, !s->core1_thread);
            break;
        case LG_LIVE:
            // A core 1 thread of this VM tries first (refused), then core 0
            // starts one, which must succeed on a fresh VM.
            if (s->core1_thread) {
                lg_launch(s, previous, 1, false, r);
            }
            lg_launch(s, previous, 0, false, r);
            lg_launch(s, previous, 1, false, r);
            break;
        case LG_RESET_BEGIN:
            s->phase = zs_vm_event(s->phase, ZS_VM_RESET_BEGIN, false);
            s->closed = true;
            s->core1_thread = false; // retired at a safepoint
            break;
        case LG_THREAD_DEINIT:
            s->phase = zs_vm_event(s->phase, ZS_VM_THREAD_DEINIT, false);
            s->closed = true;
            s->core1_thread = false; // retired, then reset
            s->closed = false;       // the previous gate reopened here
            break;
        case LG_BANNER:
        case LG_USBD_DEINIT:
        case LG_SWEEP:
            lg_launch(s, previous, 0, true, r);
            lg_launch(s, previous, 1, true, r);
            break;
        default:
            break;
    }
}

static lg_result_t lg_run(bool previous, unsigned resets, unsigned *launched_fresh) {
    lg_t s = {ZS_VM_BOOT, false, false, 0, 0};
    lg_result_t r = {0, 0, 0, 0};
    *launched_fresh = 0;
    for (size_t i = 0; i < sizeof(lg_boot); ++i) {
        lg_step(&s, previous, lg_boot[i], &r);
    }
    *launched_fresh += s.core1_thread && s.core1_vm == s.vm;
    for (unsigned n = 0; n < resets; ++n) {
        for (size_t i = 0; i < sizeof(lg_soft_reset); ++i) {
            lg_step(&s, previous, lg_soft_reset[i], &r);
        }
        *launched_fresh += s.core1_thread && s.core1_vm == s.vm;
    }
    return r;
}

static void test_launch_gate(void) {
    // Zeroed storage is BOOT: closed from reset, also after a watchdog
    // reboot on a retirement timeout.
    CHECK(ZS_VM_BOOT == 0u);
    CHECK(!zs_launch_allowed(ZS_VM_BOOT, 0));
    CHECK(!zs_launch_allowed(ZS_VM_TEARDOWN, 0));
    CHECK(zs_launch_allowed(ZS_VM_LIVE, 0));
    CHECK(!zs_launch_allowed(ZS_VM_LIVE, 1));
    // Every phase closes on a reset event, and only READY opens.
    const uint32_t phases[] = {ZS_VM_BOOT, ZS_VM_LIVE, ZS_VM_TEARDOWN};
    for (size_t i = 0; i < 3; ++i) {
        CHECK(zs_vm_event(phases[i], ZS_VM_RESET_BEGIN, true) == ZS_VM_TEARDOWN);
        CHECK(zs_vm_event(phases[i], ZS_VM_THREAD_DEINIT, true) == ZS_VM_TEARDOWN);
        CHECK(zs_vm_event(phases[i], ZS_VM_READY, true) == ZS_VM_LIVE);
        // A core 1 that is not reusable at READY keeps the gate as it was.
        CHECK(zs_vm_event(phases[i], ZS_VM_READY, false) == phases[i]);
    }
    // Repeated soft resets: no old-VM Python starts a thread anywhere in
    // the teardown, a core 1 thread never starts one, and each fresh VM
    // launches.
    unsigned fresh = 0;
    lg_result_t r = lg_run(false, 4, &fresh);
    CHECK(r.teardown_accepted == 0);
    CHECK(r.core1_accepted == 0);
    CHECK(r.stale_at_ready == 0);
    CHECK(r.live_refused == 0);
    CHECK(fresh == 5);
    // The previous gate reopened at the end of mp_thread_deinit(): a
    // callback dispatched by mp_usbd_deinit() or a finaliser in
    // gc_sweep_all() started a thread that the next VM then inherited, and
    // the next VM's own launch failed.
    lg_result_t old = lg_run(true, 4, &fresh);
    CHECK(old.teardown_accepted == 4);
    CHECK(old.stale_at_ready == 4);
    CHECK(old.live_refused == 4);
}

// ---- finaliser queue across a soft reset ----
//
// The pinned soft reset, as the finaliser queue sees it. mp_thread_deinit()
// clears the queue. mp_usbd_deinit() then waits 50 ms and dispatches
// scheduled callbacks; one of them collects in the last pass, which queues
// unreachable objects and schedules the static finaliser node, and nothing
// drains it before the wait ends. gc_sweep_all() finalises and frees every
// object. mp_init() keeps static nodes on the scheduler list and marks them
// pending, and the new VM reuses the freed addresses before its first
// pending check runs the node.

#define RF_BLOCKS 32
#define RF_QUEUE 4
#define RF_BYTES_PER_BLOCK 16
#define RF_OBJECTS 16

typedef struct {
    uint8_t atb[RF_BLOCKS / 4];
    uint8_t ftb[RF_BLOCKS / 8];
    uint8_t pool[RF_BLOCKS * RF_BYTES_PER_BLOCK];
    // Object identity at each head block (0: none) and whether a root
    // reaches it.
    uint32_t object[RF_BLOCKS];
    bool reachable[RF_BLOCKS];
    uint32_t objects;
    void *queue[RF_QUEUE];
    volatile uint32_t count;
    // finalise_node is on the scheduler list.
    bool node_pending;
    uint32_t finalised[RF_OBJECTS];
    uint32_t live_finalised; // __del__ ran on an object a root still reaches
    uint32_t skipped;
} rf_t;

static void rf_kind(rf_t *s, size_t block, unsigned kind) {
    unsigned shift = 2 * (block & 3);
    s->atb[block / 4] = (uint8_t)((s->atb[block / 4] & ~(3u << shift)) | (kind << shift));
}

static uint32_t rf_alloc(rf_t *s, size_t block, bool finaliser, bool reachable) {
    rf_kind(s, block, ZS_AT_HEAD);
    s->ftb[block / 8] = (uint8_t)((s->ftb[block / 8] & ~(1u << (block & 7))) | ((unsigned)finaliser << (block & 7)));
    s->object[block] = ++s->objects;
    s->reachable[block] = reachable;
    return s->objects;
}

static zs_heap_t rf_heap(const rf_t *s) {
    zs_heap_t h = {s->atb, s->ftb, NULL, RF_BLOCKS - 1};
    return h;
}

static bool rf_offer(void *ctx, size_t block) {
    rf_t *s = ctx;
    return zs_finq_push(s->queue, &s->count, RF_QUEUE, &s->pool[block * RF_BYTES_PER_BLOCK]);
}

static void rf_mark(void *ctx, size_t block) {
    rf_kind(ctx, block, ZS_AT_MARK);
}

// __wrap_gc_collect: mark, harvest, sweep, then schedule the node.
static void rf_collect(rf_t *s) {
    for (size_t b = 0; b < RF_BLOCKS; ++b) {
        if (zs_atb_kind(s->atb, b) == ZS_AT_HEAD && s->reachable[b]) {
            rf_kind(s, b, ZS_AT_MARK);
        }
    }
    zs_heap_t h = rf_heap(s);
    zs_harvest(&h, false, rf_offer, rf_mark, s);
    for (size_t b = 0; b < RF_BLOCKS; ++b) {
        unsigned kind = zs_atb_kind(s->atb, b);
        if (kind == ZS_AT_MARK) {
            rf_kind(s, b, ZS_AT_HEAD);
        } else if (kind == ZS_AT_HEAD) {
            rf_kind(s, b, ZS_AT_FREE);
            s->object[b] = 0;
        }
    }
    if (s->count != 0) {
        s->node_pending = true;
    }
}

static void rf_del(rf_t *s, size_t block) {
    s->finalised[s->object[block]]++;
    s->live_finalised += s->reachable[block];
}

// finalise_pending(): take each entry, check it, run it.
static void rf_drain(rf_t *s) {
    zs_heap_t h = rf_heap(s);
    void *ptr;
    while ((ptr = zs_finq_take(s->queue, &s->count)) != NULL) {
        size_t block;
        if (zs_fin_runnable(&h, s->pool, s->pool + sizeof(s->pool), RF_BYTES_PER_BLOCK, ptr, &block)) {
            zs_ftb_clear(s->ftb, block);
            rf_del(s, block);
        } else {
            s->skipped++;
        }
    }
}

// One mp_handle_pending() pass on core 0.
static void rf_pending(rf_t *s) {
    if (s->node_pending) {
        s->node_pending = false;
        rf_drain(s);
    }
}

// gc_sweep_all(): every head with a finaliser bit runs it, then all is freed.
// The VM is ending, so reachable objects are finalised too.
static void rf_sweep_all(rf_t *s) {
    for (size_t b = 0; b < RF_BLOCKS; ++b) {
        if (zs_atb_kind(s->atb, b) == ZS_AT_HEAD && zs_ftb_get(s->ftb, b)) {
            s->finalised[s->object[b]]++;
            zs_ftb_clear(s->ftb, b);
        }
    }
    memset(s->atb, 0, sizeof(s->atb));
    memset(s->object, 0, sizeof(s->object));
    memset(s->reachable, 0, sizeof(s->reachable));
}

typedef struct {
    uint32_t old_a, old_b, old_live, reused, plain, fresh;
} rf_ids_t;

// `clear_at_ready`: zeniba_vm_ready() clears the queue. `collect_first`: the
// new VM collects before its first pending check, so the stale node finds a
// fresh entry.
static rf_t rf_run(bool clear_at_ready, bool collect_first, rf_ids_t *id) {
    rf_t s;
    memset(&s, 0, sizeof(s));
    // Old VM: two garbage objects with finalisers and one live one.
    id->old_a = rf_alloc(&s, 2, true, false);
    id->old_b = rf_alloc(&s, 5, true, false);
    id->old_live = rf_alloc(&s, 9, true, true);
    // mp_thread_deinit()
    zs_finq_clear(s.queue, &s.count, RF_QUEUE);
    // mp_usbd_deinit(): two passes with nothing pending, then a USB
    // disconnect callback collects in the last pass.
    rf_pending(&s);
    rf_pending(&s);
    rf_collect(&s);
    CHECK(s.count == 2 && s.node_pending);
    // gc_sweep_all(), mp_deinit(), mp_init(): the node stays pending.
    rf_sweep_all(&s);
    CHECK(s.node_pending);
    // zeniba_vm_ready()
    if (clear_at_ready) {
        zs_finq_clear(s.queue, &s.count, RF_QUEUE);
    }
    // New VM: a live object with a finaliser at the first stale address,
    // one without at the second, and fresh garbage with a finaliser.
    id->reused = rf_alloc(&s, 2, true, true);
    id->plain = rf_alloc(&s, 5, false, true);
    id->fresh = rf_alloc(&s, 12, true, false);
    if (collect_first) {
        rf_collect(&s);
    }
    rf_pending(&s);
    rf_collect(&s);
    rf_pending(&s);
    return s;
}

static void test_reset_finalisers(void) {
    // The queue helpers.
    void *q[3] = {NULL, NULL, NULL};
    volatile uint32_t n = 0;
    int a, b, c, d;
    CHECK(zs_finq_push(q, &n, 3, &a) && zs_finq_push(q, &n, 3, &b) && zs_finq_push(q, &n, 3, &c));
    CHECK(!zs_finq_push(q, &n, 3, &d) && n == 3);
    CHECK(zs_finq_forget(q, &n, &b) && !zs_finq_forget(q, &n, &d) && n == 2 && q[2] == NULL);
    CHECK(zs_finq_take(q, &n) == &a && zs_finq_take(q, &n) == &c && zs_finq_take(q, &n) == NULL);
    CHECK(zs_finq_push(q, &n, 3, &a));
    zs_finq_clear(q, &n, 3);
    CHECK(n == 0 && q[0] == NULL);

    for (int first = 0; first < 2; ++first) {
        rf_ids_t id;
        rf_t s = rf_run(true, first, &id);
        // The sweep finalised the old objects once each, and nothing ran
        // the live object at a reused address.
        CHECK(s.finalised[id.old_a] == 1 && s.finalised[id.old_b] == 1 && s.finalised[id.old_live] == 1);
        CHECK(s.finalised[id.reused] == 0 && s.finalised[id.plain] == 0);
        CHECK(s.live_finalised == 0 && s.skipped == 0);
        // The stale node fired, and fresh garbage was finalised once.
        CHECK(s.finalised[id.fresh] == 1);
        CHECK(s.count == 0 && !s.node_pending);
    }
    // Without the clear at zeniba_vm_ready(), the stale node runs __del__ of
    // the live object that took the first address and skips the second.
    rf_ids_t id;
    rf_t old = rf_run(false, false, &id);
    CHECK(old.finalised[id.reused] == 1 && old.live_finalised == 1);
    CHECK(old.skipped == 1);
}

int main(void) {
    test_plan();
    test_harvest();
    test_mark_overflow();
    test_departure();
    test_park_lockout();
    test_launch_gate();
    test_reset_finalisers();
    if (failures) {
        fprintf(stderr, "host_safepoint: %d failures\n", failures);
        return 1;
    }
    printf("host_safepoint: ok\n");
    return 0;
}

// SPDX-License-Identifier: Apache-2.0
//
// Host tests of firmware/net/queue.c (N11). run.sh builds this file with the
// queue under AddressSanitizer and UndefinedBehaviorSanitizer, under
// ThreadSanitizer, and plain, and builds planted mutants of queue.c that
// must fail a named case.
//
// The fake lock records whether it is held. The fake allocator can fail on
// demand and counts live allocations, so every case ends by checking that
// nothing leaked. ZN_QUEUE_MEMCPY points at a copy that fails if the lock is
// held, and alloc and release fail the same way.
#define _GNU_SOURCE
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void *test_copy(void *dst, const void *src, size_t n);
#define ZN_QUEUE_MEMCPY test_copy
#include "queue.c"

static const char *current;
static int failures;

static void fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    printf("FAIL %s: ", current);
    vprintf(fmt, ap);
    printf("\n");
    va_end(ap);
    failures++;
}

#define CHECK(cond)                                         \
    do {                                                    \
        if (!(cond)) {                                      \
            fail("line %d: %s", __LINE__, #cond);           \
            return;                                         \
        }                                                   \
    } while (0)

// The fake platform. held and the counters are atomics so the threaded case
// can share them; the single-threaded cases see plain values.
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static atomic_int held;
static atomic_int locks;
static atomic_int violations; // alloc, release or copy under the lock, or nesting
static atomic_int live;       // allocations not yet released
static atomic_int fail_alloc; // fail the next n allocations

static void t_lock(void *ctx) {
    (void)ctx;
    pthread_mutex_lock(&mutex);
    if (atomic_exchange(&held, 1)) {
        atomic_fetch_add(&violations, 1);
    }
    atomic_fetch_add(&locks, 1);
}

static void t_unlock(void *ctx) {
    (void)ctx;
    atomic_store(&held, 0);
    pthread_mutex_unlock(&mutex);
}

// held is set only by the thread that owns the mutex, so a thread that sees
// it set while it calls these hooks may be another thread's lock. Only the
// single-threaded cases check violations from these three.
static atomic_int threaded;

static void *t_alloc(void *ctx, size_t size) {
    (void)ctx;
    if (!atomic_load(&threaded) && atomic_load(&held)) {
        atomic_fetch_add(&violations, 1);
    }
    if (atomic_load(&fail_alloc) > 0) {
        atomic_fetch_sub(&fail_alloc, 1);
        return NULL;
    }
    void *p = malloc(size);
    if (p != NULL) {
        atomic_fetch_add(&live, 1);
    }
    return p;
}

static void t_release(void *ctx, void *ptr, size_t size) {
    (void)ctx;
    (void)size;
    if (!atomic_load(&threaded) && atomic_load(&held)) {
        atomic_fetch_add(&violations, 1);
    }
    free(ptr);
    atomic_fetch_sub(&live, 1);
}

void *test_copy(void *dst, const void *src, size_t n) {
    if (!atomic_load(&threaded) && atomic_load(&held)) {
        atomic_fetch_add(&violations, 1);
    }
    for (size_t i = 0; i < n; i++) {
        ((uint8_t *)dst)[i] = ((const uint8_t *)src)[i];
    }
    return dst;
}

static const zn_queue_ops_t ops = {t_lock, t_unlock, t_alloc, t_release, NULL};
static zn_queue_t q;

static void setup(const char *name) {
    current = name;
    atomic_store(&held, 0);
    atomic_store(&locks, 0);
    atomic_store(&violations, 0);
    atomic_store(&live, 0);
    atomic_store(&fail_alloc, 0);
    atomic_store(&threaded, 0);
    if (zn_queue_init(&q, &ops) != ZN_STATUS_OK) {
        fail("init");
    }
}

static zn_identity_t ident(uint16_t index, uint32_t sequence) {
    zn_identity_t id = {7, 3, 2, sequence, index, 1, 0};
    return id;
}

static zn_command_t cmd(uint16_t index, uint32_t sequence, uint32_t op, uint32_t len) {
    zn_command_t c;
    memset(&c, 0, sizeof(c));
    c.identity = ident(index, sequence);
    c.operation = op;
    c.length = len;
    c.kind = 2;
    return c;
}

static uint8_t pattern[ZN_QUEUE_MAX_BYTES + 1];

// Takes everything, frees command bytes, and counts what came out.
static void drain(int *commands, int *closes, int *stopped) {
    zn_queue_item_t it;
    while (zn_queue_take(&q, &it) == ZN_STATUS_OK) {
        if (it.kind == ZN_QUEUE_ITEM_COMMAND && commands) {
            (*commands)++;
        }
        if (it.kind == ZN_QUEUE_ITEM_CLOSE && closes) {
            (*closes)++;
        }
        if (it.kind == ZN_QUEUE_ITEM_STOPPED && stopped) {
            (*stopped)++;
        }
        zn_queue_done(&q, &it);
    }
}

// Every case ends here: nothing leaked and no hook ran under the lock.
static int clean(void) {
    drain(NULL, NULL, NULL);
    if (atomic_load(&live) != 0) {
        fail("%d allocations leaked", atomic_load(&live));
        return 0;
    }
    if (atomic_load(&violations) != 0) {
        fail("%d hook calls under the lock", atomic_load(&violations));
        return 0;
    }
    if (atomic_load(&held)) {
        fail("lock left held");
        return 0;
    }
    return 1;
}

static int open_id(uint16_t index, uint32_t sequence) {
    zn_identity_t id = ident(index, sequence);
    return zn_queue_open(&q, &id) == ZN_STATUS_OK;
}

static void case_order_and_bytes(void) {
    setup("commands come out in reserve order with their bytes");
    for (uint32_t op = 1; op <= 3; op++) {
        CHECK(open_id((uint16_t)op, 1));
        zn_command_t c = cmd((uint16_t)op, 1, op, op * 100);
        CHECK(zn_queue_submit(&q, &c, pattern + op) == ZN_STATUS_OK);
    }
    CHECK(atomic_load(&live) == 3);
    for (uint32_t op = 1; op <= 3; op++) {
        zn_queue_item_t it;
        CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
        CHECK(it.kind == ZN_QUEUE_ITEM_COMMAND);
        CHECK(it.command.operation == op && it.command.length == op * 100);
        CHECK(memcmp(it.bytes, pattern + op, op * 100) == 0);
        zn_queue_done(&q, &it);
    }
    zn_queue_item_t it;
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK);
    CHECK(clean());
}

static void case_invalid(void) {
    setup("invalid commands are refused and take nothing");
    CHECK(open_id(1, 1));
    CHECK(open_id(ZN_QUEUE_INDICES - 1, 1));
    zn_command_t c = cmd(1, 1, 1, 4);
    c.kind = 0;
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_INVALID);
    c = cmd(1, 1, 0, 4);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_INVALID);
    c = cmd(ZN_QUEUE_INDICES - 1, 1, 1, 4);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_OK);
    c = cmd(ZN_QUEUE_INDICES, 1, 1, 4);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_INVALID);
    c = cmd(1, 1, 1, 4);
    c.identity.reserved = 1;
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_INVALID);
    c = cmd(1, 1, 1, 4);
    CHECK(zn_queue_submit(&q, &c, NULL) == ZN_STATUS_INVALID);
    c = cmd(2, 1, 1, 4); // never opened
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_STALE);
    zn_identity_t bad = ident(ZN_QUEUE_INDICES, 1);
    CHECK(zn_queue_close(&q, &bad) == ZN_STATUS_INVALID);
    CHECK(zn_queue_open(&q, &bad) == ZN_STATUS_INVALID);
    zn_queue_ticket_t t = {0};
    CHECK(zn_queue_publish(&q, &t) == ZN_STATUS_INVALID);
    zn_queue_ops_t missing = ops;
    missing.alloc = NULL;
    zn_queue_t other;
    CHECK(zn_queue_init(&other, &missing) == ZN_STATUS_INVALID);
    int commands = 0;
    drain(&commands, NULL, NULL);
    CHECK(commands == 1);
    CHECK(clean());
}

static void case_length_limits(void) {
    setup("lengths 0, 511, 512 and 513");
    CHECK(open_id(1, 1));
    zn_command_t c = cmd(1, 1, 1, 0);
    CHECK(zn_queue_submit(&q, &c, NULL) == ZN_STATUS_OK);
    CHECK(atomic_load(&live) == 0);
    c = cmd(1, 1, 2, ZN_QUEUE_MAX_BYTES - 1);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_OK);
    c = cmd(1, 1, 3, ZN_QUEUE_MAX_BYTES);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_OK);
    c = cmd(1, 1, 4, ZN_QUEUE_MAX_BYTES + 1);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_INVALID);
    zn_queue_item_t it;
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
    CHECK(it.command.length == 0 && it.bytes == NULL);
    zn_queue_done(&q, &it);
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
    CHECK(memcmp(it.bytes, pattern, ZN_QUEUE_MAX_BYTES - 1) == 0);
    zn_queue_done(&q, &it);
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
    CHECK(memcmp(it.bytes, pattern, ZN_QUEUE_MAX_BYTES) == 0);
    zn_queue_done(&q, &it);
    CHECK(clean());
}

static void case_alloc_failure(void) {
    setup("allocation failure takes no descriptor");
    CHECK(open_id(1, 1));
    atomic_store(&fail_alloc, 1);
    zn_command_t c = cmd(1, 1, 1, 8);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_NO_SPACE);
    for (uint32_t op = 1; op <= ZN_QUEUE_DEPTH; op++) {
        c = cmd(1, 1, op, 8);
        CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_OK);
    }
    int commands = 0;
    drain(&commands, NULL, NULL);
    CHECK(commands == (int)ZN_QUEUE_DEPTH);
    CHECK(clean());
}

static void case_full(void) {
    setup("a full ring refuses, frees and still takes a close");
    CHECK(open_id(1, 1));
    CHECK(open_id(2, 1));
    for (uint32_t op = 1; op <= ZN_QUEUE_DEPTH; op++) {
        zn_command_t c = cmd(1, 1, op, 8);
        CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_OK);
    }
    zn_command_t c = cmd(2, 1, 99, 8);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_NO_SPACE);
    CHECK(atomic_load(&live) == (int)ZN_QUEUE_DEPTH);
    zn_identity_t id = ident(1, 1);
    CHECK(zn_queue_close(&q, &id) == ZN_STATUS_OK);
    zn_queue_item_t it;
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
    CHECK(it.kind == ZN_QUEUE_ITEM_CLOSE);
    CHECK(same_identity(&it.command.identity, &id));
    CHECK(atomic_load(&live) == 0);
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_OK);
    CHECK(clean());
}

static void case_abort_capacity(void) {
    setup("an abort frees its descriptor at once and keeps reserve order");
    CHECK(open_id(1, 1));
    zn_queue_ticket_t t[ZN_QUEUE_DEPTH];
    for (uint32_t n = 0; n < ZN_QUEUE_DEPTH; n++) {
        zn_command_t c = cmd(1, 1, n + 1, 4);
        CHECK(zn_queue_reserve(&q, &c, &t[n]) == ZN_STATUS_OK);
    }
    zn_command_t extra = cmd(1, 1, 100, 4);
    zn_queue_ticket_t x;
    CHECK(zn_queue_reserve(&q, &extra, &x) == ZN_STATUS_NO_SPACE);
    zn_queue_abort(&q, &t[0]); // the oldest
    CHECK(zn_queue_reserve(&q, &extra, &x) == ZN_STATUS_OK);
    zn_queue_abort(&q, &t[3]); // one in the middle
    zn_command_t extra2 = cmd(1, 1, 101, 4);
    zn_queue_ticket_t y;
    CHECK(zn_queue_reserve(&q, &extra2, &y) == ZN_STATUS_OK);
    // Publish newest first; reserve order still decides.
    CHECK(zn_queue_publish(&q, &y) == ZN_STATUS_OK);
    CHECK(zn_queue_publish(&q, &x) == ZN_STATUS_OK);
    zn_queue_item_t it;
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK); // t[1] holds them
    for (uint32_t n = ZN_QUEUE_DEPTH - 1; n >= 1; n--) {
        if (n != 3) {
            CHECK(zn_queue_publish(&q, &t[n]) == ZN_STATUS_OK);
        }
    }
    uint32_t want[] = {2, 3, 5, 6, 7, 8, 100, 101};
    for (unsigned n = 0; n < sizeof(want) / sizeof(want[0]); n++) {
        CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
        CHECK(it.kind == ZN_QUEUE_ITEM_COMMAND && it.command.operation == want[n]);
        zn_queue_done(&q, &it);
    }
    CHECK(clean());
}

static void case_close_drops(void) {
    setup("close drops only the closed identity's commands");
    CHECK(open_id(1, 1));
    CHECK(open_id(2, 1));
    zn_command_t a1 = cmd(1, 1, 1, 4), b = cmd(2, 1, 2, 4), a2 = cmd(1, 1, 3, 4);
    CHECK(zn_queue_submit(&q, &a1, pattern) == ZN_STATUS_OK);
    CHECK(zn_queue_submit(&q, &b, pattern) == ZN_STATUS_OK);
    CHECK(zn_queue_submit(&q, &a2, pattern) == ZN_STATUS_OK);
    zn_identity_t id = ident(1, 1);
    CHECK(zn_queue_close(&q, &id) == ZN_STATUS_OK);
    CHECK(zn_queue_close(&q, &id) == ZN_STATUS_OK);
    CHECK(zn_queue_submit(&q, &a1, pattern) == ZN_STATUS_CLOSED);
    zn_queue_item_t it;
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
    CHECK(it.kind == ZN_QUEUE_ITEM_CLOSE);
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
    CHECK(it.kind == ZN_QUEUE_ITEM_COMMAND && it.command.operation == 2);
    zn_queue_done(&q, &it);
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK);
    CHECK(clean());
}

static void case_close_order(void) {
    setup("closes come out lowest index first");
    uint16_t order[] = {9, 2, 31, 0, 5};
    for (unsigned n = 0; n < 5; n++) {
        CHECK(open_id(order[n], 1));
    }
    for (unsigned n = 0; n < 5; n++) {
        zn_identity_t id = ident(order[n], 1);
        CHECK(zn_queue_close(&q, &id) == ZN_STATUS_OK);
    }
    uint16_t want[] = {0, 2, 5, 9, 31};
    for (unsigned n = 0; n < 5; n++) {
        zn_queue_item_t it;
        CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
        CHECK(it.kind == ZN_QUEUE_ITEM_CLOSE && it.command.identity.index == want[n]);
    }
    CHECK(clean());
}

static void case_close_race(void) {
    setup("a close during a copy retires the index only after the copy");
    CHECK(open_id(1, 1));
    zn_command_t c = cmd(1, 1, 1, 16);
    zn_queue_ticket_t t;
    CHECK(zn_queue_reserve(&q, &c, &t) == ZN_STATUS_OK);
    zn_identity_t id = ident(1, 1);
    CHECK(zn_queue_close(&q, &id) == ZN_STATUS_OK);
    zn_queue_item_t it;
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK);
    // The index is not retired, so a new identity there is premature.
    zn_identity_t next = ident(1, 2);
    CHECK(zn_queue_open(&q, &next) == ZN_STATUS_BUSY);
    zn_command_t reuse = cmd(1, 2, 1, 4);
    CHECK(zn_queue_submit(&q, &reuse, pattern) == ZN_STATUS_STALE);
    CHECK(zn_queue_close(&q, &next) == ZN_STATUS_STALE);
    zn_queue_copy(&t, pattern);
    CHECK(zn_queue_publish(&q, &t) == ZN_STATUS_CLOSED);
    CHECK(atomic_load(&live) == 0);
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
    CHECK(it.kind == ZN_QUEUE_ITEM_CLOSE);
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK);
    CHECK(zn_queue_open(&q, &next) == ZN_STATUS_OK);
    CHECK(zn_queue_submit(&q, &reuse, pattern) == ZN_STATUS_OK);
    CHECK(clean());
}

// Old identity A (sequence 1) was retired; B (sequence 2) now lives at
// index 3. A late close of A must change nothing, whether it comes before
// or after B's own close, with or without B's descriptors outstanding.
static void stale_round(int outstanding, int stale_last) {
    zn_identity_t a = ident(3, 1), b = ident(3, 2);
    CHECK(zn_queue_open(&q, &a) == ZN_STATUS_OK);
    CHECK(zn_queue_close(&q, &a) == ZN_STATUS_OK);
    zn_queue_item_t it;
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK && it.kind == ZN_QUEUE_ITEM_CLOSE);
    CHECK(zn_queue_close(&q, &a) == ZN_STATUS_STALE); // A at an empty index
    CHECK(zn_queue_open(&q, &b) == ZN_STATUS_OK);
    zn_command_t stale_cmd = cmd(3, 1, 1, 4);
    CHECK(zn_queue_submit(&q, &stale_cmd, pattern) == ZN_STATUS_STALE);
    zn_queue_ticket_t t;
    zn_command_t c = cmd(3, 2, 7, 4);
    if (outstanding) {
        CHECK(zn_queue_reserve(&q, &c, &t) == ZN_STATUS_OK);
        CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_OK);
    }
    if (!stale_last) {
        CHECK(zn_queue_close(&q, &a) == ZN_STATUS_STALE);
        // A changed nothing: B still takes commands.
        CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_OK);
        CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK || it.kind == ZN_QUEUE_ITEM_COMMAND);
        zn_queue_done(&q, &it);
    }
    CHECK(zn_queue_close(&q, &b) == ZN_STATUS_OK);
    if (stale_last) {
        CHECK(zn_queue_close(&q, &a) == ZN_STATUS_STALE);
    }
    CHECK(zn_queue_close(&q, &b) == ZN_STATUS_OK);
    if (outstanding) {
        CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK); // t holds index 3
        zn_queue_copy(&t, pattern);
        CHECK(zn_queue_publish(&q, &t) == ZN_STATUS_CLOSED);
    }
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
    CHECK(it.kind == ZN_QUEUE_ITEM_CLOSE && same_identity(&it.command.identity, &b));
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK);
    CHECK(zn_queue_close(&q, &a) == ZN_STATUS_STALE);
    CHECK(zn_queue_close(&q, &b) == ZN_STATUS_STALE);
}

static void case_stale(void) {
    setup("a stale close at a reused index changes nothing");
    for (int outstanding = 0; outstanding < 2; outstanding++) {
        for (int stale_last = 0; stale_last < 2; stale_last++) {
            int before = failures;
            stale_round(outstanding, stale_last);
            CHECK(failures == before);
            CHECK(clean());
            setup("a stale close at a reused index changes nothing");
        }
    }
    CHECK(clean());
}

static void case_reserved_head(void) {
    setup("an unpublished head holds back later commands");
    CHECK(open_id(1, 1));
    CHECK(open_id(2, 1));
    zn_command_t c1 = cmd(1, 1, 1, 4), c2 = cmd(2, 1, 2, 4);
    zn_queue_ticket_t t;
    CHECK(zn_queue_reserve(&q, &c1, &t) == ZN_STATUS_OK);
    CHECK(zn_queue_submit(&q, &c2, pattern) == ZN_STATUS_OK);
    zn_queue_item_t it;
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK);
    zn_queue_abort(&q, &t);
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
    CHECK(it.command.operation == 2);
    zn_queue_done(&q, &it);
    zn_queue_abort(&q, &t); // a second abort does nothing
    CHECK(clean());
}

static void case_stop(void) {
    setup("stop refuses, closes, drops and reports STOPPED once");
    CHECK(open_id(1, 1));
    CHECK(open_id(3, 1));
    CHECK(open_id(4, 1));
    zn_command_t c = cmd(1, 1, 1, 4);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_OK);
    zn_queue_ticket_t t;
    CHECK(zn_queue_reserve(&q, &c, &t) == ZN_STATUS_OK);
    zn_identity_t id = ident(3, 1);
    CHECK(zn_queue_close(&q, &id) == ZN_STATUS_OK);
    zn_queue_stop(&q);
    zn_queue_stop(&q);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_CLOSED);
    zn_identity_t later = ident(5, 1);
    CHECK(zn_queue_open(&q, &later) == ZN_STATUS_CLOSED);
    int commands = 0, closes = 0, stopped = 0;
    drain(&commands, &closes, &stopped);
    CHECK(commands == 0 && closes == 2 && stopped == 0); // 3 and 4; 1 is held
    CHECK(atomic_load(&live) == 1); // the reservation still copies
    zn_queue_copy(&t, pattern);
    CHECK(zn_queue_publish(&q, &t) == ZN_STATUS_CLOSED);
    drain(&commands, &closes, &stopped);
    CHECK(commands == 0 && closes == 3 && stopped == 1);
    drain(&commands, &closes, &stopped);
    CHECK(stopped == 1);
    CHECK(clean());
}

// Two producers and the consumer. Each producer owns its index. Per round it
// opens a new sequence, submits a few commands, sends a stale close of the
// previous sequence, closes its own on the first try, and waits for the
// consumer to retire it. The consumer checks that no command of an identity
// comes after its CLOSE and that each close comes once, in order. A stop
// ends the run. Every wait is bounded.
#define RACE_PRODUCERS 2
#define RACE_ROUNDS 400
#define RACE_SPINS 200000000u

static atomic_uint retired[RACE_PRODUCERS]; // sequence last retired, per index
static atomic_int race_errors;

static void *producer(void *arg) {
    uint16_t index = (uint16_t)(uintptr_t)arg;
    unsigned seed = index + 1;
    for (uint32_t seq = 1; seq <= RACE_ROUNDS; seq++) {
        zn_identity_t id = ident(index, seq), old = ident(index, seq - 1);
        if (zn_queue_open(&q, &id) != ZN_STATUS_OK) {
            atomic_fetch_add(&race_errors, 1);
            return NULL;
        }
        unsigned n = (unsigned)rand_r(&seed) % 6;
        for (unsigned k = 0; k < n; k++) {
            zn_command_t c = cmd(index, seq, k + 1, (unsigned)rand_r(&seed) % 64);
            zn_queue_ticket_t t;
            if (zn_queue_reserve(&q, &c, &t) != ZN_STATUS_OK) {
                continue;
            }
            zn_queue_copy(&t, pattern);
            if (rand_r(&seed) % 8 == 0) {
                zn_queue_abort(&q, &t);
            } else {
                (void)zn_queue_publish(&q, &t);
            }
            if (k == 1 && zn_queue_close(&q, &old) != ZN_STATUS_STALE) {
                atomic_fetch_add(&race_errors, 1);
            }
        }
        if (zn_queue_close(&q, &id) != ZN_STATUS_OK || zn_queue_close(&q, &old) != ZN_STATUS_STALE) {
            atomic_fetch_add(&race_errors, 1);
            return NULL;
        }
        unsigned spins = 0;
        while (atomic_load(&retired[index]) != seq) {
            if (++spins == RACE_SPINS) {
                atomic_fetch_add(&race_errors, 1);
                return NULL;
            }
        }
    }
    return NULL;
}

static void *consumer(void *arg) {
    (void)arg;
    unsigned idle = 0;
    for (;;) {
        zn_queue_item_t it;
        if (zn_queue_take(&q, &it) != ZN_STATUS_OK) {
            if (++idle == RACE_SPINS) {
                atomic_fetch_add(&race_errors, 1);
                return NULL;
            }
            continue;
        }
        idle = 0;
        if (it.kind == ZN_QUEUE_ITEM_COMMAND) {
            unsigned i = it.command.identity.index;
            if (it.command.identity.sequence <= atomic_load(&retired[i])) {
                atomic_fetch_add(&race_errors, 1); // command after its close
            }
            zn_queue_done(&q, &it);
        } else if (it.kind == ZN_QUEUE_ITEM_CLOSE) {
            unsigned i = it.command.identity.index;
            if (it.command.identity.sequence != atomic_load(&retired[i]) + 1) {
                atomic_fetch_add(&race_errors, 1); // close twice or out of order
            }
            atomic_store(&retired[i], it.command.identity.sequence);
        } else {
            return NULL;
        }
    }
}

static void case_threads(void) {
    setup("producers, closes and the consumer race");
    atomic_store(&threaded, 1);
    atomic_store(&race_errors, 0);
    pthread_t p[RACE_PRODUCERS], cthread;
    for (unsigned i = 0; i < RACE_PRODUCERS; i++) {
        atomic_store(&retired[i], 0);
    }
    CHECK(pthread_create(&cthread, NULL, consumer, NULL) == 0);
    for (unsigned i = 0; i < RACE_PRODUCERS; i++) {
        CHECK(pthread_create(&p[i], NULL, producer, (void *)(uintptr_t)i) == 0);
    }
    for (unsigned i = 0; i < RACE_PRODUCERS; i++) {
        pthread_join(p[i], NULL);
    }
    zn_queue_stop(&q);
    pthread_join(cthread, NULL);
    CHECK(atomic_load(&race_errors) == 0);
    for (unsigned i = 0; i < RACE_PRODUCERS; i++) {
        CHECK(atomic_load(&retired[i]) == RACE_ROUNDS);
    }
    CHECK(atomic_load(&live) == 0);
    atomic_store(&threaded, 0);
    CHECK(clean());
}

int main(void) {
    // Unbuffered, so a run killed by a timeout still shows how far it got.
    setvbuf(stdout, NULL, _IONBF, 0);
    for (unsigned i = 0; i < sizeof(pattern); i++) {
        pattern[i] = (uint8_t)(i * 31u + 7u);
    }
    void (*cases[])(void) = {
        case_order_and_bytes, case_invalid,     case_length_limits, case_alloc_failure,
        case_full,            case_abort_capacity, case_close_drops, case_close_order,
        case_close_race,      case_stale,       case_reserved_head, case_stop,
        case_threads,
    };
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        int before = failures;
        cases[i]();
        if (failures == before) {
            printf("ok   %s\n", current);
        }
    }
    if (failures) {
        printf("queue tests: %d failed\n", failures);
        return 1;
    }
    printf("queue tests: ok\n");
    return 0;
}

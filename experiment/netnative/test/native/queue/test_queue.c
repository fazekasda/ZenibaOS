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

static void case_order_and_bytes(void) {
    setup("commands come out in publish order with their bytes");
    for (uint32_t op = 1; op <= 3; op++) {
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
    zn_identity_t bad = ident(ZN_QUEUE_INDICES, 1);
    CHECK(zn_queue_close(&q, &bad) == ZN_STATUS_INVALID);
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
    atomic_store(&fail_alloc, 1);
    zn_command_t c = cmd(1, 1, 1, 8);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_NO_SPACE);
    CHECK(q.count == 0);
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

static void case_close_drops(void) {
    setup("close drops only the closed identity's commands");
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

static void case_close_race(void) {
    setup("a close during a copy retires the index only after the copy");
    zn_command_t c = cmd(1, 1, 1, 16);
    zn_queue_ticket_t t;
    CHECK(zn_queue_reserve(&q, &c, &t) == ZN_STATUS_OK);
    zn_identity_t id = ident(1, 1);
    CHECK(zn_queue_close(&q, &id) == ZN_STATUS_OK);
    zn_queue_item_t it;
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK);
    // The index is not retired, so a new identity there is premature.
    zn_command_t reuse = cmd(1, 2, 1, 4);
    CHECK(zn_queue_submit(&q, &reuse, pattern) == ZN_STATUS_BUSY);
    zn_identity_t next = ident(1, 2);
    CHECK(zn_queue_close(&q, &next) == ZN_STATUS_BUSY);
    zn_queue_copy(&t, pattern);
    CHECK(zn_queue_publish(&q, &t) == ZN_STATUS_CLOSED);
    CHECK(atomic_load(&live) == 0);
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_OK);
    CHECK(it.kind == ZN_QUEUE_ITEM_CLOSE);
    CHECK(zn_queue_take(&q, &it) == ZN_STATUS_WOULD_BLOCK);
    CHECK(zn_queue_submit(&q, &reuse, pattern) == ZN_STATUS_OK);
    CHECK(clean());
}

static void case_reserved_head(void) {
    setup("an unpublished head holds back later commands");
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
    setup("stop refuses, drops and reports STOPPED once");
    zn_command_t c = cmd(1, 1, 1, 4);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_OK);
    zn_queue_ticket_t t;
    CHECK(zn_queue_reserve(&q, &c, &t) == ZN_STATUS_OK);
    zn_identity_t id = ident(3, 1);
    CHECK(zn_queue_close(&q, &id) == ZN_STATUS_OK);
    zn_queue_stop(&q);
    zn_queue_stop(&q);
    CHECK(zn_queue_submit(&q, &c, pattern) == ZN_STATUS_CLOSED);
    int commands = 0, closes = 0, stopped = 0;
    drain(&commands, &closes, &stopped);
    CHECK(commands == 0 && closes == 1 && stopped == 0);
    CHECK(atomic_load(&live) == 1); // the reservation still copies
    zn_queue_copy(&t, pattern);
    CHECK(zn_queue_publish(&q, &t) == ZN_STATUS_CLOSED);
    drain(&commands, &closes, &stopped);
    CHECK(commands == 0 && stopped == 1);
    drain(&commands, &closes, &stopped);
    CHECK(stopped == 1);
    CHECK(clean());
}

// Two producers, a closer and the consumer. Each producer owns its index
// and closes it after a random number of submits, then waits for the
// consumer to retire it and starts the next sequence. The consumer checks
// that no command of an identity comes after its CLOSE and that each close
// comes once. A stop ends the run.
#define RACE_PRODUCERS 2
#define RACE_ROUNDS 400

static atomic_uint retired[RACE_PRODUCERS]; // sequence last retired, per index
static atomic_int race_done;

static void *producer(void *arg) {
    uint16_t index = (uint16_t)(uintptr_t)arg;
    unsigned seed = index + 1;
    for (uint32_t seq = 1; seq <= RACE_ROUNDS; seq++) {
        unsigned n = (unsigned)rand_r(&seed) % 6;
        for (unsigned k = 0; k < n; k++) {
            zn_command_t c = cmd(index, seq, k + 1, (unsigned)rand_r(&seed) % 64);
            zn_queue_ticket_t t;
            zn_status_t s = zn_queue_reserve(&q, &c, &t);
            if (s != ZN_STATUS_OK) {
                continue;
            }
            zn_queue_copy(&t, pattern);
            if (rand_r(&seed) % 8 == 0) {
                zn_queue_abort(&q, &t);
            } else {
                (void)zn_queue_publish(&q, &t);
            }
        }
        zn_identity_t id = ident(index, seq);
        while (zn_queue_close(&q, &id) != ZN_STATUS_OK) {
        }
        while (atomic_load(&retired[index]) != seq) {
        }
    }
    return NULL;
}

static void *consumer(void *arg) {
    (void)arg;
    int stopped = 0;
    while (!stopped) {
        zn_queue_item_t it;
        if (zn_queue_take(&q, &it) != ZN_STATUS_OK) {
            continue;
        }
        if (it.kind == ZN_QUEUE_ITEM_COMMAND) {
            unsigned i = it.command.identity.index;
            if (it.command.identity.sequence <= atomic_load(&retired[i])) {
                atomic_fetch_add(&race_done, 1000); // command after its close
            }
            zn_queue_done(&q, &it);
        } else if (it.kind == ZN_QUEUE_ITEM_CLOSE) {
            unsigned i = it.command.identity.index;
            if (it.command.identity.sequence != atomic_load(&retired[i]) + 1) {
                atomic_fetch_add(&race_done, 1000); // close twice or out of order
            }
            atomic_store(&retired[i], it.command.identity.sequence);
        } else {
            stopped = 1;
        }
    }
    return NULL;
}

static void case_threads(void) {
    setup("producers, closes and the consumer race");
    atomic_store(&threaded, 1);
    atomic_store(&race_done, 0);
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
    CHECK(atomic_load(&race_done) == 0);
    for (unsigned i = 0; i < RACE_PRODUCERS; i++) {
        CHECK(atomic_load(&retired[i]) == RACE_ROUNDS);
    }
    CHECK(atomic_load(&live) == 0);
    atomic_store(&threaded, 0);
    CHECK(clean());
}

int main(void) {
    for (unsigned i = 0; i < sizeof(pattern); i++) {
        pattern[i] = (uint8_t)(i * 31u + 7u);
    }
    void (*cases[])(void) = {
        case_order_and_bytes, case_invalid, case_length_limits, case_alloc_failure,
        case_full,            case_close_drops, case_close_race, case_reserved_head,
        case_stop,            case_threads,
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

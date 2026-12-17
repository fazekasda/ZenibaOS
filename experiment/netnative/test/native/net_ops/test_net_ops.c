// SPDX-License-Identifier: Apache-2.0
//
// N12: host tests for firmware/runtime/zeniba_net_ops.c, linked with the
// real operation table firmware/runtime/zeniba_ops.c. Each case prints
// "ok   <name>" or "FAIL <name>: <check>"; run.sh names cases in mutants.

#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "zeniba_net_ops.h"
#include "zeniba_ops.h"

static pthread_mutex_t zo_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t zno_mutex = PTHREAD_MUTEX_INITIALIZER;
// Lock nesting probe: the two locks must never be held together.
static __thread int held_zo, held_zno;
static int nested;

uint32_t zo_port_lock(void) {
    pthread_mutex_lock(&zo_mutex);
    held_zo = 1;
    if (held_zno) {
        __atomic_store_n(&nested, 1, __ATOMIC_SEQ_CST);
    }
    return 0;
}
void zo_port_unlock(uint32_t s) {
    (void)s;
    held_zo = 0;
    pthread_mutex_unlock(&zo_mutex);
}
// Test-only interleaving: when armed, the given zno lock acquisition of
// this thread first runs `lock_hook` without any lock held.
static __thread int lock_countdown;
static __thread void (*lock_hook)(void);

uint32_t zno_port_lock(void) {
    if (lock_hook != NULL && --lock_countdown == 0) {
        void (*fn)(void) = lock_hook;
        lock_hook = NULL;
        fn();
    }
    pthread_mutex_lock(&zno_mutex);
    held_zno = 1;
    if (held_zo) {
        __atomic_store_n(&nested, 1, __ATOMIC_SEQ_CST);
    }
    return 0;
}
void zno_port_unlock(uint32_t s) {
    (void)s;
    held_zno = 0;
    pthread_mutex_unlock(&zno_mutex);
}

static const char *current;
static int failed_case, failures;
#define CHECK(c)                                                       \
    do {                                                               \
        if (!(c) && !failed_case) {                                    \
            printf("FAIL %s: line %d: %s\n", current, __LINE__, #c);   \
            failed_case = 1;                                           \
        }                                                              \
    } while (0)

static zn_identity_t ident(uint8_t slot, uint32_t gen, uint16_t index, uint32_t seq) {
    zn_identity_t id;
    memset(&id, 0, sizeof(id));
    id.vm_epoch = 7;
    id.generation = gen;
    id.interface_epoch = 3;
    id.sequence = seq;
    id.index = index;
    id.slot = slot;
    return id;
}

static void other_hook(uint32_t handle, uint8_t kind, void *ctx);
static void zno_install_again(void) {
    zno_install(); // re-registers the multiplexer; hooks stay added once
}

static void fresh(void) {
    zo_reset();
    zno_reset();
    nested = 0;
}

// What the runtime does for one dispatcher turn: take a ready operation,
// "post" it, and deliver it. Returns the delivered handle or 0.
static uint32_t dispatch(uint8_t slot) {
    uint32_t gen, h;
    if (!zo_next_ready(slot, 0, &gen, &h)) {
        return 0;
    }
    uint8_t kind;
    if (zo_deliver(h, slot, gen, 0, &kind) != ZO_OK) {
        return 0;
    }
    return h;
}

static uint32_t open_watch(uint8_t slot, uint32_t gen) {
    uint32_t h = 0;
    CHECK(zno_reserve_watch(slot, gen, &h) == ZN_STATUS_OK);
    CHECK(zno_watch(slot, gen, h) == ZN_STATUS_OK);
    return h;
}

static void case_coalescing(void) {
    fresh();
    zn_identity_t a = ident(0, 5, 1, 1), b = ident(0, 5, 2, 1);
    CHECK(zno_track(&a) == ZN_STATUS_OK && zno_track(&b) == ZN_STATUS_OK);
    uint32_t h = open_watch(0, 5);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_OK);
    CHECK(zno_ready(&a, 2) == ZN_STATUS_OK);
    CHECK(zno_ready(&b, 4) == ZN_STATUS_OK);
    CHECK(zno_stats().signals == 1 && zno_stats().coalesced == 2);
    CHECK(dispatch(0) == h);
    CHECK(dispatch(0) == 0); // one event for three reports
    zno_event_t ev[4];
    CHECK(zno_take(0, 5, ev, 4) == 2);
    CHECK(ev[0].identity.index == 1 && ev[0].bits == 3);
    CHECK(ev[1].identity.index == 2 && ev[1].bits == 4);
    CHECK(zno_take(0, 5, ev, 4) == 0);
    CHECK(dispatch(0) == 0);
}

static void case_ack_race(void) {
    fresh();
    zn_identity_t a = ident(1, 9, 4, 2);
    CHECK(zno_track(&a) == ZN_STATUS_OK);
    uint32_t h = open_watch(1, 9);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_OK);
    CHECK(dispatch(1) == h);
    // Arrives while the guest callback runs, before it takes.
    CHECK(zno_ready(&a, 8) == ZN_STATUS_OK);
    CHECK(zno_stats().signals == 1);
    zno_event_t ev[2];
    CHECK(zno_take(1, 9, ev, 2) == 1 && ev[0].bits == 9);
    CHECK(dispatch(1) == 0);
    // Arrives after the acknowledgement: a new signal.
    CHECK(zno_ready(&a, 2) == ZN_STATUS_OK);
    CHECK(zno_stats().signals == 2);
    CHECK(dispatch(1) == h);
    CHECK(zno_take(1, 9, ev, 2) == 1 && ev[0].bits == 2);
}

static void case_batch_rearms(void) {
    fresh();
    uint32_t h = open_watch(0, 5);
    for (uint16_t i = 0; i < 3; ++i) {
        zn_identity_t id = ident(0, 5, i, 1);
        CHECK(zno_track(&id) == ZN_STATUS_OK);
        CHECK(zno_ready(&id, 1) == ZN_STATUS_OK);
    }
    CHECK(dispatch(0) == h);
    zno_event_t ev[2];
    CHECK(zno_take(0, 5, ev, 2) == 2);
    // Remaining work rearms the callback.
    CHECK(dispatch(0) == h);
    CHECK(zno_take(0, 5, ev, 2) == 1 && ev[0].identity.index == 2);
    CHECK(dispatch(0) == 0);
}

static void case_full_queue_retry(void) {
    fresh();
    zn_identity_t a = ident(0, 5, 0, 1);
    CHECK(zno_track(&a) == ZN_STATUS_OK);
    uint32_t h = open_watch(0, 5);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_OK);
    uint32_t gen, got;
    CHECK(zo_next_ready(0, 0, &gen, &got) && got == h);
    zo_unpost(got); // the supervisor event queue was full
    CHECK(zno_ready(&a, 2) == ZN_STATUS_OK);
    CHECK(zno_stats().signals == 1);
    CHECK(dispatch(0) == h);
    zno_event_t ev[1];
    CHECK(zno_take(0, 5, ev, 1) == 1 && ev[0].bits == 3);
}

static void case_stale_signal(void) {
    fresh();
    zn_identity_t a = ident(0, 5, 0, 1);
    CHECK(zno_track(&a) == ZN_STATUS_OK);
    uint32_t h = open_watch(0, 5);
    // The guest cancelled the operation without unwatching.
    CHECK(zo_close(h, 0, 5) == ZO_OK);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_OK);
    CHECK(zno_stats().stale_released == 1);
    CHECK(!zno_watching(0, 5, NULL));
    // The bits stay for polling, and a new watch is signalled at once.
    uint32_t h2 = open_watch(0, 5);
    CHECK(zno_stats().signals == 2);
    CHECK(dispatch(0) == h2);
    zno_event_t ev[1];
    CHECK(zno_take(0, 5, ev, 1) == 1 && ev[0].bits == 1);
}

static int other_hook_calls;
static void other_hook(uint32_t handle, uint8_t kind, void *ctx) {
    (void)handle;
    (void)kind;
    (void)ctx;
    other_hook_calls++;
}

static void case_unrelated_cancel(void) {
    fresh();
    zn_identity_t a = ident(0, 5, 0, 1);
    CHECK(zno_track(&a) == ZN_STATUS_OK);
    uint32_t h = open_watch(0, 5);
    uint32_t timer, ipc, native, w1;
    CHECK(zo_open(0, 5, ZO_KIND_TIMER, &timer) == ZO_OK);
    CHECK(zo_open(0, 5, ZO_KIND_IPC_REQUEST, &ipc) == ZO_OK);
    CHECK(zo_open(0, 5, ZO_KIND_NATIVE, &native) == ZO_OK);
    CHECK(zo_open(1, 6, ZO_KIND_NATIVE, &w1) == ZO_OK);
    // Hooks called with unrelated handles, as a stop or cancel would.
    zno_cancelled(timer, ZO_KIND_TIMER, NULL);
    zno_cancelled(ipc, ZO_KIND_IPC_REQUEST, NULL);
    zno_cancelled(native, ZO_KIND_NATIVE, NULL);
    zno_cancelled(h, ZO_KIND_TIMER, NULL); // right handle, wrong kind
    // A stop of the other slot through the registered multiplexer.
    other_hook_calls = 0;
    CHECK(zo_stop_slot(1) == 1);
    CHECK(other_hook_calls == 1);
    CHECK(zno_stats().cancelled == 0);
    CHECK(zno_watching(0, 5, NULL));
    CHECK(zno_ready(&a, 1) == ZN_STATUS_OK);
    CHECK(dispatch(0) == h);
    // Now the owner's own stop: every user sees each handle, the watch is
    // only marked, and nothing is signalled afterwards.
    CHECK(zo_stop_slot(0) == 4);
    CHECK(other_hook_calls == 5);
    CHECK(zno_stats().cancelled == 1);
    CHECK(!zno_watching(0, 5, NULL));
    uint32_t sig = zno_stats().signals;
    zno_event_t ev[1];
    CHECK(zno_take(0, 5, ev, 1) == 1);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_OK);
    CHECK(zno_stats().signals == sig);
    CHECK(nested == 0);
}

static void case_identity(void) {
    fresh();
    zn_identity_t a = ident(0, 5, 3, 1), old = ident(0, 5, 3, 0), other_epoch = a;
    other_epoch.interface_epoch++;
    CHECK(zno_track(&a) == ZN_STATUS_OK);
    CHECK(zno_track(&a) == ZN_STATUS_OK);
    CHECK(zno_track(&old) == ZN_STATUS_BUSY);
    CHECK(zno_ready(&old, 1) == ZN_STATUS_STALE);
    CHECK(zno_ready(&other_epoch, 1) == ZN_STATUS_STALE);
    CHECK(zno_untrack(&old) == ZN_STATUS_STALE);
    CHECK(zno_ready(&a, 0) == ZN_STATUS_INVALID);
    zn_identity_t bad = a;
    bad.reserved = 1;
    CHECK(zno_track(&bad) == ZN_STATUS_INVALID);
    bad = a;
    bad.index = ZNO_RESOURCES;
    CHECK(zno_ready(&bad, 1) == ZN_STATUS_INVALID);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_OK);
    CHECK(zno_untrack(&a) == ZN_STATUS_OK);
    zno_event_t ev[1];
    CHECK(zno_take(0, 5, ev, 1) == 0);
    CHECK(zno_stats().stale_reports == 2);
    // Another owner's bits never reach this one.
    zn_identity_t b = ident(0, 6, 4, 1);
    CHECK(zno_track(&b) == ZN_STATUS_OK && zno_ready(&b, 1) == ZN_STATUS_OK);
    CHECK(zno_take(0, 5, ev, 1) == 0);
}

static void case_one_watch(void) {
    fresh();
    uint32_t h = open_watch(0, 5), h2, t;
    CHECK(zno_reserve_watch(0, 5, &h2) == ZN_STATUS_BUSY);
    CHECK(zno_watch(0, 5, h) == ZN_STATUS_BUSY);
    CHECK(zno_watch(0, 6, h) == ZN_STATUS_INVALID); // not that owner's
    CHECK(zno_unwatch(0, 6, h) == ZN_STATUS_STALE);
    CHECK(zno_unwatch(0, 5, h) == ZN_STATUS_OK);
    CHECK(zo_close(h, 0, 5) == ZO_OK);
    CHECK(zo_count(0) == 0);
    h2 = open_watch(0, 5);
    // A replacement instance replaces the old generation's watch.
    CHECK(zno_reserve_watch(0, 8, &t) == ZN_STATUS_OK);
    CHECK(zno_watch(0, 8, t) == ZN_STATUS_OK);
    CHECK(!zno_watching(0, 5, NULL) && zno_watching(0, 8, NULL));
    CHECK(zno_unwatch(0, 5, h2) == ZN_STATUS_STALE);
    // A reservation given up leaves nothing behind.
    uint32_t r;
    CHECK(zno_reserve_watch(1, 2, &r) == ZN_STATUS_OK);
    CHECK(zno_unwatch(1, 2, r) == ZN_STATUS_OK && zo_close(r, 1, 2) == ZO_OK);
    CHECK(zo_count(1) == 0 && !zno_watching(1, 2, NULL));
}

// Review of 0a32b2a: a reservation closed without zno_unwatch(), or ended
// by zo_shutdown(), made the owner permanently BUSY.
static void case_reclaim(void) {
    fresh();
    zn_identity_t a = ident(0, 5, 0, 1);
    CHECK(zno_track(&a) == ZN_STATUS_OK && zno_ready(&a, 4) == ZN_STATUS_OK);
    uint32_t h, h2;
    CHECK(zno_reserve_watch(0, 5, &h) == ZN_STATUS_OK);
    CHECK(zo_close(h, 0, 5) == ZO_OK); // rooting failed, no unwatch
    CHECK(zno_reserve_watch(0, 5, &h2) == ZN_STATUS_OK);
    CHECK(zno_stats().reclaimed == 1);
    CHECK(zno_watch(0, 5, h) == ZN_STATUS_INVALID);
    CHECK(zno_watch(0, 5, h2) == ZN_STATUS_OK);
    // No pending bits were lost: the new watch is signalled for them.
    CHECK(dispatch(0) == h2);
    zno_event_t ev[1];
    CHECK(zno_take(0, 5, ev, 1) == 1 && ev[0].bits == 4);
    // A live watch closed without unwatch is reclaimed the same way.
    CHECK(zo_close(h2, 0, 5) == ZO_OK);
    uint32_t h3;
    CHECK(zno_reserve_watch(0, 5, &h3) == ZN_STATUS_OK);
    CHECK(zno_stats().reclaimed == 2);
    // A live reservation still blocks.
    uint32_t h4;
    CHECK(zno_reserve_watch(0, 5, &h4) == ZN_STATUS_BUSY);
    CHECK(zo_count(0) == 1);
    CHECK(nested == 0);
}

// The hook marks a reservation cancelled, and a shutdown and reset with
// the hook unregistered still leave the owner free to reserve again.
static void case_reserved_cancel(void) {
    fresh();
    uint32_t h, h2;
    CHECK(zno_reserve_watch(1, 1, &h) == ZN_STATUS_OK);
    CHECK(zo_stop_slot(1) == 1);
    CHECK(zno_stats().cancelled == 1);
    CHECK(zno_watch(1, 1, h) == ZN_STATUS_INVALID);
    CHECK(zno_reserve_watch(1, 1, &h2) == ZN_STATUS_OK);
    CHECK(zno_stats().reclaimed == 0); // freed by the hook, not reclaimed
    // zo_shutdown() then zo_reset() without the hook: the record is dead.
    zo_set_cancel_hook(NULL, NULL);
    zo_shutdown();
    zo_reset();
    zno_install_again();
    CHECK(zno_reserve_watch(1, 1, &h) == ZN_STATUS_OK);
    CHECK(zno_stats().reclaimed == 1);
    CHECK(zno_watch(1, 1, h) == ZN_STATUS_OK);
    // With the hook: shutdown marks the live watch, and a retry works.
    zo_shutdown();
    zo_reset();
    CHECK(zno_stats().cancelled == 2);
    CHECK(zno_reserve_watch(1, 1, &h2) == ZN_STATUS_OK);
    CHECK(zno_stats().reclaimed == 1);
}

// A competing reservation of the same owner completes between the first
// reservation's zo_open() and its final locked check: the second zno lock
// acquisition of zno_reserve_watch() on a free owner. The competitor wins,
// the first call returns BUSY and closes the handle it opened.
static uint32_t competitor;
static zn_status_t competitor_rc;
static void compete(void) {
    competitor_rc = zno_reserve_watch(0, 9, &competitor);
}

static void case_reserve_interleaved(void) {
    fresh();
    competitor = 0;
    competitor_rc = ZN_STATUS_INVALID;
    lock_hook = compete;
    lock_countdown = 2;
    uint32_t loser = 0;
    CHECK(zno_reserve_watch(0, 9, &loser) == ZN_STATUS_BUSY);
    CHECK(lock_hook == NULL); // the interleaving ran
    CHECK(competitor_rc == ZN_STATUS_OK);
    CHECK(loser == 0); // no handle written on BUSY
    // The winner is retained and is the only live operation of the slot.
    CHECK(zo_count(0) == 1 && zo_live(competitor, 0, 9));
    CHECK(zno_watch(0, 9, competitor) == ZN_STATUS_OK);
    uint32_t w = 0;
    CHECK(zno_watching(0, 9, &w) && w == competitor);
    CHECK(nested == 0);
}

// Reservations of one owner race on two threads with closes that skip the
// unwatch. At most one live watch handle exists at any time, and the
// owner is never left BUSY with nothing live.
#define RACE_ROUNDS 5000
static int holders;
static void *reserver(void *arg) {
    (void)arg;
    for (int i = 0; i < RACE_ROUNDS; ++i) {
        uint32_t h;
        if (zno_reserve_watch(0, 9, &h) == ZN_STATUS_OK) {
            if (__atomic_add_fetch(&holders, 1, __ATOMIC_SEQ_CST) > 1) {
                __atomic_store_n(&nested, 2, __ATOMIC_SEQ_CST);
            }
            __atomic_sub_fetch(&holders, 1, __ATOMIC_SEQ_CST);
            if (i % 2) {
                zno_unwatch(0, 9, h);
            }
            zo_close(h, 0, 9);
        }
    }
    return NULL;
}

static void case_reserve_race(void) {
    fresh();
    pthread_t t1, t2;
    pthread_create(&t1, NULL, reserver, NULL);
    pthread_create(&t2, NULL, reserver, NULL);
    pthread_join(t1, NULL);
    pthread_join(t2, NULL);
    CHECK(nested == 0);
    CHECK(zo_count(0) == 0);
    uint32_t h;
    CHECK(zno_reserve_watch(0, 9, &h) == ZN_STATUS_OK);
}

// Reviewer reproduction on #122 at 73ceb8f: a live IPC request handle was
// accepted as a watch, and zno_ready() completed it through zo_next_ready()
// and zo_deliver() without any reply. Timers and IPC handles are refused,
// even with bits pending, and nothing becomes ready.
static void case_foreign_kinds(void) {
    fresh();
    zn_identity_t a = ident(0, 5, 0, 1);
    CHECK(zno_track(&a) == ZN_STATUS_OK);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_OK);
    uint32_t hs[4];
    const uint8_t kinds[4] = {ZO_KIND_IPC_REQUEST, ZO_KIND_IPC_SERVICE, ZO_KIND_TIMER, ZO_KIND_NATIVE};
    for (int i = 0; i < 4; ++i) {
        CHECK(zo_open(0, 5, kinds[i], &hs[i]) == ZO_OK);
        CHECK(zno_watch(0, 5, hs[i]) == ZN_STATUS_INVALID);
        CHECK(!zno_watching(0, 5, NULL));
    }
    // With a reservation in place, a foreign handle is still refused and
    // does not activate it.
    uint32_t r;
    CHECK(zno_reserve_watch(0, 5, &r) == ZN_STATUS_OK);
    for (int i = 0; i < 4; ++i) {
        CHECK(zno_watch(0, 5, hs[i]) == ZN_STATUS_INVALID);
        CHECK(!zno_watching(0, 5, NULL));
    }
    // A reserved handle closed before zno_watch() is refused too.
    CHECK(zo_close(r, 0, 5) == ZO_OK);
    CHECK(zno_watch(0, 5, r) == ZN_STATUS_INVALID);
    CHECK(!zno_watching(0, 5, NULL));
    CHECK(zno_unwatch(0, 5, r) == ZN_STATUS_OK);
    CHECK(zno_ready(&a, 2) == ZN_STATUS_OK);
    CHECK(zno_stats().signals == 0);
    uint32_t gen, got;
    CHECK(!zo_next_ready(0, 0, &gen, &got));
    // The slot is not occupied: a real watch can still be reserved and is
    // signalled for the pending bits.
    uint32_t h = open_watch(0, 5);
    CHECK(dispatch(0) == h);
    zno_event_t ev[1];
    CHECK(zno_take(0, 5, ev, 1) == 1 && ev[0].bits == 3);
}

static void case_polling(void) {
    fresh();
    zn_identity_t a = ident(1, 2, 31, 4);
    CHECK(zno_track(&a) == ZN_STATUS_OK);
    CHECK(zno_ready(&a, 16) == ZN_STATUS_OK);
    CHECK(zno_stats().signals == 0);
    zno_event_t ev[1];
    CHECK(zno_take(1, 2, ev, 1) == 1 && ev[0].bits == 16 && ev[0].identity.sequence == 4);
}

// Core 0 reports on one thread while the dispatcher delivers and takes on
// another. Every report must reach a take: no lost wakeup.
#define ROUNDS 20000
static zn_identity_t race_id;
static volatile int producer_done;
static void *producer(void *arg) {
    (void)arg;
    for (int i = 0; i < ROUNDS; ++i) {
        zno_ready(&race_id, 1u << (i % 8));
    }
    __atomic_store_n(&producer_done, 1, __ATOMIC_SEQ_CST);
    return NULL;
}

static void case_threads(void) {
    fresh();
    race_id = ident(0, 5, 7, 1);
    CHECK(zno_track(&race_id) == ZN_STATUS_OK);
    uint32_t h = open_watch(0, 5);
    producer_done = 0;
    pthread_t t;
    pthread_create(&t, NULL, producer, NULL);
    uint32_t taken = 0;
    zno_event_t ev[1];
    for (;;) {
        int done = __atomic_load_n(&producer_done, __ATOMIC_SEQ_CST);
        if (dispatch(0) == h) {
            taken += zno_take(0, 5, ev, 1);
        } else if (done) {
            break;
        }
    }
    pthread_join(t, NULL);
    // After the last report and the final take nothing is left behind.
    CHECK(zno_take(0, 5, ev, 1) == 0);
    CHECK(taken >= 1);
    CHECK(nested == 0);
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    zno_install();
    zno_hook_add(other_hook, NULL);
    struct {
        const char *name;
        void (*fn)(void);
    } cases[] = {
        {"three reports coalesce into one signal", case_coalescing},
        {"a report during dispatch is taken, a later one signals again", case_ack_race},
        {"a partial take rearms the watch", case_batch_rearms},
        {"a full event queue retries and keeps the bits", case_full_queue_retry},
        {"a stale signal releases the watch and keeps the bits", case_stale_signal},
        {"unrelated timer, IPC and native cancels leave the watch", case_unrelated_cancel},
        {"stale identities change nothing", case_identity},
        {"one watch per owner", case_one_watch},
        {"IPC and timer handles are refused as watches", case_foreign_kinds},
        {"a dead reservation or watch is reclaimed", case_reclaim},
        {"a cancelled reservation frees the owner, also across reset", case_reserved_cancel},
        {"an interleaved reservation keeps the winner", case_reserve_interleaved},
        {"racing reservations keep one live watch", case_reserve_race},
        {"polling works without a watch", case_polling},
        {"concurrent reports and takes lose no wakeup", case_threads},
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); ++i) {
        current = cases[i].name;
        failed_case = 0;
        cases[i].fn();
        if (failed_case) {
            failures++;
        } else {
            printf("ok   %s\n", current);
        }
    }
    if (failures) {
        return 1;
    }
    printf("net ops cases: ok\n");
    return 0;
}

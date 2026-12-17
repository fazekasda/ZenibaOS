// SPDX-License-Identifier: Apache-2.0
//
// N13: host tests for firmware/runtime/zeniba_net_life.c, linked with the
// real firmware/runtime/zeniba_ops.c and zeniba_net_ops.c. A fake service
// stands for core 0, and the rt_* functions below repeat the order of the
// calls that experiment/netnative/patches/n13-runtime-net-life.patch adds to
// zeniba_runtime.c; run.sh checks that order in the patched file. Each case
// prints "ok   <name>" or "FAIL <name>: <check>"; run.sh names cases in
// mutants.

#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "zeniba_net_life.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"

static pthread_mutex_t zo_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t zno_mutex = PTHREAD_MUTEX_INITIALIZER;
// Lock probes: the two locks never nest, and no service hook runs with one.
static __thread int held_zo, held_zno;
static int nested, hook_locked;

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
// Test-only interleaving: when armed, the given zno lock acquisition of this
// thread first runs `lock_hook` without any lock held.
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

// ---- the fake service (core 0) ----
//
// Each resource owns a block standing for storage on the MicroPython heap.
// cancel only marks it aborted; poll() is core 0's next pass and releases
// aborted ones. reap releases at once. A stopped peer never answers, so its
// resource ends only through cancel and poll, or reap.

#define F_NONE 0
#define F_LIVE 1
#define F_ABORTED 2

typedef struct {
    zn_identity_t id;
    unsigned char *heap_block;
    int state;
    int peer_stopped;
} fres_t;

static pthread_mutex_t svc_mutex = PTHREAD_MUTEX_INITIALIZER;
static fres_t svc[ZNL_RESOURCES];
static int cancels, reaps, release_in_reap;
static uint32_t next_sequence = 1;

static void svc_free(fres_t *f) {
    free(f->heap_block);
    memset(f, 0, sizeof(*f));
}

static void svc_cancel(void *ctx, const zn_identity_t *id) {
    (void)ctx;
    if (held_zo || held_zno) {
        __atomic_store_n(&hook_locked, 1, __ATOMIC_SEQ_CST);
    }
    pthread_mutex_lock(&svc_mutex);
    fres_t *f = &svc[id->index];
    if (f->state == F_LIVE && f->id.sequence == id->sequence) {
        f->state = F_ABORTED;
    }
    __atomic_add_fetch(&cancels, 1, __ATOMIC_SEQ_CST);
    pthread_mutex_unlock(&svc_mutex);
}

static void svc_reap(void *ctx, const zn_identity_t *id) {
    (void)ctx;
    if (held_zo || held_zno) {
        __atomic_store_n(&hook_locked, 1, __ATOMIC_SEQ_CST);
    }
    pthread_mutex_lock(&svc_mutex);
    fres_t *f = &svc[id->index];
    if (f->state != F_NONE && f->id.sequence == id->sequence) {
        svc_free(f);
    }
    reaps++;
    pthread_mutex_unlock(&svc_mutex);
    if (release_in_reap) {
        znl_released(id);
    }
}

// Core 0's pass: releases aborted resources and confirms each.
static int poll(void) {
    zn_identity_t done[ZNL_RESOURCES];
    int n = 0;
    pthread_mutex_lock(&svc_mutex);
    for (uint32_t i = 0; i < ZNL_RESOURCES; ++i) {
        if (svc[i].state == F_ABORTED) {
            done[n++] = svc[i].id;
            svc_free(&svc[i]);
        }
    }
    pthread_mutex_unlock(&svc_mutex);
    for (int i = 0; i < n; ++i) {
        znl_released(&done[i]);
    }
    return n;
}

static int svc_held(void) {
    int n = 0;
    pthread_mutex_lock(&svc_mutex);
    for (uint32_t i = 0; i < ZNL_RESOURCES; ++i) {
        n += svc[i].state != F_NONE;
    }
    pthread_mutex_unlock(&svc_mutex);
    return n;
}

// The binding's open: the service creates the resource, then registers it.
static zn_status_t create(uint8_t slot, uint32_t gen, uint16_t index, zn_identity_t *out) {
    zn_identity_t id;
    memset(&id, 0, sizeof(id));
    id.vm_epoch = znl_epoch();
    id.generation = gen;
    id.interface_epoch = 3;
    id.sequence = __atomic_fetch_add(&next_sequence, 1, __ATOMIC_SEQ_CST);
    id.index = index;
    id.slot = slot;
    pthread_mutex_lock(&svc_mutex);
    fres_t *f = &svc[index];
    if (f->state != F_NONE) {
        pthread_mutex_unlock(&svc_mutex);
        if (out != NULL) {
            *out = id;
        }
        return ZN_STATUS_BUSY;
    }
    f->id = id;
    f->heap_block = malloc(64);
    f->state = F_LIVE;
    pthread_mutex_unlock(&svc_mutex);
    zn_status_t rc = znl_open(&id);
    if (rc != ZN_STATUS_OK && rc != ZN_STATUS_CANCELLED) {
        // Not registered: the service drops it itself.
        pthread_mutex_lock(&svc_mutex);
        if (f->state != F_NONE && f->id.sequence == id.sequence) {
            svc_free(f);
        }
        pthread_mutex_unlock(&svc_mutex);
    }
    if (out != NULL) {
        *out = id;
    }
    return rc;
}

// ---- the runtime order the patch adds ----

static int swept;

static void rt_teardown(uint8_t slot) {
    zo_stop_slot(slot);
    znl_stop_slot(slot);
}

static void rt_launch(uint8_t slot, uint32_t gen) {
    if (zo_count(slot) != 0 || znl_held(slot) != 0) {
        rt_teardown(slot);
    }
    znl_begin(slot, gen);
}

// gc_sweep_all(): the old heap goes. Nothing of the native service may still
// point into it, and no record may still name an old resource.
static void sweep(void) {
    CHECK(svc_held() == 0);
    CHECK(znl_clean());
    swept++;
}

// A soft reset as main.c runs it, then the next VM's init(). `poll` is never
// called: nothing on core 0 runs between these steps.
static void rt_soft_reset(void) {
    zo_shutdown(); // zeniba_soft_reset_begin()
    znl_reset();
    zo_shutdown(); // __wrap_mp_thread_deinit() -> vm_roots_clear()
    znl_reset();
    sweep();       // gc_sweep_all()
    zo_shutdown(); // zeniba_vm_ready() -> vm_roots_clear()
    znl_reset();
    zo_reset();    // zeniba_init()
    znl_reset();
}

static int other_calls;
static void other_hook(uint32_t handle, uint8_t kind, void *ctx) {
    (void)handle;
    (void)kind;
    (void)ctx;
    __atomic_add_fetch(&other_calls, 1, __ATOMIC_SEQ_CST);
}

static const znl_ops_t service_ops = {svc_cancel, svc_reap, NULL};

static void fresh(void) {
    zo_reset();
    znl_bind(&service_ops);
    znl_reset();
    pthread_mutex_lock(&svc_mutex);
    for (uint32_t i = 0; i < ZNL_RESOURCES; ++i) {
        if (svc[i].state != F_NONE) {
            svc_free(&svc[i]);
        }
    }
    pthread_mutex_unlock(&svc_mutex);
    cancels = reaps = release_in_reap = 0;
    other_calls = 0;
    nested = hook_locked = 0;
    swept = 0;
}

static uint32_t watch(uint8_t slot, uint32_t gen) {
    uint32_t h = 0;
    CHECK(zno_reserve_watch(slot, gen, &h) == ZN_STATUS_OK);
    CHECK(zno_watch(slot, gen, h) == ZN_STATUS_OK);
    return h;
}

static int locks_clean(void) {
    return !nested && !hook_locked;
}

// ---- cases ----

static void case_stop_all(void) {
    fresh();
    rt_launch(0, 5);
    rt_launch(1, 9);
    watch(0, 5);
    zn_identity_t a, b, c, other;
    CHECK(create(0, 5, 1, &a) == ZN_STATUS_OK);
    CHECK(create(0, 5, 2, &b) == ZN_STATUS_OK);
    CHECK(create(0, 5, 7, &c) == ZN_STATUS_OK);
    CHECK(create(1, 9, 3, &other) == ZN_STATUS_OK);
    CHECK(zno_ready(&b, 4) == ZN_STATUS_OK);
    rt_teardown(0);
    CHECK(cancels == 3);
    CHECK(other_calls == 1); // the multiplexer still reaches other users
    CHECK(!zno_watching(0, 5, NULL));
    CHECK(znl_held(0) == 3); // closing until core 0 confirms
    CHECK(znl_held(1) == 1);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_STALE);
    CHECK(zno_ready(&b, 1) == ZN_STATUS_STALE);
    CHECK(zno_ready(&other, 1) == ZN_STATUS_OK);
    zno_event_t ev[4];
    CHECK(zno_take(0, 5, ev, 4) == 0);
    CHECK(poll() == 3);
    CHECK(znl_held(0) == 0);
    CHECK(znl_held(1) == 1);
    CHECK(svc[3].state == F_LIVE);
    CHECK(locks_clean());
}

static void case_unwatched(void) {
    fresh();
    rt_launch(0, 5);
    zn_identity_t a, b;
    CHECK(create(0, 5, 0, &a) == ZN_STATUS_OK);
    CHECK(create(0, 5, 31, &b) == ZN_STATUS_OK);
    CHECK(zno_ready(&a, 2) == ZN_STATUS_OK);
    CHECK(zo_count(0) == 0); // no operation handle at all
    rt_teardown(0);
    CHECK(cancels == 2);
    CHECK(svc[0].state == F_ABORTED && svc[31].state == F_ABORTED);
    CHECK(poll() == 2);
    CHECK(znl_held(ZO_SLOTS) == 0);
    CHECK(svc_held() == 0);
    CHECK(locks_clean());
}

static void case_deferred(void) {
    fresh();
    rt_launch(0, 5);
    zn_identity_t a, n;
    CHECK(create(0, 5, 4, &a) == ZN_STATUS_OK);
    rt_teardown(0);
    rt_launch(0, 6);
    // Core 0 still holds index 4: the new instance cannot have it.
    zn_identity_t id = a;
    id.generation = 6;
    id.sequence = a.sequence + 100;
    CHECK(znl_open(&id) == ZN_STATUS_BUSY);
    CHECK(znl_held(0) == 1);
    CHECK(poll() == 1);
    CHECK(create(0, 6, 4, &n) == ZN_STATUS_OK);
    CHECK(znl_held(0) == 1);
    CHECK(locks_clean());
}

static void case_stopped_peer_reset(void) {
    fresh();
    rt_launch(0, 5);
    rt_launch(1, 2);
    uint32_t h = watch(0, 5);
    (void)h;
    zn_identity_t a, b, c;
    CHECK(create(0, 5, 1, &a) == ZN_STATUS_OK);
    CHECK(create(0, 5, 2, &b) == ZN_STATUS_OK);
    CHECK(create(1, 2, 3, &c) == ZN_STATUS_OK);
    svc[1].peer_stopped = 1; // the remote end went silent
    CHECK(zno_ready(&b, 8) == ZN_STATUS_OK);
    // Close of one, stop of the owner: both closing, and core 0 never polls
    // again.
    CHECK(znl_close(&b) == ZN_STATUS_OK);
    rt_teardown(0);
    CHECK(znl_held(0) == 2);
    CHECK(svc_held() == 3);
    uint32_t e = znl_epoch();
    uint32_t reaped = znl_stats().reaped;
    rt_soft_reset();
    CHECK(swept == 1);
    CHECK(reaps == 3); // two closing and one open, reaped at the first call
    CHECK(svc_held() == 0);
    CHECK(znl_clean());
    CHECK(znl_epoch() != e);
    CHECK(znl_stats().reaped - reaped == 3);
    CHECK(locks_clean());
}

static void case_late(void) {
    fresh();
    rt_launch(0, 5);
    zn_identity_t a, old;
    CHECK(create(0, 5, 1, &a) == ZN_STATUS_OK);
    rt_teardown(0);
    // A late open of the stopped instance.
    CHECK(create(0, 5, 2, &old) == ZN_STATUS_STALE);
    CHECK(svc[2].state == F_NONE);
    CHECK(znl_close(&a) == ZN_STATUS_STALE); // already closing
    rt_soft_reset();
    // Old identities after the reset.
    CHECK(znl_released(&a) == ZN_STATUS_STALE);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_STALE);
    rt_launch(0, 5); // even the same generation number in the new VM
    zn_identity_t again = a;
    CHECK(znl_open(&again) == ZN_STATUS_STALE);
    again.vm_epoch = znl_epoch();
    CHECK(znl_open(&again) == ZN_STATUS_OK);
    // A previous generation in the same VM.
    zn_identity_t prev = again;
    prev.index = 9;
    prev.generation = 4;
    CHECK(znl_open(&prev) == ZN_STATUS_STALE);
    // Wrong identity at a closing index.
    CHECK(znl_close(&again) == ZN_STATUS_OK);
    zn_identity_t wrong = again;
    wrong.sequence++;
    CHECK(znl_released(&wrong) == ZN_STATUS_STALE);
    CHECK(znl_held(0) == 1);
    wrong = again;
    wrong.interface_epoch++;
    CHECK(znl_released(&wrong) == ZN_STATUS_STALE);
    CHECK(znl_released(&again) == ZN_STATUS_OK);
    CHECK(znl_released(&again) == ZN_STATUS_STALE);
    zn_identity_t bad = again;
    bad.reserved = 1;
    CHECK(znl_open(&bad) == ZN_STATUS_INVALID);
    bad = again;
    bad.index = ZNL_RESOURCES;
    CHECK(znl_open(&bad) == ZN_STATUS_INVALID);
    CHECK(znl_begin(ZO_SLOTS, 1) == ZN_STATUS_INVALID);
    CHECK(znl_begin(0, 0) == ZN_STATUS_INVALID);
    CHECK(locks_clean());
}

static void case_unrelated(void) {
    fresh();
    rt_launch(0, 5);
    rt_launch(1, 9);
    uint32_t h = watch(0, 5);
    zn_identity_t a;
    CHECK(create(0, 5, 1, &a) == ZN_STATUS_OK);
    uint32_t t0 = 0, t1 = 0;
    CHECK(zo_open(0, 5, ZO_KIND_TIMER, &t0) == ZO_OK);
    CHECK(zo_open(1, 9, ZO_KIND_TIMER, &t1) == ZO_OK);
    CHECK(zo_close(t0, 0, 5) == ZO_OK);
    rt_teardown(1);           // the other slot
    CHECK(zno_unwatch(0, 5, h) == ZN_STATUS_OK);
    CHECK(zo_close(h, 0, 5) == ZO_OK); // the owner drops its watch
    CHECK(cancels == 0);
    CHECK(znl_held(0) == 1);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_OK);
    zno_event_t ev[2];
    CHECK(zno_take(0, 5, ev, 2) == 1);
    CHECK(locks_clean());
}

static void case_close(void) {
    fresh();
    rt_launch(0, 5);
    watch(0, 5);
    zn_identity_t a, b;
    CHECK(create(0, 5, 1, &a) == ZN_STATUS_OK);
    CHECK(create(0, 5, 2, &b) == ZN_STATUS_OK);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_OK);
    CHECK(zno_ready(&b, 2) == ZN_STATUS_OK);
    CHECK(znl_close(&a) == ZN_STATUS_OK);
    CHECK(cancels == 1);
    zno_event_t ev[4];
    CHECK(zno_take(0, 5, ev, 4) == 1);
    CHECK(ev[0].identity.index == 2);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_STALE);
    CHECK(znl_held(0) == 2);
    CHECK(poll() == 1);
    CHECK(znl_held(0) == 1);
    CHECK(locks_clean());
}

static void case_launch_leftover(void) {
    fresh();
    rt_launch(0, 5);
    zn_identity_t a;
    CHECK(create(0, 5, 1, &a) == ZN_STATUS_OK);
    // No Stop reached this slot; the next Launch finds the resource.
    rt_launch(0, 6);
    CHECK(cancels == 1);
    CHECK(svc[1].state == F_ABORTED);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_STALE);
    CHECK(poll() == 1);
    CHECK(znl_held(0) == 0);
    CHECK(locks_clean());
}

static void case_release_in_reap(void) {
    fresh();
    rt_launch(0, 5);
    zn_identity_t a, b;
    CHECK(create(0, 5, 1, &a) == ZN_STATUS_OK);
    CHECK(create(0, 5, 2, &b) == ZN_STATUS_OK);
    CHECK(znl_close(&a) == ZN_STATUS_OK);
    release_in_reap = 1;
    CHECK(znl_reset() == 2);
    CHECK(znl_clean());
    CHECK(svc_held() == 0);
    CHECK(locks_clean());
}

static void stop_slot0(void) {
    rt_teardown(0);
}

static void case_open_race(void) {
    fresh();
    rt_launch(0, 5);
    zn_identity_t a;
    // Lock acquisitions: znl_epoch() in create(), the record in znl_open(),
    // then zno_track(). The stop runs before the third.
    lock_countdown = 3;
    lock_hook = stop_slot0;
    CHECK(create(0, 5, 1, &a) == ZN_STATUS_CANCELLED);
    CHECK(lock_hook == NULL);
    CHECK(cancels == 1);
    CHECK(zno_ready(&a, 1) == ZN_STATUS_STALE);
    CHECK(poll() == 1);
    CHECK(znl_held(0) == 0);
    CHECK(zno_empty());
    CHECK(locks_clean());
}

static void case_epoch(void) {
    fresh();
    uint32_t seen[8];
    for (int i = 0; i < 8; ++i) {
        seen[i] = znl_epoch();
        CHECK(seen[i] != 0);
        for (int j = 0; j < i; ++j) {
            CHECK(seen[j] != seen[i]);
        }
        znl_reset();
    }
    CHECK(locks_clean());
}

// Two threads: the dispatcher opens, closes and stops; core 0 reports
// readiness and releases. Then a reset with no poll leaves nothing.
static volatile int run_core0;

static void *core0(void *arg) {
    (void)arg;
    while (__atomic_load_n(&run_core0, __ATOMIC_SEQ_CST)) {
        pthread_mutex_lock(&svc_mutex);
        zn_identity_t live[ZNL_RESOURCES];
        int n = 0;
        for (uint32_t i = 0; i < ZNL_RESOURCES; ++i) {
            if (svc[i].state == F_LIVE) {
                live[n++] = svc[i].id;
            }
        }
        pthread_mutex_unlock(&svc_mutex);
        for (int i = 0; i < n; ++i) {
            zno_ready(&live[i], 1);
        }
        poll();
    }
    return NULL;
}

static void case_threads(void) {
    fresh();
    run_core0 = 1;
    pthread_t t;
    pthread_create(&t, NULL, core0, NULL);
    uint32_t gen = 1;
    for (int round = 0; round < 300; ++round) {
        rt_launch(0, gen);
        zn_identity_t ids[6];
        for (uint16_t i = 0; i < 6; ++i) {
            create(0, gen, (uint16_t)(i * 5), &ids[i]);
        }
        znl_close(&ids[round % 6]);
        zno_event_t ev[8];
        zno_take(0, gen, ev, 8);
        rt_teardown(0);
        gen++;
    }
    __atomic_store_n(&run_core0, 0, __ATOMIC_SEQ_CST);
    pthread_join(t, NULL);
    rt_soft_reset();
    CHECK(swept == 1);
    CHECK(svc_held() == 0);
    CHECK(znl_clean());
    CHECK(locks_clean());
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    zno_install();
    zno_hook_add(other_hook, NULL);
    struct {
        const char *name;
        void (*fn)(void);
    } cases[] = {
        {"a stop cancels every resource of the slot", case_stop_all},
        {"resources without a watch are cancelled", case_unwatched},
        {"a closing index waits for core 0", case_deferred},
        {"a stopped peer and a reset with no poll leave nothing before the sweep", case_stopped_peer_reset},
        {"late calls of a stopped instance or an old VM change nothing", case_late},
        {"unrelated cancels and closes leave resources alone", case_unrelated},
        {"a close drops pending readiness and waits for core 0", case_close},
        {"a launch over leftovers cancels them", case_launch_leftover},
        {"a release from inside reap is accepted", case_release_in_reap},
        {"a stop during an open cancels it", case_open_race},
        {"every reset gives a new nonzero epoch", case_epoch},
        {"concurrent stops and core 0 passes leave nothing after a reset", case_threads},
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
    printf("net life cases: ok\n");
    return 0;
}

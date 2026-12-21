// SPDX-License-Identifier: Apache-2.0
//
// N88 host test: the core 0 dispatch (firmware/runtime/znet_radio_dispatch.c)
// with a real core 1 thread and a real core 0 thread. The adapter's table is a
// fake that records which core ran each call. The dispatch source is included
// so the scenarios can read its mailbox.
//
// usage: dispatch_test <scenario>   (built with ZRD_WAIT_MS=50 and
// ZRD_TAKEN_WAIT_MS=50, see run.sh)
//
// N90: the cross-core scenarios pause a core 1 caller at a named point (the
// ZRD_HOOK seam of znet_radio_dispatch.h) and let core 0 run its steps in between,
// so every interleaving is chosen by the test, not by timing.

#include <pthread.h>
#include <semaphore.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

// ---- the interleaving seam ------------------------------------------------------
// A core 1 caller reaching the armed point pauses until the test releases it. The
// point is armed from core 0 (the test thread) while the caller is paused or not
// yet started. Only core 1 pauses, so core 0 never blocks in the seam.

static _Thread_local uint32_t tls_core; // the core of the calling thread

static sem_t hk_reached; // posted when a caller pauses
static sem_t hk_go;      // posted by core 0 to release it
static const char *hk_point;
static int hk_skip;
static atomic_bool hk_armed;

static void hook_at(const char *point) {
    if (!atomic_load(&hk_armed) || tls_core != 1 || strcmp(point, hk_point) != 0) {
        return;
    }
    if (hk_skip-- > 0) {
        return;
    }
    atomic_store(&hk_armed, false);
    sem_post(&hk_reached);
    sem_wait(&hk_go);
}

#define ZRD_HOOK(point) hook_at(point)
#include "radio_rules.h" // the adapter header names its event type
#include "../../../../../firmware/runtime/znet_radio_dispatch.c"

// ---- seams ---------------------------------------------------------------------

uint32_t zrb_core(void) {
    return tls_core;
}

uint32_t zrb_now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000u + (uint32_t)ts.tv_nsec / 1000000u);
}

// The runtime is initialised unless a scenario says otherwise.
static bool ready_flag = true;

bool zrb_ready(void) {
    return ready_flag;
}

// ---- fake adapter table ------------------------------------------------------------

static struct {
    bool bound;
    int calls;        // adapter calls of all kinds
    int ran_on[2];    // calls per core that ran them
    int last_core;    // core of the last call
    int claims, releases, switches, configures, clients, caps, holders, owners, forces, resets;
    uint8_t slot;
    uint32_t generation, cap;
    int takeover;
    char ssid[40];
    size_t ssid_len;
    uint8_t cause;
    int32_t result;   // returned by the calls that return a status
} A;

static void note(void) {
    A.calls++;
    A.last_core = (int)tls_core;
    A.ran_on[tls_core ? 1 : 0]++;
}

// A claim can be held inside the adapter until the test posts the gate: core 0 is
// then "in the adapter" while core 1 gives up waiting for its answer.
static sem_t gate;
static bool gate_armed;

static int f_claim(void *ctx, uint8_t slot, uint32_t generation, int takeover, znr_grant_t *out,
    int *fresh) {
    (void)ctx;
    note();
    if (gate_armed) {
        gate_armed = false;
        sem_wait(&gate);
    }
    A.claims++;
    A.slot = slot;
    A.generation = generation;
    A.takeover = takeover;
    out->slot = slot;
    out->generation = generation + 1u;
    out->sequence = 7;
    *fresh = 1;
    return A.result;
}

static int f_release(void *ctx, const znr_grant_t *grant) {
    (void)ctx;
    note();
    A.releases++;
    A.generation = grant->generation;
    return A.result;
}

static int f_switch(void *ctx, const znr_grant_t *grant, const znr_target_t *target) {
    (void)ctx;
    (void)grant;
    note();
    A.switches++;
    A.ssid_len = target->ssid_len;
    memcpy(A.ssid, target->ssid, target->ssid_len);
    A.ssid[target->ssid_len] = 0;
    return A.result;
}

static int f_configure(void *ctx, const znr_grant_t *grant, const znr_config_t *config) {
    (void)ctx;
    (void)grant;
    (void)config;
    note();
    A.configures++;
    return A.result;
}

static int f_clients(void *ctx, const znr_grant_t *grant, uint8_t macs[][6], uint32_t cap) {
    (void)ctx;
    (void)grant;
    note();
    A.clients++;
    A.cap = cap;
    for (uint32_t i = 0; i < cap && i < 3; i++) {
        memset(macs[i], (int)(0x10 + i), 6);
    }
    return 3; // more than the caller has room for when cap is small
}

static void f_capabilities(void *ctx, znr_caps_t *out) {
    (void)ctx;
    note();
    A.caps++;
    memset(out, 0, sizeof *out);
    out->flags = ZNR_CAP_STATION | ZNR_CAP_CLIENT_LIST;
    out->max_clients = 4;
}

static int f_holder(void *ctx, znr_grant_t *out) {
    (void)ctx;
    note();
    A.holders++;
    out->slot = 2;
    out->generation = 9;
    return 1;
}

static void f_owner_stopped(void *ctx, uint8_t slot, uint32_t generation) {
    (void)ctx;
    note();
    A.owners++;
    A.slot = slot;
    A.generation = generation;
}

static void f_force_stop(void *ctx, uint8_t cause) {
    (void)ctx;
    note();
    A.forces++;
    A.cause = cause;
}

static void f_reset(void *ctx) {
    (void)ctx;
    note();
    A.resets++;
}

static const znr_service_t fake_table = {
    .claim = f_claim,
    .release = f_release,
    .switch_to = f_switch,
    .configure = f_configure,
    .clients = f_clients,
    .capabilities = f_capabilities,
    .holder = f_holder,
    .owner_stopped = f_owner_stopped,
    .force_stop = f_force_stop,
    .reset = f_reset,
};

const znr_service_t *znr_radio_service_table(void) {
    return A.bound ? &fake_table : NULL;
}

// ---- helpers ----------------------------------------------------------------------

static void check(bool ok, const char *what) {
    if (!ok) {
        fprintf(stderr, "FAIL %s\n", what);
        exit(1);
    }
}

static atomic_bool c1_done;

// Core 0 serves while the core 1 thread runs its calls.
static void serve_until_done(void) {
    while (!atomic_load(&c1_done)) {
        znr_radio_dispatch_poll();
    }
    znr_radio_dispatch_poll();
}

typedef void (*c1_body_t)(void);
static c1_body_t c1_body;

static void *core1_main(void *arg) {
    (void)arg;
    tls_core = 1;
    c1_body();
    atomic_store(&c1_done, true);
    return NULL;
}

// Runs the body on core 1 while this thread serves as core 0.
static void run_on_core1(c1_body_t body) {
    c1_body = body;
    atomic_store(&c1_done, false);
    pthread_t t;
    check(pthread_create(&t, NULL, core1_main, NULL) == 0, "thread created");
    serve_until_done();
    check(pthread_join(t, NULL) == 0, "thread joined");
}

static void fresh_fake(int32_t result) {
    memset(&A, 0, sizeof A);
    A.bound = true;
    A.result = result;
}

static const znr_service_t *table(void) {
    return znr_radio_dispatch_table();
}

// ---- core 1 bodies ----------------------------------------------------------------

static int c1_claim_rc, c1_claim_fresh;
static znr_grant_t c1_grant;

static void body_claim_served(void) {
    int fresh = 0;
    c1_claim_rc = table()->claim(NULL, 3, 40, 1, &c1_grant, &fresh);
    c1_claim_fresh = fresh;
}

static void body_switch_served(void) {
    znr_grant_t g = {2, 0, 5, 6};
    znr_target_t t;
    memset(&t, 0, sizeof t);
    t.kind = ZNR_TARGET_STATION;
    t.has_ssid = 1;
    t.ssid_len = 4;
    memcpy(t.ssid, "home", 4);
    t.has_key = 1;
    t.key_len = 8;
    memcpy(t.key, "password", 8);
    c1_claim_rc = table()->switch_to(NULL, &g, &t);
    // The caller's copy of the key is its own; the mailbox must hold none.
    check(memcmp(M.call.target.key, "\0\0\0\0\0\0\0\0", 8) == 0, "mailbox key wiped after the call");
}

static uint8_t c1_macs[ZNR_CLIENTS_MAX][6];
static int c1_clients_rc;

static void body_clients_capped(void) {
    znr_grant_t g = {1, 0, 1, 1};
    c1_clients_rc = table()->clients(NULL, &g, c1_macs, 100);
}

static znr_caps_t c1_caps;
static znr_grant_t c1_holder;
static int c1_holder_rc;

static void body_caps_holder(void) {
    table()->capabilities(NULL, &c1_caps);
    c1_holder_rc = table()->holder(NULL, &c1_holder);
}

static void body_void_ops(void) {
    table()->reset(NULL);
    table()->owner_stopped(NULL, 4, 11);
    table()->force_stop(NULL, 2);
}

static void body_many(void) {
    for (uint32_t i = 0; i < 1000; i++) {
        int fresh = 0;
        znr_grant_t g;
        int rc = table()->claim(NULL, (uint8_t)(i & 7u), i + 100u, 0, &g, &fresh);
        check(rc == 0, "claim answered");
        check(g.generation == i + 101u, "answer belongs to its own call");
    }
}

// Posts a claim and never polls: the wait ends with BUSY.
static int c1_timeout_rc;

static void body_timeout_claim(void) {
    int fresh = 0;
    znr_grant_t g;
    c1_timeout_rc = table()->claim(NULL, 1, 1, 0, &g, &fresh);
}

static int c1_second_rc;
static uint32_t c1_second_gen;

static void body_second_after_timeout(void) {
    int fresh = 0;
    znr_grant_t g;
    c1_second_rc = table()->claim(NULL, 6, 77, 0, &g, &fresh);
    c1_second_gen = g.generation;
}

static int c1_drop_rc;
static void body_drop_wait(void) {
    int fresh = 0;
    znr_grant_t g;
    c1_drop_rc = table()->claim(NULL, 1, 1, 0, &g, &fresh);
}

static int c1_unbound_rc;
static int c1_release_rc;
static void body_release_served(void) {
    znr_grant_t g = {1, 0, 1, 1};
    c1_release_rc = table()->release(NULL, &g);
}

static void body_unbound(void) {
    int fresh = 0;
    znr_grant_t g;
    c1_unbound_rc = table()->claim(NULL, 1, 1, 0, &g, &fresh);
}

// ---- scenarios ----------------------------------------------------------------------

static void s_direct_on_core0(void) {
    fresh_fake(0);
    tls_core = 0;
    int fresh = 0;
    znr_grant_t g;
    check(table()->claim(NULL, 5, 9, 0, &g, &fresh) == 0, "direct claim");
    check(A.ran_on[0] == 1 && A.ran_on[1] == 0, "direct call ran on core 0");
    check(g.generation == 10 && fresh == 1, "direct answer");
    check(znr_radio_dispatch_stats().direct == 1 && znr_radio_dispatch_stats().posted == 0,
        "no post for a core 0 call");
    puts("ok   direct call on core 0 runs at once");
}

static void s_core1_served_on_core0(void) {
    fresh_fake(0);
    tls_core = 0;
    run_on_core1(body_claim_served);
    check(c1_claim_rc == 0 && c1_claim_fresh == 1, "core 1 got the claim answer");
    check(c1_grant.generation == 41 && c1_grant.sequence == 7, "core 1 got the grant");
    check(A.calls == 1 && A.ran_on[0] == 1 && A.ran_on[1] == 0, "the adapter ran on core 0 only");
    check(A.claims == 1 && A.slot == 3 && A.takeover == 1, "arguments arrived intact");
    check(znr_radio_dispatch_stats().served == 1, "one served call");
    puts("ok   core 1 claim is carried to core 0 and answered");
}

static void s_switch_target_wiped(void) {
    fresh_fake(0);
    tls_core = 0;
    run_on_core1(body_switch_served);
    check(c1_claim_rc == 0, "switch answered");
    check(A.ran_on[0] == 1 && A.ran_on[1] == 0, "switch ran on core 0");
    check(A.ssid_len == 4 && memcmp(A.ssid, "home", 4) == 0, "switch target arrived");
    check(memcmp(M.call.target.ssid, "\0\0\0\0", 4) == 0, "mailbox SSID wiped");
    puts("ok   switch target reaches core 0 and the mailbox keeps no copy");
}

static void s_clients_capped(void) {
    fresh_fake(0);
    tls_core = 0;
    run_on_core1(body_clients_capped);
    check(A.cap == ZNR_CLIENTS_MAX, "client count capped at ZNR_CLIENTS_MAX");
    check(c1_clients_rc == 3, "client count returned");
    check(c1_macs[0][0] == 0x10 && c1_macs[2][5] == 0x12, "client MACs copied back");
    puts("ok   client list is bounded and copied back");
}

static void s_caps_and_holder(void) {
    fresh_fake(0);
    tls_core = 0;
    run_on_core1(body_caps_holder);
    check(c1_caps.max_clients == 4 && (c1_caps.flags & ZNR_CAP_STATION), "capabilities copied back");
    check(c1_holder_rc == 1 && c1_holder.slot == 2 && c1_holder.generation == 9, "holder copied back");
    check(A.ran_on[0] == 2 && A.ran_on[1] == 0, "both ran on core 0");
    puts("ok   capabilities and holder are answered from core 0");
}

static void s_void_ops(void) {
    fresh_fake(0);
    tls_core = 0;
    run_on_core1(body_void_ops);
    check(A.resets == 1 && A.owners == 1 && A.forces == 1, "void calls all ran");
    check(A.ran_on[0] == 3 && A.ran_on[1] == 0, "void calls ran on core 0");
    check(A.cause == 2 && A.slot == 4 && A.generation == 11, "void call arguments arrived");
    puts("ok   reset, owner stop and force stop are carried to core 0");
}

static void s_many_in_order(void) {
    fresh_fake(0);
    tls_core = 0;
    run_on_core1(body_many);
    check(A.claims == 1000, "every call ran once");
    check(znr_radio_dispatch_stats().stale == 0, "no stale answer");
    check(znr_radio_dispatch_stats().timeouts == 0, "no call timed out");
    puts("ok   1000 sequential calls each get their own answer");
}

// A call that core 0 never polls ends with BUSY, and the adapter never sees it.
static void s_timeout_never_runs(void) {
    fresh_fake(0);
    tls_core = 0;
    // Core 1 waits alone; core 0 does not poll until the wait is over.
    c1_body = body_timeout_claim;
    pthread_t t;
    check(pthread_create(&t, NULL, core1_main, NULL) == 0, "thread created");
    check(pthread_join(t, NULL) == 0, "thread joined");
    check(c1_timeout_rc == ZNR_E_BUSY, "timed out call answers BUSY");
    znr_radio_dispatch_poll(); // now core 0 looks: nothing is posted
    check(A.calls == 0, "abandoned call never ran");
    check(znr_radio_dispatch_stats().timeouts == 1 && znr_radio_dispatch_stats().served == 0,
        "one timeout, nothing served");
    puts("ok   a call core 0 does not take in time ends BUSY and never runs late");
}

// After an abandoned call, the next call is answered with its own result.
static void s_replacement_after_timeout(void) {
    fresh_fake(0);
    tls_core = 0;
    c1_body = body_timeout_claim;
    pthread_t t;
    check(pthread_create(&t, NULL, core1_main, NULL) == 0, "thread created");
    check(pthread_join(t, NULL) == 0, "thread joined");
    check(c1_timeout_rc == ZNR_E_BUSY, "first call timed out");
    run_on_core1(body_second_after_timeout);
    check(c1_second_rc == 0 && c1_second_gen == 78, "second call answered with its own call");
    check(A.claims == 1 && A.slot == 6, "only the second call ran");
    check(znr_radio_dispatch_stats().stale == 0, "no stale answer kept");
    puts("ok   a call after an abandoned one gets its own answer");
}

// Core 0 drops a posted call before taking it: core 1 sees the drop, nothing runs.
static void s_drop_pending(void) {
    fresh_fake(0);
    tls_core = 0;
    c1_body = body_drop_wait;
    pthread_t t;
    check(pthread_create(&t, NULL, core1_main, NULL) == 0, "thread created");
    // Spin until core 1 has posted, then drop well inside its 50 ms wait.
    while (atomic_load_explicit(&M.state, memory_order_acquire) != ST_POSTED) {
        ZRD_RELAX();
    }
    check(znr_radio_dispatch_drop(), "posted call dropped");
    check(pthread_join(t, NULL) == 0, "thread joined");
    check(c1_drop_rc == ZNR_E_BUSY, "dropped call answers BUSY");
    znr_radio_dispatch_poll();
    check(A.calls == 0, "dropped call never ran");
    check(znr_radio_dispatch_stats().dropped == 1, "one drop counted");
    puts("ok   a posted call dropped by core 0 answers BUSY and never runs");
}

// The table is not bound yet: the call is served and refused, nothing runs.
static void s_unbound_refused(void) {
    fresh_fake(0);
    A.bound = false;
    tls_core = 0;
    run_on_core1(body_unbound);
    check(c1_unbound_rc == ZNR_E_INVAL, "unbound table refuses with INVAL");
    check(A.calls == 0, "nothing ran");
    puts("ok   an unbound adapter refuses a posted call without running it");
}

// A poll from core 1 is ignored: the posted call stays posted, nothing runs, and
// the refusal is counted. Only core 0 may serve.
static void s_poll_off_core0(void) {
    fresh_fake(0);
    tls_core = 0;
    c1_body = body_timeout_claim;
    pthread_t t;
    check(pthread_create(&t, NULL, core1_main, NULL) == 0, "thread created");
    while (atomic_load_explicit(&M.state, memory_order_acquire) != ST_POSTED) {
        ZRD_RELAX();
    }
    tls_core = 1; // this thread now plays core 1 and polls
    for (int i = 0; i < 5; i++) {
        znr_radio_dispatch_poll();
    }
    tls_core = 0;
    check(A.calls == 0, "a poll off core 0 ran nothing");
    check(atomic_load_explicit(&M.state, memory_order_acquire) == ST_POSTED, "the call is still posted");
    check(znr_radio_dispatch_stats().wrong_core == 5, "each refused poll is counted");
    check(pthread_join(t, NULL) == 0, "thread joined");
    check(c1_timeout_rc == ZNR_E_BUSY, "the unserved call times out BUSY");
    check(znr_radio_dispatch_stats().served == 0, "nothing served");
    puts("ok   a poll from core 1 serves nothing and is counted");
}

// A reset that core 0 never takes ends BUSY on core 1, and the abandonment is
// counted, so a lifecycle caller can check it instead of assuming the reset ran.
static void body_void_timeout(void) {
    table()->reset(NULL);
}

static void s_void_timeout_counted(void) {
    fresh_fake(0);
    tls_core = 0;
    c1_body = body_void_timeout;
    pthread_t t;
    check(pthread_create(&t, NULL, core1_main, NULL) == 0, "thread created");
    check(pthread_join(t, NULL) == 0, "thread joined");
    znr_radio_dispatch_poll();
    check(A.resets == 0, "an abandoned reset never ran");
    check(znr_radio_dispatch_stats().void_timeouts == 1, "the abandoned void call is counted");
    check(znr_radio_dispatch_stats().timeouts == 1, "and is also a timeout");
    puts("ok   an abandoned reset is counted as a void timeout and never runs late");
}

// Before init, a claim and a release are refused from both cores, and no adapter
// entry (so no serial lock) is reached. After init the same calls are served.
static void s_preinit_refused(void) {
    fresh_fake(0);
    ready_flag = false;
    tls_core = 0;
    int fresh = 0;
    znr_grant_t g;
    check(table()->claim(NULL, 5, 9, 0, &g, &fresh) == ZNR_E_INVAL, "pre-init claim refused on core 0");
    check(table()->release(NULL, &g) == ZNR_E_INVAL, "pre-init release refused on core 0");
    run_on_core1(body_claim_served);
    check(c1_claim_rc == ZNR_E_INVAL, "pre-init claim refused from core 1");
    run_on_core1(body_release_served);
    check(c1_release_rc == ZNR_E_INVAL, "pre-init release refused from core 1");
    check(A.calls == 0, "nothing reached the adapter before init");
    ready_flag = true;
    check(table()->claim(NULL, 5, 9, 0, &g, &fresh) == 0, "after init the claim is served");
    check(A.calls == 1, "after init the adapter runs");
    puts("ok   before init, claim and release are refused from both cores and reach nothing");
}

// ---- N90: cross-core scenarios, interleaved by the seam --------------------------

static uint32_t mailbox_state(void) {
    return atomic_load_explicit(&M.state, memory_order_seq_cst);
}

static void *core1_thread(void *arg) {
    (void)arg;
    tls_core = 1;
    c1_body();
    return NULL;
}

// Starts the body on a core 1 thread and returns at once: core 0 is this thread.
static pthread_t start_core1(c1_body_t body) {
    c1_body = body;
    pthread_t t;
    check(pthread_create(&t, NULL, core1_thread, NULL) == 0, "core 1 thread created");
    return t;
}

static void join_core1(pthread_t t) {
    check(pthread_join(t, NULL) == 0, "core 1 thread joined");
}

static void seam_init(void) {
    check(sem_init(&hk_reached, 0, 0) == 0 && sem_init(&hk_go, 0, 0) == 0, "seam semaphores");
}

static void seam_arm(const char *point, int skip) {
    hk_point = point;
    hk_skip = skip;
    atomic_store(&hk_armed, true);
}

// Core 0 waits until the armed caller has paused.
static void seam_wait_paused(void) {
    check(sem_wait(&hk_reached) == 0, "caller paused at the armed point");
}

static void seam_release(void) {
    check(sem_post(&hk_go) == 0, "caller released");
}

// Close moves the posted call out, then the caller leaves: the answer ends BUSY and
// the adapter never runs.
static void s_close_drops_posted(void) {
    fresh_fake(0);
    tls_core = 0;
    seam_init();
    c1_claim_rc = -99;
    seam_arm("wait", 0);
    pthread_t t = start_core1(body_claim_served);
    seam_wait_paused(); // the call is POSTED and the caller is inside its wait loop
    check(mailbox_state() == ST_POSTED, "call posted before the close");
    check(znr_radio_dispatch_close(), "close");
    check(mailbox_state() == ST_IDLE, "close dropped the unanswered call");
    check(znr_radio_dispatch_stats().dropped == 1, "one drop counted");
    seam_release();
    join_core1(t);
    check(c1_claim_rc == ZNR_E_BUSY, "dropped call answers BUSY");
    check(znr_radio_dispatch_stats().timeouts == 0, "the caller left at once, not at its bound");
    znr_radio_dispatch_poll();
    check(A.calls == 0, "a dropped call never runs");
    check(znr_radio_dispatch_wait_idle(1000), "idle after the caller left");
    check(znr_radio_dispatch_reopen(1000), "reopen after the caller left");
    puts("ok   close drops an unanswered call from core 1: BUSY at once, the adapter never runs");
}

// A DONE answer survives close: the caller reads it, and nothing reopens early.
static void s_close_keeps_done(void) {
    fresh_fake(0);
    tls_core = 0;
    seam_init();
    c1_claim_rc = -99;
    seam_arm("wait", 0);
    pthread_t t = start_core1(body_claim_served);
    seam_wait_paused(); // POSTED; the caller has not read an answer yet
    znr_radio_dispatch_poll(); // core 0 runs the call and writes DONE
    check(mailbox_state() == ST_DONE, "answer written");
    check(A.calls == 1, "the call ran on core 0");
    check(znr_radio_dispatch_close(), "close");
    check(mailbox_state() == ST_DONE, "close keeps the answer");
    check(!znr_radio_dispatch_wait_idle(20), "idle wait times out while the caller reads its answer");
    check(!znr_radio_dispatch_reopen(0), "reopen refused while the caller is inside");
    seam_release();
    join_core1(t);
    check(c1_claim_rc == ZNR_OK && c1_claim_fresh == 1, "the caller reads the answer given before close");
    check(c1_grant.generation == 41, "the answer belongs to the call");
    check(mailbox_state() == ST_IDLE, "the caller frees the mailbox");
    check(znr_radio_dispatch_wait_idle(1000), "idle once the caller left");
    check(znr_radio_dispatch_reopen(1000), "reopen once idle");
    run_on_core1(body_claim_served);
    check(c1_claim_rc == ZNR_OK, "the reopened mailbox serves again");
    puts("ok   close keeps a DONE answer: the caller reads it, and reopen waits for the reader");
}

// A call published after the close is never taken by core 0, and the caller retracts
// it at once. The publish is paused between the publish and its re-check.
static void s_publish_after_close(void) {
    fresh_fake(0);
    tls_core = 0;
    seam_init();
    c1_claim_rc = -99;
    seam_arm("admitted", 0);
    pthread_t t = start_core1(body_claim_served);
    seam_wait_paused(); // the caller passed the admission check, nothing published yet
    check(mailbox_state() == ST_IDLE, "nothing published before the close");
    check(znr_radio_dispatch_close(), "close");
    seam_arm("published", 0);
    seam_release();
    seam_wait_paused(); // the caller published after the close
    check(mailbox_state() == ST_POSTED, "the late publish is in the mailbox");
    znr_radio_dispatch_poll(); // core 0 refuses to take it while admission is closed
    check(A.calls == 0 && znr_radio_dispatch_stats().served == 0,
        "a call published after close is not taken");
    check(mailbox_state() == ST_POSTED, "the late publish is still there, for its caller to retract");
    seam_release();
    join_core1(t);
    check(c1_claim_rc == ZNR_E_BUSY, "the late publish answers BUSY");
    check(mailbox_state() == ST_IDLE, "the late publish is retracted");
    check(znr_radio_dispatch_stats().timeouts == 0, "retracted at once, not at its bound");
    check(A.calls == 0, "the adapter never ran");
    check(znr_radio_dispatch_wait_idle(1000) && znr_radio_dispatch_reopen(1000),
        "reopen after the caller left");
    puts("ok   a call published after close is refused by poll and retracted by its caller");
}

// Reopen is refused while a caller is still inside post, even after the close dropped
// its call; it succeeds once the caller has left.
static void s_reopen_refused_in_flight(void) {
    fresh_fake(0);
    tls_core = 0;
    seam_init();
    c1_claim_rc = -99;
    seam_arm("wait", 0);
    pthread_t t = start_core1(body_claim_served);
    seam_wait_paused();
    check(znr_radio_dispatch_close(), "close");
    check(!znr_radio_dispatch_reopen(20), "reopen refused while a caller is inside post");
    check(mailbox_state() == ST_IDLE, "the close left the mailbox idle");
    seam_release();
    join_core1(t);
    check(c1_claim_rc == ZNR_E_BUSY, "the caller answers BUSY");
    check(znr_radio_dispatch_reopen(1000), "reopen once the caller has left");
    puts("ok   reopen is refused while a caller is inside post, and succeeds once it leaves");
}

// Core 0 holds the call inside the adapter past the bound. Core 1 gives up and
// answers BUSY; core 0 finishes the call, discards the answer, and the next call is
// served. A watchdog releases the gate, so a bound that never fires fails the
// scenario rather than hanging it.
static atomic_bool c0_stop;

static void *core0_poller(void *arg) {
    (void)arg;
    tls_core = 0;
    while (!atomic_load(&c0_stop)) {
        znr_radio_dispatch_poll();
        ZRD_RELAX();
    }
    return NULL;
}

static void *gate_watchdog(void *arg) {
    (void)arg;
    struct timespec ts = {1, 0};
    nanosleep(&ts, NULL);
    sem_post(&gate);
    return NULL;
}

static void s_taken_abandoned(void) {
    fresh_fake(0);
    check(sem_init(&gate, 0, 0) == 0, "gate semaphore");
    gate_armed = true;
    atomic_store(&c0_stop, false);
    tls_core = 1; // this thread is the core 1 caller
    pthread_t p, w;
    check(pthread_create(&p, NULL, core0_poller, NULL) == 0, "core 0 poller created");
    check(pthread_create(&w, NULL, gate_watchdog, NULL) == 0, "watchdog created");
    pthread_detach(w);
    znr_grant_t g;
    int fresh = 0;
    int rc = table()->claim(NULL, 1, 1, 0, &g, &fresh);
    check(rc == ZNR_E_BUSY, "a call taken but not answered in time ends BUSY");
    check(znr_radio_dispatch_stats().abandoned == 1, "the abandonment is counted");
    check(znr_radio_dispatch_stats().served == 1, "core 0 took the call");
    sem_post(&gate); // the adapter finishes the abandoned call
    uint32_t t0 = zrb_now_ms();
    while (mailbox_state() != ST_IDLE) {
        check((int32_t)(zrb_now_ms() - t0) < 2000, "the abandoned call frees the mailbox");
    }
    check(znr_radio_dispatch_stats().stale == 0, "no answer was delivered to a later call");
    rc = table()->claim(NULL, 2, 5, 0, &g, &fresh);
    check(rc == ZNR_OK && g.generation == 6, "the next call is served with its own answer");
    atomic_store(&c0_stop, true);
    check(pthread_join(p, NULL) == 0, "core 0 poller joined");
    puts("ok   a call core 0 takes but cannot answer in time is abandoned, and frees the mailbox");
}

typedef void (*scenario_t)(void);
static const struct {
    const char *name;
    scenario_t run;
} scenarios[] = {
    {"preinit_refused", s_preinit_refused},
    {"direct_on_core0", s_direct_on_core0},
    {"core1_served_on_core0", s_core1_served_on_core0},
    {"switch_target_wiped", s_switch_target_wiped},
    {"clients_capped", s_clients_capped},
    {"caps_and_holder", s_caps_and_holder},
    {"void_ops", s_void_ops},
    {"many_in_order", s_many_in_order},
    {"timeout_never_runs", s_timeout_never_runs},
    {"replacement_after_timeout", s_replacement_after_timeout},
    {"drop_pending", s_drop_pending},
    {"unbound_refused", s_unbound_refused},
    {"poll_off_core0", s_poll_off_core0},
    {"void_timeout_counted", s_void_timeout_counted},
    {"close_drops_posted", s_close_drops_posted},
    {"close_keeps_done", s_close_keeps_done},
    {"publish_after_close", s_publish_after_close},
    {"reopen_refused_in_flight", s_reopen_refused_in_flight},
    {"taken_abandoned", s_taken_abandoned},
};

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: dispatch_test <scenario>\n");
        return 2;
    }
    for (size_t i = 0; i < sizeof scenarios / sizeof scenarios[0]; i++) {
        if (strcmp(argv[1], scenarios[i].name) == 0) {
            scenarios[i].run();
            return 0;
        }
    }
    fprintf(stderr, "unknown scenario %s\n", argv[1]);
    return 2;
}

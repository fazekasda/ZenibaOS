// SPDX-License-Identifier: Apache-2.0
//
// N89 host test: the production lifecycle (firmware/runtime/znet_radio_lifecycle.c)
// over the real N88 runtime and dispatch (znet_radio_runtime.c, znet_radio_dispatch.c)
// with fake board, service, Settings and clock (fakes.c). Each scenario runs in its
// own process. A core 1 caller is a real thread that posts into the mailbox.
//
// usage: lifecycle_test <scenario>

#include <pthread.h>
#include <semaphore.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "fakes.h"
#include "hook_seam.h"
#include "radio_rules.h"
#include "znet_radio.h"
#include "znet_radio_board.h"
#include "znet_radio_dispatch.h"
#include "znet_radio_lifecycle.h"
#include "znet_radio_runtime.h"
#include "zeniba_wifi_native.h"

static void fail(const char *what, int line) {
    fprintf(stderr, "FAIL %s (line %d)\n", what, line);
    exit(1);
}

#define CHECK(cond) \
    do { \
        if (!(cond)) { \
            fail(#cond, __LINE__); \
        } \
    } while (0)

// The log must be exactly these events, in this order.
static void expect_log(int n, const char *const *want) {
    if (fk_log_count() != n) {
        fprintf(stderr, "log has %d events, want %d:\n", fk_log_count(), n);
        for (int i = 0; i < fk_log_count(); i++) {
            fprintf(stderr, "  %s\n", fk_log_at(i));
        }
        exit(1);
    }
    for (int i = 0; i < n; i++) {
        if (strcmp(fk_log_at(i), want[i]) != 0) {
            fprintf(stderr, "event %d is %s, want %s\n", i, fk_log_at(i), want[i]);
            exit(1);
        }
    }
}

#define EXPECT_LOG(...) \
    do { \
        const char *want_[] = {__VA_ARGS__}; \
        expect_log((int)(sizeof want_ / sizeof want_[0]), want_); \
    } while (0)

static void clear_log(void) {
    // A scenario clears the log by resetting the events it has seen so far.
    fk_clear_log();
}

// ---- a core 1 caller -----------------------------------------------------------------

struct caller {
    int rc;
};

static void *claim_from_core1(void *arg) {
    struct caller *c = arg;
    fk_set_core(1);
    znr_grant_t g;
    int fresh = 0;
    c->rc = znr_radio_dispatch_table()->claim(NULL, 1, 1, 0, &g, &fresh);
    return NULL;
}

// Starts a core 1 claim and returns once core 0 has seen at least `want` posts.
static pthread_t post_claim_n(struct caller *c, uint32_t want) {
    pthread_t t;
    CHECK(pthread_create(&t, NULL, claim_from_core1, c) == 0);
    while (znr_radio_dispatch_stats().posted < want) {
        struct timespec ts = {0, 100000};
        nanosleep(&ts, NULL);
    }
    return t;
}

static pthread_t post_claim(struct caller *c) {
    return post_claim_n(c, 1);
}

static void boot_ok(void) {
    CHECK(znr_lifecycle_boot() == ZNR_OK);
    clear_log();
}

// ---- boot --------------------------------------------------------------------------

static void boot_order(void) {
    fk_reset();
    CHECK(znr_lifecycle_boot() == ZNR_OK);
    // The runtime is initialised before the board starts, and the table is bound last.
    EXPECT_LOG("board_start:ready", "bind:table");
    CHECK(znr_lifecycle_bound());
    CHECK(fk_bound_table() == znr_radio_dispatch_table());
    CHECK(znr_lifecycle_stats().boots == 1);
    // The Settings busy source is bound before the first probe: a trial is seen.
    fk_trial = 1;
    CHECK((zrb_busy_probe() & ZNX_RADIO_PROBE_TRIAL) != 0);
    puts("ok   boot order: init, board start, then the table is bound; Settings bound");
}

// CTF12: the network service starts again in one power cycle. The rules are reset
// first, and only then can a guest reach the radio. Nothing else runs.
static void resume_after_quiesce(void) {
    fk_reset();
    boot_ok();
    for (uint32_t i = 1; i <= 3; i++) {
        CHECK(znr_lifecycle_quiesce(NULL, 0, 0));
        CHECK(fk_bound_table() == NULL);
        clear_log();
        fk_quiet_pending = 2; // the reset finds a stop to wait for
        CHECK(znr_lifecycle_resume());
        EXPECT_LOG("reset", "bind:table");
        CHECK(fk_quiet_pending == 0);
        CHECK(znr_lifecycle_bound() && fk_bound_table() == znr_radio_dispatch_table());
        CHECK(znr_lifecycle_stats().resumes == i);
        clear_log();
        // A guest's call reaches core 0 again.
        struct caller c = {0};
        pthread_t t = post_claim_n(&c, i);
        znr_lifecycle_poll();
        CHECK(pthread_join(t, NULL) == 0);
        CHECK(c.rc == ZNR_OK);
    }
    CHECK(znr_lifecycle_stats().boots == 1);
    puts("ok   resume: reset, quiet, admission open, then the table; three times");
}

static void resume_refusals(void) {
    fk_reset();
    CHECK(!znr_lifecycle_resume()); // before any boot
    boot_ok();
    CHECK(!znr_lifecycle_resume()); // while bound
    CHECK(znr_lifecycle_bound());
    CHECK(znr_lifecycle_quiesce(NULL, 0, 0));
    clear_log();
    fk_set_core(1);
    CHECK(!znr_lifecycle_resume()); // off core 0
    fk_set_core(0);
    CHECK(fk_log_count() == 0 && fk_bound_table() == NULL);
    CHECK(znr_lifecycle_stats().resume_refused == 3);
    CHECK(znr_lifecycle_resume()); // the refusals changed nothing
    // A teardown that proves nothing leaves only a reboot.
    fk_never_quiet = 1;
    CHECK(!znr_lifecycle_quiesce(NULL, 0, 0));
    fk_never_quiet = 0;
    clear_log();
    CHECK(!znr_lifecycle_resume());
    CHECK(fk_log_count() == 0 && fk_bound_table() == NULL);
    puts("ok   resume refused: before boot, while bound, off core 0, after a failed quiesce");
}

static void resume_not_quiet_fails_closed(void) {
    fk_reset();
    boot_ok();
    CHECK(znr_lifecycle_quiesce(NULL, 0, 0));
    fk_never_quiet = 1;
    CHECK(!znr_lifecycle_resume());
    CHECK(fk_bound_table() == NULL && !znr_lifecycle_bound());
    fk_never_quiet = 0;
    CHECK(!znr_lifecycle_resume());
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    puts("ok   resume with a radio that is not quiet: nothing bound, no second try");
}

static void init_fails_closed(void) {
    fk_reset();
    fk_claims_fail = 1;
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    // No board start and no table: the only binding event is the refusal's unbind.
    EXPECT_LOG("bind:null");
    CHECK(fk_bound_table() == NULL);
    CHECK(!znr_lifecycle_bound());
    CHECK(znr_lifecycle_stats().boot_failed == 1);
    znr_lifecycle_poll();
    CHECK(znr_lifecycle_stats().polls == 0);
    CHECK(znr_lifecycle_saved_selected((const uint8_t *)"home", 4, NULL, 0) == false);
    puts("ok   init failure: nothing bound, no board start, poll and saved record refused");
}

static void board_fails_closed(void) {
    fk_reset();
    fk_board_rc = ZNR_E_INVAL;
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    EXPECT_LOG("board_start:ready", "bind:null");
    CHECK(fk_bound_table() == NULL);
    CHECK(!znr_lifecycle_bound());
    znr_lifecycle_poll();
    CHECK(znr_lifecycle_stats().polls == 0);
    puts("ok   board start failure: runtime initialised, table left unbound, nothing polled");
}

static void boot_refused_off_core0(void) {
    fk_reset();
    fk_set_core(1);
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    CHECK(fk_log_count() == 0);
    CHECK(znr_lifecycle_stats().boot_refused == 1);
    fk_set_core(0);
    // Still bootable on core 0 afterwards: the refusal changed nothing.
    CHECK(znr_lifecycle_boot() == ZNR_OK);
    puts("ok   boot off core 0 refused and changes nothing");
}

static void boot_twice_refused(void) {
    fk_reset();
    boot_ok();
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    // A refused second boot must not unbind the running table.
    CHECK(fk_log_count() == 0);
    CHECK(fk_bound_table() == znr_radio_dispatch_table());
    CHECK(znr_lifecycle_stats().boot_refused == 1);
    puts("ok   second boot refused without unbinding the running table");
}

// ---- core 0 poll -----------------------------------------------------------------------

static void poll_serves_core1_on_core0(void) {
    fk_reset();
    boot_ok();
    struct caller c = {0};
    pthread_t t = post_claim(&c);
    znr_lifecycle_poll();
    pthread_join(t, NULL);
    EXPECT_LOG("claim");
    CHECK(c.rc == ZNR_OK);
    CHECK(znr_radio_dispatch_stats().served == 1);
    CHECK(znr_lifecycle_stats().polls == 1);
    puts("ok   core 0 poll serves a core 1 call once, on core 0");
}

static void poll_off_core0_noop(void) {
    fk_reset();
    boot_ok();
    fk_set_core(1);
    znr_lifecycle_poll();
    fk_set_core(0);
    CHECK(znr_lifecycle_stats().poll_wrong_core == 1);
    CHECK(znr_lifecycle_stats().polls == 0);
    CHECK(znr_radio_dispatch_stats().wrong_core == 0);
    puts("ok   poll off core 0 counted and runs nothing");
}

static void poll_gap(void) {
    fk_reset();
    fk_now(0);
    boot_ok();
    fk_now(40);
    znr_lifecycle_poll();
    fk_now(100);
    znr_lifecycle_poll();
    CHECK(znr_lifecycle_stats().polls == 2);
    CHECK(znr_lifecycle_stats().max_poll_gap_ms == 60);
    puts("ok   the longest gap between core 0 polls is measured");
}

// ---- quiesce and reset -------------------------------------------------------------------

static void quiesce_order(void) {
    fk_reset();
    boot_ok();
    const znr_lifecycle_owner_t owners[] = {{1, 5}, {2, 9}};
    CHECK(znr_lifecycle_quiesce(owners, 2, 3) == true);
    // Owner stops first, then the force stop, then the table is unbound.
    EXPECT_LOG("owner:1:5", "owner:2:9", "force:3", "bind:null");
    CHECK(!znr_lifecycle_bound());
    CHECK(fk_bound_table() == NULL);
    CHECK(znr_lifecycle_stats().quiesces == 1);
    // Nothing polls and nothing is served after the quiesce.
    znr_lifecycle_poll();
    CHECK(znr_lifecycle_stats().polls == 0);
    // A boot after a quiesce is refused: the radio stays off until the power cycle.
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    CHECK(fk_log_count() == 4);
    puts("ok   quiesce: owner stops, force stop, unbind, then no boot or poll");
}

static void quiesce_drops_posted(void) {
    fk_reset();
    boot_ok();
    struct caller c = {0};
    pthread_t t = post_claim(&c);
    // The posted claim must never run: quiesce drops it before the force stop.
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == true);
    fk_now(1000); // a mutant that keeps the call waits out its deadline instead of hanging
    pthread_join(t, NULL);
    CHECK(c.rc == ZNR_E_BUSY);
    EXPECT_LOG("force:1", "bind:null");
    CHECK(znr_radio_dispatch_stats().dropped == 1);
    CHECK(znr_radio_dispatch_stats().served == 0);
    puts("ok   quiesce drops a call core 1 posted: it never runs and the caller gets BUSY");
}

static void quiesce_off_core0_refused(void) {
    fk_reset();
    boot_ok();
    fk_set_core(1);
    const znr_lifecycle_owner_t owners[] = {{1, 5}};
    CHECK(znr_lifecycle_quiesce(owners, 1, 3) == false);
    fk_set_core(0);
    CHECK(fk_log_count() == 0);
    CHECK(znr_lifecycle_bound());
    CHECK(znr_lifecycle_stats().quiesce_refused == 1);
    puts("ok   quiesce off core 0 returns false and runs nothing: the teardown is not done");
}

static void quiesce_before_boot(void) {
    fk_reset();
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == true);
    CHECK(fk_log_count() == 0);
    CHECK(!znr_lifecycle_bound());
    // Not stopped: the first boot is still allowed.
    CHECK(znr_lifecycle_boot() == ZNR_OK);
    puts("ok   quiesce before any boot runs nothing and leaves the first boot allowed");
}

static void vm_reset_core0(void) {
    fk_reset();
    boot_ok();
    CHECK(znr_lifecycle_vm_reset() == true);
    EXPECT_LOG("reset");
    CHECK(znr_lifecycle_bound());
    CHECK(znr_lifecycle_stats().vm_resets == 1);
    fk_set_core(1);
    CHECK(znr_lifecycle_vm_reset() == false);
    fk_set_core(0);
    CHECK(fk_log_count() == 1);
    CHECK(znr_lifecycle_stats().vm_reset_refused == 1);
    puts("ok   VM reset resets the service from core 0; off core 0 it does nothing");
}

// ---- saved selection and Settings -----------------------------------------------------

static void saved_record_sync(void) {
    fk_reset();
    const uint8_t ssid[] = "home";
    const uint8_t key[] = "password8";
    zrb_saved_t out;
    // Before boot the runtime is not initialised: the record is refused.
    CHECK(!znr_lifecycle_saved_selected(ssid, 4, key, 9));
    CHECK(!zrb_saved_selection(&out));
    boot_ok();
    CHECK(znr_lifecycle_saved_selected(ssid, 4, key, 9));
    CHECK(zrb_saved_selection(&out));
    CHECK(out.ssid_len == 4 && memcmp(out.ssid, ssid, 4) == 0);
    CHECK(out.key_len == 9 && memcmp(out.key, key, 9) == 0);
    // A refused record leaves no previous selection behind.
    CHECK(!znr_lifecycle_saved_selected(ssid, 0, key, 9));
    CHECK(!zrb_saved_selection(&out));
    CHECK(znr_lifecycle_stats().saved_selected == 1);
    CHECK(znr_lifecycle_stats().saved_refused == 2);
    puts("ok   saved record: stored when valid; a refused one forgets the old record too");
}

static void saved_changed_forgets(void) {
    fk_reset();
    boot_ok();
    const uint8_t ssid[] = "home";
    zrb_saved_t out;
    CHECK(znr_lifecycle_saved_selected(ssid, 4, NULL, 0));
    CHECK(zrb_saved_selection(&out));
    ZNR_SAVED_CHANGED();
    CHECK(!zrb_saved_selection(&out));
    CHECK(znr_lifecycle_stats().saved_changed == 1);
    // The probe reports no saved selection, so a join of it is refused.
    CHECK((zrb_busy_probe() & ZNX_RADIO_PROBE_SAVED) == 0);
    puts("ok   a Settings change without its key leaves no saved record");
}

static void settings_busy_bits(void) {
    fk_reset();
    boot_ok();
    CHECK(znr_lifecycle_settings_busy() == 0);
    fk_trial = 1;
    CHECK(znr_lifecycle_settings_busy() == ZNX_RADIO_PROBE_TRIAL);
    fk_trial = 0;
    fk_writing = 1;
    CHECK(znr_lifecycle_settings_busy() == ZNX_RADIO_PROBE_WRITING);
    fk_trial = 2; // any nonzero trial answer counts
    CHECK(znr_lifecycle_settings_busy() == (ZNX_RADIO_PROBE_TRIAL | ZNX_RADIO_PROBE_WRITING));
    // The probe the adapter reads carries the same bits, and never a stale copy.
    CHECK((zrb_busy_probe() & (ZNX_RADIO_PROBE_TRIAL | ZNX_RADIO_PROBE_WRITING)) ==
        (ZNX_RADIO_PROBE_TRIAL | ZNX_RADIO_PROBE_WRITING));
    CHECK(znr_lifecycle_stats().settings_probes >= 4);
    puts("ok   Settings busy bits track the live trial and profile transaction");
}

static void unbound_settings_fail_closed(void) {
    fk_reset();
    // The runtime initialised without the lifecycle's Settings binding: every
    // Settings bit is reported busy, so no switch runs.
    CHECK(znr_radio_runtime_init());
    uint32_t p = zrb_busy_probe();
    CHECK((p & ZNX_RADIO_PROBE_TRIAL) != 0 && (p & ZNX_RADIO_PROBE_WRITING) != 0);
    puts("ok   unbound Settings busy source reports TRIAL and WRITING (fail closed)");
}

// ---- the scenario table ------------------------------------------------------------------

// ---- partial boot, asynchronous teardown and racing posts ------------------------------

// Posts one claim from core 1 and returns its answer. Used to check admission.
static int call_from_core1(void) {
    struct caller c = {0};
    pthread_t t;
    CHECK(pthread_create(&t, NULL, claim_from_core1, &c) == 0);
    pthread_join(t, NULL); // a refused post returns at once; no wait for a post count
    return c.rc;
}

static void partial_boot_no_service(void) {
    fk_reset();
    fk_board_rc = ZNR_E_INVAL; // the board start fails before the service initialises
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    clear_log();
    // Nothing is up to drive and the table is unbound, so quiet cannot be shown.
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == false);
    EXPECT_LOG("bind:null");
    CHECK(znr_lifecycle_stats().quiesce_incomplete == 1);
    CHECK(!znr_lifecycle_bound());
    // Admission stayed closed: a call from core 1 is refused without a post.
    CHECK(call_from_core1() == ZNR_E_BUSY);
    CHECK(znr_radio_dispatch_stats().posted == 0);
    // A failed teardown is not a stop: a second boot is refused.
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    puts("ok   partial boot without a service: quiesce does not report quiet, admission closed");
}

static void partial_boot_service_up_drives(void) {
    fk_reset();
    fk_board_rc = ZNR_E_INVAL;  // the start failed after the service initialised
    fk_board_up_on_fail = 1;
    fk_quiet_pending = 3;       // the service still has actions in flight
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    clear_log();
    // The unbound table does not count as stopped: the teardown drives the service.
    const znr_lifecycle_owner_t owners[] = {{1, 5}};
    CHECK(znr_lifecycle_quiesce(owners, 1, 3) == true);
    EXPECT_LOG("owner:1:5", "force:3", "bind:null");
    CHECK(fk_steps == 3);
    CHECK(znr_lifecycle_stats().quiet_steps == 3);
    CHECK(znr_lifecycle_stats().quiesces == 1);
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    puts("ok   partial boot with a live service: quiesce drives it to quiet before it reports");
}

static void async_completion(void) {
    fk_reset();
    boot_ok();
    fk_quiet_pending = 5; // the stop completes asynchronously, on the fifth step
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == true);
    EXPECT_LOG("force:1", "bind:null");
    CHECK(fk_steps == 5);
    CHECK(znr_lifecycle_stats().quiet_steps == 5);
    CHECK(znr_lifecycle_stats().quiet_timeouts == 0);
    puts("ok   asynchronous completion: quiesce waits for quiet, then reports it");
}

static void async_timeout_fails_closed(void) {
    fk_reset();
    boot_ok();
    fk_never_quiet = 1; // a stuck action never completes
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == false);
    EXPECT_LOG("force:1", "bind:null");
    // Bounded: 2000 ms at 10 ms a step is exactly 200 steps.
    CHECK(fk_steps == 200);
    CHECK(znr_lifecycle_stats().quiet_timeouts == 1);
    CHECK(znr_lifecycle_stats().quiesce_incomplete == 1);
    CHECK(!znr_lifecycle_bound());
    // Another attempt drives it again, and is bounded again.
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == false);
    CHECK(fk_steps == 400);
    CHECK(znr_lifecycle_stats().quiesce_incomplete == 2);
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    puts("ok   asynchronous timeout: the wait is bounded, and an incomplete stop fails closed");
}

static void quiesce_retry_after_incomplete(void) {
    fk_reset();
    boot_ok();
    fk_never_quiet = 1;
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == false);
    fk_never_quiet = 0; // the stuck action ends
    clear_log();
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == true);
    EXPECT_LOG("force:1", "bind:null");
    CHECK(znr_lifecycle_stats().quiesces == 1);
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    puts("ok   a retried teardown reports quiet once the service does, and stays stopped");
}

struct loop {
    int stop;
    int started;  // set once the poster is inside a claim call
    int ok;
    int busy;
};

// Posts claims from core 1 until told to stop. Nothing on core 0 serves them, so
// every call ends BUSY: dropped at the close, or refused after it.
static void *claim_loop(void *arg) {
    struct loop *l = arg;
    fk_set_core(1);
    while (!__atomic_load_n(&l->stop, __ATOMIC_ACQUIRE)) {
        __atomic_store_n(&l->started, 1, __ATOMIC_RELEASE);
        znr_grant_t g;
        int fresh = 0;
        int rc = znr_radio_dispatch_table()->claim(NULL, 1, 1, 0, &g, &fresh);
        if (rc == ZNR_OK) {
            l->ok++;
        } else {
            l->busy++;
        }
    }
    return NULL;
}

static void racing_posts_after_close(void) {
    // Fifty rounds: a core 1 caller posts in a loop while core 0 closes admission
    // at a different point each round. After the close no post is admitted, and
    // nothing is served.
    for (int round = 0; round < 50; round++) {
        struct loop l = {0, 0, 0, 0};
        pthread_t t;
        CHECK(pthread_create(&t, NULL, claim_loop, &l) == 0);
        // Wait until the poster has made its first claim call. Otherwise a scheduler
        // that has not run the poster yet by the close leaves it with no call at all,
        // and the busy count below would be 0 with nothing wrong in the runtime.
        for (int spins = 0; spins < 10000 && !__atomic_load_n(&l.started, __ATOMIC_ACQUIRE); spins++) {
            struct timespec tick = {0, 100000L};
            nanosleep(&tick, NULL);
        }
        CHECK(__atomic_load_n(&l.started, __ATOMIC_ACQUIRE) == 1);
        struct timespec before = {0, 20000L * (round % 5)};
        nanosleep(&before, NULL);
        CHECK(znr_radio_dispatch_close());
        struct timespec after = {0, 2000000L};
        nanosleep(&after, NULL);
        __atomic_store_n(&l.stop, 1, __ATOMIC_RELEASE);
        pthread_join(t, NULL);
        // A publish that passed the admission check before the close may still be
        // counted after it, so the invariant is what is served, not what is posted.
        CHECK(znr_radio_dispatch_stats().served == 0);
        CHECK(l.ok == 0);
        CHECK(l.busy > 0);
        CHECK(znr_radio_dispatch_wait_idle(1000));
        CHECK(znr_radio_dispatch_reopen(1000));
    }
    CHECK(fk_log_count() == 0);
    puts("ok   fifty racing rounds: a post racing the close is dropped or refused, never admitted");
}

static void vm_reset_racing_post(void) {
    fk_reset();
    boot_ok();
    struct caller c = {0};
    pthread_t t = post_claim(&c);
    CHECK(znr_lifecycle_vm_reset() == true);
    pthread_join(t, NULL);
    CHECK(c.rc == ZNR_E_BUSY);
    EXPECT_LOG("reset");
    CHECK(znr_radio_dispatch_stats().dropped == 1);
    // Admission reopened after the reset: a new call from core 1 is served on core 0.
    struct caller d = {0};
    pthread_t u = post_claim_n(&d, 2);
    znr_lifecycle_poll();
    pthread_join(u, NULL);
    CHECK(d.rc == ZNR_OK);
    CHECK(znr_radio_dispatch_stats().served == 1);
    EXPECT_LOG("reset", "claim");
    puts("ok   a reset drops a racing post, waits for callers to leave, and reopens admission");
}

static void vm_reset_partial_boot(void) {
    fk_reset();
    fk_board_rc = ZNR_E_INVAL;
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    clear_log();
    // Unbound is not reset: after a partial boot the service state is unknown.
    CHECK(znr_lifecycle_vm_reset() == false);
    EXPECT_LOG("bind:null");
    CHECK(znr_lifecycle_stats().vm_reset_incomplete == 1);
    puts("ok   a soft reset after a partial boot fails closed: unbound is not quiet");
}

// ---- N90: a caller held inside the dispatch, to fail a teardown closed ----------------

// The seam of hook_seam.h: a core 1 caller that reaches the armed point pauses until
// the test releases it. Armed from core 0, the test thread.
static sem_t lc_reached;
static sem_t lc_go;
static const char *lc_point;
static atomic_bool lc_armed;

void lc_hook(const char *point) {
    if (!atomic_load(&lc_armed) || zrb_core() != 1 || strcmp(point, lc_point) != 0) {
        return;
    }
    atomic_store(&lc_armed, false);
    sem_post(&lc_reached);
    sem_wait(&lc_go);
}

static void lc_pause_at(const char *point) {
    CHECK(sem_init(&lc_reached, 0, 0) == 0 && sem_init(&lc_go, 0, 0) == 0);
    lc_point = point;
    atomic_store(&lc_armed, true);
}

// Starts a core 1 claim that pauses at the armed point, and waits until it has.
static pthread_t start_paused_claim(struct caller *c) {
    pthread_t t;
    CHECK(pthread_create(&t, NULL, claim_from_core1, c) == 0);
    CHECK(sem_wait(&lc_reached) == 0);
    return t;
}

// Advances the fake clock while a teardown waits for a caller that never leaves, so
// the bounded wait ends. The caller stays inside until the test releases it.
static void *drive_clock(void *arg) {
    atomic_bool *stop = arg;
    uint64_t t = 0;
    while (!atomic_load(stop)) {
        t += 10;
        fk_now(t);
        struct timespec ts = {0, 200000L};
        nanosleep(&ts, NULL);
    }
    return NULL;
}

// A teardown that cannot show the mailbox idle fails closed: the service is not
// reset, the table is unbound, the result is false, and boot is refused.
static void vm_reset_stuck_caller_fails_closed(void) {
    fk_reset();
    boot_ok();
    struct caller c = {0};
    lc_pause_at("admitted"); // the caller is inside post, before its publish
    pthread_t t = start_paused_claim(&c);
    atomic_bool stop = false;
    pthread_t clk;
    CHECK(pthread_create(&clk, NULL, drive_clock, &stop) == 0);
    CHECK(znr_lifecycle_vm_reset() == false);
    atomic_store(&stop, true);
    pthread_join(clk, NULL);
    CHECK(!fk_log_has("reset"));
    CHECK(fk_bound_table() == NULL && !znr_lifecycle_bound());
    CHECK(znr_lifecycle_stats().vm_reset_incomplete == 1);
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    sem_post(&lc_go);
    pthread_join(t, NULL);
    CHECK(c.rc == ZNR_E_BUSY); // the caller published after the close and retracted
    puts("ok   a reset that cannot show the mailbox idle fails closed: no reset, unbound, boot refused");
}

// Before any boot, a quiesce whose admission cannot reopen reports false, never true
// with the mailbox closed, and the failed teardown refuses the first boot.
static void quiesce_stuck_caller_before_boot_fails_closed(void) {
    fk_reset();
    struct caller c = {0};
    lc_pause_at("admitted");
    pthread_t t = start_paused_claim(&c);
    atomic_bool stop = false;
    pthread_t clk;
    CHECK(pthread_create(&clk, NULL, drive_clock, &stop) == 0);
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == false);
    atomic_store(&stop, true);
    pthread_join(clk, NULL);
    EXPECT_LOG("bind:null"); // only the unbind: the service was never entered
    CHECK(znr_lifecycle_stats().quiesce_incomplete == 1);
    CHECK(znr_lifecycle_boot() == ZNR_E_INVAL);
    sem_post(&lc_go);
    pthread_join(t, NULL);
    CHECK(c.rc == ZNR_E_BUSY);
    puts("ok   a quiesce before boot that cannot reopen admission reports false, and boot is refused");
}

// ---- pending join copy (N92 follow-up) ----------------------------------------------------

// A pending copy of a join that saves must not outlive a teardown or a reset. Each
// scenario arms one, ends the lifecycle its way, then settles the copy as if its trial
// had saved: nothing may be stored, refused or forgotten, and the wipe takes the port lock.
static void arm_pending_copy(void) {
    const uint8_t ssid[] = "home";
    const uint8_t key[] = "password8";
    znr_lifecycle_saved_join_start(true, 5, ssid, 4, key, 9);
}

// The committed record a pending copy may replace (N93 follow-up). Needs a boot.
static void select_old(void) {
    CHECK(znr_lifecycle_saved_selected((const uint8_t *)"old", 3, (const uint8_t *)"oldkey12", 8));
    CHECK(znr_lifecycle_stats().saved_selected == 1);
}

static bool has_selection(void) {
    zrb_saved_t out;
    return zrb_saved_selection(&out);
}

// The teardown under test dropped the pending copy with the port lock held, and forgot the
// record under it too when forgotten is set (N93 review). The counts are taken before the
// teardown; a forget or drop made after zwn_port_unlock() counts as unlocked.
struct lock_marks {
    int forgets, forgets_unlocked, drops, drops_unlocked;
};

static struct lock_marks lock_marks(void) {
    struct lock_marks m = {fk_forgets, fk_forgets_unlocked, fk_drops, fk_drops_unlocked};
    return m;
}

static void check_under_port_lock(struct lock_marks m, bool forgotten) {
    CHECK(fk_drops == m.drops + 1);
    CHECK(fk_drops_unlocked == m.drops_unlocked);
    CHECK(fk_forgets == m.forgets + (forgotten ? 1 : 0));
    CHECK(fk_forgets_unlocked == m.forgets_unlocked);
}

static bool selection_is_old(void) {
    zrb_saved_t out;
    return zrb_saved_selection(&out) && out.ssid_len == 3 && memcmp(out.ssid, "old", 3) == 0 &&
        out.key_len == 8 && memcmp(out.key, "oldkey12", 8) == 0;
}

static void settle_saved_writes_nothing(void) {
    znr_lifecycle_stats_t before = znr_lifecycle_stats();
    znr_lifecycle_saved_join_settle(true, 5, ZWN_T_SAVED);
    znr_lifecycle_stats_t after = znr_lifecycle_stats();
    CHECK(after.saved_selected == before.saved_selected);
    CHECK(after.saved_refused == before.saved_refused);
    CHECK(after.saved_changed == before.saved_changed);
    zrb_saved_t out;
    CHECK(!zrb_saved_selection(&out));
}

static void pending_copy_wiped_by_quiesce(void) {
    fk_reset();
    boot_ok();
    arm_pending_copy();
    const znr_lifecycle_owner_t owners[] = {{1, 5}};
    int locks = fk_port_locks;
    CHECK(znr_lifecycle_quiesce(owners, 1, 3) == true);
    CHECK(fk_port_locks > locks); // the wipe ran under the port lock
    settle_saved_writes_nothing();
    puts("ok   a quiesce wipes the pending join copy under the port lock: a later settle writes nothing");
}

static void pending_copy_wiped_by_failed_quiesce(void) {
    fk_reset();
    boot_ok();
    arm_pending_copy();
    fk_never_quiet = 1; // the teardown cannot show quiet: it fails closed
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == false);
    CHECK(!znr_lifecycle_bound());
    settle_saved_writes_nothing();
    puts("ok   a failed teardown wipes the pending join copy too: nothing is stored or forgotten");
}

static void pending_copy_wiped_by_vm_reset(void) {
    fk_reset();
    boot_ok();
    arm_pending_copy();
    int locks = fk_port_locks;
    CHECK(znr_lifecycle_vm_reset() == true);
    CHECK(fk_port_locks > locks);
    settle_saved_writes_nothing();
    puts("ok   a VM reset wipes the pending join copy under the port lock");
}

// A teardown or reset refused off core 0 changes nothing: the copy and the record "old"
// stay, and the trial's later saved settle stores the network it named.
static void settle_saved_stores_copy(void) {
    znr_lifecycle_stats_t before = znr_lifecycle_stats();
    znr_lifecycle_saved_join_settle(true, 5, ZWN_T_SAVED);
    znr_lifecycle_stats_t after = znr_lifecycle_stats();
    CHECK(after.saved_selected == before.saved_selected + 1);
    CHECK(after.saved_refused == before.saved_refused);
    CHECK(after.saved_changed == before.saved_changed);
    zrb_saved_t out;
    CHECK(zrb_saved_selection(&out));
    CHECK(out.ssid_len == 4 && memcmp(out.ssid, "home", 4) == 0);
    CHECK(out.key_len == 9 && memcmp(out.key, "password8", 9) == 0);
}

static void pending_copy_kept_by_refused_quiesce(void) {
    fk_reset();
    boot_ok();
    select_old();
    arm_pending_copy();
    const znr_lifecycle_owner_t owners[] = {{1, 5}};
    int locks = fk_port_locks;
    fk_set_core(1);
    CHECK(znr_lifecycle_quiesce(owners, 1, 3) == false);
    fk_set_core(0);
    CHECK(fk_port_locks == locks); // no wipe ran
    CHECK(znr_lifecycle_bound());
    CHECK(znr_lifecycle_stats().quiesce_refused == 1);
    CHECK(selection_is_old() && znr_lifecycle_stats().saved_changed == 0);
    settle_saved_stores_copy();
    puts("ok   a quiesce refused off core 0 keeps the pending join copy and the record: a later saved settle stores it");
}

static void pending_copy_kept_by_refused_vm_reset(void) {
    fk_reset();
    boot_ok();
    select_old();
    arm_pending_copy();
    int locks = fk_port_locks;
    fk_set_core(1);
    CHECK(znr_lifecycle_vm_reset() == false);
    fk_set_core(0);
    CHECK(fk_port_locks == locks);
    CHECK(znr_lifecycle_bound());
    CHECK(znr_lifecycle_stats().vm_reset_refused == 1);
    CHECK(selection_is_old() && znr_lifecycle_stats().saved_changed == 0);
    settle_saved_stores_copy();
    puts("ok   a VM reset refused off core 0 keeps the pending join copy and the record: a later saved settle stores it");
}

// ---- N93 follow-up: every wipe path, and the record a dropped copy leaves ------------------

// Before any board start the runtime holds no record, but a pending copy may already be
// armed. A quiesce on core 0 must wipe it on the never-booted path too: after the first
// boot, the trial's saved settle stores nothing.
static void pending_copy_wiped_by_preboot_quiesce(void) {
    fk_reset();
    arm_pending_copy();
    struct lock_marks m = lock_marks();
    CHECK(znr_lifecycle_quiesce(NULL, 0, 1) == true);
    CHECK(fk_log_count() == 0);
    CHECK(fk_port_locks == 1 && fk_port_unlocks == 1);
    check_under_port_lock(m, true);
    CHECK(znr_lifecycle_stats().saved_changed == 1); // the pending copy forgot the record
    boot_ok();
    settle_saved_writes_nothing();
    puts("ok   a quiesce before any boot wipes the pending join copy: after boot a saved settle stores nothing");
}

// A VM reset that fails closed (a core 1 caller never leaves) still wipes the copy, and
// forgets the record the trial could have replaced.
static void pending_copy_wiped_by_failed_vm_reset(void) {
    fk_reset();
    boot_ok();
    select_old();
    arm_pending_copy();
    struct caller c = {0};
    lc_pause_at("admitted");
    pthread_t t = start_paused_claim(&c);
    atomic_bool stop = false;
    pthread_t clk;
    CHECK(pthread_create(&clk, NULL, drive_clock, &stop) == 0);
    int locks = fk_port_locks;
    struct lock_marks m = lock_marks();
    CHECK(znr_lifecycle_vm_reset() == false);
    atomic_store(&stop, true);
    pthread_join(clk, NULL);
    check_under_port_lock(m, true);
    CHECK(znr_lifecycle_stats().vm_reset_incomplete == 1);
    CHECK(fk_port_locks == locks + 1 && fk_port_unlocks == fk_port_locks);
    CHECK(!has_selection());
    CHECK(znr_lifecycle_stats().saved_changed == 1);
    settle_saved_writes_nothing();
    sem_post(&lc_go);
    pthread_join(t, NULL);
    CHECK(c.rc == ZNR_E_BUSY);
    puts("ok   a failed VM reset wipes the pending join copy and forgets the record");
}

// Arms a save-join trial whose key does not fit the copy: it runs unstaged.
static void arm_unstaged_trial(void) {
    static uint8_t key[70];
    memset(key, 'k', sizeof key);
    znr_lifecycle_saved_join_start(true, 5, (const uint8_t *)"home", 4, key, sizeof key);
}

// The teardown under test, on core 0. Returns its result.
typedef bool (*teardown_fn)(void);

static bool do_quiesce(void) {
    const znr_lifecycle_owner_t owners[] = {{1, 5}};
    return znr_lifecycle_quiesce(owners, 1, 3);
}

static bool do_vm_reset(void) {
    return znr_lifecycle_vm_reset();
}

// Runs a teardown that passes the core check over the record "old" and the pending state
// arm sets up (NULL: nothing pending). A pending copy, armed or unstaged, forgets the
// record; with none the record stays. The drop, and the forget when there is one, run with
// the port lock held.
static void record_after_teardown(teardown_fn teardown, void (*arm)(void), bool forgotten) {
    fk_reset();
    boot_ok();
    select_old();
    if (arm != NULL) {
        arm();
    }
    int locks = fk_port_locks;
    struct lock_marks m = lock_marks();
    CHECK(teardown() == true);
    CHECK(fk_port_locks == locks + 1 && fk_port_unlocks == fk_port_locks);
    check_under_port_lock(m, forgotten);
    if (forgotten) {
        CHECK(!has_selection());
        CHECK(znr_lifecycle_stats().saved_changed == 1);
    } else {
        CHECK(selection_is_old());
        CHECK(znr_lifecycle_stats().saved_changed == 0);
    }
    // Whatever was pending is gone: a later saved settle of trial 5 writes nothing.
    znr_lifecycle_stats_t before = znr_lifecycle_stats();
    znr_lifecycle_saved_join_settle(true, 5, ZWN_T_SAVED);
    znr_lifecycle_stats_t after = znr_lifecycle_stats();
    CHECK(after.saved_selected == before.saved_selected);
    CHECK(after.saved_changed == before.saved_changed);
    CHECK(forgotten ? !has_selection() : selection_is_old());
}

static void vm_reset_armed_copy_forgets_record(void) {
    record_after_teardown(do_vm_reset, arm_pending_copy, true);
    puts("ok   a VM reset that drops an armed copy forgets the record");
}

static void vm_reset_unstaged_forgets_record(void) {
    record_after_teardown(do_vm_reset, arm_unstaged_trial, true);
    puts("ok   a VM reset that drops an unstaged save-join trial forgets the record");
}

static void vm_reset_no_copy_keeps_record(void) {
    record_after_teardown(do_vm_reset, NULL, false);
    puts("ok   a VM reset with no pending copy keeps the record");
}

static void quiesce_armed_copy_forgets_record(void) {
    record_after_teardown(do_quiesce, arm_pending_copy, true);
    puts("ok   a quiesce that drops an armed copy forgets the record");
}

static void quiesce_unstaged_forgets_record(void) {
    record_after_teardown(do_quiesce, arm_unstaged_trial, true);
    puts("ok   a quiesce that drops an unstaged save-join trial forgets the record");
}

static void quiesce_no_copy_keeps_record(void) {
    record_after_teardown(do_quiesce, NULL, false);
    puts("ok   a quiesce with no pending copy keeps the record");
}

struct scenario {
    const char *name;
    void (*run)(void);
};

static const struct scenario scenarios[] = {
    {"boot_order", boot_order},
    {"resume_after_quiesce", resume_after_quiesce},
    {"resume_refusals", resume_refusals},
    {"resume_not_quiet_fails_closed", resume_not_quiet_fails_closed},
    {"init_fails_closed", init_fails_closed},
    {"board_fails_closed", board_fails_closed},
    {"boot_refused_off_core0", boot_refused_off_core0},
    {"boot_twice_refused", boot_twice_refused},
    {"poll_serves_core1_on_core0", poll_serves_core1_on_core0},
    {"poll_off_core0_noop", poll_off_core0_noop},
    {"poll_gap", poll_gap},
    {"quiesce_order", quiesce_order},
    {"quiesce_drops_posted", quiesce_drops_posted},
    {"quiesce_off_core0_refused", quiesce_off_core0_refused},
    {"quiesce_before_boot", quiesce_before_boot},
    {"vm_reset_core0", vm_reset_core0},
    {"saved_record_sync", saved_record_sync},
    {"saved_changed_forgets", saved_changed_forgets},
    {"settings_busy_bits", settings_busy_bits},
    {"unbound_settings_fail_closed", unbound_settings_fail_closed},
    {"partial_boot_no_service", partial_boot_no_service},
    {"partial_boot_service_up_drives", partial_boot_service_up_drives},
    {"async_completion", async_completion},
    {"async_timeout_fails_closed", async_timeout_fails_closed},
    {"quiesce_retry_after_incomplete", quiesce_retry_after_incomplete},
    {"racing_posts_after_close", racing_posts_after_close},
    {"vm_reset_racing_post", vm_reset_racing_post},
    {"vm_reset_partial_boot", vm_reset_partial_boot},
    {"vm_reset_stuck_caller_fails_closed", vm_reset_stuck_caller_fails_closed},
    {"quiesce_stuck_caller_before_boot_fails_closed", quiesce_stuck_caller_before_boot_fails_closed},
    {"pending_copy_wiped_by_quiesce", pending_copy_wiped_by_quiesce},
    {"pending_copy_wiped_by_failed_quiesce", pending_copy_wiped_by_failed_quiesce},
    {"pending_copy_wiped_by_vm_reset", pending_copy_wiped_by_vm_reset},
    {"pending_copy_kept_by_refused_quiesce", pending_copy_kept_by_refused_quiesce},
    {"pending_copy_kept_by_refused_vm_reset", pending_copy_kept_by_refused_vm_reset},
    {"pending_copy_wiped_by_preboot_quiesce", pending_copy_wiped_by_preboot_quiesce},
    {"pending_copy_wiped_by_failed_vm_reset", pending_copy_wiped_by_failed_vm_reset},
    {"vm_reset_armed_copy_forgets_record", vm_reset_armed_copy_forgets_record},
    {"vm_reset_unstaged_forgets_record", vm_reset_unstaged_forgets_record},
    {"vm_reset_no_copy_keeps_record", vm_reset_no_copy_keeps_record},
    {"quiesce_armed_copy_forgets_record", quiesce_armed_copy_forgets_record},
    {"quiesce_unstaged_forgets_record", quiesce_unstaged_forgets_record},
    {"quiesce_no_copy_keeps_record", quiesce_no_copy_keeps_record},
};

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: lifecycle_test <scenario>\n");
        return 2;
    }
    for (size_t i = 0; i < sizeof scenarios / sizeof scenarios[0]; i++) {
        if (strcmp(argv[1], scenarios[i].name) == 0) {
            scenarios[i].run();
            // Every port lock take is released (N93 follow-up): a wipe that leaves the lock held
            // would block every Settings call from the other core.
            if (fk_port_locks != fk_port_unlocks) {
                fprintf(stderr, "FAIL port lock taken %d times, released %d\n", fk_port_locks,
                    fk_port_unlocks);
                return 1;
            }
            return 0;
        }
    }
    fprintf(stderr, "unknown scenario %s\n", argv[1]);
    return 2;
}

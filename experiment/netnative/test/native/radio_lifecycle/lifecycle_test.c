// SPDX-License-Identifier: Apache-2.0
//
// N89 host test: the production lifecycle (firmware/runtime/znet_radio_lifecycle.c)
// over the real N88 runtime and dispatch (znet_radio_runtime.c, znet_radio_dispatch.c)
// with fake board, service, Settings and clock (fakes.c). Each scenario runs in its
// own process. A core 1 caller is a real thread that posts into the mailbox.
//
// usage: lifecycle_test <scenario>

#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "fakes.h"
#include "radio_rules.h"
#include "znet_radio.h"
#include "znet_radio_board.h"
#include "znet_radio_dispatch.h"
#include "znet_radio_lifecycle.h"
#include "znet_radio_runtime.h"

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

// Starts a core 1 claim and returns once core 0 can see it posted.
static pthread_t post_claim(struct caller *c) {
    pthread_t t;
    CHECK(pthread_create(&t, NULL, claim_from_core1, c) == 0);
    while (znr_radio_dispatch_stats().posted == 0) {
        struct timespec ts = {0, 100000};
        nanosleep(&ts, NULL);
    }
    return t;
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
    CHECK(znr_lifecycle_stats().dropped == 1);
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

struct scenario {
    const char *name;
    void (*run)(void);
};

static const struct scenario scenarios[] = {
    {"boot_order", boot_order},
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
};

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: lifecycle_test <scenario>\n");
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

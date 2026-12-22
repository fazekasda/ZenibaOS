/* N92, requirement 2: the pending copy of a join that saves (firmware/runtime/
 * znet_saved_join.c). The real state machine runs here against recording fakes for the
 * saved record. run.sh builds it with the real source and plants mutants in a copy.
 *
 * The scenarios cover what the poll may leave: a saved join stores the copy, an uncertain
 * save forgets the record, a failed, cancelled or replaced join keeps the committed
 * record, and every copy is wiped when it is dropped. No key is printed. */

#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "znet_saved_join.h"

static int failed;
#define CHECK(x)                                                                 \
    do {                                                                         \
        if (!(x)) {                                                              \
            failed++;                                                            \
            fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x);                 \
        }                                                                        \
    } while (0)

/* The fake committed record: what store and forget did. */
static int store_calls;
static int forget_calls;
static uint8_t rec_ssid[ZNR_SJ_SSID_MAX];
static size_t rec_sl;
static uint8_t rec_key[ZNR_SJ_KEY_MAX];
static size_t rec_kl;

static void fake_store(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl) {
    store_calls++;
    rec_sl = sl;
    rec_kl = kl;
    memcpy(rec_ssid, ssid, sl);
    if (kl != 0) {
        memcpy(rec_key, key, kl);
    }
}

static void fake_forget(void) {
    forget_calls++;
}

static const znr_saved_join_ops_t ops = {fake_store, fake_forget};

static void reset_fakes(void) {
    store_calls = 0;
    forget_calls = 0;
    memset(rec_ssid, 0, sizeof rec_ssid);
    memset(rec_key, 0, sizeof rec_key);
    rec_sl = 0;
    rec_kl = 0;
}

static const uint8_t SSID_A[] = "net-a";
static const uint8_t KEY_A[] = "key-a-secret";
static const uint8_t SSID_B[] = "net-b";
static const uint8_t KEY_B[] = "key-b";

static bool all_zero(const void *p, size_t n) {
    const uint8_t *q = p;
    for (size_t i = 0; i < n; i++) {
        if (q[i] != 0) {
            return false;
        }
    }
    return true;
}

static bool copy_is_wiped(const znr_saved_join_t *p) {
    return all_zero(p, sizeof *p);
}

/* A saved join stores the copy once, then the copy is gone. */
static void scenario_saved_stores_once(void) {
    znr_saved_join_t p;
    memset(&p, 0, sizeof p);
    reset_fakes();
    znr_saved_join_start(&p, true, 1, SSID_A, 5, KEY_A, 11);
    CHECK(p.armed && p.n == 1);
    znr_saved_join_settle(&p, &ops, true, 1, ZWN_T_SAVED);
    CHECK(store_calls == 1 && forget_calls == 0);
    CHECK(rec_sl == 5 && memcmp(rec_ssid, SSID_A, 5) == 0);
    CHECK(rec_kl == 11 && memcmp(rec_key, KEY_A, 11) == 0);
    CHECK(copy_is_wiped(&p));
    znr_saved_join_settle(&p, &ops, true, 1, ZWN_T_SAVED);
    CHECK(store_calls == 1 && forget_calls == 0);
}

/* Joining leaves the copy pending: nothing is stored or forgotten yet. */
static void scenario_joining_keeps_copy(void) {
    znr_saved_join_t p;
    memset(&p, 0, sizeof p);
    reset_fakes();
    znr_saved_join_start(&p, true, 2, SSID_A, 5, KEY_A, 11);
    znr_saved_join_settle(&p, &ops, true, 2, ZWN_T_JOINING);
    znr_saved_join_settle(&p, &ops, true, 2, ZWN_T_JOINING);
    CHECK(store_calls == 0 && forget_calls == 0);
    CHECK(p.armed && p.n == 2);
    znr_saved_join_settle(&p, &ops, true, 2, ZWN_T_SAVED);
    CHECK(store_calls == 1 && forget_calls == 0);
    CHECK(copy_is_wiped(&p));
}

/* A save that failed may have partly run: the record is forgotten, not kept. */
static void scenario_uncertain_save_forgets(void) {
    znr_saved_join_t p;
    memset(&p, 0, sizeof p);
    reset_fakes();
    znr_saved_join_start(&p, true, 3, SSID_A, 5, KEY_A, 11);
    znr_saved_join_settle(&p, &ops, true, 3, ZWN_T_NOT_SAVED);
    CHECK(forget_calls == 1 && store_calls == 0);
    CHECK(copy_is_wiped(&p));
}

/* A failed, cancelled or connected-only trial wrote nothing: the copy goes, the committed
 * record is left alone. */
static void scenario_no_write_keeps_record(void) {
    static const uint8_t phases[] = {ZWN_T_CONNECTED, ZWN_T_FAILED, ZWN_T_CANCELLED};
    for (size_t i = 0; i < sizeof phases; i++) {
        znr_saved_join_t p;
        memset(&p, 0, sizeof p);
        reset_fakes();
        znr_saved_join_start(&p, true, 4, SSID_B, 5, KEY_B, 5);
        znr_saved_join_settle(&p, &ops, true, 4, phases[i]);
        CHECK(store_calls == 0 && forget_calls == 0);
        CHECK(copy_is_wiped(&p));
    }
}

/* A trial replaced or gone before its settle, or no trial at all: nothing is written, the
 * copy is dropped. */
static void scenario_replaced_or_gone_drops(void) {
    znr_saved_join_t p;
    memset(&p, 0, sizeof p);
    reset_fakes();
    znr_saved_join_start(&p, true, 5, SSID_A, 5, KEY_A, 11);
    znr_saved_join_settle(&p, &ops, true, 6, ZWN_T_SAVED);
    CHECK(store_calls == 0 && forget_calls == 0);
    CHECK(copy_is_wiped(&p));

    znr_saved_join_start(&p, true, 5, SSID_A, 5, KEY_A, 11);
    znr_saved_join_settle(&p, &ops, false, 0, ZWN_T_SAVED);
    CHECK(store_calls == 0 && forget_calls == 0);
    CHECK(copy_is_wiped(&p));
}

/* A join that does not save keeps no copy: a start with arm clear drops an earlier one,
 * so a join without save never leaves a copy behind. A save-join whose values fit arms
 * its copy. An open network carries no key. */
static void scenario_start_refusals(void) {
    znr_saved_join_t p;
    memset(&p, 0, sizeof p);
    reset_fakes();

    znr_saved_join_start(&p, true, 7, SSID_A, 5, KEY_A, 11);
    CHECK(p.armed);
    znr_saved_join_start(&p, false, 8, SSID_A, 5, KEY_A, 11);
    CHECK(!p.armed && !p.unstaged && copy_is_wiped(&p));
    znr_saved_join_settle(&p, &ops, true, 7, ZWN_T_SAVED);
    CHECK(store_calls == 0 && forget_calls == 0);

    /* An open network: no key, the copy holds the SSID alone. */
    znr_saved_join_start(&p, true, 10, SSID_A, 5, NULL, 0);
    CHECK(p.armed && p.key_len == 0);
    znr_saved_join_settle(&p, &ops, true, 10, ZWN_T_SAVED);
    CHECK(store_calls == 1 && rec_kl == 0 && rec_sl == 5);
}

/* N92 follow-up: a save-join whose values do not fit the copy still runs a trial, so it
 * is tracked as unstaged, with no copy. Its commit must never leave the old record: a
 * save forgets it (the new selection cannot be recorded), and an uncertain save forgets
 * it too. A failed, cancelled or connected-only trial wrote nothing and keeps the record.
 * A refusal wipes an earlier copy, and a later trial replaces the mark. */
static void scenario_oversized_arm_is_unstaged(void) {
    znr_saved_join_t p;
    memset(&p, 0, sizeof p);
    reset_fakes();

    /* The copy holds a key; the next start cannot copy its values and must wipe it. */
    znr_saved_join_start(&p, true, 20, SSID_A, 5, KEY_A, 11);
    CHECK(p.armed);
    znr_saved_join_start(&p, true, 21, SSID_A, 5, KEY_A, ZNR_SJ_KEY_MAX + 1u);
    CHECK(!p.armed && p.unstaged && p.n == 21);
    CHECK(all_zero(p.key, sizeof p.key) && all_zero(p.ssid, sizeof p.ssid));
    znr_saved_join_settle(&p, &ops, true, 21, ZWN_T_JOINING);
    CHECK(p.unstaged && store_calls == 0 && forget_calls == 0);
    znr_saved_join_settle(&p, &ops, true, 21, ZWN_T_SAVED);
    CHECK(store_calls == 0 && forget_calls == 1);
    CHECK(copy_is_wiped(&p));
    reset_fakes();

    /* Each value that cannot be copied, and trial 0: all unstaged, all forget on a save. */
    struct {
        const uint8_t *ssid;
        size_t sl;
        const uint8_t *key;
        size_t kl;
        uint32_t n;
    } bad[] = {
        {SSID_A, ZWN_SSID_MAX + 1u, KEY_A, 11, 22},
        {SSID_A, 0, KEY_A, 11, 22},
        {SSID_A, 5, KEY_A, ZNR_SJ_KEY_MAX + 1u, 22},
        {SSID_A, 5, KEY_A, 1000, 22},
        {SSID_A, 5, KEY_A, 11, 0},
        {NULL, 5, KEY_A, 11, 22},
        {SSID_A, 5, NULL, 4, 22},
    };
    for (size_t i = 0; i < sizeof bad / sizeof bad[0]; i++) {
        memset(&p, 0, sizeof p);
        znr_saved_join_start(&p, true, bad[i].n, bad[i].ssid, bad[i].sl, bad[i].key, bad[i].kl);
        CHECK(!p.armed && p.unstaged);
        CHECK(all_zero(p.key, sizeof p.key) && all_zero(p.ssid, sizeof p.ssid));
        znr_saved_join_settle(&p, &ops, true, bad[i].n, ZWN_T_SAVED);
        CHECK(store_calls == 0 && forget_calls == 1);
        CHECK(copy_is_wiped(&p));
        reset_fakes();
    }

    /* An uncertain save forgets as well. */
    memset(&p, 0, sizeof p);
    znr_saved_join_start(&p, true, 23, SSID_A, ZWN_SSID_MAX + 1u, KEY_A, 11);
    znr_saved_join_settle(&p, &ops, true, 23, ZWN_T_NOT_SAVED);
    CHECK(store_calls == 0 && forget_calls == 1);
    CHECK(copy_is_wiped(&p));
    reset_fakes();

    /* Failed, cancelled, connected-only: no write, the committed record stays. */
    static const uint8_t phases[] = {ZWN_T_CONNECTED, ZWN_T_FAILED, ZWN_T_CANCELLED};
    for (size_t i = 0; i < sizeof phases; i++) {
        memset(&p, 0, sizeof p);
        znr_saved_join_start(&p, true, 24, SSID_A, 5, KEY_A, 65);
        znr_saved_join_settle(&p, &ops, true, 24, phases[i]);
        CHECK(store_calls == 0 && forget_calls == 0);
        CHECK(copy_is_wiped(&p));
    }

    /* A replaced or vanished trial wrote nothing: the mark goes, the record stays. */
    memset(&p, 0, sizeof p);
    znr_saved_join_start(&p, true, 25, SSID_A, 5, KEY_A, 65);
    znr_saved_join_settle(&p, &ops, true, 26, ZWN_T_SAVED);
    CHECK(store_calls == 0 && forget_calls == 0 && copy_is_wiped(&p));
    znr_saved_join_start(&p, true, 25, SSID_A, 5, KEY_A, 65);
    znr_saved_join_settle(&p, &ops, false, 0, ZWN_T_SAVED);
    CHECK(store_calls == 0 && forget_calls == 0 && copy_is_wiped(&p));

    /* A later join without save clears the mark; a later staged join replaces it. */
    memset(&p, 0, sizeof p);
    znr_saved_join_start(&p, true, 27, SSID_A, 5, KEY_A, 65);
    znr_saved_join_start(&p, false, 28, SSID_A, 5, KEY_A, 11);
    CHECK(!p.unstaged && !p.armed);
    znr_saved_join_settle(&p, &ops, true, 27, ZWN_T_SAVED);
    CHECK(store_calls == 0 && forget_calls == 0);
    znr_saved_join_start(&p, true, 29, SSID_A, 5, KEY_A, 65);
    znr_saved_join_start(&p, true, 30, SSID_B, 5, KEY_B, 5);
    CHECK(p.armed && !p.unstaged && p.n == 30);
    znr_saved_join_settle(&p, &ops, true, 30, ZWN_T_SAVED);
    CHECK(store_calls == 1 && forget_calls == 0);
    CHECK(rec_sl == 5 && memcmp(rec_ssid, SSID_B, 5) == 0);
}

/* A second join that starts replaces the first copy: only the newest trial's values can
 * reach the record. The poll settles the trial it leaves, which is the newest one. */
static void scenario_newer_join_replaces(void) {
    znr_saved_join_t p;
    memset(&p, 0, sizeof p);
    reset_fakes();
    znr_saved_join_start(&p, true, 11, SSID_A, 5, KEY_A, 11);
    znr_saved_join_start(&p, true, 12, SSID_B, 5, KEY_B, 5);
    CHECK(p.n == 12 && p.key_len == 5);
    CHECK(store_calls == 0 && forget_calls == 0);
    znr_saved_join_settle(&p, &ops, true, 12, ZWN_T_SAVED);
    CHECK(store_calls == 1);
    CHECK(rec_sl == 5 && memcmp(rec_ssid, SSID_B, 5) == 0);
    CHECK(rec_kl == 5 && memcmp(rec_key, KEY_B, 5) == 0);
}

/* Drop wipes the whole copy, key bytes included, and an unarmed settle does nothing. */
static void scenario_drop_wipes(void) {
    znr_saved_join_t p;
    memset(&p, 0, sizeof p);
    reset_fakes();
    znr_saved_join_settle(&p, &ops, true, 0, ZWN_T_SAVED);
    CHECK(store_calls == 0 && forget_calls == 0);

    znr_saved_join_start(&p, true, 13, SSID_A, 5, KEY_A, 11);
    znr_saved_join_drop(&p);
    CHECK(copy_is_wiped(&p));
    znr_saved_join_settle(&p, &ops, true, 13, ZWN_T_SAVED);
    CHECK(store_calls == 0 && forget_calls == 0);
}

/* N93 follow-up: the pending query a teardown reads before it drops the copy. An armed copy
 * and an unstaged trial are pending; nothing, a join without save, a settled trial and a
 * dropped copy are not. The query reads only. */
static void scenario_pending_query(void) {
    znr_saved_join_t p;
    memset(&p, 0, sizeof p);
    reset_fakes();
    CHECK(!znr_saved_join_pending(&p));

    znr_saved_join_start(&p, true, 40, SSID_A, 5, KEY_A, 11);
    CHECK(znr_saved_join_pending(&p));
    CHECK(p.armed && p.n == 40); /* the read changed nothing */
    znr_saved_join_drop(&p);
    CHECK(!znr_saved_join_pending(&p));

    znr_saved_join_start(&p, true, 41, SSID_A, 5, KEY_A, ZNR_SJ_KEY_MAX + 1u);
    CHECK(p.unstaged && znr_saved_join_pending(&p));
    znr_saved_join_drop(&p);
    CHECK(!znr_saved_join_pending(&p));

    znr_saved_join_start(&p, false, 42, SSID_A, 5, KEY_A, 11);
    CHECK(!znr_saved_join_pending(&p));

    znr_saved_join_start(&p, true, 43, SSID_A, 5, KEY_A, 11);
    znr_saved_join_settle(&p, &ops, true, 43, ZWN_T_JOINING);
    CHECK(znr_saved_join_pending(&p));
    znr_saved_join_settle(&p, &ops, true, 43, ZWN_T_FAILED);
    CHECK(!znr_saved_join_pending(&p));
    CHECK(store_calls == 0 && forget_calls == 0);
}

int main(void) {
    scenario_oversized_arm_is_unstaged();
    scenario_saved_stores_once();
    scenario_joining_keeps_copy();
    scenario_uncertain_save_forgets();
    scenario_no_write_keeps_record();
    scenario_replaced_or_gone_drops();
    scenario_start_refusals();
    scenario_newer_join_replaces();
    scenario_drop_wipes();
    scenario_pending_query();
    if (failed == 0) {
        printf("ok   saved join state machine (10 scenarios)\n");
        return 0;
    }
    fprintf(stderr, "FAIL saved join state machine\n");
    return 1;
}

/* N91, extended by N92: the Settings station-call and profile-write wrappers of
 * firmware/runtime/zeniba_wifi_native.c.
 *
 * The wrappers are the lk_* functions made by the LK_R, LK_V, LK_STATION_R,
 * LK_STATION_V and LK_PROFILE_R macros, and the explicit lk_attach and lk_reset.
 * run.sh copies that region of the real source into lk_region.inc and includes it
 * here, so the code under test is the code the binding compiles. Only the
 * MicroPython shapes are left out. The rules are fake: each records that it ran,
 * what the admission looked like inside the call, and the result it returns. The
 * saved-record hooks are fake too: each records its arguments, the Settings count,
 * the port lock depth and the radio's admission at the moment it runs.
 *
 * Built twice by run.sh: with ZNR_RADIO_LIFECYCLE=1 the gated wrappers refuse
 * while a radio transition holds the station and sync the record; with 0 they are
 * the plain wrappers and the hooks are not compiled. */

#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "zeniba_wifi_native.h"
#include "znet_radio_admission.h"
#include "znet_radio_lifecycle.h"

static int failed;
#define CHECK(x)                                                                 \
    do {                                                                         \
        if (!(x)) {                                                              \
            failed++;                                                            \
            fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #x);                 \
        }                                                                        \
    } while (0)

/* ---- the port lock and the fake rules --------------------------------------------- */

static int port_depth;
void zwn_port_lock(void) {
    port_depth++;
}
void zwn_port_unlock(void) {
    port_depth--;
}

static const zwn_rules_t *real_rules;

static int calls;           /* rule calls that ran */
static int rule_rc;         /* what a profile write returns when it runs */
static uint32_t seen_count; /* the Settings count inside the call */
static bool seen_radio;     /* the radio's admission inside the call */
static int seen_depth;      /* the port lock depth inside the call */

/* The saved-record hooks. */
static int hook_calls;      /* every hook call */
static int hook_store;      /* saved_selected calls */
static int hook_forget;     /* saved_changed calls */
static uint32_t hook_seen_count;
static int hook_seen_depth;
static bool hook_seen_radio;
static uint8_t hook_ssid[ZWN_SSID_MAX];
static size_t hook_sl;
static uint8_t hook_key[64];
static size_t hook_kl;

static void note_hook(void) {
    hook_calls++;
    hook_seen_count = znr_adm_settings_count();
    hook_seen_depth = port_depth;
    hook_seen_radio = znr_adm_radio_active();
}

bool znr_lifecycle_saved_selected(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl) {
    hook_store++;
    note_hook();
    hook_sl = sl;
    hook_kl = kl;
    if (sl <= sizeof hook_ssid) {
        memcpy(hook_ssid, ssid, sl);
    }
    if (kl > 0 && kl <= sizeof hook_key) {
        memcpy(hook_key, key, kl);
    }
    return true;
}

void znr_lifecycle_saved_changed(void) {
    hook_forget++;
    note_hook();
}

static void note(void) {
    calls++;
    seen_count = znr_adm_settings_count();
    seen_radio = znr_adm_radio_active();
    seen_depth = port_depth;
}

static void f_reset(void) { note(); }
static void f_attach(const void *s) { (void)s; note(); }
static void f_load(int c, zwn_summary_t *o) { (void)c; (void)o; }
static int f_valid(int w, const uint8_t *t, size_t n) { (void)w; (void)t; (void)n; return 1; }
static int f_save(const uint8_t *a, size_t b, const uint8_t *c, size_t d, int e, zwn_summary_t *f, zwn_err_t *g) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; (void)g; note(); return rule_rc;
}
static int f_select(const uint8_t *a, size_t b, zwn_summary_t *c, zwn_err_t *d) {
    (void)a; (void)b; (void)c; (void)d; note(); return rule_rc;
}
static int f_forget(const uint8_t *a, size_t b, zwn_summary_t *c, zwn_err_t *d) {
    (void)a; (void)b; (void)c; (void)d; note(); return rule_rc;
}
static int f_replace(const uint8_t *a, size_t b, const uint8_t *c, size_t d, const uint8_t *e, size_t f, int g, zwn_summary_t *h, zwn_err_t *i) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; (void)g; (void)h; (void)i; note(); return rule_rc;
}
static int f_edit(const uint8_t *a, size_t b, const uint8_t *c, size_t d, const uint8_t *e, size_t f, zwn_summary_t *g, zwn_err_t *h) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; (void)g; (void)h; note(); return rule_rc;
}
static int f_start(zwn_err_t *err) { note(); (void)err; return 1; }
static void f_reconnect(zwn_outcome_t *out) { note(); memset(out, 0, sizeof *out); out->state = ZWN_OFF; }
static uint32_t f_request(void) { return 0; }
static int f_result(uint32_t n, zwn_outcome_t *o) { (void)n; (void)o; return 0; }
static int f_poll(zwn_op_t *op) {
    note();
    memset(op, 0x5a, sizeof *op); /* the rule wrote the op: a call that ran is visible */
    return 0;
}
static int f_join_network(const uint8_t *a, size_t b, const uint8_t *c, size_t d, int e, const uint8_t *f, size_t g, int h, uint32_t i, zwn_trial_t *j, zwn_err_t *k) {
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; (void)g; (void)h; (void)i; (void)j; (void)k;
    note();
    return 0;
}
static int f_cancel_join(zwn_trial_t *out, zwn_err_t *err) { note(); (void)out; (void)err; return 0; }
static int f_trial(zwn_trial_t *out) { (void)out; return 0; }
static int f_disable(zwn_disabled_t *out, zwn_err_t *err) { note(); (void)out; (void)err; return rule_rc; }
static int f_forget_network(const uint8_t *a, size_t b, zwn_forgot_t *c, zwn_err_t *d) { note(); (void)a; (void)b; (void)c; (void)d; return rule_rc; }
static int f_forget_all(int c, zwn_forgot_t *o, zwn_err_t *e) { note(); (void)c; (void)o; (void)e; return rule_rc; }
static int f_source(void) { return 0; }

static const zwn_rules_t fake_rules = {
    f_reset, f_attach, f_load, f_valid, f_save, f_select, f_forget, f_replace, f_edit,
    f_start, f_reconnect, f_request, f_result, f_poll, f_join_network, f_cancel_join,
    f_trial, f_disable, f_forget_network, f_forget_all, f_source,
};

/* The wrappers under test: the real region of zeniba_wifi_native.c. */
#include "lk_region.inc"

static void reset_fake(void) {
    calls = 0;
    rule_rc = 0;
    seen_count = 0;
    seen_radio = false;
    seen_depth = 0;
    port_depth = 0;
    hook_calls = 0;
    hook_store = 0;
    hook_forget = 0;
    hook_seen_count = 0;
    hook_seen_depth = 0;
    hook_seen_radio = false;
}

/* ---- scenarios ------------------------------------------------------------------------ */

#if ZNR_RADIO_LIFECYCLE
#define GATED 1
#else
#define GATED 0
#endif

static int scenario_count;

/* A call made while a radio transition holds the station. */
static void check_refused_while_radio(void) {
    reset_fake();
    CHECK(znr_adm_radio_begin());
    real_rules = &fake_rules;
    zwn_err_t e;
    memset(&e, 0, sizeof e);
    zwn_trial_t t;
    int rc = lk_join_network((const uint8_t *)"zn", 2, NULL, 0, 0, NULL, 0, 0, 1000, &t, &e);
    if (GATED) {
        CHECK(rc == ZWN_E_WIFI);
        CHECK(e.kind == ZWN_E_WIFI);
        CHECK(calls == 0);
    } else {
        CHECK(calls == 1);
    }
    CHECK(port_depth == 0);
    CHECK(znr_adm_settings_count() == 0);

    /* The radio still holds the station for the next calls. */
    reset_fake();
    int start_rc = lk_start(&e);
    if (GATED) {
        CHECK(start_rc == ZWN_E_WIFI);
        CHECK(e.kind == ZWN_E_WIFI);
        CHECK(calls == 0);
    } else {
        CHECK(calls == 1);
    }
    zwn_outcome_t o;
    reset_fake();
    lk_reconnect(&o);
    if (GATED) {
        CHECK(o.state == ZWN_REFUSED);
        CHECK(o.reason_len > 0);
        CHECK(calls == 0);
    } else {
        CHECK(calls == 1);
    }
    int cj = lk_cancel_join(NULL, &e);
    zwn_disabled_t d;
    int dis = lk_disable(&d, &e);
    zwn_forgot_t f;
    int fn = lk_forget_network((const uint8_t *)"zn", 2, &f, &e);
    int fa = lk_forget_all(1, &f, &e);
    if (GATED) {
        CHECK(cj == -1);
        CHECK(dis == ZWN_E_WIFI);
        CHECK(fn == ZWN_E_WIFI);
        CHECK(fa == ZWN_E_WIFI);
        CHECK(calls == 0);
    } else {
        CHECK(calls == 5); /* the reconnect above, then the four calls */
    }
    CHECK(znr_adm_settings_count() == 0);
    znr_adm_radio_end();
}

/* A call made while the radio is idle runs inside a count, and holds it for the
 * whole call: the radio is refused inside the rule call. */
static void check_admitted_and_held(void) {
    reset_fake();
    real_rules = &fake_rules;
    zwn_err_t e;
    memset(&e, 0, sizeof e);
    zwn_trial_t t;
    int rc = lk_join_network((const uint8_t *)"zn", 2, NULL, 0, 0, NULL, 0, 0, 1000, &t, &e);
    CHECK(rc == 0);
    CHECK(calls == 1);
    CHECK(seen_count == (GATED ? 1u : 0u)); /* the count is held inside the rule call, gated */
    CHECK(!seen_radio);
    CHECK(seen_depth == 1);       /* the port lock was held */
    CHECK(port_depth == 0);
    CHECK(znr_adm_settings_count() == 0);
    CHECK(znr_adm_radio_begin()); /* given back: the radio runs again */
    znr_adm_radio_end();

    reset_fake();
    CHECK(lk_start(&e) == 1);
    CHECK(calls == 1 && seen_count == (GATED ? 1u : 0u));
    CHECK(znr_adm_settings_count() == 0);
}

/* A reconnect that runs through the wrapper keeps its outcome, and the count is
 * given back even though the rule reports a failure. */
static void check_nests(void) {
    reset_fake();
    real_rules = &fake_rules;
    zwn_outcome_t o;
    lk_reconnect(&o);
    CHECK(calls == 1 && seen_count == (GATED ? 1u : 0u));
    CHECK(o.state == ZWN_OFF);
    CHECK(znr_adm_settings_count() == 0);
}

/* A poll refused by admission runs nothing: the queued operation is left as it was
 * and the call returns nothing queued (0). Admitted, the rule runs and writes the op. */
static void check_poll_refusal(void) {
    zwn_op_t op;
    unsigned char before[sizeof op];
    reset_fake();
    real_rules = &fake_rules;
    memset(&op, 0xAA, sizeof op);
    memcpy(before, &op, sizeof op);
    CHECK(znr_adm_radio_begin());
    CHECK(lk_poll(&op) == 0);
    if (GATED) {
        CHECK(calls == 0);
        CHECK(memcmp(&op, before, sizeof op) == 0);
    } else {
        CHECK(calls == 1);
    }
    CHECK(znr_adm_settings_count() == 0);
    znr_adm_radio_end();

    reset_fake();
    memset(&op, 0xAA, sizeof op);
    CHECK(lk_poll(&op) == 0);
    CHECK(calls == 1);
    CHECK(((unsigned char *)&op)[0] == 0x5a); /* the rule ran and wrote the op */
    CHECK(znr_adm_settings_count() == 0);
}

/* A join that saves changes the saved record only when it runs. Refused by admission it
 * never ran, so the saved-changed hook is not called and the record stays. Admitted,
 * save=1 forgets the record once (the save itself happens later, in the poll); save=0
 * never does. */
static void check_join_saved_record(void) {
    static const uint8_t ssid[] = "zn";
    zwn_err_t e;
    zwn_trial_t t;
    int rc;
    reset_fake();
    real_rules = &fake_rules;
    memset(&e, 0, sizeof e);

    CHECK(znr_adm_radio_begin());
    rc = lk_join_network(ssid, 2, NULL, 0, 1, NULL, 0, 0, 1000, &t, &e);
    if (GATED) {
        CHECK(rc == ZWN_E_WIFI);
        CHECK(e.kind == ZWN_E_WIFI);
        CHECK(calls == 0);
    } else {
        CHECK(rc == 0);
        CHECK(calls == 1);
    }
    CHECK(hook_calls == 0); /* refused or not, a refused join never reaches the hook */
    znr_adm_radio_end();

    reset_fake();
    rc = lk_join_network(ssid, 2, NULL, 0, 1, NULL, 0, 0, 1000, &t, &e);
    CHECK(rc == 0);
    CHECK(calls == 1);
    CHECK(hook_forget == (GATED ? 1 : 0) && hook_store == 0);

    reset_fake();
    rc = lk_join_network(ssid, 2, NULL, 0, 0, NULL, 0, 0, 1000, &t, &e);
    CHECK(rc == 0);
    CHECK(calls == 1);
    CHECK(hook_calls == 0); /* save=0 leaves the record alone */
    CHECK(znr_adm_settings_count() == 0);
}

/* Each profile write, refused while a radio transition holds the station: the rule is
 * not reached, the profile is not changed, and the saved record is kept (no hook). */
static void check_refused_writes(void) {
    static const uint8_t ssid[] = "zn";
    static const uint8_t key[] = "pw";
    zwn_summary_t sum;
    zwn_err_t e;
    zwn_forgot_t f;
    zwn_disabled_t d;
    int rc;
    real_rules = &fake_rules;
    CHECK(znr_adm_radio_begin());

#define REFUSED_WRITE(call)                                                       \
    do {                                                                          \
        reset_fake();                                                             \
        memset(&e, 0, sizeof e);                                                  \
        rc = call;                                                                \
        if (GATED) {                                                              \
            CHECK(rc == ZWN_E_WIFI);                                              \
            CHECK(e.kind == ZWN_E_WIFI && e.len > 0);                             \
            CHECK(calls == 0);                                                    \
        } else {                                                                  \
            CHECK(calls == 1);                                                    \
        }                                                                         \
        CHECK(hook_calls == 0);                                                   \
        CHECK(port_depth == 0);                                                   \
        CHECK(znr_adm_settings_count() == 0);                                     \
    } while (0)

    REFUSED_WRITE(lk_save(ssid, 2, key, 2, 1, &sum, &e));
    REFUSED_WRITE(lk_select(ssid, 2, &sum, &e));
    REFUSED_WRITE(lk_forget(ssid, 2, &sum, &e));
    REFUSED_WRITE(lk_replace(ssid, 2, ssid, 2, key, 2, 1, &sum, &e));
    REFUSED_WRITE(lk_edit(ssid, 2, ssid, 2, key, 2, &sum, &e));
    REFUSED_WRITE(lk_disable(&d, &e));
    REFUSED_WRITE(lk_forget_network(ssid, 2, &f, &e));
    REFUSED_WRITE(lk_forget_all(1, &f, &e));
#undef REFUSED_WRITE

    znr_adm_radio_end();
}

/* After one profile write that ran: which hook ran, and what it saw. Gated, the hook
 * runs inside the Settings count and the port lock, with no radio transition active. */
static void check_ran(int want_store, int want_forget, int rc, int want_rc) {
    CHECK(rc == want_rc);
    CHECK(calls == 1);
    if (GATED) {
        CHECK(hook_store == want_store);
        CHECK(hook_forget == want_forget);
        CHECK(hook_seen_count == 1);
        CHECK(hook_seen_depth == 1);
        CHECK(!hook_seen_radio);
    } else {
        CHECK(hook_calls == 0);
    }
    CHECK(port_depth == 0);
    CHECK(znr_adm_settings_count() == 0);
}

/* Each profile write that admission lets run. A successful save or replace with
 * select stores the record the caller named, with its key. Every other write that ran
 * forgets the record, including a rule failure: the profile may have changed. */
static void check_profile_writes_sync(void) {
    static const uint8_t ssid[] = "zn";
    static const uint8_t key[] = "pw";
    static const uint8_t other[] = "yy";
    static const uint8_t old[] = "old";
    zwn_summary_t sum;
    zwn_err_t e;
    zwn_forgot_t f;
    zwn_disabled_t d;
    int rc;
    real_rules = &fake_rules;

    reset_fake();
    rc = lk_save(ssid, 2, key, 2, 1, &sum, &e);
    check_ran(1, 0, rc, 0);
    if (GATED) {
        CHECK(hook_sl == 2 && memcmp(hook_ssid, ssid, 2) == 0);
        CHECK(hook_kl == 2 && memcmp(hook_key, key, 2) == 0);
    }

    reset_fake();
    rc = lk_save(ssid, 2, key, 2, 0, &sum, &e);
    check_ran(0, 1, rc, 0);

    reset_fake();
    rule_rc = 2;
    rc = lk_save(ssid, 2, key, 2, 1, &sum, &e);
    check_ran(0, 1, rc, 2);

    reset_fake();
    rc = lk_replace(old, 3, ssid, 2, key, 2, 1, &sum, &e);
    check_ran(1, 0, rc, 0);
    if (GATED) {
        CHECK(hook_sl == 2 && memcmp(hook_ssid, ssid, 2) == 0);
    }

    reset_fake();
    rc = lk_replace(old, 3, ssid, 2, key, 2, 0, &sum, &e);
    check_ran(0, 1, rc, 0);

    reset_fake();
    rule_rc = 3;
    rc = lk_replace(old, 3, ssid, 2, key, 2, 1, &sum, &e);
    check_ran(0, 1, rc, 3);

    reset_fake();
    rc = lk_select(ssid, 2, &sum, &e);
    check_ran(0, 1, rc, 0);

    reset_fake();
    rule_rc = 4;
    rc = lk_select(ssid, 2, &sum, &e);
    check_ran(0, 1, rc, 4);

    reset_fake();
    rc = lk_edit(ssid, 2, other, 2, key, 2, &sum, &e);
    check_ran(0, 1, rc, 0);

    reset_fake();
    rc = lk_forget(ssid, 2, &sum, &e);
    check_ran(0, 1, rc, 0);

    reset_fake();
    rc = lk_disable(&d, &e);
    check_ran(0, 1, rc, 0);

    reset_fake();
    rc = lk_forget_network(ssid, 2, &f, &e);
    check_ran(0, 1, rc, 0);

    reset_fake();
    rc = lk_forget_all(1, &f, &e);
    check_ran(0, 1, rc, 0);
}

/* A new service and a reset drop the saved record, so a USB edit of the profile is
 * never joined from a stale record. Neither waits on admission: they run while a
 * radio transition holds the station (the gap the lifecycle quiesce must close). */
static void check_attach_reset(void) {
    static int service;
    reset_fake();
    lk_attach(NULL);
    CHECK(calls == 1);
    CHECK(hook_forget == (GATED ? 1 : 0) && hook_store == 0);

    reset_fake();
    lk_attach(&service);
    CHECK(calls == 1);
    CHECK(hook_forget == (GATED ? 1 : 0));

    reset_fake();
    lk_reset();
    CHECK(calls == 1);
    CHECK(hook_forget == (GATED ? 1 : 0) && hook_store == 0);
    CHECK(port_depth == 0);

    reset_fake();
    CHECK(znr_adm_radio_begin());
    lk_attach(NULL);
    CHECK(calls == 1);
    CHECK(hook_forget == (GATED ? 1 : 0));
    znr_adm_radio_end();
}

int main(int argc, char **argv) {
    (void)argc;
    (void)argv;
    check_refused_while_radio();
    check_admitted_and_held();
    check_nests();
    check_poll_refusal();
    check_join_saved_record();
    check_refused_writes();
    check_profile_writes_sync();
    check_attach_reset();
    scenario_count = 8;
    if (failed == 0) {
        printf("ok   Settings station wrappers, gate %d (%d scenarios)\n", GATED, scenario_count);
        return 0;
    }
    fprintf(stderr, "FAIL Settings station wrappers, gate %d\n", GATED);
    return 1;
}

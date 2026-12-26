// SPDX-License-Identifier: Apache-2.0
//
// N26 host harness: firmware/net/scan_service.c with the rules of
// firmware/src/net/scan.rs (through scan_rules.rs), the real N25 scan.c and
// the SET05 scripted driver. Each case prints "ok   <case>" or
// "FAIL <case>: ..." and the run stops at the first failure, so run.sh can
// name the case that catches each mutant. Synthetic SSIDs only.
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "drv.h"
#include "scan.h"
#include "scan_service.h"

// The Rust rules (scan_rules.rs).
void zr_scan_reinit(void);
int32_t zr_scan_request(void *, int, const zn_scan_station_t *, int, uint32_t *);
void zr_scan_started(void *, uint32_t, int32_t, int32_t, uint32_t, const zn_scan_station_t *, zn_scan_effects_t *);
void zr_scan_ended(void *, uint32_t, int32_t, const zn_scan_station_t *, zn_scan_effects_t *);
void zr_scan_cancel(void *, uint32_t, const zn_scan_station_t *, zn_scan_effects_t *);
void zr_scan_reset(void *, const zn_scan_station_t *, zn_scan_effects_t *);
int32_t zr_scan_state(void *, uint32_t, uint32_t *, int32_t *);
uint32_t zr_scan_running(void *);

static const zn_scan_rules_t rules = {
    NULL, zr_scan_request, zr_scan_started, zr_scan_ended, zr_scan_cancel,
    zr_scan_reset, zr_scan_state, zr_scan_running,
};

static int ups, downs, fail_up, lock_violations;
static uint32_t notified[16];
static int nnotified;

static void port_read(void *ctx, zn_scan_station_t *out) {
    (void)ctx;
    if (stub_lock_depth != 0) lock_violations++;
    out->ap = (uint8_t)drv_st.ap;
    out->active = (uint8_t)drv_st.active;
    out->status = drv_st.status;
    out->epoch = drv_st.epoch;
}

static int port_set(void *ctx, int on) {
    (void)ctx;
    if (stub_lock_depth != 0) lock_violations++;
    if (on) {
        ups++;
        if (fail_up) return fail_up;
    } else {
        downs++;
    }
    drv_set_active(on);
    return 0;
}

static void port_notify(void *ctx, uint32_t r) {
    (void)ctx;
    if (stub_lock_depth != 0) lock_violations++;
    if (nnotified < 16) notified[nnotified++] = r;
}

static const zn_scan_station_port_t port = {NULL, port_read, port_set, port_notify};

static const char *current;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s: line %d: %s\n", current, __LINE__, #c); exit(1); } } while (0)

// A call through a null table: name the case, so run.sh can tell who caught it.
static void on_segv(int sig) {
    (void)sig;
    printf("FAIL %s: segmentation fault\n", current);
    fflush(stdout);
    _Exit(1);
}

static uint32_t now;

static void fresh(const char *name) {
    current = name;
    zn_scan_reset(0);
    drv_reset();
    zr_scan_reinit();
    zn_scansvc_init(&rules, &port);
    zn_scansvc_open();
    ups = downs = fail_up = nnotified = 0;
    drv_st.epoch = 5;
    now += 100000;
}

static uint32_t ask(void) {
    uint32_t r = 0;
    int32_t e = 0;
    CHECK(zn_scansvc_request(0, now, &r, &e) == 0);
    CHECK(r != 0);
    return r;
}

static int32_t st(uint32_t r, uint32_t *t) {
    int32_t e;
    uint32_t dummy;
    return zn_scansvc_state(r, t ? t : &dummy, &e);
}

static void finish(void) {
    drv_complete();
    zn_scansvc_step(now);
}

static void case_activate(void) {
    fresh("activate and restore");
    uint32_t r = ask();
    CHECK(ups == 1 && drv_st.active);
    zn_scansvc_step(now);
    CHECK(st(r, NULL) == ZN_SCANSVC_WAITING);
    drv_heard(1, "net-a", -40, 4, 6);
    drv_heard(2, "", -50, 0, 1);
    finish();
    uint32_t t;
    CHECK(st(r, &t) == ZN_SCANSVC_DONE);
    CHECK(downs == 1 && !drv_st.active);
    CHECK(nnotified == 1 && notified[0] == r);
    // The rows stay readable through the table token with the station down.
    CHECK(zn_scan_count(t) == 1 && zn_scan_bss_count(t) == 2);
    zn_scan_bss_t b;
    CHECK(zn_scan_bss_get(t, 1, &b) == 0 && b.hidden == 1);
    zn_scansvc_cancel(r, now);
    CHECK(zn_scan_count(t) == ZN_SCAN_ESTALE);
    CHECK(st(r, NULL) == ZN_SCANSVC_STALE);
    CHECK(lock_violations == 0 && stub_lock_depth == 0);
    printf("ok   %s\n", current);
}

static void case_active_kept(void) {
    fresh("active station kept");
    drv_set_active(1);
    drv_st.status = 3;
    uint32_t r = ask();
    CHECK(ups == 0);
    finish();
    CHECK(st(r, NULL) == ZN_SCANSVC_DONE && downs == 0 && drv_st.active);
    printf("ok   %s\n", current);
}

static void case_join_meanwhile(void) {
    fresh("join or epoch change keeps station");
    uint32_t r = ask();
    drv_st.status = 1;  // the service starts a join
    finish();
    CHECK(st(r, NULL) == ZN_SCANSVC_DONE && downs == 0);
    fresh("join or epoch change keeps station");
    r = ask();
    drv_st.epoch++;  // join and leave: status is idle again
    finish();
    CHECK(st(r, NULL) == ZN_SCANSVC_DONE && downs == 0 && drv_st.active);
    printf("ok   %s\n", current);
}

static void case_refusals(void) {
    fresh("refusals touch no radio");
    uint32_t r;
    int32_t e;
    drv_st.status = 2;
    CHECK(zn_scansvc_request(0, now, &r, &e) == ZN_SCANSVC_JOINING && r == 0);
    drv_st.status = 0;
    drv_st.ap = 1;
    CHECK(zn_scansvc_request(0, now, &r, &e) == ZN_SCANSVC_AP);
    drv_st.ap = 0;
    CHECK(zn_scansvc_request(1, now, &r, &e) == ZN_SCANSVC_UNSUPPORTED);
    CHECK(ups == 0 && downs == 0 && drv_st.driver_calls == 0);
    printf("ok   %s\n", current);
}

static void case_readers(void) {
    fresh("compatible readers share one scan");
    uint32_t a = ask(), b = ask(), c = ask(), d = ask(), r;
    int32_t e;
    CHECK(zn_scansvc_request(0, now, &r, &e) == ZN_SCANSVC_FULL);
    CHECK(zn_scansvc_stats().starts == 1 && drv_st.driver_calls == 1 && ups == 1);
    zn_scansvc_cancel(b, now);
    CHECK(zr_scan_running(NULL) != 0);
    drv_heard(7, "net-b", -60, 0, 11);
    finish();
    uint32_t ta, tc, td;
    CHECK(st(a, &ta) == 1 && st(c, &tc) == 1 && st(d, &td) == 1 && ta == tc && tc == td);
    CHECK(st(b, NULL) == ZN_SCANSVC_STALE);
    CHECK(nnotified == 3 && downs == 1);
    zn_scansvc_cancel(a, now);
    zn_scansvc_cancel(c, now);
    CHECK(zn_scan_count(td) == 1);
    zn_scansvc_cancel(d, now);
    CHECK(zn_scan_count(td) == ZN_SCAN_ESTALE);
    printf("ok   %s\n", current);
}

static void case_cancel_drain(void) {
    fresh("cancel drains and late data");
    uint32_t a = ask();
    drv_heard(1, "old-net", -30, 0, 1);
    zn_scansvc_cancel(a, now);
    CHECK(downs == 1 && zr_scan_running(NULL) == 0);
    // The table drains: refused as busy before any radio switch.
    uint32_t r;
    int32_t e;
    int calls = drv_st.driver_calls;
    CHECK(zn_scansvc_request(0, now + 1000, &r, &e) == ZN_SCANSVC_BUSY);
    CHECK(ups == 1 && drv_st.driver_calls == calls);
    // Late result and completion of the old scan.
    drv_heard(2, "late-net", -20, 0, 1);
    drv_complete();
    zn_scansvc_step(now + 2000);
    uint32_t b = ask();
    drv_heard(3, "new-net", -50, 0, 3);
    finish();
    uint32_t t;
    CHECK(st(b, &t) == 1 && zn_scan_bss_count(t) == 1);
    zn_scan_bss_t row;
    CHECK(zn_scan_bss_get(t, 0, &row) == 0 && row.bssid[5] == 3);
    printf("ok   %s\n", current);
}

static void case_ends(void) {
    fresh("timeout and loss reach every reader");
    uint32_t a = ask(), b = ask();
    zn_scansvc_step(now + ZN_SCANSVC_TIMEOUT_MS + 1);
    CHECK(st(a, NULL) == -ZN_SCANSVC_TIMEOUT && st(b, NULL) == -ZN_SCANSVC_TIMEOUT);
    CHECK(downs == 1 && nnotified == 2);
    fresh("timeout and loss reach every reader");
    a = ask();
    drv_lose();
    zn_scansvc_step(now);
    CHECK(st(a, NULL) == -ZN_SCANSVC_LOST && downs == 1);
    printf("ok   %s\n", current);
}

static void case_radio(void) {
    fresh("radio failures");
    uint32_t a, b;
    int32_t e;
    fail_up = -5;
    CHECK(zn_scansvc_request(0, now, &a, &e) == 0);
    CHECK(st(a, NULL) == -ZN_SCANSVC_RADIO && downs == 0 && drv_st.driver_calls == 0);
    uint32_t t;
    CHECK(zn_scansvc_state(a, &t, &e) == -ZN_SCANSVC_RADIO && e == -5);
    zn_scansvc_cancel(a, now);
    // Interface up but driver refuses (itf bit clear): EPERM, then restored.
    fresh("radio failures");
    drv_st.active = 0;
    cyw43_state.itf_state = 0;
    // A port whose activation does not raise the driver bit.
    fail_up = 0;
    CHECK(zn_scansvc_request(0, now, &b, &e) == 0);
    // drv_set_active raised the bit, so force a refusal next time instead.
    zn_scansvc_cancel(b, now);
    drv_complete();
    zn_scansvc_step(now + 40000);
    now += 40000;
    drv_set_active(1);
    cyw43_state.itf_state = 0;
    CHECK(zn_scansvc_request(0, now, &b, &e) == 0);
    CHECK(zn_scansvc_state(b, &t, &e) == -ZN_SCANSVC_RADIO && e == -CYW43_EPERM);
    printf("ok   %s\n", current);
}

static void case_reset(void) {
    fresh("reset ends readers and restores");
    uint32_t a = ask(), b = ask();
    uint32_t t = zr_scan_running(NULL);
    zn_scansvc_reset(now);
    CHECK(zn_scan_poll(t, now) == ZN_SCAN_ECANCELLED);
    CHECK(downs == 1 && !drv_st.active && nnotified == 2);
    CHECK(st(a, NULL) == ZN_SCANSVC_STALE && st(b, NULL) == ZN_SCANSVC_STALE);
    CHECK(zr_scan_running(NULL) == 0);
    // Late results after the reset change nothing.
    drv_heard(9, "late-net", -10, 0, 1);
    zn_scansvc_step(now);
    CHECK(zn_scansvc_stats().ends == 0);
    printf("ok   %s\n", current);
}

static void case_share_refused(void) {
    fresh("joining or ap refuses sharing");
    drv_set_active(1);
    uint32_t a = ask(), r;
    int32_t e;
    int calls = drv_st.driver_calls;
    drv_st.status = 1;
    CHECK(zn_scansvc_request(0, now, &r, &e) == ZN_SCANSVC_JOINING && r == 0);
    drv_st.status = 0;
    drv_st.ap = 1;
    CHECK(zn_scansvc_request(0, now, &r, &e) == ZN_SCANSVC_AP && r == 0);
    drv_st.ap = 0;
    CHECK(ups == 0 && downs == 0 && drv_st.driver_calls == calls && nnotified == 0);
    CHECK(st(a, NULL) == ZN_SCANSVC_WAITING);
    uint32_t b = ask();
    CHECK(b != a && zn_scansvc_stats().starts == 1);
    printf("ok   %s\n", current);
}

static void case_failures_reclaimed(void) {
    fresh("four failures recover without cancel");
    uint32_t f[4];
    for (int i = 0; i < 4; i++) f[i] = ask();
    zn_scansvc_step(now + ZN_SCANSVC_TIMEOUT_MS + 1);
    for (int i = 0; i < 4; i++) CHECK(st(f[i], NULL) == -ZN_SCANSVC_TIMEOUT);
    // The table drains: refused, failures kept, no radio side effect.
    uint32_t r;
    int32_t e;
    int calls = drv_st.driver_calls, u = ups, d = downs;
    CHECK(zn_scansvc_request(0, now + ZN_SCANSVC_TIMEOUT_MS + 2, &r, &e) == ZN_SCANSVC_BUSY);
    CHECK(drv_st.driver_calls == calls && ups == u && downs == d);
    CHECK(st(f[0], NULL) == -ZN_SCANSVC_TIMEOUT);
    // After the drain, a new scan starts without anybody cancelling.
    now += ZN_SCAN_DRAIN_MS + ZN_SCANSVC_TIMEOUT_MS + 2;
    uint32_t n = ask();
    for (int i = 0; i < 4; i++) {
        CHECK(st(f[i], NULL) == ZN_SCANSVC_STALE);
        zn_scansvc_cancel(f[i], now);  // stale: changes nothing
    }
    CHECK(zr_scan_running(NULL) != 0);
    finish();
    CHECK(st(n, NULL) == ZN_SCANSVC_DONE);
    printf("ok   %s\n", current);
}

// Runs first: nothing has called zn_scansvc_init() yet, as after a hardware
// reset. fresh() cannot bring this state back.
static void case_before_init(void) {
    current = "calls before init";
    drv_reset();
    now = 1000;
    zn_scansvc_reset(now);
    CHECK(zn_scansvc_stats().resets == 0);
    uint32_t r = 77, t = 77;
    int32_t e = 77;
    CHECK(zn_scansvc_request(0, now, &r, &e) == ZN_SCANSVC_BUSY && r == 0 && e == 0);
    CHECK(zn_scansvc_stats().requests == 1 && zn_scansvc_stats().refused == 1);
    zn_scansvc_step(now);
    e = 77;
    CHECK(zn_scansvc_state(1, &t, &e) == ZN_SCANSVC_STALE && t == 0 && e == 0);
    zn_scansvc_cancel(1, now);
    zn_scansvc_reset(now);
    CHECK(drv_st.driver_calls == 0 && !drv_st.active && ups == 0 && downs == 0);
    // The service starts: the same caller asks again and gets its networks.
    zr_scan_reinit();
    zn_scansvc_init(&rules, &port);
    zn_scansvc_open();
    r = ask();
    CHECK(ups == 1 && drv_st.driver_calls == 1);
    drv_heard(1, "net-a", -40, 4, 6);
    finish();
    CHECK(st(r, &t) == ZN_SCANSVC_DONE && zn_scan_count(t) == 1);
    zn_scansvc_cancel(r, now);
    CHECK(lock_violations == 0 && stub_lock_depth == 0);
    printf("ok   %s\n", current);
}

// Sleep and wake, a soft reset, USB disk mode: the network service closes the
// scan service, resets it, and later starts it again. Apps ask at every point.
static void case_stop_restart(void) {
    fresh("closed from a stop to the next start");
    uint32_t a = ask(), r = 77, t = zr_scan_running(NULL);
    int32_t e = 77;
    int calls = drv_st.driver_calls;
    zn_scansvc_close();
    CHECK(zn_scansvc_request(0, now, &r, &e) == ZN_SCANSVC_BUSY && r == 0 && e == 0);
    CHECK(st(a, NULL) == ZN_SCANSVC_STALE);
    zn_scansvc_cancel(a, now);
    zn_scansvc_step(now + ZN_SCANSVC_TIMEOUT_MS + 1);
    CHECK(downs == 0 && nnotified == 0 && zr_scan_running(NULL) == t);
    // The reset ends the scan that was running. A stop that raised comes again.
    zn_scansvc_reset(now);
    CHECK(zn_scan_poll(t, now) == ZN_SCAN_ECANCELLED && zr_scan_running(NULL) == 0);
    CHECK(downs == 1 && !drv_st.active && nnotified == 1 && notified[0] == a);
    zn_scansvc_close();
    zn_scansvc_reset(now);
    CHECK(downs == 1 && nnotified == 1);
    drv_complete();
    // Stopped, and then in the middle of the start: refused, the radio alone.
    CHECK(zn_scansvc_request(0, now, &r, &e) == ZN_SCANSVC_BUSY);
    zr_scan_reinit();
    zn_scansvc_init(&rules, &port);
    CHECK(zn_scansvc_request(0, now, &r, &e) == ZN_SCANSVC_BUSY);
    CHECK(st(a, NULL) == ZN_SCANSVC_STALE);
    CHECK(ups == 1 && drv_st.driver_calls == calls && !zn_scan_active(now));
    // Started: the retry is accepted and completes.
    zn_scansvc_open();
    r = ask();
    CHECK(ups == 2 && drv_st.driver_calls == calls + 1);
    drv_heard(1, "net-a", -40, 4, 6);
    finish();
    CHECK(st(r, &t) == ZN_SCANSVC_DONE && zn_scan_count(t) == 1);
    CHECK(lock_violations == 0 && stub_lock_depth == 0);
    printf("ok   %s\n", current);
}

int main(void) {
    signal(SIGSEGV, on_segv);
    case_before_init();
    case_activate();
    case_active_kept();
    case_join_meanwhile();
    case_refusals();
    case_readers();
    case_cancel_drain();
    case_ends();
    case_radio();
    case_reset();
    case_share_refused();
    case_failures_reclaimed();
    case_stop_restart();
    printf("scan service host tests: ok\n");
    return 0;
}

// SPDX-License-Identifier: Apache-2.0
//
// N25 host harness: the BSSID projection of firmware/net/scan.c against the
// SET05 scripted driver stub. Each case prints "ok   <case>" or
// "FAIL <case>: <line>" and the run stops at the first failure, so run.sh
// can name the case that catches each mutant.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "scan.h"
#include "zeniba_scan_cyw43.h"

cyw43_t cyw43_state;
int stub_lock_depth;
int stub_lock_max;
static int unlocked_calls;

int cyw43_wifi_scan(cyw43_t *self, cyw43_wifi_scan_options_t *opts, void *env,
    int (*result_cb)(void *, const cyw43_ev_scan_result_t *)) {
    (void)opts;
    if (stub_lock_depth != 1) {
        unlocked_calls++;
    }
    if (self->itf_state == 0) {
        return -CYW43_EPERM;
    }
    self->wifi_scan_state = 1;
    self->wifi_scan_env = env;
    self->wifi_scan_cb = result_cb;
    return 0;
}

static const char *current;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s: line %d: %s\n", current, __LINE__, #c); exit(1); } } while (0)

static void deliver(void *env, const uint8_t bssid[6], const uint8_t *ssid, int len, int rssi, int auth, int channel) {
    cyw43_ev_scan_result_t r;
    memset(&r, 0xa5, sizeof r);
    memcpy(r.bssid, bssid, 6);
    r.ssid_len = (uint8_t)len;
    memcpy(r.ssid, ssid, len > 32 ? 32 : (size_t)len);
    r.rssi = (int16_t)rssi;
    r.auth_mode = (uint8_t)auth;
    r.channel = (uint16_t)channel;
    zn_scan_lock();
    cyw43_state.wifi_scan_cb(env, &r);
    zn_scan_unlock();
}

static void heard(int b, const char *ssid, int rssi, int auth, int channel) {
    if (cyw43_state.wifi_scan_state != 1) {
        return;
    }
    uint8_t bssid[6] = {2, 0, 0, 0, (uint8_t)(b >> 8), (uint8_t)b};
    deliver(cyw43_state.wifi_scan_env, bssid, (const uint8_t *)ssid, (int)strlen(ssid), rssi, auth, channel);
}

static void fresh(void) {
    zn_scan_reset(0);
    memset(&cyw43_state, 0, sizeof cyw43_state);
    cyw43_state.itf_state = 1;
}

static uint32_t start(uint32_t now) {
    uint32_t t = 0;
    CHECK(zn_scan_start(now, 8000, &t) == 0);
    return t;
}

static uint32_t finish(uint32_t t) {
    if (cyw43_state.wifi_scan_state == 1) {
        cyw43_state.wifi_scan_state = 2;
    }
    CHECK(zn_scan_poll(t, 1) == ZN_SCAN_DONE);
    return t;
}

static zn_scan_bss_t row(uint32_t t, int i) {
    zn_scan_bss_t r;
    CHECK(zn_scan_bss_get(t, i, &r) == 0);
    return r;
}

static int b_of(const zn_scan_bss_t *r) {
    return r->bssid[4] << 8 | r->bssid[5];
}

static void case_projections(void) {
    current = "both projections";
    fresh();
    uint32_t t = start(0);
    heard(1, "home", -40, 4, 6);
    heard(2, "home", -50, 4, 11); // second AP of the same network
    heard(3, "cafe", -60, 0, 1);
    heard(4, "", -45, 4, 3);      // hidden
    finish(t);
    CHECK(zn_scan_count(t) == 2 && zn_scan_hidden(t) == 1);
    CHECK(zn_scan_bss_count(t) == 4 && zn_scan_bss_overflow(t) == 0);
    zn_scan_bss_t r0 = row(t, 0), r1 = row(t, 1), r2 = row(t, 2), r3 = row(t, 3);
    CHECK(b_of(&r0) == 1 && b_of(&r1) == 4 && b_of(&r2) == 2 && b_of(&r3) == 3);
    CHECK(r0.bssid[0] == 2 && r0.ssid_len == 4 && memcmp(r0.ssid, "home", 4) == 0);
    CHECK(r0.channel == 6 && r0.rssi == -40 && r0.security == ZN_SCAN_SEC_RSN && !r0.hidden && r0.seen == 1);
    CHECK(r1.hidden && r1.ssid_len == 0 && r1.security == 4);
    CHECK(r3.security == 0 && r2.channel == 11);
    printf("ok   %s\n", current);
}

static void case_hidden(void) {
    current = "hidden";
    fresh();
    uint32_t t = start(0);
    const uint8_t nul3[3] = {0, 0, 0}, inner[3] = {'a', 0, 'b'};
    uint8_t b1[6] = {1, 1, 1, 1, 1, 1}, b2[6] = {1, 1, 1, 1, 1, 2}, b3[6] = {1, 1, 1, 1, 1, 3};
    deliver(cyw43_state.wifi_scan_env, b1, nul3, 3, -30, 1, 1);
    deliver(cyw43_state.wifi_scan_env, b2, (const uint8_t *)"", 0, -31, 0, 1);
    deliver(cyw43_state.wifi_scan_env, b3, inner, 3, -32, 0, 1);
    finish(t);
    CHECK(zn_scan_count(t) == 1 && zn_scan_hidden(t) == 2 && zn_scan_bss_count(t) == 3);
    zn_scan_bss_t r0 = row(t, 0), r1 = row(t, 1), r2 = row(t, 2);
    CHECK(r0.hidden == 1 && r0.ssid_len == 3 && memcmp(r0.ssid, nul3, 3) == 0);
    CHECK(r1.hidden == 1 && r1.ssid_len == 0);
    CHECK(r2.hidden == 0 && r2.ssid_len == 3 && memcmp(r2.ssid, inner, 3) == 0);
    printf("ok   %s\n", current);
}

static void case_bytes_and_lengths(void) {
    current = "byte-exact and lengths";
    fresh();
    uint32_t t = start(0);
    uint8_t raw[32];
    for (int i = 0; i < 32; i++) {
        raw[i] = (uint8_t)(0xe0 + i); // not UTF-8
    }
    uint8_t b[6] = {9, 9, 9, 9, 9, 1};
    zn_scan_stats_t before;
    zn_scan_get_stats(&before);
    deliver(cyw43_state.wifi_scan_env, b, raw, 32, -40, 0, 1);
    b[5] = 2;
    deliver(cyw43_state.wifi_scan_env, b, raw, 33, -10, 0, 1);  // malformed
    b[5] = 3;
    deliver(cyw43_state.wifi_scan_env, b, raw, 255, -10, 0, 1); // malformed
    b[5] = 4;
    deliver(cyw43_state.wifi_scan_env, b, raw, 31, -41, 0, 1);
    finish(t);
    zn_scan_stats_t after;
    zn_scan_get_stats(&after);
    CHECK(after.malformed == before.malformed + 2);
    CHECK(zn_scan_bss_count(t) == 2);
    zn_scan_bss_t r0 = row(t, 0), r1 = row(t, 1);
    CHECK(r0.ssid_len == 32 && memcmp(r0.ssid, raw, 32) == 0);
    CHECK(r1.ssid_len == 31 && memcmp(r1.ssid, raw, 31) == 0 && r1.ssid[31] == 0);
    printf("ok   %s\n", current);
}

static void case_duplicates(void) {
    current = "duplicates";
    fresh();
    uint32_t t = start(0);
    heard(7, "old", -70, 0, 1);
    heard(7, "new", -50, 4, 6);  // stronger: replaces every field
    heard(7, "weak", -80, 1, 11); // weaker: only seen
    heard(7, "same", -50, 2, 2);  // equal: only seen
    finish(t);
    CHECK(zn_scan_bss_count(t) == 1);
    zn_scan_bss_t r = row(t, 0);
    CHECK(r.ssid_len == 3 && memcmp(r.ssid, "new", 3) == 0 && r.rssi == -50);
    CHECK(r.security == 4 && r.channel == 6 && r.seen == 4);
    fresh();
    t = start(0);
    for (int i = 0; i < 300; i++) {
        heard(8, "x", -60, 0, 1);
    }
    finish(t);
    CHECK(row(t, 0).seen == 255);
    printf("ok   %s\n", current);
}

static void case_sorting(void) {
    current = "sorting";
    fresh();
    uint32_t t = start(0);
    int order[] = {5, 3, 9, 1, 7};
    for (int i = 0; i < 5; i++) {
        heard(order[i], "n", -55, 0, 1); // equal signal: BSSID order
    }
    heard(0x100, "n", 20, 0, 1);    // clamped to 0, strongest
    heard(0x200, "n", -300, 0, 1);  // clamped to -127, weakest
    finish(t);
    CHECK(zn_scan_bss_count(t) == 7);
    int want[] = {0x100, 1, 3, 5, 7, 9, 0x200};
    for (int i = 0; i < 7; i++) {
        zn_scan_bss_t r = row(t, i);
        CHECK(b_of(&r) == want[i]);
    }
    CHECK(row(t, 0).rssi == 0 && row(t, 6).rssi == -127);
    printf("ok   %s\n", current);
}

static void case_overflow(void) {
    current = "overflow";
    fresh();
    uint32_t t = start(0);
    // 40 BSSIDs in a scrambled order, rssi -100 + i for BSSID i.
    for (int k = 0; k < 40; k++) {
        int i = (k * 17) % 40;
        heard(i, "o", -100 + i, 0, 1);
    }
    heard(39, "o", -100 + 39, 0, 1);   // a duplicate is not overflow
    heard(100, "o", -100 + 16, 0, 1);  // ties the 24th: higher BSSID sorts after
    finish(t);
    CHECK(zn_scan_bss_count(t) == ZN_SCAN_BSS_MAX);
    CHECK(zn_scan_bss_overflow(t) == 17);
    zn_scan_stats_t s;
    zn_scan_get_stats(&s);
    for (int i = 0; i < 24; i++) {
        zn_scan_bss_t r = row(t, i);
        CHECK(b_of(&r) == 39 - i);
    }
    CHECK(zn_scan_bss_get(t, 24, &(zn_scan_bss_t){0}) == ZN_SCAN_EINVAL);
    CHECK(zn_scan_bss_get(t, -1, &(zn_scan_bss_t){0}) == ZN_SCAN_EINVAL);
    CHECK(zn_scan_count(t) == 1); // SET05 keeps one row for the name
    // Exactly 24 fills without overflow.
    fresh();
    t = start(0);
    for (int i = 0; i < 24; i++) {
        heard(i, "o", -60, 0, 1);
    }
    finish(t);
    CHECK(zn_scan_bss_count(t) == 24 && zn_scan_bss_overflow(t) == 0);
    printf("ok   %s\n", current);
}

static void case_security(void) {
    current = "security";
    fresh();
    uint32_t t = start(0);
    heard(1, "a", -40, 0xff, 1);
    heard(2, "b", -41, 0x08, 1); // only unknown bits
    heard(3, "c", -42, 0x03, 1);
    finish(t);
    CHECK(row(t, 0).security == 7 && row(t, 1).security == 0 && row(t, 2).security == 3);
    zn_scan_ap_t ap;
    CHECK(zn_scan_get(t, 1, &ap) == 0 && ap.secured == 1); // SET05: any bit
    printf("ok   %s\n", current);
}

static void case_stale(void) {
    current = "stale";
    fresh();
    uint32_t t = start(0);
    heard(1, "a", -40, 0, 1);
    void *old_env = cyw43_state.wifi_scan_env;
    uint8_t b[6] = {7, 7, 7, 7, 7, 7};
    deliver((void *)(uintptr_t)(t + 1), b, (const uint8_t *)"z", 1, -1, 0, 1); // wrong token
    finish(t);
    deliver(old_env, b, (const uint8_t *)"z", 1, -1, 0, 1); // after completion
    CHECK(zn_scan_bss_count(t) == 1);
    CHECK(zn_scan_bss_count(0) == ZN_SCAN_ESTALE && zn_scan_bss_count(t + 1) == ZN_SCAN_ESTALE);
    CHECK(zn_scan_bss_overflow(t + 1) == ZN_SCAN_ESTALE);
    CHECK(zn_scan_bss_get(t + 1, 0, &(zn_scan_bss_t){0}) == ZN_SCAN_ESTALE);
    // A new start forgets the rows, and they are unreadable while it runs.
    uint32_t t2 = start(2);
    CHECK(zn_scan_bss_count(t) == ZN_SCAN_ESTALE && zn_scan_bss_count(t2) == ZN_SCAN_ESTALE);
    heard(2, "b", -40, 0, 1);
    finish(t2);
    CHECK(zn_scan_bss_count(t2) == 1 && row(t2, 0).bssid[5] == 2);
    printf("ok   %s\n", current);
}

static void case_cancel_drain(void) {
    current = "cancel and drain";
    fresh();
    uint32_t t = start(0);
    heard(1, "a", -40, 0, 1);
    void *env = cyw43_state.wifi_scan_env;
    zn_scan_cancel(t, 100);
    CHECK(zn_scan_poll(t, 101) == ZN_SCAN_ECANCELLED);
    CHECK(zn_scan_bss_count(t) == ZN_SCAN_ESTALE);
    uint32_t t2 = 0;
    CHECK(zn_scan_start(200, 8000, &t2) == ZN_SCAN_EBUSY); // draining
    uint8_t b[6] = {1, 2, 3, 4, 5, 6};
    deliver(env, b, (const uint8_t *)"late", 4, -1, 0, 1); // ignored
    cyw43_state.wifi_scan_state = 2; // the old completion ends the drain
    t2 = start(300);
    heard(9, "n", -50, 0, 1);
    finish(t2);
    CHECK(zn_scan_bss_count(t2) == 1 && row(t2, 0).bssid[5] == 9);
    // Timeout and reset forget the rows too.
    fresh();
    t = start(0);
    heard(1, "a", -40, 0, 1);
    CHECK(zn_scan_poll(t, 8000) == ZN_SCAN_ETIMEDOUT && zn_scan_bss_count(t) == ZN_SCAN_ESTALE);
    fresh();
    t = start(0);
    heard(1, "a", -40, 0, 1);
    finish(t);
    zn_scan_cancel(t, 5);
    CHECK(zn_scan_bss_count(t) == ZN_SCAN_ESTALE);
    printf("ok   %s\n", current);
}

static void case_locks(void) {
    current = "lock ownership";
    CHECK(stub_lock_depth == 0 && stub_lock_max <= 2 && unlocked_calls == 0);
    printf("ok   %s\n", current);
}

int main(void) {
    case_projections();
    case_hidden();
    case_bytes_and_lengths();
    case_duplicates();
    case_sorting();
    case_overflow();
    case_security();
    case_stale();
    case_cancel_drain();
    case_locks();
    printf("scan host tests: ok\n");
    return 0;
}

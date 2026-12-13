// SPDX-License-Identifier: Apache-2.0
//
// Host test of the non-blocking Wi-Fi scan (c/zeniba_scan.c) against a
// scripted CYW43 driver that keeps the pinned driver's scan state rules:
// cyw43_wifi_scan() sets wifi_scan_state to 1 and stores env and callback,
// results reach the callback only while the state is 1, and completion sets
// it to 2. Covers success, duplicate access points, a full table, a busy
// start, timeout, cancel, draining, reset, failed starts that leave the driver active,
// a foreign or stuck driver scan, a scan replaced by another user, late
// callbacks, retries and malformed results. Run by the network-service-tests
// check.
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "zeniba_scan.h"
#include "zeniba_scan_cyw43.h"

cyw43_t cyw43_state;
int stub_lock_depth;
int stub_lock_max;

// How the next cyw43_wifi_scan() behaves.
static int next_rc;         // returned error, 0 for success
static int fail_after_set;  // set the driver state before returning next_rc
static int scan_calls;
static int scan_calls_unlocked;
static cyw43_wifi_scan_options_t last_opts;

int cyw43_wifi_scan(cyw43_t *self, cyw43_wifi_scan_options_t *opts, void *env,
    int (*result_cb)(void *, const cyw43_ev_scan_result_t *)) {
    scan_calls++;
    if (stub_lock_depth != 1) {
        scan_calls_unlocked++;
    }
    last_opts = *opts;
    if (self->itf_state == 0) {
        return -CYW43_EPERM;
    }
    if (next_rc != 0 && !fail_after_set) {
        return next_rc;
    }
    self->wifi_scan_state = 1;
    self->wifi_scan_env = env;
    self->wifi_scan_cb = result_cb;
    return next_rc;
}

// One escan partial result, delivered as cyw43_cb_process_async_event()
// does: only while the scan state is 1, from PendSV with the lock held.
static void heard_raw(const uint8_t *ssid, int len, int rssi, int auth, int channel) {
    if (cyw43_state.wifi_scan_state != 1) {
        return;
    }
    cyw43_ev_scan_result_t r;
    memset(&r, 0xa5, sizeof r);
    r.ssid_len = (uint8_t)len;
    memcpy(r.ssid, ssid, len > 32 ? 32 : (size_t)len);
    r.rssi = (int16_t)rssi;
    r.auth_mode = (uint8_t)auth;
    r.channel = (uint16_t)channel;
    zn_scan_lock();
    cyw43_state.wifi_scan_cb(cyw43_state.wifi_scan_env, &r);
    zn_scan_unlock();
}

static void heard(const char *ssid, int rssi, int auth, int channel) {
    heard_raw((const uint8_t *)ssid, (int)strlen(ssid), rssi, auth, channel);
}

// A callback that reaches zeniba_scan.c directly with some env, as a late
// driver poll might after the state changed under it.
static void late_call(void *cb_env) {
    cyw43_ev_scan_result_t r;
    memset(&r, 0, sizeof r);
    r.ssid_len = 4;
    memcpy(r.ssid, "late", 4);
    r.rssi = -10;
    r.channel = 1;
    int (*cb)(void *, const cyw43_ev_scan_result_t *) = cyw43_state.wifi_scan_cb;
    assert(cb != NULL);
    zn_scan_lock();
    cb(cb_env, &r);
    zn_scan_unlock();
}

static void complete(void) {
    if (cyw43_state.wifi_scan_state == 1) {
        cyw43_state.wifi_scan_state = 2;
    }
}

static zn_scan_stats_t st(void) {
    zn_scan_stats_t s;
    zn_scan_get_stats(&s);
    return s;
}

static uint32_t start_ok(uint32_t now) {
    uint32_t t = 0;
    assert(zn_scan_start(now, 8000, &t) == 0);
    assert(t != 0);
    assert(zn_scan_active(now));
    assert(cyw43_state.wifi_scan_state == 1);
    assert(cyw43_state.wifi_scan_env == (void *)(uintptr_t)t);
    return t;
}

static zn_scan_ap_t row(uint32_t t, int i) {
    zn_scan_ap_t ap;
    assert(zn_scan_get(t, i, &ap) == 0);
    return ap;
}

static int is(const zn_scan_ap_t *ap, const char *ssid, int rssi, int secured, int channel) {
    return ap->ssid_len == strlen(ssid) && memcmp(ap->ssid, ssid, ap->ssid_len) == 0 && ap->rssi == rssi
           && ap->secured == secured && ap->channel == channel;
}

static void fresh(void) {
    zn_scan_reset(0);
    memset(&cyw43_state, 0, sizeof cyw43_state);
    assert(!zn_scan_active(0)); // a reset chip ends any drain
    cyw43_state.itf_state = 1; // station interface up
    next_rc = 0;
    fail_after_set = 0;
}

static void test_radio_down(void) {
    fresh();
    cyw43_state.itf_state = 0;
    zn_scan_stats_t before = st();
    uint32_t t = 0;
    assert(zn_scan_start(100, 8000, &t) == -CYW43_EPERM);
    assert(t == 0 && !zn_scan_active(100));
    assert(cyw43_state.wifi_scan_state == 0);
    assert(st().failed == before.failed + 1);
    assert(zn_scan_poll(1, 200) == ZN_SCAN_ESTALE);
    printf("ok   radio down: start fails with -EPERM, nothing active\n");
}

static void test_success(void) {
    fresh();
    uint32_t t = start_ok(1000);
    // Every SSID, active scan.
    assert(last_opts.ssid_len == 0 && last_opts.scan_type == 0);
    assert(zn_scan_poll(t, 1001) == ZN_SCAN_RUNNING);
    assert(zn_scan_count(t) == ZN_SCAN_ESTALE);
    heard("cafe", -70, 0, 6);
    heard("office", -50, 4, 1);
    heard("lab", -60, 6, 11);
    assert(zn_scan_poll(t, 2000) == ZN_SCAN_RUNNING);
    complete();
    assert(zn_scan_poll(t, 2500) == ZN_SCAN_DONE);
    assert(!zn_scan_active(2500));
    assert(zn_scan_poll(t, 99999) == ZN_SCAN_DONE); // repeats, no timeout after the end
    assert(zn_scan_count(t) == 3);
    assert(zn_scan_hidden(t) == 0);
    zn_scan_ap_t a = row(t, 0), b = row(t, 1), c = row(t, 2);
    assert(is(&a, "office", -50, 1, 1) && a.seen == 1);
    assert(is(&b, "lab", -60, 1, 11));
    assert(is(&c, "cafe", -70, 0, 6));
    zn_scan_ap_t x;
    assert(zn_scan_get(t, 3, &x) == ZN_SCAN_EINVAL);
    assert(zn_scan_get(t, -1, &x) == ZN_SCAN_EINVAL);
    assert(zn_scan_get(t + 1, 0, &x) == ZN_SCAN_ESTALE);
    // The driver stops calling once complete; a stray call is late.
    uint32_t late = st().late;
    late_call((void *)(uintptr_t)t);
    assert(st().late == late + 1 && zn_scan_count(t) == 3);
    printf("ok   success: three networks sorted strongest first, results stay until the next start\n");
}

static void test_duplicates(void) {
    fresh();
    uint32_t t = start_ok(0);
    heard("mesh", -80, 4, 1);
    heard("mesh", -55, 4, 6);  // stronger AP of the same network
    heard("mesh", -65, 4, 11);
    heard("mesh", -40, 0, 3);  // same name, open: a separate row
    heard("mesh", -90, 6, 13); // WPA/WPA2 mixed is secured too: merges
    complete();
    assert(zn_scan_poll(t, 10) == ZN_SCAN_DONE);
    assert(zn_scan_count(t) == 2);
    zn_scan_ap_t a = row(t, 0), b = row(t, 1);
    assert(is(&a, "mesh", -40, 0, 3) && a.seen == 1);
    assert(is(&b, "mesh", -55, 1, 6) && b.seen == 4);
    printf("ok   duplicates: one row per name and security, strongest signal and its channel\n");
}

static void test_overflow(void) {
    fresh();
    uint32_t t = start_ok(0);
    // 40 distinct networks with signals -41..-80 in a scrambled order, then
    // a weaker duplicate of a kept one and a stronger repeat of an evicted one.
    char name[8];
    for (int k = 0; k < 40; k++) {
        int i = (k * 17) % 40;
        snprintf(name, sizeof name, "n%02d", i);
        heard(name, -41 - i, 4, 1 + i % 13);
    }
    heard("n00", -90, 4, 2);
    heard("n39", -30, 4, 9);
    complete();
    assert(zn_scan_poll(t, 10) == ZN_SCAN_DONE);
    assert(zn_scan_count(t) == ZN_SCAN_MAX);
    zn_scan_ap_t first = row(t, 0);
    assert(is(&first, "n39", -30, 1, 9));
    zn_scan_ap_t n00 = row(t, 1);
    assert(is(&n00, "n00", -41, 1, 1) && n00.seen == 2);
    for (int i = 2; i < ZN_SCAN_MAX; i++) {
        zn_scan_ap_t r = row(t, i);
        snprintf(name, sizeof name, "n%02d", i - 1);
        assert(is(&r, name, -41 - (i - 1), 1, 1 + (i - 1) % 13));
    }
    zn_scan_stats_t s = st();
    assert(s.dropped >= 24);
    printf("ok   overflow: 41 networks keep the %d strongest, %u dropped\n", ZN_SCAN_MAX, (unsigned)s.dropped);
}

static void test_busy_and_retry(void) {
    fresh();
    uint32_t t = start_ok(0);
    heard("one", -50, 0, 1);
    uint32_t t2 = 0;
    assert(zn_scan_start(10, 8000, &t2) == ZN_SCAN_EBUSY && t2 == 0);
    assert(zn_scan_poll(t, 20) == ZN_SCAN_RUNNING);
    complete();
    assert(zn_scan_poll(t, 30) == ZN_SCAN_DONE && zn_scan_count(t) == 1);
    // A new start forgets the old results at once.
    uint32_t t3 = start_ok(40);
    assert(t3 != t);
    assert(zn_scan_count(t) == ZN_SCAN_ESTALE && zn_scan_poll(t, 41) == ZN_SCAN_ESTALE);
    heard("two", -60, 4, 2);
    complete();
    assert(zn_scan_poll(t3, 50) == ZN_SCAN_DONE && zn_scan_count(t3) == 1);
    zn_scan_ap_t r = row(t3, 0);
    assert(is(&r, "two", -60, 1, 2));
    // Timeouts out of range change nothing.
    uint32_t t4 = 0;
    assert(zn_scan_start(60, ZN_SCAN_TIMEOUT_MIN_MS - 1, &t4) == ZN_SCAN_EINVAL);
    assert(zn_scan_start(60, ZN_SCAN_TIMEOUT_MAX_MS + 1, &t4) == ZN_SCAN_EINVAL);
    assert(t4 == 0 && zn_scan_count(t3) == 1);
    printf("ok   busy: a second start is refused, a new start replaces finished results\n");
}

static void test_timeout(void) {
    fresh();
    zn_scan_stats_t before = st();
    uint32_t t = start_ok(5000);
    heard("partial", -50, 0, 1);
    assert(zn_scan_poll(t, 5000 + 7999) == ZN_SCAN_RUNNING);
    assert(zn_scan_poll(t, 5000 + 8000) == ZN_SCAN_ETIMEDOUT);
    // The completion may only be late: the scan drains.
    assert(cyw43_state.wifi_scan_state == 1 && zn_scan_active(13000));
    assert(zn_scan_poll(t, 5000 + 9000) == ZN_SCAN_ETIMEDOUT);
    assert(zn_scan_count(t) == ZN_SCAN_ESTALE);
    zn_scan_stats_t s = st();
    assert(s.timeouts == before.timeouts + 1 && s.unstuck == before.unstuck);
    // A result the driver had queued arrives late and changes nothing.
    late_call((void *)(uintptr_t)t);
    assert(st().late == s.late + 1);
    // No completion ever: the drain ends and the driver is idle again instead
    // of reporting the scan for ever.
    uint32_t idle_at = 5000 + 8000 + ZN_SCAN_DRAIN_MS;
    assert(zn_scan_active(idle_at - 1));
    assert(!zn_scan_active(idle_at) && cyw43_state.wifi_scan_state == 0);
    assert(st().unstuck == before.unstuck + 1);
    // Retry: fresh results only.
    uint32_t t2 = start_ok(idle_at);
    heard("fresh", -45, 4, 6);
    complete();
    assert(zn_scan_poll(t2, idle_at + 100) == ZN_SCAN_DONE && zn_scan_count(t2) == 1);
    zn_scan_ap_t r = row(t2, 0);
    assert(is(&r, "fresh", -45, 1, 6));
    printf("ok   timeout: the scan ends, the driver is idle after the drain, a retry sees only its own results\n");
}

static void test_tick_wrap(void) {
    fresh();
    uint32_t t = start_ok(0xfffff000u);
    assert(zn_scan_poll(t, 0xffffffffu) == ZN_SCAN_RUNNING);
    assert(zn_scan_poll(t, 0x00000f00u) == ZN_SCAN_RUNNING); // 7936 ms later
    assert(zn_scan_poll(t, 0x00001000u) == ZN_SCAN_ETIMEDOUT);
    printf("ok   timeout across a tick counter wrap\n");
}

static void test_cancel(void) {
    fresh();
    zn_scan_stats_t before = st();
    uint32_t t = start_ok(0);
    heard("x", -50, 0, 1);
    zn_scan_cancel(t + 7, 1); // not current: ignored
    assert(zn_scan_poll(t, 1) == ZN_SCAN_RUNNING);
    zn_scan_cancel(0, 1);
    assert(zn_scan_poll(t, 1) == ZN_SCAN_RUNNING);
    zn_scan_cancel(t, 1);
    assert(zn_scan_poll(t, 2) == ZN_SCAN_ECANCELLED);
    assert(zn_scan_count(t) == ZN_SCAN_ESTALE);
    // The firmware still scans: its results are ignored, and a new start
    // waits for its completion, which would otherwise end the new scan.
    heard("after", -40, 0, 1);
    late_call((void *)(uintptr_t)t);
    assert(st().late == before.late + 2);
    assert(zn_scan_active(3));
    uint32_t t1 = 0;
    int calls = scan_calls;
    assert(zn_scan_start(3, 8000, &t1) == ZN_SCAN_EBUSY && t1 == 0 && scan_calls == calls);
    assert(cyw43_state.wifi_scan_state == 1);
    complete();
    assert(!zn_scan_active(4));
    assert(st().cancelled == before.cancelled + 1 && st().unstuck == before.unstuck);
    // Cancelling a finished scan forgets its results.
    uint32_t t2 = start_ok(10);
    heard("y", -50, 0, 1);
    complete();
    assert(zn_scan_poll(t2, 11) == ZN_SCAN_DONE);
    zn_scan_cancel(t2, 12);
    assert(zn_scan_count(t2) == ZN_SCAN_ESTALE && zn_scan_poll(t2, 12) == ZN_SCAN_ECANCELLED);
    assert(st().cancelled == before.cancelled + 1); // nothing was running
    printf("ok   cancel: the old scan drains, late results are ignored, finished results are forgotten\n");
}

// A scan given up at `gone`, and its events `late_ms` later: an old row and
// the old completion reach nobody, and the next scan sees only its own rows.
static void old_events_after(uint32_t timeout, uint32_t gone, uint32_t late_ms, int cancel) {
    fresh();
    const uint32_t t0 = 0xffffc000u; // the tick counter wraps on the way
    uint32_t t = 0;
    assert(zn_scan_start(t0, timeout, &t) == 0);
    if (cancel) {
        zn_scan_cancel(t, t0 + gone);
        assert(zn_scan_poll(t, t0 + gone) == ZN_SCAN_ECANCELLED);
    } else {
        assert(gone >= timeout);
        assert(zn_scan_poll(t, t0 + gone) == ZN_SCAN_ETIMEDOUT);
    }
    // Retry all the way: every start is refused and sends nothing.
    int calls = scan_calls;
    uint32_t t2 = 0;
    for (uint32_t ms = 0; ms < late_ms; ms += 500) {
        assert(zn_scan_start(t0 + gone + ms, 8000, &t2) == ZN_SCAN_EBUSY);
        assert(zn_scan_active(t0 + gone + ms));
    }
    assert(t2 == 0 && scan_calls == calls);
    uint32_t now = t0 + gone + late_ms;
    uint32_t late = st().late;
    heard("old", -20, 0, 1);
    assert(st().late == late + 1);
    complete();
    // The completion ends the drain at once.
    t2 = start_ok(now);
    assert(zn_scan_poll(t2, now + 1) == ZN_SCAN_RUNNING);
    heard("new", -50, 4, 6);
    complete();
    assert(zn_scan_poll(t2, now + 2) == ZN_SCAN_DONE && zn_scan_count(t2) == 1);
    zn_scan_ap_t r = row(t2, 0);
    assert(is(&r, "new", -50, 1, 6));
}

static void test_old_events(void) {
    static const uint32_t late[] = {1, 5000, 6000, 12000, 29999, ZN_SCAN_DRAIN_MS - 1};
    for (size_t i = 0; i < sizeof late / sizeof late[0]; i++) {
        old_events_after(8000, 0, late[i], 1);
        old_events_after(8000, 500, late[i], 1);
        old_events_after(ZN_SCAN_TIMEOUT_MAX_MS, ZN_SCAN_TIMEOUT_MAX_MS - 1, late[i], 1);
        old_events_after(ZN_SCAN_TIMEOUT_MIN_MS, ZN_SCAN_TIMEOUT_MIN_MS, late[i], 0);
        old_events_after(8000, 8000, late[i], 0); // the helper's default
        old_events_after(ZN_SCAN_TIMEOUT_MAX_MS, ZN_SCAN_TIMEOUT_MAX_MS, late[i], 0);
        old_events_after(8000, 40000, late[i], 0); // polled late
    }
    // Wherever a scan is given up, the drain outlasts the latest completion
    // that a scan with the maximum timeout would have accepted.
    assert(ZN_SCAN_DRAIN_MS >= ZN_SCAN_TIMEOUT_MAX_MS);
    printf("ok   old events: a row and completion up to %d ms after a cancel or timeout reach no new scan\n",
        ZN_SCAN_DRAIN_MS - 1);
}

static void test_drain_expires(void) {
    fresh();
    zn_scan_stats_t before = st();
    // A cancelled scan whose completion never arrives blocks for a bounded time.
    uint32_t t = start_ok(0xffffff00u);
    zn_scan_cancel(t, 0xffffff80u);
    uint32_t t1 = 0;
    uint32_t last = 0xffffff80u + ZN_SCAN_DRAIN_MS - 1; // across the tick wrap
    assert(zn_scan_start(last, 8000, &t1) == ZN_SCAN_EBUSY);
    // Cancelling or resetting again does not extend it.
    zn_scan_cancel(t, last);
    zn_scan_reset(last);
    assert(zn_scan_active(last));
    uint32_t t2 = start_ok(last + 1);
    assert(st().unstuck == before.unstuck + 1);
    complete();
    assert(zn_scan_poll(t2, last + 2) == ZN_SCAN_DONE);
    // A completion that nobody polled before the cancel leaves nothing to drain.
    uint32_t t3 = start_ok(last + 3);
    complete();
    zn_scan_cancel(t3, last + 4);
    assert(!zn_scan_active(last + 4));
    printf("ok   drain: ends at the completion, or after %d ms without one\n", ZN_SCAN_DRAIN_MS);
}

static int foreign_cb(void *env, const cyw43_ev_scan_result_t *res);

static void test_drain_foreign(void) {
    static int other;
    // Another user takes the driver over while ours drains. Neither their
    // completion nor the stuck-scan rule shortens the drain.
    for (int finished = 0; finished < 2; finished++) {
        fresh();
        uint32_t t = start_ok(0);
        zn_scan_cancel(t, 100);
        cyw43_state.wifi_scan_cb = foreign_cb;
        cyw43_state.wifi_scan_env = &other;
        if (finished) {
            complete();
        }
        uint32_t t2 = 0;
        for (uint32_t ms = 100; ms < 100 + ZN_SCAN_DRAIN_MS; ms += 100) {
            assert(zn_scan_start(ms, 8000, &t2) == ZN_SCAN_EBUSY && t2 == 0);
        }
        uint32_t end = 100 + ZN_SCAN_DRAIN_MS;
        if (!finished) {
            // Still theirs: its own clock starts only now.
            assert(zn_scan_start(end, 8000, &t2) == ZN_SCAN_EBUSY);
            assert(zn_scan_start(end + ZN_SCAN_STUCK_MS - 1, 8000, &t2) == ZN_SCAN_EBUSY);
            assert(cyw43_state.wifi_scan_cb == foreign_cb && cyw43_state.wifi_scan_state == 1);
            end += ZN_SCAN_STUCK_MS;
        }
        t2 = start_ok(end);
        complete();
        assert(zn_scan_poll(t2, end + 1) == ZN_SCAN_DONE);
    }
    printf("ok   drain with a foreign scan: the full time applies\n");
}

static void test_driver_reset(void) {
    fresh();
    zn_scan_stats_t before = st();
    uint32_t t = start_ok(0);
    heard("partial", -50, 0, 1);
    cyw43_state.wifi_scan_state = 0; // cyw43_init()
    assert(zn_scan_poll(t, 10) == ZN_SCAN_ELOST);
    assert(st().lost == before.lost + 1 && zn_scan_count(t) == ZN_SCAN_ESTALE);
    uint32_t t2 = start_ok(11);
    complete();
    assert(zn_scan_poll(t2, 12) == ZN_SCAN_DONE);
    printf("ok   driver reset: a partial table is not reported as complete\n");
}

static void test_reset(void) {
    fresh();
    uint32_t t = start_ok(0);
    heard("before-sleep", -50, 0, 1);
    // Sleep, USB disk mode or a new VM: _zeniba_net.init() resets.
    zn_scan_reset(0);
    assert(zn_scan_poll(t, 1) == ZN_SCAN_ECANCELLED);
    late_call((void *)(uintptr_t)t);
    // A soft reset keeps C statics and driver state. The scan of the earlier
    // VM drains, and one that lost its completion is cleared at the next
    // start after the drain time.
    uint32_t t1 = 0;
    assert(zn_scan_start(10, 8000, &t1) == ZN_SCAN_EBUSY);
    zn_scan_stats_t before = st();
    uint32_t t2 = start_ok(ZN_SCAN_DRAIN_MS);
    assert(t2 != t && st().unstuck == before.unstuck + 1);
    complete();
    assert(zn_scan_poll(t2, ZN_SCAN_DRAIN_MS + 10) == ZN_SCAN_DONE && zn_scan_count(t2) == 0);
    printf("ok   reset: a running scan is cancelled, an orphaned driver scan of ours is cleared\n");
}

static void test_failed_start_leaves_driver_active(void) {
    fresh();
    next_rc = -5;
    fail_after_set = 1;
    uint32_t t = 0;
    assert(zn_scan_start(0, 8000, &t) == -5 && t == 0);
    // The driver marked the scan active before failing; it is idle again.
    assert(cyw43_state.wifi_scan_state == 0 && !zn_scan_active(0));
    next_rc = 3; // positive errors come back negated
    fail_after_set = 0;
    assert(zn_scan_start(0, 8000, &t) == -3);
    next_rc = 0;
    uint32_t t2 = start_ok(10);
    heard("ok", -50, 0, 1);
    complete();
    assert(zn_scan_poll(t2, 11) == ZN_SCAN_DONE && zn_scan_count(t2) == 1);
    printf("ok   failed start: the driver is not left active, the next start works\n");
}

static int foreign_cb(void *env, const cyw43_ev_scan_result_t *res) {
    (void)env;
    (void)res;
    return 0;
}

static void test_foreign_and_stuck(void) {
    fresh();
    static int a, b;
    // Another user's scan is running: refused.
    cyw43_state.wifi_scan_state = 1;
    cyw43_state.wifi_scan_cb = foreign_cb;
    cyw43_state.wifi_scan_env = &a;
    uint32_t t = 0;
    int calls = scan_calls;
    assert(zn_scan_start(1000, 8000, &t) == ZN_SCAN_EBUSY);
    assert(zn_scan_start(1000 + ZN_SCAN_STUCK_MS - 1, 8000, &t) == ZN_SCAN_EBUSY);
    // A different foreign scan restarts the clock.
    cyw43_state.wifi_scan_env = &b;
    assert(zn_scan_start(1000 + ZN_SCAN_STUCK_MS, 8000, &t) == ZN_SCAN_EBUSY);
    assert(scan_calls == calls && t == 0);
    assert(cyw43_state.wifi_scan_cb == foreign_cb);
    // The same one still active ZN_SCAN_STUCK_MS later lost its completion.
    zn_scan_stats_t before = st();
    t = start_ok(1000 + 2 * ZN_SCAN_STUCK_MS);
    assert(st().unstuck == before.unstuck + 1);
    complete();
    assert(zn_scan_poll(t, 1000 + 2 * ZN_SCAN_STUCK_MS + 5) == ZN_SCAN_DONE);
    // A foreign scan that finished normally is no obstacle.
    cyw43_state.wifi_scan_state = 2;
    cyw43_state.wifi_scan_cb = foreign_cb;
    uint32_t t2 = start_ok(100000);
    zn_scan_cancel(t2, 100001);
    printf("ok   foreign scan: refused while it may be running, taken over once stuck\n");
}

static void test_lost(void) {
    fresh();
    static int other;
    uint32_t t = start_ok(0);
    heard("mine", -50, 0, 1);
    // network.WLAN.scan() starts its own scan: the driver forgets ours.
    cyw43_state.wifi_scan_state = 1;
    cyw43_state.wifi_scan_cb = foreign_cb;
    cyw43_state.wifi_scan_env = &other;
    zn_scan_stats_t before = st();
    assert(zn_scan_poll(t, 10) == ZN_SCAN_ELOST);
    assert(st().lost == before.lost + 1);
    // Theirs is left alone.
    assert(cyw43_state.wifi_scan_state == 1 && cyw43_state.wifi_scan_cb == foreign_cb);
    assert(zn_scan_count(t) == ZN_SCAN_ESTALE && zn_scan_active(10));
    zn_scan_cancel(t, 11);
    assert(cyw43_state.wifi_scan_state == 1);
    // Their completion does not prove that ours is over: the firmware may
    // still send events of both. The full drain time applies.
    complete();
    uint32_t t2 = 0;
    assert(zn_scan_start(12, 8000, &t2) == ZN_SCAN_EBUSY);
    assert(zn_scan_start(10 + ZN_SCAN_DRAIN_MS - 1, 8000, &t2) == ZN_SCAN_EBUSY && t2 == 0);
    t2 = start_ok(10 + ZN_SCAN_DRAIN_MS);
    complete();
    assert(zn_scan_poll(t2, 10 + ZN_SCAN_DRAIN_MS) == ZN_SCAN_DONE);
    printf("ok   lost: a scan replaced by another driver user ends without touching theirs\n");
}

static void test_malformed(void) {
    fresh();
    zn_scan_stats_t before = st();
    uint32_t t = start_ok(0);
    const uint8_t nul3[3] = {0, 0, 0};
    const uint8_t latin1[4] = {'c', 0xe9, 0xff, 0xfe};
    const uint8_t inner_nul[3] = {'a', 0, 'b'};
    uint8_t full[32];
    memset(full, 'z', sizeof full);
    heard_raw((const uint8_t *)"", 0, -30, 4, 1);  // hidden
    heard_raw(nul3, 3, -30, 4, 1);                 // hidden, padded
    heard_raw(full, 33, -30, 4, 1);                // impossible length
    heard_raw(full, 255, -30, 4, 1);               // impossible length
    heard_raw(latin1, 4, -61, 0, 1);               // not UTF-8: kept as bytes
    heard_raw(inner_nul, 3, -62, 0, 2);            // not hidden: kept
    heard_raw(full, 32, -63, 0, 3);                // maximum length
    heard("hot", 5, 0, 0);                         // positive dBm, no channel
    heard("cold", -200, 1, 15);                    // below range, channel 15
    heard("wide", -70, 2, 0x0124);                 // high byte set
    complete();
    assert(zn_scan_poll(t, 1) == ZN_SCAN_DONE);
    assert(zn_scan_hidden(t) == 2);
    assert(zn_scan_count(t) == 6);
    zn_scan_ap_t r0 = row(t, 0), r1 = row(t, 1), r2 = row(t, 2), r3 = row(t, 3), r4 = row(t, 4), r5 = row(t, 5);
    assert(is(&r0, "hot", 0, 0, 0));
    assert(r1.ssid_len == 4 && memcmp(r1.ssid, latin1, 4) == 0 && r1.rssi == -61);
    assert(r2.ssid_len == 3 && memcmp(r2.ssid, inner_nul, 3) == 0 && r2.channel == 2);
    assert(r3.ssid_len == 32 && memcmp(r3.ssid, full, 32) == 0);
    assert(is(&r4, "wide", -70, 1, 0));
    assert(is(&r5, "cold", -127, 1, 0));
    zn_scan_stats_t s = st();
    assert(s.hidden == before.hidden + 2 && s.malformed == before.malformed + 2);
    assert(s.results == before.results + 10);
    printf("ok   malformed: hidden and impossible lengths counted, odd bytes, signal and channel clamped\n");
}

static void test_ties_sorted(void) {
    fresh();
    uint32_t t = start_ok(0);
    heard("b", -50, 4, 1);
    heard("ab", -50, 0, 1);
    heard("a", -50, 4, 1);
    heard("a", -50, 0, 1);
    complete();
    assert(zn_scan_poll(t, 1) == ZN_SCAN_DONE && zn_scan_count(t) == 4);
    zn_scan_ap_t r0 = row(t, 0), r1 = row(t, 1), r2 = row(t, 2), r3 = row(t, 3);
    assert(is(&r0, "a", -50, 0, 1) && is(&r1, "a", -50, 1, 1));
    assert(is(&r2, "ab", -50, 0, 1) && is(&r3, "b", -50, 1, 1));
    printf("ok   equal signals sort by name bytes, open first\n");
}

int main(void) {
    test_radio_down();
    test_success();
    test_duplicates();
    test_overflow();
    test_busy_and_retry();
    test_timeout();
    test_tick_wrap();
    test_cancel();
    test_old_events();
    test_drain_expires();
    test_drain_foreign();
    test_driver_reset();
    test_reset();
    test_failed_start_leaves_driver_active();
    test_foreign_and_stuck();
    test_lost();
    test_malformed();
    test_ties_sorted();
    assert(stub_lock_depth == 0);
    assert(stub_lock_max <= 2); // the callback inside a held lock at most
    assert(scan_calls_unlocked == 0);
    printf("host_scan: ok\n");
    return 0;
}

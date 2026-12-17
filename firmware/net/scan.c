// SPDX-License-Identifier: Apache-2.0
//
// Plan row N25. See scan.h. scan_port.h supplies the driver and the lock:
// the pinned cyw43-driver with CYW43_THREAD_ENTER on the badge, a scripted
// stub in the host tests (experiment/netnative/test/scan).
#include "scan.h"

#include <stdbool.h>
#include <string.h>

// Angle brackets: the include path decides, so the host test can put its
// stub first.
#include <scan_port.h>

enum { S_IDLE = 0, S_RUNNING, S_DONE, S_ENDED };

static struct {
    volatile uint8_t state;
    uint8_t count;
    uint16_t hidden;
    uint32_t token;  // current scan, 0 for none
    uint32_t seq;    // last token handed out
    uint32_t start_ms;
    uint32_t timeout_ms;
    int result;      // the error of an S_ENDED scan
    // A foreign scan that looked active at a refused start.
    bool foreign_seen;
    bool draining;   // a scan of ours was given up, see start_drain()
    uint32_t drain_since;
    void *foreign_env;
    uint32_t foreign_since;
    zn_scan_ap_t rows[ZN_SCAN_MAX];
    // The BSSID projection (N25), filled by the same callback.
    uint8_t bss_count;
    uint16_t bss_overflow;
    zn_scan_bss_t bss[ZN_SCAN_BSS_MAX];
} s;

static zn_scan_stats_t stats;

static int on_result(void *env, const cyw43_ev_scan_result_t *res);

static bool driver_ours(uint32_t token) {
    return cyw43_state.wifi_scan_cb == on_result && (uintptr_t)cyw43_state.wifi_scan_env == token;
}

// Starts the drain of the running scan, which is being given up. Call with
// the lock held.
static void start_drain(uint32_t now_ms) {
    if (cyw43_state.wifi_scan_state == 0 || (driver_ours(s.token) && cyw43_state.wifi_scan_state != 1)) {
        return; // the chip was reset, or the scan completed unseen
    }
    s.draining = true;
    s.drain_since = now_ms;
}

// Whether a scan that was given up may still send events. Only its own
// completion or a chip reset ends the drain early. Once another user has
// taken over the driver, a completion proves nothing, so the full time runs.
// Call with the lock held, no scan running.
static bool draining(uint32_t now_ms) {
    if (!s.draining) {
        return false;
    }
    bool ours = cyw43_state.wifi_scan_cb == on_result;
    if (cyw43_state.wifi_scan_state == 0 || (ours && cyw43_state.wifi_scan_state != 1)) {
        s.draining = false;
        return false;
    }
    if ((uint32_t)(now_ms - s.drain_since) < ZN_SCAN_DRAIN_MS) {
        return true;
    }
    s.draining = false;
    if (ours) {
        // The completion was lost. Hand the driver back idle.
        cyw43_state.wifi_scan_state = 0;
        stats.unstuck++;
    }
    return false;
}

static void end(int result) {
    s.state = S_ENDED;
    s.result = result;
    s.count = 0;
    s.bss_count = 0;
    s.bss_overflow = 0;
}

static bool all_nul(const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) {
        if (p[i] != 0) {
            return false;
        }
    }
    return true;
}

// Strongest first, then SSID bytes, then open before secured: the order does
// not depend on the order of the driver's results.
static int compare(const zn_scan_ap_t *a, const zn_scan_ap_t *b) {
    if (a->rssi != b->rssi) {
        return a->rssi > b->rssi ? -1 : 1;
    }
    size_t n = a->ssid_len < b->ssid_len ? a->ssid_len : b->ssid_len;
    int c = memcmp(a->ssid, b->ssid, n);
    if (c != 0) {
        return c;
    }
    if (a->ssid_len != b->ssid_len) {
        return a->ssid_len < b->ssid_len ? -1 : 1;
    }
    return (int)a->secured - (int)b->secured;
}

static void sort_rows(void) {
    for (int i = 1; i < s.count; i++) {
        zn_scan_ap_t row = s.rows[i];
        int j = i - 1;
        while (j >= 0 && compare(&s.rows[j], &row) > 0) {
            s.rows[j + 1] = s.rows[j];
            j--;
        }
        s.rows[j + 1] = row;
    }
}

// BSSID projection order: strongest first, then BSSID bytes, lowest first.
// Two rows never share a BSSID, so the order is total.
static int compare_bss(const zn_scan_bss_t *a, const zn_scan_bss_t *b) {
    if (a->rssi != b->rssi) {
        return a->rssi > b->rssi ? -1 : 1;
    }
    return memcmp(a->bssid, b->bssid, sizeof(a->bssid));
}

static void sort_bss(void) {
    for (int i = 1; i < s.bss_count; i++) {
        zn_scan_bss_t row = s.bss[i];
        int j = i - 1;
        while (j >= 0 && compare_bss(&s.bss[j], &row) > 0) {
            s.bss[j + 1] = s.bss[j];
            j--;
        }
        s.bss[j + 1] = row;
    }
}

// Records one valid observation (len <= 32, fields clamped) in the BSSID
// projection. Called with the lock held, from the callback.
static void add_bss(const cyw43_ev_scan_result_t *res, size_t len, bool hidden, int16_t rssi, uint8_t channel) {
    zn_scan_bss_t obs;
    memset(&obs, 0, sizeof(obs));
    memcpy(obs.bssid, res->bssid, sizeof(obs.bssid));
    memcpy(obs.ssid, res->ssid, len);
    obs.ssid_len = (uint8_t)len;
    obs.hidden = hidden;
    obs.security = res->auth_mode & ZN_SCAN_SEC_KNOWN;
    obs.channel = channel;
    obs.seen = 1;
    obs.rssi = rssi;

    for (int i = 0; i < s.bss_count; i++) {
        zn_scan_bss_t *r = &s.bss[i];
        if (memcmp(r->bssid, obs.bssid, sizeof(obs.bssid)) == 0) {
            uint8_t seen = r->seen < 255 ? (uint8_t)(r->seen + 1) : 255;
            if (rssi > r->rssi) {
                *r = obs;
            }
            r->seen = seen;
            return;
        }
    }
    if (s.bss_count < ZN_SCAN_BSS_MAX) {
        s.bss[s.bss_count++] = obs;
        return;
    }
    // Full: the row that sorts last makes way for one that sorts before it.
    zn_scan_bss_t *last = &s.bss[0];
    for (int i = 1; i < s.bss_count; i++) {
        if (compare_bss(&s.bss[i], last) > 0) {
            last = &s.bss[i];
        }
    }
    if (s.bss_overflow < 0xffff) {
        s.bss_overflow++;
    }
    stats.bss_overflow++;
    if (compare_bss(&obs, last) < 0) {
        *last = obs;
    }
}

// The driver's callback, from its PendSV poll with the lock held. Copies one
// result into each table; never allocates.
static int on_result(void *env, const cyw43_ev_scan_result_t *res) {
    if (s.state != S_RUNNING || (uintptr_t)env != s.token || res == NULL) {
        stats.late++;
        return 0;
    }
    stats.results++;
    size_t len = res->ssid_len;
    if (len > ZN_SCAN_SSID_MAX) {
        stats.malformed++;
        return 0;
    }
    uint8_t channel = (res->channel >= 1 && res->channel <= 14) ? (uint8_t)res->channel : 0;
    int16_t rssi = res->rssi > 0 ? 0 : (res->rssi < -127 ? -127 : res->rssi);
    bool hidden = len == 0 || all_nul(res->ssid, len);
    add_bss(res, len, hidden, rssi, channel);
    if (hidden) {
        stats.hidden++;
        if (s.hidden < 0xffff) {
            s.hidden++;
        }
        return 0;
    }
    // SET05: any auth_mode bit, also one the pinned driver does not set.
    uint8_t secured = res->auth_mode != 0;

    for (int i = 0; i < s.count; i++) {
        zn_scan_ap_t *r = &s.rows[i];
        if (r->ssid_len == len && r->secured == secured && memcmp(r->ssid, res->ssid, len) == 0) {
            if (rssi > r->rssi) {
                r->rssi = rssi;
                r->channel = channel;
            }
            if (r->seen < 255) {
                r->seen++;
            }
            return 0;
        }
    }

    zn_scan_ap_t *slot = NULL;
    if (s.count < ZN_SCAN_MAX) {
        slot = &s.rows[s.count++];
    } else {
        // Full: the weakest row makes way for a stronger network.
        zn_scan_ap_t *weakest = &s.rows[0];
        for (int i = 1; i < s.count; i++) {
            if (s.rows[i].rssi <= weakest->rssi) {
                weakest = &s.rows[i];
            }
        }
        stats.dropped++;
        if (rssi <= weakest->rssi) {
            return 0;
        }
        slot = weakest;
    }
    memset(slot, 0, sizeof(*slot));
    memcpy(slot->ssid, res->ssid, len);
    slot->ssid_len = (uint8_t)len;
    slot->secured = secured;
    slot->channel = channel;
    slot->seen = 1;
    slot->rssi = rssi;
    return 0;
}

int zn_scan_start(uint32_t now_ms, uint32_t timeout_ms, uint32_t *token) {
    zn_scan_lock();
    if (s.state == S_RUNNING) {
        zn_scan_unlock();
        return ZN_SCAN_EBUSY;
    }
    if (timeout_ms < ZN_SCAN_TIMEOUT_MIN_MS || timeout_ms > ZN_SCAN_TIMEOUT_MAX_MS) {
        zn_scan_unlock();
        return ZN_SCAN_EINVAL;
    }
    s.state = S_IDLE;
    s.token = 0;
    s.count = 0;
    s.hidden = 0;
    s.bss_count = 0;
    s.bss_overflow = 0;

    if (draining(now_ms)) {
        zn_scan_unlock();
        return ZN_SCAN_EBUSY;
    }
    if (cyw43_state.wifi_scan_state == 1) {
        if (!s.foreign_seen || s.foreign_env != cyw43_state.wifi_scan_env) {
            s.foreign_seen = true;
            s.foreign_env = cyw43_state.wifi_scan_env;
            s.foreign_since = now_ms;
            zn_scan_unlock();
            return ZN_SCAN_EBUSY;
        } else if ((uint32_t)(now_ms - s.foreign_since) < ZN_SCAN_STUCK_MS) {
            zn_scan_unlock();
            return ZN_SCAN_EBUSY;
        } else {
            // The same foreign scan has looked active for too long: its
            // completion was lost. Take the driver over.
            cyw43_state.wifi_scan_state = 0;
            stats.unstuck++;
        }
    }
    s.foreign_seen = false;

    uint32_t t = s.seq + 1;
    if (t == 0) {
        t = 1;
    }
    s.seq = t;
    s.token = t;
    s.state = S_RUNNING;
    s.start_ms = now_ms;
    s.timeout_ms = timeout_ms;

    cyw43_wifi_scan_options_t opts;
    memset(&opts, 0, sizeof(opts)); // all SSIDs, active scan
    int rc = cyw43_wifi_scan(&cyw43_state, &opts, (void *)(uintptr_t)t, on_result);
    if (rc != 0) {
        // The request was not sent, so there is nothing to drain.
        if (driver_ours(t) && cyw43_state.wifi_scan_state == 1) {
            cyw43_state.wifi_scan_state = 0;
        }
        s.state = S_IDLE;
        s.token = 0;
        stats.failed++;
        zn_scan_unlock();
        return rc < 0 ? rc : -rc;
    }
    stats.started++;
    *token = t;
    zn_scan_unlock();
    return 0;
}

int zn_scan_poll(uint32_t token, uint32_t now_ms) {
    int rc;
    zn_scan_lock();
    if (token == 0 || token != s.token) {
        rc = ZN_SCAN_ESTALE;
    } else if (s.state == S_DONE) {
        rc = ZN_SCAN_DONE;
    } else if (s.state == S_ENDED) {
        rc = s.result;
    } else if (!driver_ours(token) || cyw43_state.wifi_scan_state == 0) {
        // Someone else started a scan and the driver forgot ours, or the
        // driver was initialized again. Leave its state alone: another
        // user's scan is theirs to finish.
        stats.lost++;
        start_drain(now_ms);
        end(ZN_SCAN_ELOST);
        rc = ZN_SCAN_ELOST;
    } else if (cyw43_state.wifi_scan_state != 1) {
        sort_rows();
        sort_bss();
        s.state = S_DONE;
        stats.completed++;
        rc = ZN_SCAN_DONE;
    } else if ((uint32_t)(now_ms - s.start_ms) >= s.timeout_ms) {
        // No completion: a refused escan or a lost event. Without this the
        // driver would report the scan active for ever. The completion may
        // also just be late, so the scan drains.
        stats.timeouts++;
        start_drain(now_ms);
        end(ZN_SCAN_ETIMEDOUT);
        rc = ZN_SCAN_ETIMEDOUT;
    } else {
        rc = ZN_SCAN_RUNNING;
    }
    zn_scan_unlock();
    return rc;
}

int zn_scan_count(uint32_t token) {
    int rc;
    zn_scan_lock();
    rc = (token != 0 && token == s.token && s.state == S_DONE) ? s.count : ZN_SCAN_ESTALE;
    zn_scan_unlock();
    return rc;
}

int zn_scan_get(uint32_t token, int index, zn_scan_ap_t *out) {
    int rc = 0;
    zn_scan_lock();
    if (token == 0 || token != s.token || s.state != S_DONE) {
        rc = ZN_SCAN_ESTALE;
    } else if (index < 0 || index >= s.count) {
        rc = ZN_SCAN_EINVAL;
    } else {
        *out = s.rows[index];
    }
    zn_scan_unlock();
    return rc;
}

int zn_scan_hidden(uint32_t token) {
    int rc;
    zn_scan_lock();
    rc = (token != 0 && token == s.token && s.state == S_DONE) ? s.hidden : ZN_SCAN_ESTALE;
    zn_scan_unlock();
    return rc;
}

static void cancel_locked(uint32_t now_ms) {
    if (s.state == S_RUNNING) {
        // The driver stays active until the firmware completes the scan or
        // draining() gives up; on_result() ignores what still arrives.
        stats.cancelled++;
        start_drain(now_ms);
    }
    if (s.token != 0) {
        end(ZN_SCAN_ECANCELLED);
    }
}

void zn_scan_cancel(uint32_t token, uint32_t now_ms) {
    zn_scan_lock();
    if (token != 0 && token == s.token) {
        cancel_locked(now_ms);
    }
    zn_scan_unlock();
}

void zn_scan_reset(uint32_t now_ms) {
    zn_scan_lock();
    cancel_locked(now_ms);
    s.foreign_seen = false;
    zn_scan_unlock();
}

int zn_scan_active(uint32_t now_ms) {
    int rc;
    zn_scan_lock();
    rc = s.state == S_RUNNING || draining(now_ms);
    zn_scan_unlock();
    return rc;
}

void zn_scan_get_stats(zn_scan_stats_t *out) {
    zn_scan_lock();
    *out = stats;
    zn_scan_unlock();
}

int zn_scan_bss_count(uint32_t token) {
    int rc;
    zn_scan_lock();
    rc = (token != 0 && token == s.token && s.state == S_DONE) ? s.bss_count : ZN_SCAN_ESTALE;
    zn_scan_unlock();
    return rc;
}

int zn_scan_bss_get(uint32_t token, int index, zn_scan_bss_t *out) {
    int rc = 0;
    zn_scan_lock();
    if (token == 0 || token != s.token || s.state != S_DONE) {
        rc = ZN_SCAN_ESTALE;
    } else if (index < 0 || index >= s.bss_count) {
        rc = ZN_SCAN_EINVAL;
    } else {
        *out = s.bss[index];
    }
    zn_scan_unlock();
    return rc;
}

int zn_scan_bss_overflow(uint32_t token) {
    int rc;
    zn_scan_lock();
    rc = (token != 0 && token == s.token && s.state == S_DONE) ? s.bss_overflow : ZN_SCAN_ESTALE;
    zn_scan_unlock();
    return rc;
}

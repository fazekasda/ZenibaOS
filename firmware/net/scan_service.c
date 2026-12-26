// SPDX-License-Identifier: Apache-2.0
//
// Scan binding (N26). See scan_service.h.
#include "scan_service.h"

#include <stdbool.h>
#include <string.h>

#include "scan.h"

static const zn_scan_rules_t *R;
static const zn_scan_station_port_t *P;
// Diagnostics. Both cores add to them without a lock, so a count can be lost,
// and a request refused during zn_scansvc_init() can carry an old count into the
// new service. Nothing in the firmware reads them, only the host tests.
static zn_scansvc_stats_t stats;
// Whether the network service runs. Core 0 writes it, core 1 reads it. Set
// with release after everything above it, so a reader that sees it (acquire)
// sees R, P and what they point to as well.
static bool available;

void zn_scansvc_init(const zn_scan_rules_t *rules, const zn_scan_station_port_t *port) {
    zn_scansvc_close();
    R = rules;
    P = port;
    memset(&stats, 0, sizeof stats);
}

void zn_scansvc_open(void) {
    __atomic_store_n(&available, true, __ATOMIC_RELEASE);
}

void zn_scansvc_close(void) {
    __atomic_store_n(&available, false, __ATOMIC_RELEASE);
}

static bool ready(void) {
    return __atomic_load_n(&available, __ATOMIC_ACQUIRE);
}

static zn_scan_station_t station(void) {
    zn_scan_station_t st;
    memset(&st, 0, sizeof st);
    P->read(P->ctx, &st);
    return st;
}

static void apply(const zn_scan_effects_t *fx, uint32_t now_ms) {
    if (fx->cancel != 0) {
        zn_scan_cancel(fx->cancel, now_ms);
        stats.cancels++;
    }
    if (fx->reset) {
        zn_scan_reset(now_ms);
        stats.resets++;
    }
    if (fx->deactivate) {
        (void)P->set_active(P->ctx, 0);
        stats.deactivations++;
    }
    for (unsigned i = 0; i < fx->notified && i < ZN_SCANSVC_READERS; i++) {
        P->notify(P->ctx, fx->notify[i]);
        stats.notifies++;
    }
}

int32_t zn_scansvc_request(int passive, uint32_t now_ms, uint32_t *reader, int32_t *err) {
    stats.requests++;
    *reader = 0;
    *err = 0;
    if (passive) {
        stats.refused++;
        return ZN_SCANSVC_UNSUPPORTED;
    }
    if (!ready()) {
        stats.refused++;
        return ZN_SCANSVC_BUSY;
    }
    zn_scan_station_t st = station();
    uint32_t r = 0;
    int32_t rc = R->request(R->ctx, 0, &st, zn_scan_active(now_ms), &r);
    if (rc < 0) {
        stats.refused++;
        return -rc;
    }
    *reader = r;
    if (rc == 0) {
        return 0;
    }
    int32_t why = 0, e = 0;
    uint32_t table = 0;
    if (rc == 2) {
        stats.activations++;
        int a = P->set_active(P->ctx, 1);
        if (a != 0) {
            why = ZN_SCANSVC_RADIO;
            e = a;
        }
    }
    st = station();
    if (why == 0) {
        stats.starts++;
        int s = zn_scan_start(now_ms, ZN_SCANSVC_TIMEOUT_MS, &table);
        if (s == ZN_SCAN_EBUSY) {
            why = ZN_SCANSVC_BUSY;
        } else if (s != 0) {
            why = ZN_SCANSVC_RADIO;
            e = s;
        }
    }
    zn_scan_effects_t fx;
    memset(&fx, 0, sizeof fx);
    R->started(R->ctx, r, why ? -why : 0, e, table, &st, &fx);
    apply(&fx, now_ms);
    return 0;
}

void zn_scansvc_step(uint32_t now_ms) {
    if (!ready()) {
        return;
    }
    uint32_t t = R->running(R->ctx);
    if (t == 0) {
        return;
    }
    int rc = zn_scan_poll(t, now_ms);
    if (rc == ZN_SCAN_RUNNING) {
        return;
    }
    stats.ends++;
    zn_scan_station_t st = station();
    zn_scan_effects_t fx;
    memset(&fx, 0, sizeof fx);
    R->ended(R->ctx, t, rc, &st, &fx);
    apply(&fx, now_ms);
}

int32_t zn_scansvc_state(uint32_t reader, uint32_t *table, int32_t *err) {
    *table = 0;
    *err = 0;
    if (!ready()) {
        return ZN_SCANSVC_STALE;
    }
    return R->state(R->ctx, reader, table, err);
}

void zn_scansvc_cancel(uint32_t reader, uint32_t now_ms) {
    if (!ready()) {
        return;
    }
    zn_scan_station_t st = station();
    zn_scan_effects_t fx;
    memset(&fx, 0, sizeof fx);
    R->cancel(R->ctx, reader, &st, &fx);
    apply(&fx, now_ms);
}

void zn_scansvc_reset(uint32_t now_ms) {
    // Not ready(): a stop closes the service first, and this still has to end
    // its scan. Before the first init there is nothing to end.
    if (P == NULL) {
        return;
    }
    zn_scan_station_t st = station();
    zn_scan_effects_t fx;
    memset(&fx, 0, sizeof fx);
    R->reset(R->ctx, &st, &fx);
    apply(&fx, now_ms);
}

zn_scansvc_stats_t zn_scansvc_stats(void) {
    return stats;
}

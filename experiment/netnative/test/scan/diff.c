// SPDX-License-Identifier: Apache-2.0
//
// N25 differential against SET05. Built twice: once with the SET05 table
// (experiment/network-service/c/zeniba_scan.c) and once with
// firmware/net/scan.c. Both runs replay the same generated driver scripts
// through the SET05 calls and print every result: start, poll, rows, hidden,
// count and the SET05 counters. run.sh requires the two outputs to be equal,
// so the 16-row projection and the scan lifecycle are unchanged.
//
// usage: diff <seed> <scripts>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "zeniba_scan.h"
#include "zeniba_scan_cyw43.h"

cyw43_t cyw43_state;
int stub_lock_depth;
int stub_lock_max;
static int next_rc;

int cyw43_wifi_scan(cyw43_t *self, cyw43_wifi_scan_options_t *opts, void *env,
    int (*result_cb)(void *, const cyw43_ev_scan_result_t *)) {
    (void)opts;
    if (self->itf_state == 0) {
        return -CYW43_EPERM;
    }
    if (next_rc != 0) {
        return next_rc;
    }
    self->wifi_scan_state = 1;
    self->wifi_scan_env = env;
    self->wifi_scan_cb = result_cb;
    return 0;
}

static uint64_t rng;
static uint32_t rnd(uint32_t n) {
    rng ^= rng << 13;
    rng ^= rng >> 7;
    rng ^= rng << 17;
    return (uint32_t)(rng % n);
}

static void heard(void) {
    if (cyw43_state.wifi_scan_state != 1) {
        return;
    }
    cyw43_ev_scan_result_t r;
    memset(&r, 0, sizeof r);
    r.bssid[5] = (uint8_t)rnd(40);
    uint32_t k = rnd(20);
    r.ssid_len = (uint8_t)(k == 0 ? 0 : k == 1 ? 33 + rnd(200) : 1 + rnd(4));
    for (int i = 0; i < 32; i++) {
        r.ssid[i] = (uint8_t)(k == 2 ? 0 : "ab\0\xff"[rnd(4)]);
    }
    r.rssi = (int16_t)(rnd(160) - 140);
    r.auth_mode = (uint8_t)(rnd(4) == 0 ? rnd(256) : rnd(8));
    r.channel = (uint16_t)rnd(18);
    zn_scan_lock();
    cyw43_state.wifi_scan_cb(cyw43_state.wifi_scan_env, &r);
    zn_scan_unlock();
}

int main(int argc, char **argv) {
    if (argc != 3) {
        return 2;
    }
    rng = strtoull(argv[1], NULL, 0) | 1;
    int scripts = atoi(argv[2]);
    uint32_t now = 0xfffff000u; // crosses the tick wrap
    uint32_t tok = 0;
    cyw43_state.itf_state = 1;
    for (int n = 0; n < scripts; n++) {
        for (int step = 0; step < 60; step++) {
            now += rnd(4) == 0 ? rnd(20000) : rnd(500);
            switch (rnd(16)) {
            case 0: case 1: {
                next_rc = rnd(10) == 0 ? -5 : 0;
                uint32_t t = 0;
                int rc = zn_scan_start(now, rnd(8) == 0 ? rnd(40000) : 8000, &t);
                if (rc == 0) {
                    tok = t;
                }
                printf("start %d %u\n", rc, (unsigned)t);
                break;
            }
            case 2: if (cyw43_state.wifi_scan_state == 1) cyw43_state.wifi_scan_state = 2; break;
            case 3: zn_scan_cancel(rnd(3) ? tok : tok + 1, now); break;
            case 4: if (rnd(4) == 0) zn_scan_reset(now); break;
            case 5: if (rnd(10) == 0) cyw43_state.wifi_scan_state = 0; break;
            case 6: printf("active %d\n", zn_scan_active(now)); break;
            default: heard(); break;
            }
            int p = zn_scan_poll(tok, now);
            int c = zn_scan_count(tok);
            printf("poll %d count %d hidden %d\n", p, c, zn_scan_hidden(tok));
            for (int i = 0; i < c; i++) {
                zn_scan_ap_t a;
                zn_scan_get(tok, i, &a);
                printf(" %u %d %u %u %u ", a.ssid_len, a.rssi, a.secured, a.channel, a.seen);
                for (int j = 0; j < a.ssid_len; j++) printf("%02x", a.ssid[j]);
                printf("\n");
            }
        }
    }
    zn_scan_stats_t s;
    zn_scan_get_stats(&s);
    printf("stats %u %u %u %u %u %u %u %u %u %u %u %u\n", s.started, s.completed, s.timeouts,
        s.cancelled, s.lost, s.failed, s.results, s.late, s.hidden, s.malformed, s.dropped, s.unstuck);
    return 0;
}

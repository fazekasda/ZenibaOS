// SPDX-License-Identifier: Apache-2.0
//
// Host stand-in for c/zeniba_scan_cyw43.h: the parts of the pinned
// cyw43-driver that zeniba_scan.c uses, and a lock that counts its depth.
// cyw43_ev_scan_result_t is the pinned driver's layout; host_scan.c drives
// the scan the way cyw43_cb_process_async_event() does.
#pragma once

#include <stdint.h>

#define CYW43_EPERM 1

typedef struct _cyw43_ev_scan_result_t {
    uint32_t _0[5];
    uint8_t bssid[6];
    uint16_t _1[2];
    uint8_t ssid_len;
    uint8_t ssid[32];
    uint32_t _2[5];
    uint16_t channel;
    uint16_t _3;
    uint8_t auth_mode;
    int16_t rssi;
} cyw43_ev_scan_result_t;

typedef struct _cyw43_wifi_scan_options_t {
    uint32_t version;
    uint16_t action;
    uint16_t _;
    uint32_t ssid_len;
    uint8_t ssid[32];
    uint8_t bssid[6];
    int8_t bss_type;
    int8_t scan_type;
    int32_t nprobes;
    int32_t active_time;
    int32_t passive_time;
    int32_t home_time;
    int32_t channel_num;
    uint16_t channel_list[1];
} cyw43_wifi_scan_options_t;

typedef struct _cyw43_t {
    uint32_t itf_state;
    volatile uint32_t wifi_scan_state;
    void *wifi_scan_env;
    int (*wifi_scan_cb)(void *, const cyw43_ev_scan_result_t *);
} cyw43_t;

extern cyw43_t cyw43_state;
int cyw43_wifi_scan(cyw43_t *self, cyw43_wifi_scan_options_t *opts, void *env,
    int (*result_cb)(void *, const cyw43_ev_scan_result_t *));

extern int stub_lock_depth;
extern int stub_lock_max;

static inline void zn_scan_lock(void) {
    if (++stub_lock_depth > stub_lock_max) {
        stub_lock_max = stub_lock_depth;
    }
}

static inline void zn_scan_unlock(void) {
    stub_lock_depth--;
}

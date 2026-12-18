// SPDX-License-Identifier: Apache-2.0
//
// N26 host driver: the SET05 scripted cyw43 stub (scan_stub) plus a fake
// station interface. Shared by harness.c and the differential libraries.
#include <string.h>

#include "drv.h"

cyw43_t cyw43_state;
int stub_lock_depth;
int stub_lock_max;
drv_station_t drv_st;

int cyw43_wifi_scan(cyw43_t *self, cyw43_wifi_scan_options_t *opts, void *env,
    int (*result_cb)(void *, const cyw43_ev_scan_result_t *)) {
    (void)opts;
    drv_st.driver_calls++;
    if (self->itf_state == 0) {
        return -CYW43_EPERM;
    }
    self->wifi_scan_state = 1;
    self->wifi_scan_env = env;
    self->wifi_scan_cb = result_cb;
    return 0;
}

void drv_reset(void) {
    memset(&cyw43_state, 0, sizeof cyw43_state);
    memset(&drv_st, 0, sizeof drv_st);
    stub_lock_depth = stub_lock_max = 0;
}

void drv_set_active(int on) {
    drv_st.active = on != 0;
    cyw43_state.itf_state = on ? 1 : 0;
}

// One result for whatever scan the driver thinks is current.
void drv_heard(int b, const char *ssid, int rssi, int auth, int channel) {
    if (cyw43_state.wifi_scan_state != 1 || cyw43_state.wifi_scan_cb == NULL) {
        return;
    }
    cyw43_ev_scan_result_t r;
    memset(&r, 0xa5, sizeof r);
    uint8_t bssid[6] = {2, 0, 0, 0, (uint8_t)(b >> 8), (uint8_t)b};
    memcpy(r.bssid, bssid, 6);
    size_t len = strlen(ssid);
    r.ssid_len = (uint8_t)len;
    memcpy(r.ssid, ssid, len > 32 ? 32 : len);
    r.rssi = (int16_t)rssi;
    r.auth_mode = (uint8_t)auth;
    r.channel = (uint16_t)channel;
    zn_scan_lock();
    cyw43_state.wifi_scan_cb(cyw43_state.wifi_scan_env, &r);
    zn_scan_unlock();
}

void drv_complete(void) {
    if (cyw43_state.wifi_scan_state == 1) {
        cyw43_state.wifi_scan_state = 2;
    }
}

void drv_lose(void) {
    cyw43_state.wifi_scan_state = 0;
}

// The driver loses its interface bit while the station reads as up, so the
// next start gets EPERM.
void drv_itf_off(void) {
    cyw43_state.itf_state = 0;
}

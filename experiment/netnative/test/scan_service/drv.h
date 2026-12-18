// SPDX-License-Identifier: Apache-2.0
#pragma once
#include <stdint.h>

#include "zeniba_scan_cyw43.h"

typedef struct {
    int active;
    int ap;
    int status;
    uint32_t epoch;
    int driver_calls;
} drv_station_t;

extern drv_station_t drv_st;
void drv_reset(void);
void drv_set_active(int on);
void drv_heard(int b, const char *ssid, int rssi, int auth, int channel);
void drv_complete(void);
void drv_lose(void);
void drv_itf_off(void);

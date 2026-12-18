// SPDX-License-Identifier: Apache-2.0
//
// Host binding of firmware/net/scan.c (N26 (copy of the N25 test binding)): the SET05 scripted driver stub,
// experiment/network-service/test/scan_stub/zeniba_scan_cyw43.h, whose
// cyw43_ev_scan_result_t the network-service-tests check compares with the
// pinned driver. It supplies cyw43_state, cyw43_wifi_scan() and a lock that
// counts its depth.
#pragma once

#include "zeniba_scan_cyw43.h"

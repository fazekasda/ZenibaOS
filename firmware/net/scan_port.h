// SPDX-License-Identifier: Apache-2.0
//
// Driver binding of scan.c (plan row N25) on the badge: the pinned
// cyw43-driver's cyw43_state, cyw43_wifi_scan() and cyw43_ev_scan_result_t,
// and its thread lock. On the RP2 port CYW43_THREAD_ENTER is the lwIP lock,
// which also keeps the driver's PendSV poll, and so the scan callback, from
// running. The host tests put their own scan_port.h first on the include
// path. No image includes scan.c yet.
//
// scan.c relies on the driver facts that SET05 checks in the pinned source
// (experiment/network-service/default.nix): cyw43_wifi_scan() stores env and
// the callback and sets wifi_scan_state to 1, the event handler calls the
// callback only while the state is 1 and sets it to 2 on completion, and
// nothing else clears it.
#pragma once

#include "cyw43.h"

static inline void zn_scan_lock(void) {
    CYW43_THREAD_ENTER
}

static inline void zn_scan_unlock(void) {
    CYW43_THREAD_EXIT
}

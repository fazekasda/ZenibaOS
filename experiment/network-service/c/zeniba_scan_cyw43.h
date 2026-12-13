// SPDX-License-Identifier: Apache-2.0
//
// CYW43 binding for zeniba_scan.c on the badge: the pinned cyw43-driver API,
// its global state and the rp2 port's lwIP lock, which also serializes the
// driver (CYW43_THREAD_ENTER is the same lock) and keeps its PendSV poll, and
// so the scan callback, from running. The host test puts its own header of
// this name first on the include path.
//
// zeniba_scan.c relies on these driver facts, which the image build checks
// in the pinned source (experiment/network-service/default.nix):
// - cyw43_wifi_scan() stores env and the callback, sets wifi_scan_state to 1
//   and sends the escan request. It returns -CYW43_EPERM while no interface
//   is up and does not report a refused escan.
// - The async event handler calls the callback only while wifi_scan_state is
//   1, and sets it to 2 on the completion event.
// - Nothing else clears wifi_scan_state, so a scan whose completion never
//   arrives stays active until someone writes it.
#pragma once

#include "lib/cyw43-driver/src/cyw43.h"

// ports/rp2/mpnetworkport.c
extern void lwip_lock_acquire(void);
extern void lwip_lock_release(void);

static inline void zn_scan_lock(void) {
    lwip_lock_acquire();
}

static inline void zn_scan_unlock(void) {
    lwip_lock_release();
}

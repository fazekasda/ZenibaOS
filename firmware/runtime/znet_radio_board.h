// SPDX-License-Identifier: Apache-2.0
//
// The board ports of the production radio service (plan row N87): the
// znr_radio_ports_t table of znet_radio_service.h bound to the existing C
// seams of firmware/net (CYW43 station and access point adapters, the scan
// service, the transfer interrupt of N42) and to the DHCP server of the
// netnative patches. The adapter (N86) decides the order of the actions; this
// file only carries out one action at a time and reports its answer.
//
// Dependency order. This file is the board slice. Its host test
// (experiment/netnative/test/native/radio_board) runs it with fake seams. The
// runtime binding of the zrb_* seams below, the saved selection reader and the
// link into an image are later rows, in that order; the image does not link
// this file yet.
//
// Hardware. Every action runs inside an adapter entry, on core 0, under the
// serial lock. When the calling core is not ZRB_HW_CORE the board touches no
// hardware: the action gets no answer, the adapter's deadline replaces it, and
// the replacement fails closed (a reboot when cleanup cannot be shown).
//
// Late answers. The board holds one awaited action: the kind of the last run.
// A poll for any other kind, or a poll after the answer was taken, takes
// nothing (stale_polls). A station join that is replaced by a stop is never
// reported as up: the join's reading is only read while a start is awaited.
// A refusal left by a join is drained before the next station action, so it
// cannot fail a later join.
//
// Secrets. The switch target is valid only during its run call. The saved
// selection is copied into a stack buffer for one station start and wiped
// before the call returns. Nothing keeps a key or an SSID after a call.
//
// Protected access point. A protected switch starts only with a key, and a
// key starts only a protected access point. The board checks the mode the
// driver reports after start; if it is not protected the access point is
// stopped and the switch fails. The board never retries with an open network.

#ifndef ZENIBA_NET_RADIO_BOARD_H
#define ZENIBA_NET_RADIO_BOARD_H

#include <stdbool.h>
#include <stdint.h>

#include "cyw43.h"

// The core that runs every hardware action (the adapter's core 0 entry).
#define ZRB_HW_CORE 0u

// The saved Wi-Fi selection, for a switch with no SSID (the unwind to the
// saved selection). Filled by zrb_saved_selection for one station start.
#define ZRB_SAVED_SSID_MAX 32u
#define ZRB_SAVED_KEY_MAX 64u
typedef struct {
    uint8_t ssid_len;
    uint8_t ssid[ZRB_SAVED_SSID_MAX];
    uint8_t key_len; // 0 for an open network
    uint8_t key[ZRB_SAVED_KEY_MAX];
} zrb_saved_t;

// Counters for the host tests and the hardware evidence.
typedef struct {
    uint32_t runs;             // actions started
    uint32_t polls;            // polls of the adapter
    uint32_t answers;          // answers handed to the adapter
    uint32_t stale_polls;      // polls for a replaced or answered action: nothing taken
    uint32_t refusals_drained; // refusals of a join read and dropped
    uint32_t wrong_core;       // actions or polls off ZRB_HW_CORE: no hardware touched
    uint32_t ap_refused;       // protected or mode-mismatched access point refused
    uint32_t dhcp_failed;      // the DHCP server did not start
    uint32_t retire_ended;     // transfers ended by the retirement
} znr_board_stats_t;

// Binds the board ports to the adapter and initializes the station and access
// point adapters. Call once, at boot, from core 0, before the first claim.
// Returns the status of znr_radio_service_init (ZNR_OK or ZNR_E_INVAL).
int znr_radio_board_start(void);

znr_board_stats_t znr_radio_board_stats(void);

// ---- runtime seams -----------------------------------------------------------
// Implemented by the runtime binding (a later row) and by the host test. The
// board does not own any of this state.

// The serial lock of the adapter. Not recursive. Called only by the adapter.
void zrb_serial_lock(void);
void zrb_serial_unlock(void);
// The calling core, 0 or 1.
uint32_t zrb_core(void);
// Monotonic milliseconds.
uint32_t zrb_now_ms(void);
// The VM epoch of a new VM (never reused).
uint32_t zrb_vm_epoch(void);
// The CYW43 driver handle of the station and access point adapters.
cyw43_t *zrb_cyw43(void);
// The CYW43 country code from the existing configuration.
uint32_t zrb_country(void);
// The ZNX_RADIO_PROBE_* bits of the state the board does not own: live
// transfers (TRAFFIC), a Settings trial (TRIAL), a profile write (WRITING),
// a running or draining scan (SCAN_BUSY) and a usable saved selection (SAVED).
// Read right before each adapter entry; never cached.
uint32_t zrb_busy_probe(void);
// Copies the saved selection into out. Returns false if there is none, or if
// it is not usable. The key is never logged or kept by the caller.
bool zrb_saved_selection(zrb_saved_t *out);
// Starts the DHCP server of the access point (AP-only, N50). Returns 0 when it
// serves, else the negative status. Stops it with zrb_dhcp_stop.
int zrb_dhcp_start(void);
void zrb_dhcp_stop(void);

#endif // ZENIBA_NET_RADIO_BOARD_H

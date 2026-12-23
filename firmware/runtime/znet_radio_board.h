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
// key starts only a protected access point. zn_ap_start reads the driver's
// auth back before it activates; the board then compares the mode the adapter
// recorded. On a mismatch the access point is stopped and the switch fails.
// The board never retries with an open network.
//
// Hardware presence. zn_ap_observe gates on the logical active flag, which a
// stop clears before the driver is called. STOP_AP and CLEAR therefore take
// presence from the result of zn_ap_stop, which reads the driver under its lock.

#ifndef ZENIBA_NET_RADIO_BOARD_H
#define ZENIBA_NET_RADIO_BOARD_H

#include <stdbool.h>
#include <stdint.h>

#include "cyw43.h"
#include "net_abi.h"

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

// Binding prerequisites. The runtime binding of the seams below, and any
// change to the drivers they call, must keep these; the host test assumes them.
//  1. Core-0 dispatch. Every port call reaches hardware only inside an adapter
//     entry on ZRB_HW_CORE. zrb_core must report the real calling core.
//  2. Lock order. zrb_serial_lock is the outer lock. station.c and ap.c take
//     the CYW43 port lock inside their own calls and never hold it across one,
//     so the serial lock is never reversed with it and never taken twice.
//  3. DHCP start atomicity. zrb_dhcp_start returns nonzero only with no server
//     state and no UDP PCB left behind; the board does not call zrb_dhcp_stop
//     after a failed start.
//  4. Saved selection bounds. zrb_saved_selection writes ssid_len 1..32 and
//     key_len 0..64 into the declared buffers and nothing beyond them. The board
//     rejects other lengths as NOT_FOUND.
//  5. Refusal consumption. The board drains a join refusal by calling
//     zn_station_observe, which consumes the one-shot refusal flag, the renumber
//     signal and the address last reported up (station.h). Publishing reads the
//     link with zn_station_snapshot, which consumes none of them, so a publish
//     never swallows the observation that a join or a renumbering depends on.
//  6. Presence. STOP_AP and CLEAR take the AP hardware presence from the return
//     of zn_ap_stop (ap.c ap_down: the interface bit or the netif survives). No
//     ap.c change is needed; zn_ap_observe is not used for presence.

// ---- runtime seams -----------------------------------------------------------
// Implemented by the runtime binding (a later row) and by the host test. The
// board does not own any of this state.

// The serial lock of the adapter. Not recursive. Called only by the adapter.
void zrb_serial_lock(void);
void zrb_serial_unlock(void);
// True once the runtime is initialised. Adapter entries (the board start and the
// core 0 dispatch) refuse before it: nothing reaches the serial lock early.
bool zrb_ready(void);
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

// Seams of a ZNR_HOTSPOT_ONLY build (znet_radio.h). There the network service
// owns the station and publishes the link; the board drives only the access point.
//
// Takes the power from the radio chip and reads that back. True only when no
// interface is left in the driver and the chip's power pin is low. Then nothing
// can transmit, whatever the driver answered before. The next start loads the
// radio's firmware again.
bool zrb_radio_off(void);
// Gives a phone that found every address leased the address of one that has left.
// Never the address of a phone that the radio lists as connected.
void zrb_dhcp_reuse(void);
// The radio is shown to be off: what watches over the access point can end.
void zrb_guard_end(void);
// The switch leaves the old link: the service ends its station and everything
// that uses the interface. Runs before zrb_radio_off() and before each stop.
void zrb_retire(void);
// A changed or settled snapshot. The service puts its epoch and sequence in.
void zrb_publish(const zn_link_snapshot_t *snapshot, zn_status_t error);

#endif // ZENIBA_NET_RADIO_BOARD_H

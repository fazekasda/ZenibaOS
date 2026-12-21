// SPDX-License-Identifier: Apache-2.0
//
// The production radio service adapter (plan row N86): the znr_service_t table
// that znet_radio.c binds, built over the radio rules of N84 (radio_rules.h,
// the znx_radio_* FFI of firmware/src/net/ffi/radio.rs).
//
// The adapter decides nothing about claims, modes or transitions. It
//  - serializes every entry on core 0 (one call at a time, see Locking),
//  - passes each claim, release, switch, configure, owner stop and VM reset to
//    the rules and carries out the action they return, one at a time,
//  - answers each action with the driver's result as an event, then asks the
//    rules for the next action,
//  - publishes the link snapshot when the rules' owned fields change, and
//    publishes the settled snapshot with ZN_STATUS_IO or a nonzero abort
//    status when a switch ends.
//
// Board ports. The adapter reaches the CYW43 station and access point
// adapters (firmware/net/station.h, ap.h), the DHCP server, the scan table and
// the address, route and DNS cleanup only through znr_radio_ports_t. The board
// binding of those ports is a later row: it is not in the image yet, and the
// host test supplies fakes. The ports must not call back into the service.
//
// Locking. Entries and step() run under ports->lock, one at a time. An entry
// made while another is running (a port callback, or another core during a
// call) gets ZNR_E_BUSY and changes nothing. ports->run starts one driver
// action and ports->poll reports whether it has finished; both run only inside
// an entry, so the rules see one action at a time.
//
// Station admission (N91). Every entry that can start driver work (claim,
// release, switch, configure, owner stop, force stop, VM reset and the step) first
// takes station admission from znet_radio_admission.h. It is refused with BUSY
// while a Settings station call holds the station, and then changes nothing. It
// is held from the first accepted action until the transition has ended (no
// action waits and no switch is open), and released then. The read-only entries
// (holder, clients, capabilities) take none.
//
// Epochs. The interface epoch is the one the rules put in CLEAR and START
// actions, passed to the board unchanged. VM epochs come from ports->vm_epoch
// and are used once per VM through the reset entry; a repeat is refused by the
// rules and changes nothing.
//
// Secrets. The switch target (SSID, key, BSSID) is copied once, passed to the
// start action by pointer, and wiped as soon as that action returns or the
// switch is refused. The board must not keep the pointer or the key.

#ifndef ZENIBA_NET_RADIO_SERVICE_H
#define ZENIBA_NET_RADIO_SERVICE_H

#include <stdbool.h>
#include <stdint.h>

#include "net_abi.h"
#include "radio_rules.h"
#include "znet_radio.h"

typedef struct {
    void *ctx;

    // Core 0 serialization. Not recursive: the adapter never locks twice.
    void (*lock)(void *ctx);
    void (*unlock)(void *ctx);
    // Identifies the calling core (0 or 1). A call from the core that is
    // already inside an entry is refused with ZNR_E_BUSY; a call from the
    // other core waits for the lock.
    uint32_t (*caller)(void *ctx);

    uint32_t (*now)(void *ctx);            // milliseconds
    uint32_t (*probe)(void *ctx);          // ZNX_RADIO_PROBE_* bits, read now
    uint32_t (*vm_epoch)(void *ctx);       // the epoch of a new VM

    // Switch checks, before the rules are asked. check returns 1 when the
    // target is usable here (channel, country, key form). reserve returns 1
    // when the resources the target needs exist now; it holds nothing, and
    // the start action claims what it uses.
    int (*check_target)(void *ctx, const znr_target_t *t);
    int (*reserve)(void *ctx, const znr_target_t *t);

    // Starts one driver action: ZNX_RADIO_ACT_RESET_SCAN, RETIRE, STOP_STATION,
    // STOP_AP, CLEAR, START_STATION or START_AP. epoch is the interface epoch
    // of CLEAR and START; protected is the START_AP security. t is NULL for the
    // other actions. For START_AP it is the hotspot target. For START_STATION
    // it is the station target, or, when the switch unwinds to the saved
    // selection, a station target with has_ssid 0 (join the saved selection).
    // Only the start actions read t, and only during this call. Never called
    // with ACT_NONE or ACT_REBOOT.
    void (*run)(void *ctx, uint8_t kind, uint32_t epoch, uint8_t protected, const znr_target_t *t);

    // Whether the action started by run has finished. 0: not yet. 1: finished,
    // with ev holding the result (ev->kind and its fields). A failed start is a
    // finished action too, reported as STATION_FAILED or AP_FAILED.
    int (*poll)(void *ctx, uint8_t kind, znx_radio_event_t *ev);

    // Writes the driver-owned snapshot fields (address, SSID, ...). The rules
    // then write their own fields with znx_radio_fill_link.
    void (*fill)(void *ctx, zn_link_snapshot_t *snapshot);

    // Publishes through znr_publish_link (the only publisher while the binding
    // is built in). error is ZN_STATUS_OK, or ZN_STATUS_IO or ZN_STATUS_BUSY
    // for a switch that failed or aborted.
    void (*publish)(void *ctx, const zn_link_snapshot_t *snapshot, zn_status_t error);

    // The controlled recovery. Does not return on the board.
    void (*reboot)(void *ctx);

    // Applies a configuration change. Returns 0 or a ZNR_E_* refusal.
    int (*configure)(void *ctx, const znr_config_t *config);
    // Associated MAC addresses, at most cap; the count. Called only after the
    // holder's grant was checked live.
    int (*clients)(void *ctx, uint8_t macs[][6], uint32_t cap);
    void (*capabilities)(void *ctx, znr_caps_t *out);
} znr_radio_ports_t;

typedef struct {
    uint32_t entries;     // entries that ran (not refused by BUSY)
    uint32_t busy;        // entries refused as BUSY (re-entry or another core)
    uint32_t actions;     // driver actions started
    uint32_t events;      // events the rules accepted
    uint32_t rejected;    // events the rules refused (adapter bug or driver fault)
    uint32_t reboots;     // reboot actions carried out, or a runaway action chain
    uint32_t publishes;   // publish calls
    uint32_t switches;    // switch requests that reached the rules
    uint32_t refused;     // of them refused by the rules (nothing changed)
    uint32_t reports;     // finished switch reports taken
    uint32_t settings_refused; // entries refused BUSY: a Settings station call had the station
} znr_radio_stats_t;

// Starts the adapter for the first VM: initializes the rules once, with
// ports->vm_epoch(). Returns ZNR_OK, or ZNR_E_INVAL if already initialized or
// the ports are incomplete. Nothing is bound until this succeeds.
int znr_radio_service_init(const znr_radio_ports_t *ports);

// The table for znr_bind(). NULL before a successful init.
const znr_service_t *znr_radio_service_table(void);

// Core 0 poll, once per service step: finishes a waiting action when the
// driver reports it, runs the rules' deadlines, and publishes changes.
void znr_radio_service_step(void);

// True when no action is waiting, no switch is running and the rules show the
// radio off with nothing left running.
bool znr_radio_service_quiet(void);

znr_radio_stats_t znr_radio_service_stats(void);

#endif // ZENIBA_NET_RADIO_SERVICE_H

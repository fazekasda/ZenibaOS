// SPDX-License-Identifier: Apache-2.0
//
// The familiar WLAN aliases of `znet` (task N59): znet.WLAN(znet.STA_IF or
// znet.AP_IF) with active(), isconnected(), status(), config(), ifconfig(),
// ipconfig(), connect(), disconnect(), scan_start() and scan(), the STAT_*,
// SEC_* and PM_* constants and the scan result tuples of the pinned
// network.WLAN. The guest resolver seam (N60) points `network` at these names;
// this file does not touch module resolution. See "Standard MicroPython
// calls" in docs/network-design.md.
//
// Queries read the latest published link snapshot (the one znet.info() reads)
// and need no claim. Every setter needs the calling instance's own live
// radio claim (znet.claim_radio(), N52), and raises OSError(EPERM) without it
// before it looks at its arguments or touches anything:
//
//   active(True) on STA_IF         join the saved selection
//   active(True) on AP_IF          start the staged hotspot
//   active(False)                  radio off if this interface is the one up
//   connect(ssid, key=None, *, security=-1, bssid=None, channel=0)  STA_IF
//   disconnect()                   STA_IF; the radio goes off
//   config(ssid=, key=, channel=, security=)   AP_IF: staged, applied by active(True)
//   config(pm=, country=)          either interface, applied at once
//   ifconfig((ip, mask, gateway, dns)) and ifconfig('dhcp')   STA_IF
//   ipconfig(dhcp4=True) and ipconfig(addr4=(ip, mask), gw4=, dns=)   STA_IF
//
// The radio runs one interface at a time (design, "Exclusive mode
// transition"). Activating the other interface switches the mode, which the
// service refuses with EBUSY while it would interrupt ordinary traffic and
// the claim has no takeover. Nothing here runs both.
//
// Differences from the vendor class, all raised, none silent:
//   - scan() never blocks. scan_start() starts a scan once (idempotent while
//     it runs); scan() starts one if the caller has none, and raises
//     OSError(EAGAIN) until it is ready, then returns the list and ends the
//     caller's scan, so the next call starts a new one. Results are one tuple
//     per BSSID, strongest first, at most 24: (ssid bytes, bssid bytes,
//     channel, rssi, security, hidden). security is SEC_OPEN for an open
//     network and SEC_UNKNOWN (-1) for every secured one: the driver cannot
//     tell WPA2 from WPA3 or personal from enterprise. A hidden network has
//     hidden 1 and its raw SSID bytes (empty or all zero). Passive scans raise
//     EOPNOTSUPP. A scan belongs to the instance that asked; its stop, a VM
//     reset and a newer generation of the slot cancel it. Refusals (a join, the
//     hotspot, a draining scan) raise EBUSY.
//   - Station security accepts -1, SEC_OPEN (no key) and SEC_WPA_WPA2 (with a
//     key); AP security only SEC_OPEN (no key) and SEC_WPA_WPA2 (with a key).
//     Other values raise ValueError. A supplied key is 8 to 63 printable
//     ASCII bytes; an empty or invalid key is a ValueError, never an open
//     network.
//   - config('key') and config('password') raise ValueError: keys are never
//     read back. config() raises ValueError for hostname, txpower, antenna,
//     monitor, trace and reconnects: not supported.
//   - disconnect() turns the radio off; active() is then False.
//   - A staged hotspot is not restarted by config(); call active(False), then
//     active(True). The staged key stays in RAM until the owner's claim ends
//     (a different claim, owner stop or reset) and is wiped then; the key
//     passed to the service is a stack copy, overwritten after the call.
//   - AP_IF.isconnected() reports the hotspot up, not that a station joined:
//     the client list needs the claim (status('stations')).
//   - pm accepts exactly PM_NONE, PM_PERFORMANCE and PM_POWERSAVE.
//   - SSIDs read back as str if they are valid UTF-8, as bytes otherwise.
//
// What this file decides: argument checks, which instance a call comes from,
// the staged hotspot, the scan reader of each instance and the tuples. The
// claim, the mode machine and the drivers are the N52 service
// (znet_radio.h, znr_service()); the scan table and its rules are N25 and N26
// (firmware/net/scan_service.h). No SSID or key reaches a log, an exception
// text or a statistic.
//
// Caller duties:
//  - Build modznet.c with -DZNET_WITH_RADIO -DZNET_WITH_WLAN. The WLAN
//    entries need the radio binding.
//  - znw_bind() once at boot with the address hook; NULL unbinds.
//  - znw_owner_stopped() for every Stop of an instance beside
//    znr_owner_stopped(), znw_reset() where znr_reset() runs.
//  - Define znw_port_now_ms(), the millisecond clock the scan service uses.
//  - Step the scan service (zn_scansvc_step()) on every service poll. A
//    scan() that finds no step running stays at EAGAIN until its deadline.
//  - The staged hotspot and the scan reader table are touched by the owning
//    instance and by znw_owner_stopped() and znw_reset(), which run once the
//    instance has stopped. Call them from there, not while it runs.

#ifndef ZENIBA_ZNET_WLAN_H
#define ZENIBA_ZNET_WLAN_H

#include <stdint.h>

#include "py/obj.h"

#include "znet_radio.h"

#define ZNW_STA_IF 0
#define ZNW_AP_IF 1

// network.WLAN.status() values, those of the pinned CYW43 port.
#define ZNW_STAT_IDLE 0
#define ZNW_STAT_CONNECTING 1
#define ZNW_STAT_CONNECT_NO_IP 2
#define ZNW_STAT_GOT_IP 3
#define ZNW_STAT_CONNECT_FAIL (-1)
#define ZNW_STAT_NO_AP_FOUND (-2)
#define ZNW_STAT_WRONG_PASSWORD (-3)

// Security and power values of the pinned CYW43 port.
#define ZNW_SEC_OPEN 0
#define ZNW_SEC_WPA_WPA2 0x00400006
#define ZNW_SEC_WPA3 0x01000004
#define ZNW_SEC_WPA2_WPA3 0x01400004
#define ZNW_SEC_UNKNOWN (-1)

#define ZNW_PM_NONE 0x11140
#define ZNW_PM_PERFORMANCE 0xa11140
#define ZNW_PM_POWERSAVE 0xa11142

// A station address change. dhcp 1 means DHCP and nothing else is set.
typedef struct {
    uint8_t dhcp;
    uint8_t prefix; // 0 to 32 as given; the service checks the range
    uint8_t address[4];
    uint8_t gateway[4];
    uint8_t dns[4];
} znw_address_t;

typedef struct {
    // Applies DHCP or a static configuration (N48). The grant is the live
    // claim the caller just read; the service validates it again. Results
    // are ZNR_* codes.
    int (*set_address)(void *ctx, const znr_grant_t *grant, const znw_address_t *address);
} znw_service_t;

typedef struct {
    uint32_t setters;        // setter calls that passed the authority check
    uint32_t refused;        // setter calls refused for want of a claim
    uint32_t scan_starts;    // scans requested from the service
    uint32_t scan_reads;     // result lists returned
    uint32_t scan_cancels;   // readers cancelled for the owner or a reset
    uint32_t staged_wiped;   // times a staged hotspot was cleared
    uint32_t key_bytes_wiped; // key bytes overwritten after use or clearing
} znw_stats_t;

// Port function: the millisecond clock, wrapping.
uint32_t znw_port_now_ms(void);

void znw_bind(const znw_service_t *service, void *ctx);
void znw_owner_stopped(uint8_t slot, uint32_t generation);
void znw_reset(void);
znw_stats_t znw_stats(void);

extern const mp_obj_type_t znw_wlan_type;

// Entries for the znet module table (modznet.c, with ZNET_WITH_WLAN).
#define ZNW_MODULE_ENTRIES \
    { MP_ROM_QSTR(MP_QSTR_WLAN), MP_ROM_PTR(&znw_wlan_type) }, \
    { MP_ROM_QSTR(MP_QSTR_STA_IF), MP_ROM_INT(ZNW_STA_IF) }, \
    { MP_ROM_QSTR(MP_QSTR_AP_IF), MP_ROM_INT(ZNW_AP_IF) }, \
    { MP_ROM_QSTR(MP_QSTR_STAT_IDLE), MP_ROM_INT(ZNW_STAT_IDLE) }, \
    { MP_ROM_QSTR(MP_QSTR_STAT_CONNECTING), MP_ROM_INT(ZNW_STAT_CONNECTING) }, \
    { MP_ROM_QSTR(MP_QSTR_STAT_CONNECT_NO_IP), MP_ROM_INT(ZNW_STAT_CONNECT_NO_IP) }, \
    { MP_ROM_QSTR(MP_QSTR_STAT_GOT_IP), MP_ROM_INT(ZNW_STAT_GOT_IP) }, \
    { MP_ROM_QSTR(MP_QSTR_STAT_CONNECT_FAIL), MP_ROM_INT(ZNW_STAT_CONNECT_FAIL) }, \
    { MP_ROM_QSTR(MP_QSTR_STAT_NO_AP_FOUND), MP_ROM_INT(ZNW_STAT_NO_AP_FOUND) }, \
    { MP_ROM_QSTR(MP_QSTR_STAT_WRONG_PASSWORD), MP_ROM_INT(ZNW_STAT_WRONG_PASSWORD) }, \
    { MP_ROM_QSTR(MP_QSTR_SEC_OPEN), MP_ROM_INT(ZNW_SEC_OPEN) }, \
    { MP_ROM_QSTR(MP_QSTR_SEC_WPA_WPA2), MP_ROM_INT(ZNW_SEC_WPA_WPA2) }, \
    { MP_ROM_QSTR(MP_QSTR_SEC_WPA3), MP_ROM_INT(ZNW_SEC_WPA3) }, \
    { MP_ROM_QSTR(MP_QSTR_SEC_WPA2_WPA3), MP_ROM_INT(ZNW_SEC_WPA2_WPA3) }, \
    { MP_ROM_QSTR(MP_QSTR_SEC_UNKNOWN), MP_ROM_INT(ZNW_SEC_UNKNOWN) }, \
    { MP_ROM_QSTR(MP_QSTR_PM_NONE), MP_ROM_INT(ZNW_PM_NONE) }, \
    { MP_ROM_QSTR(MP_QSTR_PM_PERFORMANCE), MP_ROM_INT(ZNW_PM_PERFORMANCE) }, \
    { MP_ROM_QSTR(MP_QSTR_PM_POWERSAVE), MP_ROM_INT(ZNW_PM_POWERSAVE) },

#endif // ZENIBA_ZNET_WLAN_H

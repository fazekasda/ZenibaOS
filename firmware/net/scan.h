// SPDX-License-Identifier: Apache-2.0
//
// Native Wi-Fi scan tables. Plan row N25; design "Scan" in
// docs/network-design.md. This is the SET05 table of
// experiment/network-service/c/zeniba_scan.c with the same zn_scan_* calls
// and behaviour, plus a second projection kept per access point (BSSID). The
// SET05 host test, experiment/network-service/test/host_scan.c, runs
// unchanged against this file.
//
// SET05 text follows.
//
// The pinned network.WLAN.scan() waits up to 10 s on core 0 and builds Python
// objects inside the CYW43 result callback, which runs from PendSV. This
// module starts the driver's escan and returns at once. The callback copies
// each result into one fixed table in static memory and allocates nothing.
// The caller polls for the end and then reads the table.
//
// A scan has a 32-bit token, never 0, that changes with every start. The
// driver hands the token back to the callback as its env pointer. A callback
// whose token is not the running scan's (cancelled, timed out, superseded,
// reset, or from an earlier VM) changes nothing and is counted as late.
//
// The table keeps one row per network: SSID bytes plus open or secured. A
// second access point with the same name and security keeps the stronger
// signal and its channel. When all ZN_SCAN_MAX rows are taken, a new network
// replaces the weakest row if it is stronger and is dropped otherwise, so
// the table ends with the strongest networks heard. Hidden networks (empty
// or all-NUL SSID) and results with an impossible SSID length are counted
// and not stored. When the scan completes, the rows are sorted by signal,
// strongest first, and stay readable until the next start, cancel or reset.
//
// The driver has no call to stop a scan, and it hands every scan event to
// whatever scan is current: it drops the firmware's sync ID, so nobody can
// tell which request an event answers. A scan that is cancelled, times out or
// is replaced therefore drains. Its results are ignored, and a new start is
// refused as busy until its completion arrives or ZN_SCAN_DRAIN_MS have
// passed since it was given up. Otherwise its rows and completion could fill
// and end the new scan. An event later than that bound would still do so.
//
// All functions take the lwIP lock, which suspends PendSV on both cores, so
// the callback cannot run while they change the table. Call them from system
// code on one core; they do not block.
#pragma once

#include <stddef.h>
#include <stdint.h>

#define ZN_SCAN_MAX 16
#define ZN_SCAN_SSID_MAX 32
#define ZN_SCAN_TIMEOUT_MIN_MS 1000
#define ZN_SCAN_TIMEOUT_MAX_MS 30000
// A foreign scan (vendor WLAN.scan(), another user of the driver) that still
// looks active this long after it was first seen is taken as stuck. The
// vendor scan gives up after 10 s, but its completion may come later.
#define ZN_SCAN_STUCK_MS ZN_SCAN_DRAIN_MS
// How long a scan may still send events after it was given up. At least as
// long as the latest completion a scan may wait for, plus two driver stalls
// of 1 s each: waiting for a free bus credit and for the reply to a request.
#define ZN_SCAN_DRAIN_MS (ZN_SCAN_TIMEOUT_MAX_MS + 2000)

// zn_scan_poll() results.
#define ZN_SCAN_RUNNING 0
#define ZN_SCAN_DONE 1
// Errors, all below -100 so they cannot be confused with a driver errno,
// which zn_scan_start() returns negated (for example -EPERM while the
// station interface is down).
#define ZN_SCAN_EBUSY (-101)      // a scan is running or draining
#define ZN_SCAN_EINVAL (-102)     // timeout out of range
#define ZN_SCAN_ETIMEDOUT (-103)  // no completion before the deadline
#define ZN_SCAN_ECANCELLED (-104) // zn_scan_cancel() or zn_scan_reset()
#define ZN_SCAN_ELOST (-105)      // another user replaced the scan, or the driver was reset
#define ZN_SCAN_ESTALE (-106)     // the token names no scan with results

typedef struct zn_scan_ap {
    uint8_t ssid[ZN_SCAN_SSID_MAX];
    uint8_t ssid_len; // 1..32
    uint8_t secured;  // 0 open, 1 any privacy bit, WPA or RSN element
    uint8_t channel;  // 1..14, 0 when the driver reported another value
    uint8_t seen;     // results merged into this row, saturating at 255
    int16_t rssi;     // dBm, clamped to -127..0
} zn_scan_ap_t;

// The BSSID projection (N25). The same callback fills it next to the SET05
// table above, which it never changes. Rules:
//
// - One row per BSSID. A repeated BSSID is merged: the observation with the
//   stronger signal (clamped) replaces every field of the row; an equal or
//   weaker one only raises seen. So the row describes one beacon or probe
//   response, never a mix of two.
// - Hidden networks are kept, with hidden set and the SSID bytes as the
//   driver gave them (empty or all NUL). SSIDs are raw bytes, never decoded.
// - A result with an SSID length over 32 is malformed and enters neither
//   table.
// - Up to ZN_SCAN_BSS_MAX rows. When they are taken, a new BSSID replaces the
//   row that sorts last if it sorts before it, and each new BSSID that
//   cannot stay, or whose arrival evicts one, adds 1 to overflow. So the
//   table ends with the strongest BSSIDs heard, and overflow > 0 says the
//   list is not complete. overflow counts events, not distinct BSSIDs: a
//   BSSID that is evicted and heard again counts again, and an observation
//   of a BSSID absent from a full table counts each time it is refused.
//   An evicted row is gone; if its BSSID returns, it starts a new row whose
//   seen begins again at 1. overflow saturates at 65535 per scan.
// - On completion the rows are sorted by signal, strongest first, then by
//   BSSID bytes, lowest first. The order does not depend on the driver's.
// - security holds only what the pinned driver reports: the privacy
//   capability bit, a WPA element and an RSN element (ZN_SCAN_SEC_*). It
//   cannot tell WPA2 from WPA3, personal from enterprise, or WEP from WPA.
// - The rows are readable only while zn_scan_count() would succeed, and are
//   forgotten with the SET05 rows: at a start, cancel, timeout, loss or
//   reset. A stale or late callback changes neither table.
#define ZN_SCAN_BSS_MAX 24
#define ZN_SCAN_SEC_PRIVACY 0x01 // capability privacy bit (WEP or any WPA)
#define ZN_SCAN_SEC_WPA 0x02     // WPA vendor element
#define ZN_SCAN_SEC_RSN 0x04     // RSN element (WPA2, WPA3, OWE)
#define ZN_SCAN_SEC_KNOWN 0x07

typedef struct zn_scan_bss {
    uint8_t bssid[6];
    uint8_t ssid[ZN_SCAN_SSID_MAX]; // bytes past ssid_len are 0
    uint8_t ssid_len;               // 0..32
    uint8_t hidden;                 // 1 when ssid_len is 0 or every byte is NUL
    uint8_t security;               // ZN_SCAN_SEC_* bits, 0 for open
    uint8_t channel;                // 1..14, 0 when the driver reported another value
    uint8_t seen;                   // observations merged, saturating at 255,
                                    // restarts at 1 if the BSSID was evicted
    uint8_t _pad;
    int16_t rssi;                   // dBm, clamped to -127..0
} zn_scan_bss_t;

typedef struct zn_scan_stats {
    uint32_t started;
    uint32_t completed;
    uint32_t timeouts;
    uint32_t cancelled;
    uint32_t lost;      // replaced by another user, or the driver was reset
    uint32_t failed;    // driver refused to start
    uint32_t results;   // callbacks for the running scan
    uint32_t late;      // callbacks for any other token
    uint32_t hidden;    // hidden networks not stored
    uint32_t malformed; // impossible SSID length, not stored
    uint32_t dropped;   // networks lost to a full table, evicted or refused
    uint32_t unstuck;   // stuck driver scans cleared, own or foreign
    uint32_t bss_overflow; // overflow events since boot, not distinct BSSIDs
} zn_scan_stats_t;

// Starts a scan that ends with ZN_SCAN_ETIMEDOUT timeout_ms after now_ms
// unless the driver completes it first. Writes the token and returns 0, or
// returns an error: ZN_SCAN_EBUSY, ZN_SCAN_EINVAL or the driver's negated
// errno. Any earlier results are forgotten, also on failure.
int zn_scan_start(uint32_t now_ms, uint32_t timeout_ms, uint32_t *token);
// ZN_SCAN_RUNNING, ZN_SCAN_DONE or an error. A scan that ends here hands the
// driver back idle, or drains if no completion arrived. Repeating the call
// after the end repeats the result.
int zn_scan_poll(uint32_t token, uint32_t now_ms);
// Rows of a completed scan, 0..ZN_SCAN_MAX, or ZN_SCAN_ESTALE.
int zn_scan_count(uint32_t token);
// Copies row index (0 is the strongest) of a completed scan. Returns 0, or
// ZN_SCAN_ESTALE or ZN_SCAN_EINVAL.
int zn_scan_get(uint32_t token, int index, zn_scan_ap_t *out);
// Hidden networks heard by a completed scan, or ZN_SCAN_ESTALE.
int zn_scan_hidden(uint32_t token);
// Ends a running scan as cancelled and forgets the results of a finished one.
// A cancelled scan drains (see above).
// A token that is not current is ignored.
void zn_scan_cancel(uint32_t token, uint32_t now_ms);
// Cancels whatever scan there is, for a new VM, sleep or USB disk mode.
void zn_scan_reset(uint32_t now_ms);
// 1 while a scan runs or an abandoned one drains: zn_scan_start() would
// return ZN_SCAN_EBUSY. It does not look at foreign scans.
int zn_scan_active(uint32_t now_ms);
void zn_scan_get_stats(zn_scan_stats_t *out);

// BSSID projection of a completed scan. Count: rows 0..ZN_SCAN_BSS_MAX, or
// ZN_SCAN_ESTALE. Get: copies row index (0 sorts first) and returns 0, or
// ZN_SCAN_ESTALE or ZN_SCAN_EINVAL. Overflow: events where an observation of
// a BSSID without a row met a full table (see above; events, not distinct
// BSSIDs), or ZN_SCAN_ESTALE. All take the same token as zn_scan_count().
int zn_scan_bss_count(uint32_t token);
int zn_scan_bss_get(uint32_t token, int index, zn_scan_bss_t *out);
int zn_scan_bss_overflow(uint32_t token);

// SPDX-License-Identifier: Apache-2.0
//
// The scan binding: the lifecycle of firmware/src/net/scan.rs (N26) carried
// out on the scan table of scan.c (N25) and the station interface. Plan row
// N26. It replaces the Scanner of experiment/network-service/zeniba_wifiscan.py
// (SET05) for native code. Internal to firmware/net; nothing here is part of
// net_abi.h, and no image includes it yet.
//
// The rules of scan.rs decide everything: refusals, shared readers, when
// the station goes up and down, which readers hear of an end. They are
// reached through zn_scan_rules_t, a table of C calls, one per Scan method.
// The production Rust export of that table belongs to the row that links
// Rust into the native image; the host tests build it from scan.rs.
//
// The station is reached through zn_scan_station_port_t. The port reads the
// interface (ap, active, link status, interface epoch), switches the
// station interface and notifies a reader. Nothing else touches the radio.
//
// Calls, all on core 0 from system code, without the lwIP lock held (the
// table takes it itself):
//
//   zn_scansvc_request()  a reader asks; returns its token or a refusal.
//   zn_scansvc_step()     polls the running scan; call on every service poll.
//   zn_scansvc_state()    a reader's state; after DONE the table token reads
//                         the rows with zn_scan_get / zn_scan_bss_get.
//   zn_scansvc_cancel()   a reader leaves.
//   zn_scansvc_reset()    new VM, Sleep, USB disk mode.
//
// passive scans are refused as ZN_SCANSVC_UNSUPPORTED: scan.c starts active
// scans only. No SSID or row content passes through this file.
#ifndef ZENIBA_NET_SCAN_SERVICE_H
#define ZENIBA_NET_SCAN_SERVICE_H

#include <stdint.h>

// Reasons. Refusals of a request, and why a reader ended without rows.
#define ZN_SCANSVC_BUSY        1  // a conflicting scan runs, the table drains or
                                  // the service is closed, see zn_scansvc_open()
#define ZN_SCANSVC_JOINING     2  // the station is joining
#define ZN_SCANSVC_AP          3  // the access point is up
#define ZN_SCANSVC_FULL        4  // every reader slot is taken
#define ZN_SCANSVC_UNSUPPORTED 5  // passive scan
#define ZN_SCANSVC_RADIO       6  // station or driver refused a start; a reader
                                  // state, never a request return; errno via
                                  // zn_scansvc_state()
#define ZN_SCANSVC_TIMEOUT     7
#define ZN_SCANSVC_CANCELLED   8
#define ZN_SCANSVC_LOST        9
#define ZN_SCANSVC_ERROR       10

// zn_scansvc_state() results; a negative value is -reason.
#define ZN_SCANSVC_WAITING 0
#define ZN_SCANSVC_DONE    1
#define ZN_SCANSVC_STALE   (-100)

#define ZN_SCANSVC_READERS 4u
// Deadline of one physical scan, scan.rs TIMEOUT_MS and V1 DEFAULT_TIMEOUT_MS.
#define ZN_SCANSVC_TIMEOUT_MS 8000u

typedef struct {
    uint8_t ap;      // access point interface up
    uint8_t active;  // station interface up
    int32_t status;  // CYW43 link status, 0 idle, 1 and 2 joining
    uint32_t epoch;  // interface epoch
} zn_scan_station_t;

typedef struct {
    void *ctx;
    void (*read)(void *ctx, zn_scan_station_t *out);
    // Returns 0, or a negative errno.
    int (*set_active)(void *ctx, int on);
    void (*notify)(void *ctx, uint32_t reader);
} zn_scan_station_port_t;

// Effects of a rules call, carried out in field order.
typedef struct {
    uint32_t cancel;  // table token to zn_scan_cancel, or 0
    uint8_t reset;    // zn_scan_reset
    uint8_t deactivate;
    uint8_t notified;
    uint8_t _pad;
    uint32_t notify[ZN_SCANSVC_READERS];
} zn_scan_effects_t;

// The rules of scan.rs. request returns 0 (joined), 1 (start), 2 (start
// after activation) or -reason. started takes rc 0 with the table token, or
// -reason with the errno in err. ended takes zn_scan_poll()'s end value.
// state returns ZN_SCANSVC_* and the table token after DONE, and for a
// Radio failure writes the errno to *err.
typedef struct {
    void *ctx;
    int32_t (*request)(void *ctx, int passive, const zn_scan_station_t *st,
        int table_busy, uint32_t *reader);
    void (*started)(void *ctx, uint32_t reader, int32_t rc, int32_t err,
        uint32_t table, const zn_scan_station_t *st, zn_scan_effects_t *fx);
    void (*ended)(void *ctx, uint32_t table, int32_t outcome,
        const zn_scan_station_t *st, zn_scan_effects_t *fx);
    void (*cancel)(void *ctx, uint32_t reader, const zn_scan_station_t *st,
        zn_scan_effects_t *fx);
    void (*reset)(void *ctx, const zn_scan_station_t *st, zn_scan_effects_t *fx);
    int32_t (*state)(void *ctx, uint32_t reader, uint32_t *table, int32_t *err);
    uint32_t (*running)(void *ctx);
} zn_scan_rules_t;

typedef struct {
    uint32_t requests, refused, starts, activations, deactivations;
    uint32_t ends, notifies, cancels, resets;
} zn_scansvc_stats_t;

// Binds the rules and the station and leaves the service closed.
void zn_scansvc_init(const zn_scan_rules_t *rules, const zn_scan_station_port_t *port);
// The service is closed from a hardware reset until the network service has
// started, and again from the beginning of its stop until the next start. An
// app can call at any of these times. While closed a request is refused as BUSY,
// a state is STALE, and step and cancel do nothing. zn_scansvc_reset() works
// while closed: the stop closes first and then ends the running scan with it.
// Before the first init it does nothing.
//
// Closing does not wait for a call that is already inside on core 1. No stop
// can meet a call of a worker: a soft reset retires core 1 first
// (zeniba_soft_reset_begin()), and Service.shutdown() refuses while a worker
// holds its slot. On wake the saved worker starts before the network does; it
// finds the service closed.
//
// Known limit, accepted on 26 December 2026: a plain _thread that a developer
// starts on core 1 without the worker loop holds no worker slot, so
// Service.shutdown() does not refuse. If that thread is inside a scan call
// while the service stops and starts again, it can read the cleared station (a
// null pointer) or leave a scan that nobody polls. While the launcher's worker
// loop runs, _thread refuses a second thread on core 1 ("core1 in use").
void zn_scansvc_open(void);
void zn_scansvc_close(void);
// 0 and *reader, or a refusal reason: BUSY, JOINING, AP, FULL or
// UNSUPPORTED. A start that fails after acceptance still returns 0; the
// reader's state then gives -RADIO or -BUSY, and *err stays 0. A failed
// reader keeps its reason until it cancels or the next physical scan starts,
// which frees its slot.
int32_t zn_scansvc_request(int passive, uint32_t now_ms, uint32_t *reader, int32_t *err);
void zn_scansvc_step(uint32_t now_ms);
int32_t zn_scansvc_state(uint32_t reader, uint32_t *table, int32_t *err);
void zn_scansvc_cancel(uint32_t reader, uint32_t now_ms);
void zn_scansvc_reset(uint32_t now_ms);
zn_scansvc_stats_t zn_scansvc_stats(void);

#endif // ZENIBA_NET_SCAN_SERVICE_H

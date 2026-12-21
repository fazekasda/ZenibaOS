// SPDX-License-Identifier: Apache-2.0
//
// The C contract of the radio rules (plan row N84): the znx_radio_* entry
// points of firmware/src/net/ffi/radio.rs over the claim table (claim.rs, N47)
// and the mode machine (mode.rs, N51). Internal to firmware/net; nothing here
// is part of net_abi.h.
//
// Build. The entry points exist only in a build with --cfg zeniba_radio_ffi
// (firmware/src/net/ffi/mod.rs). The native image does not set it, so its
// linked size stays as audited until a row enables the radio service. The
// ABI test (experiment/netnative/test/native/radio_ffi) sets it.
//
// The production service adapter (the znr_service_t table of
// firmware/runtime/znet_radio.h) calls these functions and carries out the
// returned action. The adapter decides nothing about claims or transitions;
// it converts its arguments and reports the driver's results back as events.
//
// Lifetime.
//  - The radio starts uninitialized. znx_radio_init() succeeds once. A second
//    call gives ZNX_RADIO_E_INVAL and changes nothing, so a released claim
//    sequence is never handed out again.
//  - Before a successful init, every call gives ZNX_RADIO_E_INVAL (znx_radio_holder
//    and znx_radio_take_report give 0) and writes no output.
//  - The VM epoch belongs to the runtime. Each VM gets a new epoch from a
//    counter that is never reused. znx_radio_vm_reset() with the current epoch
//    gives ZNX_RADIO_E_INVAL and changes nothing.
//
// Ownership. A grant names its holder by slot and generation, and the owner's
// VM epoch is the radio's own. A grant is live only when every field equals
// the live claim: owner, takeover flag and sequence. A released, replaced or
// previous-VM grant is stale.
//
// Status results per call. ZNX_RADIO_OK is 0. The codes equal the ZNR_E_*
// values of znet_radio.h.
//   znx_radio_claim:
//       another instance holds the claim:            BUSY
//       sequence space exhausted:                    NOMEM
//   znx_radio_release, znx_radio_check_live:
//       the grant is not the live one (stale, released, another owner,
//       another takeover flag, or no claim):         PERM
//   znx_radio_switch:
//       a switch runs, or a trial or write is active: BUSY
//       checked is 0:                                 INVAL
//       reserved is 0:                                NOMEM
//       another owner's grant, or a disruptive change without takeover: BUSY
//       a stale or released grant of the holder, or no claim:          PERM
//   znx_radio_configure_check, znx_radio_configure_commit:
//       as switch, for the configuration gates and the grant (BUSY or PERM)
//   znx_radio_event, znx_radio_sync, znx_radio_force_stop, znx_radio_vm_reset,
//   and any argument outside its listed values: INVAL, with nothing changed.
//
// Locking. The Rust side keeps one table behind a spin lock, so each call is
// atomic. A sequence of calls is not atomic. Run these under the caller's
// exclusive access (core 0, or the caller's own serialization), or check again:
//   - znx_radio_configure_check, then the change is applied, then
//     znx_radio_configure_commit (which re-checks);
//   - znx_radio_check_live, then the read it guards (clients, settings);
//   - an action and the driver step it asks for, before the next call.
//
// Caller duties.
//  - Call znx_radio_init() once at boot.
//  - Carry out each action completely before the next call. ZNX_RADIO_ACT_NONE
//    means wait for an event or a tick.
//  - Probe bits are the caller's reading right before the call. They are not
//    cached.
//  - Failure causes are ZN_LINK_CAUSE_* values in 1..=ZN_LINK_CAUSE_SHUTDOWN.
//    znx_radio_force_stop takes the same range and keeps REQUESTED; every other
//    cause is recorded as SHUTDOWN.

#ifndef ZENIBA_NET_RADIO_RULES_H
#define ZENIBA_NET_RADIO_RULES_H

#include <stdint.h>

#include "net_abi.h"

// Status results (equal to ZNR_OK and ZNR_E_* of znet_radio.h).
#define ZNX_RADIO_OK      0
#define ZNX_RADIO_E_BUSY  (-1)
#define ZNX_RADIO_E_PERM  (-2)
#define ZNX_RADIO_E_INVAL (-3)
#define ZNX_RADIO_E_NOMEM (-4)

// Probe bits: the caller's reading right before a call.
#define ZNX_RADIO_PROBE_TRAFFIC   1u  // live transfers, listeners or sockets
#define ZNX_RADIO_PROBE_TRIAL     2u  // a Settings trial runs
#define ZNX_RADIO_PROBE_WRITING   4u  // a profile or settings write is active
#define ZNX_RADIO_PROBE_SCAN_BUSY 8u  // a scan runs or drains
#define ZNX_RADIO_PROBE_SAVED     16u // a usable saved selection exists

// Switch targets, as ZNR_TARGET_* of znet_radio.h.
#define ZNX_RADIO_TARGET_OFF     0u
#define ZNX_RADIO_TARGET_STATION 1u
#define ZNX_RADIO_TARGET_HOTSPOT 2u

// Driver work. Carry out exactly one per call, then wait for its event.
#define ZNX_RADIO_ACT_NONE          0u // wait for an event or a tick
#define ZNX_RADIO_ACT_RESET_SCAN    1u // reset the scan, then ZNX_RADIO_EV_SCAN_IDLE
#define ZNX_RADIO_ACT_RETIRE        2u // retire services, then ZNX_RADIO_EV_RETIRED
#define ZNX_RADIO_ACT_STOP_STATION  3u // leave the association, then EV_STOPPED
#define ZNX_RADIO_ACT_STOP_AP       4u // stop DHCP and the access point, then EV_STOPPED
#define ZNX_RADIO_ACT_CLEAR         5u // clear leases, address, route, DNS for epoch
#define ZNX_RADIO_ACT_START_STATION 6u // start under epoch, then EV_STATION_UP or _FAILED
#define ZNX_RADIO_ACT_START_AP      7u // start under epoch, then EV_AP_UP or _FAILED
#define ZNX_RADIO_ACT_REBOOT        8u // cleanup failed: reboot through recovery

// Driver results, read by znx_radio_event_t.kind.
#define ZNX_RADIO_EV_SCAN_IDLE       1u
#define ZNX_RADIO_EV_RETIRED         2u
#define ZNX_RADIO_EV_STOPPED         3u // flag: the driver shows the interface down
#define ZNX_RADIO_EV_CLEARED         4u // station, ap, torn_*: what the clear found
#define ZNX_RADIO_EV_STATION_UP      5u // epoch, station, ap
#define ZNX_RADIO_EV_STATION_FAILED  6u // epoch, cause
#define ZNX_RADIO_EV_AP_UP           7u // epoch, station, ap, protected, dhcp_*
#define ZNX_RADIO_EV_AP_FAILED       8u // epoch, cause

// Report outcomes, as znx_radio_report_t.outcome.
#define ZNX_RADIO_OUT_READY     0u
#define ZNX_RADIO_OUT_ABORTED   1u // detail: one of ZNX_RADIO_ABORT_*
#define ZNX_RADIO_OUT_FAILED    2u // cause: a ZN_LINK_CAUSE_*
#define ZNX_RADIO_OUT_STOPPED   3u
#define ZNX_RADIO_OUT_REBOOT    4u

// Abort details.
#define ZNX_RADIO_ABORT_SCAN_STALLED 0u
#define ZNX_RADIO_ABORT_AUTHORITY    1u
#define ZNX_RADIO_ABORT_BUSY         2u

// A grant as the holder knows it. Same layout as znr_grant_t.
typedef struct {
    uint8_t slot;
    uint8_t takeover;
    uint32_t generation;
    uint32_t sequence; // never zero
} znx_radio_grant_t;

typedef struct {
    uint8_t kind;      // ZNX_RADIO_ACT_*
    uint8_t protected; // ACT_START_AP: the security to bring up
    uint32_t epoch;    // the interface epoch of CLEAR and the START actions
} znx_radio_action_t;

typedef struct {
    uint8_t kind;         // ZNX_RADIO_EV_*
    uint8_t station;      // interface bits
    uint8_t ap;
    uint8_t flag;         // STOPPED
    uint8_t protected;    // AP_UP
    uint8_t dhcp_ap_only; // AP_UP
    uint8_t cause;        // STATION_FAILED, AP_FAILED: 1..ZN_LINK_CAUSE_SHUTDOWN
    uint8_t torn_address; // CLEARED
    uint8_t torn_route;
    uint8_t torn_dns;
    uint32_t epoch;
    int32_t dhcp_status;  // AP_UP: dhcp_server_status(), 0 when serving
} znx_radio_event_t;

typedef struct {
    uint8_t outcome;    // ZNX_RADIO_OUT_*
    uint8_t detail;     // ZNX_RADIO_ABORT_* when aborted
    uint8_t cause;      // ZN_LINK_CAUSE_* when failed
    uint8_t mode;       // ZN_LINK_MODE_* the radio is in now
    uint8_t has_grant;  // nonzero: grant is set
    znx_radio_grant_t grant;
} znx_radio_report_t;

_Static_assert(sizeof(znx_radio_grant_t) == 12, "znx_radio_grant_t layout");
_Static_assert(sizeof(znx_radio_action_t) == 8, "znx_radio_action_t layout");
_Static_assert(sizeof(znx_radio_event_t) == 20, "znx_radio_event_t layout");
_Static_assert(sizeof(znx_radio_report_t) == 20, "znx_radio_report_t layout");

// Initialize for the first VM: no claim, mode off. Succeeds once; see Lifetime.
int32_t znx_radio_init(uint32_t vm_epoch);

// Claim for slot/generation. *fresh is 1 if this call created the grant, 0 for
// a repeat by the holder. The repeat returns the live grant and ignores takeover.
int32_t znx_radio_claim(uint8_t slot, uint32_t generation, uint8_t takeover,
                        znx_radio_grant_t *out, uint8_t *fresh);

// Release. grant must be live. On ZNX_RADIO_OK, *out is the next action.
int32_t znx_radio_release(const znx_radio_grant_t *grant, uint32_t now,
                          uint32_t probe, znx_radio_action_t *out);

// Ask for a switch. On ZNX_RADIO_OK, *out is the first action. On any refusal
// nothing changed. `protected` is used only for TARGET_HOTSPOT.
int32_t znx_radio_switch(const znx_radio_grant_t *grant, uint8_t kind,
                         uint8_t protected, uint8_t checked, uint8_t reserved,
                         uint32_t now, uint32_t probe, znx_radio_action_t *out);

// Configuration: check before disrupting, then commit once applied. disruptive
// is nonzero when the change would interrupt ordinary users.
int32_t znx_radio_configure_check(const znx_radio_grant_t *grant, uint8_t disruptive,
                                  uint32_t probe);
int32_t znx_radio_configure_commit(const znx_radio_grant_t *grant, uint8_t disruptive,
                                   uint32_t probe);

// Live check for a read the holder asks for (clients, settings). Not atomic with
// the read; see Locking.
int32_t znx_radio_check_live(const znx_radio_grant_t *grant);

// The live grant. Returns 1 and writes *out if there is one, 0 if none or if the
// radio is not initialized.
int32_t znx_radio_holder(znx_radio_grant_t *out);

// Feed one driver result. On ZNX_RADIO_OK, *out is the next action.
int32_t znx_radio_event(const znx_radio_event_t *ev, uint32_t now, uint32_t probe,
                        znx_radio_action_t *out);

// Time has passed. On ZNX_RADIO_OK, *out is the next action.
int32_t znx_radio_tick(uint32_t now, uint32_t probe, znx_radio_action_t *out);

// An instance stopped, for any reason: releases its claim, if it holds one.
// On ZNX_RADIO_OK, *out is the next action.
int32_t znx_radio_owner_stopped(uint8_t slot, uint32_t generation, uint32_t now,
                                uint32_t probe, znx_radio_action_t *out);

// A new VM starts with vm_epoch: drops the claim, and every old grant is stale.
// vm_epoch must differ from the current one. On ZNX_RADIO_OK, *out is the next
// action.
int32_t znx_radio_vm_reset(uint32_t vm_epoch, uint32_t now, uint32_t probe,
                           znx_radio_action_t *out);

// System priority: stop offline from any step. cause is a ZN_LINK_CAUSE_* in
// 1..ZN_LINK_CAUSE_SHUTDOWN. On ZNX_RADIO_OK, *out is the next action.
int32_t znx_radio_force_stop(uint8_t cause, uint32_t now, uint32_t probe,
                             znx_radio_action_t *out);

// The report of the last finished switch, once. Returns 1 and writes *out if
// there was one, 0 if not or if the radio is not initialized.
int32_t znx_radio_take_report(znx_radio_report_t *out);

// Write the owned link fields into *snapshot; the other fields stay.
int32_t znx_radio_fill_link(zn_link_snapshot_t *snapshot);

// Take the link the station machine published, after one of its steps. mode is
// a ZN_LINK_MODE_*, phase a ZN_LINK_PHASE_* up to STOPPING, and cause a
// ZN_LINK_CAUSE_* up to SHUTDOWN.
int32_t znx_radio_sync(uint32_t interface_epoch, uint32_t sequence, uint8_t mode,
                       uint8_t phase, uint8_t cause);

// Bit 0: new operations may start. Bit 1: the station must not retry.
int32_t znx_radio_flags(uint32_t *out);

#endif // ZENIBA_NET_RADIO_RULES_H

// SPDX-License-Identifier: Apache-2.0
//
// The radio control binding of the `znet` module (task N52): info(),
// capabilities(), claim_radio() and the Radio object with hotspot(),
// connect(), off(), release(), clients() and configure(). See "Radio control"
// and "Exclusive mode transition" in docs/network-design.md.
//
//   znet.info() -> dict       the latest published link snapshot
//   znet.capabilities() -> dict
//   znet.claim_radio(takeover=False) -> Radio
//   Radio.hotspot(ssid, key=None, channel=None)   open if key is omitted
//   Radio.connect(ssid=None, key=None, bssid=None, channel=None)
//                             ssid None joins the saved selection
//   Radio.off()
//   Radio.release()           own claim only
//   Radio.clients() -> [bytes(6)]   associated MACs (empty unless hotspot)
//   Radio.configure(power=None, country=None)
//   Radio.takeover            the grant's flag
//
// Switches are asynchronous. A call that is accepted returns None; the
// result arrives as link records of znet.events() (modznet.h). A switch that
// ended without a change (stalled scan, lost authority) publishes the
// unchanged snapshot with a nonzero error; a failed setup publishes the
// settled snapshot with ZN_STATUS_IO. Refusals raise OSError: EBUSY (another
// claim, no takeover for a disruptive change, a switch is running, a trial or
// write), EPERM (not the holder, or the grant is stale), EINVAL, ENOMEM,
// ENODEV (no service). Argument errors raise ValueError or TypeError before
// anything reaches the service.
//
// What this file decides: argument checks, which instance a call comes from,
// the object, and the one place link snapshots are published. Claims, the
// mode machine and the drivers are the service behind znr_service_t
// (firmware/src/net/claim.rs, mode.rs and the C adapters). Keys are copied
// to the stack, passed once and overwritten; nothing here logs, keeps or
// prints an SSID or a key, and exception text never contains one.
//
// Caller duties:
//  - znr_bind() once at boot. NULL unbinds.
//  - znr_publish_link() is the only publisher of link snapshots while this
//    binding is built in (ZNET_WITH_RADIO). The service never calls
//    znb_publish() itself: a direct call would update the watches but not
//    info(), and they would disagree.

//  - znr_owner_stopped() for every Stop of an instance beside zo_stop_slot(),
//    znr_force_stop() for shutdown, Sleep, USB handoff and recovery,
//    znr_reset() where znb_reset() runs.
//  - For Sleep, USB handoff and shutdown call znr_owner_stopped() for each
//    stopped instance first and znr_force_stop() after it. A release that
//    starts a rejoin is then redirected to offline, so nothing rejoins
//    while the system has priority.
//  - The service calls znr_request_reboot() only after a failed cleanup.
//    Every other failure leaves the radio at a safe mode.
//  - Define znr_port_reboot() (the existing recovery path).
//  - Build modznet.c with -DZNET_WITH_RADIO to add the entries below.
//  - A ZNR_HOTSPOT_ONLY build defines znr_port_may_claim().

#ifndef ZENIBA_ZNET_RADIO_H
#define ZENIBA_ZNET_RADIO_H

#include <stdbool.h>
#include <stdint.h>

#include "py/obj.h"

#include "net_abi.h"

// Service results. Zero is success. The numbers equal ZNX_RADIO_E_* of
// firmware/net/radio_rules.h. Which result a call gives is fixed per call
// (N84; the production adapter firmware/runtime/znet_radio_service.c passes
// them on unchanged):
//   claim:               another instance holds the claim: BUSY;
//                        sequence space exhausted: NOMEM
//   release, clients:    the grant is not the live one (released, replaced,
//                        another owner, another takeover flag, no claim): PERM
//   switch, configure:   a switch runs, or a trial or write is active: BUSY;
//                        another owner's grant, or a disruptive change without
//                        takeover: BUSY; a stale or released grant of the
//                        holder, or no claim: PERM; an invalid target: INVAL;
//                        resources not reserved: NOMEM
//   owner stop, VM reset, force stop: no status; nothing is returned to a guest
#define ZNR_OK 0
#define ZNR_E_BUSY (-1)  // EBUSY: another owner, a takeover needed, or a switch running
#define ZNR_E_PERM (-2)  // EPERM: not the live grant (stale, released, or no claim)
#define ZNR_E_INVAL (-3) // EINVAL
#define ZNR_E_NOMEM (-4) // ENOMEM: a resource could not be reserved
#define ZNR_E_NOTSUP (-5)

// A build in which this binding runs only an access point (CTF12). The station
// stays with the network service and Settings:
//  - Radio has no connect() and no configure(). A station target is refused.
//  - hotspot() needs a key: there is no open access point.
//  - znr_port_may_claim() says who may claim.
//  - The saved selection is never stored, so a release always ends offline.
//  - The radio is without power before and after an access point, and off() is
//    done only when that was read back (zrb_radio_off, znet_radio_board.h).
//  - While the access point is up, Settings calls are refused.
#ifndef ZNR_HOTSPOT_ONLY
#define ZNR_HOTSPOT_ONLY 0
#endif

// The build-time lock of the access point. Without this definition a
// ZNR_HOTSPOT_ONLY build refuses hotspot() with EOPNOTSUPP, and the image leaves
// the driver's access point start out as well. Only the bench build of H02
// defines it (experiment/netnative/default.nix).
#ifndef ZENIBA_AP_UNLOCKED
#define ZENIBA_AP_UNLOCKED 0
#endif

#define ZNR_SSID_MAX 32u
#define ZNR_KEY_MIN 8u
#define ZNR_KEY_MAX 63u
#define ZNR_CLIENTS_MAX 8u

#define ZNR_POWER_OFF 0u      // no power saving
#define ZNR_POWER_BALANCED 1u
#define ZNR_POWER_SAVE 2u

#define ZNR_CAP_STATION 1u
#define ZNR_CAP_HOTSPOT_OPEN 2u
#define ZNR_CAP_HOTSPOT_PROTECTED 4u
#define ZNR_CAP_CLIENT_LIST 8u

#define ZNR_TARGET_OFF 0u
#define ZNR_TARGET_STATION 1u
#define ZNR_TARGET_HOTSPOT 2u

#define ZNR_CONFIG_POWER 1u
#define ZNR_CONFIG_COUNTRY 2u

// A claim as the holder knows it. The service checks it against its table.
typedef struct {
    uint8_t slot;
    uint8_t takeover;
    uint32_t generation;
    uint32_t sequence; // never zero
} znr_grant_t;

typedef struct {
    uint8_t kind;      // ZNR_TARGET_*
    uint8_t has_ssid;  // station only: 0 joins the saved selection
    uint8_t has_key;   // 0 for an open network
    uint8_t has_bssid;
    uint8_t ssid_len;
    uint8_t key_len;
    uint8_t channel;   // 0 for any
    uint8_t reserved;
    uint8_t ssid[ZNR_SSID_MAX];
    uint8_t key[ZNR_KEY_MAX + 1u];
    uint8_t bssid[6];
    uint8_t pad[2];
} znr_target_t;

typedef struct {
    uint8_t fields; // ZNR_CONFIG_*
    uint8_t power;
    uint8_t country[2];
} znr_config_t;

typedef struct {
    uint8_t flags;       // ZNR_CAP_*
    uint8_t max_clients; // the radio firmware's association limit
    uint8_t channel_min, channel_max; // under the current country
    uint8_t country[2];  // zero if none is set
    uint8_t power_modes; // bit n: ZNR_POWER n is supported
    uint8_t measured_valid;
    zn_limits_t compiled;
    zn_limits_t measured; // peaks; meaningful only if measured_valid
} znr_caps_t;

typedef struct {
    // claim: fresh is 1 if this call created the grant, 0 for a repeat.
    int (*claim)(void *ctx, uint8_t slot, uint32_t generation, int takeover, znr_grant_t *out, int *fresh);
    int (*release)(void *ctx, const znr_grant_t *grant);
    // Accepts or refuses one switch. Completion is published.
    int (*switch_to)(void *ctx, const znr_grant_t *grant, const znr_target_t *target);
    int (*configure)(void *ctx, const znr_grant_t *grant, const znr_config_t *config);
    // Associated MACs, at most cap; the count. The service validates the whole
    // grant against its live claim, in the same step that reads the clients:
    // a released or replaced grant gets ZNR_E_PERM and no MAC.
    int (*clients)(void *ctx, const znr_grant_t *grant, uint8_t macs[][6], uint32_t cap);
    void (*capabilities)(void *ctx, znr_caps_t *out);
    // The live grant, or 0 if none, for Settings to show and stop its owner.
    int (*holder)(void *ctx, znr_grant_t *out);
    void (*owner_stopped)(void *ctx, uint8_t slot, uint32_t generation);
    void (*force_stop)(void *ctx, uint8_t cause);
    void (*reset)(void *ctx);
} znr_service_t;

typedef struct {
    uint32_t claims;          // grants created
    uint32_t claim_rollbacks; // grants given back because the object failed
    uint32_t switches;        // switch_to() calls
    uint32_t refused;         // of them refused
    uint32_t wiped;           // key bytes overwritten after a call
    uint32_t publishes;
    uint32_t reboots;
    uint32_t owner_stops;
    uint32_t force_stops;
    uint32_t resets;
} znr_stats_t;

// Port function: the controlled reboot through the recovery path.
void znr_port_reboot(void);
#if ZNR_HOTSPOT_ONLY
// Port function: whether the instance bound to the calling core may claim the
// radio. claim_radio() raises OSError(EPERM) if not.
bool znr_port_may_claim(uint8_t slot);
#endif

void znr_bind(const znr_service_t *service, void *ctx);
// Stores the snapshot as the answer of info() and publishes it to the watches.
void znr_publish_link(const zn_link_snapshot_t *snapshot, zn_status_t error);
// Cleanup failed: reboot through the recovery path.
void znr_request_reboot(void);
int znr_holder(znr_grant_t *out);
// For the WLAN aliases (znet_wlan.h): the bound service and its context, or
// NULL; and a copy of the latest published snapshot (all zero before the
// first), the one info() reads.
const znr_service_t *znr_service(void **ctx);
void znr_link(zn_link_snapshot_t *out);
void znr_owner_stopped(uint8_t slot, uint32_t generation);
void znr_force_stop(uint8_t cause);
void znr_reset(void);
znr_stats_t znr_stats(void);

extern const mp_obj_fun_builtin_fixed_t znr_info_obj;
extern const mp_obj_fun_builtin_fixed_t znr_capabilities_obj;
extern const mp_obj_fun_builtin_var_t znr_claim_radio_obj;
extern const mp_obj_type_t znr_radio_type;

// Entries for the znet module table (modznet.c, with ZNET_WITH_RADIO).
#define ZNR_MODULE_ENTRIES \
    { MP_ROM_QSTR(MP_QSTR_info), MP_ROM_PTR(&znr_info_obj) }, \
    { MP_ROM_QSTR(MP_QSTR_capabilities), MP_ROM_PTR(&znr_capabilities_obj) }, \
    { MP_ROM_QSTR(MP_QSTR_claim_radio), MP_ROM_PTR(&znr_claim_radio_obj) }, \
    { MP_ROM_QSTR(MP_QSTR_Radio), MP_ROM_PTR(&znr_radio_type) }, \
    { MP_ROM_QSTR(MP_QSTR_MODE_OFF), MP_ROM_INT(ZN_LINK_MODE_OFF) }, \
    { MP_ROM_QSTR(MP_QSTR_MODE_STATION), MP_ROM_INT(ZN_LINK_MODE_STATION) }, \
    { MP_ROM_QSTR(MP_QSTR_MODE_HOTSPOT), MP_ROM_INT(ZN_LINK_MODE_HOTSPOT) }, \
    { MP_ROM_QSTR(MP_QSTR_POWER_OFF), MP_ROM_INT(ZNR_POWER_OFF) }, \
    { MP_ROM_QSTR(MP_QSTR_POWER_BALANCED), MP_ROM_INT(ZNR_POWER_BALANCED) }, \
    { MP_ROM_QSTR(MP_QSTR_POWER_SAVE), MP_ROM_INT(ZNR_POWER_SAVE) }, \
    { MP_ROM_QSTR(MP_QSTR_DHCP_OFF), MP_ROM_INT(ZN_LINK_DHCP_OFF) }, \
    { MP_ROM_QSTR(MP_QSTR_DHCP_PENDING), MP_ROM_INT(ZN_LINK_DHCP_CLIENT_PENDING) }, \
    { MP_ROM_QSTR(MP_QSTR_DHCP_BOUND), MP_ROM_INT(ZN_LINK_DHCP_CLIENT_BOUND) }, \
    { MP_ROM_QSTR(MP_QSTR_DHCP_SERVER), MP_ROM_INT(ZN_LINK_DHCP_SERVER) },

#endif // ZENIBA_ZNET_RADIO_H

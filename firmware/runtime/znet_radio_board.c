// SPDX-License-Identifier: Apache-2.0
//
// The board ports of the production radio service (plan row N87). See
// znet_radio_board.h for the contract: one awaited action, the core and lock
// rules, discarded late answers, secrets and the protected access point.

#include <stdbool.h>
#include <string.h>

#include "../net/ap.h"
#include "../net/radio_rules.h"
#include "../net/scan_service.h"
#include "../net/station.h"
#include "znet_radio.h"
#include "znet_radio_board.h"
#include "znet_radio_service.h"

// The transfer retirement of N42 (firmware/src/net/ffi/xfer.rs): ends every
// live transfer for a reconnect, adds the number of link ends to *ended. The
// ends are posted by the next poll of the transfer table.
void znx_xfer_interrupt(uint32_t *ended);

static struct {
    bool init;
    #if !ZNR_HOTSPOT_ONLY
    zn_station_t station;
    #endif
    zn_ap_t ap;
    bool dhcp_up;
    // The one awaited action: the kind of the last run.
    uint8_t kind;
    bool decided;  // ev holds the answer
    bool answered; // the answer was taken by the adapter
    znx_radio_event_t ev;
    znr_board_stats_t stats;
} B;

// ---- helpers -------------------------------------------------------------------

static bool hardware_here(void) {
    if (zrb_core() == ZRB_HW_CORE) {
        return true;
    }
    B.stats.wrong_core++;
    return false;
}

#if !ZNR_HOTSPOT_ONLY
static void wipe(void *p, size_t n) {
    volatile uint8_t *q = (volatile uint8_t *)p;
    while (n--) {
        *q++ = 0;
    }
}
#endif

static void decide(const znx_radio_event_t *ev) {
    B.ev = *ev;
    B.decided = true;
}

static void begin(uint8_t kind) {
    B.kind = kind;
    B.decided = false;
    B.answered = false;
    memset(&B.ev, 0, sizeof B.ev);
    B.stats.runs++;
}

#if !ZNR_HOTSPOT_ONLY
// A refusal of a join is reported once, by the next observation. Reading it
// here keeps it from failing the next station start.
static void drain_refusal(void) {
    zn_station_observation_t o = zn_station_observe(&B.station, NULL);
    if (o.refused) {
        B.stats.refusals_drained++;
    }
}
#endif

static void station_failed(uint8_t cause) {
    znx_radio_event_t ev;
    memset(&ev, 0, sizeof ev);
    ev.kind = ZNX_RADIO_EV_STATION_FAILED;
    ev.cause = cause;
    decide(&ev);
}

static void ap_failed(uint8_t cause, int32_t dhcp_status) {
    znx_radio_event_t ev;
    memset(&ev, 0, sizeof ev);
    ev.kind = ZNX_RADIO_EV_AP_FAILED;
    ev.cause = cause;
    ev.dhcp_status = dhcp_status;
    decide(&ev);
}

// ---- station start -------------------------------------------------------------

#if !ZNR_HOTSPOT_ONLY
// Reads the join. Only a finished join decides; joining, or associated without
// an address yet, waits for the next poll or the adapter's deadline.
static void station_decide(void) {
    zn_station_observation_t o = zn_station_observe(&B.station, NULL);
    if (o.refused) {
        station_failed(ZN_LINK_CAUSE_DRIVER);
        return;
    }
    switch (o.reading) {
    case ZN_STATION_UP: {
        znx_radio_event_t ev;
        memset(&ev, 0, sizeof ev);
        ev.kind = ZNX_RADIO_EV_STATION_UP;
        ev.station = 1;
        decide(&ev);
        break;
    }
    case ZN_STATION_FAILED:
        station_failed(ZN_LINK_CAUSE_DRIVER);
        break;
    case ZN_STATION_NOT_FOUND:
        station_failed(ZN_LINK_CAUSE_NOT_FOUND);
        break;
    case ZN_STATION_REJECTED:
        station_failed(ZN_LINK_CAUSE_AUTH);
        break;
    default:
        break;
    }
}

// Starts a station join. An explicit target joins with its SSID, key and
// optional BSSID and channel. A target without an SSID is the unwind to the
// saved selection: it rejoins the saved network, copied for this call only.
static void run_start_station(const znr_target_t *t) {
    if (t == NULL || t->kind != ZNR_TARGET_STATION) {
        station_failed(ZN_LINK_CAUSE_DRIVER);
        return;
    }
    zn_station_config_t cfg;
    memset(&cfg, 0, sizeof cfg);
    zrb_saved_t saved;
    memset(&saved, 0, sizeof saved);
    int action = ZN_STATION_ACTION_JOIN;
    bool from_saved = !t->has_ssid;
    if (from_saved) {
        if (!zrb_saved_selection(&saved) || saved.ssid_len == 0 ||
            saved.ssid_len > ZN_STATION_SSID_MAX || saved.key_len > ZN_STATION_KEY_MAX) {
            wipe(&saved, sizeof saved);
            station_failed(ZN_LINK_CAUSE_NOT_FOUND);
            return;
        }
        cfg.ssid = saved.ssid;
        cfg.ssid_length = saved.ssid_len;
        cfg.key = saved.key_len != 0 ? saved.key : NULL;
        cfg.key_length = saved.key_len;
        action = ZN_STATION_ACTION_REJOIN;
    } else {
        cfg.ssid = t->ssid;
        cfg.ssid_length = t->ssid_len;
        cfg.key = t->has_key ? t->key : NULL;
        cfg.key_length = t->has_key ? t->key_len : 0;
        cfg.bssid = t->has_bssid ? t->bssid : NULL;
        cfg.channel = t->channel;
    }
    cfg.country = zrb_country();
    drain_refusal();
    int rc = zn_station_run(&B.station, action, &cfg);
    wipe(&saved, sizeof saved);
    if (rc != 0) {
        // The refusal is also pending for the next observation: take it now.
        drain_refusal();
        station_failed(ZN_LINK_CAUSE_DRIVER);
    }
}
#endif

// ---- access point start ----------------------------------------------------------

// CTF26: the CTF's screen sends the wearer to the USB log for a start that failed, so
// each way out of one names its part there, and nothing of the target. Only that image
// has ZNR_HOTSPOT_ONLY.
#if ZNR_HOTSPOT_ONLY
#define AP_FAILED_AT(...) CYW43_WARN("access point: the start failed at " __VA_ARGS__)
#else
#define AP_FAILED_AT(...) ((void)0)
#endif

// Starts the hotspot. Fails closed: a protected start needs its key, an open
// start must have none, and the adapter's recorded mode must match the
// request. zn_ap_start reads the driver's auth back before it activates; the
// board compares what the adapter recorded and reads nothing else.
static void run_start_ap(uint8_t protected_request, const znr_target_t *t) {
    bool want_protected = protected_request != 0;
    if (t == NULL || t->kind != ZNR_TARGET_HOTSPOT || want_protected != (t->has_key != 0)) {
        B.stats.ap_refused++;
        AP_FAILED_AT("the request\n");
        ap_failed(ZN_LINK_CAUSE_DRIVER, 0);
        return;
    }
    zn_ap_config_t cfg;
    memset(&cfg, 0, sizeof cfg);
    cfg.ssid = t->ssid;
    cfg.ssid_length = t->ssid_len;
    cfg.key = want_protected ? t->key : NULL;
    cfg.key_length = want_protected ? t->key_len : 0;
    cfg.channel = t->channel;
    cfg.country = zrb_country();
    int started = zn_ap_start(&B.ap, &cfg);
    if (started != ZN_AP_OK) {
        AP_FAILED_AT("%s (%d)\n", started == ZN_AP_ADDRESS ? "the interface" : "the driver", started);
        ap_failed(ZN_LINK_CAUSE_DRIVER, 0);
        return;
    }
    if (B.ap.protected_mode != want_protected) {
        // The adapter recorded another security mode: close it again.
        (void)zn_ap_stop(&B.ap);
        B.stats.ap_refused++;
        AP_FAILED_AT("the security mode\n");
        ap_failed(ZN_LINK_CAUSE_DRIVER, 0);
        return;
    }
    int dhcp = zrb_dhcp_start();
    if (dhcp != 0) {
        B.stats.dhcp_failed++;
        (void)zn_ap_stop(&B.ap);
        AP_FAILED_AT("the DHCP server (%d)\n", dhcp);
        ap_failed(ZN_LINK_CAUSE_DRIVER, dhcp);
        return;
    }
    B.dhcp_up = true;
    znx_radio_event_t ev;
    memset(&ev, 0, sizeof ev);
    ev.kind = ZNX_RADIO_EV_AP_UP;
    ev.ap = 1;
    ev.protected = want_protected ? 1 : 0;
    ev.dhcp_ap_only = 1;
    ev.dhcp_status = 0;
    decide(&ev);
}

// ---- the action table ------------------------------------------------------------

static void run_action(uint8_t kind, uint8_t protected_request, const znr_target_t *t) {
    znx_radio_event_t ev;
    memset(&ev, 0, sizeof ev);
    switch (kind) {
    case ZNX_RADIO_ACT_RESET_SCAN:
        zn_scansvc_reset(zrb_now_ms());
        ev.kind = ZNX_RADIO_EV_SCAN_IDLE;
        decide(&ev);
        break;
    case ZNX_RADIO_ACT_RETIRE: {
        uint32_t ended = 0;
        znx_xfer_interrupt(&ended);
        B.stats.retire_ended += ended;
        #if ZNR_HOTSPOT_ONLY
        // A station that left its network keeps its interface, and no access point
        // starts beside it. So the radio loses its power here too. A chip that
        // keeps it shows in CLEAR, which reports what is left.
        zrb_retire();
        (void)zrb_radio_off();
        #endif
        ev.kind = ZNX_RADIO_EV_RETIRED;
        decide(&ev);
        break;
    }
    #if !ZNR_HOTSPOT_ONLY
    case ZNX_RADIO_ACT_STOP_STATION:
        drain_refusal();
        (void)zn_station_run(&B.station, ZN_STATION_ACTION_LEAVE, NULL);
        ev.kind = ZNX_RADIO_EV_STOPPED;
        ev.flag = zn_station_observe(&B.station, NULL).reading == ZN_STATION_IDLE ? 1 : 0;
        decide(&ev);
        break;
    #else
    // CLEAR found something that is not the access point.
    case ZNX_RADIO_ACT_STOP_STATION:
        ev.kind = ZNX_RADIO_EV_STOPPED;
        ev.flag = zrb_radio_off() ? 1 : 0;
        decide(&ev);
        break;
    #endif
    case ZNX_RADIO_ACT_STOP_AP:
        if (B.dhcp_up) {
            zrb_dhcp_stop();
            B.dhcp_up = false;
        }
        // The stop result is the driver's presence after the stop, read under
        // the driver lock (ap_down: the interface bit or the netif survives).
        // zn_ap_observe is not used: it gates on the logical active flag, which
        // the stop clears first.
        int stop_rc = zn_ap_stop(&B.ap);
        #if ZNR_HOTSPOT_ONLY
        // The driver drops the radio's errors, so its word does not show that the
        // access point is down. A chip without power does.
        stop_rc = zrb_radio_off() ? ZN_AP_OK : ZN_AP_DRIVER;
        #endif
        ev.kind = ZNX_RADIO_EV_STOPPED;
        ev.flag = stop_rc == ZN_AP_OK ? 1 : 0;
        decide(&ev);
        break;
    case ZNX_RADIO_ACT_CLEAR: {
        #if ZNR_HOTSPOT_ONLY
        ev.kind = ZNX_RADIO_EV_CLEARED;
        ev.station = zrb_radio_off() ? 0 : 1;
        decide(&ev);
        break;
        #else
        zn_link_snapshot_t s;
        memset(&s, 0, sizeof s);
        zn_station_observation_t o = zn_station_observe(&B.station, &s);
        ev.kind = ZNX_RADIO_EV_CLEARED;
        ev.station = o.reading != ZN_STATION_IDLE ? 1 : 0;
        // A leftover access point is stopped once more (mode.rs Clear). The
        // stop's result is the presence after it, from the same locked read.
        ev.ap = zn_ap_stop(&B.ap) != ZN_AP_OK ? 1 : 0;
        // Leftovers: an address, route or DNS server the station still shows.
        ev.torn_address = (s.valid & ZN_LINK_HAS_ADDRESS) != 0 ? 1 : 0;
        ev.torn_route = (s.valid & ZN_LINK_HAS_GATEWAY) != 0 ? 1 : 0;
        ev.torn_dns = (s.valid & ZN_LINK_HAS_DNS) != 0 ? 1 : 0;
        decide(&ev);
        break;
        #endif
    }
    case ZNX_RADIO_ACT_START_STATION:
        #if ZNR_HOTSPOT_ONLY
        station_failed(ZN_LINK_CAUSE_DRIVER); // the rules have no reason to ask
        #else
        run_start_station(t);
        #endif
        break;
    case ZNX_RADIO_ACT_START_AP:
        run_start_ap(protected_request, t);
        break;
    default:
        // ACT_NONE and ACT_REBOOT never reach the board: the adapter refuses them.
        break;
    }
}

// ---- the table ------------------------------------------------------------------

static void p_lock(void *ctx) {
    (void)ctx;
    zrb_serial_lock();
}

static void p_unlock(void *ctx) {
    (void)ctx;
    zrb_serial_unlock();
}

static uint32_t p_caller(void *ctx) {
    (void)ctx;
    return zrb_core();
}

static uint32_t p_now(void *ctx) {
    (void)ctx;
    return zrb_now_ms();
}

static uint32_t p_probe(void *ctx) {
    (void)ctx;
    return zrb_busy_probe();
}

static uint32_t p_vm_epoch(void *ctx) {
    (void)ctx;
    return zrb_vm_epoch();
}

// A target is usable when the driver can carry it out. The rules check the
// state; this checks the bytes and the channel range.
static int p_check_target(void *ctx, const znr_target_t *t) {
    (void)ctx;
    #if ZNR_HOTSPOT_ONLY
    if (t->kind != ZNR_TARGET_OFF &&
        (t->kind != ZNR_TARGET_HOTSPOT || !t->has_key || t->channel % 4 != 1)) { // 1, 5, 9, 13
        return 0;
    }
    #endif
    switch (t->kind) {
    case ZNR_TARGET_OFF:
        return 1;
    case ZNR_TARGET_STATION:
        if (!t->has_ssid) {
            return 1; // the saved selection; zrb_saved_selection is checked at start
        }
        if (t->ssid_len == 0 || t->ssid_len > ZNR_SSID_MAX) {
            return 0;
        }
        if (t->has_key && (t->key_len < ZNR_KEY_MIN || t->key_len > ZNR_KEY_MAX)) {
            return 0;
        }
        return t->channel <= 13u;
    case ZNR_TARGET_HOTSPOT:
        if (t->ssid_len == 0 || t->ssid_len > ZNR_SSID_MAX) {
            return 0;
        }
        if (t->channel < ZN_AP_CHANNEL_MIN || t->channel > ZN_AP_CHANNEL_MAX) {
            return 0;
        }
        if (t->has_key && (t->key_len < ZN_AP_KEY_MIN || t->key_len > ZN_AP_KEY_MAX)) {
            return 0;
        }
        return 1;
    default:
        return 0;
    }
}

// Nothing is held here: the start action claims what it uses (the DHCP pool and
// the driver are static), so the reservation always succeeds for a target that
// passed check_target.
static int p_reserve(void *ctx, const znr_target_t *t) {
    (void)ctx;
    (void)t;
    return 1;
}

static void p_run(void *ctx, uint8_t kind, uint32_t epoch, uint8_t protected_request,
    const znr_target_t *t) {
    (void)ctx;
    (void)epoch; // the adapter stamps the start events with its epoch
    begin(kind);
    if (!hardware_here()) {
        return; // no answer: the adapter's deadline replaces the action
    }
    run_action(kind, protected_request, t);
}

static int p_poll(void *ctx, uint8_t kind, znx_radio_event_t *ev) {
    (void)ctx;
    B.stats.polls++;
    if (kind != B.kind || B.answered) {
        B.stats.stale_polls++;
        return 0;
    }
    if (!B.decided) {
        if (!hardware_here()) {
            return 0;
        }
        #if !ZNR_HOTSPOT_ONLY
        if (kind == ZNX_RADIO_ACT_START_STATION) {
            station_decide();
        }
        #endif
        if (!B.decided) {
            return 0;
        }
    }
    B.answered = true;
    B.stats.answers++;
    *ev = B.ev;
    return 1;
}

static void p_fill(void *ctx, zn_link_snapshot_t *snapshot) {
    (void)ctx;
    if (!hardware_here()) {
        return;
    }
    #if !ZNR_HOTSPOT_ONLY
    // Publishing reads the link without consuming it: a refusal, the renumber
    // signal or the NO_ADDRESS step of a changed address must reach the next
    // observation (zn_station_snapshot).
    zn_station_snapshot(&B.station, snapshot);
    #endif
    if (zn_ap_observe(&B.ap, NULL)) {
        (void)zn_ap_observe(&B.ap, snapshot);
        if (B.dhcp_up) {
            snapshot->dhcp = ZN_LINK_DHCP_SERVER;
        }
    }
}

static void p_publish(void *ctx, const zn_link_snapshot_t *snapshot, zn_status_t error) {
    (void)ctx;
    #if ZNR_HOTSPOT_ONLY
    zrb_publish(snapshot, error);
    #else
    znr_publish_link(snapshot, error);
    #endif
}

static void p_reboot(void *ctx) {
    (void)ctx;
    znr_port_reboot();
}

// Power saving applies at once. The country code is not changed here yet: the
// CYW43 country change belongs to the runtime binding, so it is refused.
static int p_configure(void *ctx, const znr_config_t *config) {
    (void)ctx;
    #if ZNR_HOTSPOT_ONLY
    (void)config;
    return ZNR_E_NOTSUP; // power saving is the station's, in Settings
    #else
    if (!hardware_here()) {
        return ZNR_E_BUSY;
    }
    if ((config->fields & ZNR_CONFIG_COUNTRY) != 0) {
        return ZNR_E_NOTSUP;
    }
    if ((config->fields & ZNR_CONFIG_POWER) != 0) {
        if (config->power == ZNR_POWER_BALANCED) {
            return ZNR_E_NOTSUP;
        }
        if (zn_station_set_power_save(&B.station, config->power == ZNR_POWER_SAVE) != 0) {
            return ZNR_E_NOTSUP;
        }
    }
    return ZNR_OK;
    #endif
}

static int p_clients(void *ctx, uint8_t macs[][6], uint32_t cap) {
    (void)ctx;
    if (!hardware_here()) {
        return 0;
    }
    int n = zn_ap_stations(&B.ap, (uint8_t *)macs, (int)cap);
    return n < 0 ? 0 : n;
}

static void p_capabilities(void *ctx, znr_caps_t *out) {
    (void)ctx;
    memset(out, 0, sizeof *out);
    #if ZNR_HOTSPOT_ONLY
    out->flags = ZNR_CAP_HOTSPOT_PROTECTED | ZNR_CAP_CLIENT_LIST;
    #else
    out->flags = ZNR_CAP_STATION | ZNR_CAP_HOTSPOT_OPEN | ZNR_CAP_HOTSPOT_PROTECTED |
        ZNR_CAP_CLIENT_LIST;
    #endif
    int max = zn_ap_max_stations(&B.ap);
    out->max_clients = max > 0 && max < 255 ? (uint8_t)max : 0;
    out->channel_min = ZN_AP_CHANNEL_MIN;
    out->channel_max = ZN_AP_CHANNEL_MAX;
    // Power off and power saving only; balanced is refused in configure.
    #if !ZNR_HOTSPOT_ONLY
    out->power_modes = (uint8_t)((1u << ZNR_POWER_OFF) | (1u << ZNR_POWER_SAVE));
    #endif
}

// ---- public ---------------------------------------------------------------------

int znr_radio_board_start(void) {
    if (!zrb_ready()) {
        return ZNR_E_INVAL;
    }
    if (B.init) {
        return ZNR_E_INVAL;
    }
    #if !ZNR_HOTSPOT_ONLY
    zn_station_init(&B.station, zrb_cyw43());
    #endif
    zn_ap_init(&B.ap, zrb_cyw43());
    znr_radio_ports_t p;
    memset(&p, 0, sizeof p);
    p.ctx = NULL;
    p.lock = p_lock;
    p.unlock = p_unlock;
    p.caller = p_caller;
    p.now = p_now;
    p.probe = p_probe;
    p.vm_epoch = p_vm_epoch;
    p.check_target = p_check_target;
    p.reserve = p_reserve;
    p.run = p_run;
    p.poll = p_poll;
    p.fill = p_fill;
    p.publish = p_publish;
    p.reboot = p_reboot;
    p.configure = p_configure;
    p.clients = p_clients;
    p.capabilities = p_capabilities;
    int rc = znr_radio_service_init(&p);
    if (rc == ZNR_OK) {
        B.init = true;
    }
    return rc;
}

znr_board_stats_t znr_radio_board_stats(void) {
    return B.stats;
}

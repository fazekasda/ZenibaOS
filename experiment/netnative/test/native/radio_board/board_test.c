// SPDX-License-Identifier: Apache-2.0
//
// N87 host test: the production board ports (firmware/runtime/znet_radio_board.c)
// under the production adapter (znet_radio_service.c) and the production radio
// rules. The driver seams are fakes that model the link: join progress and
// refusal, access point security mode, DHCP and stop results, the transfer
// retirement and the publish log. Each scenario runs in its own process.
//
// usage: board_test <scenario>

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "net_abi.h"
#include "../net/ap.h"
#include "../net/radio_rules.h"
#include "../net/scan_service.h"
#include "../net/station.h"
#include "znet_radio.h"
#include "znet_radio_board.h"
#include "znet_radio_service.h"

// ---- fake driver and seams --------------------------------------------------------

#define PUB_MAX 64

static struct {
    // station
    int reading;           // ZN_STATION_*
    bool refused;          // a refusal waiting for the next observation
    bool refuse_join;      // the next join is refused by the driver
    int join_polls;        // observations before a join finishes
    int final_reading;     // the reading a finished join settles on
    bool leftover_address; // the station shows an address after a stop
    bool renumber_pending; // an address changed: the next observation reads NO_ADDRESS once
    int station_runs, join_calls, last_action;
    char joined_ssid[40], joined_key[80];
    bool power_on, power_fail;
    bool ready;            // zrb_ready: the runtime is initialised
    int station_inits, ap_inits; // calls to the adapter inits, for the start refusal
    // access point
    int ap_starts, open_starts, ap_stops, dhcp_starts, dhcp_stops;
    bool ap_driver_fail, ap_lie_open, ap_stop_sticks;
    bool ap_hw;            // the driver's interface bit: separate from the logical active flag
    int dhcp_status;
    int clients;
    // seams
    uint32_t core, now, probe;
    bool has_saved;
    int scan_resets, retires, reboots;
    // publish log
    int publishes;
    struct { uint8_t mode, phase; zn_status_t err; } pub[PUB_MAX];
    zn_link_snapshot_t last;
} F;

static void check(bool ok, const char *what) {
    if (!ok) {
        fprintf(stderr, "FAIL %s\n", what);
        exit(1);
    }
}

// Station adapter (firmware/net/station.h).
void zn_station_init(zn_station_t *st, cyw43_t *cyw) {
    (void)cyw;
    F.station_inits++;
    memset(st, 0, sizeof *st);
}

int zn_station_run(zn_station_t *st, int action, const zn_station_config_t *cfg) {
    (void)st;
    F.station_runs++;
    F.last_action = action;
    if (action == ZN_STATION_ACTION_LEAVE || action == ZN_STATION_ACTION_NONE) {
        F.reading = ZN_STATION_IDLE;
        F.join_polls = 0;
        return 0;
    }
    F.join_calls++;
    snprintf(F.joined_ssid, sizeof F.joined_ssid, "%.*s", (int)cfg->ssid_length,
        (const char *)cfg->ssid);
    snprintf(F.joined_key, sizeof F.joined_key, "%.*s", (int)cfg->key_length,
        cfg->key != NULL ? (const char *)cfg->key : "");
    if (action == ZN_STATION_ACTION_REJOIN) {
        F.reading = ZN_STATION_IDLE; // REJOIN leaves first, as station.c does
    }
    if (F.refuse_join) {
        F.refuse_join = false;
        F.refused = true;
        return -1;
    }
    F.reading = ZN_STATION_JOINING;
    return 0;
}

zn_station_observation_t zn_station_observe(zn_station_t *st, zn_link_snapshot_t *snap) {
    (void)st;
    zn_station_observation_t o;
    o.refused = F.refused;
    F.refused = false;
    if (F.reading == ZN_STATION_JOINING && F.join_polls > 0) {
        if (--F.join_polls == 0) {
            F.reading = F.final_reading;
        }
    }
    o.reading = (int8_t)F.reading;
    if (F.renumber_pending && F.reading == ZN_STATION_UP) {
        // station.c: a renumbering is one observation that is not up.
        o.reading = ZN_STATION_NO_ADDRESS;
        F.renumber_pending = false;
    }
    if (snap != NULL) {
        if (F.reading == ZN_STATION_UP || F.leftover_address) {
            snap->valid |= ZN_LINK_HAS_ADDRESS;
        }
        if (F.reading == ZN_STATION_UP) {
            snap->address[0] = 192;
            snap->address[1] = 168;
            snap->address[2] = 1;
            snap->address[3] = 20;
        }
    }
    return o;
}

// Publishing reads the snapshot fields and consumes nothing: the renumber signal
// and the refusal stay for the next observation (station.c zn_station_snapshot).
void zn_station_snapshot(zn_station_t *st, zn_link_snapshot_t *snap) {
    (void)st;
    bool up = F.reading == ZN_STATION_UP && !F.renumber_pending;
    if (up || F.leftover_address) {
        snap->valid |= ZN_LINK_HAS_ADDRESS;
    }
    if (up) {
        snap->address[0] = 192;
        snap->address[1] = 168;
        snap->address[2] = 1;
        snap->address[3] = 20;
    }
}

int zn_station_set_power_save(zn_station_t *st, bool on) {
    (void)st;
    F.power_on = on;
    return F.power_fail ? -1 : 0;
}

// Access point adapter (firmware/net/ap.h).
void zn_ap_init(zn_ap_t *ap, cyw43_t *cyw) {
    (void)cyw;
    F.ap_inits++;
    memset(ap, 0, sizeof *ap);
}

int zn_ap_start(zn_ap_t *ap, const zn_ap_config_t *cfg) {
    F.ap_starts++;
    if (cfg->key == NULL) {
        F.open_starts++;
    }
    if (F.ap_driver_fail) {
        return ZN_AP_DRIVER;
    }
    ap->active = true;
    F.ap_hw = true;
    ap->protected_mode = cfg->key != NULL && !F.ap_lie_open;
    ap->channel = (uint8_t)cfg->channel;
    return ZN_AP_OK;
}

// As ap.c: the logical state clears first, then the driver is asked to take the
// hardware down. A sticky hardware bit survives, reported only by the result.
int zn_ap_stop(zn_ap_t *ap) {
    F.ap_stops++;
    ap->active = false;
    ap->protected_mode = false;
    if (F.ap_stop_sticks) {
        return ZN_AP_DRIVER;
    }
    F.ap_hw = false;
    return ZN_AP_OK;
}

bool zn_ap_observe(zn_ap_t *ap, zn_link_snapshot_t *snap) {
    if (ap->active && snap != NULL) {
        snap->valid |= ZN_LINK_HAS_ADDRESS;
    }
    return ap->active && F.ap_hw;
}

int zn_ap_stations(zn_ap_t *ap, uint8_t *macs, int capacity) {
    if (!ap->active) {
        return ZN_AP_INACTIVE;
    }
    int n = F.clients < capacity ? F.clients : capacity;
    for (int i = 0; i < n; ++i) {
        memset(macs + 6 * i, 0x10 + i, 6);
    }
    return n;
}

int zn_ap_max_stations(const zn_ap_t *ap) {
    (void)ap;
    return 4;
}

// DHCP server of the access point (N50 patch), behind the board seam.
int zrb_dhcp_start(void) {
    F.dhcp_starts++;
    return F.dhcp_status;
}

void zrb_dhcp_stop(void) {
    F.dhcp_stops++;
}

// Scan service and the transfer retirement (N42).
void zn_scansvc_reset(uint32_t now_ms) {
    (void)now_ms;
    F.scan_resets++;
}

void znx_xfer_interrupt(uint32_t *ended) {
    F.retires++;
    *ended = 2;
}

// Runtime seams.
void zrb_serial_lock(void) {}
void zrb_serial_unlock(void) {}
bool zrb_ready(void) {
    return F.ready;
}
uint32_t zrb_core(void) {
    return F.core;
}
uint32_t zrb_now_ms(void) {
    return F.now;
}
uint32_t zrb_vm_epoch(void) {
    return 1;
}
cyw43_t *zrb_cyw43(void) {
    return NULL;
}
uint32_t zrb_country(void) {
    return 0x5553u; // "US"
}
uint32_t zrb_busy_probe(void) {
    return F.probe;
}
bool zrb_saved_selection(zrb_saved_t *out) {
    if (!F.has_saved) {
        return false;
    }
    memcpy(out->ssid, "homenet", 7);
    out->ssid_len = 7;
    memcpy(out->key, "homepass99", 10);
    out->key_len = 10;
    return true;
}

// The publish log and the reboot.
void znr_publish_link(const zn_link_snapshot_t *snapshot, zn_status_t error) {
    F.last = *snapshot;
    if (F.publishes < PUB_MAX) {
        F.pub[F.publishes].mode = snapshot->mode;
        F.pub[F.publishes].phase = snapshot->phase;
        F.pub[F.publishes].err = error;
    }
    F.publishes++;
}

void znr_port_reboot(void) {
    F.reboots++;
}

// ---- driving the service -------------------------------------------------------------

static const znr_service_t *svc;
static znr_grant_t grant;

static void setup(void) {
    memset(&F, 0, sizeof F);
    F.ready = true;
    F.now = 1000;
    F.probe = ZNX_RADIO_PROBE_SAVED;
    F.has_saved = true;
    F.final_reading = ZN_STATION_UP;
    F.join_polls = 2; // a join finishes after two observations unless a scenario says otherwise
    check(znr_radio_board_start() == ZNR_OK, "board starts");
    svc = znr_radio_service_table();
    check(svc != NULL, "service table");
    int fresh = 0;
    check(svc->claim(NULL, 0, 1, 0, &grant, &fresh) == ZNR_OK, "claim");
}

static void steps(int n) {
    for (int i = 0; i < n; ++i) {
        F.now += 500;
        znr_radio_service_step();
    }
}

static int switch_to(const znr_target_t *t) {
    int rc = svc->switch_to(NULL, &grant, t);
    steps(60);
    return rc;
}

static void hotspot(znr_target_t *t, const char *ssid, const char *key) {
    memset(t, 0, sizeof *t);
    t->kind = ZNR_TARGET_HOTSPOT;
    t->ssid_len = (uint8_t)strlen(ssid);
    memcpy(t->ssid, ssid, t->ssid_len);
    t->channel = 6;
    if (key != NULL) {
        t->has_key = 1;
        t->key_len = (uint8_t)strlen(key);
        memcpy(t->key, key, t->key_len);
    }
}

static void station(znr_target_t *t, const char *ssid, const char *key) {
    memset(t, 0, sizeof *t);
    t->kind = ZNR_TARGET_STATION;
    t->has_ssid = 1;
    t->ssid_len = (uint8_t)strlen(ssid);
    memcpy(t->ssid, ssid, t->ssid_len);
    if (key != NULL) {
        t->has_key = 1;
        t->key_len = (uint8_t)strlen(key);
        memcpy(t->key, key, t->key_len);
    }
}

static void off_target(znr_target_t *t) {
    memset(t, 0, sizeof *t);
    t->kind = ZNR_TARGET_OFF;
}

static zn_link_snapshot_t last_published(void) {
    return F.last;
}

// ---- scenarios -----------------------------------------------------------------------

static void open_hotspot(void) {
    setup();
    znr_target_t t;
    hotspot(&t, "badge", NULL);
    check(switch_to(&t) == ZNR_OK, "open hotspot accepted");
    check(F.ap_starts == 1 && F.open_starts == 1, "one open start");
    check(F.dhcp_starts == 1, "DHCP started once");
    zn_link_snapshot_t s = last_published();
    check(s.mode == ZN_LINK_MODE_HOTSPOT && s.phase == ZN_LINK_PHASE_UP, "hotspot up published");
    F.clients = 2;
    uint8_t macs[8][6];
    check(svc->clients(NULL, &grant, macs, 8) == 2, "two clients listed");
    puts("ok open_hotspot");
}

static void protected_hotspot(void) {
    setup();
    znr_target_t t;
    hotspot(&t, "badge", "hotkey1234");
    check(switch_to(&t) == ZNR_OK, "protected hotspot accepted");
    check(F.ap_starts == 1 && F.open_starts == 0, "protected start carries its key");
    zn_link_snapshot_t s = last_published();
    check(s.mode == ZN_LINK_MODE_HOTSPOT && s.phase == ZN_LINK_PHASE_UP, "protected hotspot up");
    puts("ok protected_hotspot");
}

static void protected_fail_closed(void) {
    setup();
    F.ap_driver_fail = true;
    znr_target_t t;
    hotspot(&t, "badge", "hotkey1234");
    check(switch_to(&t) == ZNR_OK, "protected switch accepted before the start");
    check(F.open_starts == 0, "no open access point was started");
    zn_link_snapshot_t s = last_published();
    check(s.mode != ZN_LINK_MODE_HOTSPOT || s.phase != ZN_LINK_PHASE_UP, "no hotspot up");
    check(F.pub[F.publishes - 1].err == ZN_STATUS_IO, "failed switch publishes IO");
    puts("ok protected_fail_closed");
}

static void protected_mode_mismatch(void) {
    setup();
    F.ap_lie_open = true; // the driver brings up an open network for a keyed start
    znr_target_t t;
    hotspot(&t, "badge", "hotkey1234");
    (void)switch_to(&t);
    check(F.ap_stops >= 1, "mismatched access point was stopped");
    check(F.dhcp_starts == 0, "no DHCP server on a mismatched access point");
    zn_link_snapshot_t s = last_published();
    check(!(s.mode == ZN_LINK_MODE_HOTSPOT && s.phase == ZN_LINK_PHASE_UP), "no hotspot up");
    check(znr_radio_board_stats().ap_refused == 1, "refusal counted");
    puts("ok protected_mode_mismatch");
}

static void dhcp_failure_closed(void) {
    setup();
    F.dhcp_status = -7;
    znr_target_t t;
    hotspot(&t, "badge", NULL);
    (void)switch_to(&t);
    check(F.ap_stops >= 1, "access point stopped after DHCP failure");
    zn_link_snapshot_t s = last_published();
    check(!(s.mode == ZN_LINK_MODE_HOTSPOT && s.phase == ZN_LINK_PHASE_UP), "no hotspot up");
    check(znr_radio_board_stats().dhcp_failed == 1, "DHCP failure counted");
    puts("ok dhcp_failure_closed");
}

static void station_join_async(void) {
    setup();
    F.join_polls = 3;
    znr_target_t t;
    station(&t, "homenet", "homepass99");
    check(switch_to(&t) == ZNR_OK, "station switch accepted");
    check(F.join_calls == 1 && F.last_action == ZN_STATION_ACTION_JOIN, "explicit join");
    check(strcmp(F.joined_ssid, "homenet") == 0, "joined the requested SSID");
    check(strcmp(F.joined_key, "homepass99") == 0, "joined with the requested key");
    zn_link_snapshot_t s = last_published();
    check(s.mode == ZN_LINK_MODE_STATION && s.phase == ZN_LINK_PHASE_UP, "station up published");
    puts("ok station_join_async");
}

static void station_not_found(void) {
    setup();
    F.final_reading = ZN_STATION_NOT_FOUND;
    F.join_polls = 2;
    znr_target_t t;
    station(&t, "nowhere", NULL);
    (void)switch_to(&t);
    zn_link_snapshot_t s = last_published();
    check(s.mode == ZN_LINK_MODE_OFF && s.phase == ZN_LINK_PHASE_DOWN, "failed setup rolled back");
    check(s.cause == ZN_LINK_CAUSE_NOT_FOUND, "not-found cause kept");
    check(F.pub[F.publishes - 1].err == ZN_STATUS_IO, "failed switch publishes IO");
    puts("ok station_not_found");
}

static void saved_selection_restore(void) {
    setup();
    znr_target_t t;
    memset(&t, 0, sizeof t);
    t.kind = ZNR_TARGET_STATION; // no SSID: the unwind to the saved selection
    check(switch_to(&t) == ZNR_OK, "saved selection switch accepted");
    check(F.last_action == ZN_STATION_ACTION_REJOIN, "saved selection rejoins");
    check(strcmp(F.joined_ssid, "homenet") == 0, "saved SSID used");
    check(strcmp(F.joined_key, "homepass99") == 0, "saved key used for this start");
    zn_link_snapshot_t s = last_published();
    check(s.mode == ZN_LINK_MODE_STATION && s.phase == ZN_LINK_PHASE_UP, "saved network up");
    puts("ok saved_selection_restore");
}

static void saved_selection_missing(void) {
    setup();
    F.has_saved = false;
    znr_target_t t;
    memset(&t, 0, sizeof t);
    t.kind = ZNR_TARGET_STATION;
    (void)switch_to(&t);
    check(F.join_calls == 0, "no join without a saved selection");
    zn_link_snapshot_t s = last_published();
    check(s.mode == ZN_LINK_MODE_OFF && s.cause == ZN_LINK_CAUSE_NOT_FOUND,
        "missing saved selection rolled back as not found");
    puts("ok saved_selection_missing");
}

static void refused_join_drained(void) {
    setup();
    F.refuse_join = true;
    znr_target_t t;
    station(&t, "homenet", "homepass99");
    (void)switch_to(&t);
    zn_link_snapshot_t s = last_published();
    check(s.mode == ZN_LINK_MODE_OFF && s.phase == ZN_LINK_PHASE_DOWN, "refused join rolled back");
    F.join_polls = 1;
    station(&t, "homenet", "homepass99");
    check(switch_to(&t) == ZNR_OK, "second switch accepted");
    s = last_published();
    check(s.mode == ZN_LINK_MODE_STATION && s.phase == ZN_LINK_PHASE_UP,
        "the refusal did not fail the next join");
    check(znr_radio_board_stats().refusals_drained >= 1, "refusal drained");
    puts("ok refused_join_drained");
}

static void late_join_answer_discarded(void) {
    setup();
    F.join_polls = 100000; // the join never finishes on its own
    znr_target_t t;
    station(&t, "homenet", "homepass99");
    check(svc->switch_to(NULL, &grant, &t) == ZNR_OK, "station switch accepted");
    steps(4);
    int publishes_before = F.publishes;
    svc->force_stop(NULL, ZN_LINK_CAUSE_REQUESTED);
    steps(20);
    // The driver now shows the old join as up: a late answer of the replaced join.
    F.reading = ZN_STATION_UP;
    F.join_polls = 0;
    steps(20);
    zn_link_snapshot_t s = last_published();
    check(s.mode == ZN_LINK_MODE_OFF && s.phase == ZN_LINK_PHASE_DOWN, "stopped offline");
    for (int i = publishes_before; i < F.publishes && i < PUB_MAX; ++i) {
        check(!(F.pub[i].mode == ZN_LINK_MODE_STATION && F.pub[i].phase == ZN_LINK_PHASE_UP),
            "no station up after the stop");
    }
    puts("ok late_join_answer_discarded");
}

static void stop_ap_sticky_reboots(void) {
    setup();
    znr_target_t t;
    hotspot(&t, "badge", NULL);
    (void)switch_to(&t);
    F.ap_stop_sticks = true;
    off_target(&t);
    (void)switch_to(&t);
    check(F.reboots >= 1, "a sticky access point reboots the radio");
    check(F.ap_hw, "hardware still up after a sticky stop");
    puts("ok stop_ap_sticky_reboots");
}

static void stop_ap_clean_no_reboot(void) {
    setup();
    znr_target_t t;
    hotspot(&t, "badge", NULL);
    (void)switch_to(&t);
    check(F.ap_hw, "access point hardware up before the stop");
    off_target(&t);
    (void)switch_to(&t);
    check(!F.ap_hw, "hardware down after a clean stop");
    check(F.reboots == 0, "a clean stop does not reboot");
    zn_link_snapshot_t s = last_published();
    check(s.mode == ZN_LINK_MODE_OFF && s.phase == ZN_LINK_PHASE_DOWN, "radio off after a clean stop");
    puts("ok stop_ap_clean_no_reboot");
}

static void wrong_core_no_hardware(void) {
    setup();
    F.core = 1;
    znr_target_t t;
    hotspot(&t, "badge", NULL);
    (void)svc->switch_to(NULL, &grant, &t);
    steps(10);
    check(F.ap_starts == 0 && F.station_runs == 0, "no hardware action off core 0");
    check(znr_radio_board_stats().wrong_core > 0, "off-core action counted");
    puts("ok wrong_core_no_hardware");
}

static void configure_caps_clients(void) {
    setup();
    znr_config_t c;
    memset(&c, 0, sizeof c);
    c.fields = ZNR_CONFIG_POWER;
    c.power = ZNR_POWER_SAVE;
    check(svc->configure(NULL, &grant, &c) == ZNR_OK, "power save applies");
    check(F.power_on, "power save reached the driver");
    memset(&c, 0, sizeof c);
    c.fields = ZNR_CONFIG_COUNTRY;
    c.country[0] = 'D';
    c.country[1] = 'E';
    check(svc->configure(NULL, &grant, &c) == ZNR_E_BUSY, "disruptive change without takeover refused by the rules");
    check(svc->release(NULL, &grant) == ZNR_OK, "release");
    steps(60);
    int fresh = 0;
    check(svc->claim(NULL, 0, 1, 1, &grant, &fresh) == ZNR_OK, "takeover claim");
    check(svc->configure(NULL, &grant, &c) == ZNR_E_NOTSUP, "country change is not wired yet");
    znr_caps_t caps;
    svc->capabilities(NULL, &caps);
    check(caps.flags == (ZNR_CAP_STATION | ZNR_CAP_HOTSPOT_OPEN | ZNR_CAP_HOTSPOT_PROTECTED |
        ZNR_CAP_CLIENT_LIST), "capability flags");
    check(caps.max_clients == 4 && caps.power_modes == 5, "limits and power modes");
    puts("ok configure_caps_clients");
}

// N88: a publish reads the link without consuming it. The renumber signal waits
// for the next observation, which reads NO_ADDRESS once.
static void publish_keeps_renumber_signal(void) {
    setup();
    F.reading = ZN_STATION_UP;
    F.renumber_pending = true;
    steps(1); // the board publishes: the fill reads the snapshot
    check(F.renumber_pending, "a publish left the renumber signal for the next observation");
    zn_station_observation_t o = zn_station_observe(NULL, NULL);
    check(o.reading == ZN_STATION_NO_ADDRESS, "the next observation reads NO_ADDRESS once");
    check(!F.renumber_pending, "the observation consumed the signal");
    puts("ok publish_keeps_renumber_signal");
}

static void board_start_refused_before_init(void) {
    memset(&F, 0, sizeof F);
    F.now = 1000;
    F.ready = false; // the runtime is not initialised
    check(znr_radio_board_start() == ZNR_E_INVAL, "start refused before init");
    check(F.station_inits == 0 && F.ap_inits == 0, "no station or AP adapter is initialised");
    check(znr_radio_service_table() == NULL, "no service table is registered");
    F.ready = true;
    check(znr_radio_board_start() == ZNR_OK, "start succeeds once the runtime is ready");
    check(F.station_inits == 1 && F.ap_inits == 1, "the adapters initialise once, on the ready start");
    check(znr_radio_service_table() != NULL, "the service table is registered after the ready start");
    puts("ok board_start_refused_before_init");
}

static const struct {
    const char *name;
    void (*fn)(void);
} scenarios[] = {
    {"board_start_refused_before_init", board_start_refused_before_init},
    {"open_hotspot", open_hotspot},
    {"protected_hotspot", protected_hotspot},
    {"protected_fail_closed", protected_fail_closed},
    {"protected_mode_mismatch", protected_mode_mismatch},
    {"dhcp_failure_closed", dhcp_failure_closed},
    {"station_join_async", station_join_async},
    {"station_not_found", station_not_found},
    {"saved_selection_restore", saved_selection_restore},
    {"saved_selection_missing", saved_selection_missing},
    {"refused_join_drained", refused_join_drained},
    {"late_join_answer_discarded", late_join_answer_discarded},
    {"stop_ap_sticky_reboots", stop_ap_sticky_reboots},
    {"stop_ap_clean_no_reboot", stop_ap_clean_no_reboot},
    {"wrong_core_no_hardware", wrong_core_no_hardware},
    {"configure_caps_clients", configure_caps_clients},
    {"publish_keeps_renumber_signal", publish_keeps_renumber_signal},
};

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: board_test <scenario>\n");
        return 2;
    }
    for (size_t i = 0; i < sizeof scenarios / sizeof scenarios[0]; ++i) {
        if (strcmp(argv[1], scenarios[i].name) == 0) {
            scenarios[i].fn();
            return 0;
        }
    }
    fprintf(stderr, "unknown scenario %s\n", argv[1]);
    return 2;
}

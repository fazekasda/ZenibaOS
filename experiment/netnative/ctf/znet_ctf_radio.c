// SPDX-License-Identifier: Apache-2.0
//
// The radio of the CTF image. See znet_ctf_radio.h.

#include <string.h>

#include "py/objstr.h"
#include "py/runtime.h"

#include "cyw43.h"
#include "hardware/sync.h"

#include "modznet.h"
#include "zeniba_loader.h"
#include "zeniba_supervisor.h"
#include "znet_ctf_guard.h"
#include "znet_ctf_radio.h"
#include "znet_radio.h"
#include "znet_radio_board.h"
#include "znet_radio_lifecycle.h"
#include "znet_radio_service.h"

#if !ZNR_HOTSPOT_ONLY || !ZNR_RADIO_LIFECYCLE
#error "the CTF radio needs ZNR_HOTSPOT_ONLY=1 and ZNR_RADIO_LIFECYCLE=1 for the whole image"
#endif

#define WORKER_SLOT 1u

static struct {
    znrc_port_t port;
    bool booted;  // the board start was tried in this power cycle
    bool engaged;
    uint32_t since, limit; // of the check or the log that runs, and its time
    bool mute, late;       // it sends no more: a command got no answer, or no time
    uint32_t epoch, sequence; // published last while engaged
    zn_link_snapshot_t snapshot; // of zrb_publish(), kept off the stack
    znrc_stats_t stats;
} G;

static uint32_t next(uint32_t n) {
    return n == UINT32_MAX ? 1u : n + 1u;
}

// ---- the owner ----------------------------------------------------------------

bool znr_port_may_claim(uint8_t slot) {
    static const char folder[] = "/system/apps/ctf";
    mp_obj_t root = slot == WORKER_SLOT ? zl_root(slot) : mp_const_none;
    if (!mp_obj_is_str(root)) {
        return false;
    }
    size_t len;
    const char *path = mp_obj_str_get_data(root, &len);
    return len == sizeof folder - 1 && memcmp(path, folder, len) == 0;
}

static bool runs(const znr_grant_t *holder) {
    return zeniba_sv_occupant(holder->slot) == holder->generation &&
        zeniba_sv_phase(holder->slot) != ZENIBA_PHASE_STOPPING;
}

// ---- with the network service ---------------------------------------------------

void znr_port_reboot(void) {
    static const char msg[] = "ZenibaOS: the radio was not shown to be off; rebooting\r\n";
    // Nothing of the driver runs from here on, so the pin stays low.
    (void)save_and_disable_interrupts();
    cyw43_hal_pin_low(CYW43_PIN_WL_REG_ON);
    zeniba_reboot(msg, sizeof msg - 1);
}

// The board start touches no hardware, so a failure is a defect of the build and
// happens every time. The claim then answers ENODEV and the station works as
// before. A half-started runtime cannot show a quiet radio, so the next stop of
// the service (Sleep, USB disk mode, soft reset) reboots with the radio off.
void znrc_start(const znrc_port_t *port) {
    G.port = *port;
    if (!G.booted) {
        G.booted = true;
        if (znr_lifecycle_boot() != ZNR_OK) {
            G.stats.failed_starts++;
        }
    } else if (!znr_lifecycle_resume()) {
        znr_port_reboot();
    }
}

void znrc_stop(void) {
    znr_lifecycle_owner_t owner = {0, 0};
    znr_grant_t holder;
    size_t owners = znr_holder(&holder) != 0 ? 1 : 0;
    if (owners != 0) {
        owner.slot = holder.slot;
        owner.generation = holder.generation;
    }
    bool quiet = znr_lifecycle_quiesce(&owner, owners, ZN_LINK_CAUSE_SHUTDOWN);
    if (!quiet || G.engaged || G.stats.failed_starts != 0) {
        znr_port_reboot();
    }
}

void znrc_step(void) {
    znr_grant_t holder;
    const znr_service_t *radio = znr_radio_service_table();
    if (!znr_lifecycle_bound() || radio == NULL) {
        return;
    }
    // At both ends: a call of the worker that waits for the radio is time of its own.
    znrc_guard_renew();
    if (radio->holder(NULL, &holder) != 0 && !runs(&holder)) {
        G.stats.orphans++;
        radio->owner_stopped(NULL, holder.slot, holder.generation);
    }
    znr_lifecycle_poll();
    znr_radio_service_step();
    if (G.engaged) {
        zrb_dhcp_reuse();
    }
    znrc_guard_renew();
}

bool znrc_engaged(void) {
    return G.engaged;
}

znrc_stats_t znrc_stats(void) {
    return G.stats;
}

// ---- the seams of the board ports ------------------------------------------------

void zrb_retire(void) {
    if (!G.engaged) {
        G.port.station_off();
        G.port.published(&G.epoch, &G.sequence);
        G.engaged = true;
        G.stats.engagements++;
    }
    G.epoch = next(G.epoch);
    G.port.interface(G.epoch, 0);
}

void zrb_publish(const zn_link_snapshot_t *snapshot, zn_status_t error) {
    if (!G.engaged) {
        // The link is the station's. A switch that ended before it began has only
        // its error to tell.
        if (error != ZN_STATUS_OK && znb_last(&G.snapshot)) {
            znr_publish_link(&G.snapshot, error);
        }
        return;
    }
    G.snapshot = *snapshot;
    G.sequence = next(G.sequence);
    G.snapshot.interface_epoch = G.epoch;
    G.snapshot.sequence = G.sequence;
    znr_publish_link(&G.snapshot, error);
    if (snapshot->mode == ZN_LINK_MODE_HOTSPOT && snapshot->phase == ZN_LINK_PHASE_UP) {
        uint32_t address = 0;
        if ((snapshot->valid & ZN_LINK_HAS_ADDRESS) != 0) {
            memcpy(&address, snapshot->address, 4);
        }
        G.port.interface(G.epoch, address);
    } else if (snapshot->mode == ZN_LINK_MODE_OFF && snapshot->phase == ZN_LINK_PHASE_DOWN) {
        G.engaged = false;
        G.port.station_resume(G.epoch, G.sequence);
    }
}

void zrb_guard_end(void) {
    znrc_guard_end();
}

// ---- the check before the access point is on the air ----------------------------

// The values of the pinned driver (cyw43_ll.c) for WPA2 with AES.
#define WSEC_AES 0x04u
#define WPA2_AUTH_PSK 0x80u

// The radio profile (CTF13, docs/ctf-radio.md#radio-profile). Rates count in
// 500 kbit/s and power in quarters of a dBm.
#define RATE_12M 24u
#define BASIC 0x80u
#define BEACON_TU 100u    // of 1.024 ms
#define POWER_QDBM 24u    // 6 dBm
#define GMODE_ONLY 2u     // 802.11g without 802.11b
#define CHANSPEC_2G_20 0x1000u
// The list that is asked for.
static const uint8_t rates[] = {RATE_12M | BASIC, 36, 48 | BASIC, 72, 96, 108};

// Commands as cyw43_ll_ioctl() takes them: the number twice, and one more to set.
// The numbers are those of whd_wlioctl.h in Infineon's driver for this chip.
#define GET(number) ((number) << 1)
#define SET(number) ((number) << 1 | 1u)
#define WLC_UP 2u
#define WLC_DOWN 3u
#define WLC_CHANNEL 29u
#define WLC_GET_RATESET 71u
#define WLC_SET_RATESET 72u
#define WLC_GET_BCNPRD 75u
#define WLC_SET_BCNPRD 76u
#define WLC_GET_GMODE 109u
#define WLC_SET_GMODE 110u
#define WLC_GET_CURR_RATESET 114u
#define WLC_GET_PROTECTION 150u
#define WLC_SET_PROTECTION 151u
#define WLC_GET_VAR 262u
#define WLC_SET_VAR 263u

#define RATES_MAX 16u
#define RATESET_LEN (4u + 2u * RATES_MAX) // wl_rateset_args_t: count, rates, MCS
// No command is sent once a check has taken this long (docs/ctf-radio.md#time). The
// log of a failed one has TELL_MS of its own and starts no command START_MS after the
// check began, so that both end before core 1 gives up on the start.
#define CHECK_MS 10000u
#define TELL_MS 3000u
#define START_MS 26000u

// cyw43_ll_ioctl() with the radio's answer in the result, the error code of the last
// refusal, and the driver's settings of an access point (ctf12-cyw43-ap.patch).
int zeniba_ap_command(cyw43_ll_t *ll, const char *what, uint32_t cmd, size_t len, uint8_t *buf,
    uint32_t iface);
int zeniba_ap_answer(void);
int zeniba_ap_configure(cyw43_ll_t *ll, size_t ssid_len, const uint8_t *ssid, uint32_t auth,
    size_t key_len, const uint8_t *key, uint32_t channel);

static uint32_t le32(const uint8_t *p) {
    return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void put_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static void begin(uint32_t limit) {
    G.since = cyw43_hal_ticks_ms();
    G.limit = limit;
    G.mute = G.late = false;
}

static bool out_of_time(void) {
    G.late = G.late || cyw43_hal_ticks_ms() - G.since >= G.limit;
    return G.late;
}

static bool stopped(void) {
    return G.mute || G.late;
}

// Why the last command has no result.
static const char *why(void) {
    return G.mute ? "no answer" : G.late ? "out of time" : "refused";
}

// Sends one command. Once one got no answer, or the time is used up, none is sent: each
// could take 2 s again.
static int ask(cyw43_ll_t *ll, const char *what, uint32_t cmd, size_t len, uint8_t *buf,
    uint32_t iface) {
    if (G.mute || out_of_time()) {
        return -CYW43_ETIMEDOUT;
    }
    int rc = zeniba_ap_command(ll, what, cmd, len, buf, iface);
    if (rc != 0 && zeniba_ap_answer() == 0) {
        G.mute = true;
    }
    return rc;
}

static size_t put_name(uint8_t *buf, const char *name) {
    size_t n = strlen(name) + 1;
    memcpy(buf, name, n);
    memset(buf + n, 0, 4);
    buf[n] = CYW43_ITF_AP;
    return n + 4;
}

// Reads a variable of the access point's configuration into buf, which has size bytes.
static int read_back(cyw43_ll_t *ll, const char *name, uint8_t *buf, size_t size) {
    size_t n = put_name(buf, name);
    memset(buf + n, 0, size - n);
    return ask(ll, name, GET(WLC_GET_VAR), size, buf, CYW43_ITF_STA);
}

// The message names the setting and no value.
static int differs(const char *what) {
    CYW43_WARN("access point: the radio did not keep %s\n", what);
    return -CYW43_EIO;
}

static int set_number(cyw43_ll_t *ll, const char *what, uint32_t cmd, uint32_t value,
    uint32_t iface) {
    uint8_t buf[4];
    put_le32(buf, value);
    return ask(ll, what, SET(cmd), 4, buf, iface);
}

static int set_variable(cyw43_ll_t *ll, const char *name, uint32_t value, uint32_t iface) {
    uint8_t buf[16];
    size_t n = strlen(name) + 1;
    memcpy(buf, name, n);
    put_le32(buf + n, value);
    return ask(ll, name, SET(WLC_SET_VAR), n + 4, buf, iface);
}

// ---- the settings that are one number -------------------------------------------

enum { OF_BSS, OF_CHANNEL, OF_NUMBER, OF_VARIABLE };

typedef struct {
    const char *name;
    uint32_t want, mask;
    uint16_t cmd;     // of an OF_NUMBER
    uint8_t how, iface;
    bool channel;     // the channel is a part of what is wanted
    bool at_most;     // any value from 1 to want passes
} setting_t;

static const setting_t settings[] = {
    // The network will be protected, with WPA2 and AES and nothing older.
    {"bsscfg:wsec", WSEC_AES, 0xffu, 0, OF_BSS, CYW43_ITF_STA, false, false},
    {"bsscfg:wpa_auth", WPA2_AUTH_PSK, ~0u, 0, OF_BSS, CYW43_ITF_STA, false, false},
    // The channel that was asked.
    {"channel", 0, ~0u, WLC_CHANNEL, OF_CHANNEL, CYW43_ITF_STA, true, false},
    // The client limit. H02 checks that the radio keeps to it.
    {"bsscfg:maxassoc", ZNRC_CLIENTS, ~0u, 0, OF_BSS, CYW43_ITF_STA, false, false},
    // The radio profile. 2g_mrate is the rate and its encoding, of a rate
    // specification. Bit 31 of qtxpower would lift the limits of the country and the
    // board.
    {"gmode", GMODE_ONLY, ~0u, WLC_GET_GMODE, OF_NUMBER, CYW43_ITF_AP, false, false},
    {"protection", 0, ~0u, WLC_GET_PROTECTION, OF_NUMBER, CYW43_ITF_AP, false, false},
    {"beacon", BEACON_TU, ~0u, WLC_GET_BCNPRD, OF_NUMBER, CYW43_ITF_AP, false, false},
    {"nmode", 0, ~0u, 0, OF_VARIABLE, CYW43_ITF_STA, false, false},
    {"2g_mrate", RATE_12M, 0x030000ffu, 0, OF_VARIABLE, CYW43_ITF_AP, false, false},
    {"qtxpower", POWER_QDBM, 0x7fffffffu, 0, OF_VARIABLE, CYW43_ITF_STA, false, true},
    {"chanspec", CHANSPEC_2G_20, 0xffffu, 0, OF_VARIABLE, CYW43_ITF_STA, true, false},
};
#define SETTINGS (sizeof settings / sizeof settings[0])
#define MAXASSOC_AT 3u // in settings[]
#define PROFILE_AT 4u

static int value_of(cyw43_ll_t *ll, const setting_t *s, uint32_t *value) {
    uint8_t buf[28] = {0};
    size_t at = 0;
    int rc;
    switch (s->how) {
    case OF_BSS:
        rc = read_back(ll, s->name, buf, sizeof buf);
        break;
    case OF_CHANNEL: // the channel of the hardware, the one set, the one of a scan
        rc = ask(ll, s->name, GET(s->cmd), 12, buf, s->iface);
        at = 4;
        break;
    case OF_NUMBER:
        rc = ask(ll, s->name, GET(s->cmd), 4, buf, s->iface);
        break;
    default:
        memcpy(buf, s->name, strlen(s->name) + 1);
        rc = ask(ll, s->name, GET(WLC_GET_VAR), 16, buf, s->iface);
        break;
    }
    *value = le32(buf + at);
    return rc;
}

static uint32_t wanted(const setting_t *s, uint32_t channel) {
    return s->want | (s->channel ? channel : 0u);
}

static int holds(cyw43_ll_t *ll, const setting_t *s, uint32_t channel) {
    uint32_t v;
    int rc = value_of(ll, s, &v);
    if (rc != 0) {
        return rc;
    }
    v &= s->mask;
    bool ok = s->at_most ? v != 0 && v <= wanted(s, channel) : v == wanted(s, channel);
    return ok ? 0 : differs(s->name);
}

// The security, the name, the channel and the client limit.
static int security(cyw43_ll_t *ll, const cyw43_t *self) {
    uint8_t buf[12 + 4 + 36]; // the longest: bsscfg:ssid
    int rc;
    if ((rc = holds(ll, &settings[0], self->ap_channel)) != 0 ||
        (rc = holds(ll, &settings[1], self->ap_channel)) != 0) {
        return rc;
    }
    // The name is the one the wearer sees.
    if ((rc = read_back(ll, "bsscfg:ssid", buf, sizeof buf)) != 0) {
        return rc;
    }
    if (le32(buf) != self->ap_ssid_len || self->ap_ssid_len > 32 ||
        memcmp(buf + 4, self->ap_ssid, self->ap_ssid_len) != 0) {
        return differs("bsscfg:ssid");
    }
    if ((rc = holds(ll, &settings[2], self->ap_channel)) != 0) {
        return rc;
    }
    size_t n = put_name(buf, "bsscfg:maxassoc");
    memset(buf + n, 0, 4);
    buf[n] = ZNRC_CLIENTS;
    if ((rc = ask(ll, "bsscfg:maxassoc", CYW43_IOCTL_SET_VAR, n + 4, buf, CYW43_ITF_STA)) != 0) {
        return rc;
    }
    return holds(ll, &settings[MAXASSOC_AT], self->ap_channel);
}

// ---- the rates ------------------------------------------------------------------

// The one rule for every set of rates that the radio reports (a count, then a byte for
// each rate, bit 7 for a basic one): 1 to 16 rates, each of them 12, 18, 24, 36, 48 or
// 54 Mbit/s, and a basic one among them. Never read past the response.
static bool rates_pass(const uint8_t *set) {
    static const uint8_t allowed[] = {24, 36, 48, 72, 96, 108};
    uint32_t n = le32(set);
    if (n < 1 || n > RATES_MAX) {
        return false;
    }
    bool basic = false;
    for (uint32_t i = 0; i < n; ++i) {
        if (memchr(allowed, set[4 + i] & 0x7f, sizeof allowed) == NULL) {
            return false;
        }
        basic = basic || (set[4 + i] & BASIC) != 0;
    }
    return basic;
}

// Where the rates can be read, the one that says what is in use first.
static const char *const rate_reads[] = {"rates(114)", "cur_rateset", "rates(71)"};
#define RATE_READS 3u
#define RATES_71 2u

static int read_rates(cyw43_ll_t *ll, uint32_t from, uint8_t set[RATESET_LEN]) {
    memset(set, 0, RATESET_LEN);
    if (from == 1) {
        memcpy(set, "cur_rateset", sizeof "cur_rateset");
        return ask(ll, rate_reads[from], GET(WLC_GET_VAR), RATESET_LEN, set, CYW43_ITF_AP);
    }
    return ask(ll, rate_reads[from], GET(from == 0 ? WLC_GET_CURR_RATESET : WLC_GET_RATESET),
        from == 0 ? RATESET_LEN : 4 + RATES_MAX, set, CYW43_ITF_AP);
}

// Prints one line: the rates of a set in hex, as the radio has them.
static void show_rates(const char *what, const char *from, const uint8_t *set) {
    static const char hex[] = "0123456789abcdef";
    char text[3 * RATES_MAX + 1];
    uint32_t n = le32(set), shown = n < RATES_MAX ? n : RATES_MAX;
    char *p = text;
    for (uint32_t i = 0; i < shown; ++i) {
        *p++ = ' ';
        *p++ = hex[set[4 + i] >> 4];
        *p++ = hex[set[4 + i] & 15];
    }
    *p = 0;
    CYW43_WARN("access point: %s %s count %u:%s\n", what, from, (unsigned)n, text);
}

// Reads the rates in use where the radio answers first. from says which read that
// was, or which was the last one tried.
static int read_in_use(cyw43_ll_t *ll, uint8_t set[RATESET_LEN], uint32_t *from) {
    for (*from = 0;; ++*from) {
        int rc = read_rates(ll, *from, set);
        if (rc == 0 || stopped() || *from + 1 == RATE_READS) {
            return rc;
        }
    }
}

// The rates in use have to pass. A command 71 that says something else is only logged.
static int rates_in_use(cyw43_ll_t *ll) {
    uint8_t set[RATESET_LEN];
    uint32_t from;
    if (read_in_use(ll, set, &from) != 0) {
        return differs("the rates"); // nothing says what they are
    }
    if (!rates_pass(set)) {
        show_rates("got", rate_reads[from], set);
        return differs("the rates");
    }
    if (from != RATES_71) {
        uint8_t old[RATESET_LEN];
        if (read_rates(ll, RATES_71, old) == 0 && memcmp(old, set, 4 + le32(set)) != 0) {
            show_rates("accepted, but", rate_reads[RATES_71], old);
        }
    }
    return stopped() ? -CYW43_ETIMEDOUT : 0;
}

static int set_rates(cyw43_ll_t *ll) {
    uint8_t buf[4 + RATES_MAX] = {sizeof rates};
    memcpy(buf + 4, rates, sizeof rates);
    return ask(ll, "the rates", SET(WLC_SET_RATESET), sizeof buf, buf, CYW43_ITF_AP);
}

// The variable "rateset" of the wl tool.
static int set_rates_variable(cyw43_ll_t *ll) {
    uint8_t buf[sizeof "rateset" + RATESET_LEN] = "rateset";
    buf[sizeof "rateset"] = sizeof rates;
    memcpy(buf + sizeof "rateset" + 4, rates, sizeof rates);
    return ask(ll, "rateset", SET(WLC_SET_VAR), sizeof buf, buf, CYW43_ITF_AP);
}

static int set_profile(cyw43_ll_t *ll) {
    int rc;
    if ((rc = set_number(ll, "the 802.11b protection", WLC_SET_PROTECTION, 0, CYW43_ITF_AP)) != 0 ||
        (rc = set_variable(ll, "2g_mrate", RATE_12M, CYW43_ITF_AP)) != 0 ||
        (rc = set_number(ll, "the beacon interval", WLC_SET_BCNPRD, BEACON_TU, CYW43_ITF_AP)) != 0 ||
        (rc = set_variable(ll, "qtxpower", POWER_QDBM, CYW43_ITF_STA)) != 0) {
        return rc;
    }
    return 0;
}

// The last attempt: the G mode and the rates with the MAC down. Down and up may put
// back anything, so every other setting is made and read again.
static int rates_with_mac_down(cyw43_ll_t *ll, const cyw43_t *self) {
    int rc;
    if ((rc = set_number(ll, "down", WLC_DOWN, 1, CYW43_ITF_STA)) != 0 ||
        (rc = set_variable(ll, "nmode", 0, CYW43_ITF_STA)) != 0 ||
        (rc = set_number(ll, "the G mode", WLC_SET_GMODE, GMODE_ONLY, CYW43_ITF_AP)) != 0 ||
        (rc = set_rates(ll)) != 0 ||
        (rc = set_number(ll, "up", WLC_UP, 1, CYW43_ITF_STA)) != 0) {
        return rc;
    }
    cyw43_delay_ms(50); // as cyw43_ll_wifi_on() after WLC_UP
    if (out_of_time()) {
        return -CYW43_ETIMEDOUT;
    }
    if ((rc = zeniba_ap_configure(ll, self->ap_ssid_len, self->ap_ssid, self->ap_auth,
        self->ap_key_len, self->ap_key, self->ap_channel)) != 0) {
        G.mute = zeniba_ap_answer() == 0;
        return rc;
    }
    if ((rc = security(ll, self)) != 0 || (rc = set_profile(ll)) != 0) {
        return rc;
    }
    return rates_in_use(ll);
}

// Up to three attempts, all of them before the access point is on the air. A radio
// that gives no answer gets no further one.
static int radio_rates(cyw43_ll_t *ll, const cyw43_t *self) {
    int rc = set_rates(ll);
    if (rc == 0) {
        rc = rates_in_use(ll);
    }
    if (rc != 0 && !stopped()) {
        CYW43_WARN("access point: rates, attempt 2: the variable rateset\n");
        if ((rc = set_rates_variable(ll)) == 0) {
            rc = rates_in_use(ll);
        }
    }
    if (rc != 0 && !stopped()) {
        CYW43_WARN("access point: rates, attempt 3: with the MAC down\n");
        rc = rates_with_mac_down(ll, self);
    }
    return rc;
}

// Sets the profile, and then reads all of it, since one setting can change another:
// the G mode puts back the rates of the radio's own.
static int radio_profile(cyw43_ll_t *ll, const cyw43_t *self) {
    int rc;
    if ((rc = set_number(ll, "the G mode", WLC_SET_GMODE, GMODE_ONLY, CYW43_ITF_AP)) != 0 ||
        (rc = set_profile(ll)) != 0 || (rc = radio_rates(ll, self)) != 0) {
        return rc;
    }
    for (size_t i = PROFILE_AT; i < SETTINGS; ++i) {
        if ((rc = holds(ll, &settings[i], self->ap_channel)) != 0) {
            return rc;
        }
    }
    return 0;
}

// Before giving up, every setting is read once and printed in a line of its own, so
// that one failed start says all there is. No key and no name is printed.
static void tell(cyw43_ll_t *ll, const cyw43_t *self) {
    for (size_t i = 0; i < SETTINGS && !stopped(); ++i) {
        const setting_t *s = &settings[i];
        unsigned want = (unsigned)wanted(s, self->ap_channel);
        uint32_t v;
        if (value_of(ll, s, &v) == 0) {
            CYW43_WARN("access point: %s want %s0x%x got 0x%x\n", s->name,
                s->at_most ? "at most " : "", want, (unsigned)v);
        } else {
            CYW43_WARN("access point: %s want 0x%x got %s\n", s->name, want, why());
        }
    }
    uint8_t want[4 + RATES_MAX] = {sizeof rates};
    memcpy(want + 4, rates, sizeof rates);
    show_rates("want", "rates", want);
    for (uint32_t from = 0; from < RATE_READS && !stopped(); ++from) {
        uint8_t set[RATESET_LEN];
        if (read_rates(ll, from, set) == 0) {
            show_rates("got", rate_reads[from], set);
        } else {
            CYW43_WARN("access point: %s got %s\n", rate_reads[from], why());
        }
    }
}

// The driver calls this once the radio has accepted every setting, and before the
// access point is on the air (ctf12-cyw43-ap.patch). Any value but 0 stops the
// start. An accepted setting can still be a changed one, so the radio is asked for
// all of them but the key.
int zeniba_ap_before_up(cyw43_ll_t *ll) {
    const cyw43_t *self = zrb_cyw43();
    begin(CHECK_MS);

    int rc;
    if ((rc = security(ll, self)) != 0 || (rc = radio_profile(ll, self)) != 0) {
        if (!G.mute) {
            if (G.late) { // begin() forgets it, and the log may run out of its own
                CYW43_WARN("access point: the check reached its time limit\n");
            }
            uint32_t spent = cyw43_hal_ticks_ms() - G.since;
            uint32_t left = spent < START_MS ? START_MS - spent : 0;
            begin(left < TELL_MS ? left : TELL_MS); // the log has a time of its own
            tell(ll, self);
        }
        return rc;
    }

    // From here on the access point can be on the air. It ends if core 0 makes no more
    // steps, until zrb_radio_off() has shown that the radio has no power.
    znrc_guard_arm();
    return 0;
}

// The driver calls this once the access point is on the air. A radio that rebuilt its
// rates then loses its power here, and the start fails. A few beacons may have been
// sent by then. What was wrong is printed after the power is cut.
int zeniba_ap_after_up(cyw43_ll_t *ll) {
    uint8_t set[RATESET_LEN];
    uint32_t from;
    begin(CHECK_MS);
    int rc = read_in_use(ll, set, &from);
    if (rc == 0 && rates_pass(set)) {
        return 0;
    }
    cyw43_hal_pin_low(CYW43_PIN_WL_REG_ON);
    // Each read before the last one tried was refused.
    for (uint32_t i = 0; i < from; ++i) {
        CYW43_WARN("access point: on the air, %s got refused\n", rate_reads[i]);
    }
    if (rc != 0) {
        CYW43_WARN("access point: on the air, %s got %s\n", rate_reads[from], why());
    } else {
        show_rates("got", rate_reads[from], set);
    }
    (void)differs("the rates");
    return -CYW43_EIO;
}

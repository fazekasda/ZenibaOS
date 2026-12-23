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
static const uint8_t rates[] = {RATE_12M | BASIC, 36, 48 | BASIC, 72, 96, 108};

// Commands as cyw43_ll_ioctl() takes them: the number twice, and one more to set.
// The numbers are those of whd_wlioctl.h in Infineon's driver for this chip.
#define GET(number) ((number) << 1)
#define SET(number) ((number) << 1 | 1u)
#define WLC_CHANNEL 29u
#define WLC_GET_RATESET 71u
#define WLC_SET_RATESET 72u
#define WLC_GET_BCNPRD 75u
#define WLC_SET_BCNPRD 76u
#define WLC_GET_GMODE 109u
#define WLC_SET_GMODE 110u
#define WLC_GET_PROTECTION 150u
#define WLC_SET_PROTECTION 151u

// cyw43_ll_ioctl() with the radio's answer in the result (ctf12-cyw43-ap.patch).
int zeniba_ap_command(cyw43_ll_t *ll, const char *what, uint32_t cmd, size_t len, uint8_t *buf,
    uint32_t iface);

static uint32_t le32(const uint8_t *p) {
    return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void put_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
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
    return zeniba_ap_command(ll, name, CYW43_IOCTL_GET_VAR, size, buf, CYW43_ITF_STA);
}

// The message names the setting and no value.
static int differs(const char *what) {
    CYW43_WARN("access point: the radio did not keep %s\n", what);
    return -CYW43_EIO;
}

static int set_number(cyw43_ll_t *ll, const char *what, uint32_t cmd, uint32_t value) {
    uint8_t buf[4];
    put_le32(buf, value);
    return zeniba_ap_command(ll, what, cmd, 4, buf, CYW43_ITF_AP);
}

static int set_variable(cyw43_ll_t *ll, const char *name, uint32_t value, uint32_t iface) {
    uint8_t buf[16];
    size_t n = strlen(name) + 1;
    memcpy(buf, name, n);
    put_le32(buf + n, value);
    return zeniba_ap_command(ll, name, SET(263u), n + 4, buf, iface);
}

static int number_is(cyw43_ll_t *ll, const char *what, uint32_t cmd, uint32_t value) {
    uint8_t buf[4] = {0};
    int rc = zeniba_ap_command(ll, what, cmd, 4, buf, CYW43_ITF_AP);
    return rc != 0 ? rc : le32(buf) == value ? 0 : differs(what);
}

static int get_variable(cyw43_ll_t *ll, const char *name, uint32_t iface, uint32_t *value) {
    uint8_t buf[16] = {0};
    memcpy(buf, name, strlen(name) + 1);
    int rc = zeniba_ap_command(ll, name, GET(262u), sizeof buf, buf, iface);
    *value = le32(buf);
    return rc;
}

// Sets the profile, and then reads all of it, since one setting can change another:
// the G mode puts back the rates of the radio's own.
static int radio_profile(cyw43_ll_t *ll, uint32_t channel) {
    uint8_t buf[4 + 16] = {sizeof rates};
    memcpy(buf + 4, rates, sizeof rates);
    int rc;
    if ((rc = set_number(ll, "the G mode", SET(WLC_SET_GMODE), GMODE_ONLY)) != 0 ||
        (rc = set_number(ll, "the 802.11b protection", SET(WLC_SET_PROTECTION), 0)) != 0 ||
        (rc = set_variable(ll, "2g_mrate", RATE_12M, CYW43_ITF_AP)) != 0 ||
        (rc = set_number(ll, "the beacon interval", SET(WLC_SET_BCNPRD), BEACON_TU)) != 0 ||
        (rc = set_variable(ll, "qtxpower", POWER_QDBM, CYW43_ITF_STA)) != 0 ||
        (rc = zeniba_ap_command(ll, "the rates", SET(WLC_SET_RATESET), sizeof buf, buf, CYW43_ITF_AP)) != 0 ||
        (rc = number_is(ll, "the G mode", GET(WLC_GET_GMODE), GMODE_ONLY)) != 0 ||
        (rc = number_is(ll, "the 802.11b protection", GET(WLC_GET_PROTECTION), 0)) != 0 ||
        (rc = number_is(ll, "the beacon interval", GET(WLC_GET_BCNPRD), BEACON_TU)) != 0) {
        return rc;
    }
    memset(buf, 0, sizeof buf);
    if ((rc = zeniba_ap_command(ll, "the rates", GET(WLC_GET_RATESET), sizeof buf, buf, CYW43_ITF_AP)) != 0) {
        return rc;
    }
    if (le32(buf) != sizeof rates || memcmp(buf + 4, rates, sizeof rates) != 0) {
        // The count comes from the chip. Never read past the fixed response.
        CYW43_WARN("access point: rate count %u (500 kbit/s units, bit 7 basic)\n", (unsigned)le32(buf));
        for (unsigned i = 0; i < le32(buf) && i < sizeof buf - 4; ++i) {
            CYW43_WARN("access point: rate[%u] = %u\n", i, (unsigned)buf[4 + i]);
        }
        return differs("the rates");
    }
    uint32_t v;
    if ((rc = get_variable(ll, "nmode", CYW43_ITF_STA, &v)) != 0) {
        return rc;
    }
    if (v != 0) {
        return differs("nmode");
    }
    if ((rc = get_variable(ll, "2g_mrate", CYW43_ITF_AP, &v)) != 0) {
        return rc;
    }
    if ((v & 0x030000ffu) != RATE_12M) { // the rate and its encoding, of a rate specification
        return differs("2g_mrate");
    }
    if ((rc = get_variable(ll, "qtxpower", CYW43_ITF_STA, &v)) != 0) {
        return rc;
    }
    v &= 0x7fffffffu; // bit 31 would lift the limits of the country and the board
    if (v == 0 || v > POWER_QDBM) {
        return differs("qtxpower");
    }
    if ((rc = get_variable(ll, "chanspec", CYW43_ITF_STA, &v)) != 0) {
        return rc;
    }
    return (v & 0xffffu) == (CHANSPEC_2G_20 | channel) ? 0 : differs("chanspec");
}

// The driver calls this once the radio has accepted every setting, and before the
// access point is on the air (ctf12-cyw43-ap.patch). Any value but 0 stops the
// start. An accepted setting can still be a changed one, so the radio is asked for
// all of them but the key. Nothing here reads the key.
int zeniba_ap_before_up(cyw43_ll_t *ll) {
    const cyw43_t *self = zrb_cyw43();
    uint8_t buf[12 + 4 + 36]; // the longest: bsscfg:ssid
    int rc;

    // The network will be protected, with WPA2 and AES and nothing older.
    if ((rc = read_back(ll, "bsscfg:wsec", buf, 28)) != 0) {
        return rc;
    }
    if ((le32(buf) & 0xffu) != WSEC_AES) {
        return differs("bsscfg:wsec");
    }
    if ((rc = read_back(ll, "bsscfg:wpa_auth", buf, 28)) != 0) {
        return rc;
    }
    if (le32(buf) != WPA2_AUTH_PSK) {
        return differs("bsscfg:wpa_auth");
    }

    // The name is the one the wearer sees, and the channel the one that was asked.
    if ((rc = read_back(ll, "bsscfg:ssid", buf, sizeof buf)) != 0) {
        return rc;
    }
    if (le32(buf) != self->ap_ssid_len || self->ap_ssid_len > 32 ||
        memcmp(buf + 4, self->ap_ssid, self->ap_ssid_len) != 0) {
        return differs("bsscfg:ssid");
    }
    memset(buf, 0, 12); // the channel of the hardware, the one set, the one of a scan
    if ((rc = zeniba_ap_command(ll, "the channel", GET(WLC_CHANNEL), 12, buf, CYW43_ITF_STA)) != 0) {
        return rc;
    }
    if (le32(buf + 4) != self->ap_channel) {
        return differs("the channel");
    }

    // The client limit. H02 checks that the radio keeps to it.
    size_t n = put_name(buf, "bsscfg:maxassoc");
    memset(buf + n, 0, 4);
    buf[n] = ZNRC_CLIENTS;
    if ((rc = zeniba_ap_command(ll, "bsscfg:maxassoc", CYW43_IOCTL_SET_VAR, n + 4, buf,
        CYW43_ITF_STA)) != 0 || (rc = read_back(ll, "bsscfg:maxassoc", buf, 28)) != 0) {
        return rc;
    }
    if (le32(buf) != ZNRC_CLIENTS) {
        return differs("bsscfg:maxassoc");
    }

    if ((rc = radio_profile(ll, self->ap_channel)) != 0) {
        return rc;
    }

    // From here on the access point can be on the air. It ends if core 0 makes no more
    // steps, until zrb_radio_off() has shown that the radio has no power.
    znrc_guard_arm();
    return 0;
}

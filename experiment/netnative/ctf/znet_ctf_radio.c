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
    static const char folder[] = "ctf";
    mp_obj_t root = slot == WORKER_SLOT ? zl_root(slot) : mp_const_none;
    if (!mp_obj_is_str(root)) {
        return false;
    }
    size_t len;
    const char *path = mp_obj_str_get_data(root, &len);
    size_t n = sizeof folder - 1;
    return len > n && path[len - n - 1] == '/' && memcmp(path + len - n, folder, n) == 0;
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
    if (radio->holder(NULL, &holder) != 0 && !runs(&holder)) {
        G.stats.orphans++;
        radio->owner_stopped(NULL, holder.slot, holder.generation);
    }
    znr_lifecycle_poll();
    znr_radio_service_step();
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

// ---- the check before the access point is on the air ----------------------------

#if ZENIBA_AP_UNLOCKED

// The values of the pinned driver (cyw43_ll.c) for CYW43_AUTH_WPA2_AES_PSK.
#define WSEC_AES 0x04u
#define WPA_AUTH_PSK 0x04u
#define WPA2_AUTH_PSK 0x80u

static uint32_t le32(const uint8_t *p) {
    return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static size_t put_name(uint8_t *buf, const char *name, uint32_t interface) {
    size_t n = strlen(name) + 1;
    memcpy(buf, name, n);
    memset(buf + n, 0, 4);
    buf[n] = (uint8_t)interface;
    return n + 4;
}

// Reads a variable of the access point's configuration.
static bool read_back(cyw43_ll_t *ll, const char *name, uint32_t *value) {
    uint8_t buf[28];
    size_t n = put_name(buf, name, CYW43_ITF_AP);
    if (cyw43_ll_ioctl(ll, CYW43_IOCTL_GET_VAR, n, buf, CYW43_ITF_STA) != 0) {
        return false;
    }
    *value = le32(buf);
    return true;
}

// The driver calls this with the access point configured and not yet on the air
// (ctf12-cyw43-ap.patch). Any value but 0 stops the start.
int zeniba_ap_before_up(cyw43_ll_t *ll) {
    // The driver drops the answers of its own writes, so only the radio can say
    // that the network will be protected.
    uint32_t wsec, auth;
    if (!read_back(ll, "bsscfg:wsec", &wsec) || (wsec & 0xffu) != WSEC_AES) {
        return -CYW43_EIO;
    }
    if (!read_back(ll, "bsscfg:wpa_auth", &auth) || (auth & WPA2_AUTH_PSK) == 0 ||
        (auth & ~(WPA2_AUTH_PSK | WPA_AUTH_PSK)) != 0) {
        return -CYW43_EIO;
    }
    // The client limit. What the radio took shows in capabilities(). H02 checks
    // that the radio keeps to it; until then the DHCP pool of 8 is the limit.
    uint8_t buf[28];
    size_t n = put_name(buf, "bsscfg:maxassoc", CYW43_ITF_AP);
    memset(buf + n, 0, 4);
    buf[n] = ZNRC_CLIENTS;
    if (cyw43_ll_ioctl(ll, CYW43_IOCTL_SET_VAR, n + 4, buf, CYW43_ITF_STA) != 0) {
        return -CYW43_EIO;
    }
    // CTF13: set the event profile (rates, beacon interval, width, power) here and
    // read each value back. Return an error for a value that is not as asked: then
    // no access point starts with a profile that was not verified.
    return 0;
}

#endif // ZENIBA_AP_UNLOCKED

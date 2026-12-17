// SPDX-License-Identifier: Apache-2.0
//
// Access point adapter over the pinned CYW43 driver. Plan row N49; the
// interface is in ap.h. V1 has no hotspot, so the contract is
// docs/network-design.md ("Hotspot defaults and release", "Link and mode")
// and the pinned driver, cyw43-driver 055d642 in
// reference/tufty2350/sources.nix.
//
// # What the pinned driver does
//
// - cyw43_wifi_ap_set_ssid, _set_password, _set_auth and _set_channel only
//   store values in cyw43_t. Nothing reaches the radio until
//   cyw43_wifi_set_up(CYW43_ITF_AP, true), which runs cyw43_wifi_ap_init,
//   adds the netif and then raises the BSS.
// - cyw43_wifi_ap_init returns early, keeping the radio's old settings, when
//   the BSS is already up. So a configuration is written only while the
//   access point is down, and zn_ap_start refuses while it is up.
// - Its errors are dropped: cyw43_wifi_set_up returns nothing. A key longer
//   than 64 bytes makes ap_init return before it sets the SSID or security,
//   yet set_up still raises the BSS. The adapter validates first, so that
//   path cannot run, and reads the interface bit afterwards.
// - The driver checks no minimum key length and no character set, and
//   cyw43_init does not set ap_auth, so it stays 0, CYW43_AUTH_OPEN, until
//   someone sets it. The RP2 port's main.c sets WPA2 with the key
//   "picoW123" at boot. Every start therefore writes SSID, key, auth and
//   channel, wipes the whole 64-byte key buffer first, and reads auth and key
//   length back before activation. A supplied key that fails validation is
//   refused; it never falls back to CYW43_AUTH_OPEN.
// - Protected mode is CYW43_AUTH_WPA2_AES_PSK, the RP2 port's default.
//   What clients negotiate is retail evidence (H02).
// - cyw43_cb_tcpip_init gives the AP netif CYW43_DEFAULT_IP_AP_ADDRESS
//   (192.168.4.1) and CYW43_DEFAULT_IP_MASK (/24). A port may override them,
//   so the adapter reads the netif instead of trusting the defaults. With
//   CYW43_NETUTILS (on in the RP2 port) the driver also starts the stock
//   netutils DHCP server; replacing it is N50.
// - cyw43_wifi_set_up(CYW43_ITF_AP, false) calls cyw43_ensure_up through
//   cyw43_wifi_ap_set_up (cyw43_ctrl.c:576 and 701), so on a radio that is
//   off it powers the chip first. zn_ap_stop skips the call when neither the
//   interface bit nor the netif is present.
// - cyw43_wifi_set_up(CYW43_ITF_AP, false) lowers the BSS, removes the netif
//   and clears the interface bit. It leaves the radio powered and the key in
//   cyw43_t, so zn_ap_stop wipes the key. Powering the radio off is the mode
//   switch's job (N51).
// - The AP link status is always CYW43_LINK_DOWN, so readiness comes from
//   itf_state and the netif, not cyw43_tcpip_link_status.
// - cyw43_wifi_ap_get_max_stas and _get_stas leave the count untouched when
//   the radio is off and set it to 0 on an ioctl error. The adapter calls
//   them only with the interface up and starts from values that cannot be
//   mistaken for an answer.
//
// # Locks
//
// CYW43_THREAD_ENTER and CYW43_THREAD_EXIT are the port lock. cyw43_t AP
// fields, itf_state and the netif are read or written only with it held;
// cyw43_wifi_set_up and the station list calls take it themselves and are
// made without it. Every function returns with it released.

#include "ap.h"

#include <string.h>

#include "lwip/ip4_addr.h"
#include "lwip/netif.h"

#define AP_BIT(cyw)  ((((cyw)->itf_state) >> CYW43_ITF_AP) & 1u)
#define STA_BIT(cyw) ((((cyw)->itf_state) >> CYW43_ITF_STA) & 1u)
#define AP_AUTH_PROTECTED CYW43_AUTH_WPA2_AES_PSK

// The pinned driver's defaults are the design's address. A port that
// overrides them fails here instead of on a client.
_Static_assert(CYW43_DEFAULT_IP_AP_ADDRESS == ZN_AP_ADDRESS_HOST, "AP address");
_Static_assert(CYW43_DEFAULT_IP_MASK == ZN_AP_NETMASK_HOST, "AP netmask");

void zn_ap_init(zn_ap_t *ap, cyw43_t *cyw) {
    memset(ap, 0, sizeof(*ap));
    ap->cyw = cyw;
}

int zn_ap_check(const zn_ap_config_t *cfg) {
    if (cfg == NULL || cfg->ssid == NULL) {
        return ZN_AP_INVALID;
    }
    if (cfg->ssid_length == 0 || cfg->ssid_length > ZN_AP_SSID_MAX) {
        return ZN_AP_INVALID;
    }
    if (cfg->channel < ZN_AP_CHANNEL_MIN || cfg->channel > ZN_AP_CHANNEL_MAX) {
        return ZN_AP_INVALID;
    }
    if (cfg->key == NULL) {
        return ZN_AP_OK; // omitted: open
    }
    if (cfg->key_length < ZN_AP_KEY_MIN || cfg->key_length > ZN_AP_KEY_MAX) {
        return ZN_AP_INVALID;
    }
    for (size_t i = 0; i < cfg->key_length; i++) {
        if (cfg->key[i] < 0x20u || cfg->key[i] > 0x7eu) {
            return ZN_AP_INVALID;
        }
    }
    return ZN_AP_OK;
}

static bool netif_listed(struct netif *n) {
    struct netif *it;
    NETIF_FOREACH(it) {
        if (it == n) {
            return true;
        }
    }
    return false;
}

// With the lock held: the interface bit is set and the netif is listed, up
// and at 192.168.4.1/24.
static bool ap_ready_locked(cyw43_t *cyw) {
    struct netif *n = &cyw->netif[CYW43_ITF_AP];
    if (!AP_BIT(cyw) || !netif_listed(n) || !netif_is_up(n)) {
        return false;
    }
    return ip4_addr_get_u32(netif_ip4_addr(n)) == PP_HTONL(ZN_AP_ADDRESS_HOST)
        && ip4_addr_get_u32(netif_ip4_netmask(n)) == PP_HTONL(ZN_AP_NETMASK_HOST);
}

// With the lock held: the driver's copy of the key is gone.
static void wipe_driver_key_locked(cyw43_t *cyw) {
    memset(cyw->ap_key, 0, sizeof(cyw->ap_key));
    cyw->ap_key_len = 0;
}

static int ap_down(zn_ap_t *ap) {
    cyw43_t *cyw = ap->cyw;
    ap->active = false;
    ap->max_stations = 0;

    // cyw43_wifi_set_up(AP, false) runs cyw43_ensure_up first, which powers
    // the chip if it is off. So the driver is called only when the interface
    // bit or the netif shows something to take down: an idle stop, a repeated
    // stop or a stop after a failed power-up leaves the radio alone.
    CYW43_THREAD_ENTER;
    bool present = AP_BIT(cyw) || netif_listed(&cyw->netif[CYW43_ITF_AP]);
    CYW43_THREAD_EXIT;

    if (present) {
        cyw43_wifi_set_up(cyw, CYW43_ITF_AP, false, 0);
    }

    CYW43_THREAD_ENTER;
    bool left = AP_BIT(cyw) || netif_listed(&cyw->netif[CYW43_ITF_AP]);
    wipe_driver_key_locked(cyw);
    CYW43_THREAD_EXIT;
    return left ? ZN_AP_DRIVER : ZN_AP_OK;
}

int zn_ap_start(zn_ap_t *ap, const zn_ap_config_t *cfg) {
    cyw43_t *cyw = ap->cyw;
    if (zn_ap_check(cfg) != ZN_AP_OK) {
        return ZN_AP_INVALID;
    }
    bool open = cfg->key == NULL;
    uint32_t auth = open ? CYW43_AUTH_OPEN : AP_AUTH_PROTECTED;
    size_t key_length = open ? 0 : cfg->key_length;

    CYW43_THREAD_ENTER;
    if (STA_BIT(cyw) || AP_BIT(cyw)) {
        CYW43_THREAD_EXIT;
        return ZN_AP_BUSY;
    }
    wipe_driver_key_locked(cyw);
    cyw43_wifi_ap_set_ssid(cyw, cfg->ssid_length, cfg->ssid);
    if (!open) {
        cyw43_wifi_ap_set_password(cyw, key_length, cfg->key);
    }
    cyw43_wifi_ap_set_auth(cyw, auth);
    cyw43_wifi_ap_set_channel(cyw, cfg->channel);
    // Read back: the driver activates exactly what was validated.
    bool staged = cyw43_wifi_ap_get_auth(cyw) == auth
        && cyw->ap_key_len == key_length
        && cyw->ap_ssid_len == cfg->ssid_length
        && cyw->ap_channel == cfg->channel;
    if (!staged) {
        wipe_driver_key_locked(cyw);
    }
    CYW43_THREAD_EXIT;
    if (!staged) {
        return ZN_AP_DRIVER;
    }

    ap->ssid_length = (uint8_t)cfg->ssid_length;
    memset(ap->ssid, 0, sizeof(ap->ssid));
    memcpy(ap->ssid, cfg->ssid, cfg->ssid_length);
    ap->channel = (uint8_t)cfg->channel;
    ap->protected_mode = !open;

    cyw43_wifi_set_up(cyw, CYW43_ITF_AP, true, cfg->country);

    CYW43_THREAD_ENTER;
    bool bit = AP_BIT(cyw) != 0;
    bool ready = ap_ready_locked(cyw);
    CYW43_THREAD_EXIT;
    if (!ready) {
        (void)ap_down(ap);
        return bit ? ZN_AP_ADDRESS : ZN_AP_DRIVER;
    }

    int max = -1;
    cyw43_wifi_ap_get_max_stas(cyw, &max);
    ap->max_stations = max > 0 ? max : 0;
    ap->active = true;
    return ZN_AP_OK;
}

int zn_ap_stop(zn_ap_t *ap) {
    int ret = ap_down(ap);
    ap->protected_mode = false;
    ap->ssid_length = 0;
    memset(ap->ssid, 0, sizeof(ap->ssid));
    ap->channel = 0;
    return ret;
}

bool zn_ap_observe(zn_ap_t *ap, zn_link_snapshot_t *snap) {
    cyw43_t *cyw = ap->cyw;
    CYW43_THREAD_ENTER;
    bool bit = AP_BIT(cyw) != 0;
    bool ready = ap->active && ap_ready_locked(cyw);
    CYW43_THREAD_EXIT;

    if (snap == NULL) {
        return ready;
    }
    uint32_t valid = 0;
    memset(snap->address, 0, sizeof(snap->address));
    memset(snap->netmask, 0, sizeof(snap->netmask));
    memset(snap->gateway, 0, sizeof(snap->gateway));
    memset(snap->dns, 0, sizeof(snap->dns));
    memset(snap->ssid, 0, sizeof(snap->ssid));
    memset(snap->mac, 0, sizeof(snap->mac));
    memset(snap->bssid, 0, sizeof(snap->bssid));
    snap->rssi = 0;
    snap->ssid_length = 0;
    snap->channel = 0;

    if (bit && cyw43_wifi_get_mac(cyw, CYW43_ITF_AP, snap->mac) == 0) {
        valid |= ZN_LINK_HAS_MAC;
    } else {
        memset(snap->mac, 0, sizeof(snap->mac));
    }
    if (ready) {
        static const uint8_t address[4] = { 192, 168, 4, 1 };
        static const uint8_t netmask[4] = { 255, 255, 255, 0 };
        memcpy(snap->address, address, 4);
        memcpy(snap->netmask, netmask, 4);
        memcpy(snap->ssid, ap->ssid, ap->ssid_length);
        snap->ssid_length = ap->ssid_length;
        snap->channel = ap->channel;
        valid |= ZN_LINK_HAS_ADDRESS | ZN_LINK_HAS_SSID | ZN_LINK_HAS_CHANNEL;
    }
    snap->valid = valid;
    return ready;
}

int zn_ap_stations(zn_ap_t *ap, uint8_t *macs, int capacity) {
    cyw43_t *cyw = ap->cyw;
    CYW43_THREAD_ENTER;
    bool ready = ap->active && ap_ready_locked(cyw);
    CYW43_THREAD_EXIT;
    if (!ready || macs == NULL || capacity <= 0) {
        return ready ? 0 : ZN_AP_INACTIVE;
    }
    memset(macs, 0, (size_t)capacity * 6u);
    // _get_stas reads the count as the capacity and leaves it untouched
    // when it cannot ask, so an untouched count would read as a full list.
    // Ask for the limit first with a value no answer can have.
    int max = -1;
    cyw43_wifi_ap_get_max_stas(cyw, &max);
    if (max <= 0) {
        return 0;
    }
    int n = capacity;
    cyw43_wifi_ap_get_stas(cyw, &n, macs);
    if (n < 0 || n > capacity) {
        memset(macs, 0, (size_t)capacity * 6u);
        return 0;
    }
    return n;
}

int zn_ap_max_stations(const zn_ap_t *ap) {
    return ap->max_stations;
}

// SPDX-License-Identifier: Apache-2.0
//
// Station adapter over the pinned CYW43 driver and lwIP DHCP client. Plan row
// N22; the interface is in station.h.
//
// V1 is the contract: Port.join(), leave(), link_up(), join_failed(),
// join_status(), rssi(), ip() and set_power_save() in
// experiment/network-service/zeniba_net_device.py, through MicroPython's
// network.WLAN (extmod/network_cyw43.c and extmod/network_lwip.c).
//
// # Order of a join
//
// 1. cyw43_wifi_set_up() powers the radio and adds the station netif. When it
//    powers the radio it resets power management to CYW43_DEFAULT_PM.
// 2. cyw43_wifi_pm() applies the policy: CYW43_AGGRESSIVE_PM (V1's
//    PM_POWERSAVE) or CYW43_NONE_PM (V1's PM_NONE). It runs after step 1, or
//    the reset would undo it, and before step 3, so the association starts
//    with the policy. As in V1, a refused policy does not stop the join; the
//    snapshot then leaves power_save unconfirmed.
// 3. cyw43_wifi_join(), open when the key is empty and WPA2 mixed otherwise,
//    as network_cyw43.c chooses. Channel 0 is passed as CYW43_CHANNEL_NONE,
//    the driver's "any channel"; cyw43_ll_wifi_join() would otherwise build
//    a chanspec from 0 when a BSSID is given. A non-zero return is a refusal.
//
// # Leave
//
// cyw43_wifi_leave() while the driver is up, then, while the interface
// exists, the DHCP client is released and started again, as V1 Port.leave()
// does with ipconfig(dhcp4=False) and ipconfig(dhcp4=True). The release
// clears the address at once, so the old lease cannot read as the next
// link's address. With a static configuration (ipconfig.c, N48) DHCP stays
// stopped and the static address stays: the caller chose it for the session.
//
// cyw43_wifi_leave() is an ioctl, and every ioctl runs cyw43_ensure_up(),
// which powers the chip and downloads its firmware when the driver is down
// (cyw43_poll is NULL). A chip that is down holds no association, so the
// leave then skips the driver and clears only the adapter's own view. A
// leave never powers the radio, which keeps a shutdown short.
//
// # Readings
//
// cyw43_tcpip_link_status() gives the CYW43_LINK_* value. Two differences
// from V1, which reads that value as is:
//
// - Stale GOT_IP. The driver reports LINK_UP whenever the netif is up with any
//   address. After a link comes back, lwIP keeps the old address while DHCP
//   reboots or rediscovers. LINK_UP counts as UP only while the DHCP client
//   holds a lease (dhcp_supplied_address: bound, renewing or rebinding);
//   otherwise it is NO_ADDRESS. With a static configuration LINK_UP counts as
//   UP only while the netif holds the static address and DHCP is stopped.
// - Changed address. station.rs advances the interface epoch only when the
//   link reads down. If a lease changes the address while the link stays up,
//   the first observation that sees the new address reads NO_ADDRESS, and the
//   next one reads UP. So exactly one observation is not up. A change of
//   addressing through ipconfig.c does the same, even when the address
//   stays and only the netmask, gateway or DNS server changes.
//
// A value outside CYW43_LINK_* reads FAILED.
//
// # Snapshot readings
//
// mac while the station interface exists; ssid while joined; address,
// netmask, gateway, dns, rssi and bssid only with an UP reading; dhcp from
// the client state; power_save always, with its valid bit only once the
// driver took the policy. A reading the driver fails to give keeps its valid
// bit clear and its bytes zero. V1 returned whatever cyw43_wifi_get_rssi left
// in an uninitialised variable when it failed. rssi and bssid are radio
// commands, so an up link asks for the signal at most once a second and for
// the BSSID every 10 s; both again after a join or a reading that is not up.
// channel is not read: the pinned driver has no call for it.
//
// # A silent radio (K08)
//
// The pinned driver returns -CYW43_ETIMEDOUT when the chip did not answer an
// ioctl (1 s for the answer, after up to 1 s waiting to send it) and
// -CYW43_EIO when the chip or its bus did not come up. An ioctl the chip does
// answer returns 0, whatever its answer says, so a wrong key, a missing
// network, a refused association or a lost signal never count: those are link
// status readings. cyw43_wifi_get_rssi, get_bssid and leave report the answer.
// cyw43_wifi_pm and join ignore their ioctls' results, so their 0 is no sign
// of life; an error from them still counts.
//
// ZN_STATION_SILENT_LIMIT unanswered commands in a row make the radio silent.
// While one is outstanding the next is asked for after SILENT_RETRY_MS instead
// of RSSI_PERIOD_MS, and zn_station_silent() asks on its own when the link is
// not up, so three fail within about 8 s. At most one command waits per pass.
// While a command is unanswered, or the chip has not answered since it was
// powered off, a join asks it first, with cyw43_ioctl(), which also brings the
// bus up: cyw43_wifi_set_up() sends many commands and drops their results, so a
// chip that loads its firmware and then answers nothing would block for long.
// After a power off an unanswered probe powers the chip off again. One retry
// then costs the bus start and one command: about 2 s for the command, and
// about 2 s more if the driver's own waits in the bus start run out.
//
// A bus start that fails leaves cyw43_poll NULL with the PIO state machine, its
// program and two DMA channels claimed. cyw43_deinit() returns early then, and
// the next start would claim them again, so zn_station_release_bus() frees them.
//
// # Locks
//
// CYW43_THREAD_ENTER and CYW43_THREAD_EXIT are the port lock, the lwIP lock
// on the RP2 port (MICROPY_PY_LWIP_ENTER). Rules, all tested on the host:
//
// - netif, DHCP and DNS state and cyw43_tcpip_link_status() are read or
//   changed only with the lock held;
// - the cyw43_wifi_* calls take the lock themselves and are made without it,
//   so this file never depends on the lock being recursive;
// - every function returns with the lock released, on every path;
// - nothing here calls Rust or guest code; the caller steps station.rs after
//   these functions return.

#include "station.h"

#include <string.h>

#include "ipconfig.h"

#include "lwip/dhcp.h"
#include "lwip/dns.h"
#include "lwip/ip4_addr.h"
#include "lwip/netif.h"
#include "lwip/prot/dhcp.h"
#include "lwip/sys.h"

#define STA_ACTIVE(cyw) ((((cyw)->itf_state) >> CYW43_ITF_STA) & 1u)

// How often an up link asks the radio for its signal and its BSSID. Each is a
// command that waits for the radio's answer (up to about 2 s when the chip
// is silent) with the lwIP lock held, so an observation, about every 5 ms,
// does not ask each time. The driver reports no roaming event, so only asking
// again finds a new BSSID on a link that stays up.
#define RSSI_PERIOD_MS 1000u
#define BSSID_PERIOD_MS 10000u
// The pause after an unanswered command, so the shell runs between them.
#define SILENT_RETRY_MS 200u

void zn_station_init(zn_station_t *st, cyw43_t *cyw) {
    memset(st, 0, sizeof(*st));
    st->cyw = cyw;
}

static uint32_t pm_value(bool power_save) {
    return power_save ? CYW43_AGGRESSIVE_PM : CYW43_NONE_PM;
}

static bool config_valid(const zn_station_config_t *cfg) {
    if (cfg == NULL || cfg->ssid == NULL) {
        return false;
    }
    if (cfg->ssid_length == 0 || cfg->ssid_length > ZN_STATION_SSID_MAX) {
        return false;
    }
    if (cfg->key_length > ZN_STATION_KEY_MAX) {
        return false;
    }
    return cfg->key_length == 0 || cfg->key != NULL;
}

// The next observation that is up asks the radio again.
static void forget_radio_readings(zn_station_t *st) {
    st->rssi_asked = false;
    st->bssid_asked = false;
}

static bool unanswered(int rc) {
    return rc == -CYW43_ETIMEDOUT || rc == -CYW43_EIO;
}

// Counts the result of a radio command. answer: a 0 means the chip answered.
// Errors the driver gives without asking the chip (no interface, a bad
// argument) count neither way.
static void heard(zn_station_t *st, int rc, bool answer) {
    if (unanswered(rc)) {
        if (st->silent < ZN_STATION_SILENT_LIMIT) {
            st->silent++;
        }
        st->silent_ms = sys_now();
    } else if (rc == 0 && answer) {
        st->silent = 0;
        st->suspect = false;
    }
}

// One command whose only use is to see that the chip answers. It brings the bus
// up first when the driver is down.
static int probe(zn_station_t *st) {
    int32_t rssi = 0;
    int rc = cyw43_ioctl(st->cyw, CYW43_IOCTL_GET_RSSI, sizeof(rssi), (uint8_t *)&rssi, CYW43_ITF_STA);
    heard(st, rc, true);
    return rc;
}

// Asks the radio for the readings that are due. The time is taken after the
// answer, so a command that waited or failed is not repeated at once.
static void read_radio(zn_station_t *st) {
    cyw43_t *cyw = st->cyw;
    uint32_t period = st->silent != 0 ? SILENT_RETRY_MS : RSSI_PERIOD_MS;
    if (!st->rssi_asked || sys_now() - st->rssi_ms >= period) {
        int32_t rssi = 0;
        int rc = cyw43_wifi_get_rssi(cyw, &rssi);
        heard(st, rc, true);
        st->rssi_ok = rc == 0 && rssi >= INT16_MIN && rssi <= INT16_MAX;
        st->rssi = st->rssi_ok ? (int16_t)rssi : 0;
        st->rssi_asked = true;
        st->rssi_ms = sys_now();
    }
    // Not after an unanswered signal: one wait per pass.
    if (st->silent != 0 && !st->bssid_asked) {
        st->bssid_ok = false;
    }
    if (st->silent == 0 && (!st->bssid_asked || sys_now() - st->bssid_ms >= BSSID_PERIOD_MS)) {
        int rc = cyw43_wifi_get_bssid(cyw, st->bssid);
        heard(st, rc, true);
        st->bssid_ok = rc == 0;
        if (!st->bssid_ok) {
            memset(st->bssid, 0, sizeof(st->bssid));
        }
        st->bssid_asked = true;
        st->bssid_ms = sys_now();
    }
}

static int station_leave(zn_station_t *st) {
    cyw43_t *cyw = st->cyw;
    // Clear the adapter's view first: from here the old network is gone.
    st->joined = false;
    st->ssid_length = 0;
    memset(st->ssid, 0, sizeof(st->ssid));
    st->up_address = 0;
    st->refused = false;
    forget_radio_readings(st);

    CYW43_THREAD_ENTER;
    bool driver_up = cyw43_poll != NULL;
    CYW43_THREAD_EXIT;
    int ret = 0;
    if (driver_up) {
        ret = cyw43_wifi_leave(cyw, CYW43_ITF_STA);
        heard(st, ret, true);
    }

    CYW43_THREAD_ENTER;
    if (STA_ACTIVE(cyw) && st->static_address == 0) {
        struct netif *n = &cyw->netif[CYW43_ITF_STA];
        dhcp_release_and_stop(n);
        dhcp_start(n);
    }
    CYW43_THREAD_EXIT;
    return ret;
}

bool zn_station_release_bus(cyw43_t *cyw) {
    CYW43_THREAD_ENTER;
    bool down = cyw43_poll == NULL;
    if (down) {
        // Does nothing to a bus that was never started or is released already.
        cyw43_ll_deinit(&cyw->cyw43_ll);
        // As cyw43_deinit() does: the next start must not use the backplane
        // window and the packet counters of the one that failed.
        cyw43_ll_init(&cyw->cyw43_ll, cyw);
        cyw43_hal_pin_low(CYW43_PIN_WL_REG_ON);
    }
    CYW43_THREAD_EXIT;
    return down;
}

static int station_join(zn_station_t *st, const zn_station_config_t *cfg) {
    cyw43_t *cyw = st->cyw;
    st->up_address = 0;
    st->unanswered = false;
    forget_radio_readings(st);
    if (!config_valid(cfg)) {
        st->refused = true;
        return -CYW43_EINVAL;
    }

    if (st->silent != 0 || st->suspect) {
        int rc = probe(st);
        if (rc != 0) {
            if (st->suspect) {
                zn_station_power_off(st);
            } else {
                (void)zn_station_release_bus(cyw);
            }
            st->power_applied = false;
            st->refused = true;
            st->unanswered = unanswered(rc);
            return rc;
        }
    }

    cyw43_wifi_set_up(cyw, CYW43_ITF_STA, true, cfg->country);

    CYW43_THREAD_ENTER;
    bool active = STA_ACTIVE(cyw);
    if (active) {
        // A new netif starts DHCP; a static configuration replaces it.
        zn_ipconfig_apply_locked(st);
    }
    CYW43_THREAD_EXIT;
    if (!active) {
        // The radio did not start; cyw43_wifi_set_up() returns nothing.
        st->power_applied = false;
        st->refused = true;
        // A driver that is still down never reached the chip.
        if (zn_station_release_bus(cyw)) {
            st->unanswered = true;
            st->suspect = true;
        }
        return -CYW43_EPERM;
    }

    int pm = cyw43_wifi_pm(cyw, pm_value(st->power_save));
    heard(st, pm, false);
    st->power_applied = pm == 0;

    uint32_t auth = cfg->key_length == 0 ? CYW43_AUTH_OPEN : CYW43_AUTH_WPA2_MIXED_PSK;
    // The driver takes CYW43_CHANNEL_NONE for "any channel". With a BSSID it
    // turns any other value, 0 included, into a chanspec.
    uint32_t channel = cfg->channel == 0 ? CYW43_CHANNEL_NONE : cfg->channel;
    int ret = cyw43_wifi_join(cyw, cfg->ssid_length, cfg->ssid, cfg->key_length,
        cfg->key, auth, cfg->bssid, channel);
    heard(st, ret, false);
    if (ret != 0) {
        st->refused = true;
        st->unanswered = unanswered(ret);
        return ret < 0 ? ret : -ret;
    }
    st->refused = false;
    st->joined = true;
    st->ssid_length = (uint8_t)cfg->ssid_length;
    memset(st->ssid, 0, sizeof(st->ssid));
    memcpy(st->ssid, cfg->ssid, cfg->ssid_length);
    return 0;
}

int zn_station_run(zn_station_t *st, int action, const zn_station_config_t *cfg) {
    switch (action) {
        case ZN_STATION_ACTION_LEAVE:
            (void)station_leave(st);
            return 0;
        case ZN_STATION_ACTION_JOIN:
            return station_join(st, cfg);
        case ZN_STATION_ACTION_REJOIN:
            // V1 Service._retry(): leave, then join. A failed leave is
            // ignored; only the join can be refused.
            (void)station_leave(st);
            return station_join(st, cfg);
        default:
            return 0;
    }
}

int zn_station_set_power_save(zn_station_t *st, bool on) {
    cyw43_t *cyw = st->cyw;
    st->power_save = on;
    CYW43_THREAD_ENTER;
    bool active = STA_ACTIVE(cyw);
    CYW43_THREAD_EXIT;
    if (!active) {
        // Applied by the next join, as V1 does.
        st->power_applied = false;
        return 0;
    }
    int ret = cyw43_wifi_pm(cyw, pm_value(on));
    st->power_applied = ret == 0;
    return ret;
}

bool zn_station_silent(zn_station_t *st) {
    cyw43_t *cyw = st->cyw;
    if (st->silent == 0) {
        return false;
    }
    CYW43_THREAD_ENTER;
    bool ap = ((cyw->itf_state >> CYW43_ITF_AP) & 1u) != 0;
    bool can_ask = cyw43_poll != NULL && STA_ACTIVE(cyw);
    CYW43_THREAD_EXIT;
    // The access point is not the station's to restart.
    if (ap) {
        return false;
    }
    if (st->silent < ZN_STATION_SILENT_LIMIT && can_ask && sys_now() - st->silent_ms >= SILENT_RETRY_MS) {
        (void)probe(st);
    }
    return st->silent >= ZN_STATION_SILENT_LIMIT;
}

// Nothing more goes to the chip from the station netif: each frame or
// multicast filter command to a silent one would wait for its answer.
static err_t drop_output(struct netif *netif, struct pbuf *p) {
    (void)netif;
    (void)p;
    return ERR_OK;
}

void zn_station_mute(zn_station_t *st) {
    cyw43_t *cyw = st->cyw;
    CYW43_THREAD_ENTER;
    if (STA_ACTIVE(cyw)) {
        struct netif *n = &cyw->netif[CYW43_ITF_STA];
        n->linkoutput = drop_output;
        #if LWIP_IGMP
        netif_set_igmp_mac_filter(n, NULL);
        #endif
        #if LWIP_IPV6 && LWIP_IPV6_MLD
        netif_set_mld_mac_filter(n, NULL);
        #endif
    }
    CYW43_THREAD_EXIT;
}

void zn_station_power_off(zn_station_t *st) {
    // The driver's own path: it removes the netifs, powers the chip down and
    // resets its state. The next join powers it up and loads its firmware.
    cyw43_deinit(st->cyw);
    (void)zn_station_release_bus(st->cyw);
    st->silent = 0;
    st->suspect = true;
    st->joined = false;
    st->ssid_length = 0;
    memset(st->ssid, 0, sizeof(st->ssid));
    st->up_address = 0;
    st->refused = false;
    st->power_applied = false;
    forget_radio_readings(st);
}

// The address rule of zn_station_observe(), shared with the scan adapter. A
// static configuration is fresh while DHCP is stopped and the netif holds the
// static address. Otherwise the address is fresh only while the DHCP client
// holds a lease, so a netif that kept its old address through a rejoin is not.
static bool address_fresh(const zn_station_t *st, uint32_t address, bool bound, bool dhcp_running) {
    if (st->static_address != 0) {
        return !dhcp_running && address == st->static_address;
    }
    return bound;
}

static int8_t reading_of(int status) {
    switch (status) {
        case CYW43_LINK_DOWN:
            return ZN_STATION_IDLE;
        case CYW43_LINK_JOIN:
            return ZN_STATION_JOINING;
        case CYW43_LINK_NOIP:
            return ZN_STATION_NO_ADDRESS;
        case CYW43_LINK_UP:
            return ZN_STATION_UP;
        case CYW43_LINK_NONET:
            return ZN_STATION_NOT_FOUND;
        case CYW43_LINK_BADAUTH:
            return ZN_STATION_REJECTED;
        default:
            return ZN_STATION_FAILED;
    }
}

zn_station_observation_t zn_station_observe(zn_station_t *st, zn_link_snapshot_t *snap) {
    cyw43_t *cyw = st->cyw;
    uint32_t address = 0;
    uint32_t netmask = 0;
    uint32_t gateway = 0;
    uint32_t dns = 0;
    bool bound = false;
    bool dhcp_running = false;
    uint8_t dhcp_state = ZN_LINK_DHCP_OFF;

    CYW43_THREAD_ENTER;
    bool active = STA_ACTIVE(cyw);
    int status = cyw43_tcpip_link_status(cyw, CYW43_ITF_STA);
    if (active) {
        struct netif *n = &cyw->netif[CYW43_ITF_STA];
        address = ip4_addr_get_u32(netif_ip4_addr(n));
        netmask = ip4_addr_get_u32(netif_ip4_netmask(n));
        gateway = ip4_addr_get_u32(netif_ip4_gw(n));
        bound = dhcp_supplied_address(n) != 0;
        struct dhcp *d = netif_dhcp_data(n);
        if (d != NULL && d->state != DHCP_STATE_OFF) {
            dhcp_running = true;
            dhcp_state = bound ? ZN_LINK_DHCP_CLIENT_BOUND : ZN_LINK_DHCP_CLIENT_PENDING;
        }
        #if LWIP_DNS
        dns = ip4_addr_get_u32(ip_2_ip4(dns_getserver(0)));
        #endif
    }
    CYW43_THREAD_EXIT;

    zn_station_observation_t obs;
    obs.reading = reading_of(status);
    obs.refused = st->refused;
    obs.unanswered = st->refused && st->unanswered;
    st->refused = false;

    bool fresh = address_fresh(st, address, bound, dhcp_running);
    bool renumbered = st->renumbered;
    st->renumbered = false;

    if (obs.reading == ZN_STATION_UP) {
        if (!fresh || address == 0) {
            obs.reading = ZN_STATION_NO_ADDRESS;
            st->up_address = 0;
        } else if (st->up_address != 0 && (renumbered || st->up_address != address)) {
            // One observation that is not up, so station.rs ends the old
            // interface epoch. The next one reads up with the new address.
            obs.reading = ZN_STATION_NO_ADDRESS;
            st->up_address = address;
        } else {
            st->up_address = address;
        }
    } else {
        st->up_address = 0;
    }

    if (obs.reading != ZN_STATION_UP) {
        forget_radio_readings(st);
    }

    if (snap == NULL) {
        return obs;
    }

    uint32_t valid = 0;
    snap->valid = 0;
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
    snap->dhcp = dhcp_state;
    snap->power_save = st->power_save ? 1u : 0u;

    if (active && st->power_applied) {
        valid |= ZN_LINK_HAS_POWER_SAVE;
    }
    if (active && cyw43_wifi_get_mac(cyw, CYW43_ITF_STA, snap->mac) == 0) {
        valid |= ZN_LINK_HAS_MAC;
    } else {
        memset(snap->mac, 0, sizeof(snap->mac));
    }
    if (st->joined) {
        memcpy(snap->ssid, st->ssid, st->ssid_length);
        snap->ssid_length = st->ssid_length;
        valid |= ZN_LINK_HAS_SSID;
    }
    if (obs.reading == ZN_STATION_UP) {
        // lwIP keeps addresses in network order: the bytes are the octets.
        memcpy(snap->address, &address, 4);
        memcpy(snap->netmask, &netmask, 4);
        valid |= ZN_LINK_HAS_ADDRESS;
        if (gateway != 0) {
            memcpy(snap->gateway, &gateway, 4);
            valid |= ZN_LINK_HAS_GATEWAY;
        }
        if (dns != 0) {
            memcpy(snap->dns, &dns, 4);
            valid |= ZN_LINK_HAS_DNS;
        }
        read_radio(st);
        if (st->rssi_ok) {
            snap->rssi = st->rssi;
            valid |= ZN_LINK_HAS_RSSI;
        }
        if (st->bssid_ok) {
            memcpy(snap->bssid, st->bssid, sizeof(st->bssid));
            valid |= ZN_LINK_HAS_BSSID;
        }
    }
    snap->valid = valid;
    return obs;
}

// The publish read: the observation runs on a copy, so the one-shot signals (the
// refusal, the renumber signal and the address last reported up) stay in st for
// the next zn_station_observe(). The copy is discarded. zn_station_observe() is
// unchanged, so the image code that calls it is byte-for-byte the same.
void zn_station_snapshot(zn_station_t *st, zn_link_snapshot_t *snap) {
    zn_station_t copy = *st;
    (void)zn_station_observe(&copy, snap);
}

int zn_station_scan_link_locked(const zn_station_t *st) {
    cyw43_t *cyw = st->cyw;
    int status = cyw43_tcpip_link_status(cyw, CYW43_ITF_STA);
    if (status != CYW43_LINK_UP) {
        return status;
    }
    struct netif *n = &cyw->netif[CYW43_ITF_STA];
    uint32_t address = ip4_addr_get_u32(netif_ip4_addr(n));
    bool bound = dhcp_supplied_address(n) != 0;
    struct dhcp *d = netif_dhcp_data(n);
    bool dhcp_running = d != NULL && d->state != DHCP_STATE_OFF;
    if (address == 0 || !address_fresh(st, address, bound, dhcp_running)) {
        return CYW43_LINK_NOIP;
    }
    return status;
}

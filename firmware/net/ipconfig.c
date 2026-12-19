// SPDX-License-Identifier: Apache-2.0
//
// Station IPv4 addressing over the pinned lwIP netif, DHCP client and DNS.
// Plan row N48; the interface is in ipconfig.h.
//
// V1 has no static addressing: its station always runs DHCP. The calls here
// follow what MicroPython's network.WLAN.ipconfig() does on the same netif
// (extmod/network_lwip.c), with the checks the design asks for first:
//
// - static: dhcp_release_and_stop(), then netif_set_addr() and
//   dns_setserver(). The release sends DHCPRELEASE while a lease is held and
//   clears the leased address; lwIP's address change then aborts TCP
//   connections bound to it. The other DNS servers, which a lease may have
//   set, are cleared, so no lookup reaches the old network's server.
// - DHCP: the address, netmask, gateway and every DNS server are cleared
//   before dhcp_start(), so the static address cannot read as a fresh one
//   while the client asks for a lease.
//
// # Locks
//
// netif, DHCP and DNS state change only with CYW43_THREAD_ENTER held, the
// port lock, as in station.c. zn_ipconfig_static() and zn_ipconfig_dhcp()
// take it themselves and release it on every path; nothing here calls the
// cyw43_wifi_* functions or Rust or guest code.

#include "ipconfig.h"

#include <string.h>

#include "lwip/def.h"
#include "lwip/dhcp.h"
#include "lwip/dns.h"
#include "lwip/ip4_addr.h"
#include "lwip/netif.h"
#include "lwip/prot/dhcp.h"

#define STA_ACTIVE(cyw) ((((cyw)->itf_state) >> CYW43_ITF_STA) & 1u)

static uint32_t octets(const uint8_t a[4]) {
    return (uint32_t)a[0] << 24 | (uint32_t)a[1] << 16 | (uint32_t)a[2] << 8 | a[3];
}

// Not this network (0/8), loopback (127/8), multicast, reserved or the
// limited broadcast (224/3).
static bool unicast(uint32_t a) {
    uint32_t first = a >> 24;
    return first != 0 && first != 127 && first < 224;
}

// A host of the subnet: neither its network nor its broadcast address.
static bool host_of(uint32_t a, uint32_t mask) {
    uint32_t host = a & ~mask;
    return host != 0 && host != ~mask;
}

int zn_ipconfig_check(const zn_ipconfig_t *cfg) {
    if (cfg == NULL || cfg->fields != ZN_IPCONFIG_HAS_ALL) {
        return ZN_IPCONFIG_MISSING;
    }
    if (cfg->prefix < ZN_IPCONFIG_PREFIX_MIN || cfg->prefix > ZN_IPCONFIG_PREFIX_MAX) {
        return ZN_IPCONFIG_BAD_PREFIX;
    }
    uint32_t mask = 0xffffffffu << (32u - cfg->prefix);
    uint32_t address = octets(cfg->address);
    uint32_t gateway = octets(cfg->gateway);
    uint32_t dns = octets(cfg->dns);
    if (!unicast(address) || !host_of(address, mask)) {
        return ZN_IPCONFIG_BAD_ADDRESS;
    }
    if (!unicast(gateway) || ((gateway ^ address) & mask) != 0 ||
        !host_of(gateway, mask) || gateway == address) {
        return ZN_IPCONFIG_BAD_GATEWAY;
    }
    if (!unicast(dns) || dns == address) {
        return ZN_IPCONFIG_BAD_DNS;
    }
    if (((dns ^ address) & mask) == 0 && !host_of(dns, mask)) {
        return ZN_IPCONFIG_BAD_DNS;
    }
    return ZN_IPCONFIG_OK;
}

static void clear_other_dns(void) {
    for (u8_t i = 1; i < DNS_MAX_SERVERS; i++) {
        dns_setserver(i, NULL);
    }
}

void zn_ipconfig_apply_locked(zn_station_t *st) {
    if (st->static_address == 0) {
        return;
    }
    struct netif *n = &st->cyw->netif[CYW43_ITF_STA];
    ip4_addr_t address, netmask, gateway;
    ip_addr_t dns;
    ip_addr_t *pdns = &dns; // the lwIP macro tests its argument; see udp.c
    ip4_addr_set_u32(&address, st->static_address);
    ip4_addr_set_u32(&netmask, st->static_netmask);
    ip4_addr_set_u32(&gateway, st->static_gateway);
    ip_addr_set_ip4_u32(pdns, st->static_dns);
    // Stop DHCP first: a running client would overwrite the static address.
    dhcp_release_and_stop(n);
    netif_set_addr(n, &address, &netmask, &gateway);
    dns_setserver(0, pdns);
    clear_other_dns();
}

zn_status_t zn_ipconfig_static(zn_station_t *st, const zn_ipconfig_t *cfg) {
    if (zn_ipconfig_check(cfg) != ZN_IPCONFIG_OK) {
        return ZN_STATUS_INVALID;
    }
    // lwIP keeps addresses in network order: the octets in memory order.
    uint32_t mask = lwip_htonl(0xffffffffu << (32u - cfg->prefix));
    memcpy(&st->static_address, cfg->address, 4);
    memcpy(&st->static_gateway, cfg->gateway, 4);
    memcpy(&st->static_dns, cfg->dns, 4);
    st->static_netmask = mask;
    st->renumbered = true;

    cyw43_t *cyw = st->cyw;
    CYW43_THREAD_ENTER;
    if (STA_ACTIVE(cyw)) {
        zn_ipconfig_apply_locked(st);
    }
    CYW43_THREAD_EXIT;
    return ZN_STATUS_OK;
}

// True when the station runs a DHCP client that should be left alone.
static bool dhcp_running_locked(struct netif *n) {
    struct dhcp *d = netif_dhcp_data(n);
    return d != NULL && d->state != DHCP_STATE_OFF;
}

zn_status_t zn_ipconfig_dhcp(zn_station_t *st) {
    cyw43_t *cyw = st->cyw;
    struct netif *n = &cyw->netif[CYW43_ITF_STA];
    zn_status_t status = ZN_STATUS_OK;

    CYW43_THREAD_ENTER;
    bool active = STA_ACTIVE(cyw);
    if (st->static_address == 0 && (!active || dhcp_running_locked(n))) {
        // Already DHCP, and the client runs or the next join starts it:
        // a healthy lease is not disturbed.
        CYW43_THREAD_EXIT;
        return ZN_STATUS_OK;
    }
    if (st->static_address != 0) {
        st->static_address = 0;
        st->static_netmask = 0;
        st->static_gateway = 0;
        st->static_dns = 0;
        st->renumbered = true;
    }
    if (active) {
        // Cleared before the start, and again on every retry, so neither the
        // static addressing nor anything else reads as a lease meanwhile.
        netif_set_addr(n, IP4_ADDR_ANY4, IP4_ADDR_ANY4, IP4_ADDR_ANY4);
        dns_setserver(0, NULL);
        clear_other_dns();
        // lwIP 2.2.1 returns ERR_MEM when the netif MTU is below 576, when
        // no UDP PCB is free for the client, or when the first DISCOVER
        // cannot be sent; it then leaves the client stopped. ERR_ARG when
        // the netif is down.
        err_t err = dhcp_start(n);
        if (err != ERR_OK) {
            dhcp_release_and_stop(n);
            status = err == ERR_MEM ? ZN_STATUS_NO_SPACE : ZN_STATUS_IO;
        }
    }
    CYW43_THREAD_EXIT;
    return status;
}

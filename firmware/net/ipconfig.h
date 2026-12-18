// SPDX-License-Identifier: Apache-2.0
//
// Station IPv4 addressing: DHCP or a static configuration. Plan row N48.
// Internal to firmware/net; no guest code and no Rust code includes it.
//
// The design's radio.ipconfig(dhcp=True) and radio.ipconfig(address=...,
// prefix=..., gateway=..., dns=...) end here:
//
//   zn_ipconfig_check()   checks a static configuration without side effects.
//   zn_ipconfig_static()  checks it, then stops DHCP and applies it.
//   zn_ipconfig_dhcp()    clears the static configuration and starts DHCP.
//
// The configuration lives in the station adapter state (station.h), so it
// lasts for the session: across leave and rejoin and across a radio power
// cycle. It is never saved; the profile file keeps V1's format.
//
// A static configuration is checked completely before anything changes. A
// refused one leaves the adapter, the netif, DHCP and DNS as they were.
//
// Caller duties, all on core 0 and without the port lock held:
//
// - After a call that returns OK, keep stepping station.rs with
//   zn_station_observe(). If the last observation read UP, the next one
//   that would read UP reads NO_ADDRESS once, so station.rs advances the
//   interface epoch, and the caller hands the new epoch to
//   zn_resolver_epoch(). If it read anything else, the epoch already
//   ended there. Either way that ends lookups of
//   the old addressing and flushes the lwIP DNS cache and in-flight queries,
//   also when the address stays the same and only the DNS server changes.
// - While static, an observation reads UP once the link is associated and
//   the netif holds the static address. No DHCP lease is needed or accepted.
// - In DHCP mode the station adapter's lease rule applies unchanged: LINK_UP
//   without a lease reads NO_ADDRESS (stale GOT_IP, see station.c).

#ifndef ZENIBA_NET_IPCONFIG_H
#define ZENIBA_NET_IPCONFIG_H

#include <stdint.h>

#include "net_abi.h"
#include "station.h"

// Fields present in a zn_ipconfig_t. A static configuration needs all four.
#define ZN_IPCONFIG_HAS_ADDRESS 0x01u
#define ZN_IPCONFIG_HAS_PREFIX  0x02u
#define ZN_IPCONFIG_HAS_GATEWAY 0x04u
#define ZN_IPCONFIG_HAS_DNS     0x08u
#define ZN_IPCONFIG_HAS_ALL     0x0fu

// Accepted prefix lengths. /31 and /32 leave no gateway on the subnet that is
// not the address itself, so they are refused.
#define ZN_IPCONFIG_PREFIX_MIN 1u
#define ZN_IPCONFIG_PREFIX_MAX 30u

// Results of zn_ipconfig_check(), in the order it tests them.
#define ZN_IPCONFIG_OK          0
#define ZN_IPCONFIG_MISSING     1 // a field is not present, or unknown bits are set
#define ZN_IPCONFIG_BAD_PREFIX  2 // prefix outside 1 to 30
#define ZN_IPCONFIG_BAD_ADDRESS 3 // not a unicast host address of its subnet
#define ZN_IPCONFIG_BAD_GATEWAY 4 // not a unicast host of the subnet, or the address
#define ZN_IPCONFIG_BAD_DNS     5 // not unicast, the address, or the subnet's
                                  // network or broadcast address

// A static configuration. Addresses are the four octets in order.
typedef struct {
    uint8_t fields;     // ZN_IPCONFIG_HAS_*
    uint8_t prefix;     // netmask length
    uint8_t address[4];
    uint8_t gateway[4];
    uint8_t dns[4];
} zn_ipconfig_t;

// Checks cfg. Returns ZN_IPCONFIG_OK or the first reason it fails. NULL is
// MISSING. Unicast here means not in 0.0.0.0/8, 127.0.0.0/8 or 224.0.0.0/3
// (multicast, reserved and the limited broadcast).
int zn_ipconfig_check(const zn_ipconfig_t *cfg);

// Checks cfg and, if it passes, makes it the station's addressing. While the
// station interface exists it applies at once, under the port lock: DHCP is
// released and stopped, then the address, netmask, gateway and DNS server 0
// are set and the other DNS servers cleared. Otherwise the next join applies
// it after the radio starts. INVALID, with nothing changed, if the check
// fails.
zn_status_t zn_ipconfig_static(zn_station_t *st, const zn_ipconfig_t *cfg);

// Returns to DHCP. If a static configuration was set, clears it. While the
// station interface exists it then sets the address, netmask, gateway and
// every DNS server to zero and starts the DHCP client.
//
// OK when the client started, or when DHCP was already the mode and the
// client runs or the interface does not exist; then nothing changes, so a
// healthy lease is never disturbed. NO_SPACE when lwIP had no memory or UDP
// PCB for the client, IO for any other refusal. After a failure the
// addressing is DHCP with no client running: address, netmask, gateway and
// DNS servers stay zero, nothing reads UP and the snapshot shows DHCP off.
// Calling it again retries the start. A later join that powers the radio up
// also starts the client.
zn_status_t zn_ipconfig_dhcp(zn_station_t *st);

// For station.c: applies the stored addressing to the station netif after
// the driver created it. Call with the port lock held and the interface up.
// Does nothing in DHCP mode.
void zn_ipconfig_apply_locked(zn_station_t *st);

#endif // ZENIBA_NET_IPCONFIG_H

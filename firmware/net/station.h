// SPDX-License-Identifier: Apache-2.0
//
// Station adapter: the CYW43 and DHCP side of the station link. Plan row N22.
// Internal to firmware/net; no guest code and no Rust code includes it.
//
// firmware/src/net/station.rs (N21) decides what the radio does. This adapter
// runs its RadioAction against the pinned CYW43 driver and lwIP DHCP client
// and turns what they report into one Observation per step:
//
//   zn_station_run()      runs NONE, LEAVE, JOIN or REJOIN.
//   zn_station_observe()  reads the link, gives the reading and the refusal
//                         flag of station.rs, and fills the snapshot fields
//                         this adapter owns.
//
// The caller is core 0 network code (N15). It calls these functions without
// holding the port lock. Each function takes the lock itself around lwIP
// state and releases it before it returns. See station.c for the lock rules.

#ifndef ZENIBA_NET_STATION_H
#define ZENIBA_NET_STATION_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "cyw43.h"
#include "net_abi.h"

// What the driver reports about the link. Equal to the CYW43_LINK_* values
// and, in this order, to Reading in station.rs: Idle, Joining, NoAddress, Up,
// Failed, NotFound, Rejected.
#define ZN_STATION_IDLE        0  // not joined and not joining
#define ZN_STATION_JOINING     1  // joining
#define ZN_STATION_NO_ADDRESS  2  // associated without a fresh address
#define ZN_STATION_UP          3  // associated with a fresh DHCP address
#define ZN_STATION_FAILED      (-1) // join failed, no reason
#define ZN_STATION_NOT_FOUND   (-2) // no access point with that name
#define ZN_STATION_REJECTED    (-3) // the access point refused the join

// RadioAction in station.rs, in the same order.
#define ZN_STATION_ACTION_NONE   0
#define ZN_STATION_ACTION_LEAVE  1
#define ZN_STATION_ACTION_JOIN   2
#define ZN_STATION_ACTION_REJOIN 3

// Unanswered radio commands in a row after which the radio is silent (K08).
#define ZN_STATION_SILENT_LIMIT 3u

// The bounds the adapter checks before it touches the radio.
#define ZN_STATION_SSID_MAX 32u
#define ZN_STATION_KEY_MAX  64u

// The network to join. The caller owns the bytes. The adapter copies the
// SSID for the snapshot and passes the key to the driver only; it keeps no
// copy of the key.
typedef struct {
    const uint8_t *ssid;  // 1 to 32 bytes
    size_t ssid_length;
    const uint8_t *key;   // NULL or key_length bytes; 0 means an open network
    size_t key_length;    // 0 to 64
    const uint8_t *bssid; // NULL for any access point, else 6 bytes
    uint32_t channel;     // 0 for any channel, else the channel to join on
    uint32_t country;     // CYW43 country code, from the existing configuration
} zn_station_config_t;

// One observation, the Observation of station.rs.
typedef struct {
    int8_t reading; // ZN_STATION_*
    bool refused;   // the driver refused the join of the last run
    bool unanswered; // ... because the chip did not answer (K08)
} zn_station_observation_t;

// Adapter state. One per radio, in static storage; zero it with
// zn_station_init. Fields are private to station.c.
typedef struct {
    cyw43_t *cyw;
    uint32_t up_address; // address of the last UP reading, network order; 0 none
    bool refused;        // a refusal waits for the next observation
    bool power_save;     // the policy: 1 power saving on
    bool power_applied;  // the driver took the policy at the last join or change
    bool joined;         // a join ran and no leave since
    bool renumbered;     // ipconfig.c changed the addressing; see observe
    // The radio readings of the up link: whether they were asked for since it
    // came up, whether the driver gave them, and when (sys_now()).
    bool rssi_asked, rssi_ok, bssid_asked, bssid_ok;
    uint32_t rssi_ms, bssid_ms;
    int16_t rssi;
    uint8_t bssid[6];
    // K08: unanswered commands in a row, when the last one failed (sys_now()),
    // and whether the chip has not answered since it was powered off.
    uint8_t silent;
    bool suspect;
    bool unanswered; // the refusal that waits is a silent chip's
    uint32_t silent_ms;
    // Static IPv4 of ipconfig.c, network order. static_address 0 is DHCP.
    uint32_t static_address;
    uint32_t static_netmask;
    uint32_t static_gateway;
    uint32_t static_dns;
    uint8_t ssid_length;
    uint8_t ssid[ZN_STATION_SSID_MAX];
} zn_station_t;

// Starts with power saving off, as V1 does, DHCP addressing and nothing
// joined.
void zn_station_init(zn_station_t *st, cyw43_t *cyw);

// Runs one RadioAction. JOIN and REJOIN need cfg; NONE and LEAVE ignore it.
// Returns 0, or the negative driver error of a refused join. A refusal is
// also reported, once, by the next zn_station_observe. A failed leave is
// not an error: V1 ignores it too.
int zn_station_run(zn_station_t *st, int action, const zn_station_config_t *cfg);

// Sets the power policy. Applies it at once while the station interface is
// up and at every later join. Returns 0 or the driver error of applying it.
int zn_station_set_power_save(zn_station_t *st, bool on);

// Reads the link. If snap is not NULL, writes valid, address, netmask,
// gateway, dns, ssid, ssid_length, mac, bssid, rssi, channel, dhcp and
// power_save, and leaves the fields station.rs owns alone.
zn_station_observation_t zn_station_observe(zn_station_t *st, zn_link_snapshot_t *snap);

// The CYW43_LINK_* status for the scan adapter. Read-only: it does not move
// the observe state. CYW43_LINK_UP only with a fresh address, the same rule as
// zn_station_observe(); an up link without one reads CYW43_LINK_NOIP. Other
// readings pass through. The caller holds the port lock.
int zn_station_scan_link_locked(const zn_station_t *st);

// K08. Whether the radio stopped answering: ZN_STATION_SILENT_LIMIT commands in
// a row got no answer. With one outstanding and the link not up it asks the
// chip itself. Never while the access point is up. The caller then calls
// zn_station_mute(), retires the link and calls zn_station_power_off(). Core 0,
// outside lwIP and driver callbacks.
bool zn_station_silent(zn_station_t *st);

// With the driver down, frees what a failed bus start still holds and drives
// WL_REG_ON low, and returns true. With the driver up it does nothing. Safe to
// repeat and on a bus that was never started. Call it after anything that can
// start the bus.
bool zn_station_release_bus(cyw43_t *cyw);

// Drops the station netif's output, so that closing its connections sends
// nothing to a chip that does not answer.
void zn_station_mute(zn_station_t *st);

// Powers the chip off through cyw43_deinit() and forgets the join. The power
// policy and a static address stay. The next join starts the radio again.
void zn_station_power_off(zn_station_t *st);

// Fills the snapshot fields of zn_station_observe() without consuming
// anything: the refusal, the renumber signal and the address last reported up
// stay as they are, so the next zn_station_observe() reports them. The reading
// behind the address fields is the one that observation would give. The board
// publishes through this; only the observation consumes.
void zn_station_snapshot(zn_station_t *st, zn_link_snapshot_t *snap);

#endif // ZENIBA_NET_STATION_H

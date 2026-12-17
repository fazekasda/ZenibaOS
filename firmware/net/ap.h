// SPDX-License-Identifier: Apache-2.0
//
// Access point adapter: the CYW43 side of the hotspot. Plan row N49.
// Internal to firmware/net; no guest code and no Rust code includes it.
//
// The adapter configures, starts, observes and stops the access point
// interface of the pinned CYW43 driver:
//
//   zn_ap_check()     validates a configuration without touching the radio,
//                     so a caller can reject it while staging.
//   zn_ap_start()     writes the whole configuration to the driver, then
//                     activates the interface and checks what the driver did.
//   zn_ap_observe()   reads the interface and fills the snapshot fields this
//                     adapter owns.
//   zn_ap_stations()  lists the MAC addresses of associated stations.
//   zn_ap_stop()      deactivates the interface and wipes the key.
//
// The DHCP server (N50), the radio claim (N47) and the mode switch (N51) are
// other rows. The caller is core 0 network code. It calls these functions
// without holding the port lock; each takes the lock itself and releases it
// before it returns. See ap.c for the driver behaviour these rules rest on.

#ifndef ZENIBA_NET_AP_H
#define ZENIBA_NET_AP_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "cyw43.h"
#include "net_abi.h"

// Results. Every failure leaves the access point inactive.
#define ZN_AP_OK       0
#define ZN_AP_INVALID  (-1) // the configuration is refused; the radio was not touched
#define ZN_AP_BUSY     (-2) // the station or access point interface is already up
#define ZN_AP_DRIVER   (-3) // the driver did not bring the interface up, or down
#define ZN_AP_ADDRESS  (-4) // the interface came up without 192.168.4.1/24
#define ZN_AP_INACTIVE (-5) // zn_ap_stations without an active access point

// Bounds of a configuration.
#define ZN_AP_SSID_MAX    32u
#define ZN_AP_KEY_MIN     8u  // printable ASCII passphrase, WPA2 PSK
#define ZN_AP_KEY_MAX     63u // 64 hex digits (a raw PSK) are not accepted yet
#define ZN_AP_CHANNEL_MIN 1u
#define ZN_AP_CHANNEL_MAX 13u

// The address the interface must have once up, in host order.
#define ZN_AP_ADDRESS_HOST 0xC0A80401u // 192.168.4.1
#define ZN_AP_NETMASK_HOST 0xFFFFFF00u // 255.255.255.0

// The access point to start. The caller owns the bytes. The adapter copies
// the SSID for the snapshot and passes the key to the driver only.
//
// key == NULL means no password was supplied: an open access point. Any
// non-NULL key is a supplied password and must be valid, so an explicit
// empty password is refused and never opens the access point.
typedef struct {
    const uint8_t *ssid; // 1 to 32 bytes, any values
    size_t ssid_length;
    const uint8_t *key;  // NULL for open, else key_length bytes
    size_t key_length;   // 8 to 63 printable ASCII bytes (0x20 to 0x7e)
    uint32_t channel;    // 1 to 13; the country check belongs to the caller
    uint32_t country;    // CYW43 country code, from the existing configuration
} zn_ap_config_t;

// Adapter state. One per radio, in static storage; zero it with zn_ap_init.
// Fields are private to ap.c.
typedef struct {
    cyw43_t *cyw;
    bool active;          // started and not stopped since
    bool protected_mode;  // started with a key
    uint8_t channel;
    uint8_t ssid_length;
    uint8_t ssid[ZN_AP_SSID_MAX];
    int max_stations;     // the firmware's limit read after start; 0 unknown
} zn_ap_t;

void zn_ap_init(zn_ap_t *ap, cyw43_t *cyw);

// ZN_AP_OK or ZN_AP_INVALID. Reads only cfg.
int zn_ap_check(const zn_ap_config_t *cfg);

// Configures, then activates. Refuses an invalid configuration before any
// driver call, and refuses while the station or access point interface is
// up: the driver keeps the old settings of an access point that is already
// up, and station plus access point is outside the feature set. On a driver
// or address failure the interface is taken down again and the key wiped.
int zn_ap_start(zn_ap_t *ap, const zn_ap_config_t *cfg);

// Deactivates and wipes the key from the driver. ZN_AP_DRIVER if the
// interface bit or netif survives; the caller then uses the recovery path.
// Safe to call when nothing is active.
int zn_ap_stop(zn_ap_t *ap);

// True while the interface bit is set and the netif is up with
// 192.168.4.1/24. If snap is not NULL, writes valid, address, netmask, ssid,
// ssid_length, mac and channel, clears gateway, dns, bssid and rssi (the
// access point forwards nothing and offers no default route), and leaves
// mode, phase, cause, dhcp, power_save and the epoch alone.
bool zn_ap_observe(zn_ap_t *ap, zn_link_snapshot_t *snap);

// Fills up to capacity MACs (6 bytes each) of associated stations and
// returns how many, or ZN_AP_INACTIVE. Association count only: DHCP leases
// are a separate counter (N50).
int zn_ap_stations(zn_ap_t *ap, uint8_t *macs, int capacity);

// The firmware's association limit read at start, or 0 if unknown. The
// pinned driver reads "maxassoc"; its value on the retail module is
// hardware evidence (H02), not something a host test can know.
int zn_ap_max_stations(const zn_ap_t *ap);

#endif // ZENIBA_NET_AP_H

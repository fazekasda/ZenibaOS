// SPDX-License-Identifier: Apache-2.0
//
// mDNS and DNS-SD publication (plan row N74). Internal to firmware/net: no
// guest code and no Rust code includes it, and nothing here is part of the
// ABI in net_abi.h. Design "Discovery" in docs/network-design.md.
//
// This module only drives the lwIP mDNS responder that the port already
// started (mdns_resp_init in the port's main, mdns_resp_add_netif with the
// system host name when the interface comes up). It starts no second
// responder, opens no UDP PCB, joins no group and sends no packet of its own;
// lwIP probes, announces and answers. Browse and resolve are N75.
//
// What it adds to the responder:
//
//   host name    zn_mdns_hostname() renames the interface's mDNS host name to
//                a validated label for one owner, and restores the system
//                default (the name passed to zn_mdns_init) when the owner
//                lets go.
//   one service  zn_mdns_advertise() registers one DNS-SD service for one
//                live N54 listener: the owner is the listener's identity,
//                the port comes from the listener's info, and the instance
//                name, type and TXT come from the caller. One service per
//                table, since the device pin has MDNS_MAX_SERVICES 1; a
//                second advertise reports NO_SPACE.
//   collisions   lwIP reports a host name or service name conflict through
//                one global name-result callback; zn_mdns_init registers it.
//                On a conflict the name gets "-2", "-3" ... "-9" appended
//                (ZN_MDNS_RENAMES tries) and lwIP probes again. After the
//                last try the entry ends FAILED, the service is removed and
//                the owner reads the state with zn_mdns_info(). The name
//                lwIP uses after a rename is in the info. The default
//                (unowned) host name is renamed the same way.
//   withdrawal   zn_mdns_withdraw() removes the service, zn_mdns_release()
//                the service and host name of one owner, zn_mdns_interface()
//                everything of an older interface epoch (link down, address
//                change) and zn_mdns_reset() everything of an older VM epoch.
//                A netif this module added is removed again with its last
//                use. The lwIP pin has no goodbye record (TTL 0): peers drop
//                the records when their TTL expires. Nothing stays registered.
//
// Publish only by explicit request. Nothing is advertised at init or when an
// interface comes up. The module reads no profile, IPC, settings or wearer
// data, and no host name is derived from any of them; every name comes from
// the explicit call.
//
// Bounds. Host name and instance name: 1 to ZN_MDNS_NAME_MAX printable ASCII
// characters (0x20 to 0x7e, no '.', no leading or trailing space); a host
// name is letters, digits and '-', not starting or ending with '-'. Service
// type: '_' and 1 to 14 lower case letters, digits or '-'. TXT: DNS-SD wire
// form (length-prefixed strings) of at most ZN_MDNS_TXT_ITEMS items and
// ZN_MDNS_TXT_BYTES bytes in all; each item content is 1 to
// ZN_MDNS_TXT_ITEM_MAX bytes (lwIP stores one item per 63-byte label), "key"
// or "key=value", key 1 to 9 characters from 0x20 to 0x7e without '=', no
// duplicate key (any case), value bytes 0x20 to 0x7e or 0x80 to 0xff. An empty
// TXT is allowed.
//
// Netif lifetime. A record keeps the netif index. When the netif is gone at
// withdrawal time nothing is called into lwIP. Caller duty, as for N53:
// advance the interface epoch and call zn_mdns_interface() before a netif of
// the same index can come back. Caller duty with N54: call zn_mdns_release()
// with the listener's identity when the listener closes or ends, in the same
// step.
//
// Locks. Every function runs on core 0 with the port (lwIP) lock held, the
// same context as the responder's callbacks. signal is called from inside
// lwIP callbacks and from the functions above; it may only record the event
// (zn_step_port_signal of N15). One table per stack: init registers it with
// the responder.
#ifndef ZENIBA_NET_MDNS_PUBLISH_H
#define ZENIBA_NET_MDNS_PUBLISH_H

#include <stdint.h>

#include "lwip/netif.h"
#include "net_abi.h"
#include "tcp_listen.h"

// Longest host or instance name accepted. lwIP labels hold 63; the rest is
// room for the collision suffix.
#define ZN_MDNS_NAME_MAX 60u
// Longest service type, with its underscore.
#define ZN_MDNS_TYPE_MAX 15u
// Collision renames before an entry fails: "-2" to "-9".
#define ZN_MDNS_RENAMES 8u
#define ZN_MDNS_TXT_ITEMS 4u
#define ZN_MDNS_TXT_BYTES 128u
#define ZN_MDNS_TXT_ITEM_MAX 63u
#define ZN_MDNS_KEY_MAX 9u

// State of the host name and of the service.
#define ZN_MDNS_FREE    0
#define ZN_MDNS_PROBING 1 // registered; lwIP is probing or has not reported yet
#define ZN_MDNS_ACTIVE  2 // lwIP finished probing without a conflict
#define ZN_MDNS_FAILED  3 // every rename conflicted; removed from lwIP

// Signal flags.
#define ZN_MDNS_SIGNAL_ACTIVE    1u // probing finished
#define ZN_MDNS_SIGNAL_RENAMED   2u // a conflict changed a name
#define ZN_MDNS_SIGNAL_FAILED    4u // a name ran out of renames
#define ZN_MDNS_SIGNAL_WITHDRAWN 8u // removed by an interface epoch, reset or lost netif

// Read by zn_mdns_info.
typedef struct {
    uint8_t service_state; // ZN_MDNS_*
    uint8_t host_state;    // ZN_MDNS_*; FREE when the owner holds no host name
    uint8_t service_renames;
    uint8_t host_renames;
    uint16_t port; // host order
    uint16_t reserved;
    char instance[ZN_MDNS_NAME_MAX + 3]; // name lwIP uses now
    char host[ZN_MDNS_NAME_MAX + 3];     // host name lwIP uses now
} zn_mdns_info_t;

// Private to mdns_publish.c; tests may read it.
typedef struct {
    uint8_t used;
    uint8_t state;
    uint8_t renames;
    uint8_t netif_index;
    int8_t lwip_slot; // lwIP service slot
    uint8_t type_len;
    uint8_t txt_len;
    uint8_t reserved;
    uint16_t port;
    uint32_t interface_epoch;
    zn_identity_t owner;
    char base[ZN_MDNS_NAME_MAX + 1];
    char name[ZN_MDNS_NAME_MAX + 3];
    char type[ZN_MDNS_TYPE_MAX + 1];
    uint8_t txt[ZN_MDNS_TXT_BYTES];
} zn_mdns_service_t;

typedef struct {
    uint8_t valid;       // a netif is tracked
    uint8_t owned;       // owner holds the name; else lwIP has the default
    uint8_t state;
    uint8_t renames;
    uint8_t netif_index;
    uint8_t added;       // this module added the netif to the responder
    uint16_t reserved;
    uint32_t interface_epoch;
    zn_identity_t owner;
    char base[ZN_MDNS_NAME_MAX + 1];
    char name[ZN_MDNS_NAME_MAX + 3];
} zn_mdns_host_t;

typedef struct {
    uint32_t advertised;  // services lwIP accepted
    uint32_t withdrawn;   // services removed by this module
    uint32_t renamed;     // collision renames, host and service
    uint32_t failed;      // names that ran out of renames
    uint32_t added_netif; // mdns_resp_add_netif calls that succeeded
    uint32_t removed_netif;
    uint32_t late;        // callbacks for nothing this table tracks
} zn_mdns_stats_t;

typedef struct {
    void (*signal)(void *ctx, uint16_t index, uint32_t generation, uint32_t flags);
    void *ctx;
    char default_host[ZN_MDNS_NAME_MAX + 1];
    zn_mdns_host_t host;
    zn_mdns_service_t service;
    zn_mdns_stats_t stats;
} zn_mdns_t;

// default_host is the host name the port gave the responder (also the name
// used when this module has to add the netif). INVALID without t or signal,
// or for a name that is not a valid host name. Registers t with lwIP's name
// result callback.
zn_status_t zn_mdns_init(zn_mdns_t *t, const char *default_host,
                         void (*signal)(void *, uint16_t, uint32_t, uint32_t), void *ctx);

// Gives the interface the mDNS host name name for the owner id. NULL name
// returns to the default. id is from interface_epoch, the current one.
// INVALID: NULL arguments, bad name, no netif or one without an address.
// STALE: id from another epoch. BUSY: another owner holds the host name.
// NO_SPACE: lwIP has no memory to add the netif.
zn_status_t zn_mdns_hostname(zn_mdns_t *t, const zn_identity_t *id, uint32_t interface_epoch,
                             uint8_t netif_index, const char *name);

// Registers one service for the listener id names; listener is what
// zn_tcp_listen_info returned for id. instance is the instance name, type
// the service type such as "_http" (TCP only), txt the wire-form TXT or NULL.
// INVALID: NULL arguments, bad names or TXT, a listener address that is not
//   the netif's address.
// STALE: id from another epoch, or the listener is not OPEN.
// BUSY: id already advertises. NO_SPACE: the one service slot is taken, or
//   lwIP has no memory. Nothing stays registered on an error.
zn_status_t zn_mdns_advertise(zn_mdns_t *t, const zn_identity_t *id, uint32_t interface_epoch,
                              uint8_t netif_index, const zn_tcp_listen_info_t *listener,
                              const char *instance, const char *type, const uint8_t *txt,
                              uint32_t txt_len);

// Removes the service of id. STALE when id has none.
zn_status_t zn_mdns_withdraw(zn_mdns_t *t, const zn_identity_t *id);

// Removes the service and the host name of id. Returns how many of the two
// it removed.
uint32_t zn_mdns_release(zn_mdns_t *t, const zn_identity_t *id);

// Removes the service and host name of an older interface epoch. Returns how
// many.
uint32_t zn_mdns_interface(zn_mdns_t *t, uint32_t interface_epoch);

// Removes the service and host name of an older VM epoch. Returns how many.
uint32_t zn_mdns_reset(zn_mdns_t *t, uint32_t vm_epoch);

// STALE when id owns neither a service nor a host name.
zn_status_t zn_mdns_info(const zn_mdns_t *t, const zn_identity_t *id, zn_mdns_info_t *out);

// The name result handler registered with lwIP by zn_mdns_init. Public so a
// test can call it.
void zn_mdns_name_result(struct netif *netif, uint8_t result, int8_t slot);

#endif // ZENIBA_NET_MDNS_PUBLISH_H

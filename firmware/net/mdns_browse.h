// SPDX-License-Identifier: Apache-2.0
//
// mDNS and DNS-SD browsing (plan row N75). Internal to firmware/net: no guest
// code and no Rust code includes it, and nothing here is part of the ABI in
// net_abi.h. Design "Discovery" in docs/network-design.md.
//
// This module drives the lwIP mDNS search API (LWIP_MDNS_SEARCH) of the
// responder the port already started. It starts no second responder, opens no
// UDP PCB, joins no group and sends no packet of its own; lwIP sends the
// queries and receives the responses. The N75 host check applies the N74
// pending-question patch and the N75 search patch to a copy of the pin: a
// named service search asks ANY at the instance name, a host search asks A,
// and an answer is matched per record so a query started from a callback can
// match a later record in the same packet. No image applies them yet.
//
// What it adds to discovery:
//
//   browse       zn_mdns_browse_start() starts one browse for one service
//                type (validated like N74: '_' and 1 to 14 lower case
//                letters, digits or '-') and one owner. The owner is the
//                identity of the live resource that asked for it. One browse
//                per owner; at most ZN_MDNS_BROWSE_MAX concurrent browses
//                (the pin's default MDNS_MAX_REQUESTS is 2). A second owner
//                when the table is full gets NO_SPACE, the same owner BUSY.
//   resolution   PTR answers add an instance to a bounded table of
//                ZN_MDNS_BROWSE_ENTRIES (8). Each instance gets an ANY query
//                at its instance name (SRV and TXT) and, from SRV, an A query
//                for its host label. A record stays in the entry: host label,
//                port, bounded wire-form TXT and IPv4 address. Repeated
//                answers update the same entry in place and leave the visible
//                snapshot and its sequence unchanged when the data did not
//                change. A full instance table refuses the new instance,
//                increments the overflow count and signals OVERFLOW; it never
//                overwrites an entry.
//   expiry       Every record has its own TTL deadline. PTR expiry or a PTR
//                TTL 0 goodbye removes the entry. SRV, TXT and A expiry (or a
//                TTL 0 goodbye of that record) clears that record and its A
//                data; the PTR entry stays until PTR expires. A timer fires
//                at most once a second while a browse is live for expiry,
//                deferred query retries and the address check.
//   cancel       zn_mdns_browse_cancel() removes the owner's browse, stops
//                every lwIP search of it and disarms the timer when no browse
//                remains. No callback or timer stays behind.
//   invalidation zn_mdns_browse_interface() removes browses of an older
//                interface epoch, zn_mdns_browse_reset() those of an older VM
//                epoch. A changed or removed netif IPv4 address invalidates
//                every browse on that netif (checked on each entry point and
//                by the timer). Interface and address invalidation stops
//                searches, clears results and signals INVALIDATED; VM reset
//                stops searches and clears results without a signal.
//   results      zn_mdns_browse_snapshot() copies the bounded table and its
//                sequence number; zn_mdns_browse_info() and
//                zn_mdns_browse_get() are the count/index iteration form.
//                sequence increments on every visible change of the snapshot
//                (entry added, changed, removed, or overflow count changed).
//
// Received names, TXT and addresses are validated and bounded before they
// enter the table. Malformed or oversized records are counted and ignored;
// nothing outside the fixed tables is allocated.
//
// Locks. Every function runs on core 0 with the port (lwIP) lock held, the
// same context as the responder's callbacks. signal is called from inside
// lwIP callbacks, timers and the functions above; it may only record the
// event (zn_step_port_signal of N15).
#ifndef ZENIBA_NET_MDNS_BROWSE_H
#define ZENIBA_NET_MDNS_BROWSE_H

#include <stdint.h>

#include "lwip/netif.h"
#include "net_abi.h"

// Most instances collected by one browse. Named constant so a caller can see
// the bound; a ninth instance is refused with the overflow count.
#define ZN_MDNS_BROWSE_ENTRIES 8u
// Most concurrent browses in one table. The lwIP pin's default
// MDNS_MAX_REQUESTS is 2; the host check raises it for resolution requests.
#define ZN_MDNS_BROWSE_MAX 2u
// Longest received instance and host label stored (DNS label limit).
#define ZN_MDNS_BROWSE_NAME_MAX 63u
#define ZN_MDNS_BROWSE_HOST_MAX 63u
// Service type bound, same as N74.
#define ZN_MDNS_BROWSE_TYPE_MAX 15u
// TXT bounds, same as N74: at most 4 items, 128 bytes all, 63 bytes an item.
#define ZN_MDNS_BROWSE_TXT_ITEMS 4u
#define ZN_MDNS_BROWSE_TXT_BYTES 128u
#define ZN_MDNS_BROWSE_TXT_ITEM_MAX 63u
#define ZN_MDNS_BROWSE_KEY_MAX 9u
// Timer tick in milliseconds while a browse is live.
#define ZN_MDNS_BROWSE_TICK_MS 1000u

// Signal flags.
#define ZN_MDNS_BROWSE_SIGNAL_ADDED       1u // an instance entered the table
#define ZN_MDNS_BROWSE_SIGNAL_CHANGED     2u // visible data of an entry changed
#define ZN_MDNS_BROWSE_SIGNAL_REMOVED     4u // an entry expired or said goodbye
#define ZN_MDNS_BROWSE_SIGNAL_OVERFLOW    8u // an instance was refused, table full
#define ZN_MDNS_BROWSE_SIGNAL_INVALIDATED 16u // epoch, address or netif change
#define ZN_MDNS_BROWSE_SIGNAL_CANCELLED   32u // owner stopped its browse

// One resolved instance, as copied into a snapshot or iteration result.
typedef struct {
    char instance[ZN_MDNS_BROWSE_NAME_MAX + 1];
    char host[ZN_MDNS_BROWSE_HOST_MAX + 1];
    uint8_t txt[ZN_MDNS_BROWSE_TXT_BYTES];
    uint8_t txt_len; // wire-form bytes; 0 when has_txt is 0
    uint8_t has_srv; // host and port are valid
    uint8_t has_txt; // txt_len and txt are valid
    uint8_t has_a;   // address is valid
    uint16_t port;   // host order
    uint16_t reserved;
    uint32_t address; // IPv4 in network byte order (ip4_addr_get_u32)
} zn_mdns_browse_result_t;

typedef struct {
    uint32_t sequence; // changes on every visible snapshot change
    uint32_t overflow; // PTR answers refused because the table was full
    uint8_t count;     // live entries, 0 to ZN_MDNS_BROWSE_ENTRIES
    uint8_t state;     // 1 when a browse of this owner is live
    uint8_t reserved[2];
    zn_mdns_browse_result_t entries[ZN_MDNS_BROWSE_ENTRIES];
} zn_mdns_browse_snapshot_t;

typedef struct {
    uint32_t sequence;
    uint32_t overflow;
    uint8_t count;
    uint8_t state;
    uint8_t reserved[2];
} zn_mdns_browse_info_t;

typedef struct {
    uint32_t started;     // browses started
    uint32_t cancelled;   // explicit cancels
    uint32_t invalidated; // epoch, address or reset removals
    uint32_t added;       // entries added
    uint32_t changed;     // visible entry changes
    uint32_t removed;     // entries expired, said goodbye or invalidated
    uint32_t overflow;    // PTR answers refused, table full
    uint32_t malformed;   // malformed or oversized records ignored
    uint32_t late;        // callbacks for nothing this table tracks
} zn_mdns_browse_stats_t;

// Private to mdns_browse.c; tests may read it.
typedef struct {
    uint8_t used;
    uint8_t has_srv;
    uint8_t has_txt;
    uint8_t has_a;
    uint8_t txt_len;
    uint8_t reserved;
    int8_t resolve_req; // lwIP search slot of the instance ANY query, or -1
    int8_t a_req;       // lwIP search slot of the host A query, or -1
    uint16_t port;
    uint32_t address;
    uint32_t ptr_deadline;
    uint32_t srv_deadline;
    uint32_t txt_deadline;
    uint32_t a_deadline;
    char instance[ZN_MDNS_BROWSE_NAME_MAX + 1];
    char host[ZN_MDNS_BROWSE_HOST_MAX + 1];
    uint8_t txt[ZN_MDNS_BROWSE_TXT_BYTES];
} zn_mdns_browse_entry_t;

typedef struct {
    struct zn_mdns_browse *table;
    zn_identity_t owner;
    uint32_t interface_epoch;
    uint32_t address;  // netif IPv4 address when the browse started
    uint32_t sequence; // visible change counter
    uint32_t overflow; // refused PTR answers
    int8_t ptr_req;    // lwIP search slot of the PTR browse, or -1
    uint8_t used;
    uint8_t netif_index;
    uint8_t type_len;
    uint8_t reserved[3];
    char type[ZN_MDNS_BROWSE_TYPE_MAX + 1];
    zn_mdns_browse_entry_t entries[ZN_MDNS_BROWSE_ENTRIES];
} zn_mdns_browse_slot_t;

typedef struct zn_mdns_browse {
    void (*signal)(void *ctx, uint16_t index, uint32_t generation, uint32_t flags);
    void *ctx;
    uint8_t timer_armed;
    uint8_t reserved[3];
    zn_mdns_browse_slot_t browses[ZN_MDNS_BROWSE_MAX];
    zn_mdns_browse_stats_t stats;
} zn_mdns_browse_t;

// Initialises the table and registers the signal callback. INVALID without t
// or signal. Nothing is browsed until a caller asks.
zn_status_t zn_mdns_browse_init(zn_mdns_browse_t *t,
                                void (*signal)(void *, uint16_t, uint32_t, uint32_t),
                                void *ctx);

// Starts a browse of service type (e.g. "_http", TCP) for owner id. id is
// from interface_epoch, the current one. INVALID: NULL arguments, bad type,
// no netif or one without an IPv4 address. STALE: id from another epoch.
// BUSY: id already has a browse. NO_SPACE: the browse table or lwIP has no
// room. Nothing stays active on an error.
zn_status_t zn_mdns_browse_start(zn_mdns_browse_t *t, const zn_identity_t *id,
                                 uint32_t interface_epoch, uint8_t netif_index,
                                 const char *type);

// Cancels the browse of id, stops its lwIP searches and disarms the timer
// when no browse remains. STALE when id has no browse.
zn_status_t zn_mdns_browse_cancel(zn_mdns_browse_t *t, const zn_identity_t *id);

// Invalidates every browse of an older interface epoch and every browse whose
// netif address changed or disappeared. Returns how many it removed.
uint32_t zn_mdns_browse_interface(zn_mdns_browse_t *t, uint32_t interface_epoch);

// Invalidates every browse of an older VM epoch, stopping its searches and
// clearing its results without signalling. Returns how many.
uint32_t zn_mdns_browse_reset(zn_mdns_browse_t *t, uint32_t vm_epoch);

// Copies the bounded result table of id. STALE when id has no browse.
zn_status_t zn_mdns_browse_snapshot(zn_mdns_browse_t *t, const zn_identity_t *id,
                                    zn_mdns_browse_snapshot_t *out);

// Iteration form: count, sequence and overflow of id's browse. STALE when id
// has no browse.
zn_status_t zn_mdns_browse_info(zn_mdns_browse_t *t, const zn_identity_t *id,
                                zn_mdns_browse_info_t *out);

// Iteration form: copies entry index (0 to count - 1). STALE when id has no
// browse. INVALID when out is NULL or index is past the table.
zn_status_t zn_mdns_browse_get(zn_mdns_browse_t *t, const zn_identity_t *id,
                               uint8_t index, zn_mdns_browse_result_t *out);

#endif // ZENIBA_NET_MDNS_BROWSE_H

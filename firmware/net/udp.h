// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP UDP endpoints (plan row N27). Internal to firmware/net: no guest
// code and no Rust code includes it, and nothing here is part of the ABI in
// net_abi.h. Design "UDP and IP" and "Memory" in docs/network-design.md.
//
// A fixed table of ZN_UDP_ENDPOINTS entries. Each entry belongs to one
// resource (a zn_identity_t) and owns one lwIP UDP PCB plus a ring of
// ZN_UDP_QUEUED received datagrams in its own storage:
//
//   zn_udp_open()       udp_new and udp_bind; port 0 picks an ephemeral port.
//   zn_udp_connect()    fixes the remote address and port.
//   zn_udp_send()       one datagram, to an address or to the connected peer.
//   zn_udp_recv()       takes the oldest queued datagram.
//   zn_udp_interface()  ends every entry of an older interface epoch.
//   zn_udp_reset()      ends every entry of an older VM epoch and frees it.
//   zn_udp_close()      frees an entry (owner close).
//
// Receive. The recv callback copies the payload into the ring and frees the
// pbuf before it returns, on every path, so lwIP never holds a pbuf for an
// endpoint. Packet boundaries stay: one callback is one ring slot. A
// zero-length datagram is data and takes a slot. A payload longer than
// ZN_UDP_DATAGRAM_MAX keeps its first ZN_UDP_DATAGRAM_MAX bytes and its full
// size; zn_udp_recv reports both, so truncation is visible. A caller buffer
// shorter than the datagram gets a prefix, the same report, and the rest of
// the datagram is discarded. When the ring is full the new datagram is
// dropped and counted; the queued ones stay.
//
// Source validation. A datagram is dropped and counted when its source port
// is 0, its source address is 0, broadcast or multicast, or, on a connected
// endpoint, its source is not the connected peer. A datagram sent to a
// broadcast address is dropped unless the endpoint opted in with
// ZN_UDP_BROADCAST, and one sent to a multicast group is dropped unless
// zn_udp_multicast() opted it in (groups: multicast.h, N53). Sending to a
// broadcast or multicast address without the opt-in is INVALID.
//
// Identity. The lwIP callback argument is a token (entry number and a
// table-wide counter), not a pointer. A callback whose token is not the live
// entry's frees the pbuf and changes nothing. Every call names the resource
// by its full identity; any other identity is STALE. An entry that ended
// (interface epoch moved on) keeps its identity, refuses work with
// CANCELLED, holds no PCB and no datagrams, and is freed by zn_udp_close.
//
// Locks. Every function runs on core 0 with the port (lwIP) lock held, the
// same context as the lwIP callbacks. signal is called with that lock held,
// from the recv callback and from zn_udp_interface; it may only record the
// event (zn_step_port_signal of N15). One table per stack: init registers
// the table the callbacks resolve tokens against.
#ifndef ZENIBA_NET_UDP_H
#define ZENIBA_NET_UDP_H

#include <stddef.h>
#include <stdint.h>

#include "lwip/udp.h"
#include "net_abi.h"

// Endpoints for system and guest use together. The design offers up to two
// guest endpoints beside system demand; N81 decides the numbers.
#define ZN_UDP_ENDPOINTS 4u
// Datagrams queued per endpoint and the payload kept of each (design
// "Memory": two 1,200-byte packets per UDP endpoint).
#define ZN_UDP_QUEUED 2u
#define ZN_UDP_DATAGRAM_MAX 1200u

// zn_udp_open flags.
#define ZN_UDP_BROADCAST 1u // send to and receive from broadcast addresses
// Entry flag set by zn_udp_multicast(), never accepted by zn_udp_open.
#define ZN_UDP_MULTICAST 2u

// Entry states.
#define ZN_UDP_FREE  0
#define ZN_UDP_OPEN  1
#define ZN_UDP_ENDED 2

// Signal flags.
#define ZN_UDP_SIGNAL_READABLE 1u // a datagram was queued
#define ZN_UDP_SIGNAL_ENDED    2u // the entry ended (interface epoch)

// What zn_udp_recv took.
typedef struct {
    uint32_t address; // source IPv4 address, network order
    uint16_t port;    // source port, host order
    uint16_t length;  // bytes copied to the caller
    uint16_t size;    // payload size on the wire
    uint8_t truncated; // 1 when length < size
    uint8_t reserved;
} zn_udp_meta_t;

// Counts per entry, from open.
typedef struct {
    uint32_t received;      // datagrams queued
    uint32_t taken;         // datagrams taken by zn_udp_recv
    uint32_t sent;          // datagrams lwIP accepted
    uint32_t dropped_full;  // ring full
    uint32_t dropped_source; // failed source validation
    uint32_t dropped_dest;  // broadcast or multicast without its opt-in
    uint32_t truncated;     // longer than ZN_UDP_DATAGRAM_MAX on arrival
    uint32_t send_refused;  // sends lwIP or pbuf allocation refused
} zn_udp_stats_t;

typedef struct {
    uint16_t size;   // payload size on the wire
    uint16_t length; // bytes kept, at most ZN_UDP_DATAGRAM_MAX
    uint16_t port;
    uint16_t reserved;
    uint32_t address;
    uint8_t data[ZN_UDP_DATAGRAM_MAX];
} zn_udp_slot_t;

// One entry. Private to udp.c; tests may read it.
typedef struct {
    zn_identity_t identity;
    struct udp_pcb *pcb; // owned while OPEN, else NULL
    uint32_t token;      // lwIP callback argument; 0 when free
    uint32_t remote_address; // network order; 0 when not connected
    uint16_t remote_port;
    uint8_t state;       // ZN_UDP_*
    uint8_t flags;       // ZN_UDP_BROADCAST, ZN_UDP_MULTICAST
    uint8_t head, count; // ring
    zn_udp_stats_t stats;
    zn_udp_slot_t ring[ZN_UDP_QUEUED];
} zn_udp_entry_t;

typedef struct {
    // Records an event for a resource index; generation is the identity
    // sequence.
    void (*signal)(void *ctx, uint16_t index, uint32_t generation, uint32_t flags);
    void *ctx;
    uint32_t counter; // token counter, 24 bits
    uint32_t late;    // callbacks with a stale token
    zn_udp_entry_t entries[ZN_UDP_ENDPOINTS];
} zn_udp_t;

// INVALID without signal.
zn_status_t zn_udp_init(zn_udp_t *t, void (*signal)(void *, uint16_t, uint32_t, uint32_t),
                        void *ctx);

// Opens an endpoint bound to any local address and local_port (0 for an
// ephemeral port). interface_epoch is the current one; an identity from
// another epoch is STALE. INVALID for a bad identity or unknown flags; BUSY
// when the identity's index already holds an entry or the port is taken;
// NO_SPACE when every entry is used or lwIP has no PCB. On error nothing
// stays allocated.
zn_status_t zn_udp_open(zn_udp_t *t, const zn_identity_t *id, uint32_t interface_epoch,
                        uint16_t local_port, uint32_t flags);

// The bound local port (host order), or 0 for a STALE or ended identity.
uint16_t zn_udp_local_port(const zn_udp_t *t, const zn_identity_t *id);

// Fixes the remote peer. INVALID for address 0, port 0, multicast (also
// after zn_udp_multicast), or broadcast without the opt-in. Queued
// datagrams stay.
zn_status_t zn_udp_connect(zn_udp_t *t, const zn_identity_t *id, uint32_t address,
                           uint16_t port);

// Sends one datagram of 0 to ZN_UDP_DATAGRAM_MAX bytes. address 0 means the
// connected peer (INVALID when not connected). INVALID for port 0, a
// multicast address, broadcast without the opt-in or an oversize payload;
// NO_SPACE when no pbuf or lwIP memory is free; IO when lwIP finds no route
// or the netif fails. Nothing stays allocated on any path.
zn_status_t zn_udp_send(zn_udp_t *t, const zn_identity_t *id, uint32_t address, uint16_t port,
                        const void *data, size_t length);

// Takes the oldest datagram, copying at most capacity bytes. WOULD_BLOCK
// when none is queued. buf may be NULL when capacity is 0.
zn_status_t zn_udp_recv(zn_udp_t *t, const zn_identity_t *id, void *buf, size_t capacity,
                        zn_udp_meta_t *meta);

// Opts the endpoint in to multicast (N53): it may send to a group, and it
// takes datagrams sent to any group joined on the receiving netif (see
// multicast.h). ttl (0 to 255) is the IP TTL of its multicast sends;
// unicast and broadcast keep the PCB TTL. netif_index picks the netif for
// multicast sends, 0 for lwIP's route. Calling it again replaces both.
// STALE or CANCELLED as for send; INVALID for ttl or netif_index above 255,
// a netif_index with no netif, or an lwIP build without
// LWIP_MULTICAST_TX_OPTIONS.
zn_status_t zn_udp_multicast(zn_udp_t *t, const zn_identity_t *id, uint32_t ttl,
                             uint32_t netif_index);

// Queued datagrams, or 0 for a STALE or ended identity.
uint32_t zn_udp_pending(const zn_udp_t *t, const zn_identity_t *id);

// OK or STALE.
zn_status_t zn_udp_stats(const zn_udp_t *t, const zn_identity_t *id, zn_udp_stats_t *out);

// Ends every open entry not from interface_epoch: removes its PCB, drops
// its datagrams and signals ENDED once. Returns how many.
uint32_t zn_udp_interface(zn_udp_t *t, uint32_t interface_epoch);

// Removes and frees every entry not from vm_epoch, without a signal.
// Returns how many were used.
uint32_t zn_udp_reset(zn_udp_t *t, uint32_t vm_epoch);

// Frees an entry, open or ended. STALE for another identity.
zn_status_t zn_udp_close(zn_udp_t *t, const zn_identity_t *id);

#endif // ZENIBA_NET_UDP_H

// SPDX-License-Identifier: Apache-2.0
//
// IPv4 multicast group membership (plan row N53). Internal to firmware/net:
// no guest code and no Rust code includes it, and nothing here is part of
// the ABI in net_abi.h. Design "UDP and IP" in docs/network-design.md.
//
// Two fixed tables. A group record is one lwIP join: an IPv4 group on one
// netif, for one interface epoch, with a count of the memberships that use
// it. A membership is one owner (a zn_identity_t, normally the owner's UDP
// endpoint) in one group record:
//
//   zn_mcast_join()       adds a membership; the first one of a record
//                         calls igmp_joingroup_netif.
//   zn_mcast_leave()      removes one membership; the last one of a record
//                         calls igmp_leavegroup_netif.
//   zn_mcast_release()    removes every membership of an owner (owner stop
//                         or endpoint close).
//   zn_mcast_interface()  leaves every record of an older interface epoch
//                         (link down, address change) and drops its
//                         memberships.
//   zn_mcast_reset()      removes every membership of an older VM epoch.
//
// lwIP counts uses of a group itself (struct igmp_group.use), and the mDNS
// responder holds its own use of 224.0.0.251. This table adds exactly one
// lwIP use per record and removes exactly that one, so a guest leave never
// takes the group away from mDNS or from a record of another epoch.
//
// Receiving. lwIP accepts a multicast datagram on a netif when any user
// joined the group there, and hands it to the UDP PCB bound to the
// destination port. An N27 endpoint takes it only after zn_udp_multicast()
// opted it in, as with broadcast. As on Linux, an opted-in endpoint receives
// every joined group on its port, not only groups its owner joined. TTL and
// the outgoing netif are per endpoint, set by zn_udp_multicast().
//
// Netif lifetime. A record keeps the netif index. When the netif is gone at
// leave time, lwIP already freed its groups (netif_remove calls igmp_stop),
// so nothing is called and the leave is counted as skipped. Caller duty:
// advance the interface epoch and call zn_mcast_interface() before a netif
// of the same index can come back, or a later leave could remove a use
// held by someone else on the new netif.
//
// Locks. Every function runs on core 0 with the port (lwIP) lock held.
// Nothing here calls back into the caller.
#ifndef ZENIBA_NET_MULTICAST_H
#define ZENIBA_NET_MULTICAST_H

#include <stdint.h>

#include "net_abi.h"

// lwIP joins this table may hold at once. MEMP_NUM_IGMP_GROUP (8 on the
// device) also covers the all-systems group of each netif and mDNS.
#define ZN_MCAST_GROUPS 4u
// Memberships across all owners.
#define ZN_MCAST_MEMBERS 8u

typedef struct {
    uint32_t group;           // IPv4 group, network order; 0 when free
    uint32_t interface_epoch; // epoch of the join
    uint16_t refs;            // memberships using the record
    uint8_t netif_index;      // lwIP netif index (netif_get_index)
    uint8_t reserved;
} zn_mcast_group_t;

typedef struct {
    zn_identity_t owner;
    uint8_t used;  // 1 when the slot holds a membership
    uint8_t group; // index into groups
    uint16_t reserved;
} zn_mcast_member_t;

typedef struct {
    uint32_t joins;        // igmp_joingroup_netif calls that succeeded
    uint32_t leaves;       // igmp_leavegroup_netif calls that succeeded
    uint32_t leave_failed; // igmp_leavegroup_netif refused
    uint32_t leave_skipped; // netif gone at leave time
} zn_mcast_stats_t;

// Private to multicast.c; tests may read it.
typedef struct {
    zn_mcast_group_t groups[ZN_MCAST_GROUPS];
    zn_mcast_member_t members[ZN_MCAST_MEMBERS];
    zn_mcast_stats_t stats;
} zn_mcast_t;

// INVALID without t.
zn_status_t zn_mcast_init(zn_mcast_t *t);

// Adds a membership of id in group (network order) on the netif with
// netif_index, for interface_epoch, the current one.
// INVALID: NULL arguments, reserved identity bits, a group that is not
//   multicast or is 224.0.0.1 (all systems, lwIP's own), no netif with that
//   index, or a netif without NETIF_FLAG_IGMP.
// STALE: id is from another interface epoch.
// BUSY: id is already a member of that group on that netif.
// NO_SPACE: no membership slot, no group record, or lwIP has no IGMP group
//   memory. Nothing stays allocated on any error.
zn_status_t zn_mcast_join(zn_mcast_t *t, const zn_identity_t *id, uint32_t interface_epoch,
                          uint8_t netif_index, uint32_t group);

// Removes the membership of id in group on netif_index. STALE when id holds
// no membership at all (also after zn_mcast_interface or zn_mcast_reset
// dropped them); INVALID when id holds others but not this one.
zn_status_t zn_mcast_leave(zn_mcast_t *t, const zn_identity_t *id, uint8_t netif_index,
                           uint32_t group);

// Removes every membership of id. Returns how many.
uint32_t zn_mcast_release(zn_mcast_t *t, const zn_identity_t *id);

// Leaves every group record not from interface_epoch and drops its
// memberships. Returns how many records.
uint32_t zn_mcast_interface(zn_mcast_t *t, uint32_t interface_epoch);

// Removes every membership whose owner is not from vm_epoch. Returns how
// many.
uint32_t zn_mcast_reset(zn_mcast_t *t, uint32_t vm_epoch);

// 1 when id is a member of group on netif_index, else 0.
int zn_mcast_member(const zn_mcast_t *t, const zn_identity_t *id, uint8_t netif_index,
                    uint32_t group);

#endif // ZENIBA_NET_MULTICAST_H

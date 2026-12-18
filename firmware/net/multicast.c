// SPDX-License-Identifier: Apache-2.0
//
// IPv4 multicast group membership (plan row N53). See multicast.h for the
// contract, the netif rule and the lock rules.
#include "multicast.h"

#include <string.h>

#include "lwip/igmp.h"
#include "lwip/ip4_addr.h"
#include "lwip/netif.h"

#if !LWIP_IGMP
#error "multicast.c needs LWIP_IGMP"
#endif

_Static_assert(ZN_MCAST_GROUPS <= 0xffu, "group index fits u8");
_Static_assert(ZN_MCAST_MEMBERS <= 0xffffu, "refs fit u16");

static int identity_equal(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence &&
           a->index == b->index && a->slot == b->slot && a->reserved == b->reserved;
}

static int is_multicast(uint32_t address) {
    ip4_addr_t a;
    ip4_addr_set_u32(&a, address);
    return ip4_addr_ismulticast(&a);
}

static int find_group(const zn_mcast_t *t, uint8_t netif_index, uint32_t group,
                      uint32_t interface_epoch) {
    for (uint32_t i = 0; i < ZN_MCAST_GROUPS; i++) {
        const zn_mcast_group_t *g = &t->groups[i];
        if (g->group == group && g->netif_index == netif_index &&
            g->interface_epoch == interface_epoch)
            return (int)i;
    }
    return -1;
}

// The membership of id in group on netif_index, any epoch, or -1.
static int find_member(const zn_mcast_t *t, const zn_identity_t *id, uint8_t netif_index,
                       uint32_t group) {
    for (uint32_t i = 0; i < ZN_MCAST_MEMBERS; i++) {
        const zn_mcast_member_t *m = &t->members[i];
        if (!m->used || !identity_equal(&m->owner, id))
            continue;
        const zn_mcast_group_t *g = &t->groups[m->group];
        if (g->group == group && g->netif_index == netif_index)
            return (int)i;
    }
    return -1;
}

// Gives the record's lwIP use back and frees the record.
static void leave_group(zn_mcast_t *t, zn_mcast_group_t *g) {
    struct netif *n = netif_get_by_index(g->netif_index);
    if (n == NULL) {
        t->stats.leave_skipped++;
    } else {
        ip4_addr_t a;
        ip4_addr_set_u32(&a, g->group);
        if (igmp_leavegroup_netif(n, &a) == ERR_OK)
            t->stats.leaves++;
        else
            t->stats.leave_failed++;
    }
    memset(g, 0, sizeof(*g));
}

// Frees one membership; leaves the group when it was the last.
static void drop_member(zn_mcast_t *t, zn_mcast_member_t *m) {
    zn_mcast_group_t *g = &t->groups[m->group];
    memset(m, 0, sizeof(*m));
    if (--g->refs == 0)
        leave_group(t, g);
}

zn_status_t zn_mcast_init(zn_mcast_t *t) {
    if (t == NULL)
        return ZN_STATUS_INVALID;
    memset(t, 0, sizeof(*t));
    return ZN_STATUS_OK;
}

zn_status_t zn_mcast_join(zn_mcast_t *t, const zn_identity_t *id, uint32_t interface_epoch,
                          uint8_t netif_index, uint32_t group) {
    if (t == NULL || id == NULL || id->reserved != 0 || !is_multicast(group) ||
        group == PP_HTONL(0xe0000001ul))
        return ZN_STATUS_INVALID;
    struct netif *n = netif_get_by_index(netif_index);
    if (n == NULL || !(n->flags & NETIF_FLAG_IGMP))
        return ZN_STATUS_INVALID;
    if (id->interface_epoch != interface_epoch)
        return ZN_STATUS_STALE;
    if (find_member(t, id, netif_index, group) >= 0)
        return ZN_STATUS_BUSY;
    zn_mcast_member_t *m = NULL;
    for (uint32_t i = 0; i < ZN_MCAST_MEMBERS && m == NULL; i++)
        if (!t->members[i].used)
            m = &t->members[i];
    if (m == NULL)
        return ZN_STATUS_NO_SPACE;
    int gi = find_group(t, netif_index, group, interface_epoch);
    if (gi < 0) {
        for (uint32_t i = 0; i < ZN_MCAST_GROUPS && gi < 0; i++)
            if (t->groups[i].group == 0)
                gi = (int)i;
        if (gi < 0)
            return ZN_STATUS_NO_SPACE;
        ip4_addr_t a;
        ip4_addr_set_u32(&a, group);
        err_t err = igmp_joingroup_netif(n, &a);
        if (err != ERR_OK)
            return err == ERR_MEM ? ZN_STATUS_NO_SPACE : ZN_STATUS_INVALID;
        t->stats.joins++;
        zn_mcast_group_t *g = &t->groups[gi];
        g->group = group;
        g->interface_epoch = interface_epoch;
        g->netif_index = netif_index;
        g->refs = 0;
    }
    t->groups[gi].refs++;
    m->owner = *id;
    m->group = (uint8_t)gi;
    m->used = 1;
    return ZN_STATUS_OK;
}

zn_status_t zn_mcast_leave(zn_mcast_t *t, const zn_identity_t *id, uint8_t netif_index,
                           uint32_t group) {
    if (t == NULL || id == NULL)
        return ZN_STATUS_INVALID;
    int mi = find_member(t, id, netif_index, group);
    if (mi >= 0) {
        drop_member(t, &t->members[mi]);
        return ZN_STATUS_OK;
    }
    for (uint32_t i = 0; i < ZN_MCAST_MEMBERS; i++)
        if (t->members[i].used && identity_equal(&t->members[i].owner, id))
            return ZN_STATUS_INVALID;
    return ZN_STATUS_STALE;
}

uint32_t zn_mcast_release(zn_mcast_t *t, const zn_identity_t *id) {
    uint32_t n = 0;
    if (t == NULL || id == NULL)
        return 0;
    for (uint32_t i = 0; i < ZN_MCAST_MEMBERS; i++) {
        zn_mcast_member_t *m = &t->members[i];
        if (m->used && identity_equal(&m->owner, id)) {
            drop_member(t, m);
            n++;
        }
    }
    return n;
}

uint32_t zn_mcast_interface(zn_mcast_t *t, uint32_t interface_epoch) {
    uint32_t n = 0;
    for (uint32_t gi = 0; gi < ZN_MCAST_GROUPS; gi++) {
        zn_mcast_group_t *g = &t->groups[gi];
        if (g->group == 0 || g->interface_epoch == interface_epoch)
            continue;
        for (uint32_t i = 0; i < ZN_MCAST_MEMBERS; i++)
            if (t->members[i].used && t->members[i].group == gi)
                memset(&t->members[i], 0, sizeof(t->members[i]));
        leave_group(t, g);
        n++;
    }
    return n;
}

uint32_t zn_mcast_reset(zn_mcast_t *t, uint32_t vm_epoch) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < ZN_MCAST_MEMBERS; i++) {
        zn_mcast_member_t *m = &t->members[i];
        if (m->used && m->owner.vm_epoch != vm_epoch) {
            drop_member(t, m);
            n++;
        }
    }
    return n;
}

int zn_mcast_member(const zn_mcast_t *t, const zn_identity_t *id, uint8_t netif_index,
                    uint32_t group) {
    return t != NULL && id != NULL && find_member(t, id, netif_index, group) >= 0;
}

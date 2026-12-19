// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP UDP endpoints (plan row N27). See udp.h for the contract, the
// identity rule and the lock rules.
#include "udp.h"

#include <string.h>

#include "lwip/ip4_addr.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"

_Static_assert(ZN_UDP_ENDPOINTS <= 0xffu, "the entry fits the low token byte");
_Static_assert(ZN_UDP_QUEUED >= 1u && ZN_UDP_QUEUED <= 0xffu, "ring size");
_Static_assert(ZN_UDP_DATAGRAM_MAX <= 0xffffu, "slot length fits u16");

// The table the lwIP callbacks resolve tokens against.
static zn_udp_t *registered;

#define TOKEN_ENTRY(token) ((token) & 0xffu)
#define TOKEN_TAG_MASK 0xffffffu

static int identity_equal(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence &&
           a->index == b->index && a->slot == b->slot && a->reserved == b->reserved;
}

static zn_udp_entry_t *find(const zn_udp_t *t, const zn_identity_t *id) {
    if (t == NULL || id == NULL)
        return NULL;
    for (uint32_t i = 0; i < ZN_UDP_ENDPOINTS; i++) {
        const zn_udp_entry_t *e = &t->entries[i];
        if (e->state != ZN_UDP_FREE && identity_equal(&e->identity, id))
            return (zn_udp_entry_t *)e;
    }
    return NULL;
}

static void notify(zn_udp_t *t, const zn_udp_entry_t *e, uint32_t flags) {
    t->signal(t->ctx, e->identity.index, e->identity.sequence, flags);
}

static zn_status_t lwip_status(err_t err) {
    switch (err) {
    case ERR_OK:
        return ZN_STATUS_OK;
    case ERR_MEM:
    case ERR_BUF:
        return ZN_STATUS_NO_SPACE;
    case ERR_VAL:
    case ERR_ARG:
        return ZN_STATUS_INVALID;
    case ERR_USE:
        return ZN_STATUS_BUSY;
    default:
        return ZN_STATUS_IO;
    }
}

// Broadcast as lwIP sees it: all ones, or the directed broadcast of a netif.
static int is_broadcast(uint32_t address) {
    if (address == IPADDR_BROADCAST)
        return 1;
    ip4_addr_t a;
    ip4_addr_set_u32(&a, address);
    struct netif *n;
    NETIF_FOREACH(n) {
        if (ip4_addr_isbroadcast(&a, n))
            return 1;
    }
    return 0;
}

static int is_multicast(uint32_t address) {
    ip4_addr_t a;
    ip4_addr_set_u32(&a, address);
    return ip4_addr_ismulticast(&a);
}

// A destination the entry may send to or connect to.
static int destination_ok(const zn_udp_entry_t *e, uint32_t address, uint16_t port) {
    if (address == 0 || port == 0 || (is_multicast(address) && !(e->flags & ZN_UDP_MULTICAST)))
        return 0;
    if (is_broadcast(address) && !(e->flags & ZN_UDP_BROADCAST))
        return 0;
    return 1;
}

static void recv_cb(void *arg, struct udp_pcb *pcb, struct pbuf *p, const ip_addr_t *addr,
                    u16_t port) {
    uint32_t token = (uint32_t)(uintptr_t)arg;
    zn_udp_t *t = registered;
    zn_udp_entry_t *e = NULL;
    if (t != NULL && token != 0 && TOKEN_ENTRY(token) < ZN_UDP_ENDPOINTS) {
        e = &t->entries[TOKEN_ENTRY(token)];
        if (e->token != token || e->pcb != pcb || e->state != ZN_UDP_OPEN)
            e = NULL;
    }
    if (e == NULL) {
        if (t != NULL)
            t->late++;
        pbuf_free(p);
        return;
    }
    uint32_t source = ip4_addr_get_u32(ip_2_ip4(addr));
    uint32_t dest = ip4_addr_get_u32(ip4_current_dest_addr());
    if (port == 0 || source == 0 || source == IPADDR_BROADCAST || is_multicast(source) ||
        (e->remote_port != 0 && (source != e->remote_address || port != e->remote_port))) {
        e->stats.dropped_source++;
    } else if ((is_multicast(dest) && !(e->flags & ZN_UDP_MULTICAST)) ||
               (ip4_addr_isbroadcast(ip4_current_dest_addr(), ip_current_netif()) &&
                !(e->flags & ZN_UDP_BROADCAST))) {
        e->stats.dropped_dest++;
    } else if (e->count == ZN_UDP_QUEUED) {
        e->stats.dropped_full++;
    } else {
        zn_udp_slot_t *s = &e->ring[(e->head + e->count) % ZN_UDP_QUEUED];
        uint16_t keep = p->tot_len > ZN_UDP_DATAGRAM_MAX ? (uint16_t)ZN_UDP_DATAGRAM_MAX
                                                         : p->tot_len;
        s->size = p->tot_len;
        s->length = pbuf_copy_partial(p, s->data, keep, 0);
        s->address = source;
        s->port = port;
        if (s->length < s->size)
            e->stats.truncated++;
        e->count++;
        e->stats.received++;
        pbuf_free(p);
        notify(t, e, ZN_UDP_SIGNAL_READABLE);
        return;
    }
    pbuf_free(p);
}

// Removes the PCB and drops queued datagrams. lwIP calls nothing of ours for
// the PCB afterwards.
static void detach(zn_udp_entry_t *e) {
    if (e->pcb != NULL) {
        udp_recv(e->pcb, NULL, NULL);
        udp_remove(e->pcb);
        e->pcb = NULL;
    }
    e->head = 0;
    e->count = 0;
}

zn_status_t zn_udp_init(zn_udp_t *t, void (*signal)(void *, uint16_t, uint32_t, uint32_t),
                        void *ctx) {
    if (t == NULL || signal == NULL)
        return ZN_STATUS_INVALID;
    memset(t, 0, sizeof(*t));
    t->signal = signal;
    t->ctx = ctx;
    registered = t;
    return ZN_STATUS_OK;
}

zn_status_t zn_udp_open(zn_udp_t *t, const zn_identity_t *id, uint32_t interface_epoch,
                        uint16_t local_port, uint32_t flags) {
    if (t == NULL || id == NULL || id->reserved != 0 || (flags & ~ZN_UDP_BROADCAST) != 0)
        return ZN_STATUS_INVALID;
    if (id->interface_epoch != interface_epoch)
        return ZN_STATUS_STALE;
    zn_udp_entry_t *free_entry = NULL;
    uint32_t slot = 0;
    for (uint32_t i = 0; i < ZN_UDP_ENDPOINTS; i++) {
        zn_udp_entry_t *e = &t->entries[i];
        if (e->state != ZN_UDP_FREE && e->identity.index == id->index)
            return ZN_STATUS_BUSY;
        if (e->state == ZN_UDP_FREE && free_entry == NULL) {
            free_entry = e;
            slot = i;
        }
    }
    if (free_entry == NULL)
        return ZN_STATUS_NO_SPACE;
    struct udp_pcb *pcb = udp_new_ip_type(IPADDR_TYPE_V4);
    if (pcb == NULL)
        return ZN_STATUS_NO_SPACE;
    err_t err = udp_bind(pcb, IP4_ADDR_ANY, local_port);
    if (err != ERR_OK) {
        udp_remove(pcb);
        return lwip_status(err);
    }
    if (flags & ZN_UDP_BROADCAST)
        ip_set_option(pcb, SOF_BROADCAST);
    zn_udp_entry_t *e = free_entry;
    memset(e, 0, sizeof(*e) - sizeof(e->ring));
    t->counter = (t->counter + 1u) & TOKEN_TAG_MASK;
    if (t->counter == 0)
        t->counter = 1;
    e->identity = *id;
    e->pcb = pcb;
    e->token = (t->counter << 8) | slot;
    e->state = ZN_UDP_OPEN;
    e->flags = (uint8_t)flags;
    udp_recv(pcb, recv_cb, (void *)(uintptr_t)e->token);
    return ZN_STATUS_OK;
}

uint16_t zn_udp_local_port(const zn_udp_t *t, const zn_identity_t *id) {
    const zn_udp_entry_t *e = find(t, id);
    return e != NULL && e->state == ZN_UDP_OPEN ? e->pcb->local_port : 0;
}

// The open entry of id: OK, STALE or CANCELLED.
static zn_status_t open_entry(zn_udp_t *t, const zn_identity_t *id, zn_udp_entry_t **out) {
    zn_udp_entry_t *e = find(t, id);
    if (e == NULL)
        return ZN_STATUS_STALE;
    if (e->state != ZN_UDP_OPEN)
        return ZN_STATUS_CANCELLED;
    *out = e;
    return ZN_STATUS_OK;
}

zn_status_t zn_udp_connect(zn_udp_t *t, const zn_identity_t *id, uint32_t address,
                           uint16_t port) {
    zn_udp_entry_t *e = NULL;
    zn_status_t st = open_entry(t, id, &e);
    if (st != ZN_STATUS_OK)
        return st;
    if (!destination_ok(e, address, port) || is_multicast(address))
        return ZN_STATUS_INVALID;
    ip_addr_t a;
    // Through a pointer: the lwIP macro tests its argument, and -Werror=address
    // refuses that test on the address of a local.
    ip_addr_t *pa = &a;
    ip_addr_set_ip4_u32(pa, address);
    err_t err = udp_connect(e->pcb, pa, port);
    if (err != ERR_OK)
        return lwip_status(err);
    e->remote_address = address;
    e->remote_port = port;
    return ZN_STATUS_OK;
}

zn_status_t zn_udp_send(zn_udp_t *t, const zn_identity_t *id, uint32_t address, uint16_t port,
                        const void *data, size_t length) {
    zn_udp_entry_t *e = NULL;
    zn_status_t st = open_entry(t, id, &e);
    if (st != ZN_STATUS_OK)
        return st;
    if (length > ZN_UDP_DATAGRAM_MAX || (length != 0 && data == NULL))
        return ZN_STATUS_INVALID;
    if (address == 0) {
        if (e->remote_port == 0)
            return ZN_STATUS_INVALID;
        address = e->remote_address;
        port = e->remote_port;
    }
    if (!destination_ok(e, address, port))
        return ZN_STATUS_INVALID;
    struct pbuf *p = pbuf_alloc(PBUF_TRANSPORT, (u16_t)length, PBUF_RAM);
    if (p == NULL) {
        e->stats.send_refused++;
        return ZN_STATUS_NO_SPACE;
    }
    if (length != 0)
        pbuf_take(p, data, (u16_t)length);
    ip_addr_t a;
    // Through a pointer: the lwIP macro tests its argument, and -Werror=address
    // refuses that test on the address of a local.
    ip_addr_t *pa = &a;
    ip_addr_set_ip4_u32(pa, address);
    err_t err = udp_sendto(e->pcb, p, pa, port);
    pbuf_free(p);
    if (err != ERR_OK) {
        e->stats.send_refused++;
        return lwip_status(err);
    }
    e->stats.sent++;
    return ZN_STATUS_OK;
}

zn_status_t zn_udp_recv(zn_udp_t *t, const zn_identity_t *id, void *buf, size_t capacity,
                        zn_udp_meta_t *meta) {
    zn_udp_entry_t *e = NULL;
    zn_status_t st = open_entry(t, id, &e);
    if (st != ZN_STATUS_OK)
        return st;
    if (meta == NULL || (buf == NULL && capacity != 0))
        return ZN_STATUS_INVALID;
    if (e->count == 0)
        return ZN_STATUS_WOULD_BLOCK;
    zn_udp_slot_t *s = &e->ring[e->head];
    size_t n = s->length < capacity ? s->length : capacity;
    if (n != 0)
        memcpy(buf, s->data, n);
    memset(meta, 0, sizeof(*meta));
    meta->address = s->address;
    meta->port = s->port;
    meta->length = (uint16_t)n;
    meta->size = s->size;
    meta->truncated = n < s->size;
    e->head = (uint8_t)((e->head + 1u) % ZN_UDP_QUEUED);
    e->count--;
    e->stats.taken++;
    return ZN_STATUS_OK;
}

zn_status_t zn_udp_multicast(zn_udp_t *t, const zn_identity_t *id, uint32_t ttl,
                             uint32_t netif_index) {
    zn_udp_entry_t *e = NULL;
    zn_status_t st = open_entry(t, id, &e);
    if (st != ZN_STATUS_OK)
        return st;
#if LWIP_MULTICAST_TX_OPTIONS
    if (ttl > 0xffu || netif_index > 0xffu ||
        (netif_index != NETIF_NO_INDEX && netif_get_by_index((u8_t)netif_index) == NULL))
        return ZN_STATUS_INVALID;
    udp_set_multicast_ttl(e->pcb, (u8_t)ttl);
    udp_set_multicast_netif_index(e->pcb, (u8_t)netif_index);
    e->flags |= ZN_UDP_MULTICAST;
    return ZN_STATUS_OK;
#else
    (void)ttl;
    (void)netif_index;
    return ZN_STATUS_INVALID;
#endif
}

uint32_t zn_udp_pending(const zn_udp_t *t, const zn_identity_t *id) {
    const zn_udp_entry_t *e = find(t, id);
    return e != NULL ? e->count : 0;
}

zn_status_t zn_udp_stats(const zn_udp_t *t, const zn_identity_t *id, zn_udp_stats_t *out) {
    const zn_udp_entry_t *e = find(t, id);
    if (e == NULL || out == NULL)
        return ZN_STATUS_STALE;
    *out = e->stats;
    return ZN_STATUS_OK;
}

uint32_t zn_udp_interface(zn_udp_t *t, uint32_t interface_epoch) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < ZN_UDP_ENDPOINTS; i++) {
        zn_udp_entry_t *e = &t->entries[i];
        if (e->state == ZN_UDP_OPEN && e->identity.interface_epoch != interface_epoch) {
            detach(e);
            e->state = ZN_UDP_ENDED;
            notify(t, e, ZN_UDP_SIGNAL_ENDED);
            n++;
        }
    }
    return n;
}

static void release(zn_udp_entry_t *e) {
    detach(e);
    memset(e, 0, sizeof(*e) - sizeof(e->ring));
}

uint32_t zn_udp_reset(zn_udp_t *t, uint32_t vm_epoch) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < ZN_UDP_ENDPOINTS; i++) {
        zn_udp_entry_t *e = &t->entries[i];
        if (e->state != ZN_UDP_FREE && e->identity.vm_epoch != vm_epoch) {
            release(e);
            n++;
        }
    }
    return n;
}

zn_status_t zn_udp_close(zn_udp_t *t, const zn_identity_t *id) {
    zn_udp_entry_t *e = find(t, id);
    if (e == NULL)
        return ZN_STATUS_STALE;
    release(e);
    return ZN_STATUS_OK;
}

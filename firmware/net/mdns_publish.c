// SPDX-License-Identifier: Apache-2.0
//
// mDNS and DNS-SD publication (plan row N74). See mdns_publish.h for the
// contract, the bounds and the lock rules.
#include "mdns_publish.h"

#include <string.h>

#include "lwip/apps/mdns.h"
#include "lwip/apps/mdns_out.h"
#include "lwip/ip4_addr.h"
#include "lwip/netif.h"
#include "lwip/timeouts.h"

#if !LWIP_MDNS_RESPONDER
#error "mdns_publish.c needs LWIP_MDNS_RESPONDER"
#endif

_Static_assert(ZN_MDNS_NAME_MAX + 2u <= MDNS_LABEL_MAXLEN, "room for the rename suffix");
_Static_assert(ZN_MDNS_RENAMES <= 8u, "suffixes -2 to -9 are one digit");
_Static_assert(ZN_MDNS_TXT_BYTES <= 255u, "txt_len fits u8");
_Static_assert(ZN_MDNS_TXT_ITEM_MAX == MDNS_LABEL_MAXLEN, "TXT items fit one label");

// The table lwIP's name result callback resolves; one per stack.
static zn_mdns_t *registered;

static int identity_equal(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence &&
           a->index == b->index && a->slot == b->slot && a->reserved == b->reserved;
}

// ---- validation ----------------------------------------------------------

static int is_alnum(char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

// Length of a valid host name label, or 0.
static size_t host_len(const char *s) {
    size_t n = 0;
    while (s[n] != '\0') {
        if (n == ZN_MDNS_NAME_MAX)
            return 0;
        if (!is_alnum(s[n]) && s[n] != '-')
            return 0;
        n++;
    }
    if (n == 0 || s[0] == '-' || s[n - 1] == '-')
        return 0;
    return n;
}

// Length of a valid instance name, or 0.
static size_t instance_len(const char *s) {
    size_t n = 0;
    while (s[n] != '\0') {
        unsigned char c = (unsigned char)s[n];
        if (n == ZN_MDNS_NAME_MAX || c < 0x20 || c > 0x7e || c == '.')
            return 0;
        n++;
    }
    if (n == 0 || s[0] == ' ' || s[n - 1] == ' ')
        return 0;
    return n;
}

static size_t type_len(const char *s) {
    size_t n = 0;
    if (s[0] != '_')
        return 0;
    n = 1;
    while (s[n] != '\0') {
        char c = s[n];
        if (n == ZN_MDNS_TYPE_MAX)
            return 0;
        if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-'))
            return 0;
        n++;
    }
    if (n < 2 || s[1] == '-' || s[n - 1] == '-')
        return 0;
    return n;
}

static int lower(int c) { return c >= 'A' && c <= 'Z' ? c + 32 : c; }

static int key_equal(const uint8_t *a, size_t al, const uint8_t *b, size_t bl) {
    if (al != bl)
        return 0;
    for (size_t i = 0; i < al; i++)
        if (lower(a[i]) != lower(b[i]))
            return 0;
    return 1;
}

// Checks the wire form: items, sizes, key and value bytes, duplicate keys.
static int txt_valid(const uint8_t *txt, uint32_t len) {
    if (len > ZN_MDNS_TXT_BYTES)
        return 0;
    if (len != 0 && txt == NULL)
        return 0;
    uint32_t items = 0, pos = 0;
    uint32_t key_at[ZN_MDNS_TXT_ITEMS], key_len[ZN_MDNS_TXT_ITEMS];
    while (pos < len) {
        uint32_t n = txt[pos++];
        if (n == 0 || n > ZN_MDNS_TXT_ITEM_MAX || pos + n > len ||
            items == ZN_MDNS_TXT_ITEMS)
            return 0;
        uint32_t k = 0;
        while (k < n && txt[pos + k] != '=') {
            if (txt[pos + k] < 0x20 || txt[pos + k] > 0x7e)
                return 0;
            k++;
        }
        if (k == 0 || k > ZN_MDNS_KEY_MAX)
            return 0;
        for (uint32_t v = k + 1; v < n; v++)
            if (txt[pos + v] < 0x20 || txt[pos + v] == 0x7f)
                return 0;
        for (uint32_t i = 0; i < items; i++)
            if (key_equal(txt + key_at[i], key_len[i], txt + pos, k))
                return 0;
        key_at[items] = pos;
        key_len[items] = k;
        items++;
        pos += n;
    }
    return 1;
}

// ---- helpers -------------------------------------------------------------

static void signal_owner(zn_mdns_t *t, const zn_identity_t *owner, uint32_t flags) {
    if (t->signal != NULL)
        t->signal(t->ctx, owner->index, owner->sequence, flags);
}

// Sets name to base, or to base-N for rename number renames (1 to 8).
static void compose(char *name, const char *base, uint8_t renames) {
    size_t n = strlen(base);
    memcpy(name, base, n);
    if (renames != 0) {
        name[n++] = '-';
        name[n++] = (char)('1' + renames);
    }
    name[n] = '\0';
}

static void txt_cb(struct mdns_service *srv, void *userdata) {
    const zn_mdns_service_t *s = userdata;
    uint32_t pos = 0;
    while (pos < s->txt_len) {
        uint8_t n = s->txt[pos++];
        mdns_resp_add_service_txtitem(srv, (const char *)&s->txt[pos], n);
        pos += n;
    }
}

static struct netif *tracked_netif(const zn_mdns_t *t, uint8_t index) {
    (void)t;
    return netif_get_by_index(index);
}

// Cancel the responder's pending truncated-question timer and free its stored
// packet before the netif state can go away. Also safe to call while the netif
// stays active (service withdrawal, host name release) and on a second call
// after the list entry is gone.
static void stop_pending_questions(struct netif *n) {
    if (n != NULL && mdns_resp_netif_active(n))
        mdns_resp_cancel_pending_questions(n);
}

// mdns_resp_remove_netif frees the responder state but leaves the netif's reply
// timers armed (the multicast hold-offs, the longest 30 s, and the delayed
// sends). They fire later and dereference the freed state.
// Cancel them and any pending question timer first. Only for a netif this
// module added: the port removes its own.
static err_t remove_responder(struct netif *n) {
    stop_pending_questions(n);
    sys_untimeout(mdns_multicast_timeout_reset_ipv4, n);
    sys_untimeout(mdns_multicast_probe_timeout_reset_ipv4, n);
    sys_untimeout(mdns_multicast_timeout_25ttl_reset_ipv4, n);
    sys_untimeout(mdns_send_multicast_msg_delayed_ipv4, n);
    sys_untimeout(mdns_send_unicast_msg_delayed_ipv4, n);
#if LWIP_IPV6
    sys_untimeout(mdns_multicast_timeout_reset_ipv6, n);
    sys_untimeout(mdns_multicast_probe_timeout_reset_ipv6, n);
    sys_untimeout(mdns_multicast_timeout_25ttl_reset_ipv6, n);
    sys_untimeout(mdns_send_multicast_msg_delayed_ipv6, n);
    sys_untimeout(mdns_send_unicast_msg_delayed_ipv6, n);
#endif
    return mdns_resp_remove_netif(n);
}

// Takes the netif out of the responder when this module added it and nothing
// of ours is left on it, and forgets a host record that holds no information.
static void idle_netif(zn_mdns_t *t) {
    if (t->service.used || t->host.owned)
        return;
    if (t->host.added) {
        struct netif *n = tracked_netif(t, t->host.netif_index);
        if (n != NULL && mdns_resp_netif_active(n) && remove_responder(n) == ERR_OK)
            t->stats.removed_netif++;
        t->host.added = 0;
    }
    if (t->host.renames == 0)
        memset(&t->host, 0, sizeof(t->host));
}

// Removes the service from lwIP and frees the record.
static void drop_service(zn_mdns_t *t) {
    zn_mdns_service_t *s = &t->service;
    if (s->lwip_slot >= 0) {
        struct netif *n = tracked_netif(t, s->netif_index);
        if (n != NULL && mdns_resp_netif_active(n)) {
            stop_pending_questions(n);
            mdns_resp_del_service(n, (u8_t)s->lwip_slot);
        }
    }
    memset(s, 0, sizeof(*s));
    s->lwip_slot = -1;
    t->stats.withdrawn++;
    idle_netif(t);
}

// Gives the host name back to the default. Returns 1 when an owner held it.
static int drop_host(zn_mdns_t *t) {
    zn_mdns_host_t *h = &t->host;
    if (!h->owned)
        return 0;
    struct netif *n = tracked_netif(t, h->netif_index);
    h->owned = 0;
    memset(&h->owner, 0, sizeof(h->owner));
    h->state = ZN_MDNS_FREE;
    h->renames = 0;
    strcpy(h->base, t->default_host);
    strcpy(h->name, t->default_host);
    if (n != NULL && mdns_resp_netif_active(n)) {
        stop_pending_questions(n);
        if (!(h->added && !t->service.used))
            mdns_resp_rename_netif(n, h->name);
    }
    idle_netif(t);
    return 1;
}

// Makes sure the responder serves netif; adds it under name if it does not.
static zn_status_t ensure_responder(zn_mdns_t *t, struct netif *n, const char *name,
                                    int *added_now) {
    *added_now = 0;
    if (mdns_resp_netif_active(n))
        return ZN_STATUS_OK;
    err_t err = mdns_resp_add_netif(n, name);
    if (err != ERR_OK)
        return err == ERR_MEM ? ZN_STATUS_NO_SPACE : ZN_STATUS_INVALID;
    t->stats.added_netif++;
    *added_now = 1;
    return ZN_STATUS_OK;
}

// Common checks of an owner call. n is the netif.
static zn_status_t check_target(zn_mdns_t *t, const zn_identity_t *id, uint32_t interface_epoch,
                                uint8_t netif_index, struct netif **n) {
    if (t == NULL || id == NULL || id->reserved != 0)
        return ZN_STATUS_INVALID;
    *n = netif_get_by_index(netif_index);
    if (*n == NULL || ip4_addr_isany_val(*netif_ip4_addr(*n)))
        return ZN_STATUS_INVALID;
    if (id->interface_epoch != interface_epoch)
        return ZN_STATUS_STALE;
    if (t->host.valid && t->host.netif_index != netif_index)
        return ZN_STATUS_BUSY;
    return ZN_STATUS_OK;
}

// Starts tracking the interface's host name as the default one.
static void track_default(zn_mdns_t *t, uint8_t netif_index, uint32_t interface_epoch) {
    if (t->host.valid)
        return;
    t->host.valid = 1;
    t->host.netif_index = netif_index;
    t->host.interface_epoch = interface_epoch;
    t->host.state = ZN_MDNS_FREE;
    strcpy(t->host.base, t->default_host);
    strcpy(t->host.name, t->default_host);
}

// ---- API -----------------------------------------------------------------

zn_status_t zn_mdns_init(zn_mdns_t *t, const char *default_host,
                         void (*signal)(void *, uint16_t, uint32_t, uint32_t), void *ctx) {
    if (t == NULL || signal == NULL || default_host == NULL || host_len(default_host) == 0)
        return ZN_STATUS_INVALID;
    memset(t, 0, sizeof(*t));
    t->signal = signal;
    t->ctx = ctx;
    strcpy(t->default_host, default_host);
    t->service.lwip_slot = -1;
    registered = t;
    mdns_resp_register_name_result_cb(zn_mdns_name_result);
    return ZN_STATUS_OK;
}

zn_status_t zn_mdns_hostname(zn_mdns_t *t, const zn_identity_t *id, uint32_t interface_epoch,
                             uint8_t netif_index, const char *name) {
    struct netif *n;
    zn_status_t st = check_target(t, id, interface_epoch, netif_index, &n);
    if (st != ZN_STATUS_OK)
        return st;
    if (name == NULL) {
        if (!t->host.owned || !identity_equal(&t->host.owner, id))
            return ZN_STATUS_STALE;
        drop_host(t);
        return ZN_STATUS_OK;
    }
    if (host_len(name) == 0)
        return ZN_STATUS_INVALID;
    if (t->host.owned && !identity_equal(&t->host.owner, id))
        return ZN_STATUS_BUSY;
    int added_now;
    st = ensure_responder(t, n, name, &added_now);
    if (st != ZN_STATUS_OK)
        return st;
    if (!added_now && mdns_resp_rename_netif(n, name) != ERR_OK)
        return ZN_STATUS_INVALID;
    track_default(t, netif_index, interface_epoch);
    zn_mdns_host_t *h = &t->host;
    if (added_now)
        h->added = 1;
    h->owned = 1;
    h->owner = *id;
    h->interface_epoch = interface_epoch;
    h->state = ZN_MDNS_PROBING;
    h->renames = 0;
    strcpy(h->base, name);
    strcpy(h->name, name);
    return ZN_STATUS_OK;
}

zn_status_t zn_mdns_advertise(zn_mdns_t *t, const zn_identity_t *id, uint32_t interface_epoch,
                              uint8_t netif_index, const zn_tcp_listen_info_t *listener,
                              const char *instance, const char *type, const uint8_t *txt,
                              uint32_t txt_len) {
    struct netif *n;
    zn_status_t st = check_target(t, id, interface_epoch, netif_index, &n);
    if (st != ZN_STATUS_OK)
        return st;
    if (listener == NULL || instance == NULL || type == NULL || instance_len(instance) == 0 ||
        type_len(type) == 0 || !txt_valid(txt, txt_len))
        return ZN_STATUS_INVALID;
    if (listener->state != ZN_TCP_LISTEN_OPEN)
        return ZN_STATUS_STALE;
    if (listener->port == 0 || listener->address != ip4_addr_get_u32(netif_ip4_addr(n)))
        return ZN_STATUS_INVALID;
    zn_mdns_service_t *s = &t->service;
    if (s->used)
        return identity_equal(&s->owner, id) ? ZN_STATUS_BUSY : ZN_STATUS_NO_SPACE;

    track_default(t, netif_index, interface_epoch);
    int added_now;
    st = ensure_responder(t, n, t->host.name, &added_now);
    if (st != ZN_STATUS_OK) {
        idle_netif(t);
        return st;
    }
    if (added_now)
        t->host.added = 1;
    memset(s, 0, sizeof(*s));
    s->used = 1;
    s->lwip_slot = -1;
    s->netif_index = netif_index;
    s->port = listener->port;
    s->interface_epoch = interface_epoch;
    s->owner = *id;
    strcpy(s->base, instance);
    strcpy(s->name, instance);
    strcpy(s->type, type);
    s->type_len = (uint8_t)type_len(type);
    s->txt_len = (uint8_t)txt_len;
    if (txt_len != 0)
        memcpy(s->txt, txt, txt_len);
    s8_t slot = mdns_resp_add_service(n, s->name, s->type, DNSSD_PROTO_TCP, s->port, txt_cb, s);
    if (slot < 0) {
        memset(s, 0, sizeof(*s));
        s->lwip_slot = -1;
        idle_netif(t);
        return slot == ERR_MEM ? ZN_STATUS_NO_SPACE : ZN_STATUS_INVALID;
    }
    s->lwip_slot = slot;
    s->state = ZN_MDNS_PROBING;
    t->stats.advertised++;
    return ZN_STATUS_OK;
}

zn_status_t zn_mdns_withdraw(zn_mdns_t *t, const zn_identity_t *id) {
    if (t == NULL || id == NULL)
        return ZN_STATUS_INVALID;
    if (!t->service.used || !identity_equal(&t->service.owner, id))
        return ZN_STATUS_STALE;
    drop_service(t);
    return ZN_STATUS_OK;
}

uint32_t zn_mdns_release(zn_mdns_t *t, const zn_identity_t *id) {
    uint32_t n = 0;
    if (t == NULL || id == NULL)
        return 0;
    if (t->service.used && identity_equal(&t->service.owner, id)) {
        drop_service(t);
        n++;
    }
    if (t->host.owned && identity_equal(&t->host.owner, id))
        n += (uint32_t)drop_host(t);
    return n;
}

uint32_t zn_mdns_interface(zn_mdns_t *t, uint32_t interface_epoch) {
    uint32_t n = 0;
    if (t == NULL)
        return 0;
    if (t->service.used && t->service.interface_epoch != interface_epoch) {
        zn_identity_t owner = t->service.owner;
        drop_service(t);
        signal_owner(t, &owner, ZN_MDNS_SIGNAL_WITHDRAWN);
        n++;
    }
    if (t->host.owned && t->host.interface_epoch != interface_epoch) {
        zn_identity_t owner = t->host.owner;
        drop_host(t);
        signal_owner(t, &owner, ZN_MDNS_SIGNAL_WITHDRAWN);
        n++;
    }
    return n;
}

uint32_t zn_mdns_reset(zn_mdns_t *t, uint32_t vm_epoch) {
    uint32_t n = 0;
    if (t == NULL)
        return 0;
    if (t->service.used && t->service.owner.vm_epoch != vm_epoch) {
        drop_service(t);
        n++;
    }
    if (t->host.owned && t->host.owner.vm_epoch != vm_epoch)
        n += (uint32_t)drop_host(t);
    return n;
}

zn_status_t zn_mdns_info(const zn_mdns_t *t, const zn_identity_t *id, zn_mdns_info_t *out) {
    if (t == NULL || id == NULL || out == NULL)
        return ZN_STATUS_INVALID;
    int svc = t->service.used && identity_equal(&t->service.owner, id);
    int host = t->host.owned && identity_equal(&t->host.owner, id);
    if (!svc && !host)
        return ZN_STATUS_STALE;
    memset(out, 0, sizeof(*out));
    if (svc) {
        out->service_state = t->service.state;
        out->service_renames = t->service.renames;
        out->port = t->service.port;
        strcpy(out->instance, t->service.name);
    }
    if (host) {
        out->host_state = t->host.state;
        out->host_renames = t->host.renames;
        strcpy(out->host, t->host.name);
    }
    return ZN_STATUS_OK;
}

// ---- lwIP callback --------------------------------------------------------

void zn_mdns_name_result(struct netif *netif, uint8_t result, int8_t slot) {
    zn_mdns_t *t = registered;
    if (t == NULL || netif == NULL)
        return;
    uint8_t idx = netif_get_index(netif);
    zn_mdns_host_t *h = &t->host;
    zn_mdns_service_t *s = &t->service;

    if (result == MDNS_PROBING_SUCCESSFUL) {
        int any = 0;
        if (h->valid && h->netif_index == idx && h->state == ZN_MDNS_PROBING) {
            h->state = ZN_MDNS_ACTIVE;
            any = 1;
            if (h->owned)
                signal_owner(t, &h->owner, ZN_MDNS_SIGNAL_ACTIVE);
        }
        if (s->used && s->netif_index == idx && s->state == ZN_MDNS_PROBING) {
            s->state = ZN_MDNS_ACTIVE;
            any = 1;
            signal_owner(t, &s->owner, ZN_MDNS_SIGNAL_ACTIVE);
        }
        if (!any)
            t->stats.late++;
        return;
    }

    if (slot == 0) {
        // The unowned default name is tracked from its first conflict.
        if (!h->valid)
            track_default(t, idx, 0);
        if (h->netif_index != idx || h->state == ZN_MDNS_FAILED) {
            t->stats.late++;
            return;
        }
        if (h->renames >= ZN_MDNS_RENAMES) {
            h->state = ZN_MDNS_FAILED;
            t->stats.failed++;
            if (h->owned)
                signal_owner(t, &h->owner, ZN_MDNS_SIGNAL_FAILED);
            return;
        }
        h->renames++;
        compose(h->name, h->base, h->renames);
        h->state = ZN_MDNS_PROBING;
        t->stats.renamed++;
        mdns_resp_rename_netif(netif, h->name);
        if (h->owned)
            signal_owner(t, &h->owner, ZN_MDNS_SIGNAL_RENAMED);
        return;
    }

    if (slot > 0 && s->used && s->netif_index == idx && s->lwip_slot == slot - 1 &&
        s->state != ZN_MDNS_FAILED) {
        if (s->renames >= ZN_MDNS_RENAMES) {
            mdns_resp_del_service(netif, (u8_t)s->lwip_slot);
            s->lwip_slot = -1;
            s->state = ZN_MDNS_FAILED;
            t->stats.failed++;
            signal_owner(t, &s->owner, ZN_MDNS_SIGNAL_FAILED);
            return;
        }
        s->renames++;
        compose(s->name, s->base, s->renames);
        s->state = ZN_MDNS_PROBING;
        t->stats.renamed++;
        mdns_resp_rename_service(netif, (u8_t)s->lwip_slot, s->name);
        signal_owner(t, &s->owner, ZN_MDNS_SIGNAL_RENAMED);
        return;
    }
    t->stats.late++;
}

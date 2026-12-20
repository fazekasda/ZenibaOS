// SPDX-License-Identifier: Apache-2.0
//
// mDNS and DNS-SD browsing (plan row N75). See mdns_browse.h for the
// contract, the bounds and the lock rules.
#include "mdns_browse.h"

#include <string.h>

#include "lwip/apps/mdns.h"
#include "lwip/ip4_addr.h"
#include "lwip/netif.h"
#include "lwip/prot/dns.h"
#include "lwip/sys.h"
#include "lwip/timeouts.h"

#if !LWIP_MDNS_SEARCH
#error "mdns_browse.c needs LWIP_MDNS_SEARCH"
#endif

_Static_assert(ZN_MDNS_BROWSE_TXT_ITEM_MAX == MDNS_LABEL_MAXLEN, "TXT items fit one label");
_Static_assert(ZN_MDNS_BROWSE_TXT_BYTES <= 255u, "txt_len fits u8");
_Static_assert(ZN_MDNS_BROWSE_NAME_MAX <= MDNS_LABEL_MAXLEN, "instance fits one label");
_Static_assert(ZN_MDNS_BROWSE_HOST_MAX <= MDNS_LABEL_MAXLEN, "host fits one label");

// ---- validation ----------------------------------------------------------

static int is_alnum(char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

// Length of a valid service type, or 0. Same rule as N74.
static size_t type_len(const char *s) {
    size_t n = 0;
    if (s[0] != '_')
        return 0;
    n = 1;
    while (s[n] != '\0') {
        char c = s[n];
        if (n == ZN_MDNS_BROWSE_TYPE_MAX)
            return 0;
        if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-'))
            return 0;
        n++;
    }
    if (n < 2 || s[1] == '-' || s[n - 1] == '-')
        return 0;
    return n;
}

// Length of a received instance label, or 0. Same character rule as N74.
static size_t instance_len(const char *s, size_t max) {
    size_t n = 0;
    while (s[n] != '\0') {
        unsigned char c = (unsigned char)s[n];
        if (n == max || c < 0x20 || c > 0x7e || c == '.')
            return 0;
        n++;
    }
    if (n == 0 || s[0] == ' ' || s[n - 1] == ' ')
        return 0;
    return n;
}

// Length of a received host label, or 0.
static size_t host_len(const char *s) {
    size_t n = 0;
    while (s[n] != '\0') {
        if (n == ZN_MDNS_BROWSE_HOST_MAX)
            return 0;
        if (!is_alnum(s[n]) && s[n] != '-')
            return 0;
        n++;
    }
    if (n == 0 || s[0] == '-' || s[n - 1] == '-')
        return 0;
    return n;
}

static int lower(int c) { return c >= 'A' && c <= 'Z' ? c + 32 : c; }

// DNS-SD labels and names compare ASCII case-insensitively.
static int str_ieq(const char *a, const char *b) {
    while (*a != '\0' && *b != '\0') {
        if (lower((unsigned char)*a) != lower((unsigned char)*b))
            return 0;
        a++;
        b++;
    }
    return *a == *b;
}

static int key_equal(const uint8_t *a, size_t al, const uint8_t *b, size_t bl) {
    if (al != bl)
        return 0;
    for (size_t i = 0; i < al; i++)
        if (lower(a[i]) != lower(b[i]))
            return 0;
    return 1;
}

// Received TXT wire form: same bounds and item rule as N74.
static int txt_valid(const uint8_t *txt, uint32_t len) {
    if (len > ZN_MDNS_BROWSE_TXT_BYTES)
        return 0;
    if (len != 0 && txt == NULL)
        return 0;
    uint32_t items = 0, pos = 0;
    uint32_t key_at[ZN_MDNS_BROWSE_TXT_ITEMS], key_len[ZN_MDNS_BROWSE_TXT_ITEMS];
    while (pos < len) {
        uint32_t n = txt[pos++];
        if (n == 0 || n > ZN_MDNS_BROWSE_TXT_ITEM_MAX || pos + n > len ||
            items == ZN_MDNS_BROWSE_TXT_ITEMS)
            return 0;
        uint32_t k = 0;
        while (k < n && txt[pos + k] != '=') {
            if (txt[pos + k] < 0x20 || txt[pos + k] > 0x7e)
                return 0;
            k++;
        }
        if (k == 0 || k > ZN_MDNS_BROWSE_KEY_MAX)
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

// ---- identity, signals and time -----------------------------------------

static int identity_equal(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence &&
           a->index == b->index && a->slot == b->slot && a->reserved == b->reserved;
}

static void signal_id(zn_mdns_browse_t *t, const zn_identity_t *owner, uint32_t flags) {
    if (t->signal != NULL)
        t->signal(t->ctx, owner->index, owner->sequence, flags);
}

static void signal_slot(zn_mdns_browse_t *t, const zn_mdns_browse_slot_t *b, uint32_t flags) {
    signal_id(t, &b->owner, flags);
}

static uint32_t ttl_deadline(uint32_t now, uint32_t ttl_s) {
    uint32_t ms;
    if (ttl_s > (0x7fffffffu / 1000u))
        ms = 0x7fffffffu;
    else
        ms = ttl_s * 1000u;
    return now + ms;
}

static int expired(uint32_t now, uint32_t deadline) {
    return (int32_t)(now - deadline) >= 0;
}

// ---- table helpers -------------------------------------------------------

static void stop_req(int8_t *req) {
    if (*req >= 0) {
        mdns_search_stop((u8_t)*req);
        *req = -1;
    }
}

static void clear_entry(zn_mdns_browse_entry_t *e) {
    memset(e, 0, sizeof(*e));
    e->resolve_req = -1;
    e->a_req = -1;
}

static void clear_slot(zn_mdns_browse_slot_t *b) {
    memset(b, 0, sizeof(*b));
    b->ptr_req = -1;
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_ENTRIES; i++) {
        b->entries[i].resolve_req = -1;
        b->entries[i].a_req = -1;
    }
}

static uint8_t entry_count(const zn_mdns_browse_slot_t *b) {
    uint8_t n = 0;
    while (n < ZN_MDNS_BROWSE_ENTRIES && b->entries[n].used)
        n++;
    return n;
}

static int find_entry(const zn_mdns_browse_slot_t *b, const char *instance) {
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_ENTRIES; i++) {
        if (!b->entries[i].used)
            return -1;
        if (str_ieq(b->entries[i].instance, instance))
            return (int)i;
    }
    return -1;
}

static void bump_changed(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b) {
    b->sequence++;
    t->stats.changed++;
    signal_slot(t, b, ZN_MDNS_BROWSE_SIGNAL_CHANGED);
}

static void remove_entry_at(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b, uint8_t idx) {
    zn_mdns_browse_entry_t *e = &b->entries[idx];
    stop_req(&e->resolve_req);
    stop_req(&e->a_req);
    for (uint8_t i = idx; i + 1u < ZN_MDNS_BROWSE_ENTRIES; i++)
        b->entries[i] = b->entries[i + 1u];
    clear_entry(&b->entries[ZN_MDNS_BROWSE_ENTRIES - 1u]);
    b->sequence++;
    t->stats.removed++;
    signal_slot(t, b, ZN_MDNS_BROWSE_SIGNAL_REMOVED);
}


static void drop_srv(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b, zn_mdns_browse_entry_t *e,
                     int signal_change) {
    int changed = e->has_srv || e->port != 0 || e->host[0] != '\0' || e->has_a;
    stop_req(&e->a_req);
    e->has_srv = 0;
    e->host[0] = '\0';
    e->port = 0;
    e->srv_deadline = 0;
    e->has_a = 0;
    e->address = 0;
    e->a_deadline = 0;
    if (signal_change && changed)
        bump_changed(t, b);
}

static void drop_txt(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b, zn_mdns_browse_entry_t *e,
                     int signal_change) {
    int changed = e->has_txt || e->txt_len != 0;
    e->has_txt = 0;
    e->txt_len = 0;
    e->txt_deadline = 0;
    memset(e->txt, 0, sizeof(e->txt));
    if (signal_change && changed)
        bump_changed(t, b);
}

static void drop_a(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b, zn_mdns_browse_entry_t *e,
                   int signal_change) {
    int changed = e->has_a || e->address != 0;
    e->has_a = 0;
    e->address = 0;
    e->a_deadline = 0;
    if (signal_change && changed)
        bump_changed(t, b);
}

// ---- lwIP request management --------------------------------------------

static struct netif *slot_netif(const zn_mdns_browse_slot_t *b) {
    return netif_get_by_index(b->netif_index);
}

static int slot_address_valid(const zn_mdns_browse_slot_t *b) {
    struct netif *n = slot_netif(b);
    return n != NULL && !ip4_addr_isany_val(*netif_ip4_addr(n)) &&
           ip4_addr_get_u32(netif_ip4_addr(n)) == b->address;
}

static void browse_result(struct mdns_answer *answer, const char *varpart, int varlen, int flags,
                          void *arg);

static void start_ptr(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b) {
    if (b->ptr_req >= 0)
        return;
    struct netif *n = slot_netif(b);
    if (n == NULL)
        return;
    u8_t rid = 0;
    if (mdns_search_service(NULL, b->type, DNSSD_PROTO_TCP, n, browse_result, b, &rid) == ERR_OK)
        b->ptr_req = (int8_t)rid;
}

static void start_resolve(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b,
                          zn_mdns_browse_entry_t *e) {
    if (e->resolve_req >= 0 || !e->used)
        return;
    struct netif *n = slot_netif(b);
    if (n == NULL)
        return;
    u8_t rid = 0;
    if (mdns_search_service(e->instance, b->type, DNSSD_PROTO_TCP, n, browse_result, b, &rid) ==
        ERR_OK)
        e->resolve_req = (int8_t)rid;
}

static void start_a(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b, zn_mdns_browse_entry_t *e) {
    if (e->a_req >= 0 || !e->has_srv || e->host[0] == '\0')
        return;
    struct netif *n = slot_netif(b);
    if (n == NULL)
        return;
    u8_t rid = 0;
    if (mdns_search_host(e->host, n, browse_result, b, &rid) == ERR_OK)
        e->a_req = (int8_t)rid;
}

static void retry_requests(zn_mdns_browse_t *t) {
    (void)t;
    for (uint8_t si = 0; si < ZN_MDNS_BROWSE_MAX; si++) {
        zn_mdns_browse_slot_t *b = &t->browses[si];
        if (!b->used)
            continue;
        if (b->ptr_req < 0)
            start_ptr(t, b);
        for (uint8_t i = 0; i < ZN_MDNS_BROWSE_ENTRIES; i++) {
            zn_mdns_browse_entry_t *e = &b->entries[i];
            if (!e->used)
                break;
            if (e->resolve_req < 0)
                start_resolve(t, b, e);
            if (e->has_srv && e->a_req < 0)
                start_a(t, b, e);
        }
    }
}

// ---- expiry, invalidation and timer -------------------------------------

static void prune_browse(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b, uint32_t now) {
    uint8_t i = 0;
    while (i < ZN_MDNS_BROWSE_ENTRIES && b->entries[i].used) {
        zn_mdns_browse_entry_t *e = &b->entries[i];
        if (expired(now, e->ptr_deadline)) {
            remove_entry_at(t, b, i);
            continue;
        }
        if (e->has_srv && expired(now, e->srv_deadline))
            drop_srv(t, b, e, 1);
        if (e->has_txt && expired(now, e->txt_deadline))
            drop_txt(t, b, e, 1);
        if (e->has_a && expired(now, e->a_deadline))
            drop_a(t, b, e, 1);
        i++;
    }
}

static void clear_slot_requests(zn_mdns_browse_slot_t *b) {
    stop_req(&b->ptr_req);
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_ENTRIES; i++) {
        stop_req(&b->entries[i].resolve_req);
        stop_req(&b->entries[i].a_req);
    }
}

static void invalidate_slot(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b, uint32_t flags) {
    zn_identity_t owner = b->owner;
    clear_slot_requests(b);
    clear_slot(b);
    b->table = t;
    t->stats.invalidated++;
    signal_id(t, &owner, flags);
}

static uint32_t check_addresses(zn_mdns_browse_t *t) {
    uint32_t n = 0;
    for (uint8_t si = 0; si < ZN_MDNS_BROWSE_MAX; si++) {
        zn_mdns_browse_slot_t *b = &t->browses[si];
        if (!b->used)
            continue;
        if (!slot_address_valid(b)) {
            invalidate_slot(t, b, ZN_MDNS_BROWSE_SIGNAL_INVALIDATED);
            n++;
        }
    }
    return n;
}

static void browse_timer(void *arg);

static int any_active(const zn_mdns_browse_t *t) {
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_MAX; i++)
        if (t->browses[i].used)
            return 1;
    return 0;
}

static void sync_timer(zn_mdns_browse_t *t) {
    int active = any_active(t);
    if (active && !t->timer_armed) {
        t->timer_armed = 1;
        sys_timeout(ZN_MDNS_BROWSE_TICK_MS, browse_timer, t);
    } else if (!active && t->timer_armed) {
        sys_untimeout(browse_timer, t);
        t->timer_armed = 0;
    }
}

static void browse_timer(void *arg) {
    zn_mdns_browse_t *t = arg;
    if (t == NULL)
        return;
    t->timer_armed = 0;
    check_addresses(t);
    uint32_t now = sys_now();
    for (uint8_t si = 0; si < ZN_MDNS_BROWSE_MAX; si++) {
        zn_mdns_browse_slot_t *b = &t->browses[si];
        if (b->used)
            prune_browse(t, b, now);
    }
    retry_requests(t);
    sync_timer(t);
}

static void maintain(zn_mdns_browse_t *t) {
    check_addresses(t);
    uint32_t now = sys_now();
    for (uint8_t si = 0; si < ZN_MDNS_BROWSE_MAX; si++) {
        zn_mdns_browse_slot_t *b = &t->browses[si];
        if (b->used)
            prune_browse(t, b, now);
    }
    retry_requests(t);
    sync_timer(t);
}

// ---- wire parsing --------------------------------------------------------

#define DOMAIN_LABEL_MAX 64
#define DOMAIN_LABELS_MAX 4

// Splits an uncompressed wire domain (labels plus the root zero) into labels.
// Returns the label count, or -1 when malformed, trailing or too many.
static int domain_labels(const uint8_t *buf, size_t len,
                         char labels[DOMAIN_LABELS_MAX][DOMAIN_LABEL_MAX]) {
    size_t pos = 0;
    int n = 0;
    if (buf == NULL || len == 0)
        return -1;
    while (pos < len) {
        uint8_t l = buf[pos++];
        if (l == 0)
            return pos == len ? n : -1;
        if (l > MDNS_LABEL_MAXLEN || pos + l > len || n >= DOMAIN_LABELS_MAX)
            return -1;
        memcpy(labels[n], buf + pos, l);
        labels[n][l] = '\0';
        pos += l;
        n++;
    }
    return -1;
}

static int domain_from_answer(const struct mdns_answer *answer,
                              char labels[DOMAIN_LABELS_MAX][DOMAIN_LABEL_MAX]) {
    if (answer->info.domain.length > MDNS_DOMAIN_MAXLEN)
        return -1;
    return domain_labels(answer->info.domain.name, answer->info.domain.length, labels);
}

static int domain_is_service(char labels[DOMAIN_LABELS_MAX][DOMAIN_LABEL_MAX], int n,
                             const zn_mdns_browse_slot_t *b) {
    return n == 4 && str_ieq(labels[1], b->type) && str_ieq(labels[2], "_tcp") &&
           str_ieq(labels[3], "local");
}

static int domain_is_host(char labels[DOMAIN_LABELS_MAX][DOMAIN_LABEL_MAX], int n) {
    return n == 2 && str_ieq(labels[1], "local");
}

// ---- answer handlers -----------------------------------------------------

static void handle_ptr(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b,
                       const struct mdns_answer *answer, const char *varpart, int varlen,
                       uint32_t now) {
    char labels[DOMAIN_LABELS_MAX][DOMAIN_LABEL_MAX];
    if (varlen <= 0 || varpart == NULL)
        return;
    if (varlen > 256) {
        t->stats.malformed++;
        return;
    }
    int n = domain_labels((const uint8_t *)varpart, (size_t)varlen, labels);
    if (n < 0 || !domain_is_service(labels, n, b) ||
        instance_len(labels[0], ZN_MDNS_BROWSE_NAME_MAX) == 0) {
        t->stats.malformed++;
        return;
    }
    int idx = find_entry(b, labels[0]);
    if (answer->ttl == 0) {
        if (idx >= 0)
            remove_entry_at(t, b, (uint8_t)idx);
        return;
    }
    if (idx >= 0) {
        zn_mdns_browse_entry_t *e = &b->entries[idx];
        e->ptr_deadline = ttl_deadline(now, answer->ttl);
        if (e->resolve_req < 0)
            start_resolve(t, b, e);
        return;
    }
    uint8_t count = entry_count(b);
    if (count >= ZN_MDNS_BROWSE_ENTRIES) {
        b->overflow++;
        b->sequence++;
        t->stats.overflow++;
        signal_slot(t, b, ZN_MDNS_BROWSE_SIGNAL_OVERFLOW);
        return;
    }
    zn_mdns_browse_entry_t *e = &b->entries[count];
    clear_entry(e);
    e->used = 1;
    strcpy(e->instance, labels[0]);
    e->ptr_deadline = ttl_deadline(now, answer->ttl);
    b->sequence++;
    t->stats.added++;
    signal_slot(t, b, ZN_MDNS_BROWSE_SIGNAL_ADDED);
    start_resolve(t, b, e);
}

static void handle_srv(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b,
                       const struct mdns_answer *answer, const char *varpart, int varlen,
                       uint32_t now) {
    char labels[DOMAIN_LABELS_MAX][DOMAIN_LABEL_MAX];
    int n = domain_from_answer(answer, labels);
    if (n < 0 || !domain_is_service(labels, n, b) ||
        instance_len(labels[0], ZN_MDNS_BROWSE_NAME_MAX) == 0) {
        t->stats.malformed++;
        return;
    }
    int idx = find_entry(b, labels[0]);
    if (idx < 0) {
        t->stats.late++;
        return;
    }
    zn_mdns_browse_entry_t *e = &b->entries[idx];
    if (answer->ttl == 0) {
        drop_srv(t, b, e, 1);
        return;
    }
    if (varpart == NULL || varlen < 6 || varlen > 6 + 256) {
        t->stats.malformed++;
        return;
    }
    char hlabels[DOMAIN_LABELS_MAX][DOMAIN_LABEL_MAX];
    int hn = domain_labels((const uint8_t *)varpart + 6, (size_t)(varlen - 6), hlabels);
    if (hn < 0 || !domain_is_host(hlabels, hn) || host_len(hlabels[0]) == 0) {
        t->stats.malformed++;
        return;
    }
    uint16_t port = (uint16_t)(((uint8_t)varpart[4] << 8) | (uint8_t)varpart[5]);
    if (port == 0) {
        t->stats.malformed++;
        return;
    }
    int host_changed = !e->has_srv || !str_ieq(e->host, hlabels[0]);
    int changed = host_changed || e->port != port;
    if (host_changed) {
        stop_req(&e->a_req);
        e->has_a = 0;
        e->address = 0;
        e->a_deadline = 0;
        strcpy(e->host, hlabels[0]);
    }
    e->has_srv = 1;
    e->port = port;
    e->srv_deadline = ttl_deadline(now, answer->ttl);
    if (host_changed || e->a_req < 0)
        start_a(t, b, e);
    if (changed)
        bump_changed(t, b);
}

static void handle_txt(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b,
                       const struct mdns_answer *answer, const char *varpart, int varlen,
                       uint32_t now) {
    char labels[DOMAIN_LABELS_MAX][DOMAIN_LABEL_MAX];
    int n = domain_from_answer(answer, labels);
    if (n < 0 || !domain_is_service(labels, n, b) ||
        instance_len(labels[0], ZN_MDNS_BROWSE_NAME_MAX) == 0) {
        t->stats.malformed++;
        return;
    }
    int idx = find_entry(b, labels[0]);
    if (idx < 0) {
        t->stats.late++;
        return;
    }
    zn_mdns_browse_entry_t *e = &b->entries[idx];
    if (answer->ttl == 0) {
        drop_txt(t, b, e, 1);
        return;
    }
    if (varlen < 0 || !txt_valid((const uint8_t *)varpart, (uint32_t)varlen)) {
        t->stats.malformed++;
        return;
    }
    int changed = !e->has_txt || e->txt_len != (uint8_t)varlen ||
                  (varlen != 0 && memcmp(e->txt, varpart, (size_t)varlen) != 0);
    e->has_txt = 1;
    e->txt_len = (uint8_t)varlen;
    e->txt_deadline = ttl_deadline(now, answer->ttl);
    if (varlen != 0)
        memcpy(e->txt, varpart, (size_t)varlen);
    if (varlen < (int)sizeof(e->txt))
        memset(e->txt + varlen, 0, sizeof(e->txt) - (size_t)varlen);
    if (changed)
        bump_changed(t, b);
}

static void handle_a(zn_mdns_browse_t *t, zn_mdns_browse_slot_t *b,
                     const struct mdns_answer *answer, const char *varpart, int varlen,
                     uint32_t now) {
    char labels[DOMAIN_LABELS_MAX][DOMAIN_LABEL_MAX];
    int n = domain_from_answer(answer, labels);
    if (n < 0 || !domain_is_host(labels, n) || host_len(labels[0]) == 0) {
        t->stats.malformed++;
        return;
    }
    uint32_t address = 0;
    if (answer->ttl != 0) {
        if (varpart == NULL || varlen != 4) {
            t->stats.malformed++;
            return;
        }
        memcpy(&address, varpart, 4);
    }
    int any = 0;
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_ENTRIES; i++) {
        zn_mdns_browse_entry_t *e = &b->entries[i];
        if (!e->used)
            break;
        if (!e->has_srv || !str_ieq(e->host, labels[0]))
            continue;
        any = 1;
        if (answer->ttl == 0) {
            if (e->has_a || e->address != 0) {
                e->has_a = 0;
                e->address = 0;
                e->a_deadline = 0;
                bump_changed(t, b);
            }
            continue;
        }
        int changed = !e->has_a || e->address != address;
        e->has_a = 1;
        e->address = address;
        e->a_deadline = ttl_deadline(now, answer->ttl);
        if (changed)
            bump_changed(t, b);
    }
    if (!any)
        t->stats.late++;
}

static void browse_result(struct mdns_answer *answer, const char *varpart, int varlen, int flags,
                          void *arg) {
    (void)flags;
    zn_mdns_browse_slot_t *b = arg;
    if (b == NULL || !b->used || b->table == NULL) {
        return;
    }
    zn_mdns_browse_t *t = b->table;
    if (!b->used)
        return;
    if (!slot_address_valid(b)) {
        invalidate_slot(t, b, ZN_MDNS_BROWSE_SIGNAL_INVALIDATED);
        return;
    }
    uint32_t now = sys_now();
    prune_browse(t, b, now);
    if (answer == NULL) {
        t->stats.malformed++;
        return;
    }
    if (answer->info.klass != DNS_RRCLASS_IN && answer->info.klass != DNS_RRCLASS_ANY) {
        t->stats.malformed++;
        return;
    }
    switch (answer->info.type) {
    case DNS_RRTYPE_PTR:
        handle_ptr(t, b, answer, varpart, varlen, now);
        break;
    case DNS_RRTYPE_SRV:
        handle_srv(t, b, answer, varpart, varlen, now);
        break;
    case DNS_RRTYPE_TXT:
        handle_txt(t, b, answer, varpart, varlen, now);
        break;
    case DNS_RRTYPE_A:
        handle_a(t, b, answer, varpart, varlen, now);
        break;
    default:
        t->stats.malformed++;
        break;
    }
}

// ---- results -------------------------------------------------------------

static zn_mdns_browse_slot_t *find_slot(zn_mdns_browse_t *t, const zn_identity_t *id) {
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_MAX; i++) {
        if (t->browses[i].used && identity_equal(&t->browses[i].owner, id))
            return &t->browses[i];
    }
    return NULL;
}

static void fill_result(const zn_mdns_browse_entry_t *e, zn_mdns_browse_result_t *out) {
    memset(out, 0, sizeof(*out));
    strcpy(out->instance, e->instance);
    strcpy(out->host, e->host);
    out->txt_len = e->has_txt ? e->txt_len : 0;
    if (e->has_txt && e->txt_len != 0)
        memcpy(out->txt, e->txt, e->txt_len);
    out->has_srv = e->has_srv ? 1 : 0;
    out->has_txt = e->has_txt ? 1 : 0;
    out->has_a = e->has_a ? 1 : 0;
    out->port = e->port;
    out->address = e->address;
}

static void fill_info(const zn_mdns_browse_slot_t *b, zn_mdns_browse_info_t *out) {
    memset(out, 0, sizeof(*out));
    out->sequence = b->sequence;
    out->overflow = b->overflow;
    out->count = entry_count(b);
    out->state = 1;
}

// ---- API -----------------------------------------------------------------

zn_status_t zn_mdns_browse_init(zn_mdns_browse_t *t,
                                void (*signal)(void *, uint16_t, uint32_t, uint32_t),
                                void *ctx) {
    if (t == NULL || signal == NULL)
        return ZN_STATUS_INVALID;
    sys_untimeout(browse_timer, t);
    memset(t, 0, sizeof(*t));
    t->signal = signal;
    t->ctx = ctx;
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_MAX; i++) {
        clear_slot(&t->browses[i]);
        t->browses[i].table = t;
    }
    return ZN_STATUS_OK;
}

zn_status_t zn_mdns_browse_start(zn_mdns_browse_t *t, const zn_identity_t *id,
                                 uint32_t interface_epoch, uint8_t netif_index,
                                 const char *type) {
    if (t == NULL || id == NULL || type == NULL || id->reserved != 0)
        return ZN_STATUS_INVALID;
    struct netif *n = netif_get_by_index(netif_index);
    if (n == NULL || ip4_addr_isany_val(*netif_ip4_addr(n)))
        return ZN_STATUS_INVALID;
    if (id->interface_epoch != interface_epoch)
        return ZN_STATUS_STALE;
    if (type_len(type) == 0)
        return ZN_STATUS_INVALID;

    maintain(t);
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_MAX; i++) {
        if (t->browses[i].used && identity_equal(&t->browses[i].owner, id))
            return ZN_STATUS_BUSY;
    }
    uint8_t slot = ZN_MDNS_BROWSE_MAX;
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_MAX; i++) {
        if (!t->browses[i].used) {
            slot = i;
            break;
        }
    }
    if (slot == ZN_MDNS_BROWSE_MAX)
        return ZN_STATUS_NO_SPACE;

    zn_mdns_browse_slot_t *b = &t->browses[slot];
    clear_slot(b);
    b->table = t;
    b->used = 1;
    b->owner = *id;
    b->interface_epoch = interface_epoch;
    b->netif_index = netif_index;
    b->address = ip4_addr_get_u32(netif_ip4_addr(n));
    b->sequence = 0;
    b->overflow = 0;
    strcpy(b->type, type);
    b->type_len = (uint8_t)type_len(type);
    u8_t rid = 0;
    err_t err = mdns_search_service(NULL, b->type, DNSSD_PROTO_TCP, n, browse_result, b, &rid);
    if (err != ERR_OK) {
        clear_slot(b);
        b->table = t;
        return err == ERR_MEM ? ZN_STATUS_NO_SPACE : ZN_STATUS_INVALID;
    }
    b->ptr_req = (int8_t)rid;
    t->stats.started++;
    sync_timer(t);
    return ZN_STATUS_OK;
}

zn_status_t zn_mdns_browse_cancel(zn_mdns_browse_t *t, const zn_identity_t *id) {
    if (t == NULL || id == NULL)
        return ZN_STATUS_INVALID;
    maintain(t);
    zn_mdns_browse_slot_t *b = find_slot(t, id);
    if (b == NULL)
        return ZN_STATUS_STALE;
    zn_identity_t owner = b->owner;
    clear_slot_requests(b);
    clear_slot(b);
    b->table = t;
    t->stats.cancelled++;
    signal_id(t, &owner, ZN_MDNS_BROWSE_SIGNAL_CANCELLED);
    sync_timer(t);
    return ZN_STATUS_OK;
}

uint32_t zn_mdns_browse_interface(zn_mdns_browse_t *t, uint32_t interface_epoch) {
    if (t == NULL)
        return 0;
    uint32_t n = check_addresses(t);
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_MAX; i++) {
        zn_mdns_browse_slot_t *b = &t->browses[i];
        if (b->used && b->interface_epoch != interface_epoch) {
            invalidate_slot(t, b, ZN_MDNS_BROWSE_SIGNAL_INVALIDATED);
            n++;
        }
    }
    sync_timer(t);
    return n;
}

uint32_t zn_mdns_browse_reset(zn_mdns_browse_t *t, uint32_t vm_epoch) {
    if (t == NULL)
        return 0;
    uint32_t n = 0;
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_MAX; i++) {
        zn_mdns_browse_slot_t *b = &t->browses[i];
        if (b->used && b->owner.vm_epoch != vm_epoch) {
            clear_slot_requests(b);
            clear_slot(b);
            b->table = t;
            t->stats.invalidated++;
            n++;
        }
    }
    sync_timer(t);
    return n;
}

zn_status_t zn_mdns_browse_snapshot(zn_mdns_browse_t *t, const zn_identity_t *id,
                                    zn_mdns_browse_snapshot_t *out) {
    if (t == NULL || id == NULL || out == NULL)
        return ZN_STATUS_INVALID;
    maintain(t);
    zn_mdns_browse_slot_t *b = find_slot(t, id);
    if (b == NULL)
        return ZN_STATUS_STALE;
    memset(out, 0, sizeof(*out));
    out->sequence = b->sequence;
    out->overflow = b->overflow;
    out->count = entry_count(b);
    out->state = 1;
    for (uint8_t i = 0; i < out->count; i++)
        fill_result(&b->entries[i], &out->entries[i]);
    return ZN_STATUS_OK;
}

zn_status_t zn_mdns_browse_info(zn_mdns_browse_t *t, const zn_identity_t *id,
                                zn_mdns_browse_info_t *out) {
    if (t == NULL || id == NULL || out == NULL)
        return ZN_STATUS_INVALID;
    maintain(t);
    zn_mdns_browse_slot_t *b = find_slot(t, id);
    if (b == NULL)
        return ZN_STATUS_STALE;
    fill_info(b, out);
    return ZN_STATUS_OK;
}

zn_status_t zn_mdns_browse_get(zn_mdns_browse_t *t, const zn_identity_t *id, uint8_t index,
                               zn_mdns_browse_result_t *out) {
    if (t == NULL || id == NULL || out == NULL)
        return ZN_STATUS_INVALID;
    maintain(t);
    zn_mdns_browse_slot_t *b = find_slot(t, id);
    if (b == NULL)
        return ZN_STATUS_STALE;
    if (index >= entry_count(b))
        return ZN_STATUS_INVALID;
    fill_result(&b->entries[index], out);
    return ZN_STATUS_OK;
}

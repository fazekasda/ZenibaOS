// SPDX-License-Identifier: Apache-2.0
//
// Native name resolver over the pinned lwIP DNS client. Plan row N23; the
// interface is in resolver.h.
//
// V1 is the contract for the table: zn_dns_start, zn_dns_poll, zn_dns_cancel
// and zn_dns_reset in experiment/network-service/c/zeniba_dns.c. As there:
//
// - The lwIP callback argument is a token, bits 7-0 the entry index and bits
//   23-8 a sequence number that changes every time the entry is used. A
//   callback whose token no longer names a pending entry changes nothing and
//   counts as late. Cancel therefore frees the entry at once.
// - Names are 1 to 253 bytes without a NUL. lwIP parses numeric addresses
//   with ipaddr_aton, which also takes forms such as "10.1" and "0x0a.1";
//   V1 accepted them through dns_gethostbyname, so this file does the same
//   with ip4addr_aton before it asks lwIP.
// - A failed dns_gethostbyname frees the entry.
//
// # Why the lwIP flush
//
// The pinned lwIP 2.2.1 keeps two kinds of state per name that outlive a
// change of network, and has no public call to drop either:
//
// - Cached answers. A DONE entry answers dns_gethostbyname with ERR_OK until
//   its TTL runs out, whatever network it came from. dns_setserver does not
//   touch it.
// - Queries in flight. With LWIP_DNS_SECURE_NO_MULTIPLE_OUTSTANDING, the
//   device default, a lookup of a name that an ASKING entry already asks for
//   joins that entry instead of sending a new query. The query went out on
//   the old network. dns_recv accepts an answer whose source equals the
//   current server address and whose transaction ID matches, so when both
//   networks use the same server address, as home routers often do, the old
//   network's answer completes the new lookup.
//
// experiment/netnative/test/resolver shows both against the unpatched pin.
// dns_flush_all() ends each NEW or ASKING entry through the same path as a
// lwIP timeout (every request callback gets NULL, the source port PCB is
// released) and marks every entry unused. A later answer then matches no
// entry and is dropped.
//
// # Differences from V1
//
// - Results are IPv4 bytes, not a string. A non-IPv4 answer is IO.
// - lwIP errors map to zn_status_t: ERR_ARG to INVALID, ERR_MEM to
//   NO_SPACE, ERR_VAL (no server) and others to IO.
// - The identity, the operation, the epoch and the signal are new.
//
// # Locks
//
// Every function takes the port lock around the table and lwIP calls and
// returns with it released. The lwIP callback runs with the lock held by
// lwIP's caller and calls only the port signal. Nothing here calls Rust or
// guest code.

#include "resolver.h"

#include <string.h>

#include "lwip/dns.h"
#include "lwip/ip_addr.h"

enum { FREE = 0, PENDING, DONE, FAILED, ENDED };

static zn_resolver_t *active;

static void lock(zn_resolver_t *r) {
    r->port.lock(r->port.ctx);
}

static void unlock(zn_resolver_t *r) {
    r->port.unlock(r->port.ctx);
}

static uint32_t make_token(unsigned index, uint16_t seq) {
    return ((uint32_t)seq << 8) | index;
}

static int same_identity(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence &&
           a->index == b->index && a->slot == b->slot && a->reserved == b->reserved;
}

static zn_resolver_entry_t *find(zn_resolver_t *r, const zn_identity_t *identity,
                                 uint32_t operation) {
    for (unsigned i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        zn_resolver_entry_t *e = &r->entries[i];
        if (e->state != FREE && e->operation == operation &&
            same_identity(&e->identity, identity)) {
            return e;
        }
    }
    return NULL;
}

static void put_address(uint32_t address, zn_resolver_answer_t *answer) {
    memcpy(answer->address, &address, 4);
}

static void count_in_use(zn_resolver_t *r) {
    uint32_t n = 0;
    for (unsigned i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        n += r->entries[i].state != FREE;
    }
    if (n > r->stats.in_use_peak) {
        r->stats.in_use_peak = n;
    }
}

// lwIP callback. Runs with the port lock held.
static void found(const char *name, const ip_addr_t *ip, void *arg) {
    (void)name;
    zn_resolver_t *r = active;
    uint32_t token = (uint32_t)(uintptr_t)arg;
    unsigned index = token & 0xffu;
    if (r == NULL || index >= ZN_RESOLVER_SLOTS || (token >> 24) != 0) {
        if (r != NULL) {
            r->stats.late++;
        }
        return;
    }
    zn_resolver_entry_t *e = &r->entries[index];
    if (e->state != PENDING || e->seq != (uint16_t)(token >> 8)) {
        r->stats.late++;
        return;
    }
    if (ip != NULL && IP_IS_V4(ip)) {
        e->address = ip4_addr_get_u32(ip_2_ip4(ip));
        e->state = DONE;
        r->stats.resolved++;
    } else {
        e->state = FAILED;
        r->stats.failed++;
    }
    // A callback inside dns_gethostbyname is reported by its return value.
    if (r->starting != (int16_t)index && r->port.signal != NULL) {
        r->port.signal(r->port.ctx, &e->identity, e->operation);
    }
}

zn_status_t zn_resolver_init(zn_resolver_t *r, const zn_resolver_port_t *port,
                             uint32_t interface_epoch) {
    if (r == NULL || port == NULL || port->lock == NULL || port->unlock == NULL) {
        return ZN_STATUS_INVALID;
    }
    memset(r, 0, sizeof(*r));
    r->port = *port;
    r->epoch = interface_epoch;
    r->starting = -1;
    active = r;
    return ZN_STATUS_OK;
}

static zn_status_t map_error(err_t err) {
    switch (err) {
    case ERR_ARG:
        return ZN_STATUS_INVALID;
    case ERR_MEM:
        return ZN_STATUS_NO_SPACE;
    default:
        return ZN_STATUS_IO;
    }
}

zn_status_t zn_resolver_start(zn_resolver_t *r, const zn_identity_t *identity,
                              uint32_t operation, const char *name, size_t length,
                              zn_resolver_answer_t *answer) {
    if (identity == NULL || answer == NULL || operation == 0 || name == NULL ||
        length == 0 || length > ZN_RESOLVER_NAME_MAX || memchr(name, 0, length) != NULL) {
        return ZN_STATUS_INVALID;
    }
    char host[ZN_RESOLVER_NAME_MAX + 1];
    memcpy(host, name, length);
    host[length] = 0;

    lock(r);
    if (identity->interface_epoch != r->epoch) {
        unlock(r);
        return ZN_STATUS_STALE;
    }
    // Numeric fast path, without an entry and without lwIP DNS.
    ip4_addr_t numeric;
    if (ip4addr_aton(host, &numeric)) {
        r->stats.started++;
        r->stats.numeric++;
        unlock(r);
        put_address(ip4_addr_get_u32(&numeric), answer);
        return ZN_STATUS_OK;
    }
    unsigned index = 0;
    while (index < ZN_RESOLVER_SLOTS && r->entries[index].state != FREE) {
        index++;
    }
    if (index == ZN_RESOLVER_SLOTS) {
        r->stats.busy++;
        unlock(r);
        return ZN_STATUS_NO_SPACE;
    }
    zn_resolver_entry_t *e = &r->entries[index];
    e->seq = (uint16_t)(e->seq + 1);
    if (e->seq == 0) {
        e->seq = 1;
    }
    e->identity = *identity;
    e->operation = operation;
    e->address = 0;
    // PENDING before the call: lwIP may call back before it returns.
    e->state = PENDING;
    r->starting = (int16_t)index;
    ip_addr_t addr;
    err_t err = dns_gethostbyname(host, &addr, found,
                                  (void *)(uintptr_t)make_token(index, e->seq));
    r->starting = -1;
    zn_status_t rc;
    uint32_t address = 0;
    if (err == ERR_OK) {
        // Numeric names were handled above, so this is a cached answer.
        if (IP_IS_V4(&addr)) {
            address = ip4_addr_get_u32(ip_2_ip4(&addr));
            r->stats.cached++;
            rc = ZN_STATUS_OK;
        } else {
            r->stats.failed++;
            rc = ZN_STATUS_IO;
        }
        e->state = FREE;
    } else if (err == ERR_INPROGRESS) {
        if (e->state == PENDING) {
            rc = ZN_STATUS_WOULD_BLOCK;
        } else {
            // Finished inside the call; found() counted it.
            rc = e->state == DONE ? ZN_STATUS_OK : ZN_STATUS_IO;
            address = e->address;
            e->state = FREE;
        }
    } else {
        e->state = FREE;
        r->stats.failed++;
        rc = map_error(err);
    }
    if (rc == ZN_STATUS_OK || rc == ZN_STATUS_WOULD_BLOCK) {
        r->stats.started++;
    }
    count_in_use(r);
    unlock(r);
    if (rc == ZN_STATUS_OK) {
        put_address(address, answer);
    }
    return rc;
}

zn_status_t zn_resolver_take(zn_resolver_t *r, const zn_identity_t *identity,
                             uint32_t operation, zn_resolver_answer_t *answer) {
    if (identity == NULL || answer == NULL) {
        return ZN_STATUS_INVALID;
    }
    lock(r);
    zn_resolver_entry_t *e = find(r, identity, operation);
    zn_status_t rc;
    uint32_t address = 0;
    if (e == NULL) {
        rc = ZN_STATUS_STALE;
    } else if (e->state == PENDING) {
        rc = ZN_STATUS_WOULD_BLOCK;
    } else {
        if (e->state == DONE) {
            rc = ZN_STATUS_OK;
            address = e->address;
        } else if (e->state == ENDED) {
            rc = ZN_STATUS_CANCELLED;
        } else {
            rc = ZN_STATUS_IO;
        }
        e->state = FREE;
    }
    unlock(r);
    if (rc == ZN_STATUS_OK) {
        put_address(address, answer);
    }
    return rc;
}

zn_status_t zn_resolver_cancel(zn_resolver_t *r, const zn_identity_t *identity,
                               uint32_t operation) {
    if (identity == NULL) {
        return ZN_STATUS_INVALID;
    }
    lock(r);
    zn_resolver_entry_t *e = find(r, identity, operation);
    zn_status_t rc = ZN_STATUS_STALE;
    if (e != NULL) {
        if (e->state == PENDING) {
            r->stats.cancelled++;
        }
        e->state = FREE;
        rc = ZN_STATUS_OK;
    }
    unlock(r);
    return rc;
}

void zn_resolver_epoch(zn_resolver_t *r, uint32_t interface_epoch) {
    lock(r);
    if (interface_epoch == r->epoch) {
        unlock(r);
        return;
    }
    r->epoch = interface_epoch;
    for (unsigned i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        zn_resolver_entry_t *e = &r->entries[i];
        if (e->state == FREE) {
            continue;
        }
        // An address from the old network is no result on the new one.
        int was_pending = e->state == PENDING;
        e->state = ENDED;
        if (was_pending) {
            r->stats.cancelled++;
            if (r->port.signal != NULL) {
                r->port.signal(r->port.ctx, &e->identity, e->operation);
            }
        }
    }
    // Each in-flight lwIP request now calls found() with NULL; no entry is
    // PENDING any more, so each counts as late.
    dns_flush_all();
    r->stats.flushes++;
    unlock(r);
}

void zn_resolver_reset(zn_resolver_t *r) {
    lock(r);
    for (unsigned i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        if (r->entries[i].state == PENDING) {
            r->stats.cancelled++;
        }
        r->entries[i].state = FREE;
    }
    unlock(r);
}

unsigned zn_resolver_in_use(zn_resolver_t *r) {
    unsigned n = 0;
    lock(r);
    for (unsigned i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        n += r->entries[i].state != FREE;
    }
    unlock(r);
    return n;
}

void zn_resolver_stats(zn_resolver_t *r, zn_resolver_stats_t *out) {
    lock(r);
    *out = r->stats;
    unlock(r);
}

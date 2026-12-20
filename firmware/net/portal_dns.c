// SPDX-License-Identifier: Apache-2.0
//
// Optional AP-only portal DNS responder (plan row N77). See portal_dns.h
// for the contract, the answer rules and the lock rules.
#include "portal_dns.h"

#include <string.h>

#include "lwip/ip4_addr.h"
#include "lwip/netif.h"
#include "lwip/udp.h"

_Static_assert(ZN_PORTAL_DNS_MESSAGE_MAX >= 12u, "a DNS header fits");
_Static_assert(ZN_PORTAL_DNS_BATCH >= 1u, "a step answers at least one query");

#define DNS_HEADER_SIZE 12u
#define DNS_FLAG_QR    0x8000u
#define DNS_FLAG_AA    0x0400u
#define DNS_FLAG_RD    0x0100u
#define DNS_FLAG_OPCODE 0x7800u

#define DNS_RCODE_NOERROR 0u
#define DNS_RCODE_FORMERR 1u
#define DNS_RCODE_NOTIMP  4u

#define DNS_TYPE_A   1u
#define DNS_CLASS_IN 1u

// The answer kinds, for send_response() to count.
#define REPLY_ANSWER  1
#define REPLY_NODATA  2
#define REPLY_FORMERR 3
#define REPLY_NOTIMP  4

static void put16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}

static uint16_t get16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] << 8 | p[1]);
}

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static void lock(zn_portal_dns_t *d) {
    d->port.lock(d->port.ctx);
}

static void unlock(zn_portal_dns_t *d) {
    d->port.unlock(d->port.ctx);
}

static int identity_equal(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence &&
           a->index == b->index && a->slot == b->slot && a->reserved == b->reserved;
}

// The PCB of the endpoint udp.c opened under id. The N27 table is read only
// here, to bind the PCB to the AP netif: udp.c offers no netif-bind call and
// its bytes are frozen by the netnative image digest check.
static struct udp_pcb *endpoint_pcb(const zn_udp_t *t, const zn_identity_t *id) {
    for (uint32_t i = 0; i < ZN_UDP_ENDPOINTS; i++) {
        const zn_udp_entry_t *e = &t->entries[i];
        if (e->state == ZN_UDP_OPEN && identity_equal(&e->identity, id))
            return e->pcb;
    }
    return NULL;
}

// The up netif that carries address, or NULL.
static struct netif *address_netif(uint32_t address) {
    ip4_addr_t want;
    ip4_addr_set_u32(&want, address);
    struct netif *n;
    NETIF_FOREACH(n) {
        if (netif_is_up(n) && ip4_addr_eq(netif_ip4_addr(n), &want))
            return n;
    }
    return NULL;
}

// A unicast address a badge could answer with.
static int usable_address(uint32_t address) {
    if (address == 0 || address == IPADDR_BROADCAST)
        return 0;
    ip4_addr_t a;
    ip4_addr_set_u32(&a, address);
    return !ip4_addr_ismulticast(&a);
}

zn_status_t zn_portal_dns_init(zn_portal_dns_t *d, zn_udp_t *udp,
                               const zn_portal_dns_port_t *port) {
    if (d == NULL || udp == NULL || port == NULL || port->lock == NULL ||
        port->unlock == NULL)
        return ZN_STATUS_INVALID;
    memset(d, 0, sizeof(*d));
    d->udp = udp;
    d->port = *port;
    return ZN_STATUS_OK;
}

zn_status_t zn_portal_dns_enable(zn_portal_dns_t *d, const zn_identity_t *identity,
                                 uint32_t interface_epoch, uint32_t ap_address,
                                 bool ap_active) {
    if (d == NULL || d->udp == NULL || d->port.lock == NULL || identity == NULL ||
        identity->reserved != 0 || !usable_address(ap_address))
        return ZN_STATUS_INVALID;
    if (identity->interface_epoch != interface_epoch) {
        d->stats.refused++;
        return ZN_STATUS_STALE;
    }
    if (d->enabled)
        return ZN_STATUS_BUSY;
    if (!ap_active) {
        d->stats.refused++;
        return ZN_STATUS_WOULD_BLOCK;
    }
    lock(d);
    struct netif *ap = address_netif(ap_address);
    if (ap == NULL) {
        unlock(d);
        d->stats.refused++;
        return ZN_STATUS_WOULD_BLOCK;
    }
    zn_status_t rc =
        zn_udp_open(d->udp, identity, identity->interface_epoch, ZN_PORTAL_DNS_PORT, 0);
    if (rc == ZN_STATUS_OK) {
        struct udp_pcb *pcb = endpoint_pcb(d->udp, identity);
        if (pcb == NULL) {
            zn_status_t close_rc = zn_udp_close(d->udp, identity);
            if (close_rc != ZN_STATUS_OK)
                d->stats.release_errors++;
            rc = ZN_STATUS_STALE;
        } else {
            udp_bind_netif(pcb, ap);
        }
    }
    if (rc == ZN_STATUS_OK) {
        d->identity = *identity;
        d->address = ap_address;
        d->enabled = true;
    } else {
        d->stats.refused++;
    }
    unlock(d);
    return rc;
}

zn_status_t zn_portal_dns_disable(zn_portal_dns_t *d) {
    if (d == NULL || d->udp == NULL || d->port.lock == NULL)
        return ZN_STATUS_INVALID;
    if (!d->enabled)
        return ZN_STATUS_OK;
    lock(d);
    zn_status_t rc = zn_udp_close(d->udp, &d->identity);
    unlock(d);
    d->enabled = false;
    if (rc != ZN_STATUS_OK) {
        d->stats.release_errors++;
        return rc;
    }
    return ZN_STATUS_OK;
}

bool zn_portal_dns_enabled(const zn_portal_dns_t *d) {
    return d != NULL && d->enabled;
}

bool zn_portal_dns_advertise(const zn_portal_dns_t *d, uint32_t *address) {
    if (d == NULL || !d->enabled)
        return false;
    if (address != NULL)
        *address = d->address;
    return true;
}

// Parses the question of a query whose header was validated. On success
// writes the offset past QTYPE and QCLASS and the two fields, and returns 1.
// Any malformed question returns 0, including a compression pointer or a
// reserved label type: neither is followed.
static int parse_question(const uint8_t *msg, size_t len, size_t *question_end,
                          uint16_t *qtype, uint16_t *qclass) {
    size_t pos = DNS_HEADER_SIZE;
    for (;;) {
        if (pos >= len)
            return 0;
        uint8_t label = msg[pos];
        if (label == 0) {
            // The wire name, terminator included, is at most 255 octets.
            if (pos + 1u - DNS_HEADER_SIZE > 255u)
                return 0;
            pos++;
            break;
        }
        // Label lengths are 1 to 63: the upper two bits must be zero.
        // 0x80 and 0x40 are reserved label types and 0xc0 is a compression
        // pointer (RFC 1035 4.1.4); a question may use neither.
        if ((label & 0xc0u) != 0)
            return 0;
        size_t next = pos + 1u + label;
        if (next > len)
            return 0;
        pos = next;
    }
    if (len - pos < 4u)
        return 0;
    *qtype = get16(msg + pos);
    *qclass = get16(msg + pos + 2);
    *question_end = pos + 4u;
    return 1;
}

static void put_header(uint8_t *out, uint16_t id, uint16_t query_flags, uint8_t rcode,
                       int authoritative, uint16_t qdcount, uint16_t ancount) {
    put16(out, id);
    uint16_t flags = (uint16_t)(DNS_FLAG_QR | (query_flags & (DNS_FLAG_OPCODE | DNS_FLAG_RD)) |
                                (uint16_t)rcode);
    if (authoritative)
        flags = (uint16_t)(flags | DNS_FLAG_AA);
    put16(out + 2, flags);
    put16(out + 4, qdcount);
    put16(out + 6, ancount);
    put16(out + 8, 0);  // NSCOUNT
    put16(out + 10, 0); // ARCOUNT: no EDNS option is echoed
}

static void send_response(zn_portal_dns_t *d, const zn_udp_meta_t *meta,
                          const uint8_t *response, size_t length, int kind) {
    zn_status_t rc =
        zn_udp_send(d->udp, &d->identity, meta->address, meta->port, response, length);
    if (rc != ZN_STATUS_OK) {
        d->stats.send_failed++;
        return;
    }
    switch (kind) {
    case REPLY_ANSWER:
        d->stats.answered++;
        break;
    case REPLY_NODATA:
        d->stats.nodata++;
        break;
    case REPLY_FORMERR:
        d->stats.formerr++;
        break;
    default:
        d->stats.notimp++;
        break;
    }
}

static void send_error(zn_portal_dns_t *d, const zn_udp_meta_t *meta, uint16_t id,
                       uint16_t query_flags, uint8_t rcode, int kind) {
    uint8_t response[DNS_HEADER_SIZE];
    put_header(response, id, query_flags, rcode, 0, 0, 0);
    send_response(d, meta, response, sizeof(response), kind);
}

// Answers one bounded datagram. Never forwards: the only datagram sent is
// the response to the source of this query.
static void handle(zn_portal_dns_t *d, const zn_udp_meta_t *meta, const uint8_t *msg) {
    d->stats.datagrams++;
    if (meta->truncated || meta->size > ZN_PORTAL_DNS_MESSAGE_MAX ||
        meta->size < DNS_HEADER_SIZE) {
        d->stats.dropped++;
        return;
    }
    size_t len = meta->size;
    uint16_t id = get16(msg);
    uint16_t flags = get16(msg + 2);
    if ((flags & DNS_FLAG_QR) != 0) {
        // A response sent to the server: never answer one.
        d->stats.dropped++;
        return;
    }
    uint8_t opcode = (uint8_t)((flags & DNS_FLAG_OPCODE) >> 11);
    if (opcode != 0) {
        send_error(d, meta, id, flags, DNS_RCODE_NOTIMP, REPLY_NOTIMP);
        return;
    }
    if (get16(msg + 4) != 1u || get16(msg + 6) != 0u || get16(msg + 8) != 0u) {
        send_error(d, meta, id, flags, DNS_RCODE_FORMERR, REPLY_FORMERR);
        return;
    }
    size_t question_end = 0;
    uint16_t qtype = 0;
    uint16_t qclass = 0;
    if (!parse_question(msg, len, &question_end, &qtype, &qclass)) {
        send_error(d, meta, id, flags, DNS_RCODE_FORMERR, REPLY_FORMERR);
        return;
    }
    size_t qlen = question_end - DNS_HEADER_SIZE;
    int answer = qtype == DNS_TYPE_A && qclass == DNS_CLASS_IN;
    size_t out_len = DNS_HEADER_SIZE + qlen + (answer ? 16u : 0u);
    if (out_len > ZN_PORTAL_DNS_MESSAGE_MAX) {
        d->stats.dropped++;
        return;
    }
    uint8_t response[ZN_PORTAL_DNS_MESSAGE_MAX];
    put_header(response, id, flags, DNS_RCODE_NOERROR, 1, 1, answer ? 1 : 0);
    memcpy(response + DNS_HEADER_SIZE, msg + DNS_HEADER_SIZE, qlen);
    if (answer) {
        uint8_t *a = response + DNS_HEADER_SIZE + qlen;
        put16(a, 0xc00cu); // name pointer to the question at offset 12
        put16(a + 2, DNS_TYPE_A);
        put16(a + 4, DNS_CLASS_IN);
        put32(a + 6, ZN_PORTAL_DNS_TTL);
        put16(a + 10, 4u);
        memcpy(a + 12, &d->address, 4);
    }
    send_response(d, meta, response, out_len, answer ? REPLY_ANSWER : REPLY_NODATA);
}

void zn_portal_dns_step(zn_portal_dns_t *d) {
    if (d == NULL || d->udp == NULL || d->port.lock == NULL || !d->enabled)
        return;
    lock(d);
    for (unsigned i = 0; i < ZN_PORTAL_DNS_BATCH; i++) {
        uint8_t query[ZN_PORTAL_DNS_MESSAGE_MAX];
        zn_udp_meta_t meta;
        zn_status_t rc = zn_udp_recv(d->udp, &d->identity, query, sizeof(query), &meta);
        if (rc == ZN_STATUS_WOULD_BLOCK)
            break;
        if (rc == ZN_STATUS_CANCELLED || rc == ZN_STATUS_STALE) {
            // The interface epoch ended the endpoint (zn_udp_interface) or a
            // VM reset already freed it. Free an ended entry and stop.
            if (rc == ZN_STATUS_CANCELLED) {
                zn_status_t close_rc = zn_udp_close(d->udp, &d->identity);
                if (close_rc != ZN_STATUS_OK)
                    d->stats.release_errors++;
            }
            d->enabled = false;
            break;
        }
        if (rc != ZN_STATUS_OK) {
            d->stats.dropped++;
            break;
        }
        handle(d, &meta, query);
    }
    unlock(d);
}

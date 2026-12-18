// SPDX-License-Identifier: Apache-2.0
//
// The system time query (N29). See time_query.h for the calls and
// docs/network-time.md for the V1 contract.
//
// The rules (sntp.rs) decide everything about the exchange. This file only
// moves bytes and resources between them, the resolver and the UDP table:
//
// - A query holds at most one resolver entry and one UDP endpoint, both
//   under the identity zn_time_query was given. As soon as the rules say the
//   query no longer runs, release() gives both back, in the same call. That
//   covers every end: a reply, a refusal, the deadline, a failure, the link,
//   cancel, leave, join and shutdown.
// - Resolver calls take the port lock themselves. UDP calls need it held,
//   so this file takes it around each one and never holds it across a
//   resolver call or a rules call.
// - Errors from the resolver and the UDP table reach the rules as the
//   positive value of their zn_status_t. V1 passes an errno there; the codes
//   are the same, the details are this stack's own.

#include "time_query.h"

#include <string.h>

// The receive buffer: one byte more than a valid reply, so a longer one
// still fails the length check of the rules (V1 reads NTP_SIZE + 1).
#define READ_MAX (ZN_TIME_MESSAGE + 1u)

// EIO, V1's detail when os.urandom fails with OSError(5).
#define RANDOM_FAILED 5u

static uint32_t now(zn_time_t *t) {
    return t->port.now(t->port.ctx);
}

static void lock(zn_time_t *t) {
    t->port.lock(t->port.ctx);
}

static void unlock(zn_time_t *t) {
    t->port.unlock(t->port.ctx);
}

static uint32_t detail_of(zn_status_t status) {
    return status < 0 ? (uint32_t)-status : (uint32_t)status;
}

static bool running(zn_time_t *t) {
    return t->id != 0 && t->rules.running(t->rules.ctx, t->id);
}

// Gives back the lookup and the endpoint. Never fails: a refused release is
// counted and the binding forgets the resource anyway, as V1 _finish_time.
static void release(zn_time_t *t) {
    if (t->resolving) {
        t->resolving = false;
        if (zn_resolver_cancel(t->resolver, &t->identity, t->operation) != ZN_STATUS_OK) {
            t->stats.release_errors++;
        }
    }
    if (t->endpoint) {
        t->endpoint = false;
        lock(t);
        zn_status_t rc = zn_udp_close(t->udp, &t->identity);
        unlock(t);
        if (rc != ZN_STATUS_OK) {
            t->stats.release_errors++;
        }
    }
}

// Called after every rules call that can end the query.
static void settle(zn_time_t *t) {
    if (t->id == 0 || running(t)) {
        return;
    }
    release(t);
    if (!t->counted) {
        uint8_t code;
        uint32_t detail;
        if (t->rules.result(t->rules.ctx, t->id, &code, &detail)) {
            t->counted = true;
            if (code < sizeof(t->stats.ended) / sizeof(t->stats.ended[0])) {
                t->stats.ended[code]++;
            }
        }
    }
}

zn_status_t zn_time_init(zn_time_t *t, const zn_time_rules_t *rules,
                         const zn_time_port_t *port, zn_resolver_t *resolver,
                         zn_udp_t *udp) {
    if (t == NULL || rules == NULL || port == NULL || resolver == NULL || udp == NULL ||
        rules->wait_ms == NULL || rules->query == NULL || rules->poll == NULL ||
        rules->lookup_refused == NULL || rules->lookup_failed == NULL ||
        rules->resolved == NULL || rules->io_failed == NULL || rules->datagram == NULL ||
        rules->cancel == NULL || rules->link_ended == NULL || rules->shutdown == NULL ||
        rules->running == NULL || rules->result == NULL || rules->utc == NULL ||
        rules->rtt_ms == NULL || rules->ignored == NULL || port->lock == NULL ||
        port->unlock == NULL || port->now == NULL) {
        return ZN_STATUS_INVALID;
    }
    memset(t, 0, sizeof(*t));
    t->rules = *rules;
    t->port = *port;
    t->resolver = resolver;
    t->udp = udp;
    return ZN_STATUS_OK;
}

zn_status_t zn_time_query(zn_time_t *t, const zn_identity_t *identity, const char *host,
                          size_t length, uint16_t port, uint32_t *id, uint32_t *wait_ms) {
    if (wait_ms != NULL) {
        *wait_ms = 0;
    }
    if (identity == NULL || host == NULL || id == NULL || length == 0 ||
        length > ZN_TIME_HOST_MAX) {
        return ZN_STATUS_INVALID;
    }
    char name[ZN_TIME_HOST_MAX + 1];
    for (size_t i = 0; i < length; i++) {
        char c = host[i];
        if (c >= 'A' && c <= 'Z') {
            c = (char)(c - 'A' + 'a');
        }
        if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' || c == '-')) {
            return ZN_STATUS_INVALID;
        }
        name[i] = c;
    }
    uint32_t qid = 0;
    uint32_t wait = 0;
    switch (t->rules.query(t->rules.ctx, port, now(t), &qid, &wait)) {
    case ZN_TIME_REFUSED_NONE:
        break;
    case ZN_TIME_REFUSED_PORT:
        return ZN_STATUS_INVALID;
    case ZN_TIME_REFUSED_RUNNING:
        return ZN_STATUS_BUSY;
    default:
        if (wait_ms != NULL) {
            *wait_ms = wait;
        }
        return ZN_STATUS_WOULD_BLOCK;
    }
    // The last query released everything when it ended.
    t->id = qid;
    t->identity = *identity;
    t->operation++;
    if (t->operation == 0) {
        t->operation = 1;
    }
    t->server_port = port;
    t->counted = false;
    memcpy(t->host, name, length);
    t->host[length] = 0;
    t->host_length = (uint8_t)length;
    t->stats.queries++;
    *id = qid;
    return ZN_STATUS_OK;
}

// The lookup found address: open and connect the endpoint, take the cookie,
// let the rules build the request and send it once.
static void send_request(zn_time_t *t, uint32_t address) {
    lock(t);
    zn_status_t rc = zn_udp_open(t->udp, &t->identity, t->identity.interface_epoch, 0, 0);
    if (rc == ZN_STATUS_OK) {
        t->endpoint = true;
        rc = zn_udp_connect(t->udp, &t->identity, address, t->server_port);
    }
    unlock(t);
    if (rc != ZN_STATUS_OK) {
        t->rules.io_failed(t->rules.ctx, t->id, detail_of(rc), now(t));
        return;
    }
    uint8_t cookie[ZN_TIME_COOKIE];
    if (t->port.random == NULL || !t->port.random(t->port.ctx, cookie, sizeof(cookie))) {
        t->rules.io_failed(t->rules.ctx, t->id, RANDOM_FAILED, now(t));
        return;
    }
    uint8_t request[ZN_TIME_MESSAGE];
    if (!t->rules.resolved(t->rules.ctx, t->id, address, cookie, now(t), request)) {
        return;
    }
    lock(t);
    rc = zn_udp_send(t->udp, &t->identity, 0, 0, request, sizeof(request));
    unlock(t);
    if (rc != ZN_STATUS_OK) {
        t->rules.io_failed(t->rules.ctx, t->id, detail_of(rc), now(t));
        return;
    }
    t->stats.sent++;
}

static void start_lookup(zn_time_t *t) {
    zn_resolver_answer_t answer;
    zn_status_t rc = zn_resolver_start(t->resolver, &t->identity, t->operation, t->host,
                                       t->host_length, &answer);
    t->stats.lookups++;
    if (rc == ZN_STATUS_WOULD_BLOCK) {
        t->resolving = true;
    } else if (rc == ZN_STATUS_OK) {
        uint32_t address;
        memcpy(&address, answer.address, 4);
        send_request(t, address);
    } else {
        // Not started: V1 raises from dns_start before it records the
        // lookup, so no interval runs.
        t->rules.lookup_refused(t->rules.ctx, t->id, detail_of(rc));
    }
}

static void take_lookup(zn_time_t *t) {
    zn_resolver_answer_t answer;
    zn_status_t rc = zn_resolver_take(t->resolver, &t->identity, t->operation, &answer);
    if (rc == ZN_STATUS_WOULD_BLOCK) {
        return;
    }
    t->resolving = false; // OK, IO and CANCELLED free the entry, STALE has none
    if (rc == ZN_STATUS_OK) {
        uint32_t address;
        memcpy(&address, answer.address, 4);
        send_request(t, address);
    } else if (rc == ZN_STATUS_CANCELLED) {
        // An interface epoch change: the lookup belonged to the old link.
        t->rules.link_ended(t->rules.ctx, t->link);
    } else {
        t->rules.lookup_failed(t->rules.ctx, t->id, detail_of(rc), now(t));
    }
}

static void read_replies(zn_time_t *t) {
    for (unsigned i = 0; i < ZN_TIME_READS && running(t); i++) {
        uint8_t buf[READ_MAX];
        zn_udp_meta_t meta;
        lock(t);
        zn_status_t rc = zn_udp_recv(t->udp, &t->identity, buf, sizeof(buf), &meta);
        unlock(t);
        if (rc == ZN_STATUS_WOULD_BLOCK) {
            return;
        }
        if (rc == ZN_STATUS_CANCELLED) {
            t->rules.link_ended(t->rules.ctx, t->link);
            return;
        }
        if (rc != ZN_STATUS_OK) {
            t->rules.io_failed(t->rules.ctx, t->id, detail_of(rc), now(t));
            return;
        }
        t->stats.reads++;
        t->rules.datagram(t->rules.ctx, t->id, meta.address, meta.port, buf, meta.length, now(t));
    }
}

void zn_time_step(zn_time_t *t, uint8_t link, bool up) {
    t->link = link;
    int down = (!up || t->left) ? (int)link : -1;
    // The rules run even without a query, to drop old clock references.
    uint32_t start = t->rules.poll(t->rules.ctx, now(t), down);
    if (start != 0 && start == t->id) {
        start_lookup(t);
    }
    if (running(t) && t->resolving) {
        take_lookup(t);
    }
    if (running(t) && t->endpoint) {
        read_replies(t);
    }
    settle(t);
}

void zn_time_cancel(zn_time_t *t, uint32_t id) {
    if (id == 0 || id != t->id) {
        return;
    }
    t->rules.cancel(t->rules.ctx, id);
    settle(t);
}

void zn_time_leave(zn_time_t *t, uint8_t link) {
    t->link = link;
    t->left = true;
    t->rules.link_ended(t->rules.ctx, link);
    settle(t);
}

void zn_time_join(zn_time_t *t, uint8_t link) {
    t->link = link;
    t->left = false;
    t->rules.link_ended(t->rules.ctx, link);
    settle(t);
}

void zn_time_shutdown(zn_time_t *t) {
    t->left = true;
    t->rules.shutdown(t->rules.ctx);
    settle(t);
}

bool zn_time_result(zn_time_t *t, uint32_t id, uint8_t *code, uint32_t *detail) {
    return id != 0 && t->rules.result(t->rules.ctx, id, code, detail);
}

bool zn_time_utc(zn_time_t *t, uint32_t id, uint32_t *seconds) {
    return id != 0 && t->rules.utc(t->rules.ctx, id, now(t), seconds);
}

bool zn_time_rtt_ms(zn_time_t *t, uint32_t id, int32_t *rtt) {
    return id != 0 && t->rules.rtt_ms(t->rules.ctx, id, rtt);
}

bool zn_time_ignored(zn_time_t *t, uint32_t id, uint32_t *count) {
    return id != 0 && t->rules.ignored(t->rules.ctx, id, count);
}

uint32_t zn_time_wait_ms(zn_time_t *t) {
    return t->rules.wait_ms(t->rules.ctx, now(t));
}

bool zn_time_holds(const zn_time_t *t) {
    return t->resolving || t->endpoint;
}

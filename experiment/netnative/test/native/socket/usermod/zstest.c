// SPDX-License-Identifier: Apache-2.0
//
// `_zstest`: plays the runtime and the service around firmware/runtime/
// znet_socket.c on the unix port.
//
// The runtime part is zi_port_bound(): instance() binds a slot and a
// generation to the calling thread, and none is system code.
//
// The service is a model of the contracts in znet_socket.h, written from the
// documents of the rows it will sit on, not from their code:
//
//  - udp.h (N27): a datagram socket owns an endpoint with a ring of two
//    datagrams of at most 1,200 bytes; a longer datagram keeps its first 1,200
//    bytes and its size; a zero-length datagram is data; a full ring drops the
//    new datagram; broadcast needs the opt-in; a send to a multicast group
//    opts the endpoint in (TTL 1).
//  - multicast.h (N53): a group record is one lwIP join per group and is shared
//    by reference count; the mDNS responder holds its own use of
//    224.0.0.251, which a leave never removes; four records and eight
//    memberships; a membership belongs to an endpoint and ends with it, and
//    with the interface epoch.
//  - admission.rs (N56): a connect and an accepted connection are admitted as
//    durable peers against a total and a per-owner cap, refusal never evicts,
//    every entry is released once, by close, owner stop, shutdown or the
//    interface epoch.
//  - tcp_listen.h (N54): a listener queues at most `backlog` connections; an
//    accepted stream does not depend on its listener; a refused or abandoned
//    queued connection is aborted.
//
// Single threaded. Faults are injected with force() (the next call of an
// operation returns a given value without doing anything), alloc_fail() and
// child_owner().

#include <string.h>

#include "py/mperrno.h"
#include "py/runtime.h"

#include "net_abi.h"
#include "zeniba_ipc_py.h"
#include "znet_poll.h"
#include "znet_socket.h"

#define MAX_RES 8u
#define MAX_PEND 4u
#define RX_CAP 4096u
#define TX_CAP 16384u
#define DG_RING 2u
#define DG_MAX 1200u
#define MC_RECORDS 4u
#define MC_MEMBERS 8u
#define LOCAL_IP0 10
#define LOCAL_IP3 2

enum { ST_NEW, ST_LISTEN, ST_CONNECTING, ST_CONNECTED, ST_ENDED };
enum {
    OP_OPEN, OP_CLOSE, OP_BIND, OP_LISTEN, OP_ACCEPT, OP_CONNECT, OP_SEND, OP_RECV, OP_SENDTO, OP_RECVFROM,
    OP_NAME, OP_OPTION, OP_TAKE_ERROR, OP_OWNER_STOPPED, OP_SHUTDOWN, OP_POLL, OP_COUNT
};
static const char *const op_names[OP_COUNT] = {
    "open", "close", "bind", "listen", "accept", "connect", "send", "recv", "sendto", "recvfrom",
    "name", "option", "take_error", "owner_stopped", "shutdown", "poll",
};

typedef struct {
    uint8_t ip[4];
    uint16_t port;
} peer_t;

typedef struct {
    uint16_t size, length;
    peer_t from;
    uint8_t data[DG_MAX];
} dgram_t;

typedef struct {
    uint8_t ip[4];
    uint16_t port;
    uint16_t length;
    uint8_t data[DG_MAX];
} sent_t;

#define SENT_MAX 8u

typedef struct {
    bool used;
    zn_identity_t id;
    uint8_t kind;
    uint8_t state;
    bool bound;
    uint8_t lip[4];
    uint16_t lport;
    bool connected;
    peer_t remote;
    bool admitted;
    uint8_t backlog;
    peer_t pending[MAX_PEND];
    uint8_t npending;
    uint8_t rx[RX_CAP];
    uint32_t rx_len;
    bool fin;
    int32_t err;     // sticky error of I/O
    int32_t pending_err; // SO_ERROR
    uint32_t window; // bytes the peer still takes
    uint8_t tx[TX_CAP];
    uint32_t tx_len;
    dgram_t ring[DG_RING];
    uint8_t head, count;
    sent_t sent[SENT_MAX];
    uint8_t nsent;
    bool reuse, bcast, optin;
    uint8_t ttl;
} res_t;

typedef struct {
    uint8_t group[4];
    uint16_t refs;
} mrec_t;

typedef struct {
    bool used;
    uint8_t res;
    uint8_t group[4];
} mmem_t;

static res_t res[MAX_RES];
static mrec_t mrec[MC_RECORDS];
static mmem_t mmem[MC_MEMBERS];
static uint32_t mc_joins, mc_leaves;
static uint32_t sequence;
static uint32_t epoch = 1;
static bool link_up = true;
static uint32_t cap_durable = 4, cap_owner = 4;
static uint32_t adm_admitted, adm_released;
static uint32_t aborted_conns;
static uint16_t next_port = 49152;
static uint32_t calls[OP_COUNT];
static struct {
    bool armed;
    int op;
    int32_t value;
} force_state;
static bool alloc_armed;
static bool force_ready_armed;
static uint32_t force_ready_bits;
static bool open_owner_set;
static uint8_t open_owner_slot;
static uint32_t open_owner_gen;
static bool child_owner_set;
static uint8_t child_owner_slot;
static uint32_t child_owner_gen;
static bool service_on;
static bool inst_set;
static uint8_t inst_slot;
static uint32_t inst_gen;

// ---- the runtime ---------------------------------------------------------

#ifndef ZSTEST_EXTERNAL_RUNTIME
void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    if (!inst_set) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance"));
    }
    *slot = inst_slot;
    *generation = inst_gen;
}
#endif

void zstest_alloc_hook(void) {
    if (alloc_armed) {
        alloc_armed = false;
        mp_raise_type(&mp_type_MemoryError);
    }
}

// ---- the model -----------------------------------------------------------

#define FORCE(which) \
    do { \
        calls[which]++; \
        if (force_state.armed && force_state.op == (which)) { \
            force_state.armed = false; \
            return force_state.value; \
        } \
    } while (0)

static res_t *find(const zn_identity_t *id) {
    if (id->index >= MAX_RES) {
        return NULL;
    }
    res_t *r = &res[id->index];
    if (!r->used || memcmp(&r->id, id, sizeof(*id)) != 0) {
        return NULL;
    }
    return r;
}

static bool is_multicast(const uint8_t ip[4]) {
    return ip[0] >= 224 && ip[0] <= 239;
}

static bool is_broadcast(const uint8_t ip[4]) {
    return ip[0] == 255 && ip[1] == 255 && ip[2] == 255 && ip[3] == 255;
}

static bool is_zero(const uint8_t ip[4]) {
    return (ip[0] | ip[1] | ip[2] | ip[3]) == 0;
}

static void num_ip(uint32_t n, uint8_t ip[4]) {
    ip[0] = n >> 24;
    ip[1] = n >> 16;
    ip[2] = n >> 8;
    ip[3] = n;
}

// -- admission (N56)

static uint32_t durable_total(void) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        n += res[i].used && res[i].admitted;
    }
    return n;
}

static uint32_t durable_of(uint8_t slot, uint32_t generation) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        n += res[i].used && res[i].admitted && res[i].id.slot == slot && res[i].id.generation == generation;
    }
    return n;
}

static bool admit(res_t *r) {
    if (durable_total() >= cap_durable || durable_of(r->id.slot, r->id.generation) >= cap_owner) {
        return false;
    }
    r->admitted = true;
    adm_admitted++;
    return true;
}

static void release(res_t *r) {
    if (r->admitted) {
        r->admitted = false;
        adm_released++;
    }
}

// -- multicast (N53)

static uint32_t lwip_uses(const uint8_t group[4]) {
    uint32_t n = 0;
    static const uint8_t mdns[4] = { 224, 0, 0, 251 };
    if (memcmp(group, mdns, 4) == 0) {
        n++; // the mDNS responder's own use
    }
    for (uint32_t i = 0; i < MC_RECORDS; ++i) {
        if (mrec[i].refs > 0 && memcmp(mrec[i].group, group, 4) == 0) {
            n++;
        }
    }
    return n;
}

static mmem_t *member_of(uint8_t index, const uint8_t group[4]) {
    for (uint32_t i = 0; i < MC_MEMBERS; ++i) {
        if (mmem[i].used && mmem[i].res == index && memcmp(mmem[i].group, group, 4) == 0) {
            return &mmem[i];
        }
    }
    return NULL;
}

static void member_drop(mmem_t *m) {
    for (uint32_t i = 0; i < MC_RECORDS; ++i) {
        if (mrec[i].refs > 0 && memcmp(mrec[i].group, m->group, 4) == 0) {
            if (--mrec[i].refs == 0) {
                mc_leaves++; // the last member leaves lwIP's group
            }
            break;
        }
    }
    m->used = false;
}

static void members_release(uint8_t index) {
    for (uint32_t i = 0; i < MC_MEMBERS; ++i) {
        if (mmem[i].used && mmem[i].res == index) {
            member_drop(&mmem[i]);
        }
    }
}

static bool has_members(uint8_t index) {
    for (uint32_t i = 0; i < MC_MEMBERS; ++i) {
        if (mmem[i].used && mmem[i].res == index) {
            return true;
        }
    }
    return false;
}

// -- resources

static void abort_pending(res_t *r) {
    aborted_conns += r->npending;
    r->npending = 0;
}

static void free_res(res_t *r) {
    if (!r->used) {
        return;
    }
    members_release((uint8_t)(r - res));
    release(r);
    abort_pending(r);
    memset(r, 0, sizeof(*r));
}

static bool port_taken(const res_t *self, uint8_t kind, const uint8_t ip[4], uint16_t port) {
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        const res_t *o = &res[i];
        if (o == self || !o->used || o->kind != kind || !o->bound || o->lport != port || o->state == ST_ENDED) {
            continue;
        }
        if (is_zero(o->lip) || is_zero(ip) || memcmp(o->lip, ip, 4) == 0) {
            return true;
        }
    }
    return false;
}

static int32_t autobind(res_t *r) {
    if (r->bound) {
        return 0;
    }
    uint16_t port;
    do {
        port = next_port++;
        if (next_port == 0) {
            next_port = 49152;
        }
    } while (port_taken(r, r->kind, (const uint8_t[4]){ 0, 0, 0, 0 }, port));
    r->bound = true;
    memset(r->lip, 0, 4);
    r->lport = port;
    return 0;
}

static int32_t live_check(const res_t *r) {
    return r->state == ST_ENDED ? -ZNSK_E_CONNABORTED : 0;
}

static int32_t svc_open(void *ctx, uint8_t slot, uint32_t generation, uint8_t kind, zn_identity_t *out) {
    (void)ctx;
    FORCE(OP_OPEN);
    if (kind != ZNSK_STREAM && kind != ZNSK_DGRAM) {
        return -ZNSK_E_INVAL;
    }
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        if (!res[i].used) {
            res_t *r = &res[i];
            memset(r, 0, sizeof(*r));
            r->used = true;
            r->kind = kind;
            r->ttl = 1;
            r->id.vm_epoch = 1;
            r->id.generation = generation;
            r->id.interface_epoch = epoch;
            r->id.sequence = ++sequence;
            r->id.index = (uint16_t)i;
            r->id.slot = slot;
            if (open_owner_set) {
                open_owner_set = false;
                r->id.slot = open_owner_slot;
                r->id.generation = open_owner_gen;
            }
            *out = r->id;
            return 0;
        }
    }
    return -ZNSK_E_NOMEM;
}

static int32_t svc_close(void *ctx, const zn_identity_t *id) {
    (void)ctx;
    FORCE(OP_CLOSE);
    res_t *r = find(id);
    if (r != NULL) {
        free_res(r);
    }
    return 0;
}

static int32_t svc_bind(void *ctx, const zn_identity_t *id, const znsk_addr_t *local) {
    (void)ctx;
    FORCE(OP_BIND);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t live = live_check(r);
    if (live < 0) {
        return live;
    }
    if (!link_up) {
        return -ZNSK_E_NETDOWN;
    }
    if (r->bound || r->state != ST_NEW) {
        return -ZNSK_E_INVAL;
    }
    // The wildcard, or the interface's own address.
    if (!is_zero(local->ip) && !(local->ip[0] == LOCAL_IP0 && local->ip[1] == 0 && local->ip[2] == 0 && local->ip[3] == LOCAL_IP3) &&
        !(r->kind == ZNSK_DGRAM && is_multicast(local->ip))) {
        return -ZNSK_E_ADDRNOTAVAIL;
    }
    uint16_t port = local->port;
    if (port == 0) {
        r->bound = false;
        memcpy(r->lip, local->ip, 4);
        autobind(r);
        memcpy(r->lip, local->ip, 4);
        return 0;
    }
    if (port_taken(r, r->kind, local->ip, port)) {
        return -ZNSK_E_ADDRINUSE;
    }
    r->bound = true;
    memcpy(r->lip, local->ip, 4);
    r->lport = port;
    return 0;
}

static int32_t svc_listen(void *ctx, const zn_identity_t *id, uint8_t backlog) {
    (void)ctx;
    FORCE(OP_LISTEN);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t live = live_check(r);
    if (live < 0) {
        return live;
    }
    if (r->kind != ZNSK_STREAM || r->state != ST_NEW || backlog < 1 || backlog > ZNSK_BACKLOG_MAX) {
        return -ZNSK_E_INVAL;
    }
    if (!link_up) {
        return -ZNSK_E_NETDOWN;
    }
    autobind(r);
    r->backlog = backlog;
    r->state = ST_LISTEN;
    return 0;
}

static int32_t svc_accept(void *ctx, const zn_identity_t *id, zn_identity_t *child, znsk_addr_t *peer) {
    (void)ctx;
    FORCE(OP_ACCEPT);
    res_t *l = find(id);
    if (l == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t live = live_check(l);
    if (live < 0) {
        return live;
    }
    if (l->state != ST_LISTEN) {
        return -ZNSK_E_INVAL;
    }
    if (l->npending == 0) {
        return -ZNSK_E_AGAIN;
    }
    peer_t p = l->pending[0];
    memmove(&l->pending[0], &l->pending[1], sizeof(peer_t) * (MAX_PEND - 1u));
    l->npending--;
    zn_identity_t cid;
    int32_t rc = svc_open(NULL, l->id.slot, l->id.generation, ZNSK_STREAM, &cid);
    calls[OP_OPEN]--; // an internal open is not a guest call
    if (rc < 0) {
        aborted_conns++;
        return rc;
    }
    res_t *c = find(&cid);
    if (!admit(c)) {
        // Refused: abort the connection, release the entry, evict nothing.
        aborted_conns++;
        memset(c, 0, sizeof(*c));
        return -ZNSK_E_NOMEM;
    }
    c->state = ST_CONNECTED;
    c->bound = true;
    memcpy(c->lip, l->lip, 4);
    c->lport = l->lport;
    c->connected = true;
    c->remote = p;
    c->window = 1u << 20;
    if (child_owner_set) {
        child_owner_set = false;
        c->id.slot = child_owner_slot;
        c->id.generation = child_owner_gen;
        cid = c->id;
    }
    *child = cid;
    memcpy(peer->ip, p.ip, 4);
    peer->port = p.port;
    return 0;
}

static int32_t svc_connect(void *ctx, const zn_identity_t *id, const znsk_addr_t *remote) {
    (void)ctx;
    FORCE(OP_CONNECT);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t live = live_check(r);
    if (live < 0) {
        return live;
    }
    if (r->kind == ZNSK_DGRAM) {
        if (is_zero(remote->ip) || remote->port == 0 || is_multicast(remote->ip)) {
            return -ZNSK_E_INVAL;
        }
        autobind(r);
        r->connected = true;
        memcpy(r->remote.ip, remote->ip, 4);
        r->remote.port = remote->port;
        return 0;
    }
    if (r->state == ST_CONNECTING) {
        return -ZNSK_E_ALREADY;
    }
    if (r->state == ST_CONNECTED) {
        return -ZNSK_E_ISCONN;
    }
    if (r->state != ST_NEW) {
        return -ZNSK_E_INVAL;
    }
    if (is_zero(remote->ip) || remote->port == 0) {
        return -ZNSK_E_INVAL;
    }
    if (!link_up) {
        return -ZNSK_E_NETDOWN;
    }
    if (!admit(r)) {
        return -ZNSK_E_NOMEM;
    }
    autobind(r);
    r->state = ST_CONNECTING;
    r->remote.port = remote->port;
    memcpy(r->remote.ip, remote->ip, 4);
    r->window = 1u << 20;
    return -ZNSK_E_INPROGRESS;
}

static int32_t svc_send(void *ctx, const zn_identity_t *id, const void *buf, uint32_t len) {
    (void)ctx;
    FORCE(OP_SEND);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t live = live_check(r);
    if (live < 0) {
        return live;
    }
    if (r->err != 0) {
        return -r->err;
    }
    if (r->state == ST_CONNECTING) {
        return -ZNSK_E_AGAIN;
    }
    if (r->state != ST_CONNECTED) {
        return -ZNSK_E_NOTCONN;
    }
    if (len == 0) {
        return 0;
    }
    if (r->window == 0 || r->tx_len >= TX_CAP) {
        return -ZNSK_E_AGAIN;
    }
    uint32_t n = len < r->window ? len : r->window;
    if (n > TX_CAP - r->tx_len) {
        n = TX_CAP - r->tx_len;
    }
    memcpy(r->tx + r->tx_len, buf, n);
    r->tx_len += n;
    r->window -= n;
    return (int32_t)n;
}

static int32_t svc_recv(void *ctx, const zn_identity_t *id, void *buf, uint32_t cap) {
    (void)ctx;
    FORCE(OP_RECV);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t live = live_check(r);
    if (live < 0) {
        return live;
    }
    if (r->state == ST_CONNECTING) {
        return -ZNSK_E_AGAIN;
    }
    if (r->state != ST_CONNECTED) {
        return -ZNSK_E_NOTCONN;
    }
    if (r->rx_len > 0) {
        uint32_t n = cap < r->rx_len ? cap : r->rx_len;
        memcpy(buf, r->rx, n);
        memmove(r->rx, r->rx + n, r->rx_len - n);
        r->rx_len -= n;
        return (int32_t)n;
    }
    if (r->fin) {
        return 0;
    }
    if (r->err != 0) {
        return -r->err;
    }
    return -ZNSK_E_AGAIN;
}

static int32_t svc_sendto(void *ctx, const zn_identity_t *id, const void *buf, uint32_t len, const znsk_addr_t *to) {
    (void)ctx;
    FORCE(OP_SENDTO);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t live = live_check(r);
    if (live < 0) {
        return live;
    }
    if (len > DG_MAX) {
        return -ZNSK_E_MSGSIZE;
    }
    peer_t dest;
    if (to == NULL) {
        if (!r->connected) {
            return -ZNSK_E_NOTCONN;
        }
        dest = r->remote;
    } else {
        memcpy(dest.ip, to->ip, 4);
        dest.port = to->port;
    }
    if (dest.port == 0 || is_zero(dest.ip)) {
        return -ZNSK_E_INVAL;
    }
    if (is_broadcast(dest.ip) && !r->bcast) {
        return -ZNSK_E_INVAL;
    }
    if (!link_up) {
        return -ZNSK_E_NETDOWN;
    }
    if (is_multicast(dest.ip) && !r->optin) {
        r->optin = true; // the first multicast send opts the endpoint in, TTL 1
        r->ttl = 1;
    }
    autobind(r);
    if (r->nsent < SENT_MAX) {
        sent_t *s = &r->sent[r->nsent++];
        memcpy(s->ip, dest.ip, 4);
        s->port = dest.port;
        s->length = (uint16_t)len;
        memcpy(s->data, buf, len);
    }
    return (int32_t)len;
}

static int32_t svc_recvfrom(void *ctx, const zn_identity_t *id, void *buf, uint32_t cap, znsk_meta_t *meta) {
    (void)ctx;
    FORCE(OP_RECVFROM);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t live = live_check(r);
    if (live < 0) {
        return live;
    }
    if (r->count == 0) {
        return -ZNSK_E_AGAIN;
    }
    dgram_t *d = &r->ring[r->head];
    uint32_t n = cap < d->length ? cap : d->length;
    memcpy(buf, d->data, n);
    memcpy(meta->from.ip, d->from.ip, 4);
    meta->from.port = d->from.port;
    meta->size = d->size;
    meta->truncated = n < d->size;
    r->head = (uint8_t)((r->head + 1u) % DG_RING);
    r->count--;
    return (int32_t)n;
}

static int32_t svc_name(void *ctx, const zn_identity_t *id, bool peer, znsk_addr_t *out) {
    (void)ctx;
    FORCE(OP_NAME);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t live = live_check(r);
    if (live < 0) {
        return live;
    }
    if (peer) {
        if (!r->connected && r->state != ST_CONNECTED) {
            return -ZNSK_E_NOTCONN;
        }
        memcpy(out->ip, r->remote.ip, 4);
        out->port = r->remote.port;
        return 0;
    }
    memcpy(out->ip, r->lip, 4);
    out->port = r->bound ? r->lport : 0;
    return 0;
}

static int32_t svc_option(void *ctx, const zn_identity_t *id, uint8_t option, uint32_t a, uint32_t b) {
    (void)ctx;
    (void)b;
    FORCE(OP_OPTION);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t live = live_check(r);
    if (live < 0) {
        return live;
    }
    uint8_t group[4];
    switch (option) {
        case ZNSK_OPT_REUSEADDR:
            r->reuse = a != 0;
            return 0;
        case ZNSK_OPT_BROADCAST:
            if (r->kind != ZNSK_DGRAM) {
                return -ZNSK_E_OPNOTSUPP;
            }
            r->bcast = a != 0;
            return 0;
        case ZNSK_OPT_MCAST_TTL:
            if (r->kind != ZNSK_DGRAM) {
                return -ZNSK_E_OPNOTSUPP;
            }
            if (a > 255) {
                return -ZNSK_E_INVAL;
            }
            r->ttl = (uint8_t)a;
            r->optin = true;
            return 0;
        case ZNSK_OPT_JOIN:
        case ZNSK_OPT_LEAVE:
            if (r->kind != ZNSK_DGRAM) {
                return -ZNSK_E_OPNOTSUPP;
            }
            if (!r->bound) {
                return -ZNSK_E_INVAL;
            }
            num_ip(a, group);
            if (!is_multicast(group) || (group[0] == 224 && group[1] == 0 && group[2] == 0 && group[3] == 1)) {
                return -ZNSK_E_INVAL;
            }
            if (option == ZNSK_OPT_JOIN) {
                if (member_of((uint8_t)(r - res), group) != NULL) {
                    return -ZNSK_E_ADDRINUSE;
                }
                mmem_t *slot = NULL;
                for (uint32_t i = 0; i < MC_MEMBERS && slot == NULL; ++i) {
                    if (!mmem[i].used) {
                        slot = &mmem[i];
                    }
                }
                mrec_t *rec = NULL;
                mrec_t *freerec = NULL;
                for (uint32_t i = 0; i < MC_RECORDS; ++i) {
                    if (mrec[i].refs > 0 && memcmp(mrec[i].group, group, 4) == 0) {
                        rec = &mrec[i];
                    } else if (mrec[i].refs == 0 && freerec == NULL) {
                        freerec = &mrec[i];
                    }
                }
                if (slot == NULL || (rec == NULL && freerec == NULL)) {
                    return -ZNSK_E_NOMEM;
                }
                if (rec == NULL) {
                    rec = freerec;
                    memcpy(rec->group, group, 4);
                    mc_joins++; // the first member joins lwIP's group
                }
                rec->refs++;
                slot->used = true;
                slot->res = (uint8_t)(r - res);
                memcpy(slot->group, group, 4);
                r->optin = true;
                return 0;
            }
            {
                mmem_t *m = member_of((uint8_t)(r - res), group);
                if (m == NULL) {
                    return -ZNSK_E_INVAL;
                }
                member_drop(m);
                return 0;
            }
        default:
            return -ZNSK_E_OPNOTSUPP;
    }
}

// Readiness by the contract of znet_socket.h: what a call would do now,
// without a side effect. Written from that text, not from any transport row.
static int32_t svc_poll(void *ctx, const zn_identity_t *id, uint32_t *ready) {
    (void)ctx;
    FORCE(OP_POLL);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    if (force_ready_armed) {
        force_ready_armed = false;
        *ready = force_ready_bits;
        return 0;
    }
    uint32_t f = 0;
    if (r->kind == ZNSK_DGRAM) {
        if (r->state == ST_ENDED) {
            f = ZNSK_READY_IN | ZNSK_READY_ERR;
        } else {
            f |= r->count > 0 ? ZNSK_READY_IN : 0;
            f |= link_up ? ZNSK_READY_OUT : 0;
        }
        *ready = f;
        return 0;
    }
    switch (r->state) {
        case ST_ENDED:
            f = ZNSK_READY_IN | ZNSK_READY_ERR | ZNSK_READY_HUP;
            break;
        case ST_NEW:
            f = r->pending_err != 0 ? ZNSK_READY_ERR | ZNSK_READY_HUP : 0;
            break;
        case ST_LISTEN:
            f = r->npending > 0 ? ZNSK_READY_IN : 0;
            break;
        case ST_CONNECTING:
            break;
        default: // ST_CONNECTED
            if (r->rx_len > 0 || r->fin) {
                f |= ZNSK_READY_IN;
            }
            if (r->err != 0) {
                f |= ZNSK_READY_IN | ZNSK_READY_HUP;
            } else if (r->window > 0 && r->tx_len < TX_CAP) {
                f |= ZNSK_READY_OUT;
            }
            if (r->pending_err != 0) {
                f |= ZNSK_READY_ERR;
            }
            break;
    }
    *ready = f;
    return 0;
}

static int32_t svc_take_error(void *ctx, const zn_identity_t *id) {
    (void)ctx;
    FORCE(OP_TAKE_ERROR);
    res_t *r = find(id);
    if (r == NULL) {
        return -ZNSK_E_BADF;
    }
    int32_t e = r->pending_err;
    r->pending_err = 0;
    return -e;
}

static void svc_owner_stopped(void *ctx, uint8_t slot, uint32_t generation) {
    (void)ctx;
    calls[OP_OWNER_STOPPED]++;
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        if (res[i].used && res[i].id.slot == slot && res[i].id.generation == generation) {
            free_res(&res[i]);
        }
    }
}

static void svc_shutdown(void *ctx) {
    (void)ctx;
    calls[OP_SHUTDOWN]++;
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        free_res(&res[i]);
    }
}

static const znsk_service_t fake_service = {
    .open = svc_open,
    .close = svc_close,
    .bind = svc_bind,
    .listen = svc_listen,
    .accept = svc_accept,
    .connect = svc_connect,
    .send = svc_send,
    .recv = svc_recv,
    .sendto = svc_sendto,
    .recvfrom = svc_recvfrom,
    .name = svc_name,
    .option = svc_option,
    .poll = svc_poll,
    .take_error = svc_take_error,
    .owner_stopped = svc_owner_stopped,
    .shutdown = svc_shutdown,
};

// ---- Python side ---------------------------------------------------------

static res_t *res_arg(mp_obj_t index) {
    mp_int_t i = mp_obj_get_int(index);
    if (i < 0 || i >= (mp_int_t)MAX_RES || !res[i].used) {
        mp_raise_ValueError(MP_ERROR_TEXT("no such resource"));
    }
    return &res[i];
}

static void ip_arg(mp_obj_t obj, uint8_t ip[4]) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(obj, &b, MP_BUFFER_READ);
    if (b.len != 4) {
        mp_raise_ValueError(MP_ERROR_TEXT("ip is 4 bytes"));
    }
    memcpy(ip, b.buf, 4);
}

static mp_obj_t zs_reset(void) {
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        memset(&res[i], 0, sizeof(res[i]));
    }
    memset(mrec, 0, sizeof(mrec));
    memset(mmem, 0, sizeof(mmem));
    mc_joins = mc_leaves = 0;

    epoch = 1;
    link_up = true;
    cap_durable = 4;
    cap_owner = 4;
    adm_admitted = adm_released = 0;
    aborted_conns = 0;
    next_port = 49152;
    memset(calls, 0, sizeof(calls));
    force_state.armed = false;
    alloc_armed = false;
    force_ready_armed = false;
    child_owner_set = false;
    open_owner_set = false;
    inst_set = false;
    znsk_reset();
    znpl_reset();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zs_reset_obj, zs_reset);

static mp_obj_t zs_service(mp_obj_t on) {
    service_on = mp_obj_is_true(on);
    znsk_bind(service_on ? &fake_service : NULL, NULL);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zs_service_obj, zs_service);

static mp_obj_t zs_instance(size_t n_args, const mp_obj_t *args) {
    if (args[0] == mp_const_none) {
        inst_set = false;
        return mp_const_none;
    }
    inst_set = true;
    inst_slot = (uint8_t)mp_obj_get_int(args[0]);
    inst_gen = n_args > 1 ? (uint32_t)mp_obj_get_int(args[1]) : 1u;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zs_instance_obj, 1, 2, zs_instance);

static mp_obj_t zs_stats(void) {
    znsk_stats_t s = znsk_stats();
    mp_obj_t items[6] = {
        mp_obj_new_int_from_uint(s.opened), mp_obj_new_int_from_uint(s.accepted), mp_obj_new_int_from_uint(s.refused),
        mp_obj_new_int_from_uint(s.closed), mp_obj_new_int_from_uint(s.finalised), mp_obj_new_int_from_uint(s.bad_result),
    };
    return mp_obj_new_tuple(6, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zs_stats_obj, zs_stats);

static mp_obj_t zs_calls(mp_obj_t name) {
    const char *n = mp_obj_str_get_str(name);
    for (uint32_t i = 0; i < OP_COUNT; ++i) {
        if (strcmp(n, op_names[i]) == 0) {
            return mp_obj_new_int_from_uint(calls[i]);
        }
    }
    mp_raise_ValueError(MP_ERROR_TEXT("op"));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zs_calls_obj, zs_calls);

static mp_obj_t zs_live(size_t n_args, const mp_obj_t *args) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        if (!res[i].used) {
            continue;
        }
        if (n_args == 2 && (res[i].id.slot != mp_obj_get_int(args[0]) || res[i].id.generation != (uint32_t)mp_obj_get_int(args[1]))) {
            continue;
        }
        n++;
    }
    return mp_obj_new_int_from_uint(n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zs_live_obj, 0, 2, zs_live);

static mp_obj_t zs_owner_stopped(mp_obj_t slot, mp_obj_t gen) {
    znsk_owner_stopped((uint8_t)mp_obj_get_int(slot), (uint32_t)mp_obj_get_int(gen));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zs_owner_stopped_obj, zs_owner_stopped);

static mp_obj_t zs_shutdown(void) {
    znsk_shutdown();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zs_shutdown_obj, zs_shutdown);

static mp_obj_t zs_set_caps(mp_obj_t durable, mp_obj_t owner) {
    cap_durable = (uint32_t)mp_obj_get_int(durable);
    cap_owner = (uint32_t)mp_obj_get_int(owner);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zs_set_caps_obj, zs_set_caps);

// (admitted, released, live admitted entries, aborted incoming connections)
static mp_obj_t zs_admission(void) {
    mp_obj_t items[4] = {
        mp_obj_new_int_from_uint(adm_admitted), mp_obj_new_int_from_uint(adm_released),
        mp_obj_new_int_from_uint(durable_total()), mp_obj_new_int_from_uint(aborted_conns),
    };
    return mp_obj_new_tuple(4, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zs_admission_obj, zs_admission);

static mp_obj_t zs_set_link(mp_obj_t up) {
    link_up = mp_obj_is_true(up);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zs_set_link_obj, zs_set_link);

// An address change or link down: the old interface epoch ends. Resources
// stay until the owner closes them; admission and memberships go at once.
static mp_obj_t zs_interface_change(void) {
    epoch++;
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        res_t *r = &res[i];
        if (!r->used || r->id.interface_epoch == epoch) {
            continue;
        }
        members_release((uint8_t)i);
        release(r);
        abort_pending(r);
        r->state = ST_ENDED;
    }
    return mp_obj_new_int_from_uint(epoch);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zs_interface_change_obj, zs_interface_change);

static mp_obj_t zs_peer_connect(mp_obj_t port, mp_obj_t ip, mp_obj_t peer_port) {
    mp_int_t p = mp_obj_get_int(port);
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        res_t *l = &res[i];
        if (l->used && l->state == ST_LISTEN && l->lport == p) {
            if (l->npending >= l->backlog) {
                return mp_const_false; // lwIP ignores the SYN: the peer retries
            }
            peer_t *q = &l->pending[l->npending++];
            ip_arg(ip, q->ip);
            q->port = (uint16_t)mp_obj_get_int(peer_port);
            return mp_const_true;
        }
    }
    return mp_const_false;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zs_peer_connect_obj, zs_peer_connect);

static mp_obj_t zs_connect_result(mp_obj_t index, mp_obj_t code) {
    res_t *r = res_arg(index);
    mp_int_t c = mp_obj_get_int(code);
    if (r->state != ST_CONNECTING) {
        mp_raise_ValueError(MP_ERROR_TEXT("not connecting"));
    }
    if (c == 0) {
        r->state = ST_CONNECTED;
        r->connected = true;
    } else {
        // The connect failed: the PCB is gone, so is the admission entry.
        r->state = ST_NEW;
        r->pending_err = (int32_t)c;
        r->connected = false;
        release(r);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zs_connect_result_obj, zs_connect_result);

static mp_obj_t zs_peer_send(mp_obj_t index, mp_obj_t data) {
    res_t *r = res_arg(index);
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    uint32_t n = b.len < RX_CAP - r->rx_len ? (uint32_t)b.len : RX_CAP - r->rx_len;
    memcpy(r->rx + r->rx_len, b.buf, n);
    r->rx_len += n;
    return mp_obj_new_int_from_uint(n);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zs_peer_send_obj, zs_peer_send);

static mp_obj_t zs_peer_fin(mp_obj_t index) {
    res_arg(index)->fin = true;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zs_peer_fin_obj, zs_peer_fin);

static mp_obj_t zs_peer_reset(mp_obj_t index, mp_obj_t code) {
    res_t *r = res_arg(index);
    r->err = (int32_t)mp_obj_get_int(code);
    r->pending_err = r->err;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zs_peer_reset_obj, zs_peer_reset);

// What the peer received, and the window it gives back.
static mp_obj_t zs_peer_read(mp_obj_t index) {
    res_t *r = res_arg(index);
    mp_obj_t out = mp_obj_new_bytes(r->tx, r->tx_len);
    r->window += r->tx_len;
    r->tx_len = 0;
    return out;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zs_peer_read_obj, zs_peer_read);

static mp_obj_t zs_set_window(mp_obj_t index, mp_obj_t n) {
    res_arg(index)->window = (uint32_t)mp_obj_get_int(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zs_set_window_obj, zs_set_window);

// inject(port, ip, peer_port, data[, dst[, size]]): a datagram for the
// endpoint bound to port; returns whether it was queued.
static mp_obj_t zs_inject(size_t n_args, const mp_obj_t *args) {
    mp_int_t port = mp_obj_get_int(args[0]);
    peer_t from;
    ip_arg(args[1], from.ip);
    from.port = (uint16_t)mp_obj_get_int(args[2]);
    mp_buffer_info_t b;
    mp_get_buffer_raise(args[3], &b, MP_BUFFER_READ);
    uint8_t dst[4] = { 0, 0, 0, 0 };
    if (n_args > 4) {
        ip_arg(args[4], dst);
    }
    uint32_t size = n_args > 5 ? (uint32_t)mp_obj_get_int(args[5]) : (uint32_t)b.len;
    for (uint32_t i = 0; i < MAX_RES; ++i) {
        res_t *r = &res[i];
        if (!r->used || r->kind != ZNSK_DGRAM || !r->bound || r->lport != port || r->state == ST_ENDED) {
            continue;
        }
        if (is_multicast(dst) && (!r->optin || member_of((uint8_t)i, dst) == NULL)) {
            continue;
        }
        if (is_broadcast(dst) && !r->bcast) {
            continue;
        }
        if (r->connected && memcmp(r->remote.ip, from.ip, 4) != 0) {
            continue;
        }
        if (r->count >= DG_RING) {
            return mp_const_false;
        }
        dgram_t *d = &r->ring[(r->head + r->count) % DG_RING];
        d->size = (uint16_t)size;
        d->length = b.len > DG_MAX ? DG_MAX : (uint16_t)b.len;
        d->from = from;
        memcpy(d->data, b.buf, d->length);
        r->count++;
        return mp_const_true;
    }
    return mp_const_false;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zs_inject_obj, 4, 6, zs_inject);

// sent(index): a list of (ip, port, data) of the datagrams the endpoint sent.
static mp_obj_t zs_sent(mp_obj_t index) {
    res_t *r = res_arg(index);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (uint32_t i = 0; i < r->nsent; ++i) {
        mp_obj_t items[3] = {
            mp_obj_new_bytes(r->sent[i].ip, 4), MP_OBJ_NEW_SMALL_INT(r->sent[i].port),
            mp_obj_new_bytes(r->sent[i].data, r->sent[i].length),
        };
        mp_obj_list_append(list, mp_obj_new_tuple(3, items));
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zs_sent_obj, zs_sent);

static mp_obj_t zs_mcast_uses(mp_obj_t group) {
    uint8_t g[4];
    ip_arg(group, g);
    return mp_obj_new_int_from_uint(lwip_uses(g));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zs_mcast_uses_obj, zs_mcast_uses);

// (memberships, records, joins, leaves)
static mp_obj_t zs_mcast(void) {
    uint32_t members = 0, records = 0;
    for (uint32_t i = 0; i < MC_MEMBERS; ++i) {
        members += mmem[i].used;
    }
    for (uint32_t i = 0; i < MC_RECORDS; ++i) {
        records += mrec[i].refs > 0;
    }
    mp_obj_t items[4] = {
        mp_obj_new_int_from_uint(members), mp_obj_new_int_from_uint(records),
        mp_obj_new_int_from_uint(mc_joins), mp_obj_new_int_from_uint(mc_leaves),
    };
    return mp_obj_new_tuple(4, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zs_mcast_obj, zs_mcast);

static mp_obj_t zs_force(mp_obj_t op, mp_obj_t value) {
    const char *n = mp_obj_str_get_str(op);
    for (int i = 0; i < OP_COUNT; ++i) {
        if (strcmp(n, op_names[i]) == 0) {
            force_state.armed = true;
            force_state.op = i;
            force_state.value = (int32_t)mp_obj_get_int(value);
            return mp_const_none;
        }
    }
    mp_raise_ValueError(MP_ERROR_TEXT("op"));
}
static MP_DEFINE_CONST_FUN_OBJ_2(zs_force_obj, zs_force);

// The next poll() returns 0 with these bits, whatever the resource is.
static mp_obj_t zs_force_ready(mp_obj_t bits) {
    force_ready_armed = true;
    force_ready_bits = (uint32_t)mp_obj_get_int(bits);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zs_force_ready_obj, zs_force_ready);

// (poll passes, waits rejected) of znet_poll.c.
static mp_obj_t zs_poll_stats(void) {
    znpl_stats_t s = znpl_stats();
    mp_obj_t items[2] = { mp_obj_new_int_from_uint(s.polls), mp_obj_new_int_from_uint(s.rejected) };
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zs_poll_stats_obj, zs_poll_stats);

static mp_obj_t zs_alloc_fail(void) {
    alloc_armed = true;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zs_alloc_fail_obj, zs_alloc_fail);

static mp_obj_t zs_open_owner(mp_obj_t slot, mp_obj_t gen) {
    open_owner_set = true;
    open_owner_slot = (uint8_t)mp_obj_get_int(slot);
    open_owner_gen = (uint32_t)mp_obj_get_int(gen);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zs_open_owner_obj, zs_open_owner);

static mp_obj_t zs_child_owner(mp_obj_t slot, mp_obj_t gen) {
    child_owner_set = true;
    child_owner_slot = (uint8_t)mp_obj_get_int(slot);
    child_owner_gen = (uint32_t)mp_obj_get_int(gen);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zs_child_owner_obj, zs_child_owner);

// (kind, state, backlog, reuse, broadcast, ttl, port, multicast opt-in, admitted)
static mp_obj_t zs_info(mp_obj_t index) {
    res_t *r = res_arg(index);
    mp_obj_t items[9] = {
        MP_OBJ_NEW_SMALL_INT(r->kind), MP_OBJ_NEW_SMALL_INT(r->state), MP_OBJ_NEW_SMALL_INT(r->backlog),
        mp_obj_new_bool(r->reuse), mp_obj_new_bool(r->bcast), MP_OBJ_NEW_SMALL_INT(r->ttl),
        MP_OBJ_NEW_SMALL_INT(r->bound ? r->lport : 0), mp_obj_new_bool(r->optin), mp_obj_new_bool(r->admitted),
    };
    return mp_obj_new_tuple(9, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zs_info_obj, zs_info);

static mp_obj_t zs_status_error(mp_obj_t op, mp_obj_t status) {
    return mp_obj_new_int(znsk_error_from_status((uint8_t)mp_obj_get_int(op), (zn_status_t)mp_obj_get_int(status)));
}
static MP_DEFINE_CONST_FUN_OBJ_2(zs_status_error_obj, zs_status_error);

static mp_obj_t zs_has_members(mp_obj_t index) {
    return mp_obj_new_bool(has_members((uint8_t)mp_obj_get_int(index)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zs_has_members_obj, zs_has_members);

static const mp_rom_map_elem_t zs_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zstest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zs_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_service), MP_ROM_PTR(&zs_service_obj) },
    { MP_ROM_QSTR(MP_QSTR_instance), MP_ROM_PTR(&zs_instance_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zs_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_calls), MP_ROM_PTR(&zs_calls_obj) },
    { MP_ROM_QSTR(MP_QSTR_live), MP_ROM_PTR(&zs_live_obj) },
    { MP_ROM_QSTR(MP_QSTR_owner_stopped), MP_ROM_PTR(&zs_owner_stopped_obj) },
    { MP_ROM_QSTR(MP_QSTR_shutdown), MP_ROM_PTR(&zs_shutdown_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_caps), MP_ROM_PTR(&zs_set_caps_obj) },
    { MP_ROM_QSTR(MP_QSTR_admission), MP_ROM_PTR(&zs_admission_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_link), MP_ROM_PTR(&zs_set_link_obj) },
    { MP_ROM_QSTR(MP_QSTR_interface_change), MP_ROM_PTR(&zs_interface_change_obj) },
    { MP_ROM_QSTR(MP_QSTR_peer_connect), MP_ROM_PTR(&zs_peer_connect_obj) },
    { MP_ROM_QSTR(MP_QSTR_connect_result), MP_ROM_PTR(&zs_connect_result_obj) },
    { MP_ROM_QSTR(MP_QSTR_peer_send), MP_ROM_PTR(&zs_peer_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_peer_fin), MP_ROM_PTR(&zs_peer_fin_obj) },
    { MP_ROM_QSTR(MP_QSTR_peer_reset), MP_ROM_PTR(&zs_peer_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_peer_read), MP_ROM_PTR(&zs_peer_read_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_window), MP_ROM_PTR(&zs_set_window_obj) },
    { MP_ROM_QSTR(MP_QSTR_inject), MP_ROM_PTR(&zs_inject_obj) },
    { MP_ROM_QSTR(MP_QSTR_sent), MP_ROM_PTR(&zs_sent_obj) },
    { MP_ROM_QSTR(MP_QSTR_mcast_uses), MP_ROM_PTR(&zs_mcast_uses_obj) },
    { MP_ROM_QSTR(MP_QSTR_mcast), MP_ROM_PTR(&zs_mcast_obj) },
    { MP_ROM_QSTR(MP_QSTR_has_members), MP_ROM_PTR(&zs_has_members_obj) },
    { MP_ROM_QSTR(MP_QSTR_force), MP_ROM_PTR(&zs_force_obj) },
    { MP_ROM_QSTR(MP_QSTR_alloc_fail), MP_ROM_PTR(&zs_alloc_fail_obj) },
    { MP_ROM_QSTR(MP_QSTR_force_ready), MP_ROM_PTR(&zs_force_ready_obj) },
    { MP_ROM_QSTR(MP_QSTR_poll_stats), MP_ROM_PTR(&zs_poll_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_child_owner), MP_ROM_PTR(&zs_child_owner_obj) },
    { MP_ROM_QSTR(MP_QSTR_open_owner), MP_ROM_PTR(&zs_open_owner_obj) },
    { MP_ROM_QSTR(MP_QSTR_info), MP_ROM_PTR(&zs_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_status_error), MP_ROM_PTR(&zs_status_error_obj) },
};
static MP_DEFINE_CONST_DICT(zs_globals, zs_globals_table);

const mp_obj_module_t zstest_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zs_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zstest, zstest_module);

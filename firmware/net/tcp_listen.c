// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP TCP listener (plan row N54). See tcp_listen.h for the contract,
// the collision, reuse and backlog rules, the PCB identity rule and the lock
// rules.
#include "tcp_listen.h"

#include <stddef.h>
#include <string.h>

#include "lwip/priv/tcp_priv.h" // tcp_listen_pcbs, tcp_active_pcbs
#include "queue.h"

_Static_assert(ZN_TCP_LISTEN_INDICES == ZN_QUEUE_INDICES, "one entry per queue index");
_Static_assert(ZN_TCP_LISTEN_INDICES <= 32u && ZN_TCP_LISTEN_BACKLOG_MAX <= 4u,
               "a queued token's index and slot fit the low seven bits");

// The table the lwIP callbacks resolve tokens against.
static zn_tcp_listen_t *registered;

#define TOKEN_TAG_MASK 0xffffffu
#define TOKEN_QUEUED 0x80u
#define TOKEN_LOW(token) ((token) & 0xffu)

static int identity_equal(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence &&
           a->index == b->index && a->slot == b->slot && a->reserved == b->reserved;
}

static void notify(zn_tcp_listen_t *t, const zn_tcp_listen_entry_t *e, uint32_t flags) {
    t->signal(t->ctx, e->identity.index, e->identity.sequence, flags);
}

static uint32_t next_token(zn_tcp_listen_t *t, uint32_t low) {
    t->counter = (t->counter + 1u) & TOKEN_TAG_MASK;
    if (t->counter == 0)
        t->counter = 1;
    return t->counter << 8 | low;
}

static void detach(struct tcp_pcb *pcb) {
    tcp_arg(pcb, NULL);
    tcp_recv(pcb, NULL);
    tcp_sent(pcb, NULL);
    tcp_err(pcb, NULL);
    tcp_poll(pcb, NULL, 0);
}

// The OPEN entry a listener callback argument names, or NULL.
static zn_tcp_listen_entry_t *lookup_listener(void *arg) {
    uint32_t token = (uint32_t)(uintptr_t)arg;
    zn_tcp_listen_t *t = registered;
    if (t == NULL || token == 0 || (TOKEN_LOW(token) & TOKEN_QUEUED) != 0 ||
        TOKEN_LOW(token) >= ZN_TCP_LISTEN_INDICES)
        return NULL;
    zn_tcp_listen_entry_t *e = &t->entries[TOKEN_LOW(token)];
    if (e->token != token || e->pcb == NULL || e->info.state != ZN_TCP_LISTEN_OPEN)
        return NULL;
    return e;
}

// The queued connection a callback argument names, or NULL. pcb NULL skips
// the PCB comparison (err callback).
static zn_tcp_listen_pending_t *lookup_queued(void *arg, const struct tcp_pcb *pcb,
                                              zn_tcp_listen_entry_t **owner) {
    uint32_t token = (uint32_t)(uintptr_t)arg;
    zn_tcp_listen_t *t = registered;
    if (t == NULL || token == 0 || (TOKEN_LOW(token) & TOKEN_QUEUED) == 0)
        return NULL;
    uint32_t index = (TOKEN_LOW(token) & 0x7fu) >> 2;
    uint32_t slot = TOKEN_LOW(token) & 3u;
    if (index >= ZN_TCP_LISTEN_INDICES || slot >= ZN_TCP_LISTEN_BACKLOG_MAX)
        return NULL;
    zn_tcp_listen_entry_t *e = &t->entries[index];
    if (slot >= e->info.queued)
        return NULL;
    zn_tcp_listen_pending_t *q = &e->queue[slot];
    if (q->token != token || q->pcb == NULL || (pcb != NULL && q->pcb != pcb))
        return NULL;
    *owner = e;
    return q;
}

// ---- the queue -----------------------------------------------------------

static void queued_install(zn_tcp_listen_pending_t *q);

// Removes slot i, moving later connections forward. Moved connections get a
// token for their new slot.
static void queue_remove(zn_tcp_listen_t *t, zn_tcp_listen_entry_t *e, uint32_t i) {
    uint32_t index = e->identity.index;
    for (uint32_t k = i; k + 1u < e->info.queued; k++) {
        e->queue[k] = e->queue[k + 1u];
        e->queue[k].token = next_token(t, TOKEN_QUEUED | index << 2 | k);
        queued_install(&e->queue[k]);
    }
    e->info.queued--;
    memset(&e->queue[e->info.queued], 0, sizeof(e->queue[0]));
}

// Aborts every queued connection: handlers off first, then RST.
static void queue_abort(zn_tcp_listen_t *t, zn_tcp_listen_entry_t *e) {
    for (uint32_t k = 0; k < e->info.queued; k++) {
        struct tcp_pcb *pcb = e->queue[k].pcb;
        memset(&e->queue[k], 0, sizeof(e->queue[0]));
        detach(pcb);
        tcp_abort(pcb); // also gives the backlog place back
        t->aborted++;
    }
    e->info.queued = 0;
}

// Aborts the half-open connections of a listening PCB, so neither they nor
// their PCBs outlive it. lwIP would otherwise keep them until its SYN timer.
static void abort_half_open(zn_tcp_listen_t *t, const struct tcp_pcb *lpcb) {
    struct tcp_pcb *p = tcp_active_pcbs;
    while (p != NULL) {
        if (p->state == SYN_RCVD && p->listener == (const struct tcp_pcb_listen *)lpcb) {
            // Nothing of ours is installed on a half-open PCB.
            tcp_abort(p); // unlinks p: walk again from the start
            t->aborted++;
            p = tcp_active_pcbs;
            continue;
        }
        p = p->next;
    }
}

// Ends an OPEN entry: listening PCB closed, half-open and queued
// connections aborted.
static void end(zn_tcp_listen_t *t, zn_tcp_listen_entry_t *e, zn_status_t status,
                uint8_t reason) {
    struct tcp_pcb *lpcb = e->pcb;
    e->pcb = NULL;
    e->token = 0;
    e->info.state = ZN_TCP_LISTEN_ENDED;
    e->info.status = status;
    e->info.reason = reason;
    queue_abort(t, e);
    if (lpcb != NULL) {
        abort_half_open(t, lpcb);
        tcp_arg(lpcb, NULL);
        tcp_accept(lpcb, NULL);
        (void)tcp_close(lpcb); // a listening PCB is freed at once, always ERR_OK
    }
}

// ---- lwIP callbacks ------------------------------------------------------

static err_t on_queued_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)err;
    zn_tcp_listen_entry_t *e = NULL;
    zn_tcp_listen_pending_t *q = lookup_queued(arg, pcb, &e);
    if (q == NULL) {
        // Late: the connection is no longer queued here.
        if (registered != NULL)
            registered->late++;
        if (p != NULL)
            pbuf_free(p);
        detach(pcb);
        tcp_abort(pcb);
        return ERR_ABRT;
    }
    if (p != NULL)
        return ERR_MEM; // lwIP keeps it as refused data for the taker
    q->fin = 1;
    return ERR_OK;
}

static void on_queued_err(void *arg, err_t err) {
    // lwIP has freed the PCB or is about to: never touch it.
    (void)err;
    zn_tcp_listen_t *t = registered;
    zn_tcp_listen_entry_t *e = NULL;
    zn_tcp_listen_pending_t *q = lookup_queued(arg, NULL, &e);
    if (q == NULL) {
        if (t != NULL)
            t->late++;
        return;
    }
    q->pcb = NULL;
    t->lost++;
    queue_remove(t, e, (uint32_t)(q - e->queue));
}

// A connection that nobody took in time: it gives its backlog place and its
// PCB back. An accepted stream has N31's poll handler instead of this one.
static err_t on_queued_poll(void *arg, struct tcp_pcb *pcb) {
    zn_tcp_listen_entry_t *e = NULL;
    zn_tcp_listen_pending_t *q = lookup_queued(arg, pcb, &e);
    if (q == NULL ||
        (uint16_t)(tcp_ticks - q->since) < ZN_TCP_LISTEN_WAIT_MS / TCP_SLOW_INTERVAL)
        return ERR_OK;
    zn_tcp_listen_t *t = registered;
    q->pcb = NULL;
    t->aborted++;
    queue_remove(t, e, (uint32_t)(q - e->queue));
    detach(pcb);
    tcp_abort(pcb); // also gives the backlog place back
    return ERR_ABRT;
}

static void queued_install(zn_tcp_listen_pending_t *q) {
    tcp_arg(q->pcb, (void *)(uintptr_t)q->token);
    tcp_recv(q->pcb, on_queued_recv);
    tcp_err(q->pcb, on_queued_err);
    tcp_poll(q->pcb, on_queued_poll, 1); // every TCP_SLOW_INTERVAL
}

static err_t on_accept(void *arg, struct tcp_pcb *pcb, err_t err) {
    zn_tcp_listen_t *t = registered;
    if (pcb == NULL || err != ERR_OK) {
        // lwIP could not allocate a PCB for a SYN; the peer retries.
        if (t != NULL)
            t->no_pcb++;
        return ERR_OK;
    }
    zn_tcp_listen_entry_t *e = lookup_listener(arg);
    if (e == NULL) {
        if (t != NULL)
            t->late++;
        detach(pcb);
        tcp_abort(pcb);
        return ERR_ABRT;
    }
    if (e->info.queued >= e->info.backlog) {
        t->overflow++;
        detach(pcb);
        tcp_abort(pcb);
        return ERR_ABRT;
    }
    uint32_t k = e->info.queued;
    zn_tcp_listen_pending_t *q = &e->queue[k];
    memset(q, 0, sizeof(*q));
    q->pcb = pcb;
    q->token = next_token(t, TOKEN_QUEUED | (uint32_t)e->identity.index << 2 | k);
    q->since = (uint16_t)tcp_ticks;
    e->info.queued++;
    t->queued++;
    queued_install(q);
    // Counts against the backlog until taken, lost or aborted.
    tcp_backlog_delayed(pcb);
    if (k == 0)
        notify(t, e, ZN_TCP_LISTEN_SIGNAL_ACCEPTABLE);
    return ERR_OK;
}

// ---- interface -----------------------------------------------------------

zn_status_t zn_tcp_listen_init(zn_tcp_listen_t *t,
                               void (*signal)(void *, uint16_t, uint32_t, uint32_t), void *ctx) {
    if (t == NULL || signal == NULL)
        return ZN_STATUS_INVALID;
    memset(t, 0, sizeof(*t));
    t->signal = signal;
    t->ctx = ctx;
    registered = t;
    return ZN_STATUS_OK;
}

// 1 when a listening PCB serves port on an address that overlaps address.
static int port_listened(uint32_t address, uint16_t port) {
    for (struct tcp_pcb_listen *l = tcp_listen_pcbs.listen_pcbs; l != NULL; l = l->next) {
        if (l->local_port != port)
            continue;
        uint32_t other = ip4_addr_get_u32(ip_2_ip4(&l->local_ip));
        if (other == 0 || other == address)
            return 1;
    }
    return 0;
}

zn_status_t zn_tcp_listen_open(zn_tcp_listen_t *t, const zn_identity_t *id,
                               uint32_t interface_epoch, uint32_t address, uint16_t port,
                               uint8_t backlog) {
    if (t == NULL || id == NULL || id->reserved != 0 || id->index >= ZN_TCP_LISTEN_INDICES)
        return ZN_STATUS_INVALID;
    if (address == 0 || port == 0 || backlog == 0 || backlog > ZN_TCP_LISTEN_BACKLOG_MAX)
        return ZN_STATUS_INVALID;
    if (id->interface_epoch != interface_epoch)
        return ZN_STATUS_STALE;
    zn_tcp_listen_entry_t *e = &t->entries[id->index];
    if (e->info.state != ZN_TCP_LISTEN_FREE)
        return ZN_STATUS_BUSY;
    if (port_listened(address, port)) {
        t->refused++;
        return ZN_STATUS_BUSY;
    }

    struct tcp_pcb *pcb = tcp_new_ip_type(IPADDR_TYPE_V4);
    if (pcb == NULL)
        return ZN_STATUS_NO_SPACE;
    ip_set_option(pcb, SOF_REUSEADDR);
    ip_addr_t local;
    ip_addr_set_ip4_u32_val(local, address);
    err_t err = tcp_bind(pcb, &local, port);
    if (err != ERR_OK) {
        tcp_abort(pcb); // never left CLOSED: frees it, sends nothing
        if (err == ERR_USE) {
            t->refused++;
            return ZN_STATUS_BUSY;
        }
        return ZN_STATUS_IO;
    }
    struct tcp_pcb *lpcb = tcp_listen_with_backlog_and_err(pcb, backlog, &err);
    if (lpcb == NULL) {
        // On failure lwIP leaves the bound PCB ours.
        tcp_abort(pcb);
        if (err == ERR_USE) {
            t->refused++;
            return ZN_STATUS_BUSY;
        }
        return err == ERR_MEM ? ZN_STATUS_NO_SPACE : ZN_STATUS_IO;
    }

    registered = t;
    memset(e, 0, sizeof(*e));
    e->identity = *id;
    e->pcb = lpcb;
    e->token = next_token(t, id->index);
    e->info.state = ZN_TCP_LISTEN_OPEN;
    e->info.status = ZN_STATUS_OK;
    e->info.backlog = backlog;
    e->info.port = port;
    e->info.address = address;
    tcp_arg(lpcb, (void *)(uintptr_t)e->token);
    tcp_accept(lpcb, on_accept);
    t->opened++;
    return ZN_STATUS_OK;
}

static zn_tcp_listen_entry_t *find(const zn_tcp_listen_t *t, const zn_identity_t *id) {
    if (t == NULL || id == NULL || id->index >= ZN_TCP_LISTEN_INDICES)
        return NULL;
    const zn_tcp_listen_entry_t *e = &t->entries[id->index];
    if (e->info.state == ZN_TCP_LISTEN_FREE || !identity_equal(&e->identity, id))
        return NULL;
    return (zn_tcp_listen_entry_t *)e;
}

zn_status_t zn_tcp_listen_accept(zn_tcp_listen_t *t, const zn_identity_t *id, zn_tcp_rx_t *rx,
                                 const zn_identity_t *stream) {
    zn_tcp_listen_entry_t *e = find(t, id);
    if (e == NULL)
        return ZN_STATUS_STALE;
    if (rx == NULL || stream == NULL)
        return ZN_STATUS_INVALID;
    if (e->info.state != ZN_TCP_LISTEN_OPEN)
        return e->info.status;
    if (stream->vm_epoch != id->vm_epoch || stream->interface_epoch != id->interface_epoch)
        return ZN_STATUS_STALE;
    if (e->info.queued == 0)
        return ZN_STATUS_WOULD_BLOCK;
    zn_tcp_listen_pending_t q = e->queue[0];
    // N31 installs its handlers over ours in this call, or touches nothing.
    zn_status_t st = zn_tcp_rx_adopt_pcb(rx, stream, q.pcb, q.fin);
    if (st != ZN_STATUS_OK)
        return st;
    registered = t;
    e->queue[0].pcb = NULL;
    queue_remove(t, e, 0);
    tcp_backlog_accepted(q.pcb);
    t->accepted++;
    return ZN_STATUS_OK;
}

zn_status_t zn_tcp_listen_info(const zn_tcp_listen_t *t, const zn_identity_t *id,
                               zn_tcp_listen_info_t *out) {
    const zn_tcp_listen_entry_t *e = find(t, id);
    if (e == NULL || out == NULL)
        return ZN_STATUS_STALE;
    *out = e->info;
    return ZN_STATUS_OK;
}

uint32_t zn_tcp_listen_interface(zn_tcp_listen_t *t, uint32_t interface_epoch) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < ZN_TCP_LISTEN_INDICES; i++) {
        zn_tcp_listen_entry_t *e = &t->entries[i];
        if (e->info.state == ZN_TCP_LISTEN_OPEN && e->identity.interface_epoch != interface_epoch) {
            end(t, e, ZN_STATUS_CANCELLED, ZN_TCP_LISTEN_REASON_INTERFACE);
            notify(t, e, ZN_TCP_LISTEN_SIGNAL_ENDED);
            n++;
        }
    }
    return n;
}

uint32_t zn_tcp_listen_reset(zn_tcp_listen_t *t, uint32_t vm_epoch) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < ZN_TCP_LISTEN_INDICES; i++) {
        zn_tcp_listen_entry_t *e = &t->entries[i];
        if (e->info.state == ZN_TCP_LISTEN_FREE || e->identity.vm_epoch == vm_epoch)
            continue;
        if (e->info.state == ZN_TCP_LISTEN_OPEN) {
            end(t, e, ZN_STATUS_CANCELLED, ZN_TCP_LISTEN_REASON_RESET);
            n++;
        }
        memset(e, 0, sizeof(*e));
    }
    return n;
}

zn_status_t zn_tcp_listen_close(zn_tcp_listen_t *t, const zn_identity_t *id) {
    zn_tcp_listen_entry_t *e = find(t, id);
    if (e == NULL)
        return ZN_STATUS_STALE;
    if (e->info.state == ZN_TCP_LISTEN_OPEN)
        end(t, e, ZN_STATUS_CLOSED, ZN_TCP_LISTEN_REASON_NONE);
    memset(e, 0, sizeof(*e));
    return ZN_STATUS_OK;
}

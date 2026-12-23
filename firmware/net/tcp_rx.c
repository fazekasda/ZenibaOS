// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP TCP stream receive (plan row N31). See tcp_rx.h for the
// contract, the retention and credit rules, the callback context shared with
// N32 and the lock rules.
#include "tcp_rx.h"

#include <string.h>

#include "lwip/priv/tcp_priv.h" // tcp_process_refused_data
#include "queue.h"

_Static_assert(ZN_TCP_RX_INDICES == ZN_QUEUE_INDICES, "one entry per queue index");
_Static_assert(ZN_TCP_RX_INDICES <= 0xffu, "the index fits the low token byte");

// The table the lwIP callbacks resolve tokens against.
static zn_tcp_rx_t *registered;

#define TOKEN_INDEX(token) ((token) & 0xffu)
#define TOKEN_TAG_MASK 0xffffffu

static int identity_equal(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence &&
           a->index == b->index && a->slot == b->slot && a->reserved == b->reserved;
}

static void notify(zn_tcp_rx_t *rx, const zn_tcp_rx_entry_t *e, uint32_t flags) {
    rx->signal(rx->ctx, e->identity.index, e->identity.sequence, flags);
}

// A read would not return WOULD_BLOCK.
static int readable(const zn_tcp_rx_entry_t *e) {
    return e->chain != NULL || e->info.fin || e->info.state != ZN_TCP_RX_OPEN;
}

// The entry a callback argument names, or NULL for a late callback.
static zn_tcp_rx_entry_t *lookup(void *arg, const struct tcp_pcb *pcb) {
    uint32_t token = (uint32_t)(uintptr_t)arg;
    zn_tcp_rx_t *rx = registered;
    if (rx == NULL || token == 0)
        return NULL;
    uint32_t index = TOKEN_INDEX(token);
    if (index >= ZN_TCP_RX_INDICES)
        return NULL;
    zn_tcp_rx_entry_t *e = &rx->entries[index];
    if (e->token != token || e->pcb == NULL || (pcb != NULL && e->pcb != pcb))
        return NULL;
    return e;
}

static void detach(struct tcp_pcb *pcb) {
    tcp_arg(pcb, NULL);
    tcp_recv(pcb, NULL);
    tcp_sent(pcb, NULL);
    tcp_err(pcb, NULL);
    tcp_poll(pcb, NULL, 0);
}

static zn_status_t lwip_status(err_t err) {
    switch (err) {
    case ERR_MEM:
    case ERR_BUF:
        return ZN_STATUS_NO_SPACE;
    case ERR_RST:
    case ERR_CLSD:
    case ERR_ABRT:
        return ZN_STATUS_CLOSED;
    default:
        return ZN_STATUS_IO;
    }
}

static void drop_chain(zn_tcp_rx_t *rx, zn_tcp_rx_entry_t *e) {
    if (e->chain != NULL) {
        rx->pool_pbufs -= e->pbufs;
        rx->pool_bytes -= e->info.queued;
        pbuf_free(e->chain);
    }
    e->chain = NULL;
    e->pbufs = 0;
    e->info.queued = 0;
}

// Ends an OPEN entry: handlers off, PCB aborted, bytes dropped.
static void end(zn_tcp_rx_t *rx, zn_tcp_rx_entry_t *e, uint8_t reason) {
    int was = readable(e);
    struct tcp_pcb *pcb = e->pcb;
    e->pcb = NULL;
    e->token = 0;
    e->info.state = ZN_TCP_RX_ENDED;
    e->info.status = ZN_STATUS_CANCELLED;
    e->info.reason = reason;
    drop_chain(rx, e);
    if (pcb != NULL) {
        detach(pcb);
        tcp_abort(pcb);
    }
    if (!was)
        notify(rx, e, ZN_TCP_RX_SIGNAL_READABLE);
}

// ---- lwIP callbacks ------------------------------------------------------

static err_t on_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)err; // lwIP 2.2.1 always passes ERR_OK
    zn_tcp_rx_t *rx = registered;
    zn_tcp_rx_entry_t *e = lookup(arg, pcb);
    if (e == NULL) {
        // A late callback: the PCB is not ours, or no longer.
        if (rx != NULL)
            rx->late++;
        if (p != NULL)
            pbuf_free(p);
        detach(pcb);
        tcp_abort(pcb);
        return ERR_ABRT;
    }
    int was = readable(e);
    if (p == NULL) {
        e->info.fin = 1;
    } else {
        uint16_t clen = pbuf_clen(p);
        if (e->chain != NULL) {
            if (e->info.queued + p->tot_len > rx->stream_max ||
                rx->pool_pbufs + clen > rx->pool_pbufs_max) {
                rx->refused++;
                return ERR_MEM; // lwIP keeps it whole as refused data
            }
            pbuf_cat(e->chain, p);
        } else {
            e->chain = p; // never refused for good: bounded by the window
        }
        e->pbufs = (uint16_t)(e->pbufs + clen);
        e->info.queued += p->tot_len;
        rx->pool_pbufs += clen;
        rx->pool_bytes += p->tot_len;
        if (rx->pool_pbufs > rx->peak_pbufs)
            rx->peak_pbufs = rx->pool_pbufs;
        if (rx->pool_bytes > rx->peak_bytes)
            rx->peak_bytes = rx->pool_bytes;
        rx->kept++;
    }
    if (!was)
        notify(rx, e, ZN_TCP_RX_SIGNAL_READABLE);
    return ERR_OK;
}

static void on_err(void *arg, err_t err) {
    // lwIP has freed the PCB or is about to: never touch it.
    zn_tcp_rx_t *rx = registered;
    zn_tcp_rx_entry_t *e = lookup(arg, NULL);
    if (e == NULL) {
        if (rx != NULL)
            rx->late++;
        return;
    }
    uint32_t flags = ZN_TCP_RX_SIGNAL_LOST | (readable(e) ? 0u : ZN_TCP_RX_SIGNAL_READABLE);
    e->pcb = NULL;
    e->token = 0;
    e->info.state = ZN_TCP_RX_LOST;
    e->info.reason = ZN_TCP_RX_REASON_LWIP;
    e->info.lwip_err = (int8_t)err;
    e->info.status = lwip_status(err);
    notify(rx, e, flags);
}

// The transmit side's callbacks: forwarded to the hooks, never late.
static err_t on_sent(void *arg, struct tcp_pcb *pcb, u16_t len) {
    zn_tcp_rx_t *rx = registered;
    zn_tcp_rx_entry_t *e = lookup(arg, pcb);
    if (e == NULL) {
        if (rx != NULL)
            rx->late++;
        return ERR_OK;
    }
    uint32_t wake = rx->hooks.sent != NULL
                        ? rx->hooks.sent(rx->hooks.ctx, e->identity.index, pcb, len)
                        : 0u;
    if (wake != 0)
        notify(rx, e, wake << ZN_TCP_RX_SIGNAL_TX_SHIFT);
    return ERR_OK;
}

static err_t on_poll(void *arg, struct tcp_pcb *pcb) {
    zn_tcp_rx_t *rx = registered;
    zn_tcp_rx_entry_t *e = lookup(arg, pcb);
    if (e == NULL) {
        if (rx != NULL)
            rx->late++;
        return ERR_OK;
    }
    uint32_t wake =
        rx->hooks.poll != NULL ? rx->hooks.poll(rx->hooks.ctx, e->identity.index, pcb) : 0u;
    if (wake != 0)
        notify(rx, e, wake << ZN_TCP_RX_SIGNAL_TX_SHIFT);
    return ERR_OK;
}

// ---- interface -----------------------------------------------------------

void zn_tcp_rx_hooks(zn_tcp_rx_t *rx, const zn_tcp_rx_hooks_t *hooks) {
    if (rx == NULL)
        return;
    if (hooks != NULL)
        rx->hooks = *hooks;
    else
        memset(&rx->hooks, 0, sizeof(rx->hooks));
}

zn_status_t zn_tcp_rx_init(zn_tcp_rx_t *rx,
                           void (*signal)(void *, uint16_t, uint32_t, uint32_t), void *ctx,
                           uint32_t stream_max, uint32_t pool_pbufs_max) {
    if (rx == NULL || signal == NULL || stream_max == 0 || stream_max > 0xffffu ||
        pool_pbufs_max == 0)
        return ZN_STATUS_INVALID;
    memset(rx, 0, sizeof(*rx));
    rx->signal = signal;
    rx->ctx = ctx;
    rx->stream_max = stream_max;
    rx->pool_pbufs_max = pool_pbufs_max;
    registered = rx;
    return ZN_STATUS_OK;
}

static zn_tcp_rx_entry_t *find(const zn_tcp_rx_t *rx, const zn_identity_t *id) {
    if (rx == NULL || id == NULL || id->index >= ZN_TCP_RX_INDICES)
        return NULL;
    const zn_tcp_rx_entry_t *e = &rx->entries[id->index];
    if (e->info.state == ZN_TCP_RX_FREE || !identity_equal(&e->identity, id))
        return NULL;
    return (zn_tcp_rx_entry_t *)e;
}

zn_status_t zn_tcp_rx_adopt(zn_tcp_rx_t *rx, zn_tcp_connect_t *connect, const zn_identity_t *id) {
    if (rx == NULL || connect == NULL || id == NULL || id->index >= ZN_TCP_RX_INDICES)
        return ZN_STATUS_INVALID;
    zn_tcp_rx_entry_t *e = &rx->entries[id->index];
    if (e->info.state != ZN_TCP_RX_FREE)
        return ZN_STATUS_BUSY;
    // take frees the connect entry, so its result is read first.
    zn_tcp_connect_result_t result;
    zn_status_t st = zn_tcp_connect_result(connect, id, &result);
    if (st != ZN_STATUS_OK)
        return st;
    struct tcp_pcb *pcb = NULL;
    st = zn_tcp_connect_take(connect, id, &pcb);
    if (st != ZN_STATUS_OK)
        return st;

    registered = rx;
    rx->counter = (rx->counter + 1u) & TOKEN_TAG_MASK;
    if (rx->counter == 0)
        rx->counter = 1;
    memset(e, 0, sizeof(*e));
    e->identity = *id;
    e->pcb = pcb;
    e->token = rx->counter << 8 | id->index;
    e->info.state = ZN_TCP_RX_OPEN;
    e->info.fin = result.peer_fin ? 1 : 0;
    // No lwIP callback can run between take and here: same locked section.
    tcp_arg(pcb, (void *)(uintptr_t)e->token);
    tcp_recv(pcb, on_recv);
    tcp_err(pcb, on_err);
    tcp_sent(pcb, on_sent);
    tcp_poll(pcb, on_poll, ZN_TCP_RX_POLL_INTERVAL);
    rx->adopted++;
    if (e->info.fin)
        notify(rx, e, ZN_TCP_RX_SIGNAL_READABLE);
    if (pcb->refused_data != NULL)
        (void)tcp_process_refused_data(pcb); // our recv never aborts
    return ZN_STATUS_OK;
}

zn_status_t zn_tcp_rx_adopt_pcb(zn_tcp_rx_t *rx, const zn_identity_t *id, struct tcp_pcb *pcb,
                                int peer_fin) {
    if (rx == NULL || id == NULL || pcb == NULL || id->reserved != 0 ||
        id->index >= ZN_TCP_RX_INDICES)
        return ZN_STATUS_INVALID;
    zn_tcp_rx_entry_t *e = &rx->entries[id->index];
    if (e->info.state != ZN_TCP_RX_FREE)
        return ZN_STATUS_BUSY;

    registered = rx;
    rx->counter = (rx->counter + 1u) & TOKEN_TAG_MASK;
    if (rx->counter == 0)
        rx->counter = 1;
    memset(e, 0, sizeof(*e));
    e->identity = *id;
    e->pcb = pcb;
    e->token = rx->counter << 8 | id->index;
    e->info.state = ZN_TCP_RX_OPEN;
    e->info.fin = peer_fin ? 1 : 0;
    // The caller holds the port lock: no lwIP callback runs until return.
    tcp_arg(pcb, (void *)(uintptr_t)e->token);
    tcp_recv(pcb, on_recv);
    tcp_err(pcb, on_err);
    tcp_sent(pcb, on_sent);
    tcp_poll(pcb, on_poll, ZN_TCP_RX_POLL_INTERVAL);
    rx->adopted++;
    if (e->info.fin)
        notify(rx, e, ZN_TCP_RX_SIGNAL_READABLE);
    if (pcb->refused_data != NULL)
        (void)tcp_process_refused_data(pcb); // our recv never aborts
    return ZN_STATUS_OK;
}

static void give_credit(struct tcp_pcb *pcb, size_t n) {
    while (n > 0) {
        u16_t step = n > 0xffffu ? 0xffffu : (u16_t)n;
        tcp_recved(pcb, step);
        n -= step;
    }
}

zn_status_t zn_tcp_rx_read(zn_tcp_rx_t *rx, const zn_identity_t *id, uint8_t *buf, size_t len,
                           size_t *n) {
    zn_tcp_rx_entry_t *e = find(rx, id);
    if (e == NULL)
        return ZN_STATUS_STALE;
    if (n == NULL || (buf == NULL && len > 0))
        return ZN_STATUS_INVALID;
    *n = 0;
    if (len == 0)
        return ZN_STATUS_OK;
    if (e->chain != NULL) {
        uint16_t want = len < e->info.queued ? (uint16_t)len : (uint16_t)e->info.queued;
        uint16_t got = pbuf_copy_partial(e->chain, buf, want, 0);
        uint16_t before = e->pbufs;
        e->chain = pbuf_free_header(e->chain, got);
        e->pbufs = e->chain != NULL ? pbuf_clen(e->chain) : 0;
        e->info.queued -= got;
        rx->pool_pbufs -= (uint32_t)(before - e->pbufs);
        rx->pool_bytes -= got;
        *n = got;
        if (e->pcb != NULL) {
            give_credit(e->pcb, got);
            // Refused data may fit now; take it without waiting for the timer.
            if (e->pcb->refused_data != NULL)
                (void)tcp_process_refused_data(e->pcb);
        }
        return ZN_STATUS_OK;
    }
    if (e->info.state != ZN_TCP_RX_OPEN)
        return e->info.status;
    if (e->info.fin)
        return ZN_STATUS_OK;
    return ZN_STATUS_WOULD_BLOCK;
}

zn_status_t zn_tcp_rx_info(const zn_tcp_rx_t *rx, const zn_identity_t *id,
                           zn_tcp_rx_info_t *out) {
    const zn_tcp_rx_entry_t *e = find(rx, id);
    if (e == NULL || out == NULL)
        return ZN_STATUS_STALE;
    *out = e->info;
    return ZN_STATUS_OK;
}

struct tcp_pcb *zn_tcp_rx_pcb(const zn_tcp_rx_t *rx, const zn_identity_t *id) {
    const zn_tcp_rx_entry_t *e = find(rx, id);
    return e != NULL && e->info.state == ZN_TCP_RX_OPEN ? e->pcb : NULL;
}

int zn_tcp_rx_resolve(void *arg, const struct tcp_pcb *pcb) {
    if (pcb == NULL)
        return -1;
    const zn_tcp_rx_entry_t *e = lookup(arg, pcb);
    return e != NULL ? (int)e->identity.index : -1;
}

uint32_t zn_tcp_rx_interface(zn_tcp_rx_t *rx, uint32_t interface_epoch) {
    uint32_t count = 0;
    for (uint32_t i = 0; i < ZN_TCP_RX_INDICES; i++) {
        zn_tcp_rx_entry_t *e = &rx->entries[i];
        if (e->info.state == ZN_TCP_RX_OPEN && e->identity.interface_epoch != interface_epoch) {
            end(rx, e, ZN_TCP_RX_REASON_INTERFACE);
            count++;
        }
    }
    return count;
}

uint32_t zn_tcp_rx_reset(zn_tcp_rx_t *rx, uint32_t vm_epoch) {
    uint32_t count = 0;
    for (uint32_t i = 0; i < ZN_TCP_RX_INDICES; i++) {
        zn_tcp_rx_entry_t *e = &rx->entries[i];
        if (e->info.state == ZN_TCP_RX_FREE || e->identity.vm_epoch == vm_epoch)
            continue;
        if (e->info.state == ZN_TCP_RX_OPEN) {
            end(rx, e, ZN_TCP_RX_REASON_RESET);
            count++;
        }
        drop_chain(rx, e);
        memset(e, 0, sizeof(*e));
    }
    return count;
}

zn_status_t zn_tcp_rx_cancel(zn_tcp_rx_t *rx, const zn_identity_t *id) {
    zn_tcp_rx_entry_t *e = find(rx, id);
    if (e == NULL)
        return ZN_STATUS_STALE;
    if (e->info.state != ZN_TCP_RX_OPEN)
        return ZN_STATUS_CLOSED;
    end(rx, e, ZN_TCP_RX_REASON_CANCELLED);
    return ZN_STATUS_OK;
}

zn_status_t zn_tcp_rx_release(zn_tcp_rx_t *rx, const zn_identity_t *id) {
    zn_tcp_rx_entry_t *e = find(rx, id);
    if (e == NULL)
        return ZN_STATUS_STALE;
    drop_chain(rx, e);
    if (e->pcb != NULL) {
        // Graceful close; on refusal a deliberate abort. Never touched after.
        struct tcp_pcb *pcb = e->pcb;
        detach(pcb);
        if (tcp_close(pcb) != ERR_OK)
            tcp_abort(pcb);
    }
    memset(e, 0, sizeof(*e));
    return ZN_STATUS_OK;
}

zn_status_t zn_tcp_rx_detach(zn_tcp_rx_t *rx, const zn_identity_t *id, struct tcp_pcb **out) {
    if (out != NULL)
        *out = NULL;
    zn_tcp_rx_entry_t *e = find(rx, id);
    if (e == NULL)
        return ZN_STATUS_STALE;
    if (out == NULL)
        return ZN_STATUS_INVALID;
    drop_chain(rx, e);
    struct tcp_pcb *pcb = e->pcb;
    if (pcb != NULL)
        detach(pcb);
    memset(e, 0, sizeof(*e));
    *out = pcb;
    return ZN_STATUS_OK;
}

#if defined(ZN_OOSEQ_PBUFS) && TCP_QUEUE_OOSEQ
// lwIP asks how many pbufs this connection may keep out of order (K06,
// znet_pools.h): what the other connections leave of the shared room.
unsigned short zn_ooseq_limit(const struct tcp_pcb *pcb) {
    unsigned others = 0;
    for (const struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
        if (p == pcb)
            continue;
        for (const struct tcp_seg *s = p->ooseq; s != NULL; s = s->next)
            others += pbuf_clen(s->p);
    }
    return (unsigned short)(others < ZN_OOSEQ_PBUFS ? ZN_OOSEQ_PBUFS - others : 0);
}
#endif

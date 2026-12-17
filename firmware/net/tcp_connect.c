// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP TCP client connect (plan row N30). See tcp_connect.h for the
// contract, the PCB identity rule and the lock rules.
#include "tcp_connect.h"

#include <stddef.h>
#include <string.h>

#include "queue.h"

_Static_assert(ZN_TCP_CONNECT_INDICES == ZN_QUEUE_INDICES, "one entry per queue index");
_Static_assert(ZN_TCP_CONNECT_INDICES <= 0xffu, "the index fits the low token byte");

// The table the lwIP callbacks resolve tokens against.
static zn_tcp_connect_t *registered;

#define TOKEN_INDEX(token) ((token) & 0xffu)
#define TOKEN_TAG_MASK 0xffffffu

static int identity_equal(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence &&
           a->index == b->index && a->slot == b->slot && a->reserved == b->reserved;
}

static void notify(zn_tcp_connect_t *t, const zn_tcp_connect_entry_t *e, uint32_t flags) {
    t->signal(t->ctx, e->identity.index, e->identity.sequence, flags);
}

// The entry a callback argument names, or NULL for a late callback.
static zn_tcp_connect_entry_t *lookup(void *arg) {
    uint32_t token = (uint32_t)(uintptr_t)arg;
    zn_tcp_connect_t *t = registered;
    if (t == NULL || token == 0)
        return NULL;
    uint32_t index = TOKEN_INDEX(token);
    if (index >= ZN_TCP_CONNECT_INDICES)
        return NULL;
    zn_tcp_connect_entry_t *e = &t->entries[index];
    if (e->token != token || e->pcb == NULL)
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
    case ERR_OK:
        return ZN_STATUS_OK;
    case ERR_MEM:
    case ERR_BUF:
        return ZN_STATUS_NO_SPACE;
    case ERR_VAL:
    case ERR_ARG:
        return ZN_STATUS_INVALID;
    case ERR_RST:
    case ERR_CLSD:
        return ZN_STATUS_CLOSED;
    case ERR_USE:
    case ERR_ALREADY:
    case ERR_ISCONN:
        return ZN_STATUS_BUSY;
    default:
        return ZN_STATUS_IO;
    }
}

// Ends a live entry: the PCB loses our handlers and is aborted, so lwIP
// calls nothing of ours for it again.
static void end(zn_tcp_connect_t *t, zn_tcp_connect_entry_t *e, zn_status_t status,
                uint8_t reason) {
    uint32_t flags = e->result.state == ZN_TCP_CONNECT_CONNECTING ? ZN_TCP_SIGNAL_DONE
                                                                   : ZN_TCP_SIGNAL_LOST;
    struct tcp_pcb *pcb = e->pcb;
    e->pcb = NULL;
    e->token = 0;
    e->result.state = ZN_TCP_CONNECT_FAILED;
    e->result.status = status;
    e->result.reason = reason;
    if (pcb != NULL) {
        detach(pcb);
        tcp_abort(pcb);
    }
    t->cancelled++;
    notify(t, e, flags);
}

static int live(const zn_tcp_connect_entry_t *e) {
    return e->result.state == ZN_TCP_CONNECT_CONNECTING ||
           e->result.state == ZN_TCP_CONNECT_CONNECTED;
}

// ---- lwIP callbacks ------------------------------------------------------

static err_t on_connected(void *arg, struct tcp_pcb *pcb, err_t err) {
    zn_tcp_connect_entry_t *e = lookup(arg);
    zn_tcp_connect_t *t = registered;
    if (e == NULL || e->pcb != pcb || e->result.state != ZN_TCP_CONNECT_CONNECTING) {
        // A late callback: the PCB is not ours, or no longer.
        if (t != NULL)
            t->late++;
        detach(pcb);
        tcp_abort(pcb);
        return ERR_ABRT;
    }
    (void)err; // lwIP 2.2.1 always passes ERR_OK
    e->result.state = ZN_TCP_CONNECT_CONNECTED;
    t->connected++;
    notify(t, e, ZN_TCP_SIGNAL_DONE);
    return ERR_OK;
}

static void on_err(void *arg, err_t err) {
    // lwIP has freed the PCB or is about to: never touch it.
    zn_tcp_connect_entry_t *e = lookup(arg);
    zn_tcp_connect_t *t = registered;
    if (e == NULL) {
        if (t != NULL)
            t->late++;
        return;
    }
    uint32_t flags = e->result.state == ZN_TCP_CONNECT_CONNECTING ? ZN_TCP_SIGNAL_DONE
                                                                   : ZN_TCP_SIGNAL_LOST;
    e->pcb = NULL;
    e->token = 0;
    e->result.state = ZN_TCP_CONNECT_FAILED;
    e->result.reason = ZN_TCP_REASON_LWIP;
    e->result.lwip_err = (int8_t)err;
    e->result.status = err == ERR_OK ? ZN_STATUS_IO : lwip_status(err);
    t->failed++;
    notify(t, e, flags);
}

// Data before take stays with lwIP as refused data for the taker. A FIN
// with nothing refused is recorded.
static err_t on_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)pcb;
    (void)err;
    zn_tcp_connect_entry_t *e = lookup(arg);
    if (p != NULL)
        return ERR_MEM;
    if (e != NULL)
        e->result.peer_fin = 1;
    return ERR_OK;
}

// ---- interface -----------------------------------------------------------

zn_status_t zn_tcp_connect_init(zn_tcp_connect_t *t,
                                void (*signal)(void *, uint16_t, uint32_t, uint32_t),
                                void *ctx) {
    if (t == NULL || signal == NULL)
        return ZN_STATUS_INVALID;
    memset(t, 0, sizeof(*t));
    t->signal = signal;
    t->ctx = ctx;
    registered = t;
    return ZN_STATUS_OK;
}

zn_status_t zn_tcp_connect_start(zn_tcp_connect_t *t, const zn_identity_t *id,
                                 uint32_t interface_epoch, uint32_t address, uint16_t port,
                                 uint32_t now_ms, uint32_t timeout_ms) {
    if (t == NULL || id == NULL || id->reserved != 0 || id->index >= ZN_TCP_CONNECT_INDICES)
        return ZN_STATUS_INVALID;
    if (address == 0 || port == 0 || timeout_ms == 0 || timeout_ms > ZN_TCP_CONNECT_TIMEOUT_MAX)
        return ZN_STATUS_INVALID;
    if (id->interface_epoch != interface_epoch)
        return ZN_STATUS_STALE;
    zn_tcp_connect_entry_t *e = &t->entries[id->index];
    if (e->result.state != ZN_TCP_CONNECT_FREE)
        return ZN_STATUS_BUSY;

    struct tcp_pcb *pcb = tcp_new_ip_type(IPADDR_TYPE_V4);
    if (pcb == NULL)
        return ZN_STATUS_NO_SPACE;

    registered = t;
    t->counter = (t->counter + 1u) & TOKEN_TAG_MASK;
    if (t->counter == 0)
        t->counter = 1;
    uint32_t token = t->counter << 8 | id->index;

    memset(e, 0, sizeof(*e));
    e->identity = *id;
    e->pcb = pcb;
    e->token = token;
    e->started_ms = now_ms;
    e->timeout_ms = timeout_ms;
    e->result.state = ZN_TCP_CONNECT_CONNECTING;

    tcp_arg(pcb, (void *)(uintptr_t)token);
    tcp_err(pcb, on_err);
    tcp_recv(pcb, on_recv);

    ip_addr_t dest;
    ip_addr_set_ip4_u32_val(dest, address);
    err_t err = tcp_connect(pcb, &dest, port, on_connected);
    if (err != ERR_OK) {
        // lwIP gave the error at once; the PCB never reached the network.
        memset(e, 0, sizeof(*e));
        detach(pcb);
        if (tcp_close(pcb) != ERR_OK)
            tcp_abort(pcb);
        return lwip_status(err);
    }
    t->started++;
    return ZN_STATUS_OK;
}

uint32_t zn_tcp_connect_poll(zn_tcp_connect_t *t, uint32_t now_ms) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < ZN_TCP_CONNECT_INDICES; i++) {
        zn_tcp_connect_entry_t *e = &t->entries[i];
        if (e->result.state != ZN_TCP_CONNECT_CONNECTING)
            continue;
        if ((int32_t)(now_ms - e->started_ms) >= (int32_t)e->timeout_ms) {
            end(t, e, ZN_STATUS_IO, ZN_TCP_REASON_TIMEOUT);
            n++;
        }
    }
    return n;
}

uint32_t zn_tcp_connect_interface(zn_tcp_connect_t *t, uint32_t interface_epoch) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < ZN_TCP_CONNECT_INDICES; i++) {
        zn_tcp_connect_entry_t *e = &t->entries[i];
        if (live(e) && e->identity.interface_epoch != interface_epoch) {
            end(t, e, ZN_STATUS_CANCELLED, ZN_TCP_REASON_INTERFACE);
            n++;
        }
    }
    return n;
}

uint32_t zn_tcp_connect_reset(zn_tcp_connect_t *t, uint32_t vm_epoch) {
    uint32_t n = 0;
    for (uint32_t i = 0; i < ZN_TCP_CONNECT_INDICES; i++) {
        zn_tcp_connect_entry_t *e = &t->entries[i];
        if (e->result.state == ZN_TCP_CONNECT_FREE || e->identity.vm_epoch == vm_epoch)
            continue;
        if (live(e)) {
            end(t, e, ZN_STATUS_CANCELLED, ZN_TCP_REASON_RESET);
            n++;
        }
        memset(e, 0, sizeof(*e));
    }
    return n;
}

static zn_tcp_connect_entry_t *find(const zn_tcp_connect_t *t, const zn_identity_t *id) {
    if (t == NULL || id == NULL || id->index >= ZN_TCP_CONNECT_INDICES)
        return NULL;
    const zn_tcp_connect_entry_t *e = &t->entries[id->index];
    if (e->result.state == ZN_TCP_CONNECT_FREE || !identity_equal(&e->identity, id))
        return NULL;
    return (zn_tcp_connect_entry_t *)e;
}

zn_status_t zn_tcp_connect_cancel(zn_tcp_connect_t *t, const zn_identity_t *id) {
    zn_tcp_connect_entry_t *e = find(t, id);
    if (e == NULL)
        return ZN_STATUS_STALE;
    if (!live(e))
        return ZN_STATUS_CLOSED;
    end(t, e, ZN_STATUS_CANCELLED, ZN_TCP_REASON_CANCELLED);
    return ZN_STATUS_OK;
}

zn_status_t zn_tcp_connect_result(const zn_tcp_connect_t *t, const zn_identity_t *id,
                                  zn_tcp_connect_result_t *out) {
    const zn_tcp_connect_entry_t *e = find(t, id);
    if (e == NULL || out == NULL)
        return ZN_STATUS_STALE;
    *out = e->result;
    return ZN_STATUS_OK;
}

zn_status_t zn_tcp_connect_take(zn_tcp_connect_t *t, const zn_identity_t *id,
                                struct tcp_pcb **out) {
    zn_tcp_connect_entry_t *e = find(t, id);
    if (e == NULL || out == NULL)
        return ZN_STATUS_STALE;
    if (e->result.state == ZN_TCP_CONNECT_CONNECTING)
        return ZN_STATUS_WOULD_BLOCK;
    if (e->result.state != ZN_TCP_CONNECT_CONNECTED)
        return ZN_STATUS_CLOSED;
    struct tcp_pcb *pcb = e->pcb;
    detach(pcb);
    memset(e, 0, sizeof(*e));
    *out = pcb;
    return ZN_STATUS_OK;
}

zn_status_t zn_tcp_connect_release(zn_tcp_connect_t *t, const zn_identity_t *id) {
    zn_tcp_connect_entry_t *e = find(t, id);
    if (e == NULL)
        return ZN_STATUS_STALE;
    if (e->result.state == ZN_TCP_CONNECT_CONNECTED) {
        // Graceful close; on refusal a deliberate abort. Never touched after.
        struct tcp_pcb *pcb = e->pcb;
        detach(pcb);
        if (tcp_close(pcb) != ERR_OK)
            tcp_abort(pcb);
    } else if (e->result.state == ZN_TCP_CONNECT_CONNECTING) {
        struct tcp_pcb *pcb = e->pcb;
        detach(pcb);
        tcp_abort(pcb);
    }
    memset(e, 0, sizeof(*e));
    return ZN_STATUS_OK;
}

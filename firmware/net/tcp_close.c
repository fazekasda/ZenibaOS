// SPDX-License-Identifier: Apache-2.0
//
// Raw lwIP TCP stream close (plan row N33). See tcp_close.h for the
// contract, the close slots, the release counting and the lock rules.
#include "tcp_close.h"

#include <string.h>

_Static_assert(ZN_TCP_CLOSE_SLOTS <= 0xffu, "the slot fits the low token byte");

// The table the lwIP callbacks resolve tokens against.
static zn_tcp_close_t *registered;

#define TOKEN_INDEX(token) ((token) & 0xffu)
#define TOKEN_TAG_MASK 0xffffffu

static void detach(struct tcp_pcb *pcb) {
    tcp_arg(pcb, NULL);
    tcp_recv(pcb, NULL);
    tcp_sent(pcb, NULL);
    tcp_err(pcb, NULL);
    tcp_poll(pcb, NULL, 0);
}

static zn_tcp_close_slot_t *lookup(void *arg, const struct tcp_pcb *pcb) {
    uint32_t token = (uint32_t)(uintptr_t)arg;
    zn_tcp_close_t *c = registered;
    if (c == NULL || token == 0 || TOKEN_INDEX(token) >= ZN_TCP_CLOSE_SLOTS)
        return NULL;
    zn_tcp_close_slot_t *s = &c->slots[TOKEN_INDEX(token)];
    if (s->token != token || s->pcb == NULL || (pcb != NULL && s->pcb != pcb))
        return NULL;
    return s;
}

static void free_slot(zn_tcp_close_t *c, zn_tcp_close_slot_t *s) {
    memset(s, 0, sizeof(*s));
    c->waiting--;
}

// ---- lwIP callbacks while a close waits ----------------------------------

static err_t on_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)err;
    zn_tcp_close_slot_t *s = lookup(arg, pcb);
    if (s == NULL && registered != NULL)
        registered->late++;
    if (p != NULL) {
        // Nobody reads any more: consume and credit, so the window stays
        // open and a later close is a FIN, not a reset.
        if (s != NULL)
            tcp_recved(pcb, p->tot_len);
        pbuf_free(p);
    }
    return ERR_OK;
}

static void on_err(void *arg, err_t err) {
    // lwIP has freed the PCB or is about to: never touch it.
    (void)err;
    zn_tcp_close_t *c = registered;
    zn_tcp_close_slot_t *s = lookup(arg, NULL);
    if (s == NULL) {
        if (c != NULL)
            c->late++;
        return;
    }
    c->lost++;
    free_slot(c, s);
}

static void install(zn_tcp_close_slot_t *s) {
    tcp_arg(s->pcb, (void *)(uintptr_t)s->token);
    tcp_recv(s->pcb, on_recv);
    tcp_err(s->pcb, on_err);
}

// ---- interface -----------------------------------------------------------

void zn_tcp_close_init(zn_tcp_close_t *c) {
    memset(c, 0, sizeof(*c));
    registered = c;
}

static void abort_pcb(zn_tcp_close_t *c, struct tcp_pcb *pcb) {
    detach(pcb);
    tcp_abort(pcb);
    c->aborted++;
}

// Clears every handler, then closes. 1 when lwIP took the PCB.
static int try_close(zn_tcp_close_t *c, struct tcp_pcb *pcb) {
    detach(pcb);
    if (tcp_close(pcb) == ERR_OK) {
        c->closed++;
        return 1;
    }
    c->refused++;
    return 0;
}

static void abort_slot(zn_tcp_close_t *c, zn_tcp_close_slot_t *s) {
    struct tcp_pcb *pcb = s->pcb;
    free_slot(c, s);
    abort_pcb(c, pcb);
}

zn_status_t zn_tcp_close_stream(zn_tcp_close_t *c, zn_tcp_rx_t *rx, const zn_identity_t *id,
                                uint32_t now_ms, uint32_t timeout_ms) {
    if (c == NULL || rx == NULL || id == NULL)
        return ZN_STATUS_INVALID;
    if (timeout_ms == 0 || timeout_ms > ZN_TCP_CLOSE_TIMEOUT_MAX)
        return ZN_STATUS_INVALID;
    struct tcp_pcb *pcb = NULL;
    zn_status_t st = zn_tcp_rx_detach(rx, id, &pcb);
    if (st != ZN_STATUS_OK)
        return st;
    registered = c;
    if (pcb == NULL) {
        c->released++;
        return ZN_STATUS_OK;
    }
    if (try_close(c, pcb))
        return ZN_STATUS_OK; // lwIP's now: never referenced again
    for (uint32_t i = 0; i < ZN_TCP_CLOSE_SLOTS; i++) {
        zn_tcp_close_slot_t *s = &c->slots[i];
        if (s->pcb != NULL)
            continue;
        c->counter = (c->counter + 1u) & TOKEN_TAG_MASK;
        if (c->counter == 0)
            c->counter = 1;
        s->pcb = pcb;
        s->token = c->counter << 8 | i;
        s->vm_epoch = id->vm_epoch;
        s->interface_epoch = id->interface_epoch;
        s->started_ms = now_ms;
        s->timeout_ms = timeout_ms;
        s->attempts = 1;
        c->waiting++;
        install(s);
        return ZN_STATUS_OK;
    }
    c->full++;
    abort_pcb(c, pcb);
    return ZN_STATUS_OK;
}

zn_status_t zn_tcp_close_abort(zn_tcp_close_t *c, zn_tcp_rx_t *rx, const zn_identity_t *id) {
    if (c == NULL || rx == NULL || id == NULL)
        return ZN_STATUS_INVALID;
    struct tcp_pcb *pcb = NULL;
    zn_status_t st = zn_tcp_rx_detach(rx, id, &pcb);
    if (st != ZN_STATUS_OK)
        return st;
    registered = c;
    if (pcb == NULL)
        c->released++;
    else
        abort_pcb(c, pcb);
    return ZN_STATUS_OK;
}

uint32_t zn_tcp_close_poll(zn_tcp_close_t *c, uint32_t now_ms) {
    uint32_t count = 0;
    for (uint32_t i = 0; i < ZN_TCP_CLOSE_SLOTS; i++) {
        zn_tcp_close_slot_t *s = &c->slots[i];
        if (s->pcb == NULL)
            continue;
        if (now_ms - s->started_ms >= s->timeout_ms) {
            c->deadline++;
            abort_slot(c, s);
            count++;
            continue;
        }
        struct tcp_pcb *pcb = s->pcb;
        if (try_close(c, pcb)) {
            free_slot(c, s);
            count++;
        } else {
            s->attempts++;
            install(s);
        }
    }
    return count;
}

uint32_t zn_tcp_close_interface(zn_tcp_close_t *c, uint32_t interface_epoch) {
    uint32_t count = 0;
    for (uint32_t i = 0; i < ZN_TCP_CLOSE_SLOTS; i++) {
        zn_tcp_close_slot_t *s = &c->slots[i];
        if (s->pcb != NULL && s->interface_epoch != interface_epoch) {
            abort_slot(c, s);
            count++;
        }
    }
    return count;
}

uint32_t zn_tcp_close_reset(zn_tcp_close_t *c, uint32_t vm_epoch) {
    uint32_t count = 0;
    for (uint32_t i = 0; i < ZN_TCP_CLOSE_SLOTS; i++) {
        zn_tcp_close_slot_t *s = &c->slots[i];
        if (s->pcb != NULL && s->vm_epoch != vm_epoch) {
            abort_slot(c, s);
            count++;
        }
    }
    return count;
}

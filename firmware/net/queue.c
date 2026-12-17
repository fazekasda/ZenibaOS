// SPDX-License-Identifier: Apache-2.0
//
// The command queue from guest calls to core 0 (task N11). queue.h states
// the contract. Under the lock this file only reads and writes descriptor
// states, indices and close records; it allocates, frees and copies bytes
// with the lock released.
#include "queue.h"

#include <string.h>

// The host tests replace the byte copy to prove it never runs under the lock.
#ifndef ZN_QUEUE_MEMCPY
#define ZN_QUEUE_MEMCPY memcpy
#endif

static void lock(zn_queue_t *q) {
    q->ops.lock(q->ops.ctx);
}

static void unlock(zn_queue_t *q) {
    q->ops.unlock(q->ops.ctx);
}

static int same_identity(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence &&
           a->index == b->index && a->slot == b->slot;
}

static int identity_ok(const zn_identity_t *id) {
    return id->reserved == 0 && id->index < ZN_QUEUE_INDICES;
}

static zn_queue_entry_t *at(zn_queue_t *q, unsigned n) {
    return &q->ring[(q->head + n) % ZN_QUEUE_DEPTH];
}

// Moves head past free descriptors. Under the lock.
static void compact(zn_queue_t *q) {
    while (q->count > 0 && q->ring[q->head].state == ZN_QUEUE_FREE) {
        q->head = (uint16_t)((q->head + 1u) % ZN_QUEUE_DEPTH);
        q->count--;
    }
}

zn_status_t zn_queue_init(zn_queue_t *q, const zn_queue_ops_t *ops) {
    if (q == NULL || ops == NULL || ops->lock == NULL || ops->unlock == NULL ||
        ops->alloc == NULL || ops->release == NULL) {
        return ZN_STATUS_INVALID;
    }
    memset(q, 0, sizeof(*q));
    q->ops = *ops;
    return ZN_STATUS_OK;
}

zn_status_t zn_queue_reserve(zn_queue_t *q, const zn_command_t *cmd, zn_queue_ticket_t *t) {
    t->bytes = NULL;
    t->length = 0;
    t->slot = 0;
    t->live = 0;
    if (cmd->kind == 0 || cmd->operation == 0 || cmd->length > ZN_QUEUE_MAX_BYTES ||
        !identity_ok(&cmd->identity)) {
        return ZN_STATUS_INVALID;
    }
    // Storage first, outside the lock, so a failure leaves no descriptor.
    uint8_t *bytes = NULL;
    if (cmd->length > 0) {
        bytes = q->ops.alloc(q->ops.ctx, cmd->length);
        if (bytes == NULL) {
            return ZN_STATUS_NO_SPACE;
        }
    }
    zn_status_t status = ZN_STATUS_OK;
    const zn_queue_close_t *c = &q->closes[cmd->identity.index];
    lock(q);
    if (q->stopping) {
        status = ZN_STATUS_CLOSED;
    } else if (c->pending) {
        status = same_identity(&c->identity, &cmd->identity) ? ZN_STATUS_CLOSED : ZN_STATUS_BUSY;
    } else if (q->count >= ZN_QUEUE_DEPTH) {
        status = ZN_STATUS_NO_SPACE;
    } else {
        unsigned slot = (q->head + q->count) % ZN_QUEUE_DEPTH;
        zn_queue_entry_t *e = &q->ring[slot];
        e->command = *cmd;
        e->bytes = bytes;
        e->state = ZN_QUEUE_RESERVED;
        q->count++;
        t->slot = (uint16_t)slot;
    }
    unlock(q);
    if (status != ZN_STATUS_OK) {
        if (bytes != NULL) {
            q->ops.release(q->ops.ctx, bytes, cmd->length);
        }
        return status;
    }
    t->bytes = bytes;
    t->length = cmd->length;
    t->live = 1;
    return ZN_STATUS_OK;
}

void zn_queue_copy(const zn_queue_ticket_t *t, const void *src) {
    if (t->live && t->length > 0) {
        ZN_QUEUE_MEMCPY(t->bytes, src, t->length);
    }
}

// Ends a reservation: publishes it if publish is set and nothing closed it,
// otherwise frees it. Returns OK only for a publish that took effect.
static zn_status_t finish(zn_queue_t *q, zn_queue_ticket_t *t, int publish) {
    if (!t->live) {
        return ZN_STATUS_INVALID;
    }
    zn_queue_entry_t *e = &q->ring[t->slot];
    zn_status_t status = ZN_STATUS_CLOSED;
    lock(q);
    const zn_queue_close_t *c = &q->closes[e->command.identity.index];
    if (publish && !q->stopping &&
        !(c->pending && same_identity(&c->identity, &e->command.identity))) {
        e->state = ZN_QUEUE_READY;
        status = ZN_STATUS_OK;
    } else {
        e->state = ZN_QUEUE_FREE;
        e->bytes = NULL;
        compact(q);
    }
    unlock(q);
    if (status != ZN_STATUS_OK && t->bytes != NULL) {
        q->ops.release(q->ops.ctx, t->bytes, t->length);
    }
    t->bytes = NULL;
    t->live = 0;
    return status;
}

zn_status_t zn_queue_publish(zn_queue_t *q, zn_queue_ticket_t *t) {
    return finish(q, t, 1);
}

void zn_queue_abort(zn_queue_t *q, zn_queue_ticket_t *t) {
    (void)finish(q, t, 0);
}

zn_status_t zn_queue_submit(zn_queue_t *q, const zn_command_t *cmd, const void *src) {
    if (cmd->length > 0 && src == NULL) {
        return ZN_STATUS_INVALID;
    }
    zn_queue_ticket_t t;
    zn_status_t status = zn_queue_reserve(q, cmd, &t);
    if (status != ZN_STATUS_OK) {
        return status;
    }
    zn_queue_copy(&t, src);
    return zn_queue_publish(q, &t);
}

zn_status_t zn_queue_close(zn_queue_t *q, const zn_identity_t *identity) {
    if (!identity_ok(identity)) {
        return ZN_STATUS_INVALID;
    }
    zn_status_t status = ZN_STATUS_OK;
    zn_queue_close_t *c = &q->closes[identity->index];
    lock(q);
    if (!c->pending) {
        c->identity = *identity;
        c->pending = 1;
    } else if (!same_identity(&c->identity, identity)) {
        status = ZN_STATUS_BUSY;
    }
    unlock(q);
    return status;
}

void zn_queue_stop(zn_queue_t *q) {
    lock(q);
    q->stopping = 1;
    unlock(q);
}

// Whether a published command must be dropped instead of handed out.
static int doomed(const zn_queue_t *q, const zn_queue_entry_t *e) {
    const zn_queue_close_t *c = &q->closes[e->command.identity.index];
    return q->stopping || (c->pending && same_identity(&c->identity, &e->command.identity));
}

zn_status_t zn_queue_take(zn_queue_t *q, zn_queue_item_t *item) {
    // Storage of dropped commands, freed after the lock is released.
    uint8_t *drop[ZN_QUEUE_DEPTH];
    uint32_t drop_len[ZN_QUEUE_DEPTH];
    unsigned dropped = 0;
    zn_status_t status = ZN_STATUS_WOULD_BLOCK;

    memset(item, 0, sizeof(*item));
    lock(q);
    for (unsigned n = 0; n < q->count; n++) {
        zn_queue_entry_t *e = at(q, n);
        if (e->state == ZN_QUEUE_READY && doomed(q, e)) {
            drop[dropped] = e->bytes;
            drop_len[dropped] = e->command.length;
            dropped++;
            e->state = ZN_QUEUE_FREE;
            e->bytes = NULL;
        }
    }
    compact(q);

    // A close is handed out once no descriptor holds its index.
    for (unsigned i = 0; i < ZN_QUEUE_INDICES && status != ZN_STATUS_OK; i++) {
        zn_queue_close_t *c = &q->closes[i];
        if (!c->pending) {
            continue;
        }
        int held = 0;
        for (unsigned n = 0; n < q->count; n++) {
            const zn_queue_entry_t *e = at(q, n);
            if (e->state != ZN_QUEUE_FREE && e->command.identity.index == i) {
                held = 1;
                break;
            }
        }
        if (!held) {
            item->kind = ZN_QUEUE_ITEM_CLOSE;
            item->command.identity = c->identity;
            c->pending = 0;
            status = ZN_STATUS_OK;
        }
    }

    if (status != ZN_STATUS_OK && q->count > 0 && q->ring[q->head].state == ZN_QUEUE_READY) {
        zn_queue_entry_t *e = &q->ring[q->head];
        item->kind = ZN_QUEUE_ITEM_COMMAND;
        item->command = e->command;
        item->bytes = e->bytes;
        e->state = ZN_QUEUE_FREE;
        e->bytes = NULL;
        compact(q);
        status = ZN_STATUS_OK;
    }

    if (status != ZN_STATUS_OK && q->stopping && !q->stopped && q->count == 0) {
        int closing = 0;
        for (unsigned i = 0; i < ZN_QUEUE_INDICES; i++) {
            closing |= q->closes[i].pending;
        }
        if (!closing) {
            item->kind = ZN_QUEUE_ITEM_STOPPED;
            q->stopped = 1;
            status = ZN_STATUS_OK;
        }
    }
    unlock(q);

    for (unsigned n = 0; n < dropped; n++) {
        if (drop[n] != NULL) {
            q->ops.release(q->ops.ctx, drop[n], drop_len[n]);
        }
    }
    return status;
}

void zn_queue_done(zn_queue_t *q, zn_queue_item_t *item) {
    if (item->kind == ZN_QUEUE_ITEM_COMMAND && item->bytes != NULL) {
        q->ops.release(q->ops.ctx, item->bytes, item->command.length);
    }
    item->bytes = NULL;
}

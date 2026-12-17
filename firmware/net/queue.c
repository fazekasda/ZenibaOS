// SPDX-License-Identifier: Apache-2.0
//
// The command queue from guest calls to core 0 (task N11). queue.h states
// the contract. Under the lock this file only reads and writes descriptor
// states and the per-index records; it allocates, frees and copies bytes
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

// Whether the identity is the open one at its index. Under the lock.
static int is_open(const zn_queue_t *q, const zn_identity_t *id) {
    const zn_queue_index_t *x = &q->indices[id->index];
    return x->state == ZN_QUEUE_INDEX_OPEN && same_identity(&x->identity, id);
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

zn_status_t zn_queue_open(zn_queue_t *q, const zn_identity_t *identity) {
    if (!identity_ok(identity)) {
        return ZN_STATUS_INVALID;
    }
    zn_status_t status = ZN_STATUS_OK;
    zn_queue_index_t *x = &q->indices[identity->index];
    lock(q);
    if (q->stopping) {
        status = ZN_STATUS_CLOSED;
    } else if (x->state == ZN_QUEUE_INDEX_EMPTY) {
        x->identity = *identity;
        x->state = ZN_QUEUE_INDEX_OPEN;
    } else if (!(x->state == ZN_QUEUE_INDEX_OPEN && same_identity(&x->identity, identity))) {
        status = ZN_STATUS_BUSY;
    }
    unlock(q);
    return status;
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
    zn_status_t status = ZN_STATUS_NO_SPACE;
    const zn_queue_index_t *x = &q->indices[cmd->identity.index];
    lock(q);
    if (q->stopping) {
        status = ZN_STATUS_CLOSED;
    } else if (!is_open(q, &cmd->identity)) {
        status = x->state == ZN_QUEUE_INDEX_CLOSING && same_identity(&x->identity, &cmd->identity)
                     ? ZN_STATUS_CLOSED
                     : ZN_STATUS_STALE;
    } else {
        for (unsigned slot = 0; slot < ZN_QUEUE_DEPTH; slot++) {
            zn_queue_entry_t *e = &q->ring[slot];
            if (e->state == ZN_QUEUE_FREE) {
                e->command = *cmd;
                e->bytes = bytes;
                e->order = q->next_order++;
                e->state = ZN_QUEUE_RESERVED;
                t->slot = (uint16_t)slot;
                status = ZN_STATUS_OK;
                break;
            }
        }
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

// Ends a reservation: publishes it if publish is set and its identity is
// still open, otherwise frees it. Returns OK only for a publish.
static zn_status_t finish(zn_queue_t *q, zn_queue_ticket_t *t, int publish) {
    if (!t->live) {
        return ZN_STATUS_INVALID;
    }
    zn_queue_entry_t *e = &q->ring[t->slot];
    zn_status_t status = ZN_STATUS_CLOSED;
    lock(q);
    if (publish && !q->stopping && is_open(q, &e->command.identity)) {
        e->state = ZN_QUEUE_READY;
        status = ZN_STATUS_OK;
    } else {
        e->state = ZN_QUEUE_FREE;
        e->bytes = NULL;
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
    zn_status_t status = ZN_STATUS_STALE;
    zn_queue_index_t *x = &q->indices[identity->index];
    lock(q);
    if (x->state != ZN_QUEUE_INDEX_EMPTY && same_identity(&x->identity, identity)) {
        x->state = ZN_QUEUE_INDEX_CLOSING;
        status = ZN_STATUS_OK;
    }
    unlock(q);
    return status;
}

void zn_queue_stop(zn_queue_t *q) {
    lock(q);
    q->stopping = 1;
    for (unsigned i = 0; i < ZN_QUEUE_INDICES; i++) {
        if (q->indices[i].state == ZN_QUEUE_INDEX_OPEN) {
            q->indices[i].state = ZN_QUEUE_INDEX_CLOSING;
        }
    }
    unlock(q);
}

// a comes before b in reserve order.
static int before(uint32_t a, uint32_t b) {
    return (int32_t)(a - b) < 0;
}

zn_status_t zn_queue_take(zn_queue_t *q, zn_queue_item_t *item) {
    // Storage of dropped commands, freed after the lock is released.
    uint8_t *drop[ZN_QUEUE_DEPTH];
    uint32_t drop_len[ZN_QUEUE_DEPTH];
    unsigned dropped = 0;
    zn_status_t status = ZN_STATUS_WOULD_BLOCK;

    memset(item, 0, sizeof(*item));
    lock(q);
    // Free published commands whose identity is no longer open. While the
    // queue runs, only an open identity can publish, so this covers closes.
    for (unsigned n = 0; n < ZN_QUEUE_DEPTH; n++) {
        zn_queue_entry_t *e = &q->ring[n];
        if (e->state == ZN_QUEUE_READY && (q->stopping || !is_open(q, &e->command.identity))) {
            drop[dropped] = e->bytes;
            drop_len[dropped] = e->command.length;
            dropped++;
            e->state = ZN_QUEUE_FREE;
            e->bytes = NULL;
        }
    }

    // A close is handed out once no descriptor holds its index.
    int closing = 0;
    for (unsigned i = 0; i < ZN_QUEUE_INDICES && status != ZN_STATUS_OK; i++) {
        zn_queue_index_t *x = &q->indices[i];
        if (x->state != ZN_QUEUE_INDEX_CLOSING) {
            continue;
        }
        int held = 0;
        for (unsigned n = 0; n < ZN_QUEUE_DEPTH; n++) {
            const zn_queue_entry_t *e = &q->ring[n];
            if (e->state != ZN_QUEUE_FREE && e->command.identity.index == i) {
                held = 1;
                break;
            }
        }
        if (held) {
            closing = 1;
        } else {
            item->kind = ZN_QUEUE_ITEM_CLOSE;
            item->command.identity = x->identity;
            x->state = ZN_QUEUE_INDEX_EMPTY;
            status = ZN_STATUS_OK;
        }
    }

    // The oldest descriptor in reserve order, if it is published.
    zn_queue_entry_t *oldest = NULL;
    unsigned used = 0;
    for (unsigned n = 0; n < ZN_QUEUE_DEPTH; n++) {
        zn_queue_entry_t *e = &q->ring[n];
        if (e->state != ZN_QUEUE_FREE) {
            used++;
            if (oldest == NULL || before(e->order, oldest->order)) {
                oldest = e;
            }
        }
    }
    if (status != ZN_STATUS_OK && oldest != NULL && oldest->state == ZN_QUEUE_READY) {
        item->kind = ZN_QUEUE_ITEM_COMMAND;
        item->command = oldest->command;
        item->bytes = oldest->bytes;
        oldest->state = ZN_QUEUE_FREE;
        oldest->bytes = NULL;
        status = ZN_STATUS_OK;
    }

    if (status != ZN_STATUS_OK && q->stopping && !q->stopped && used == 0 && !closing) {
        item->kind = ZN_QUEUE_ITEM_STOPPED;
        q->stopped = 1;
        status = ZN_STATUS_OK;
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

unsigned zn_queue_used(zn_queue_t *q) {
    unsigned used = 0;
    lock(q);
    for (unsigned n = 0; n < ZN_QUEUE_DEPTH; n++) {
        if (q->ring[n].state != ZN_QUEUE_FREE) {
            used++;
        }
    }
    unlock(q);
    return used;
}

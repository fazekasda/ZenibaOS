// SPDX-License-Identifier: Apache-2.0
//
// The core 0 network driver step (task N15). net_step.h states the contract.
// The port lock is held only while the completion slots are written or
// copied; no hook runs under it.
#include "net_step.h"

#include <string.h>

zn_status_t zn_step_init(zn_step_t *s, const zn_step_ops_t *ops, zn_queue_t *queue) {
    if (s == NULL || ops == NULL || queue == NULL || ops->schedule.begin == NULL ||
        ops->schedule.next == NULL || ops->schedule.end == NULL || ops->engine.ready == NULL ||
        ops->engine.close == NULL || ops->engine.completion == NULL ||
        ops->engine.command == NULL || ops->engine.stopped == NULL ||
        ops->engine.cancel == NULL || ops->engine.deadline == NULL ||
        ops->engine.turn == NULL || ops->port.lock == NULL || ops->port.unlock == NULL ||
        ops->port.now_us == NULL) {
        return ZN_STATUS_INVALID;
    }
    memset(s, 0, sizeof(*s));
    s->ops = *ops;
    s->queue = queue;
    return ZN_STATUS_OK;
}

zn_status_t zn_step_port_signal(zn_step_t *s, uint16_t index, uint32_t generation,
                                uint32_t flags) {
    if (index >= ZN_STEP_INDICES || flags == 0) {
        return ZN_STATUS_INVALID;
    }
    zn_step_slot_t *slot = &s->slots[index];
    if (slot->count == 0 || slot->generation != generation) {
        slot->generation = generation;
        slot->flags = 0;
        slot->count = 0;
    }
    slot->flags |= flags;
    slot->count++;
    s->signals++;
    return ZN_STATUS_OK;
}

// Releases a retired identity before anything else for its index runs.
static void release(zn_step_t *s, const zn_identity_t *identity) {
    s->ops.engine.close(s->ops.engine_ctx, identity);
    if (s->pass_open) {
        s->ops.schedule.end(s->ops.schedule_ctx, identity->index);
    }
    s->stats.closes++;
}

// Hands one taken item to the engine. Closes are released at once.
static void deliver(zn_step_t *s, zn_queue_item_t *item) {
    switch (item->kind) {
    case ZN_QUEUE_ITEM_CLOSE:
        release(s, &item->command.identity);
        break;
    case ZN_QUEUE_ITEM_COMMAND:
        s->ops.engine.command(s->ops.engine_ctx, item);
        s->stats.commands++;
        zn_queue_done(s->queue, item);
        break;
    case ZN_QUEUE_ITEM_STOPPED:
        if (!s->stopped) {
            s->stopped = 1;
            s->ops.engine.stopped(s->ops.engine_ctx);
        }
        break;
    }
}

// Copies and clears the completion slots under the port lock, then hands
// them to the engine with the lock released.
static void completions(zn_step_t *s) {
    zn_step_slot_t copy[ZN_STEP_INDICES];
    uint32_t signals;
    s->ops.port.lock(s->ops.port_ctx);
    memcpy(copy, s->slots, sizeof(copy));
    memset(s->slots, 0, sizeof(s->slots));
    signals = s->signals;
    s->ops.port.unlock(s->ops.port_ctx);

    s->stats.signals = signals;
    uint32_t pending = 0;
    for (uint16_t i = 0; i < ZN_STEP_INDICES; i++) {
        if (copy[i].count != 0) {
            pending++;
        }
    }
    if (pending > s->stats.pending_peak) {
        s->stats.pending_peak = pending;
    }
    for (uint16_t i = 0; i < ZN_STEP_INDICES; i++) {
        if (copy[i].count != 0) {
            s->ops.engine.completion(s->ops.engine_ctx, i, copy[i].generation, copy[i].flags,
                                     copy[i].count);
        }
    }
}

// Runs schedule work until the pass ends or the budget is used.
static uint32_t schedule(zn_step_t *s, uint32_t start, uint32_t budget_us) {
    uint32_t done = 0;
    int begun = 0;
    if (s->pass_open) {
        s->stats.resumes++;
    }
    while (done < ZN_STEP_MAX_WORK) {
        if (!s->pass_open) {
            // At most one begin per call. A resumed pass that had nothing
            // left gives way to a new one in the same call.
            if (begun || done > 0) {
                break;
            }
            begun = 1;
            zn_step_ready_t ready = {0, 0, 0};
            s->ops.engine.ready(s->ops.engine_ctx, &ready);
            s->ops.schedule.begin(s->ops.schedule_ctx, &ready);
            s->pass_open = 1;
            s->stats.passes++;
        }
        zn_step_work_t work;
        if (!s->ops.schedule.next(s->ops.schedule_ctx, &work)) {
            s->pass_open = 0;
            continue;
        }
        switch (work.kind) {
        case ZN_STEP_WORK_CANCEL:
            s->ops.engine.cancel(s->ops.engine_ctx, work.index);
            break;
        case ZN_STEP_WORK_DEADLINE: {
            uint32_t now = s->ops.port.now_us(s->ops.port_ctx);
            if (s->ops.engine.deadline(s->ops.engine_ctx, work.index, now)) {
                s->ops.schedule.end(s->ops.schedule_ctx, work.index);
            }
            break;
        }
        case ZN_STEP_WORK_TURN:
            s->ops.engine.turn(s->ops.engine_ctx, work.index, work.handshake != 0);
            break;
        }
        done++;
        if (s->ops.port.now_us(s->ops.port_ctx) - start >= budget_us) {
            break;
        }
    }
    return done;
}

zn_status_t zn_step_run(zn_step_t *s, uint32_t budget_us) {
    if (s->running) {
        s->stats.refused++;
        return ZN_STATUS_BUSY;
    }
    s->running = 1;
    uint32_t start = s->ops.port.now_us(s->ops.port_ctx);

    uint32_t used = zn_queue_used(s->queue);
    if (used > s->stats.queue_peak) {
        s->stats.queue_peak = used;
    }

    // Closes come out of the queue first. Stop at the first other item and
    // keep it until the completions are handed over.
    zn_queue_item_t item;
    uint32_t items = 0;
    int held = 0;
    while (items < ZN_STEP_MAX_ITEMS && zn_queue_take(s->queue, &item) == ZN_STATUS_OK) {
        items++;
        if (item.kind != ZN_QUEUE_ITEM_CLOSE) {
            held = 1;
            break;
        }
        deliver(s, &item);
    }

    completions(s);

    if (held) {
        deliver(s, &item);
        while (items < ZN_STEP_MAX_ITEMS && zn_queue_take(s->queue, &item) == ZN_STATUS_OK) {
            items++;
            deliver(s, &item);
        }
    }
    if (items > s->stats.items_peak) {
        s->stats.items_peak = items;
    }

    uint32_t done = 0;
    if (!s->stopped) {
        done = schedule(s, start, budget_us);
    }
    s->stats.work += done;
    if (done > s->stats.max_work) {
        s->stats.max_work = done;
    }

    uint32_t took = s->ops.port.now_us(s->ops.port_ctx) - start;
    s->stats.last_us = took;
    if (took > s->stats.max_us) {
        s->stats.max_us = took;
    }
    s->stats.steps++;
    s->running = 0;
    return ZN_STATUS_OK;
}

void zn_step_stats(const zn_step_t *s, zn_step_stats_t *out) {
    *out = s->stats;
}

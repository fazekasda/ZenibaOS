// SPDX-License-Identifier: Apache-2.0
//
// Per-instance outstanding operations. See zeniba_ops.h and
// docs/instance-loader.md#operations-and-late-completions.

#include "zeniba_ops.h"

#include <string.h>

typedef struct {
    uint32_t generation; // owning instance, 0 when free
    uint32_t seq;        // 24 bits, changes on every free
    uint32_t due_us;
    uint32_t period_us;
    uint8_t kind;
    bool armed;          // timer: scheduled
    bool signalled;      // signalled kinds: completion waiting for delivery
    bool posted;         // an event for this handle is in flight
} op_t;

static op_t ops[ZO_SLOTS][ZO_PER_SLOT];
static zo_stats_t stats;
// The native service cancel hook. zo_reset() keeps it.
static zo_cancel_fn cancel_hook;
static void *cancel_ctx;
// Whether zo_open() accepts operations. Closed from power-on until the first
// zo_reset(), and from zo_shutdown() until the next.
static bool accepting;

static uint32_t make_handle(uint8_t slot, uint32_t index, uint32_t seq) {
    return (seq << 8) | ((uint32_t)slot << 4) | index;
}

static uint32_t next_seq(uint32_t seq) {
    seq = (seq + 1) & 0xffffffu;
    return seq == 0 ? 1 : seq;
}

static bool due(uint32_t now_us, uint32_t due_us) {
    return (int32_t)(now_us - due_us) >= 0;
}

// The live entry `handle` names, or NULL. With the lock held.
static op_t *find(uint32_t handle) {
    uint32_t slot = ZO_HANDLE_SLOT(handle), index = ZO_HANDLE_INDEX(handle);
    if (slot >= ZO_SLOTS || index >= ZO_PER_SLOT) {
        return NULL;
    }
    op_t *op = &ops[slot][index];
    if (op->generation == 0 || op->seq != handle >> 8) {
        return NULL;
    }
    return op;
}

// Frees the entry. Every handle to it becomes stale.
static void release(op_t *op) {
    uint32_t seq = next_seq(op->seq);
    memset(op, 0, sizeof(*op));
    op->seq = seq;
}

// Releases every live entry of both slots, sets whether the table accepts
// new operations, and only then, with the lock released, tells the hook
// about each released handle. With `reset` the counters start over.
static uint32_t cancel_all(bool accept, bool reset) {
    uint32_t handles[ZO_SLOTS * ZO_PER_SLOT];
    uint8_t kinds[ZO_SLOTS * ZO_PER_SLOT];
    uint32_t n = 0;
    uint32_t s = zo_port_lock();
    zo_cancel_fn fn = cancel_hook;
    void *ctx = cancel_ctx;
    for (uint32_t slot = 0; slot < ZO_SLOTS; ++slot) {
        for (uint32_t i = 0; i < ZO_PER_SLOT; ++i) {
            op_t *op = &ops[slot][i];
            if (op->generation != 0) {
                handles[n] = make_handle((uint8_t)slot, i, op->seq);
                kinds[n] = op->kind;
                n++;
            }
            // Free entries move on too, so handles of a previous run stay
            // stale.
            release(op);
        }
    }
    if (reset) {
        memset(&stats, 0, sizeof(stats));
    } else {
        stats.cancelled += n;
    }
    accepting = accept;
    zo_port_unlock(s);
    if (fn != NULL) {
        for (uint32_t i = 0; i < n; ++i) {
            fn(handles[i], kinds[i], ctx);
        }
    }
    return n;
}

void zo_reset(void) {
    cancel_all(true, true);
}

uint32_t zo_shutdown(void) {
    return cancel_all(false, false);
}

bool zo_accepting(void) {
    uint32_t s = zo_port_lock();
    bool open = accepting;
    zo_port_unlock(s);
    return open;
}

int zo_open(uint8_t slot, uint32_t generation, uint8_t kind, uint32_t *handle) {
    if (slot >= ZO_SLOTS || generation == 0 || (kind != ZO_KIND_TIMER && !ZO_KIND_SIGNALLED(kind))) {
        return ZO_ARGUMENT;
    }
    uint32_t s = zo_port_lock();
    if (!accepting) {
        zo_port_unlock(s);
        return ZO_CLOSED;
    }
    for (uint32_t i = 0; i < ZO_PER_SLOT; ++i) {
        op_t *op = &ops[slot][i];
        if (op->generation == 0) {
            op->seq = next_seq(op->seq);
            op->generation = generation;
            op->kind = kind;
            *handle = make_handle(slot, i, op->seq);
            stats.opened++;
            zo_port_unlock(s);
            return ZO_OK;
        }
    }
    stats.full++;
    zo_port_unlock(s);
    return ZO_FULL;
}

int zo_arm(uint32_t handle, uint32_t generation, uint32_t now_us, uint32_t delay_us, uint32_t period_us) {
    uint32_t s = zo_port_lock();
    op_t *op = find(handle);
    int rc = ZO_STALE;
    if (op != NULL && op->generation == generation) {
        if (op->kind != ZO_KIND_TIMER) {
            rc = ZO_ARGUMENT;
        } else {
            op->due_us = now_us + delay_us;
            op->period_us = period_us;
            op->armed = true;
            rc = ZO_OK;
        }
    }
    zo_port_unlock(s);
    return rc;
}

int zo_close(uint32_t handle, uint8_t slot, uint32_t generation) {
    uint32_t s = zo_port_lock();
    op_t *op = find(handle);
    int rc = ZO_STALE;
    if (op != NULL && ZO_HANDLE_SLOT(handle) == slot && op->generation == generation) {
        release(op);
        stats.closed++;
        rc = ZO_OK;
    }
    zo_port_unlock(s);
    return rc;
}

uint32_t zo_cancel_slot(uint8_t slot, zo_cancel_fn fn, void *ctx) {
    if (slot >= ZO_SLOTS) {
        return 0;
    }
    uint32_t handles[ZO_PER_SLOT];
    uint8_t kinds[ZO_PER_SLOT];
    uint32_t n = 0;
    uint32_t s = zo_port_lock();
    for (uint32_t i = 0; i < ZO_PER_SLOT; ++i) {
        op_t *op = &ops[slot][i];
        if (op->generation != 0) {
            handles[n] = make_handle(slot, i, op->seq);
            kinds[n] = op->kind;
            n++;
            release(op);
        }
    }
    stats.cancelled += n;
    zo_port_unlock(s);
    if (fn != NULL) {
        for (uint32_t i = 0; i < n; ++i) {
            fn(handles[i], kinds[i], ctx);
        }
    }
    return n;
}

void zo_set_cancel_hook(zo_cancel_fn fn, void *ctx) {
    uint32_t s = zo_port_lock();
    cancel_hook = fn;
    cancel_ctx = ctx;
    zo_port_unlock(s);
}

uint32_t zo_stop_slot(uint8_t slot) {
    uint32_t s = zo_port_lock();
    zo_cancel_fn fn = cancel_hook;
    void *ctx = cancel_ctx;
    zo_port_unlock(s);
    return zo_cancel_slot(slot, fn, ctx);
}

int zo_signal(uint32_t handle) {
    uint32_t s = zo_port_lock();
    op_t *op = find(handle);
    int rc = ZO_STALE;
    if (op != NULL && ZO_KIND_SIGNALLED(op->kind)) {
        op->signalled = true;
        rc = ZO_OK;
    } else {
        stats.signals_stale++;
    }
    zo_port_unlock(s);
    return rc;
}

bool zo_next_ready(uint8_t slot, uint32_t now_us, uint32_t *generation, uint32_t *handle) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    uint32_t s = zo_port_lock();
    for (uint32_t i = 0; i < ZO_PER_SLOT; ++i) {
        op_t *op = &ops[slot][i];
        if (op->generation == 0 || op->posted) {
            continue;
        }
        bool ready = op->kind == ZO_KIND_TIMER ? op->armed && due(now_us, op->due_us) : op->signalled;
        if (!ready) {
            continue;
        }
        op->posted = true;
        stats.posted++;
        *generation = op->generation;
        *handle = make_handle(slot, i, op->seq);
        zo_port_unlock(s);
        return true;
    }
    zo_port_unlock(s);
    return false;
}

void zo_unpost(uint32_t handle) {
    uint32_t s = zo_port_lock();
    op_t *op = find(handle);
    if (op != NULL && op->posted) {
        op->posted = false;
        stats.posted--;
    }
    zo_port_unlock(s);
}

int zo_deliver(uint32_t handle, uint8_t slot, uint32_t generation, uint32_t now_us, uint8_t *kind) {
    uint32_t s = zo_port_lock();
    op_t *op = find(handle);
    // Only the event core 0 posted for this live operation counts. Anything
    // else, such as a completion posted just before a cancel or a forged
    // handle, is dropped without running guest code.
    if (op == NULL || ZO_HANDLE_SLOT(handle) != slot || op->generation != generation || !op->posted) {
        stats.stale++;
        zo_port_unlock(s);
        return ZO_STALE;
    }
    *kind = op->kind;
    op->posted = false;
    stats.delivered++;
    if (ZO_KIND_SIGNALLED(op->kind)) {
        op->signalled = false;
    } else if (op->period_us == 0) {
        release(op);
        stats.closed++;
    } else {
        // Coalesce ticks that delivery missed into this one.
        op->due_us += op->period_us;
        if (due(now_us, op->due_us)) {
            op->due_us = now_us + op->period_us;
            stats.coalesced++;
        }
    }
    zo_port_unlock(s);
    return ZO_OK;
}

bool zo_live(uint32_t handle, uint8_t slot, uint32_t generation) {
    uint32_t s = zo_port_lock();
    op_t *op = find(handle);
    bool live = op != NULL && ZO_HANDLE_SLOT(handle) == slot && op->generation == generation;
    zo_port_unlock(s);
    return live;
}

uint32_t zo_count(uint8_t slot) {
    if (slot >= ZO_SLOTS) {
        return 0;
    }
    uint32_t n = 0;
    uint32_t s = zo_port_lock();
    for (uint32_t i = 0; i < ZO_PER_SLOT; ++i) {
        n += ops[slot][i].generation != 0;
    }
    zo_port_unlock(s);
    return n;
}

zo_stats_t zo_stats(void) {
    uint32_t s = zo_port_lock();
    zo_stats_t copy = stats;
    zo_port_unlock(s);
    return copy;
}

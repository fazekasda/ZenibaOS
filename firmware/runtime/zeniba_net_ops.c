// SPDX-License-Identifier: Apache-2.0
//
// Readiness watches for native network resources. See zeniba_net_ops.h.

#include "zeniba_net_ops.h"

#include <string.h>

#define WATCH_NONE 0u
#define WATCH_LIVE 1u
#define WATCH_CANCELLED 2u
// Opened by zno_reserve_watch(), not yet registered by zno_watch().
#define WATCH_RESERVED 3u

typedef struct {
    uint32_t generation;
    uint32_t handle;
    uint8_t state;       // WATCH_*
    bool outstanding;    // signalled, not yet acknowledged by zno_take()
} watch_t;

typedef struct {
    zn_identity_t identity;
    uint32_t bits;
    bool tracked;
} resource_t;

static watch_t watches[ZO_SLOTS];
static resource_t resources[ZNO_RESOURCES];
static zno_stats_t stats;
static zo_cancel_fn hooks[ZNO_HOOKS];
static void *hook_ctx[ZNO_HOOKS];

static bool same_identity(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence && a->index == b->index &&
           a->slot == b->slot;
}

static bool valid_identity(const zn_identity_t *id) {
    return id != NULL && id->index < ZNO_RESOURCES && id->slot < ZO_SLOTS && id->generation != 0 &&
           id->reserved == 0;
}

// With the lock held: whether the owner has bits pending.
static bool owner_pending(uint8_t slot, uint32_t generation) {
    for (uint32_t i = 0; i < ZNO_RESOURCES; ++i) {
        const resource_t *r = &resources[i];
        if (r->tracked && r->bits != 0 && r->identity.slot == slot && r->identity.generation == generation) {
            return true;
        }
    }
    return false;
}

// With the lock held: claims the signal of a live watch. Returns whether the
// caller must call zo_signal() for *handle after unlocking.
static bool claim_signal(uint8_t slot, uint32_t generation, uint32_t *handle) {
    watch_t *w = &watches[slot];
    if (w->state != WATCH_LIVE || w->generation != generation) {
        return false;
    }
    if (w->outstanding) {
        stats.coalesced++;
        return false;
    }
    w->outstanding = true;
    *handle = w->handle;
    return true;
}

// Without the lock. A stale handle releases the watch if it is still the
// one registered.
static void send_signal(uint8_t slot, uint32_t handle) {
    int rc = zo_signal(handle);
    uint32_t s = zno_port_lock();
    stats.signals++;
    if (rc == ZO_STALE) {
        watch_t *w = &watches[slot];
        if (w->state != WATCH_NONE && w->handle == handle) {
            memset(w, 0, sizeof(*w));
            stats.stale_released++;
        }
    }
    zno_port_unlock(s);
}

void zno_reset(void) {
    uint32_t s = zno_port_lock();
    memset(watches, 0, sizeof(watches));
    memset(resources, 0, sizeof(resources));
    memset(&stats, 0, sizeof(stats));
    zno_port_unlock(s);
}

zn_status_t zno_track(const zn_identity_t *id) {
    if (!valid_identity(id)) {
        return ZN_STATUS_INVALID;
    }
    zn_status_t rc = ZN_STATUS_OK;
    uint32_t s = zno_port_lock();
    resource_t *r = &resources[id->index];
    if (!r->tracked) {
        r->identity = *id;
        r->bits = 0;
        r->tracked = true;
    } else if (!same_identity(&r->identity, id)) {
        rc = ZN_STATUS_BUSY;
    }
    zno_port_unlock(s);
    return rc;
}

zn_status_t zno_untrack(const zn_identity_t *id) {
    if (!valid_identity(id)) {
        return ZN_STATUS_INVALID;
    }
    zn_status_t rc = ZN_STATUS_STALE;
    uint32_t s = zno_port_lock();
    resource_t *r = &resources[id->index];
    if (r->tracked && same_identity(&r->identity, id)) {
        memset(r, 0, sizeof(*r));
        rc = ZN_STATUS_OK;
    }
    zno_port_unlock(s);
    return rc;
}

// With the lock held: whether the record holds the owner's watch, live or
// reserved.
static bool holds(const watch_t *w, uint32_t generation) {
    return w->generation == generation && (w->state == WATCH_LIVE || w->state == WATCH_RESERVED);
}

// Without the lock. Whether the owner holds a watch whose handle is still
// live. A record whose handle died without zno_unwatch(), for example
// closed after a failed rooting or ended by zo_shutdown() without the hook,
// is cleared, but only if the full record is unchanged after the zo_live()
// check, so a replacement written meanwhile is never lost. Bounded: after a
// few changed records it reports busy.
static bool owner_busy(uint8_t slot, uint32_t generation) {
    for (int tries = 0; tries < 4; ++tries) {
        uint32_t s = zno_port_lock();
        watch_t seen = watches[slot];
        zno_port_unlock(s);
        if (!holds(&seen, generation)) {
            return false;
        }
        if (zo_live(seen.handle, slot, generation)) {
            return true;
        }
        s = zno_port_lock();
        watch_t *w = &watches[slot];
        bool same = w->generation == seen.generation && w->handle == seen.handle && w->state == seen.state;
        if (same) {
            memset(w, 0, sizeof(*w));
            stats.reclaimed++;
        }
        zno_port_unlock(s);
        if (same) {
            return false;
        }
    }
    return true;
}

zn_status_t zno_reserve_watch(uint8_t slot, uint32_t generation, uint32_t *handle) {
    if (slot >= ZO_SLOTS || generation == 0 || handle == NULL) {
        return ZN_STATUS_INVALID;
    }
    if (owner_busy(slot, generation)) {
        return ZN_STATUS_BUSY;
    }
    // The kind is fixed here: zno_watch() accepts no other handle, so an IPC
    // or timer handle can never be signalled through a watch.
    uint32_t h = 0;
    int rc = zo_open(slot, generation, ZO_KIND_NATIVE, &h);
    if (rc == ZO_CLOSED) {
        return ZN_STATUS_CLOSED;
    }
    if (rc != ZO_OK) {
        return ZN_STATUS_NO_SPACE;
    }
    // A concurrent reservation for the same owner may have landed since
    // owner_busy(). Its handle was opened just now and is live, so it wins.
    uint32_t s = zno_port_lock();
    watch_t *x = &watches[slot];
    bool busy = holds(x, generation);
    if (!busy) {
        x->generation = generation;
        x->handle = h;
        x->state = WATCH_RESERVED;
        x->outstanding = false;
    }
    zno_port_unlock(s);
    if (busy) {
        zo_close(h, slot, generation);
        return ZN_STATUS_BUSY;
    }
    *handle = h;
    return ZN_STATUS_OK;
}

zn_status_t zno_watch(uint8_t slot, uint32_t generation, uint32_t handle) {
    if (slot >= ZO_SLOTS || generation == 0 || !zo_live(handle, slot, generation)) {
        return ZN_STATUS_INVALID;
    }
    bool signal = false;
    uint32_t h = 0;
    zn_status_t rc = ZN_STATUS_INVALID;
    uint32_t s = zno_port_lock();
    watch_t *w = &watches[slot];
    if (w->generation == generation && w->handle == handle) {
        if (w->state == WATCH_RESERVED) {
            w->state = WATCH_LIVE;
            rc = ZN_STATUS_OK;
            if (owner_pending(slot, generation)) {
                signal = claim_signal(slot, generation, &h);
            }
        } else if (w->state == WATCH_LIVE) {
            rc = ZN_STATUS_BUSY;
        }
    }
    zno_port_unlock(s);
    if (signal) {
        send_signal(slot, h);
    }
    return rc;
}

zn_status_t zno_unwatch(uint8_t slot, uint32_t generation, uint32_t handle) {
    if (slot >= ZO_SLOTS) {
        return ZN_STATUS_INVALID;
    }
    zn_status_t rc = ZN_STATUS_STALE;
    uint32_t s = zno_port_lock();
    watch_t *w = &watches[slot];
    if (w->state != WATCH_NONE && w->generation == generation && w->handle == handle) {
        memset(w, 0, sizeof(*w));
        rc = ZN_STATUS_OK;
    }
    zno_port_unlock(s);
    return rc;
}

zn_status_t zno_ready(const zn_identity_t *id, uint32_t bits) {
    if (!valid_identity(id) || bits == 0) {
        return ZN_STATUS_INVALID;
    }
    bool signal = false;
    uint32_t h = 0;
    zn_status_t rc = ZN_STATUS_OK;
    uint32_t s = zno_port_lock();
    resource_t *r = &resources[id->index];
    if (!r->tracked || !same_identity(&r->identity, id)) {
        stats.stale_reports++;
        rc = ZN_STATUS_STALE;
    } else {
        r->bits |= bits;
        signal = claim_signal(id->slot, id->generation, &h);
    }
    zno_port_unlock(s);
    if (signal) {
        send_signal(id->slot, h);
    }
    return rc;
}

uint32_t zno_take(uint8_t slot, uint32_t generation, zno_event_t *out, uint32_t max) {
    if (slot >= ZO_SLOTS) {
        return 0;
    }
    uint32_t n = 0;
    bool signal = false;
    uint32_t h = 0;
    uint32_t s = zno_port_lock();
    for (uint32_t i = 0; i < ZNO_RESOURCES && n < max; ++i) {
        resource_t *r = &resources[i];
        if (r->tracked && r->bits != 0 && r->identity.slot == slot && r->identity.generation == generation) {
            out[n].identity = r->identity;
            out[n].bits = r->bits;
            r->bits = 0;
            n++;
        }
    }
    watch_t *w = &watches[slot];
    if (w->state == WATCH_LIVE && w->generation == generation) {
        // The acknowledgement, then the recheck in the same critical section.
        w->outstanding = false;
        if (owner_pending(slot, generation)) {
            signal = claim_signal(slot, generation, &h);
        }
    }
    zno_port_unlock(s);
    if (signal) {
        send_signal(slot, h);
    }
    return n;
}

bool zno_hook_add(zo_cancel_fn fn, void *ctx) {
    if (fn == NULL) {
        return false;
    }
    bool added = false;
    uint32_t s = zno_port_lock();
    for (uint32_t i = 0; i < ZNO_HOOKS; ++i) {
        if (hooks[i] == NULL) {
            hooks[i] = fn;
            hook_ctx[i] = ctx;
            added = true;
            break;
        }
    }
    zno_port_unlock(s);
    return added;
}

// Registered with zo_set_cancel_hook(). Runs every user without the lock.
static void dispatch(uint32_t handle, uint8_t kind, void *ctx) {
    (void)ctx;
    zo_cancel_fn fns[ZNO_HOOKS];
    void *ctxs[ZNO_HOOKS];
    uint32_t s = zno_port_lock();
    memcpy(fns, hooks, sizeof(fns));
    memcpy(ctxs, hook_ctx, sizeof(ctxs));
    zno_port_unlock(s);
    for (uint32_t i = 0; i < ZNO_HOOKS; ++i) {
        if (fns[i] != NULL) {
            fns[i](handle, kind, ctxs[i]);
        }
    }
}

void zno_install(void) {
    // Idempotent: the watch hook is added once.
    bool present = false;
    uint32_t s = zno_port_lock();
    for (uint32_t i = 0; i < ZNO_HOOKS; ++i) {
        present |= hooks[i] == zno_cancelled;
    }
    zno_port_unlock(s);
    if (!present) {
        zno_hook_add(zno_cancelled, NULL);
    }
    zo_set_cancel_hook(dispatch, NULL);
}

void zno_cancelled(uint32_t handle, uint8_t kind, void *ctx) {
    (void)ctx;
    uint32_t slot = ZO_HANDLE_SLOT(handle);
    if (kind != ZO_KIND_NATIVE || slot >= ZO_SLOTS) {
        return;
    }
    uint32_t s = zno_port_lock();
    watch_t *w = &watches[slot];
    if ((w->state == WATCH_LIVE || w->state == WATCH_RESERVED) && w->handle == handle) {
        w->state = WATCH_CANCELLED;
        w->outstanding = false;
        stats.cancelled++;
    }
    zno_port_unlock(s);
}

bool zno_watching(uint8_t slot, uint32_t generation, uint32_t *handle) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    uint32_t s = zno_port_lock();
    const watch_t *w = &watches[slot];
    bool live = w->state == WATCH_LIVE && w->generation == generation;
    if (live && handle != NULL) {
        *handle = w->handle;
    }
    zno_port_unlock(s);
    return live;
}

zno_stats_t zno_stats(void) {
    uint32_t s = zno_port_lock();
    zno_stats_t copy = stats;
    zno_port_unlock(s);
    return copy;
}

bool zno_empty(void) {
    bool empty = true;
    uint32_t s = zno_port_lock();
    for (uint32_t i = 0; i < ZO_SLOTS; ++i) {
        empty &= watches[i].state == WATCH_NONE;
    }
    for (uint32_t i = 0; i < ZNO_RESOURCES; ++i) {
        empty &= !resources[i].tracked;
    }
    zno_port_unlock(s);
    return empty;
}

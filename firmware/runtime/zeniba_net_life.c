// SPDX-License-Identifier: Apache-2.0
//
// Stop and soft reset of native network resources. See zeniba_net_life.h.

#include "zeniba_net_life.h"

#include <string.h>

#define RES_EMPTY 0u
#define RES_OPEN 1u
#define RES_CLOSING 2u

typedef struct {
    zn_identity_t identity;
    uint8_t state; // RES_*
} res_t;

static res_t table[ZNL_RESOURCES];
static uint32_t live_generation[ZO_SLOTS];
static uint32_t epoch = 1;
static znl_ops_t hooks;
static znl_stats_t stats;

static bool same_identity(const zn_identity_t *a, const zn_identity_t *b) {
    return a->vm_epoch == b->vm_epoch && a->generation == b->generation &&
           a->interface_epoch == b->interface_epoch && a->sequence == b->sequence && a->index == b->index &&
           a->slot == b->slot;
}

static bool valid_identity(const zn_identity_t *id) {
    return id != NULL && id->index < ZNL_RESOURCES && id->slot < ZO_SLOTS && id->generation != 0 &&
           id->reserved == 0 && id->vm_epoch != 0;
}

// Without any lock.
static void cancel(const znl_ops_t *h, const zn_identity_t *id) {
    if (h->cancel != NULL) {
        h->cancel(h->ctx, id);
    }
}

void znl_bind(const znl_ops_t *ops) {
    uint32_t s = zno_port_lock();
    if (ops == NULL) {
        memset(&hooks, 0, sizeof(hooks));
    } else {
        hooks = *ops;
    }
    zno_port_unlock(s);
}

uint32_t znl_epoch(void) {
    uint32_t s = zno_port_lock();
    uint32_t e = epoch;
    zno_port_unlock(s);
    return e;
}

zn_status_t znl_begin(uint8_t slot, uint32_t generation) {
    if (slot >= ZO_SLOTS || generation == 0) {
        return ZN_STATUS_INVALID;
    }
    uint32_t s = zno_port_lock();
    live_generation[slot] = generation;
    zno_port_unlock(s);
    return ZN_STATUS_OK;
}

zn_status_t znl_open(const zn_identity_t *id) {
    if (!valid_identity(id)) {
        return ZN_STATUS_INVALID;
    }
    zn_status_t rc = ZN_STATUS_OK;
    bool created = false;
    uint32_t s = zno_port_lock();
    res_t *r = &table[id->index];
    if (id->vm_epoch != epoch || live_generation[id->slot] != id->generation) {
        stats.stale++;
        rc = ZN_STATUS_STALE;
    } else if (r->state == RES_OPEN && same_identity(&r->identity, id)) {
        rc = ZN_STATUS_OK; // already open
    } else if (r->state != RES_EMPTY) {
        rc = ZN_STATUS_BUSY;
    } else {
        r->identity = *id;
        r->state = RES_OPEN;
        stats.opened++;
        created = true;
    }
    zno_port_unlock(s);
    if (!created) {
        return rc;
    }
    // zno_track() takes the same lock, so it runs after the record is
    // written. A stop or reset that ran in between already ended the record;
    // then the tracking is undone and the caller learns that cancel or reap
    // already has the resource.
    zn_status_t t = zno_track(id);
    s = zno_port_lock();
    bool still = r->state == RES_OPEN && same_identity(&r->identity, id);
    if (t != ZN_STATUS_OK && still) {
        memset(r, 0, sizeof(*r));
        stats.opened--;
    }
    zno_port_unlock(s);
    if (t == ZN_STATUS_OK && !still) {
        zno_untrack(id);
        return ZN_STATUS_CANCELLED;
    }
    return t == ZN_STATUS_OK ? ZN_STATUS_OK : t;
}

zn_status_t znl_close(const zn_identity_t *id) {
    if (!valid_identity(id)) {
        return ZN_STATUS_INVALID;
    }
    bool closed = false;
    znl_ops_t h;
    uint32_t s = zno_port_lock();
    res_t *r = &table[id->index];
    if (r->state == RES_OPEN && same_identity(&r->identity, id)) {
        r->state = RES_CLOSING;
        stats.closed++;
        closed = true;
    } else {
        stats.stale++;
    }
    h = hooks;
    zno_port_unlock(s);
    if (!closed) {
        return ZN_STATUS_STALE;
    }
    zno_untrack(id);
    cancel(&h, id);
    return ZN_STATUS_OK;
}

zn_status_t znl_released(const zn_identity_t *id) {
    if (!valid_identity(id)) {
        return ZN_STATUS_INVALID;
    }
    zn_status_t rc = ZN_STATUS_STALE;
    uint32_t s = zno_port_lock();
    res_t *r = &table[id->index];
    if (r->state == RES_CLOSING && same_identity(&r->identity, id)) {
        memset(r, 0, sizeof(*r));
        stats.released++;
        rc = ZN_STATUS_OK;
    } else {
        stats.stale++;
    }
    zno_port_unlock(s);
    return rc;
}

uint32_t znl_stop_slot(uint8_t slot) {
    if (slot >= ZO_SLOTS) {
        return 0;
    }
    zn_identity_t ids[ZNL_RESOURCES];
    uint32_t n = 0;
    znl_ops_t h;
    uint32_t s = zno_port_lock();
    live_generation[slot] = 0;
    for (uint32_t i = 0; i < ZNL_RESOURCES; ++i) {
        res_t *r = &table[i];
        // Every generation of the slot: a Launch that finds resources of an
        // earlier instance tears them down the same way.
        if (r->state == RES_OPEN && r->identity.slot == slot) {
            r->state = RES_CLOSING;
            ids[n++] = r->identity;
        }
    }
    stats.stop_cancels += n;
    h = hooks;
    zno_port_unlock(s);
    // Pending readiness first, so a late zno_ready() for them is STALE, then
    // core 0 hears of each.
    for (uint32_t i = 0; i < n; ++i) {
        zno_untrack(&ids[i]);
    }
    for (uint32_t i = 0; i < n; ++i) {
        cancel(&h, &ids[i]);
    }
    return n;
}

uint32_t znl_reset(void) {
    zn_identity_t ids[ZNL_RESOURCES];
    uint32_t n = 0;
    znl_ops_t h;
    uint32_t s = zno_port_lock();
    for (uint32_t i = 0; i < ZNL_RESOURCES; ++i) {
        if (table[i].state != RES_EMPTY) {
            ids[n++] = table[i].identity;
        }
    }
    h = hooks;
    zno_port_unlock(s);
    // The records stay until every reap returned, so znl_held() never reads
    // zero while the service still holds anything. A znl_released() from
    // inside reap is accepted.
    for (uint32_t i = 0; i < n; ++i) {
        if (h.reap != NULL) {
            h.reap(h.ctx, &ids[i]);
        }
    }
    s = zno_port_lock();
    memset(table, 0, sizeof(table));
    memset(live_generation, 0, sizeof(live_generation));
    epoch++;
    if (epoch == 0) {
        epoch = 1;
    }
    stats.reaped += n;
    stats.resets++;
    zno_port_unlock(s);
    // The pairing N12 asks for: watches and tracked readiness end with the
    // VM. zno_reset() clears its counters too.
    zno_reset();
    return n;
}

uint32_t znl_held(uint8_t slot) {
    uint32_t n = 0;
    uint32_t s = zno_port_lock();
    for (uint32_t i = 0; i < ZNL_RESOURCES; ++i) {
        if (table[i].state != RES_EMPTY && (slot >= ZO_SLOTS || table[i].identity.slot == slot)) {
            n++;
        }
    }
    zno_port_unlock(s);
    return n;
}

bool znl_clean(void) {
    return znl_held(ZO_SLOTS) == 0 && zno_empty();
}

znl_stats_t znl_stats(void) {
    uint32_t s = zno_port_lock();
    znl_stats_t copy = stats;
    zno_port_unlock(s);
    return copy;
}

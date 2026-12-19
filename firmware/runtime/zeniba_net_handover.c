// SPDX-License-Identifier: Apache-2.0
//
// The worker handover of the native legacy network facade (task N44).
// zeniba_net_handover.h has the rules, the differences from V1 and the caller
// duties.
//
// A record says where the one worker of the current service stands:
//
//   NONE       nothing done for this (worker generation, service)
//   PENDING    the install operation is open and signalled; the worker's
//              dispatcher has not run it yet
//   INSTALLED  the facade is in the worker's module cache; EV_NET is owed
//   DONE       EV_NET was accepted, or the worker is gone: nothing more
//
// The record's key is (worker generation, service epoch). A different
// generation or a new service starts a new record, so each pair gets one
// install and, once the supervisor accepted it, one EV_NET.
//
// Threads. znh_step(), znh_service_*() and znh_reset() run on core 0 and are
// the only writers of the key. install_cb() runs on the worker's dispatcher,
// which may be core 1, and moves PENDING to INSTALLED or NONE. A short lock
// (zo_port_lock(), as zeniba_net_legacy.c uses for its counters) guards the
// record. No lock is held while MicroPython, zeniba_ops or the supervisor is
// called. The supervisor is called from core 0 only.

#include <string.h>

#include "py/obj.h"
#include "py/objexcept.h"
#include "py/runtime.h"

#include "zeniba_ipc_py.h"
#include "zeniba_loader.h"
#include "zeniba_net_handover.h"
#include "zeniba_net_legacy.h"
#include "zeniba_ops.h"
#include "zeniba_supervisor.h"
#include "zeniba_op_open.h"

_Static_assert(ZNH_SLOT == ZENIBA_SLOT_WORKER, "the handover serves the worker slot");

typedef enum {
    STAGE_NONE,
    STAGE_PENDING,
    STAGE_INSTALLED,
    STAGE_DONE,
} stage_t;

static struct {
    bool service;         // a native service exists
    uint32_t epoch;       // advances with each znh_service_started()
    uint32_t gen;         // worker generation of the record, 0 for none
    uint32_t record_epoch; // service epoch of the record
    stage_t stage;
    uint32_t handle;      // the install operation while PENDING
} st;

static znh_stats_t stats;

static void bump(uint32_t *field) {
    uint32_t s = zo_port_lock();
    (*field)++;
    zo_port_unlock(s);
}

void znh_reset(void) {
    uint32_t s = zo_port_lock();
    memset(&st, 0, sizeof(st));
    memset(&stats, 0, sizeof(stats));
    zo_port_unlock(s);
}

void znh_service_started(void) {
    uint32_t s = zo_port_lock();
    st.service = true;
    st.epoch++;
    zo_port_unlock(s);
}

void znh_service_stopped(void) {
    uint32_t s = zo_port_lock();
    st.service = false;
    zo_port_unlock(s);
}

znh_stats_t znh_stats(void) {
    uint32_t s = zo_port_lock();
    znh_stats_t copy = stats;
    zo_port_unlock(s);
    return copy;
}

// The supervisor's answer to a post, as the facade classifies it. Core 0.
int znlg_port_post(uint8_t slot, uint32_t generation, uint16_t kind, uint32_t arg) {
    int32_t rc = zeniba_sv_post_event(slot, generation, kind, arg);
    if (rc == ZENIBA_OK) {
        return ZNLG_POST_OK;
    }
    return rc == ZENIBA_ERR_FULL ? ZNLG_POST_FULL : ZNLG_POST_STALE;
}

// ---- the worker's dispatcher ---------------------------------------------

// Puts the facade into the worker's module cache. False if the store raised or
// there is no cache; the dispatcher must not see an exception from here, which
// would stop the worker.
static bool store_facade(uint8_t slot) {
    mp_obj_t modules = zl_modules(slot);
    if (!mp_obj_is_type(modules, &mp_type_dict)) {
        return false;
    }
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_dict_store(modules, MP_OBJ_NEW_QSTR(MP_QSTR_zeniba_net), znlg_facade());
        nlr_pop();
        return true;
    }
    return false;
}

// The callback of the install operation: install_cb(ctx, handle) on the
// worker's dispatcher, with the worker bound to the thread.
static mp_obj_t install_cb(mp_obj_t ctx, mp_obj_t handle_obj) {
    (void)ctx;
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    const uint32_t handle = (uint32_t)mp_obj_get_int_truncated(handle_obj);

    // The generation is checked here, against the record, and again at the
    // post. A record that moved on (another worker, another service, a
    // service that stopped) is not given this install.
    uint32_t s = zo_port_lock();
    const bool wanted = slot == ZNH_SLOT && st.stage == STAGE_PENDING && st.handle == handle
        && st.gen == generation && st.service && st.record_epoch == st.epoch;
    zo_port_unlock(s);

    const bool stored = wanted && store_facade(slot);

    s = zo_port_lock();
    if (wanted && st.stage == STAGE_PENDING && st.handle == handle && st.gen == generation) {
        if (stored) {
            st.stage = STAGE_INSTALLED;
            stats.installed++;
        } else {
            st.stage = STAGE_NONE;
            st.handle = 0;
            stats.install_failed++;
        }
    } else {
        stats.install_stale++;
    }
    zo_port_unlock(s);

    // The entry goes back whatever happened. The record already says where it
    // stands, so core 0 never reads a half state.
    if (zo_close(handle, slot, generation) == ZO_OK) {
        zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(install_obj, install_cb);

// ---- core 0 --------------------------------------------------------------

// Opens the install operation and signals it. A refusal leaves the record in
// NONE; the next step tries again.
static void open_install(uint32_t gen) {
    mp_obj_t handle_obj = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        handle_obj = zr_open_operation(ZNH_SLOT, gen, ZO_KIND_NATIVE, MP_OBJ_FROM_PTR(&install_obj),
            zi_port_roots(ZNH_SLOT), NULL, 0, 0);
        nlr_pop();
    } else {
        // "too many operations" and "operations closed" are RuntimeErrors; a
        // failed allocation is a MemoryError. None may leave the step hook.
        mp_obj_t exc = MP_OBJ_FROM_PTR(nlr.ret_val);
        bump(mp_obj_is_exact_type(exc, &mp_type_RuntimeError) ? &stats.open_refused : &stats.open_failed);
        return;
    }
    const uint32_t handle = (uint32_t)mp_obj_get_int_truncated(handle_obj);

    // PENDING first: the callback looks for it, and the signal below is what
    // lets it run.
    uint32_t s = zo_port_lock();
    st.stage = STAGE_PENDING;
    st.handle = handle;
    stats.opened++;
    zo_port_unlock(s);

    if (zo_signal(handle) != ZO_OK) {
        // The worker stopped meanwhile: the entry is stale, nothing will run.
        (void)zo_close(handle, ZNH_SLOT, gen);
        zi_port_roots(ZNH_SLOT)[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
        s = zo_port_lock();
        if (st.stage == STAGE_PENDING && st.handle == handle) {
            st.stage = STAGE_NONE;
            st.handle = 0;
        }
        zo_port_unlock(s);
    }
}

// Posts EV_NET for an installed facade. A full queue keeps the record in
// INSTALLED: the next step posts again and the facade is not touched.
static void post_ready(uint32_t gen) {
    // The worker may have been replaced since the step began.
    int rc = ZNLG_POST_STALE;
    if (zeniba_sv_occupant(ZNH_SLOT) == gen && zeniba_sv_phase(ZNH_SLOT) == ZENIBA_PHASE_RUNNING) {
        rc = znlg_port_post(ZNH_SLOT, gen, ZNLG_EV_NET, 0);
    }
    uint32_t s = zo_port_lock();
    if (st.gen == gen && st.stage == STAGE_INSTALLED) {
        if (rc == ZNLG_POST_OK) {
            st.stage = STAGE_DONE;
            stats.posts++;
        } else if (rc == ZNLG_POST_FULL) {
            stats.post_full++;
        } else {
            // Not the occupant any more. A new generation has its own record.
            st.stage = STAGE_DONE;
            stats.post_stale++;
        }
    }
    zo_port_unlock(s);
}

void znh_step(void) {
    const uint32_t gen = zeniba_sv_occupant(ZNH_SLOT);
    const bool running = gen != 0 && zeniba_sv_phase(ZNH_SLOT) == ZENIBA_PHASE_RUNNING;

    uint32_t s = zo_port_lock();
    stats.steps++;
    if (st.gen != 0 && st.gen != gen) {
        // The worker of the record stopped or was replaced. Its operation, if
        // still open, was cancelled by the stop.
        st.gen = 0;
        st.stage = STAGE_NONE;
        st.handle = 0;
        stats.dropped++;
    }
    if (!st.service || !running) {
        zo_port_unlock(s);
        return;
    }
    if (st.gen != gen || st.record_epoch != st.epoch) {
        // A new (worker, service) pair. An install operation of the previous
        // record that is still open closes itself when its callback runs.
        st.gen = gen;
        st.record_epoch = st.epoch;
        st.stage = STAGE_NONE;
        st.handle = 0;
    }
    const stage_t stage = st.stage;
    const uint32_t handle = st.handle;
    zo_port_unlock(s);

    switch (stage) {
        case STAGE_NONE:
            open_install(gen);
            break;
        case STAGE_PENDING:
            if (!zo_live(handle, ZNH_SLOT, gen)) {
                // The entry is gone and the callback never moved the record
                // (it sets INSTALLED or NONE before it closes the entry).
                s = zo_port_lock();
                if (st.stage == STAGE_PENDING && st.handle == handle) {
                    st.stage = STAGE_NONE;
                    st.handle = 0;
                }
                zo_port_unlock(s);
            }
            break;
        case STAGE_INSTALLED:
            post_ready(gen);
            break;
        case STAGE_DONE:
            break;
    }
}

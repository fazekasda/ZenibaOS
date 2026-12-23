// SPDX-License-Identifier: Apache-2.0
//
// `_zhtest`: plays the supervisor, the runtime's dispatcher and the loader's
// module cache around firmware/runtime/zeniba_net_handover.c on the unix port.
//
//  - The supervisor functions the handover calls (zeniba_sv_occupant,
//    zeniba_sv_phase, zeniba_sv_post_event) are defined here with the
//    supervisor's rules: a post to another generation is stale, a stopping
//    instance refuses, a full queue (eight events by default) answers FULL.
//  - dispatch(slot) does what run() and the slot's dispatcher do: posts every
//    ready operation, stops at the first refused post and gives it back with
//    zo_unpost(), then takes the events in order. An operation event runs its
//    callback with the instance bound to the thread, as dispatch() of
//    zeniba_runtime.c does; any other event is recorded for the test.
//  - zl_modules() returns a plain dict per slot, new for each launch.
//
// Single threaded, so the port lock is a counter. The counter also shows
// whether guest code or the supervisor ran under it.

#include <string.h>

#include "py/runtime.h"

#include "zeniba_ipc_py.h"
#include "zeniba_loader.h"
#include "zeniba_net_handover.h"
#include "zeniba_net_legacy.h"
#include "zeniba_ops.h"
#include "zeniba_supervisor.h"


#define EVENT_QUEUE 8u
#define SEEN_MAX 64u

typedef struct {
    uint16_t kind;
    uint32_t arg;
} event_t;

static bool bound;
static uint8_t bound_slot;
static uint32_t bound_generation;
static uint32_t next_generation;
static uint32_t occupant[ZO_SLOTS]; // generation running in the slot, 0 if none
static int32_t phase[ZO_SLOTS];
static event_t queue[ZO_SLOTS][EVENT_QUEUE * 4u];
static uint32_t queued[ZO_SLOTS];
static uint32_t queue_limit[ZO_SLOTS];
static event_t seen[ZO_SLOTS][SEEN_MAX];
static uint32_t seen_n[ZO_SLOTS];
static uint32_t posts_ok[ZO_SLOTS], posts_full[ZO_SLOTS], posts_stale[ZO_SLOTS];
static uint32_t lock_depth;
static uint32_t handle_fail_in;
static uint32_t sv_calls_under_lock;
static int32_t forced_post_rc;
static int32_t race_in; // supervisor calls until the worker is stopped under the caller

MP_REGISTER_ROOT_POINTER(mp_obj_t zhtest_roots[ZO_SLOTS * ZO_PER_SLOT]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zhtest_ctx[ZO_SLOTS]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zhtest_mods[ZO_SLOTS]);

uint32_t zo_port_lock(void) {
    lock_depth++;
    return 0;
}

void zo_port_unlock(uint32_t state) {
    (void)state;
    lock_depth--;
}

mp_obj_t zhtest_handle_obj(uint32_t handle) {
    if (handle_fail_in != 0 && --handle_fail_in == 0) {
        mp_raise_type(&mp_type_MemoryError);
    }
    return mp_obj_new_int_from_uint(handle);
}

void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    if (!bound) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance on this thread"));
    }
    *slot = bound_slot;
    *generation = bound_generation;
}

mp_obj_t *zi_port_roots(uint8_t slot) {
    return &MP_STATE_VM(zhtest_roots)[slot * ZO_PER_SLOT];
}

mp_obj_t zl_modules(uint8_t slot) {
    mp_obj_t m = slot < ZO_SLOTS ? MP_STATE_VM(zhtest_mods)[slot] : MP_OBJ_NULL;
    return m != MP_OBJ_NULL ? m : mp_const_none;
}

// ---- the supervisor ----------------------------------------------------------

static void race_tick(void) {
    if (race_in != 0 && --race_in == 0) {
        occupant[1] = 0;
        phase[1] = ZENIBA_PHASE_FREE;
        queued[1] = 0;
        (void)zo_stop_slot(1);
    }
}

uint32_t zeniba_sv_occupant(uint8_t slot) {
    race_tick();
    if (lock_depth != 0) {
        sv_calls_under_lock++;
    }
    return slot < ZO_SLOTS ? occupant[slot] : 0;
}

int32_t zeniba_sv_phase(uint8_t slot) {
    race_tick();
    if (lock_depth != 0) {
        sv_calls_under_lock++;
    }
    return slot < ZO_SLOTS ? phase[slot] : ZENIBA_ERR_ARGUMENT;
}

int32_t zeniba_sv_post_event(uint8_t slot, uint32_t generation, uint16_t kind, uint32_t arg) {
    if (lock_depth != 0) {
        sv_calls_under_lock++;
    }
    if (slot >= ZO_SLOTS || generation == 0) {
        return ZENIBA_ERR_ARGUMENT;
    }
    if (forced_post_rc != 0 && kind != ZENIBA_EVENT_OPERATION) {
        int32_t rc = forced_post_rc;
        forced_post_rc = 0;
        return rc;
    }
    if (occupant[slot] != generation) {
        posts_stale[slot]++;
        return ZENIBA_ERR_STALE;
    }
    if (phase[slot] == ZENIBA_PHASE_STOPPING) {
        posts_stale[slot]++;
        return ZENIBA_ERR_STOPPING;
    }
    if (queued[slot] >= queue_limit[slot]) {
        posts_full[slot]++;
        return ZENIBA_ERR_FULL;
    }
    queue[slot][queued[slot]++] = (event_t){kind, arg};
    posts_ok[slot]++;
    return ZENIBA_OK;
}

static uint8_t slot_arg(mp_obj_t o) {
    mp_int_t s = mp_obj_get_int(o);
    if (s < 0 || s >= ZO_SLOTS) {
        mp_raise_ValueError(MP_ERROR_TEXT("slot"));
    }
    return (uint8_t)s;
}

static uint32_t u32(mp_obj_t o) {
    return (uint32_t)mp_obj_get_int_truncated(o);
}

static void clear_roots(uint8_t slot) {
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        zi_port_roots(slot)[i] = MP_OBJ_NULL;
    }
}

// ---- the test API ------------------------------------------------------------

static mp_obj_t zt_reset(void) {
    (void)zo_shutdown();
    zo_reset();
    znh_reset();
    znlg_reset();
    for (uint8_t s = 0; s < ZO_SLOTS; ++s) {
        clear_roots(s);
        MP_STATE_VM(zhtest_ctx)[s] = MP_OBJ_NULL;
        MP_STATE_VM(zhtest_mods)[s] = MP_OBJ_NULL;
        occupant[s] = 0;
        phase[s] = ZENIBA_PHASE_FREE;
        queued[s] = 0;
        queue_limit[s] = EVENT_QUEUE;
        seen_n[s] = 0;
        posts_ok[s] = posts_full[s] = posts_stale[s] = 0;
    }
    // znlg_reset() drops the cached transfer objects itself.
    for (size_t i = 0; i < ZNLG_TRANSFERS; ++i) {
        if (MP_STATE_VM(znlg_objs)[i] != MP_OBJ_NULL) {
            mp_raise_msg(&mp_type_AssertionError, MP_ERROR_TEXT("znlg_reset kept a transfer object"));
        }
    }
    bound = false;
    next_generation = 0;
    handle_fail_in = 0;
    sv_calls_under_lock = 0;
    forced_post_rc = 0;
    race_in = 0;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_reset_obj, zt_reset);

// launch(slot) -> generation. A new instance in STARTING with an empty module
// cache and its ctx, as the runtime's Launch.
static mp_obj_t zt_launch(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t generation = ++next_generation;
    occupant[slot] = generation;
    phase[slot] = ZENIBA_PHASE_STARTING;
    queued[slot] = 0;
    MP_STATE_VM(zhtest_mods)[slot] = mp_obj_new_dict(0);
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(slot), mp_obj_new_int_from_uint(generation)};
    MP_STATE_VM(zhtest_ctx)[slot] = mp_obj_new_tuple(2, items);
    return mp_obj_new_int_from_uint(generation);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_launch_obj, zt_launch);

// set_phase(slot, phase)
static mp_obj_t zt_set_phase(mp_obj_t slot_in, mp_obj_t p) {
    phase[slot_arg(slot_in)] = (int32_t)mp_obj_get_int(p);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_set_phase_obj, zt_set_phase);

// stop(slot) -> operations cancelled. A Stop's teardown: events dropped,
// operations cancelled, roots, ctx and module cache released.
static mp_obj_t zt_stop(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    occupant[slot] = 0;
    phase[slot] = ZENIBA_PHASE_FREE;
    queued[slot] = 0;
    uint32_t n = zo_stop_slot(slot);
    clear_roots(slot);
    MP_STATE_VM(zhtest_ctx)[slot] = MP_OBJ_NULL;
    MP_STATE_VM(zhtest_mods)[slot] = MP_OBJ_NULL;
    return mp_obj_new_int_from_uint(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_stop_obj, zt_stop);

// modules(slot) -> the slot's module cache, or None.
static mp_obj_t zt_modules(mp_obj_t slot_in) {
    return zl_modules(slot_arg(slot_in));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_modules_obj, zt_modules);

// drop_modules(slot): the slot has no cache, as a context that was released.
static mp_obj_t zt_drop_modules(mp_obj_t slot_in) {
    MP_STATE_VM(zhtest_mods)[slot_arg(slot_in)] = MP_OBJ_NULL;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_drop_modules_obj, zt_drop_modules);

// new_modules(slot): an empty cache again.
static mp_obj_t zt_new_modules(mp_obj_t slot_in) {
    MP_STATE_VM(zhtest_mods)[slot_arg(slot_in)] = mp_obj_new_dict(0);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_new_modules_obj, zt_new_modules);

static mp_obj_t zt_facade(void) {
    return znlg_facade();
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_facade_obj, zt_facade);

static mp_obj_t zt_service(mp_obj_t up) {
    if (mp_obj_is_true(up)) {
        znh_service_started();
    } else {
        znh_service_stopped();
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_service_obj, zt_service);

static mp_obj_t zt_step(void) {
    znh_step();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_step_obj, zt_step);

// fill(slot, n) -> events queued: n filler events, as the shell's own posts.
static mp_obj_t zt_fill(mp_obj_t slot_in, mp_obj_t n_in) {
    uint8_t slot = slot_arg(slot_in);
    for (mp_int_t i = 0; i < mp_obj_get_int(n_in) && queued[slot] < queue_limit[slot]; ++i) {
        queue[slot][queued[slot]++] = (event_t){0x100, (uint32_t)i};
    }
    return mp_obj_new_int_from_uint(queued[slot]);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_fill_obj, zt_fill);

// limit(slot, n): the queue depth.
static mp_obj_t zt_limit(mp_obj_t slot_in, mp_obj_t n) {
    queue_limit[slot_arg(slot_in)] = u32(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_limit_obj, zt_limit);

// ops(slot, n) -> handles: n more native operation entries of the current
// instance, as the app's own _zeniba.listen().
static mp_obj_t zt_ops(mp_obj_t slot_in, mp_obj_t n_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (mp_int_t i = 0; i < mp_obj_get_int(n_in); ++i) {
        uint32_t handle;
        if (zo_open(slot, occupant[slot], ZO_KIND_NATIVE, &handle) != ZO_OK) {
            break;
        }
        zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = mp_const_none;
        mp_obj_list_append(list, mp_obj_new_int_from_uint(handle));
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_ops_obj, zt_ops);

// release(slot, handle) -> bool: the app closes one of its entries.
static mp_obj_t zt_release(mp_obj_t slot_in, mp_obj_t h) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t handle = u32(h);
    if (zo_close(handle, slot, occupant[slot]) != ZO_OK) {
        return mp_const_false;
    }
    zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_release_obj, zt_release);

// dispatch(slot, limit=-1) -> events handled. At most `limit` events; run() and
// the dispatcher, see the head of this file.
static mp_obj_t zt_dispatch(size_t n_args, const mp_obj_t *args) {
    uint8_t slot = slot_arg(args[0]);
    mp_int_t budget = n_args > 1 ? mp_obj_get_int(args[1]) : -1;
    mp_int_t ran = 0;
    for (;;) {
        uint32_t generation, handle;
        while (zo_next_ready(slot, 0, &generation, &handle)) {
            if (zeniba_sv_post_event(slot, generation, ZENIBA_EVENT_OPERATION, handle) != ZENIBA_OK) {
                zo_unpost(handle);
                break;
            }
        }
        if (queued[slot] == 0 || budget == 0) {
            break;
        }
        event_t e = queue[slot][0];
        memmove(&queue[slot][0], &queue[slot][1], (queued[slot] - 1u) * sizeof(event_t));
        queued[slot]--;
        budget--;
        ran++;
        if (e.kind != ZENIBA_EVENT_OPERATION) {
            if (seen_n[slot] < SEEN_MAX) {
                seen[slot][seen_n[slot]++] = e;
            }
            continue;
        }
        uint8_t kind;
        if (zo_deliver(e.arg, slot, occupant[slot], 0, &kind) != ZO_OK) {
            continue;
        }
        mp_obj_t callback = zi_port_roots(slot)[ZO_HANDLE_INDEX(e.arg)];
        if (callback == MP_OBJ_NULL) {
            continue;
        }
        bound = true;
        bound_slot = slot;
        bound_generation = occupant[slot];
        mp_obj_t cargs[2] = {MP_STATE_VM(zhtest_ctx)[slot], mp_obj_new_int_from_uint(e.arg)};
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {
            mp_call_function_n_kw(callback, 2, 0, cargs);
            nlr_pop();
        } else {
            bound = false;
            nlr_jump(nlr.ret_val);
        }
        bound = false;
    }
    return MP_OBJ_NEW_SMALL_INT(ran);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_dispatch_obj, 1, 2, zt_dispatch);

// take(slot) -> [(kind, arg), ...]: the events the worker's on_event saw since
// the last call.
static mp_obj_t zt_take(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (uint32_t i = 0; i < seen_n[slot]; ++i) {
        mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(seen[slot][i].kind), mp_obj_new_int_from_uint(seen[slot][i].arg)};
        mp_obj_list_append(list, mp_obj_new_tuple(2, items));
    }
    seen_n[slot] = 0;
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_take_obj, zt_take);

// call(slot, fn): fn(ctx) with the instance bound, as a worker callback.
static mp_obj_t zt_call(mp_obj_t slot_in, mp_obj_t fn) {
    uint8_t slot = slot_arg(slot_in);
    bound = true;
    bound_slot = slot;
    bound_generation = occupant[slot];
    mp_obj_t r = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        r = mp_call_function_1(fn, MP_STATE_VM(zhtest_ctx)[slot]);
        nlr_pop();
    } else {
        bound = false;
        nlr_jump(nlr.ret_val);
    }
    bound = false;
    return r;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_call_obj, zt_call);

// fail_handle(n): the n-th handle conversion from now raises MemoryError.
static mp_obj_t zt_fail_handle(mp_obj_t n) {
    handle_fail_in = u32(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_fail_handle_obj, zt_fail_handle);

// force_post(rc): the next post that is not an operation event answers rc
// without queueing, as when the worker is replaced between the handover's
// last check and the supervisor.
static mp_obj_t zt_force_post(mp_obj_t rc) {
    forced_post_rc = (int32_t)mp_obj_get_int(rc);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_force_post_obj, zt_force_post);

// race(n): the n-th supervisor query from now finds the worker stopped.
static mp_obj_t zt_race(mp_obj_t n) {
    race_in = (int32_t)mp_obj_get_int(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_race_obj, zt_race);

// drop_ops(slot): every operation of the slot vanishes, roots stay.
static mp_obj_t zt_drop_ops(mp_obj_t slot_in) {
    return mp_obj_new_int_from_uint(zo_cancel_slot(slot_arg(slot_in), NULL, NULL));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_drop_ops_obj, zt_drop_ops);

// state(slot) -> (operations, roots, queued events, accepted posts, full
//                 posts, stale posts, lock depth, supervisor calls under lock)
static mp_obj_t zt_state(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_int_t roots = 0;
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        roots += zi_port_roots(slot)[i] != MP_OBJ_NULL;
    }
    mp_obj_t items[8] = {mp_obj_new_int_from_uint(zo_count(slot)), MP_OBJ_NEW_SMALL_INT(roots),
        mp_obj_new_int_from_uint(queued[slot]), mp_obj_new_int_from_uint(posts_ok[slot]),
        mp_obj_new_int_from_uint(posts_full[slot]), mp_obj_new_int_from_uint(posts_stale[slot]),
        mp_obj_new_int_from_uint(lock_depth), mp_obj_new_int_from_uint(sv_calls_under_lock)};
    return mp_obj_new_tuple(8, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_state_obj, zt_state);

// stats() -> the handover counters, in the order of znh_stats_t.
static mp_obj_t zt_stats(void) {
    znh_stats_t s = znh_stats();
    mp_obj_t items[11] = {
        mp_obj_new_int_from_uint(s.steps), mp_obj_new_int_from_uint(s.opened),
        mp_obj_new_int_from_uint(s.open_refused), mp_obj_new_int_from_uint(s.open_failed),
        mp_obj_new_int_from_uint(s.installed), mp_obj_new_int_from_uint(s.install_failed),
        mp_obj_new_int_from_uint(s.install_stale), mp_obj_new_int_from_uint(s.posts),
        mp_obj_new_int_from_uint(s.post_full), mp_obj_new_int_from_uint(s.post_stale),
        mp_obj_new_int_from_uint(s.dropped),
    };
    return mp_obj_new_tuple(11, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_stats_obj, zt_stats);

static const mp_rom_map_elem_t zt_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zhtest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zt_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch), MP_ROM_PTR(&zt_launch_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_phase), MP_ROM_PTR(&zt_set_phase_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zt_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_modules), MP_ROM_PTR(&zt_modules_obj) },
    { MP_ROM_QSTR(MP_QSTR_drop_modules), MP_ROM_PTR(&zt_drop_modules_obj) },
    { MP_ROM_QSTR(MP_QSTR_new_modules), MP_ROM_PTR(&zt_new_modules_obj) },
    { MP_ROM_QSTR(MP_QSTR_facade), MP_ROM_PTR(&zt_facade_obj) },
    { MP_ROM_QSTR(MP_QSTR_service), MP_ROM_PTR(&zt_service_obj) },
    { MP_ROM_QSTR(MP_QSTR_step), MP_ROM_PTR(&zt_step_obj) },
    { MP_ROM_QSTR(MP_QSTR_fill), MP_ROM_PTR(&zt_fill_obj) },
    { MP_ROM_QSTR(MP_QSTR_limit), MP_ROM_PTR(&zt_limit_obj) },
    { MP_ROM_QSTR(MP_QSTR_ops), MP_ROM_PTR(&zt_ops_obj) },
    { MP_ROM_QSTR(MP_QSTR_release), MP_ROM_PTR(&zt_release_obj) },
    { MP_ROM_QSTR(MP_QSTR_dispatch), MP_ROM_PTR(&zt_dispatch_obj) },
    { MP_ROM_QSTR(MP_QSTR_take), MP_ROM_PTR(&zt_take_obj) },
    { MP_ROM_QSTR(MP_QSTR_call), MP_ROM_PTR(&zt_call_obj) },
    { MP_ROM_QSTR(MP_QSTR_fail_handle), MP_ROM_PTR(&zt_fail_handle_obj) },
    { MP_ROM_QSTR(MP_QSTR_force_post), MP_ROM_PTR(&zt_force_post_obj) },
    { MP_ROM_QSTR(MP_QSTR_race), MP_ROM_PTR(&zt_race_obj) },
    { MP_ROM_QSTR(MP_QSTR_drop_ops), MP_ROM_PTR(&zt_drop_ops_obj) },
    { MP_ROM_QSTR(MP_QSTR_state), MP_ROM_PTR(&zt_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zt_stats_obj) },
};
static MP_DEFINE_CONST_DICT(zt_globals, zt_globals_table);

const mp_obj_module_t zhtest_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zt_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zhtest, zhtest_module);

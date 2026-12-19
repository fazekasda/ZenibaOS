// SPDX-License-Identifier: Apache-2.0
//
// `_zntest`: plays the runtime around firmware/runtime/modznet.c on the unix
// port. It binds an instance to the thread as dispatch() does on the badge,
// keeps the operation callback roots, delivers operation events the way the
// runtime's dispatch() does (zo_next_ready, zo_deliver, then
// callback(ctx, handle) with the instance bound), and plays core 0: link
// publishes, resource tracking and readiness reports.
//
// Single threaded, so both port locks are no-ops. fail(n) makes the n-th
// handle conversion from now raise MemoryError, after the reservation.

#include <string.h>

#include "py/runtime.h"

#include "modznet.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"

static bool bound;
static uint8_t bound_slot;
static uint32_t bound_generation;
static bool installed;
static uint32_t fail_in;
static uint32_t lock_depth; // nonzero while a port lock is held
static uint32_t lock_calls_with_guest; // guest code ran under a port lock
static bool race_armed;          // publish_before_watch() pending
static zn_link_snapshot_t race_state;
static zn_status_t race_error;
static uint32_t race_lock_depth; // lock depth when the hook ran

MP_REGISTER_ROOT_POINTER(mp_obj_t zntest_roots[ZO_SLOTS * ZO_PER_SLOT]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zntest_ctx[ZO_SLOTS]);

uint32_t zo_port_lock(void) {
    lock_depth++;
    return 0;
}

void zo_port_unlock(uint32_t state) {
    (void)state;
    lock_depth--;
}

uint32_t zno_port_lock(void) {
    lock_depth++;
    return 0;
}

void zno_port_unlock(uint32_t state) {
    (void)state;
    lock_depth--;
}

mp_obj_t zntest_handle_obj(uint32_t handle) {
    if (fail_in != 0 && --fail_in == 0) {
        mp_raise_type(&mp_type_MemoryError);
    }
    return mp_obj_new_int_from_uint(handle);
}

// Called by modznet.c just before zno_watch(). Runs the armed publish there,
// as core 0 would in the race window, and records that no lock was held.
void zntest_before_watch(void) {
    if (race_armed) {
        race_armed = false;
        race_lock_depth = lock_depth;
        znb_publish(&race_state, race_error);
    }
}

void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    if (!bound) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance on this thread"));
    }
    *slot = bound_slot;
    *generation = bound_generation;
}

mp_obj_t *zi_port_roots(uint8_t slot) {
    return &MP_STATE_VM(zntest_roots)[slot * ZO_PER_SLOT];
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

// reset(): the VM end and start, as znl_reset and init() do it: zo_shutdown,
// then zo_reset, zno_reset and znb_reset, roots cleared.
static mp_obj_t zt_reset(void) {
    if (!installed) {
        zno_install();
        installed = true;
    }
    (void)zo_shutdown();
    zo_reset();
    zno_reset();
    znb_reset();
    for (uint8_t s = 0; s < ZO_SLOTS; ++s) {
        clear_roots(s);
        MP_STATE_VM(zntest_ctx)[s] = MP_OBJ_NULL;
    }
    bound = false;
    fail_in = 0;
    lock_calls_with_guest = 0;
    race_armed = false;
    race_lock_depth = 0;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_reset_obj, zt_reset);

// launch(slot, generation): the instance's ctx, as the runtime's Launch.
static mp_obj_t zt_launch(mp_obj_t slot_in, mp_obj_t gen_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(slot), mp_obj_new_int_from_uint(u32(gen_in))};
    MP_STATE_VM(zntest_ctx)[slot] = mp_obj_new_tuple(2, items);
    return MP_STATE_VM(zntest_ctx)[slot];
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_launch_obj, zt_launch);

// call(slot, generation, fn): runs fn(ctx) with the instance bound, as the
// runtime runs start().
static mp_obj_t zt_call(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t fn) {
    uint8_t slot = slot_arg(slot_in);
    bound = true;
    bound_slot = slot;
    bound_generation = u32(gen_in);
    mp_obj_t r = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        r = mp_call_function_1(fn, MP_STATE_VM(zntest_ctx)[slot]);
        nlr_pop();
    } else {
        bound = false;
        nlr_jump(nlr.ret_val);
    }
    bound = false;
    return r;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zt_call_obj, zt_call);

// dispatch(slot) -> number of callbacks run. Posts and delivers every ready
// operation of the slot as the runtime does.
static mp_obj_t zt_dispatch(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_int_t ran = 0;
    uint32_t generation, handle;
    while (zo_next_ready(slot, 0, &generation, &handle)) {
        uint8_t kind;
        if (zo_deliver(handle, slot, generation, 0, &kind) != ZO_OK) {
            continue;
        }
        mp_obj_t *root = &zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)];
        mp_obj_t callback = *root;
        if (callback == MP_OBJ_NULL) {
            continue;
        }
        if (lock_depth != 0) {
            lock_calls_with_guest++;
        }
        bound = true;
        bound_slot = slot;
        bound_generation = generation;
        mp_obj_t args[2] = {MP_STATE_VM(zntest_ctx)[slot], mp_obj_new_int_from_uint(handle)};
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {
            mp_call_function_n_kw(callback, 2, 0, args);
            nlr_pop();
        } else {
            bound = false;
            nlr_jump(nlr.ret_val);
        }
        bound = false;
        ran++;
    }
    return MP_OBJ_NEW_SMALL_INT(ran);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_dispatch_obj, zt_dispatch);

// stop(slot): a Stop's teardown, zo_stop_slot and the roots cleared.
static mp_obj_t zt_stop(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t n = zo_stop_slot(slot);
    clear_roots(slot);
    MP_STATE_VM(zntest_ctx)[slot] = MP_OBJ_NULL;
    return mp_obj_new_int_from_uint(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_stop_obj, zt_stop);

// cancel(slot, generation, handle) -> bool, as _zeniba.cancel().
static mp_obj_t zt_cancel(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t h) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t handle = u32(h);
    if (zo_close(handle, slot, u32(gen_in)) != ZO_OK) {
        return mp_const_false;
    }
    zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zt_cancel_obj, zt_cancel);

// publish(mode, phase, cause, interface_epoch, sequence, error): core 0.
static mp_obj_t zt_publish(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    zn_link_snapshot_t s;
    memset(&s, 0, sizeof(s));
    s.mode = (zn_link_mode_t)mp_obj_get_int(args[0]);
    s.phase = (zn_link_phase_t)mp_obj_get_int(args[1]);
    s.cause = (zn_link_cause_t)mp_obj_get_int(args[2]);
    s.interface_epoch = u32(args[3]);
    s.sequence = u32(args[4]);
    znb_publish(&s, (zn_status_t)mp_obj_get_int(args[5]));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_publish_obj, 6, 6, zt_publish);

static zn_identity_t identity(const mp_obj_t *args) {
    zn_identity_t id;
    memset(&id, 0, sizeof(id));
    id.vm_epoch = 1;
    id.slot = slot_arg(args[0]);
    id.generation = u32(args[1]);
    id.index = (uint16_t)mp_obj_get_int(args[2]);
    id.sequence = u32(args[3]);
    return id;
}

// track(slot, generation, index, sequence) -> status
static mp_obj_t zt_track(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    zn_identity_t id = identity(args);
    return MP_OBJ_NEW_SMALL_INT(zno_track(&id));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_track_obj, 4, 4, zt_track);

// untrack(slot, generation, index, sequence) -> status
static mp_obj_t zt_untrack(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    zn_identity_t id = identity(args);
    return MP_OBJ_NEW_SMALL_INT(zno_untrack(&id));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_untrack_obj, 4, 4, zt_untrack);

// ready(slot, generation, index, sequence, bits) -> status
static mp_obj_t zt_ready(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    zn_identity_t id = identity(args);
    return MP_OBJ_NEW_SMALL_INT(zno_ready(&id, u32(args[4])));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_ready_obj, 5, 5, zt_ready);

// publish_before_watch(mode, phase, cause, interface_epoch, sequence, error):
// the next watch() publishes this just before zno_watch(). Returns None.
static mp_obj_t zt_race(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    memset(&race_state, 0, sizeof(race_state));
    race_state.mode = (zn_link_mode_t)mp_obj_get_int(args[0]);
    race_state.phase = (zn_link_phase_t)mp_obj_get_int(args[1]);
    race_state.cause = (zn_link_cause_t)mp_obj_get_int(args[2]);
    race_state.interface_epoch = u32(args[3]);
    race_state.sequence = u32(args[4]);
    race_error = (zn_status_t)mp_obj_get_int(args[5]);
    race_armed = true;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_race_obj, 6, 6, zt_race);

// race() -> (still armed, lock depth when the hook ran)
static mp_obj_t zt_race_state(void) {
    mp_obj_t items[2] = {mp_obj_new_bool(race_armed), mp_obj_new_int_from_uint(race_lock_depth)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_race_state_obj, zt_race_state);

static mp_obj_t zt_fail(mp_obj_t n) {
    fail_in = u32(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_fail_obj, zt_fail);

// state(slot) -> (operations, roots, watching handle or None)
static mp_obj_t zt_state(mp_obj_t slot_in, mp_obj_t gen_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_int_t roots = 0;
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        roots += zi_port_roots(slot)[i] != MP_OBJ_NULL;
    }
    uint32_t h;
    mp_obj_t w = zno_watching(slot, u32(gen_in), &h) ? mp_obj_new_int_from_uint(h) : mp_const_none;
    mp_obj_t items[3] = {mp_obj_new_int_from_uint(zo_count(slot)), MP_OBJ_NEW_SMALL_INT(roots), w};
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_state_obj, zt_state);

// last() -> (interface_epoch, sequence), or None while nothing is published.
static mp_obj_t zt_last(void) {
    zn_link_snapshot_t s;
    if (!znb_last(&s)) {
        return mp_const_none;
    }
    mp_obj_t items[2] = {mp_obj_new_int_from_uint(s.interface_epoch), mp_obj_new_int_from_uint(s.sequence)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_last_obj, zt_last);

// stats() -> (publishes, signals, snapshots, restored, guest under lock,
// lock depth)
static mp_obj_t zt_stats(void) {
    znb_stats_t s = znb_stats();
    mp_obj_t items[6] = {
        mp_obj_new_int_from_uint(s.publishes), mp_obj_new_int_from_uint(s.signals),
        mp_obj_new_int_from_uint(s.snapshots), mp_obj_new_int_from_uint(s.restored),
        mp_obj_new_int_from_uint(lock_calls_with_guest), mp_obj_new_int_from_uint(lock_depth),
    };
    return mp_obj_new_tuple(6, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_stats_obj, zt_stats);

static const mp_rom_map_elem_t zt_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zntest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zt_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch), MP_ROM_PTR(&zt_launch_obj) },
    { MP_ROM_QSTR(MP_QSTR_call), MP_ROM_PTR(&zt_call_obj) },
    { MP_ROM_QSTR(MP_QSTR_dispatch), MP_ROM_PTR(&zt_dispatch_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zt_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_cancel), MP_ROM_PTR(&zt_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_publish), MP_ROM_PTR(&zt_publish_obj) },
    { MP_ROM_QSTR(MP_QSTR_track), MP_ROM_PTR(&zt_track_obj) },
    { MP_ROM_QSTR(MP_QSTR_untrack), MP_ROM_PTR(&zt_untrack_obj) },
    { MP_ROM_QSTR(MP_QSTR_ready), MP_ROM_PTR(&zt_ready_obj) },
    { MP_ROM_QSTR(MP_QSTR_fail), MP_ROM_PTR(&zt_fail_obj) },
    { MP_ROM_QSTR(MP_QSTR_publish_before_watch), MP_ROM_PTR(&zt_race_obj) },
    { MP_ROM_QSTR(MP_QSTR_race), MP_ROM_PTR(&zt_race_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_state), MP_ROM_PTR(&zt_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zt_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_last), MP_ROM_PTR(&zt_last_obj) },
};
static MP_DEFINE_CONST_DICT(zt_globals, zt_globals_table);

const mp_obj_module_t zt_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zt_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zntest, zt_module);

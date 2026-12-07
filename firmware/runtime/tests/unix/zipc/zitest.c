// SPDX-License-Identifier: Apache-2.0
//
// `_zitest`: runs the badge's `zeniba_ipc` module on the unix port. The test
// binds an instance to the thread the way a dispatcher does for a callback,
// and run() plays core 0's posting and the slot's dispatcher: each ready
// operation is delivered as zeniba_runtime.c's dispatch() delivers it, IPC
// kinds through zi_deliver(). stop() is a Stop's teardown.

#include "py/runtime.h"

#include "zeniba_ipc.h"
#include "zeniba_ipc_py.h"
#include "zeniba_ops.h"

MP_REGISTER_ROOT_POINTER(mp_obj_t zitest_roots[ZO_SLOTS * ZO_PER_SLOT]);

static uint8_t bound_slot;
static uint32_t bound_generation;
static uint32_t occupants[ZO_SLOTS];
static uint32_t clock_us;

// zo_port_lock() comes from zops/zotest.c. The table lock is the same no-op.
uint32_t zi_port_lock(void) {
    return 0;
}

void zi_port_unlock(uint32_t state) {
    (void)state;
}

bool zi_port_signal(uint32_t handle) {
    return zo_signal(handle) == ZO_OK;
}

bool zi_port_live(uint32_t handle, uint8_t slot, uint32_t generation) {
    return zo_live(handle, slot, generation);
}

bool zi_port_instance(uint8_t slot, uint32_t generation) {
    return slot < ZO_SLOTS && occupants[slot] == generation;
}

void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    if (bound_generation == 0) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance on this thread"));
    }
    *slot = bound_slot;
    *generation = bound_generation;
}

mp_obj_t *zi_port_roots(uint8_t slot) {
    return &MP_STATE_VM(zitest_roots)[slot * ZO_PER_SLOT];
}

uint32_t zi_port_now_us(void) {
    return clock_us;
}

static uint8_t slot_arg(mp_obj_t slot) {
    mp_int_t s = mp_obj_get_int(slot);
    if (s < 0 || s >= ZO_SLOTS) {
        mp_raise_ValueError(MP_ERROR_TEXT("slot"));
    }
    return (uint8_t)s;
}

static void clear_roots(uint8_t slot) {
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        zi_port_roots(slot)[i] = MP_OBJ_NULL;
    }
}

// reset(): empty operation and IPC tables, no roots, nothing bound.
static mp_obj_t zit_reset(void) {
    zo_reset();
    zi_reset();
    for (uint8_t s = 0; s < ZO_SLOTS; ++s) {
        clear_roots(s);
        occupants[s] = 0;
    }
    bound_generation = 0;
    clock_us = 0;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zit_reset_obj, zit_reset);

// launch(slot, generation): the instance now occupies the slot.
static mp_obj_t zit_launch(mp_obj_t slot_in, mp_obj_t gen_in) {
    occupants[slot_arg(slot_in)] = (uint32_t)mp_obj_get_int(gen_in);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zit_launch_obj, zit_launch);

// call(slot, f, *args): calls f(*args) with the slot's instance bound, as
// inside one of its callbacks.
static mp_obj_t zit_call(size_t n_args, const mp_obj_t *args) {
    uint8_t slot = slot_arg(args[0]);
    if (occupants[slot] == 0) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("slot empty"));
    }
    bound_slot = slot;
    bound_generation = occupants[slot];
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t r = mp_call_function_n_kw(args[1], n_args - 2, 0, args + 2);
        nlr_pop();
        bound_generation = 0;
        return r;
    }
    bound_generation = 0;
    nlr_jump(nlr.ret_val);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zit_call_obj, 2, 8, zit_call);

// run(slot) -> callbacks run. Delivers every ready operation of the slot's
// instance, as core 0 posts them and the dispatcher runs them. ctx is
// (slot, generation).
static mp_obj_t zit_run(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t occupant = occupants[slot];
    mp_int_t ran = 0;
    uint32_t generation, handle;
    while (occupant != 0 && zo_next_ready(slot, clock_us, &generation, &handle)) {
        uint8_t kind;
        if (generation != occupant || zo_deliver(handle, slot, generation, clock_us, &kind) != ZO_OK) {
            continue;
        }
        mp_obj_t *root = &zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)];
        mp_obj_t callback = *root;
        if (!zo_live(handle, slot, generation)) {
            *root = MP_OBJ_NULL;
        }
        if (callback == MP_OBJ_NULL) {
            continue;
        }
        mp_obj_t ctx_items[2] = {MP_OBJ_NEW_SMALL_INT(slot), mp_obj_new_int_from_uint(generation)};
        mp_obj_t ctx = mp_obj_new_tuple(2, ctx_items);
        bound_slot = slot;
        bound_generation = generation;
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {
            if (kind == ZO_KIND_IPC_REQUEST || kind == ZO_KIND_IPC_SERVICE) {
                zi_deliver(kind, slot, generation, handle, callback, ctx);
            } else {
                mp_obj_t args[2] = {ctx, mp_obj_new_int_from_uint(handle)};
                mp_call_function_n_kw(callback, 2, 0, args);
            }
            nlr_pop();
        } else {
            bound_generation = 0;
            nlr_jump(nlr.ret_val);
        }
        bound_generation = 0;
        ran++;
    }
    return MP_OBJ_NEW_SMALL_INT(ran);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zit_run_obj, zit_run);

// poll(): core 0's deadline pass.
static mp_obj_t zit_poll(void) {
    zi_poll(clock_us);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zit_poll_obj, zit_poll);

static mp_obj_t zit_advance(mp_obj_t ms) {
    clock_us += (uint32_t)mp_obj_get_int(ms) * 1000u;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zit_advance_obj, zit_advance);

// stop(slot): a Stop's teardown, in the runtime's order.
static mp_obj_t zit_stop(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    zi_stop_slot(slot);
    zo_stop_slot(slot);
    clear_roots(slot);
    occupants[slot] = 0;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zit_stop_obj, zit_stop);

// held(slot) -> (operations, roots, IPC records as client).
static mp_obj_t zit_held(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_int_t roots = 0;
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        roots += zi_port_roots(slot)[i] != MP_OBJ_NULL;
    }
    mp_obj_t items[3] = {
        MP_OBJ_NEW_SMALL_INT(zo_count(slot)), MP_OBJ_NEW_SMALL_INT(roots), MP_OBJ_NEW_SMALL_INT(zi_count(slot)),
    };
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zit_held_obj, zit_held);

// stats() -> dict of the IPC counters.
static mp_obj_t zit_stats(void) {
    zi_stats_t s = zi_stats();
    mp_obj_t d = mp_obj_new_dict(0);
#define PUT(field) mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_##field), mp_obj_new_int_from_uint(s.field))
    PUT(registered);
    PUT(unregistered);
    PUT(requests);
    PUT(taken);
    PUT(replies);
    PUT(results);
    PUT(timeouts);
    PUT(peer_gone);
    PUT(missing);
    PUT(busy);
    PUT(limit);
    PUT(stale_replies);
    PUT(abandoned);
    PUT(queue_max);
    PUT(records_max);
    PUT(bytes_max);
#undef PUT
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_table_bytes), mp_obj_new_int_from_uint(zi_table_bytes()));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zit_stats_obj, zit_stats);

// encode(value) -> bytes, decode(bytes) -> value: the codec alone.
static mp_obj_t zit_encode(mp_obj_t value) {
    uint8_t buf[ZI_MSG_MAX];
    uint32_t len = zi_encode(value, buf);
    return mp_obj_new_bytes(buf, len);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zit_encode_obj, zit_encode);

static mp_obj_t zit_decode(mp_obj_t data) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    return zi_decode(b.buf, (uint32_t)b.len);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zit_decode_obj, zit_decode);

static const mp_rom_map_elem_t zit_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zitest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zit_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch), MP_ROM_PTR(&zit_launch_obj) },
    { MP_ROM_QSTR(MP_QSTR_call), MP_ROM_PTR(&zit_call_obj) },
    { MP_ROM_QSTR(MP_QSTR_run), MP_ROM_PTR(&zit_run_obj) },
    { MP_ROM_QSTR(MP_QSTR_poll), MP_ROM_PTR(&zit_poll_obj) },
    { MP_ROM_QSTR(MP_QSTR_advance), MP_ROM_PTR(&zit_advance_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zit_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_held), MP_ROM_PTR(&zit_held_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zit_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_encode), MP_ROM_PTR(&zit_encode_obj) },
    { MP_ROM_QSTR(MP_QSTR_decode), MP_ROM_PTR(&zit_decode_obj) },
};
static MP_DEFINE_CONST_DICT(zit_globals, zit_globals_table);

const mp_obj_module_t zit_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zit_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zitest, zit_module);

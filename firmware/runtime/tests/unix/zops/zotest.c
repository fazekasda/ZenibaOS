// SPDX-License-Identifier: Apache-2.0
//
// `_zotest`: drives zeniba_ops.c and the guest open sequence of
// zeniba_op_open.h on the unix port, the same code the badge's after() and
// listen() run.
//
// The unix port has 63-bit small ints, so converting any handle is free
// here. On the badge a handle above 0x3fffffff becomes an mpz: an object
// and its digits, two GC allocations that raise MemoryError when the heap
// is full. handle_obj() makes those two allocations for exactly those
// handles, so heap exhaustion raises from the same point it would on the
// badge. fail(n) also raises MemoryError from the n-th conversion from now.

#include "py/gc.h"
#include "py/runtime.h"

#include "zeniba_ops.h"

// The badge's largest small int: 31-bit signed, MICROPY_OBJ_REPR_A.
#define BADGE_SMALL_INT_MAX 0x3fffffffu

static uint32_t conversions; // conversions started
static uint32_t converted;   // conversions that returned
static uint32_t injected;    // conversions failed by fail()
static uint32_t large;       // conversions that allocated as on the badge
static uint32_t fail_in;     // fail the fail_in-th conversion from now
static uint32_t last_handle; // handle of the most recent conversion
static uint32_t clock_us;

uint32_t zo_port_lock(void) {
    return 0;
}

void zo_port_unlock(uint32_t state) {
    (void)state;
}

static mp_obj_t handle_obj(uint32_t handle) {
    conversions++;
    last_handle = handle;
    if (fail_in != 0 && --fail_in == 0) {
        injected++;
        mp_raise_type(&mp_type_MemoryError);
    }
    if (handle > BADGE_SMALL_INT_MAX) {
        large++;
        // mp_obj_int_t with its mpz_t, then two 16-bit digits.
        (void)m_malloc(16);
        (void)m_malloc(4);
    }
    mp_obj_t obj = mp_obj_new_int_from_uint(handle);
    converted++;
    return obj;
}

static uint32_t now_us(void) {
    return clock_us;
}

#define ZR_HANDLE_OBJ(handle) handle_obj(handle)
#include "zeniba_op_open.h"

MP_REGISTER_ROOT_POINTER(mp_obj_t zotest_roots[ZO_SLOTS * ZO_PER_SLOT]);

static uint8_t slot_arg(mp_obj_t slot) {
    mp_int_t s = mp_obj_get_int(slot);
    if (s < 0 || s >= ZO_SLOTS) {
        mp_raise_ValueError(MP_ERROR_TEXT("slot"));
    }
    return (uint8_t)s;
}

static mp_obj_t *slot_roots(uint8_t slot) {
    return &MP_STATE_VM(zotest_roots)[slot * ZO_PER_SLOT];
}

static void clear_roots(uint8_t slot) {
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        slot_roots(slot)[i] = MP_OBJ_NULL;
    }
}

static uint32_t handle_arg(mp_obj_t h) {
    return (uint32_t)mp_obj_get_int_truncated(h);
}

// reset(): an open, empty table, no roots, counters at zero.
static mp_obj_t zot_reset(void) {
    zo_reset();
    for (uint8_t s = 0; s < ZO_SLOTS; ++s) {
        clear_roots(s);
    }
    conversions = converted = injected = large = fail_in = last_handle = 0;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zot_reset_obj, zot_reset);

// listen(slot, generation, callback) -> handle, as _zeniba.listen().
static mp_obj_t zot_listen(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t callback) {
    uint8_t slot = slot_arg(slot_in);
    return zr_open_operation(slot, (uint32_t)mp_obj_get_int(gen_in), ZO_KIND_NATIVE, callback, slot_roots(slot),
        now_us, 0, 0);
}
static MP_DEFINE_CONST_FUN_OBJ_3(zot_listen_obj, zot_listen);

// after(slot, generation, ms, callback) -> handle, as _zeniba.after().
static mp_obj_t zot_after(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    uint8_t slot = slot_arg(args[0]);
    uint32_t delay = (uint32_t)mp_obj_get_int(args[2]) * 1000u;
    return zr_open_operation(slot, (uint32_t)mp_obj_get_int(args[1]), ZO_KIND_TIMER, args[3], slot_roots(slot),
        now_us, delay, 0);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zot_after_obj, 4, 4, zot_after);

// cancel(handle, slot, generation) -> bool, as _zeniba.cancel().
static mp_obj_t zot_cancel(mp_obj_t h, mp_obj_t slot_in, mp_obj_t gen_in) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t handle = handle_arg(h);
    if (zo_close(handle, slot, (uint32_t)mp_obj_get_int(gen_in)) != ZO_OK) {
        return mp_const_false;
    }
    slot_roots(slot)[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zot_cancel_obj, zot_cancel);

// stop(slot) -> how many were live, as a Stop's teardown.
static mp_obj_t zot_stop(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t n = zo_cancel_slot(slot, NULL, NULL);
    clear_roots(slot);
    return mp_obj_new_int_from_uint(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zot_stop_obj, zot_stop);

// advance(slot, generation, rounds) -> the last handle. Opens and closes
// every entry of the slot `rounds` times, in C, so each entry's sequence
// number moves on by `rounds`.
static mp_obj_t zot_advance(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t rounds_in) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t gen = (uint32_t)mp_obj_get_int(gen_in);
    mp_int_t rounds = mp_obj_get_int(rounds_in);
    uint32_t handles[ZO_PER_SLOT], last = 0;
    for (mp_int_t r = 0; r < rounds; ++r) {
        for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
            if (zo_open(slot, gen, ZO_KIND_NATIVE, &handles[i]) != ZO_OK) {
                mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("advance: slot not empty"));
            }
        }
        for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
            zo_close(handles[i], slot, gen);
            last = handles[i];
        }
    }
    return mp_obj_new_int_from_uint(last);
}
static MP_DEFINE_CONST_FUN_OBJ_3(zot_advance_obj, zot_advance);

static mp_obj_t zot_fail(mp_obj_t n) {
    fail_in = (uint32_t)mp_obj_get_int(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zot_fail_obj, zot_fail);

static mp_obj_t zot_signal(mp_obj_t h) {
    return mp_obj_new_bool(zo_signal(handle_arg(h)) == ZO_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zot_signal_obj, zot_signal);

static mp_obj_t zot_live(mp_obj_t h, mp_obj_t slot_in, mp_obj_t gen_in) {
    return mp_obj_new_bool(zo_live(handle_arg(h), slot_arg(slot_in), (uint32_t)mp_obj_get_int(gen_in)));
}
static MP_DEFINE_CONST_FUN_OBJ_3(zot_live_obj, zot_live);

static mp_obj_t zot_count(mp_obj_t slot_in) {
    return mp_obj_new_int_from_uint(zo_count(slot_arg(slot_in)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zot_count_obj, zot_count);

// roots(slot) -> how many operation callbacks the slot roots.
static mp_obj_t zot_roots(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_int_t n = 0;
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        n += slot_roots(slot)[i] != MP_OBJ_NULL;
    }
    return MP_OBJ_NEW_SMALL_INT(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zot_roots_obj, zot_roots);

// ready(slot) -> handle of a due operation, or None. Advances the clock by
// `ms` first.
static mp_obj_t zot_ready(mp_obj_t slot_in, mp_obj_t ms) {
    clock_us += (uint32_t)mp_obj_get_int(ms) * 1000u;
    uint32_t gen, handle;
    if (!zo_next_ready(slot_arg(slot_in), clock_us, &gen, &handle)) {
        return mp_const_none;
    }
    return mp_obj_new_int_from_uint(handle);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zot_ready_obj, zot_ready);

// counters() -> (conversions, converted, injected, large, last handle,
// opened, closed).
static mp_obj_t zot_counters(void) {
    zo_stats_t s = zo_stats();
    mp_obj_t items[7] = {
        mp_obj_new_int_from_uint(conversions), mp_obj_new_int_from_uint(converted),
        mp_obj_new_int_from_uint(injected), mp_obj_new_int_from_uint(large),
        mp_obj_new_int_from_uint(last_handle), mp_obj_new_int_from_uint(s.opened),
        mp_obj_new_int_from_uint(s.closed),
    };
    return mp_obj_new_tuple(7, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zot_counters_obj, zot_counters);

static const mp_rom_map_elem_t zot_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zotest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zot_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_listen), MP_ROM_PTR(&zot_listen_obj) },
    { MP_ROM_QSTR(MP_QSTR_after), MP_ROM_PTR(&zot_after_obj) },
    { MP_ROM_QSTR(MP_QSTR_cancel), MP_ROM_PTR(&zot_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zot_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_advance), MP_ROM_PTR(&zot_advance_obj) },
    { MP_ROM_QSTR(MP_QSTR_fail), MP_ROM_PTR(&zot_fail_obj) },
    { MP_ROM_QSTR(MP_QSTR_signal), MP_ROM_PTR(&zot_signal_obj) },
    { MP_ROM_QSTR(MP_QSTR_live), MP_ROM_PTR(&zot_live_obj) },
    { MP_ROM_QSTR(MP_QSTR_count), MP_ROM_PTR(&zot_count_obj) },
    { MP_ROM_QSTR(MP_QSTR_roots), MP_ROM_PTR(&zot_roots_obj) },
    { MP_ROM_QSTR(MP_QSTR_ready), MP_ROM_PTR(&zot_ready_obj) },
    { MP_ROM_QSTR(MP_QSTR_counters), MP_ROM_PTR(&zot_counters_obj) },
};
static MP_DEFINE_CONST_DICT(zot_globals, zot_globals_table);

const mp_obj_module_t zot_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zot_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zotest, zot_module);

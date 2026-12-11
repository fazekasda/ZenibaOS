// SPDX-License-Identifier: Apache-2.0
//
// `_zltest`: drives zeniba_loader.c on the unix port. It stands in for the
// badge's dispatchers: bind() plays "a callback of this slot is running on
// this thread", and the loader port functions report that binding and check
// that the files lock is never held while Python runs.

#include "py/runtime.h"

#include "zeniba_loader.h"

static int bound = -1;
static int files_locked;
static int lock_errors;

int zl_port_current_slot(void) {
    return bound;
}

void zl_port_files_lock(void) {
    if (files_locked != 0) {
        lock_errors++;
    }
    files_locked++;
}

void zl_port_files_unlock(void) {
    if (files_locked != 1) {
        lock_errors++;
    }
    files_locked--;
}

static uint8_t slot_arg(mp_obj_t slot) {
    mp_int_t s = mp_obj_get_int(slot);
    if (s < 0 || s >= ZL_SLOTS) {
        mp_raise_ValueError(MP_ERROR_TEXT("slot"));
    }
    return (uint8_t)s;
}

static uint8_t bound_slot(void) {
    if (bound < 0) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("not bound"));
    }
    return (uint8_t)bound;
}

// bind(slot) or bind(None).
static mp_obj_t zlt_bind(mp_obj_t slot) {
    bound = slot == mp_const_none ? -1 : slot_arg(slot);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zlt_bind_obj, zlt_bind);

static mp_obj_t zlt_reset(void) {
    zl_reset();
    bound = -1;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zlt_reset_obj, zlt_reset);

static mp_obj_t zlt_new(mp_obj_t slot, mp_obj_t root) {
    zl_context_new(slot_arg(slot), root);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zlt_new_obj, zlt_new);

// entry(slot, name): loads the entry module with the thread bound to slot,
// as a Launch does, and restores the previous binding.
static mp_obj_t zlt_entry(mp_obj_t slot_in, mp_obj_t name) {
    uint8_t slot = slot_arg(slot_in);
    int saved = bound;
    bound = slot;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t m = zl_load_entry(slot, name);
        nlr_pop();
        bound = saved;
        return m;
    }
    bound = saved;
    nlr_jump(nlr.ret_val);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zlt_entry_obj, zlt_entry);

// event(app, ctx, kind, arg): delivers one event, as a dispatcher does.
static mp_obj_t zlt_event(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    return zl_call_event(args[0], args[1], (uint32_t)mp_obj_get_int_truncated(args[2]),
        (uint32_t)mp_obj_get_int_truncated(args[3]));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zlt_event_obj, 4, 4, zlt_event);

static mp_obj_t zlt_teardown(mp_obj_t slot) {
    zl_teardown(slot_arg(slot));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zlt_teardown_obj, zlt_teardown);

static mp_obj_t zlt_modules(mp_obj_t slot) {
    return zl_modules(slot_arg(slot));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zlt_modules_obj, zlt_modules);

static mp_obj_t zlt_root(mp_obj_t slot) {
    return zl_root(slot_arg(slot));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zlt_root_obj, zlt_root);

// The guest-facing calls, for the bound slot.
static mp_obj_t zlt_read(mp_obj_t name) {
    return zl_read(bound_slot(), name);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zlt_read_obj, zlt_read);

static mp_obj_t zlt_path(mp_obj_t name) {
    return zl_resolve(bound_slot(), name);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zlt_path_obj, zlt_path);

static mp_obj_t zlt_files_locked(void) {
    return mp_obj_new_bool(files_locked != 0);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zlt_files_locked_obj, zlt_files_locked);

static mp_obj_t zlt_lock_errors(void) {
    return MP_OBJ_NEW_SMALL_INT(lock_errors);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zlt_lock_errors_obj, zlt_lock_errors);

static mp_obj_t zlt_stats(mp_obj_t slot) {
    zl_stats_t s = zl_stats(slot_arg(slot));
    mp_obj_t d = mp_obj_new_dict(0);
    #define PUT(f) mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_##f), mp_obj_new_int_from_uint(s.f))
    PUT(contexts);
    PUT(teardowns);
    PUT(loaded);
    PUT(cache_hits);
    PUT(builtins);
    PUT(rollbacks);
    PUT(not_found);
    PUT(files_read);
    PUT(paths_rejected);
    #undef PUT
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zlt_stats_obj, zlt_stats);

static const mp_rom_map_elem_t zlt_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zltest) },
    { MP_ROM_QSTR(MP_QSTR_bind), MP_ROM_PTR(&zlt_bind_obj) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zlt_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_new), MP_ROM_PTR(&zlt_new_obj) },
    { MP_ROM_QSTR(MP_QSTR_entry), MP_ROM_PTR(&zlt_entry_obj) },
    { MP_ROM_QSTR(MP_QSTR_event), MP_ROM_PTR(&zlt_event_obj) },
    { MP_ROM_QSTR(MP_QSTR_teardown), MP_ROM_PTR(&zlt_teardown_obj) },
    { MP_ROM_QSTR(MP_QSTR_modules), MP_ROM_PTR(&zlt_modules_obj) },
    { MP_ROM_QSTR(MP_QSTR_root), MP_ROM_PTR(&zlt_root_obj) },
    { MP_ROM_QSTR(MP_QSTR_read), MP_ROM_PTR(&zlt_read_obj) },
    { MP_ROM_QSTR(MP_QSTR_path), MP_ROM_PTR(&zlt_path_obj) },
    { MP_ROM_QSTR(MP_QSTR_files_locked), MP_ROM_PTR(&zlt_files_locked_obj) },
    { MP_ROM_QSTR(MP_QSTR_lock_errors), MP_ROM_PTR(&zlt_lock_errors_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zlt_stats_obj) },
};
static MP_DEFINE_CONST_DICT(zlt_globals, zlt_globals_table);

const mp_obj_module_t zlt_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zlt_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zltest, zlt_module);

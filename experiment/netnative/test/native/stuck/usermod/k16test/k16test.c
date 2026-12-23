// SPDX-License-Identifier: Apache-2.0
//
// K16 unix port binding: what pyexec does with nlr_set_abort() on the badge,
// and the two requests of the hold.
#include "py/runtime.h"

// guarded(fn) -> True if a VM abort ended fn.
static mp_obj_t k16_guarded(mp_obj_t fn) {
    nlr_buf_t nlr;
    nlr.ret_val = NULL;
    bool aborted = false;
    if (nlr_push(&nlr) == 0) {
        nlr_set_abort(&nlr);
        mp_call_function_0(fn);
        nlr_pop();
    } else if (nlr.ret_val == NULL) {
        aborted = true;
    } else {
        nlr_set_abort(NULL);
        nlr_jump(nlr.ret_val);
    }
    nlr_set_abort(NULL);
    return mp_obj_new_bool(aborted);
}
static MP_DEFINE_CONST_FUN_OBJ_1(k16_guarded_obj, k16_guarded);

static mp_obj_t k16_abort(void) {
    mp_sched_vm_abort();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(k16_abort_obj, k16_abort);

static mp_obj_t k16_interrupt(void) {
    mp_sched_keyboard_interrupt();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(k16_interrupt_obj, k16_interrupt);

// As zeniba_files_guard.c holds the files lock on core 0.
static mp_obj_t k16_lock(void) {
    mp_sched_lock();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(k16_lock_obj, k16_lock);

static mp_obj_t k16_unlock(void) {
    mp_sched_unlock();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(k16_unlock_obj, k16_unlock);

// The hooks of the scheduled span, as zeniba_stuck_rp2.c defines them.
static int sched_depth, sched_spans;
void zeniba_sched_begin(void);
void zeniba_sched_end(void);
void zeniba_sched_begin(void) {
    sched_depth++;
    sched_spans++;
}
void zeniba_sched_end(void) {
    sched_depth--;
}

// spans() -> (scheduled callbacks entered, those still inside).
static mp_obj_t k16_spans(void) {
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(sched_spans), MP_OBJ_NEW_SMALL_INT(sched_depth)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(k16_spans_obj, k16_spans);

static const mp_rom_map_elem_t k16_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__k16test) },
    { MP_ROM_QSTR(MP_QSTR_guarded), MP_ROM_PTR(&k16_guarded_obj) },
    { MP_ROM_QSTR(MP_QSTR_abort), MP_ROM_PTR(&k16_abort_obj) },
    { MP_ROM_QSTR(MP_QSTR_interrupt), MP_ROM_PTR(&k16_interrupt_obj) },
    { MP_ROM_QSTR(MP_QSTR_lock), MP_ROM_PTR(&k16_lock_obj) },
    { MP_ROM_QSTR(MP_QSTR_unlock), MP_ROM_PTR(&k16_unlock_obj) },
    { MP_ROM_QSTR(MP_QSTR_spans), MP_ROM_PTR(&k16_spans_obj) },
};
static MP_DEFINE_CONST_DICT(k16_globals, k16_globals_table);

const mp_obj_module_t k16test_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&k16_globals,
};
MP_REGISTER_MODULE(MP_QSTR__k16test, k16test_module);

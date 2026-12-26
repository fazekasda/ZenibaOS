// SPDX-License-Identifier: Apache-2.0
//
// The guard of the images, in this file so that the test can see its lock.
#include "zeniba_fs_guard.c"
#include "py/mperrno.h"

unsigned get_core_num(void) {
    return mp_thread_is_main_thread() ? 0 : 1;
}

static __thread uint32_t irqs_off;

uint32_t save_and_disable_interrupts(void) {
    return irqs_off;
}

void restore_interrupts(uint32_t state) {
    (void)state;
}

// irq(off)
static mp_obj_t fsg_irq(mp_obj_t off) {
    irqs_off = mp_obj_is_true(off);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(fsg_irq_obj, fsg_irq);

// The span of K16, which times a wait of core 0 for the lock.
static volatile int span;

void zsr_enter(void) {
    span++;
}

bool zsr_leave(void) {
    span--;
    return false;
}

static mp_obj_t fsg_span(void) {
    return MP_OBJ_NEW_SMALL_INT(span);
}
static MP_DEFINE_CONST_FUN_OBJ_0(fsg_span_obj, fsg_span);

static mp_obj_t fsg_core(void) {
    return MP_OBJ_NEW_SMALL_INT(get_core_num());
}
static MP_DEFINE_CONST_FUN_OBJ_0(fsg_core_obj, fsg_core);

static void *try_lock(void *got) {
    *(bool *)got = pthread_mutex_trylock(&fs_mutex) == 0;
    if (*(bool *)got) {
        pthread_mutex_unlock(&fs_mutex);
    }
    return NULL;
}

// free() -> could another thread take the lock now?
static mp_obj_t fsg_free(void) {
    bool got = false;
    pthread_t id;
    if (pthread_create(&id, NULL, try_lock, &got) != 0) {
        mp_raise_OSError(MP_EIO);
    }
    pthread_join(id, NULL);
    return mp_obj_new_bool(got);
}
static MP_DEFINE_CONST_FUN_OBJ_0(fsg_free_obj, fsg_free);

// sched() -> how often the scheduler is locked.
static mp_obj_t fsg_sched(void) {
    int state = MP_STATE_VM(sched_state);
    return MP_OBJ_NEW_SMALL_INT(state < 0 ? -state : 0);
}
static MP_DEFINE_CONST_FUN_OBJ_0(fsg_sched_obj, fsg_sched);

static const mp_rom_map_elem_t fsg_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__fsgtest) },
    { MP_ROM_QSTR(MP_QSTR_core), MP_ROM_PTR(&fsg_core_obj) },
    { MP_ROM_QSTR(MP_QSTR_irq), MP_ROM_PTR(&fsg_irq_obj) },
    { MP_ROM_QSTR(MP_QSTR_free), MP_ROM_PTR(&fsg_free_obj) },
    { MP_ROM_QSTR(MP_QSTR_span), MP_ROM_PTR(&fsg_span_obj) },
    { MP_ROM_QSTR(MP_QSTR_sched), MP_ROM_PTR(&fsg_sched_obj) },
};
static MP_DEFINE_CONST_DICT(fsg_globals, fsg_globals_table);

const mp_obj_module_t fsgtest_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&fsg_globals,
};
MP_REGISTER_MODULE(MP_QSTR__fsgtest, fsgtest_module);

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

// recursive() -> can its owner take the lock a second time? A lock that nobody
// initialised cannot, and would stop the first call that nests.
static mp_obj_t fsg_recursive(void) {
    bool got = false;
    if (pthread_mutex_trylock(&fs_mutex) == 0) {
        got = pthread_mutex_trylock(&fs_mutex) == 0;
        if (got) {
            pthread_mutex_unlock(&fs_mutex);
        }
        pthread_mutex_unlock(&fs_mutex);
    }
    return mp_obj_new_bool(got);
}
static MP_DEFINE_CONST_FUN_OBJ_0(fsg_recursive_obj, fsg_recursive);

static volatile bool waiting;

int __real_mp_thread_recursive_mutex_lock(mp_thread_recursive_mutex_t *mutex, int wait);
int __wrap_mp_thread_recursive_mutex_lock(mp_thread_recursive_mutex_t *mutex, int wait);
int __wrap_mp_thread_recursive_mutex_lock(mp_thread_recursive_mutex_t *mutex, int wait) {
    bool waits = wait && mutex == &fs_mutex && get_core_num() == 0;
    if (waits) {
        waiting = true;
    }
    int got = __real_mp_thread_recursive_mutex_lock(mutex, wait);
    if (waits) {
        waiting = false;
    }
    return got;
}

// waits() -> does core 0 wait for the lock, timed or not?
static mp_obj_t fsg_waits(void) {
    return mp_obj_new_bool(waiting);
}
static MP_DEFINE_CONST_FUN_OBJ_0(fsg_waits_obj, fsg_waits);

// sched() -> how often the scheduler is locked.
static mp_obj_t fsg_sched(void) {
    int state = MP_STATE_VM(sched_state);
    return MP_OBJ_NEW_SMALL_INT(state < 0 ? -state : 0);
}
static MP_DEFINE_CONST_FUN_OBJ_0(fsg_sched_obj, fsg_sched);

// The moments at which a test lets the other core in: what the function does there
// comes between two steps of core 0, on every run and at any speed.
MP_REGISTER_ROOT_POINTER(mp_obj_t fsg_hook);
static unsigned mallocs_left;
static bool at_atomic;

static void hook_now(void) {
    mp_obj_t hook = MP_STATE_VM(fsg_hook);
    MP_STATE_VM(fsg_hook) = MP_OBJ_NULL;
    mp_call_function_0(hook);
}

void *__real_m_malloc(size_t size);
void *__wrap_m_malloc(size_t size);
void *__wrap_m_malloc(size_t size) {
    // Inside a call core 0 has the lock, and the other core could only wait.
    if (mallocs_left != 0 && get_core_num() == 0 && MP_STATE_VM(sched_state) >= 0 && --mallocs_left == 0) {
        hook_now();
    }
    return __real_m_malloc(size);
}

// at_malloc(n, function): core 0 calls it before its n-th allocation from now on,
// not counting those inside a call of a file system.
static mp_obj_t fsg_at_malloc(mp_obj_t n, mp_obj_t hook) {
    MP_STATE_VM(fsg_hook) = hook;
    mallocs_left = mp_obj_get_int(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(fsg_at_malloc_obj, fsg_at_malloc);

// at_atomic(function): core 0 calls it before its next atomic section.
static mp_obj_t fsg_at_atomic(mp_obj_t hook) {
    MP_STATE_VM(fsg_hook) = hook;
    at_atomic = true;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(fsg_at_atomic_obj, fsg_at_atomic);

// hooked() -> has the function been called? It is not called any more.
static mp_obj_t fsg_hooked(void) {
    bool called = MP_STATE_VM(fsg_hook) == MP_OBJ_NULL;
    MP_STATE_VM(fsg_hook) = MP_OBJ_NULL;
    mallocs_left = 0;
    at_atomic = false;
    return mp_obj_new_bool(called);
}
static MP_DEFINE_CONST_FUN_OBJ_0(fsg_hooked_obj, fsg_hooked);

static volatile bool atomic_held, atomic_waits;

void __real_mp_thread_unix_begin_atomic_section(void);
void __wrap_mp_thread_unix_begin_atomic_section(void);
void __wrap_mp_thread_unix_begin_atomic_section(void) {
    bool core0 = get_core_num() == 0;
    if (core0 && at_atomic) {
        at_atomic = false;
        hook_now();
    }
    atomic_waits = core0 && atomic_held;
    __real_mp_thread_unix_begin_atomic_section();
    atomic_waits = false;
}

// atomic(on): core 1 enters or leaves an atomic section.
static mp_obj_t fsg_atomic(mp_obj_t on) {
    if (mp_obj_is_true(on)) {
        __real_mp_thread_unix_begin_atomic_section();
        atomic_held = true;
    } else {
        atomic_held = false;
        mp_thread_unix_end_atomic_section();
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(fsg_atomic_obj, fsg_atomic);

// atomic_waits() -> does core 0 wait for the section of core 1?
static mp_obj_t fsg_atomic_waits(void) {
    return mp_obj_new_bool(atomic_waits);
}
static MP_DEFINE_CONST_FUN_OBJ_0(fsg_atomic_waits_obj, fsg_atomic_waits);

static const mp_rom_map_elem_t fsg_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__fsgtest) },
    { MP_ROM_QSTR(MP_QSTR_core), MP_ROM_PTR(&fsg_core_obj) },
    { MP_ROM_QSTR(MP_QSTR_irq), MP_ROM_PTR(&fsg_irq_obj) },
    { MP_ROM_QSTR(MP_QSTR_free), MP_ROM_PTR(&fsg_free_obj) },
    { MP_ROM_QSTR(MP_QSTR_recursive), MP_ROM_PTR(&fsg_recursive_obj) },
    { MP_ROM_QSTR(MP_QSTR_waits), MP_ROM_PTR(&fsg_waits_obj) },
    { MP_ROM_QSTR(MP_QSTR_span), MP_ROM_PTR(&fsg_span_obj) },
    { MP_ROM_QSTR(MP_QSTR_sched), MP_ROM_PTR(&fsg_sched_obj) },
    { MP_ROM_QSTR(MP_QSTR_at_malloc), MP_ROM_PTR(&fsg_at_malloc_obj) },
    { MP_ROM_QSTR(MP_QSTR_at_atomic), MP_ROM_PTR(&fsg_at_atomic_obj) },
    { MP_ROM_QSTR(MP_QSTR_hooked), MP_ROM_PTR(&fsg_hooked_obj) },
    { MP_ROM_QSTR(MP_QSTR_atomic), MP_ROM_PTR(&fsg_atomic_obj) },
    { MP_ROM_QSTR(MP_QSTR_atomic_waits), MP_ROM_PTR(&fsg_atomic_waits_obj) },
};
static MP_DEFINE_CONST_DICT(fsg_globals, fsg_globals_table);

const mp_obj_module_t fsgtest_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&fsg_globals,
};
MP_REGISTER_MODULE(MP_QSTR__fsgtest, fsgtest_module);

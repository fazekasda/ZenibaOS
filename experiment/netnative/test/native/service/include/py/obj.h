#ifndef FAKE_PY_OBJ_H
#define FAKE_PY_OBJ_H
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
typedef uintptr_t mp_obj_t;
typedef intptr_t mp_int_t;
typedef uintptr_t mp_uint_t;
typedef uint32_t qstr;
typedef struct _mp_obj_base_t { const void *type; } mp_obj_base_t;
typedef struct _mp_obj_dict_t { int x; } mp_obj_dict_t;
typedef struct _mp_obj_module_t { mp_obj_base_t base; mp_obj_dict_t *globals; } mp_obj_module_t;
typedef struct { int x; } mp_obj_type_t;
typedef struct { int x; } mp_obj_fun_builtin_fixed_t;
typedef struct { mp_obj_t key, value; } mp_rom_map_elem_t;
typedef struct { mp_obj_base_t base; size_t len; mp_obj_t items[]; } mp_rom_obj_tuple_t;
typedef struct { int locked; } mp_thread_mutex_t;
#define MP_OBJ_NULL ((mp_obj_t)0)
#define MP_OBJ_SENTINEL ((mp_obj_t)1)
#define MP_OBJ_NEW_SMALL_INT(x) ((mp_obj_t)(x))
#define MP_OBJ_FROM_PTR(x) ((mp_obj_t)(uintptr_t)(x))
#define MP_OBJ_TO_PTR(x) ((void *)(uintptr_t)(x))
#define MP_OBJ_IS_STR(x) ((x) != 0)
#define MP_ROM_QSTR(q) ((mp_obj_t)(q))
#define MP_ROM_PTR(p) ((mp_obj_t)(uintptr_t)(p))
#define MP_ROM_INT(x) ((mp_obj_t)(x))
#define MP_QSTRnull 0
#define MP_QSTR___name__ 1
#define MP_QSTR_start 2
#define MP_QSTR_attach_volume 3
#define MP_QSTR_detach_volume 4
#define MP_QSTR_LINK_NAMES 5
#define MP_QSTR_zeniba_netsvc 6
#define MP_QSTR_Service 7
#define MP_QSTR_network 8
#define MP_QSTR_WLAN 9
#define MP_QSTR_zeniba_wifi 10
#define MP_QSTR_svc 11
#define MP_QSTR_time_wait_ms 12
#define MP_QSTR_query_time 13
#define MP_QSTR_link 14
#define MP_QSTR_power_save 15
#define MP_QSTR_poll 16
#define MP_QSTR_shutdown 17
#define MP_QSTR_instance_stopped 18
#define MP_QSTR_off 19
#define MP_QSTR_joining 20
#define MP_QSTR_up 21
#define MP_QSTR_lost 22
#define MP_QSTR_failed 23
#define MP_TYPE_FLAG_NONE 0
#define MP_DEFINE_CONST_FUN_OBJ_0(n, f) const mp_obj_fun_builtin_fixed_t n = {0}
#define MP_DEFINE_CONST_FUN_OBJ_1(n, f) const mp_obj_fun_builtin_fixed_t n = {0}
#define MP_DEFINE_CONST_FUN_OBJ_2(n, f) const mp_obj_fun_builtin_fixed_t n = {0}
#define MP_DEFINE_CONST_FUN_OBJ_3(n, f) const mp_obj_fun_builtin_fixed_t n = {0}
#define MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(n, a, b, f) const mp_obj_fun_builtin_fixed_t n = {0}
#define MP_DEFINE_CONST_DICT(n, t) const mp_obj_dict_t n = {0}
#define MP_DEFINE_CONST_OBJ_TYPE(n, q, f, ...) const mp_obj_type_t n = {0}
#define MP_REGISTER_MODULE(q, m) static const mp_obj_module_t *const _fake_mod_##m = &(m)
#define MP_ERROR_TEXT(s) (s)
#define MP_EINVAL 22
#define MP_ENODEV 19
#define MP_EIO 5
#define MP_EBUSY 16
extern const mp_obj_t mp_const_none, mp_const_false, mp_const_true;
extern const mp_obj_type_t mp_type_RuntimeError, mp_type_tuple, mp_type_module;
typedef struct { void *ret_val; } nlr_buf_t;

#define MP_QSTR_znet 30
#define MP_QSTR_watch 31
#define MP_QSTR_unwatch 32
#define MP_QSTR_shutdown_hang 46
#define MP_QSTR_events 33
#define MP_QSTR_EVENTS_MAX 34
#define MP_QSTR_SOURCE_LINK 35
#define MP_QSTR_SOURCE_RESOURCE 36
#define MP_QSTR_KIND_INITIAL 37
#define MP_QSTR_KIND_CHANGE 38
#define MP_QSTR_KIND_READY 39
#define MP_QSTR_PHASE_DOWN 40
#define MP_QSTR_PHASE_STARTING 41
#define MP_QSTR_PHASE_UP 42
#define MP_QSTR_PHASE_LOST 43
#define MP_QSTR_PHASE_FAILED 44
#define MP_QSTR_PHASE_STOPPING 45
#endif

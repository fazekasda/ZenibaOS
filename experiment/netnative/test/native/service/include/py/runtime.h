#ifndef FAKE_PY_RUNTIME_H
#define FAKE_PY_RUNTIME_H
#include "py/obj.h"
extern const mp_obj_type_t mp_type_RuntimeError;
mp_obj_t mp_import_name(qstr name, mp_obj_t fromlist, mp_obj_t level);
mp_obj_t mp_load_attr(mp_obj_t base, qstr attr);
mp_obj_t mp_call_function_0(mp_obj_t f);
mp_obj_t mp_call_function_1(mp_obj_t f, mp_obj_t a);
mp_obj_t mp_call_function_n_kw(mp_obj_t f, size_t n_args, size_t n_kw, const mp_obj_t *args);
void mp_raise_OSError(int code);
void mp_raise_msg(const mp_obj_type_t *t, const char *s);
void mp_raise_TypeError(const char *s);
void mp_raise_ValueError(const char *s);
void nlr_raise(mp_obj_t o);
mp_int_t mp_obj_get_int(mp_obj_t o);
mp_obj_t mp_obj_new_int_from_uint(uint32_t v);
mp_obj_t mp_obj_new_tuple(size_t n, const mp_obj_t *items);
mp_obj_t mp_obj_new_bool(int v);
mp_obj_t mp_obj_new_str(const char *data, size_t len);
typedef struct { int x; } mp_print_t;
extern const mp_print_t mp_plat_print;
int mp_printf(const mp_print_t *print, const char *fmt, ...);
bool mp_obj_is_callable(mp_obj_t o);
void mp_thread_mutex_init(mp_thread_mutex_t *m);
void mp_thread_mutex_lock(mp_thread_mutex_t *m, int wait);
void mp_thread_mutex_unlock(mp_thread_mutex_t *m);
void mp_obj_dict_store(mp_obj_t d, qstr k, mp_obj_t v);
int nlr_push(nlr_buf_t *n);
void nlr_pop(void);
void nlr_jump(void *v);
mp_obj_t mp_obj_new_list(size_t n, const mp_obj_t *items);
void mp_obj_list_append(mp_obj_t list, mp_obj_t item);
mp_int_t mp_obj_get_int_truncated(mp_obj_t o);
#endif

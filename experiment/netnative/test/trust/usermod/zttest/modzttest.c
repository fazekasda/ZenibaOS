// SPDX-License-Identifier: Apache-2.0
//
// `_zttest`: the trust anchor reader (firmware/net/trust.c) on the unix
// port, for the N34 fixture. One static anchor, as a service would keep.
// The profile adapter's attach, detach and transaction calls are exposed so
// the fixture can own the volume and hold the transaction slot.

#include <string.h>

#include "py/runtime.h"

#include "profile_vfs.h"
#include "trust.h"

static zt_anchor_t s_anchor;
static zpv_txn_t s_txn;

static mp_obj_t t_attach(mp_obj_t vfs) {
    return MP_OBJ_NEW_SMALL_INT(zpv_attach(vfs));
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_attach_obj, t_attach);

static mp_obj_t t_detach(void) {
    zpv_detach();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_detach_obj, t_detach);

// hold() takes the profile transaction slot, release() frees it.
static mp_obj_t t_hold(void) {
    return MP_OBJ_NEW_SMALL_INT(zpv_begin(&s_txn));
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_hold_obj, t_hold);

static mp_obj_t t_release(void) {
    zpv_end(&s_txn);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_release_obj, t_release);

// load() -> (result, errno, form, bytes, parse_len)
static mp_obj_t t_load(void) {
    zt_result_t r = zt_load(&s_anchor);
    mp_obj_t items[5] = {
        MP_OBJ_NEW_SMALL_INT(r),
        MP_OBJ_NEW_SMALL_INT(s_anchor.last_errno),
        MP_OBJ_NEW_SMALL_INT(s_anchor.form),
        mp_obj_new_bytes(s_anchor.der, s_anchor.len),
        MP_OBJ_NEW_SMALL_INT(zt_parse_len(&s_anchor)),
    };
    return mp_obj_new_tuple(5, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_load_obj, t_load);

static mp_obj_t t_current(void) {
    return MP_OBJ_NEW_SMALL_INT(zt_current(&s_anchor));
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_current_obj, t_current);

static mp_obj_t t_clear(void) {
    zt_clear(&s_anchor);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_clear_obj, t_clear);

// storage() -> the whole buffer and the recorded generation, to check that
// a failed load erased everything.
static mp_obj_t t_storage(void) {
    mp_obj_t items[2] = {mp_obj_new_bytes(s_anchor.der, sizeof(s_anchor.der)),
                         mp_obj_new_int_from_uint(s_anchor.generation)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_storage_obj, t_storage);

// fill(byte) writes the byte over the whole anchor, as left-over content.
static mp_obj_t t_fill(mp_obj_t b) {
    memset(s_anchor.der, mp_obj_get_int(b), sizeof(s_anchor.der));
    s_anchor.len = ZT_MAX;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_fill_obj, t_fill);

static mp_obj_t t_clock(mp_obj_t year) {
    return MP_OBJ_NEW_SMALL_INT(zt_clock_check(mp_obj_get_int(year)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_clock_obj, t_clock);

static mp_obj_t t_shape(mp_obj_t data) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    return MP_OBJ_NEW_SMALL_INT(zt_der_shape(b.buf, b.len));
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_shape_obj, t_shape);

static mp_obj_t t_form(mp_obj_t data) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    return MP_OBJ_NEW_SMALL_INT(zt_form_of(b.buf, b.len));
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_form_obj, t_form);

// Calls with NULL pointers.
static mp_obj_t t_nulls(void) {
    mp_obj_t items[4] = {
        MP_OBJ_NEW_SMALL_INT(zt_load(NULL)),
        MP_OBJ_NEW_SMALL_INT(zt_current(NULL)),
        MP_OBJ_NEW_SMALL_INT(zt_parse_len(NULL)),
        MP_OBJ_NEW_SMALL_INT(zt_der_shape(NULL, 5)),
    };
    zt_clear(NULL);
    return mp_obj_new_tuple(4, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_nulls_obj, t_nulls);

static const mp_rom_map_elem_t t_globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zttest)},
    {MP_ROM_QSTR(MP_QSTR_attach), MP_ROM_PTR(&t_attach_obj)},
    {MP_ROM_QSTR(MP_QSTR_detach), MP_ROM_PTR(&t_detach_obj)},
    {MP_ROM_QSTR(MP_QSTR_hold), MP_ROM_PTR(&t_hold_obj)},
    {MP_ROM_QSTR(MP_QSTR_release), MP_ROM_PTR(&t_release_obj)},
    {MP_ROM_QSTR(MP_QSTR_load), MP_ROM_PTR(&t_load_obj)},
    {MP_ROM_QSTR(MP_QSTR_current), MP_ROM_PTR(&t_current_obj)},
    {MP_ROM_QSTR(MP_QSTR_clear), MP_ROM_PTR(&t_clear_obj)},
    {MP_ROM_QSTR(MP_QSTR_storage), MP_ROM_PTR(&t_storage_obj)},
    {MP_ROM_QSTR(MP_QSTR_fill), MP_ROM_PTR(&t_fill_obj)},
    {MP_ROM_QSTR(MP_QSTR_clock), MP_ROM_PTR(&t_clock_obj)},
    {MP_ROM_QSTR(MP_QSTR_shape), MP_ROM_PTR(&t_shape_obj)},
    {MP_ROM_QSTR(MP_QSTR_form), MP_ROM_PTR(&t_form_obj)},
    {MP_ROM_QSTR(MP_QSTR_nulls), MP_ROM_PTR(&t_nulls_obj)},
    {MP_ROM_QSTR(MP_QSTR_MAX), MP_ROM_INT(ZT_MAX)},
    {MP_ROM_QSTR(MP_QSTR_OK), MP_ROM_INT(ZT_OK)},
    {MP_ROM_QSTR(MP_QSTR_MISSING), MP_ROM_INT(ZT_MISSING)},
    {MP_ROM_QSTR(MP_QSTR_TOO_LARGE), MP_ROM_INT(ZT_TOO_LARGE)},
    {MP_ROM_QSTR(MP_QSTR_INVALID), MP_ROM_INT(ZT_INVALID)},
    {MP_ROM_QSTR(MP_QSTR_CHANGED), MP_ROM_INT(ZT_CHANGED)},
    {MP_ROM_QSTR(MP_QSTR_EIO), MP_ROM_INT(ZT_EIO)},
    {MP_ROM_QSTR(MP_QSTR_ENOMEM), MP_ROM_INT(ZT_ENOMEM)},
    {MP_ROM_QSTR(MP_QSTR_ENODEV), MP_ROM_INT(ZT_ENODEV)},
    {MP_ROM_QSTR(MP_QSTR_ESTALE), MP_ROM_INT(ZT_ESTALE)},
    {MP_ROM_QSTR(MP_QSTR_EBUSY), MP_ROM_INT(ZT_EBUSY)},
    {MP_ROM_QSTR(MP_QSTR_EINVAL), MP_ROM_INT(ZT_EINVAL)},
    {MP_ROM_QSTR(MP_QSTR_CLOCK), MP_ROM_INT(ZT_CLOCK)},
    {MP_ROM_QSTR(MP_QSTR_DER), MP_ROM_INT(ZT_FORM_DER)},
    {MP_ROM_QSTR(MP_QSTR_PEM), MP_ROM_INT(ZT_FORM_PEM)},
    {MP_ROM_QSTR(MP_QSTR_NONE), MP_ROM_INT(ZT_FORM_NONE)},
};
static MP_DEFINE_CONST_DICT(t_globals, t_globals_table);

const mp_obj_module_t zttest_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&t_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zttest, zttest_module);

// SPDX-License-Identifier: Apache-2.0
//
// `_netfake`: the fake clock and port of netfake.h on the unix port, for the
// netnative host fixtures (N05b). Each function is one nf_* call. Device
// errors raise OSError with the armed error code.

#include "py/runtime.h"
#include "py/mperrno.h"

#include "netfake.h"

static mp_obj_t u32(uint32_t v) {
    return mp_obj_new_int_from_uint(v);
}

static mp_obj_t nfm_reset(void) {
    nf_reset();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(nfm_reset_obj, nfm_reset);

static mp_obj_t nfm_defect(mp_obj_t n) {
    mp_int_t d = mp_obj_get_int(n);
    if (d < 0 || nf_defect((unsigned)d) != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("unknown defect"));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(nfm_defect_obj, nfm_defect);

static mp_obj_t nfm_now(void) {
    return u32(nf_now());
}
static MP_DEFINE_CONST_FUN_OBJ_0(nfm_now_obj, nfm_now);

static mp_obj_t nfm_set(mp_obj_t ms) {
    nf_set((uint32_t)mp_obj_get_int_truncated(ms));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(nfm_set_obj, nfm_set);

static mp_obj_t nfm_advance(mp_obj_t ms) {
    nf_advance((uint32_t)mp_obj_get_int_truncated(ms));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(nfm_advance_obj, nfm_advance);

static mp_obj_t nfm_elapsed(mp_obj_t since) {
    return mp_obj_new_int(nf_elapsed((uint32_t)mp_obj_get_int_truncated(since)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(nfm_elapsed_obj, nfm_elapsed);

static mp_obj_t nfm_fail_next(mp_obj_t err) {
    nf_fail_next(mp_obj_get_int(err));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(nfm_fail_next_obj, nfm_fail_next);

static mp_obj_t nfm_write(mp_obj_t data) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    int n = nf_write(b.buf, b.len);
    if (n < 0) {
        mp_raise_OSError(-n);
    }
    return MP_OBJ_NEW_SMALL_INT(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(nfm_write_obj, nfm_write);

static mp_obj_t nfm_read(mp_obj_t max) {
    uint8_t buf[NF_PORT_CAP];
    mp_int_t want = mp_obj_get_int(max);
    size_t len = want < 0 ? 0 : (size_t)want > sizeof(buf) ? sizeof(buf) : (size_t)want;
    int n = nf_read(buf, len);
    if (n < 0) {
        mp_raise_OSError(-n);
    }
    return mp_obj_new_bytes(buf, (size_t)n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(nfm_read_obj, nfm_read);

static mp_obj_t nfm_peer_send(mp_obj_t data) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    return MP_OBJ_NEW_SMALL_INT(nf_peer_send(b.buf, b.len));
}
static MP_DEFINE_CONST_FUN_OBJ_1(nfm_peer_send_obj, nfm_peer_send);

static mp_obj_t nfm_peer_recv(mp_obj_t max) {
    uint8_t buf[NF_PORT_CAP];
    mp_int_t want = mp_obj_get_int(max);
    size_t len = want < 0 ? 0 : (size_t)want > sizeof(buf) ? sizeof(buf) : (size_t)want;
    return mp_obj_new_bytes(buf, nf_peer_recv(buf, len));
}
static MP_DEFINE_CONST_FUN_OBJ_1(nfm_peer_recv_obj, nfm_peer_recv);

// pending() -> (tx, rx)
static mp_obj_t nfm_pending(void) {
    mp_obj_t t[2] = {MP_OBJ_NEW_SMALL_INT(nf_tx_pending()), MP_OBJ_NEW_SMALL_INT(nf_rx_pending())};
    return mp_obj_new_tuple(2, t);
}
static MP_DEFINE_CONST_FUN_OBJ_0(nfm_pending_obj, nfm_pending);

static const mp_rom_map_elem_t nfm_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__netfake) },
    { MP_ROM_QSTR(MP_QSTR_CAP), MP_ROM_INT(NF_PORT_CAP) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&nfm_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_defect), MP_ROM_PTR(&nfm_defect_obj) },
    { MP_ROM_QSTR(MP_QSTR_now), MP_ROM_PTR(&nfm_now_obj) },
    { MP_ROM_QSTR(MP_QSTR_set), MP_ROM_PTR(&nfm_set_obj) },
    { MP_ROM_QSTR(MP_QSTR_advance), MP_ROM_PTR(&nfm_advance_obj) },
    { MP_ROM_QSTR(MP_QSTR_elapsed), MP_ROM_PTR(&nfm_elapsed_obj) },
    { MP_ROM_QSTR(MP_QSTR_fail_next), MP_ROM_PTR(&nfm_fail_next_obj) },
    { MP_ROM_QSTR(MP_QSTR_write), MP_ROM_PTR(&nfm_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_read), MP_ROM_PTR(&nfm_read_obj) },
    { MP_ROM_QSTR(MP_QSTR_peer_send), MP_ROM_PTR(&nfm_peer_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_peer_recv), MP_ROM_PTR(&nfm_peer_recv_obj) },
    { MP_ROM_QSTR(MP_QSTR_pending), MP_ROM_PTR(&nfm_pending_obj) },
};
static MP_DEFINE_CONST_DICT(nfm_globals, nfm_globals_table);

const mp_obj_module_t nfm_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&nfm_globals,
};

MP_REGISTER_MODULE(MP_QSTR__netfake, nfm_module);

// SPDX-License-Identifier: Apache-2.0
//
// `_zeniba_net`: the native part of the ZenibaOS network service (task P07).
// It exposes the non-blocking DNS table in zeniba_dns.c. Everything else in
// the service is Python (zeniba_net.py, zeniba_net_device.py) over the
// vendor's network, socket and tls modules.
#include <string.h>

#include "py/mperrno.h"
#include "py/obj.h"
#include "py/runtime.h"

#include "zeniba_dns.h"

// init(): forgets every DNS request of an earlier VM. A callback for one of
// them still arrives later and is counted as late.
static mp_obj_t zn_init(void) {
    zn_dns_reset();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zn_init_obj, zn_init);

// dns_start(host) -> token. Raises ValueError for a bad name and
// OSError(EBUSY) when the table is full. Other lwIP refusals raise OSError
// with the negative lwIP error.
static mp_obj_t zn_dns_start_py(mp_obj_t host_in) {
    size_t len;
    const char *host = mp_obj_str_get_data(host_in, &len);
    uint32_t token = 0;
    int rc = zn_dns_start(host, len, &token);
    if (rc == ZN_DNS_EINVAL) {
        mp_raise_ValueError(MP_ERROR_TEXT("host"));
    } else if (rc == ZN_DNS_EBUSY) {
        mp_raise_OSError(MP_EBUSY);
    } else if (rc < 0) {
        mp_raise_OSError(rc);
    }
    return mp_obj_new_int_from_uint(token);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zn_dns_start_obj, zn_dns_start_py);

// dns_poll(token) -> None while pending, the address as a str, or a negative
// int when the lookup failed. Raises ValueError for a token that names no
// request. Every result except None frees the request.
static mp_obj_t zn_dns_poll_py(mp_obj_t token_in) {
    char addr[ZN_DNS_ADDR_MAX];
    int rc = zn_dns_poll(mp_obj_get_int_truncated(token_in), addr, sizeof(addr));
    if (rc == ZN_DNS_PENDING) {
        return mp_const_none;
    } else if (rc == ZN_DNS_DONE) {
        return mp_obj_new_str(addr, strlen(addr));
    } else if (rc == ZN_DNS_ESTALE) {
        mp_raise_ValueError(MP_ERROR_TEXT("stale DNS token"));
    }
    return MP_OBJ_NEW_SMALL_INT(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zn_dns_poll_obj, zn_dns_poll_py);

static mp_obj_t zn_dns_cancel_py(mp_obj_t token_in) {
    zn_dns_cancel(mp_obj_get_int_truncated(token_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zn_dns_cancel_obj, zn_dns_cancel_py);

// dns_stats() -> (started, resolved, failed, cancelled, late, busy, in_use)
static mp_obj_t zn_dns_stats_py(void) {
    zn_dns_stats_t s;
    zn_dns_get_stats(&s);
    mp_obj_t items[7] = {
        mp_obj_new_int_from_uint(s.started),
        mp_obj_new_int_from_uint(s.resolved),
        mp_obj_new_int_from_uint(s.failed),
        mp_obj_new_int_from_uint(s.cancelled),
        mp_obj_new_int_from_uint(s.late),
        mp_obj_new_int_from_uint(s.busy),
        MP_OBJ_NEW_SMALL_INT(zn_dns_in_use()),
    };
    return mp_obj_new_tuple(7, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zn_dns_stats_obj, zn_dns_stats_py);

static const mp_rom_map_elem_t zn_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zeniba_net) },
    { MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&zn_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_dns_start), MP_ROM_PTR(&zn_dns_start_obj) },
    { MP_ROM_QSTR(MP_QSTR_dns_poll), MP_ROM_PTR(&zn_dns_poll_obj) },
    { MP_ROM_QSTR(MP_QSTR_dns_cancel), MP_ROM_PTR(&zn_dns_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_dns_stats), MP_ROM_PTR(&zn_dns_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_DNS_SLOTS), MP_ROM_INT(ZN_DNS_SLOTS) },
};
static MP_DEFINE_CONST_DICT(zn_module_globals, zn_module_globals_table);

const mp_obj_module_t zeniba_net_user_cmodule = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zn_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zeniba_net, zeniba_net_user_cmodule);

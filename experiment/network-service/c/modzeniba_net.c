// SPDX-License-Identifier: Apache-2.0
//
// `_zeniba_net`: the native part of the ZenibaOS network service (task P07).
// It exposes the non-blocking DNS table in zeniba_dns.c and the non-blocking
// Wi-Fi scan in zeniba_scan.c (task SET05). Everything else in the service is
// Python (zeniba_net.py, zeniba_net_device.py, zeniba_wifiscan.py) over the
// vendor's network, socket and tls modules.
#include <string.h>

#include "py/mperrno.h"
#include "py/mphal.h"
#include "py/obj.h"
#include "py/runtime.h"

#include "zeniba_dns.h"
#include "zeniba_scan.h"

// init(): forgets every DNS request of an earlier VM and cancels any scan. A
// callback for one of them that arrives later is counted as late.
static mp_obj_t zn_init(void) {
    zn_dns_reset();
    zn_scan_reset(mp_hal_ticks_ms());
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

// scan_start(timeout_ms) -> token. Starts a scan on the active station
// interface and returns at once. Raises ValueError for a timeout outside
// 1000..30000 ms, OSError(EBUSY) while a scan runs or one
// given up drains, and the driver's OSError, EPERM while the interface
// is down.
static mp_obj_t zn_scan_start_py(mp_obj_t timeout_in) {
    mp_int_t timeout = mp_obj_get_int(timeout_in);
    if (timeout < ZN_SCAN_TIMEOUT_MIN_MS || timeout > ZN_SCAN_TIMEOUT_MAX_MS) {
        mp_raise_ValueError(MP_ERROR_TEXT("timeout"));
    }
    uint32_t token = 0;
    int rc = zn_scan_start(mp_hal_ticks_ms(), (uint32_t)timeout, &token);
    if (rc == ZN_SCAN_EBUSY) {
        mp_raise_OSError(MP_EBUSY);
    } else if (rc == ZN_SCAN_EINVAL) {
        mp_raise_ValueError(MP_ERROR_TEXT("timeout"));
    } else if (rc < 0) {
        mp_raise_OSError(-rc);
    }
    return mp_obj_new_int_from_uint(token);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zn_scan_start_obj, zn_scan_start_py);

// scan_poll(token) -> None while running, the number of networks when done,
// or a negative SCAN_E* code when the scan ended without results. Raises
// ValueError for a token that names no scan.
static mp_obj_t zn_scan_poll_py(mp_obj_t token_in) {
    uint32_t token = mp_obj_get_int_truncated(token_in);
    int rc = zn_scan_poll(token, mp_hal_ticks_ms());
    if (rc == ZN_SCAN_RUNNING) {
        return mp_const_none;
    } else if (rc == ZN_SCAN_DONE) {
        return MP_OBJ_NEW_SMALL_INT(zn_scan_count(token));
    } else if (rc == ZN_SCAN_ESTALE) {
        mp_raise_ValueError(MP_ERROR_TEXT("stale scan token"));
    }
    return MP_OBJ_NEW_SMALL_INT(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zn_scan_poll_obj, zn_scan_poll_py);

// scan_results(token) -> ([(ssid, rssi, secured, channel), ...], hidden).
// Strongest first. ssid is bytes, secured a bool, channel 0 when unknown.
// Raises ValueError unless the token names a completed scan.
static mp_obj_t zn_scan_results_py(mp_obj_t token_in) {
    uint32_t token = mp_obj_get_int_truncated(token_in);
    int n = zn_scan_count(token);
    int hidden = zn_scan_hidden(token);
    if (n < 0 || hidden < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("stale scan token"));
    }
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (int i = 0; i < n; i++) {
        zn_scan_ap_t ap;
        if (zn_scan_get(token, i, &ap) != 0) {
            mp_raise_ValueError(MP_ERROR_TEXT("stale scan token"));
        }
        mp_obj_t row[4] = {
            mp_obj_new_bytes(ap.ssid, ap.ssid_len),
            MP_OBJ_NEW_SMALL_INT(ap.rssi),
            mp_obj_new_bool(ap.secured),
            MP_OBJ_NEW_SMALL_INT(ap.channel),
        };
        mp_obj_list_append(list, mp_obj_new_tuple(4, row));
    }
    mp_obj_t out[2] = { list, MP_OBJ_NEW_SMALL_INT(hidden) };
    return mp_obj_new_tuple(2, out);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zn_scan_results_obj, zn_scan_results_py);

static mp_obj_t zn_scan_cancel_py(mp_obj_t token_in) {
    zn_scan_cancel(mp_obj_get_int_truncated(token_in), mp_hal_ticks_ms());
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zn_scan_cancel_obj, zn_scan_cancel_py);

// scan_active() -> True while a scan runs or one given up drains.
static mp_obj_t zn_scan_active_py(void) {
    return mp_obj_new_bool(zn_scan_active(mp_hal_ticks_ms()));
}
static MP_DEFINE_CONST_FUN_OBJ_0(zn_scan_active_obj, zn_scan_active_py);

// scan_stats() -> (started, completed, timeouts, cancelled, lost, failed,
// results, late, hidden, malformed, dropped, unstuck)
static mp_obj_t zn_scan_stats_py(void) {
    zn_scan_stats_t s;
    zn_scan_get_stats(&s);
    const uint32_t v[12] = {
        s.started, s.completed, s.timeouts, s.cancelled, s.lost, s.failed,
        s.results, s.late, s.hidden, s.malformed, s.dropped, s.unstuck,
    };
    mp_obj_t items[12];
    for (int i = 0; i < 12; i++) {
        items[i] = mp_obj_new_int_from_uint(v[i]);
    }
    return mp_obj_new_tuple(12, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zn_scan_stats_obj, zn_scan_stats_py);

static const mp_rom_map_elem_t zn_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zeniba_net) },
    { MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&zn_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_dns_start), MP_ROM_PTR(&zn_dns_start_obj) },
    { MP_ROM_QSTR(MP_QSTR_dns_poll), MP_ROM_PTR(&zn_dns_poll_obj) },
    { MP_ROM_QSTR(MP_QSTR_dns_cancel), MP_ROM_PTR(&zn_dns_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_dns_stats), MP_ROM_PTR(&zn_dns_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_DNS_SLOTS), MP_ROM_INT(ZN_DNS_SLOTS) },
    { MP_ROM_QSTR(MP_QSTR_scan_start), MP_ROM_PTR(&zn_scan_start_obj) },
    { MP_ROM_QSTR(MP_QSTR_scan_poll), MP_ROM_PTR(&zn_scan_poll_obj) },
    { MP_ROM_QSTR(MP_QSTR_scan_results), MP_ROM_PTR(&zn_scan_results_obj) },
    { MP_ROM_QSTR(MP_QSTR_scan_cancel), MP_ROM_PTR(&zn_scan_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_scan_active), MP_ROM_PTR(&zn_scan_active_obj) },
    { MP_ROM_QSTR(MP_QSTR_scan_stats), MP_ROM_PTR(&zn_scan_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_SCAN_MAX), MP_ROM_INT(ZN_SCAN_MAX) },
    { MP_ROM_QSTR(MP_QSTR_SCAN_ETIMEDOUT), MP_ROM_INT(ZN_SCAN_ETIMEDOUT) },
    { MP_ROM_QSTR(MP_QSTR_SCAN_ECANCELLED), MP_ROM_INT(ZN_SCAN_ECANCELLED) },
    { MP_ROM_QSTR(MP_QSTR_SCAN_ELOST), MP_ROM_INT(ZN_SCAN_ELOST) },
};
static MP_DEFINE_CONST_DICT(zn_module_globals, zn_module_globals_table);

const mp_obj_module_t zeniba_net_user_cmodule = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zn_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zeniba_net, zeniba_net_user_cmodule);

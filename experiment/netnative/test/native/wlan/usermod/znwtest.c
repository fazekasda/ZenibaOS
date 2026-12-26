// SPDX-License-Identifier: Apache-2.0
//
// `_znwtest`: the part of the N59 host test that sits beside `_znrtest` (the
// radio test's runtime, claims and core 0 hooks). It binds the WLAN
// binding's address service, connects the real scan service (scan_service.c,
// scan.c and the Rust rules of scan.rs) to a scripted driver and a fake
// station port, and gives the clock. Single threaded.

#include <string.h>

#include "py/runtime.h"

#include "drv.h"
#include "scan.h"
#include "scan_service.h"
#include "znet_radio.h"
#include "znet_wlan.h"

// ---- the Rust rules of scan.rs (scan_rules.rs) -----------------------------------
void zr_scan_reinit(void);
int32_t zr_scan_request(void *, int, const zn_scan_station_t *, int, uint32_t *);
void zr_scan_started(void *, uint32_t, int32_t, int32_t, uint32_t, const zn_scan_station_t *, zn_scan_effects_t *);
void zr_scan_ended(void *, uint32_t, int32_t, const zn_scan_station_t *, zn_scan_effects_t *);
void zr_scan_cancel(void *, uint32_t, const zn_scan_station_t *, zn_scan_effects_t *);
void zr_scan_reset(void *, const zn_scan_station_t *, zn_scan_effects_t *);
int32_t zr_scan_state(void *, uint32_t, uint32_t *, int32_t *);
uint32_t zr_scan_running(void *);

// The radio world (radio_bridge.rs).
int zrb_holder(znr_grant_t *out);
uint32_t zrb_get(uint32_t what);

static const zn_scan_rules_t rules = {
    NULL, zr_scan_request, zr_scan_started, zr_scan_ended, zr_scan_cancel,
    zr_scan_reset, zr_scan_state, zr_scan_running,
};

static uint32_t clock_ms;
static uint32_t ups, downs;

uint32_t znw_port_now_ms(void) {
    return clock_ms;
}

// The access point bit is the radio world's; the station interface is the
// scan's own driver stub, which the scan raises and lowers.
static void st_read(void *c, zn_scan_station_t *o) {
    (void)c;
    o->ap = (uint8_t)zrb_get(6);
    o->active = (uint8_t)drv_st.active;
    o->status = drv_st.status;
    o->epoch = drv_st.epoch;
}

static int st_set(void *c, int on) {
    (void)c;
    if (on) {
        ups++;
    } else {
        downs++;
    }
    drv_set_active(on);
    return 0;
}

static void st_note(void *c, uint32_t r) {
    (void)c;
    (void)r;
}

static const zn_scan_station_port_t port = {NULL, st_read, st_set, st_note};

// ---- the address service ---------------------------------------------------------------
#define ADDR_LOG 16
static struct {
    uint8_t dhcp, prefix, address[4], gateway[4], dns[4];
} addr_log[ADDR_LOG];
static uint32_t addr_calls;
static int addr_rc;

static int s_set_address(void *c, const znr_grant_t *g, const znw_address_t *a) {
    (void)c;
    znr_grant_t live;
    if (!zrb_holder(&live) || live.slot != g->slot || live.generation != g->generation || live.sequence != g->sequence) {
        return ZNR_E_PERM;
    }
    if (addr_rc != 0) {
        return addr_rc;
    }
    if (!a->dhcp && (a->prefix < 1 || a->prefix > 30)) {
        return ZNR_E_INVAL;
    }
    if (addr_calls < ADDR_LOG) {
        addr_log[addr_calls].dhcp = a->dhcp;
        addr_log[addr_calls].prefix = a->prefix;
        memcpy(addr_log[addr_calls].address, a->address, 4);
        memcpy(addr_log[addr_calls].gateway, a->gateway, 4);
        memcpy(addr_log[addr_calls].dns, a->dns, 4);
    }
    addr_calls++;
    return ZNR_OK;
}

static const znw_service_t wsvc = {s_set_address};

static uint32_t u32(mp_obj_t o) {
    return (uint32_t)mp_obj_get_int_truncated(o);
}

// reset(): a new VM's WLAN side. Call after _znrtest.reset().
static mp_obj_t zw_reset(void) {
    zn_scan_reset(0);
    drv_reset();
    zr_scan_reinit();
    zn_scansvc_init(&rules, &port);
    zn_scansvc_open();
    znw_bind(&wsvc, NULL);
    znw_reset();
    clock_ms = 1000;
    ups = downs = 0;
    addr_calls = 0;
    addr_rc = 0;
    memset(addr_log, 0, sizeof(addr_log));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_reset_obj, zw_reset);

// scan_uninit(): the scan service as after a hardware reset, until reset().
static mp_obj_t zw_scan_uninit(void) {
    zn_scansvc_init(NULL, NULL);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_scan_uninit_obj, zw_scan_uninit);

// clock(ms) advances the clock; step() polls the scan service once.
static mp_obj_t zw_clock(mp_obj_t ms) {
    clock_ms += u32(ms);
    return mp_obj_new_int_from_uint(clock_ms);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zw_clock_obj, zw_clock);

static mp_obj_t zw_step(void) {
    zn_scansvc_step(clock_ms);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_step_obj, zw_step);

// heard(b, ssid, rssi, auth, channel): one scan result from the driver.
static mp_obj_t zw_heard(size_t n, const mp_obj_t *a) {
    (void)n;
    mp_buffer_info_t ssid;
    mp_get_buffer_raise(a[1], &ssid, MP_BUFFER_READ);
    char name[40];
    size_t len = ssid.len > 32 ? 32 : ssid.len;
    memcpy(name, ssid.buf, len);
    name[len] = 0;
    drv_heard((int)mp_obj_get_int(a[0]), name, (int)mp_obj_get_int(a[2]), (int)mp_obj_get_int(a[3]), (int)mp_obj_get_int(a[4]));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zw_heard_obj, 5, 5, zw_heard);

static mp_obj_t zw_complete(void) {
    drv_complete();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_complete_obj, zw_complete);

static mp_obj_t zw_lose(void) {
    drv_lose();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_lose_obj, zw_lose);

// stopped(slot, generation): the WLAN side of a Stop, beside zt.stop().
static mp_obj_t zw_stopped(mp_obj_t slot, mp_obj_t gen) {
    znw_owner_stopped((uint8_t)mp_obj_get_int(slot), u32(gen));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zw_stopped_obj, zw_stopped);

// vm_reset(): beside zt.vm_reset().
static mp_obj_t zw_vm_reset(void) {
    znw_reset();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_vm_reset_obj, zw_vm_reset);

static mp_obj_t zw_addr_rc(mp_obj_t rc) {
    addr_rc = (int)mp_obj_get_int(rc);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zw_addr_rc_obj, zw_addr_rc);

// addr(): [(dhcp, prefix, address, gateway, dns)] the service accepted so far.
static mp_obj_t zw_addr(void) {
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (uint32_t i = 0; i < addr_calls && i < ADDR_LOG; ++i) {
        mp_obj_t t[5] = {
            MP_OBJ_NEW_SMALL_INT(addr_log[i].dhcp), MP_OBJ_NEW_SMALL_INT(addr_log[i].prefix),
            mp_obj_new_bytes(addr_log[i].address, 4), mp_obj_new_bytes(addr_log[i].gateway, 4),
            mp_obj_new_bytes(addr_log[i].dns, 4),
        };
        mp_obj_list_append(list, mp_obj_new_tuple(5, t));
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_addr_obj, zw_addr);

// stats() -> (setters, refused, scan_starts, scan_reads, scan_cancels,
// staged_wiped, key_bytes_wiped)
static mp_obj_t zw_stats(void) {
    znw_stats_t s = znw_stats();
    mp_obj_t t[7] = {
        mp_obj_new_int_from_uint(s.setters), mp_obj_new_int_from_uint(s.refused),
        mp_obj_new_int_from_uint(s.scan_starts), mp_obj_new_int_from_uint(s.scan_reads),
        mp_obj_new_int_from_uint(s.scan_cancels), mp_obj_new_int_from_uint(s.staged_wiped),
        mp_obj_new_int_from_uint(s.key_bytes_wiped),
    };
    return mp_obj_new_tuple(7, t);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_stats_obj, zw_stats);

// scan_stats() -> (requests, refused, starts, activations, deactivations,
// ends, cancels, driver calls)
static mp_obj_t zw_scan_stats(void) {
    zn_scansvc_stats_t s = zn_scansvc_stats();
    mp_obj_t t[8] = {
        mp_obj_new_int_from_uint(s.requests), mp_obj_new_int_from_uint(s.refused),
        mp_obj_new_int_from_uint(s.starts), mp_obj_new_int_from_uint(ups),
        mp_obj_new_int_from_uint(downs), mp_obj_new_int_from_uint(s.ends),
        mp_obj_new_int_from_uint(s.cancels), mp_obj_new_int_from_uint((uint32_t)drv_st.driver_calls),
    };
    return mp_obj_new_tuple(8, t);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_scan_stats_obj, zw_scan_stats);

static mp_obj_t zw_station_active(void) {
    return mp_obj_new_bool(drv_st.active);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zw_station_active_obj, zw_station_active);

static const mp_rom_map_elem_t zw_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__znwtest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zw_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_scan_uninit), MP_ROM_PTR(&zw_scan_uninit_obj) },
    { MP_ROM_QSTR(MP_QSTR_clock), MP_ROM_PTR(&zw_clock_obj) },
    { MP_ROM_QSTR(MP_QSTR_step), MP_ROM_PTR(&zw_step_obj) },
    { MP_ROM_QSTR(MP_QSTR_heard), MP_ROM_PTR(&zw_heard_obj) },
    { MP_ROM_QSTR(MP_QSTR_complete), MP_ROM_PTR(&zw_complete_obj) },
    { MP_ROM_QSTR(MP_QSTR_lose), MP_ROM_PTR(&zw_lose_obj) },
    { MP_ROM_QSTR(MP_QSTR_stopped), MP_ROM_PTR(&zw_stopped_obj) },
    { MP_ROM_QSTR(MP_QSTR_vm_reset), MP_ROM_PTR(&zw_vm_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_addr_rc), MP_ROM_PTR(&zw_addr_rc_obj) },
    { MP_ROM_QSTR(MP_QSTR_addr), MP_ROM_PTR(&zw_addr_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zw_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_scan_stats), MP_ROM_PTR(&zw_scan_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_station_active), MP_ROM_PTR(&zw_station_active_obj) },
};
static MP_DEFINE_CONST_DICT(zw_globals, zw_globals_table);

const mp_obj_module_t zw_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zw_globals,
};

MP_REGISTER_MODULE(MP_QSTR__znwtest, zw_module);

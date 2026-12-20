// SPDX-License-Identifier: Apache-2.0
//
// N80 copy of the N52 `_znrtest` binding (test/native/radio/usermod/znrtest.c)
// with soft_reset() and new_vm() added for the lifecycle cases.
//
// `_znrtest`: plays the runtime and core 0 around firmware/runtime/
// znet_radio.c on the unix port. It binds an instance to the thread as
// dispatch() does on the badge, keeps the operation callback roots, delivers
// operation events, and connects the service table to the Rust bridge
// (radio_bridge.rs). Single threaded, so the port locks are no-ops.

#include <string.h>

#include "py/runtime.h"

#include "modznet.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"
#include "znet_radio.h"

// ---- the Rust bridge --------------------------------------------------------
int zrb_claim(uint8_t slot, uint32_t generation, int takeover, znr_grant_t *out, int *fresh);
int zrb_release(const znr_grant_t *g);
int zrb_switch(const znr_grant_t *g, const znr_target_t *t);
int zrb_configure(const znr_grant_t *g, const znr_config_t *c);
int zrb_clients(const znr_grant_t *g, uint8_t (*macs)[6], uint32_t cap);
void zrb_capabilities(znr_caps_t *out);
int zrb_holder(znr_grant_t *out);
void zrb_owner_stopped(uint8_t slot, uint32_t generation);
void zrb_force_stop(uint8_t cause);
void zrb_reset(void);
void zrb_world(void);
void zrb_set(uint32_t knob, uint32_t value);
int zrb_scan_begin(void);
void zrb_event(uint32_t kind, int32_t delta);
void zrb_advance(uint32_t ms);
uint32_t zrb_log(uint8_t *buf, uint32_t cap, int clear);
uint32_t zrb_get(uint32_t what);

static int s_claim(void *c, uint8_t slot, uint32_t gen, int takeover, znr_grant_t *out, int *fresh) {
    (void)c;
    return zrb_claim(slot, gen, takeover, out, fresh);
}
static int s_release(void *c, const znr_grant_t *g) {
    (void)c;
    return zrb_release(g);
}
static int s_switch(void *c, const znr_grant_t *g, const znr_target_t *t) {
    (void)c;
    return zrb_switch(g, t);
}
static int s_configure(void *c, const znr_grant_t *g, const znr_config_t *cfg) {
    (void)c;
    return zrb_configure(g, cfg);
}
static int s_clients(void *c, const znr_grant_t *g, uint8_t macs[][6], uint32_t cap) {
    (void)c;
    return zrb_clients(g, macs, cap);
}
static void s_caps(void *c, znr_caps_t *out) {
    (void)c;
    zrb_capabilities(out);
}
static int s_holder(void *c, znr_grant_t *out) {
    (void)c;
    return zrb_holder(out);
}
static void s_owner_stopped(void *c, uint8_t slot, uint32_t gen) {
    (void)c;
    zrb_owner_stopped(slot, gen);
}
static void s_force_stop(void *c, uint8_t cause) {
    (void)c;
    zrb_force_stop(cause);
}
static void s_reset(void *c) {
    (void)c;
    zrb_reset();
}

static const znr_service_t service = {
    s_claim, s_release, s_switch, s_configure, s_clients, s_caps, s_holder, s_owner_stopped, s_force_stop, s_reset,
};

// ---- the runtime ----------------------------------------------------------------
static bool bound;
static uint8_t bound_slot;
static uint32_t bound_generation;
static bool installed;
static uint32_t fail_in;
static uint32_t reboots_port;
static uint32_t tap_count;

MP_REGISTER_ROOT_POINTER(mp_obj_t znrtest_roots[ZO_SLOTS * ZO_PER_SLOT]);
MP_REGISTER_ROOT_POINTER(mp_obj_t znrtest_ctx[ZO_SLOTS]);

uint32_t zo_port_lock(void) {
    return 0;
}
void zo_port_unlock(uint32_t state) {
    (void)state;
}
uint32_t zno_port_lock(void) {
    return 0;
}
void zno_port_unlock(uint32_t state) {
    (void)state;
}

void znr_port_reboot(void) {
    reboots_port++;
}

#define TAPS 64
static struct {
    uint8_t mode, phase, cause, dhcp;
    uint32_t epoch, sequence;
    int32_t error;
} taps[TAPS];
void znrtest_tap(const zn_link_snapshot_t *s, zn_status_t error) {
    if (tap_count < TAPS) {
        taps[tap_count].mode = s->mode;
        taps[tap_count].phase = s->phase;
        taps[tap_count].cause = s->cause;
        taps[tap_count].dhcp = s->dhcp;
        taps[tap_count].epoch = s->interface_epoch;
        taps[tap_count].sequence = s->sequence;
        taps[tap_count].error = error;
    }
    tap_count++;
}

// published(clear=True) -> [(mode, phase, cause, epoch, sequence, error)]
static mp_obj_t zt_published(size_t n_args, const mp_obj_t *args) {
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (uint32_t i = 0; i < tap_count && i < TAPS; ++i) {
        mp_obj_t v[6] = {MP_OBJ_NEW_SMALL_INT(taps[i].mode), MP_OBJ_NEW_SMALL_INT(taps[i].phase),
            MP_OBJ_NEW_SMALL_INT(taps[i].cause), mp_obj_new_int_from_uint(taps[i].epoch),
            mp_obj_new_int_from_uint(taps[i].sequence), MP_OBJ_NEW_SMALL_INT(taps[i].error)};
        mp_obj_list_append(list, mp_obj_new_tuple(6, v));
    }
    if (n_args == 0 || mp_obj_is_true(args[0])) {
        tap_count = 0;
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_published_obj, 0, 1, zt_published);

void znrtest_before_object(void) {
    if (fail_in != 0 && --fail_in == 0) {
        mp_raise_type(&mp_type_MemoryError);
    }
}

void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    if (!bound) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance on this thread"));
    }
    *slot = bound_slot;
    *generation = bound_generation;
}

mp_obj_t *zi_port_roots(uint8_t slot) {
    return &MP_STATE_VM(znrtest_roots)[slot * ZO_PER_SLOT];
}

static uint8_t slot_arg(mp_obj_t o) {
    mp_int_t s = mp_obj_get_int(o);
    if (s < 0 || s >= ZO_SLOTS) {
        mp_raise_ValueError(MP_ERROR_TEXT("slot"));
    }
    return (uint8_t)s;
}

static uint32_t u32(mp_obj_t o) {
    return (uint32_t)mp_obj_get_int_truncated(o);
}

static void clear_roots(uint8_t slot) {
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        zi_port_roots(slot)[i] = MP_OBJ_NULL;
    }
}

// reset(bind=True): a new VM, as the badge starts one. Fresh world, the
// service bound (or not), no claim, nothing published.
static mp_obj_t zt_reset(size_t n_args, const mp_obj_t *args) {
    if (!installed) {
        zno_install();
        installed = true;
    }
    (void)zo_shutdown();
    zo_reset();
    zno_reset();
    znb_reset();
    for (uint8_t s = 0; s < ZO_SLOTS; ++s) {
        clear_roots(s);
        MP_STATE_VM(znrtest_ctx)[s] = MP_OBJ_NULL;
    }
    bound = false;
    fail_in = 0;
    reboots_port = 0;
    tap_count = 0;
    zrb_world();
    znr_bind(n_args == 0 || mp_obj_is_true(args[0]) ? &service : NULL, NULL);
    // Counters and the cached snapshot start from zero, with no service call.
    znr_bind(NULL, NULL);
    znr_reset();
    znr_bind(n_args == 0 || mp_obj_is_true(args[0]) ? &service : NULL, NULL);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_reset_obj, 0, 1, zt_reset);

static mp_obj_t zt_launch(mp_obj_t slot_in, mp_obj_t gen_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(slot), mp_obj_new_int_from_uint(u32(gen_in))};
    MP_STATE_VM(znrtest_ctx)[slot] = mp_obj_new_tuple(2, items);
    return MP_STATE_VM(znrtest_ctx)[slot];
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_launch_obj, zt_launch);

static mp_obj_t zt_call(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t fn) {
    uint8_t slot = slot_arg(slot_in);
    bound = true;
    bound_slot = slot;
    bound_generation = u32(gen_in);
    mp_obj_t r = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        r = mp_call_function_1(fn, MP_STATE_VM(znrtest_ctx)[slot]);
        nlr_pop();
    } else {
        bound = false;
        nlr_jump(nlr.ret_val);
    }
    bound = false;
    return r;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zt_call_obj, zt_call);

static mp_obj_t zt_dispatch(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_int_t ran = 0;
    uint32_t generation, handle;
    while (zo_next_ready(slot, 0, &generation, &handle)) {
        uint8_t kind;
        if (zo_deliver(handle, slot, generation, 0, &kind) != ZO_OK) {
            continue;
        }
        mp_obj_t callback = zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)];
        if (callback == MP_OBJ_NULL) {
            continue;
        }
        bound = true;
        bound_slot = slot;
        bound_generation = generation;
        mp_obj_t args[2] = {MP_STATE_VM(znrtest_ctx)[slot], mp_obj_new_int_from_uint(handle)};
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {
            mp_call_function_n_kw(callback, 2, 0, args);
            nlr_pop();
        } else {
            bound = false;
            nlr_jump(nlr.ret_val);
        }
        bound = false;
        ran++;
    }
    return MP_OBJ_NEW_SMALL_INT(ran);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_dispatch_obj, zt_dispatch);

// stop(slot, generation): a Stop's teardown beside zo_stop_slot: operations
// closed, roots cleared and the radio told the owner stopped.
static mp_obj_t zt_stop(mp_obj_t slot_in, mp_obj_t gen_in) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t n = zo_stop_slot(slot);
    clear_roots(slot);
    MP_STATE_VM(znrtest_ctx)[slot] = MP_OBJ_NULL;
    znr_owner_stopped(slot, u32(gen_in));
    return mp_obj_new_int_from_uint(n);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_stop_obj, zt_stop);

// vm_reset(): znr_reset() alone, as the N52 test model had it. Not used by the
// lifecycle cases, and no production path calls it either.
static mp_obj_t zt_vm_reset(void) {
    znr_reset();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_vm_reset_obj, zt_vm_reset);

// soft_reset(): a model of the intended end of a VM, not a production sequence.
// The runtime's zeniba_soft_reset_begin() calls zo_shutdown() only, so the
// operation handles of the old VM go stale there. No production path calls
// znr_reset(): the N45 patch calls znb_reset(), which does not reach the radio.
// The znr_reset() below is the harness standing in for the radio hook.
static mp_obj_t zt_soft_reset(void) {
    (void)zo_shutdown();
    znr_reset();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_soft_reset_obj, zt_soft_reset);

// new_vm(): the start of the next VM. zeniba_runtime.c init() calls zo_reset(),
// which reopens the operation table that soft_reset() closed.
static mp_obj_t zt_new_vm(void) {
    zo_reset();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_new_vm_obj, zt_new_vm);

static mp_obj_t zt_force_stop(mp_obj_t cause) {
    znr_force_stop((uint8_t)mp_obj_get_int(cause));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_force_stop_obj, zt_force_stop);

static mp_obj_t zt_holder(void) {
    znr_grant_t g;
    if (!znr_holder(&g)) {
        return mp_const_none;
    }
    mp_obj_t items[4] = {MP_OBJ_NEW_SMALL_INT(g.slot), mp_obj_new_int_from_uint(g.generation),
                         mp_obj_new_int_from_uint(g.sequence), mp_obj_new_bool(g.takeover)};
    return mp_obj_new_tuple(4, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_holder_obj, zt_holder);

static mp_obj_t zt_fail(mp_obj_t n) {
    fail_in = u32(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_fail_obj, zt_fail);

static mp_obj_t zt_set(mp_obj_t knob, mp_obj_t value) {
    zrb_set(u32(knob), u32(value));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_set_obj, zt_set);

static mp_obj_t zt_scan_begin(void) {
    return mp_obj_new_bool(zrb_scan_begin());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_scan_begin_obj, zt_scan_begin);

static mp_obj_t zt_event(mp_obj_t kind, mp_obj_t delta) {
    zrb_event(u32(kind), (int32_t)mp_obj_get_int(delta));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_event_obj, zt_event);

static mp_obj_t zt_advance(mp_obj_t ms) {
    zrb_advance(u32(ms));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_advance_obj, zt_advance);

// log(clear=True) -> the driver actions since the last clear, in order.
static mp_obj_t zt_log(size_t n_args, const mp_obj_t *args) {
    uint8_t buf[512];
    uint32_t n = zrb_log(buf, sizeof(buf), n_args == 0 || mp_obj_is_true(args[0]));
    return mp_obj_new_str((const char *)buf, n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_log_obj, 0, 1, zt_log);

static mp_obj_t zt_get(mp_obj_t what) {
    return mp_obj_new_int_from_uint(zrb_get(u32(what)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_get_obj, zt_get);

// stats() -> (claims, rollbacks, switches, refused, wiped, publishes,
// reboots requested, owner stops, force stops, resets, port reboots)
static mp_obj_t zt_stats(void) {
    znr_stats_t s = znr_stats();
    mp_obj_t items[11] = {
        mp_obj_new_int_from_uint(s.claims), mp_obj_new_int_from_uint(s.claim_rollbacks),
        mp_obj_new_int_from_uint(s.switches), mp_obj_new_int_from_uint(s.refused),
        mp_obj_new_int_from_uint(s.wiped), mp_obj_new_int_from_uint(s.publishes),
        mp_obj_new_int_from_uint(s.reboots), mp_obj_new_int_from_uint(s.owner_stops),
        mp_obj_new_int_from_uint(s.force_stops), mp_obj_new_int_from_uint(s.resets),
        mp_obj_new_int_from_uint(reboots_port),
    };
    return mp_obj_new_tuple(11, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_stats_obj, zt_stats);

static const mp_rom_map_elem_t zt_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__znrtest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zt_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch), MP_ROM_PTR(&zt_launch_obj) },
    { MP_ROM_QSTR(MP_QSTR_call), MP_ROM_PTR(&zt_call_obj) },
    { MP_ROM_QSTR(MP_QSTR_dispatch), MP_ROM_PTR(&zt_dispatch_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zt_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_vm_reset), MP_ROM_PTR(&zt_vm_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_soft_reset), MP_ROM_PTR(&zt_soft_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_new_vm), MP_ROM_PTR(&zt_new_vm_obj) },
    { MP_ROM_QSTR(MP_QSTR_force_stop), MP_ROM_PTR(&zt_force_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_holder), MP_ROM_PTR(&zt_holder_obj) },
    { MP_ROM_QSTR(MP_QSTR_fail), MP_ROM_PTR(&zt_fail_obj) },
    { MP_ROM_QSTR(MP_QSTR_set), MP_ROM_PTR(&zt_set_obj) },
    { MP_ROM_QSTR(MP_QSTR_scan_begin), MP_ROM_PTR(&zt_scan_begin_obj) },
    { MP_ROM_QSTR(MP_QSTR_event), MP_ROM_PTR(&zt_event_obj) },
    { MP_ROM_QSTR(MP_QSTR_advance), MP_ROM_PTR(&zt_advance_obj) },
    { MP_ROM_QSTR(MP_QSTR_log), MP_ROM_PTR(&zt_log_obj) },
    { MP_ROM_QSTR(MP_QSTR_get), MP_ROM_PTR(&zt_get_obj) },
    { MP_ROM_QSTR(MP_QSTR_published), MP_ROM_PTR(&zt_published_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zt_stats_obj) },
};
static MP_DEFINE_CONST_DICT(zt_globals, zt_globals_table);

const mp_obj_module_t zt_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zt_globals,
};

MP_REGISTER_MODULE(MP_QSTR__znrtest, zt_module);

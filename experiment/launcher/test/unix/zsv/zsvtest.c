// SPDX-License-Identifier: Apache-2.0
//
// `_zsv`: the Rust supervisor on the unix port, for the U01 shell fixtures.
// Each function is one zeniba_sv_* call from zeniba_supervisor.h, the same
// calls zeniba_runtime.c makes, so the shell is driven against the real
// slot reservation, generations, ownership, stop rules, Home latch, the
// launch_pending() rule that gates registration after run(), and the owner,
// queued and resume queries the shell's seams use.

#include "py/runtime.h"

#include "zeniba_supervisor.h"

// The host build of the no_std library keeps core's reference to the
// unwinder's personality routine, which runtime-host-abi drops with
// --gc-sections. The library is built with panic = "abort", so nothing
// unwinds and this is never called.
void rust_eh_personality(void);
void rust_eh_personality(void) {
}

static mp_obj_t u32(uint32_t v) {
    return mp_obj_new_int_from_uint(v);
}

static mp_obj_t zsv_reset(void) {
    zeniba_sv_reset();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zsv_reset_obj, zsv_reset);

// launch_foreground(app) -> (rc, generation)
static mp_obj_t zsv_launch_foreground(mp_obj_t app) {
    uint32_t g = 0;
    int32_t rc = zeniba_sv_launch_foreground(mp_obj_get_int(app), &g);
    mp_obj_t t[2] = {MP_OBJ_NEW_SMALL_INT(rc), u32(g)};
    return mp_obj_new_tuple(2, t);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zsv_launch_foreground_obj, zsv_launch_foreground);

// spawn_worker(requester_slot, requester_generation, app) -> (rc, generation)
static mp_obj_t zsv_spawn_worker(mp_obj_t rs, mp_obj_t rg, mp_obj_t app) {
    uint32_t g = 0;
    int32_t rc = zeniba_sv_spawn_worker(mp_obj_get_int(rs), mp_obj_get_int_truncated(rg), mp_obj_get_int(app), &g);
    mp_obj_t t[2] = {MP_OBJ_NEW_SMALL_INT(rc), u32(g)};
    return mp_obj_new_tuple(2, t);
}
static MP_DEFINE_CONST_FUN_OBJ_3(zsv_spawn_worker_obj, zsv_spawn_worker);

// stop(requester_slot, requester_generation, slot, generation) -> rc
static mp_obj_t zsv_stop(size_t n, const mp_obj_t *a) {
    (void)n;
    return MP_OBJ_NEW_SMALL_INT(zeniba_sv_stop(mp_obj_get_int(a[0]), mp_obj_get_int_truncated(a[1]),
        mp_obj_get_int(a[2]), mp_obj_get_int_truncated(a[3])));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zsv_stop_obj, 4, 4, zsv_stop);

// post_event(slot, generation, kind, arg) -> rc
static mp_obj_t zsv_post_event(size_t n, const mp_obj_t *a) {
    (void)n;
    return MP_OBJ_NEW_SMALL_INT(zeniba_sv_post_event(mp_obj_get_int(a[0]), mp_obj_get_int_truncated(a[1]),
        (uint16_t)mp_obj_get_int(a[2]), mp_obj_get_int_truncated(a[3])));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zsv_post_event_obj, 4, 4, zsv_post_event);

// next_command(slot) -> None or (kind, slot, event_kind, generation, seq, arg)
static mp_obj_t zsv_next_command(mp_obj_t slot) {
    zeniba_command_t c;
    int32_t rc = zeniba_sv_next_command(mp_obj_get_int(slot), &c);
    if (rc != 1) {
        return mp_const_none;
    }
    mp_obj_t t[6] = {MP_OBJ_NEW_SMALL_INT(c.kind), MP_OBJ_NEW_SMALL_INT(c.slot), MP_OBJ_NEW_SMALL_INT(c.event_kind),
                     u32(c.generation), u32(c.seq), u32(c.arg)};
    return mp_obj_new_tuple(6, t);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zsv_next_command_obj, zsv_next_command);

// acknowledge(kind, slot, status, generation, seq, detail) -> rc
static mp_obj_t zsv_acknowledge(size_t n, const mp_obj_t *a) {
    (void)n;
    zeniba_ack_t ack = {
        .kind = (uint8_t)mp_obj_get_int(a[0]), .slot = (uint8_t)mp_obj_get_int(a[1]),
        .status = (uint8_t)mp_obj_get_int(a[2]), .reserved = 0,
        .generation = mp_obj_get_int_truncated(a[3]), .seq = mp_obj_get_int_truncated(a[4]),
        .detail = mp_obj_get_int_truncated(a[5]),
    };
    return MP_OBJ_NEW_SMALL_INT(zeniba_sv_acknowledge(&ack));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zsv_acknowledge_obj, 6, 6, zsv_acknowledge);

// take_notice() -> None or (kind, slot, generation, reason, detail)
static mp_obj_t zsv_take_notice(void) {
    zeniba_notice_t nt;
    if (zeniba_sv_take_notice(&nt) != 1) {
        return mp_const_none;
    }
    mp_obj_t t[5] = {MP_OBJ_NEW_SMALL_INT(nt.kind), MP_OBJ_NEW_SMALL_INT(nt.slot), u32(nt.generation),
                     MP_OBJ_NEW_SMALL_INT(nt.reason), u32(nt.detail)};
    return mp_obj_new_tuple(5, t);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zsv_take_notice_obj, zsv_take_notice);

static mp_obj_t zsv_occupant(mp_obj_t slot) {
    return u32(zeniba_sv_occupant(mp_obj_get_int(slot)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zsv_occupant_obj, zsv_occupant);

static mp_obj_t zsv_phase(mp_obj_t slot) {
    return MP_OBJ_NEW_SMALL_INT(zeniba_sv_phase(mp_obj_get_int(slot)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zsv_phase_obj, zsv_phase);

static mp_obj_t zsv_owner(mp_obj_t slot) {
    return u32(zeniba_sv_owner(mp_obj_get_int(slot)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zsv_owner_obj, zsv_owner);

static mp_obj_t zsv_queued(mp_obj_t slot) {
    return MP_OBJ_NEW_SMALL_INT(zeniba_sv_queued(mp_obj_get_int(slot)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zsv_queued_obj, zsv_queued);

static mp_obj_t zsv_resume_foreground(void) {
    return mp_obj_new_bool(zeniba_sv_resume_foreground() != 0);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zsv_resume_foreground_obj, zsv_resume_foreground);

static mp_obj_t zsv_launch_pending(void) {
    return mp_obj_new_bool(zeniba_sv_launch_pending() != 0);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zsv_launch_pending_obj, zsv_launch_pending);

static mp_obj_t zsv_press_home(void) {
    zeniba_sv_press_home();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zsv_press_home_obj, zsv_press_home);

static mp_obj_t zsv_take_home(void) {
    uint32_t g = 0;
    if (zeniba_sv_take_home(&g) != 1) {
        return mp_const_none;
    }
    return u32(g);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zsv_take_home_obj, zsv_take_home);

static mp_obj_t zsv_notices_dropped(void) {
    return u32(zeniba_sv_notices_dropped());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zsv_notices_dropped_obj, zsv_notices_dropped);

static const mp_rom_map_elem_t zsv_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zsv) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zsv_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch_foreground), MP_ROM_PTR(&zsv_launch_foreground_obj) },
    { MP_ROM_QSTR(MP_QSTR_spawn_worker), MP_ROM_PTR(&zsv_spawn_worker_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zsv_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_post_event), MP_ROM_PTR(&zsv_post_event_obj) },
    { MP_ROM_QSTR(MP_QSTR_next_command), MP_ROM_PTR(&zsv_next_command_obj) },
    { MP_ROM_QSTR(MP_QSTR_acknowledge), MP_ROM_PTR(&zsv_acknowledge_obj) },
    { MP_ROM_QSTR(MP_QSTR_take_notice), MP_ROM_PTR(&zsv_take_notice_obj) },
    { MP_ROM_QSTR(MP_QSTR_occupant), MP_ROM_PTR(&zsv_occupant_obj) },
    { MP_ROM_QSTR(MP_QSTR_phase), MP_ROM_PTR(&zsv_phase_obj) },
    { MP_ROM_QSTR(MP_QSTR_owner), MP_ROM_PTR(&zsv_owner_obj) },
    { MP_ROM_QSTR(MP_QSTR_queued), MP_ROM_PTR(&zsv_queued_obj) },
    { MP_ROM_QSTR(MP_QSTR_resume_foreground), MP_ROM_PTR(&zsv_resume_foreground_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch_pending), MP_ROM_PTR(&zsv_launch_pending_obj) },
    { MP_ROM_QSTR(MP_QSTR_press_home), MP_ROM_PTR(&zsv_press_home_obj) },
    { MP_ROM_QSTR(MP_QSTR_take_home), MP_ROM_PTR(&zsv_take_home_obj) },
    { MP_ROM_QSTR(MP_QSTR_notices_dropped), MP_ROM_PTR(&zsv_notices_dropped_obj) },
};
static MP_DEFINE_CONST_DICT(zsv_globals, zsv_globals_table);

const mp_obj_module_t zsv_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zsv_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zsv, zsv_module);

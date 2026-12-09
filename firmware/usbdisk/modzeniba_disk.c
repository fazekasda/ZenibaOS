// SPDX-License-Identifier: Apache-2.0
//
// `_zeniba_disk`: exclusive USB disk mode (task S05). zeniba_disk.h holds
// the ownership rules; this file binds them and supplies the badge's port
// hooks. zeniba_disk.py is the Python interface the boot, the launcher and
// recovery use.
//
//   FIRMWARE, EXPORTED, EJECTED      ownership states
//   state()            the current state
//   disk_boot()        this boot was entered as disk mode (double-tap RESET
//                      or request())
//   host_owns()        state() is not FIRMWARE
//   export()           0, or a negative zd_status_t refusal; see zeniba_disk.h
//   status_text(st)    the refusal's text
//   firmware_access(offset, len)   the rp2.Flash gate, for tests and audits
//   request()          sets the disk-boot flag and resets; does not return
//   stats()            dict of zd_stats_t
//
// rp2.enable_msc() calls zeniba_disk_enable_msc() below, so the vendor
// entry point obeys the same rules: it raises OSError unless export()
// succeeds.
//
// Built with ZD_DEVICE=1 for the badge. Without it (the unix port fixtures)
// the hooks that read hardware are simulated and _sim() sets them; the VFS
// check is the same code on both.

#include <string.h>

#include "py/obj.h"
#include "py/runtime.h"
#include "extmod/vfs.h"
#include "extmod/vfs_fat.h"

#include "zeniba_disk.h"

// ---- port hooks ----

bool zd_port_fat_mounted(void) {
    #if MICROPY_VFS_FAT
    for (mp_vfs_mount_t *vfs = MP_STATE_VM(vfs_mount_table); vfs != NULL; vfs = vfs->next) {
        if (mp_obj_is_type(vfs->obj, &mp_fat_vfs_type)) {
            return true;
        }
    }
    #endif
    return false;
}

#if ZD_DEVICE

#include "hardware/watchdog.h"
#include "pico/stdlib.h"
#include "mp_usbd.h"

// tufty2350/modules/c/powman: set by its constructor powman_startup() when
// RESET was pressed twice within POWMAN_DOUBLE_RESET_TIMEOUT_MS, or after
// powman_reset_into_msc() set the flag and reset through the watchdog.
extern bool powman_wake_with_doubletap;
extern void powman_reset_into_msc(void);
// The Rust supervisor (zeniba_supervisor.h): the occupant's generation, 0
// when the slot is free.
extern uint32_t zeniba_sv_occupant(uint8_t slot);
#if MICROPY_PY_NETWORK_CYW43
// cyw43-driver: NULL until cyw43_ensure_up() powers the chip through WL_ON.
extern void (*cyw43_poll)(void);
#endif

bool zd_port_disk_boot(void) {
    return powman_wake_with_doubletap;
}

bool zd_port_guests_idle(void) {
    return zeniba_sv_occupant(0) == 0 && zeniba_sv_occupant(1) == 0;
}

bool zd_port_radio_off(void) {
    #if MICROPY_PY_NETWORK_CYW43
    return cyw43_poll == NULL;
    #else
    return true;
    #endif
}

void zd_port_usb_start(void) {
    // As the vendor rp2.enable_msc() did: USB may not be up during the boot
    // scripts, and a second call does nothing.
    mp_usbd_init();
}

void zd_port_reboot(uint32_t delay_ms) {
    // A watchdog reset with the double-tap flag clear boots normally.
    watchdog_reboot(0, SRAM_END, delay_ms);
}

void zd_port_reboot_to_disk(void) {
    powman_reset_into_msc();
}

#else  // host simulation for the unix port fixtures

static struct {
    bool disk_boot, guests_idle, radio_off;
    uint32_t usb_starts, reboots, reboot_delay_ms, disk_requests;
} sim = { false, true, true, 0, 0, 0, 0 };

bool zd_port_disk_boot(void) {
    return sim.disk_boot;
}

bool zd_port_guests_idle(void) {
    return sim.guests_idle;
}

bool zd_port_radio_off(void) {
    return sim.radio_off;
}

void zd_port_usb_start(void) {
    sim.usb_starts++;
}

void zd_port_reboot(uint32_t delay_ms) {
    sim.reboots++;
    sim.reboot_delay_ms = delay_ms;
}

void zd_port_reboot_to_disk(void) {
    sim.disk_requests++;
    mp_raise_type_arg(&mp_type_SystemExit, MP_OBJ_NEW_QSTR(MP_QSTR_request));
}

// _sim(disk_boot, guests_idle, radio_off): sets the hooks and starts a new
// boot (state FIRMWARE, statistics cleared), as a reset would.
static mp_obj_t zdm_sim(mp_obj_t disk_boot, mp_obj_t guests_idle, mp_obj_t radio_off) {
    sim.disk_boot = mp_obj_is_true(disk_boot);
    sim.guests_idle = mp_obj_is_true(guests_idle);
    sim.radio_off = mp_obj_is_true(radio_off);
    sim.usb_starts = sim.reboots = sim.reboot_delay_ms = sim.disk_requests = 0;
    zd_reset_for_test();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zdm_sim_obj, zdm_sim);

// _sim_log(): (usb_starts, reboots, reboot_delay_ms, disk_requests)
static mp_obj_t zdm_sim_log(void) {
    mp_obj_t t[4] = {
        mp_obj_new_int_from_uint(sim.usb_starts), mp_obj_new_int_from_uint(sim.reboots),
        mp_obj_new_int_from_uint(sim.reboot_delay_ms), mp_obj_new_int_from_uint(sim.disk_requests),
    };
    return mp_obj_new_tuple(4, t);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zdm_sim_log_obj, zdm_sim_log);

// _sim_eject(): what the MSC START STOP UNIT callback does on an eject.
static mp_obj_t zdm_sim_eject(void) {
    zd_note_eject();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zdm_sim_eject_obj, zdm_sim_eject);

// _sim_enable_msc(): rp2.enable_msc(), which the unix port does not have.
mp_obj_t zeniba_disk_enable_msc(void);
static MP_DEFINE_CONST_FUN_OBJ_0(zdm_sim_enable_msc_obj, zeniba_disk_enable_msc);

#endif

// ---- bindings ----

static mp_obj_t zdm_state(void) {
    return MP_OBJ_NEW_SMALL_INT(zd_state());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zdm_state_obj, zdm_state);

static mp_obj_t zdm_disk_boot(void) {
    return mp_obj_new_bool(zd_disk_boot());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zdm_disk_boot_obj, zdm_disk_boot);

static mp_obj_t zdm_host_owns(void) {
    return mp_obj_new_bool(zd_host_owns());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zdm_host_owns_obj, zdm_host_owns);

static mp_obj_t zdm_export(void) {
    return MP_OBJ_NEW_SMALL_INT(zd_export());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zdm_export_obj, zdm_export);

static mp_obj_t zdm_status_text(mp_obj_t st) {
    const char *s = zd_status_text((zd_status_t)mp_obj_get_int(st));
    return mp_obj_new_str(s, strlen(s));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zdm_status_text_obj, zdm_status_text);

static mp_obj_t zdm_firmware_access(mp_obj_t offset, mp_obj_t len) {
    return mp_obj_new_bool(zd_firmware_access(mp_obj_get_int_truncated(offset), mp_obj_get_int_truncated(len)));
}
static MP_DEFINE_CONST_FUN_OBJ_2(zdm_firmware_access_obj, zdm_firmware_access);

static mp_obj_t zdm_request(void) {
    zd_port_reboot_to_disk();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zdm_request_obj, zdm_request);

static void put(mp_obj_t d, const char *key, uint32_t v) {
    mp_obj_dict_store(d, mp_obj_new_str(key, strlen(key)), mp_obj_new_int_from_uint(v));
}

static mp_obj_t zdm_stats(void) {
    zd_stats_t s;
    zd_get_stats(&s);
    mp_obj_t d = mp_obj_new_dict(12);
    put(d, "exports", s.exports);
    put(d, "export_refused", s.export_refused);
    put(d, "last_refusal", s.last_refusal);
    put(d, "firmware_refused", s.firmware_refused);
    put(d, "msc_reads", s.msc_reads);
    put(d, "msc_writes", s.msc_writes);
    put(d, "msc_not_ready", s.msc_not_ready);
    put(d, "msc_range", s.msc_range);
    put(d, "msc_syncs", s.msc_syncs);
    put(d, "ejects", s.ejects);
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zdm_stats_obj, zdm_stats);

// rp2.enable_msc() in the S05 image (see the S05 modrp2.c patch).
mp_obj_t zeniba_disk_enable_msc(void);
mp_obj_t zeniba_disk_enable_msc(void) {
    bool already = zd_state() == ZD_EXPORTED;
    zd_status_t st = zd_export();
    if (st != ZD_OK) {
        mp_raise_msg_varg(&mp_type_OSError, MP_ERROR_TEXT("USB disk mode refused: %s"), zd_status_text(st));
    }
    return already ? mp_const_none : mp_const_true;
}

static const mp_rom_map_elem_t zdm_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zeniba_disk) },
    { MP_ROM_QSTR(MP_QSTR_FIRMWARE), MP_ROM_INT(ZD_FIRMWARE) },
    { MP_ROM_QSTR(MP_QSTR_EXPORTED), MP_ROM_INT(ZD_EXPORTED) },
    { MP_ROM_QSTR(MP_QSTR_EJECTED), MP_ROM_INT(ZD_EJECTED) },
    { MP_ROM_QSTR(MP_QSTR_EJECT_REBOOT_MS), MP_ROM_INT(ZD_EJECT_REBOOT_MS) },
    { MP_ROM_QSTR(MP_QSTR_state), MP_ROM_PTR(&zdm_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_disk_boot), MP_ROM_PTR(&zdm_disk_boot_obj) },
    { MP_ROM_QSTR(MP_QSTR_host_owns), MP_ROM_PTR(&zdm_host_owns_obj) },
    { MP_ROM_QSTR(MP_QSTR_export), MP_ROM_PTR(&zdm_export_obj) },
    { MP_ROM_QSTR(MP_QSTR_status_text), MP_ROM_PTR(&zdm_status_text_obj) },
    { MP_ROM_QSTR(MP_QSTR_firmware_access), MP_ROM_PTR(&zdm_firmware_access_obj) },
    { MP_ROM_QSTR(MP_QSTR_request), MP_ROM_PTR(&zdm_request_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zdm_stats_obj) },
    #if !ZD_DEVICE
    { MP_ROM_QSTR(MP_QSTR__sim), MP_ROM_PTR(&zdm_sim_obj) },
    { MP_ROM_QSTR(MP_QSTR__sim_log), MP_ROM_PTR(&zdm_sim_log_obj) },
    { MP_ROM_QSTR(MP_QSTR__sim_eject), MP_ROM_PTR(&zdm_sim_eject_obj) },
    { MP_ROM_QSTR(MP_QSTR__sim_enable_msc), MP_ROM_PTR(&zdm_sim_enable_msc_obj) },
    #endif
};
static MP_DEFINE_CONST_DICT(zdm_globals, zdm_globals_table);

const mp_obj_module_t zeniba_disk_user_cmodule = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zdm_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zeniba_disk, zeniba_disk_user_cmodule);

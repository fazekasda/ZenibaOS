// SPDX-License-Identifier: Apache-2.0
//
// `_zeniba_flash`: read-only view of the flash service (task S02) for the
// boot filesystem mount and the bench. It exposes the layout and the
// service statistics. It deliberately has no raw write: Python writes flash
// through the mounted filesystems, which reach the service through
// rp2.Flash.
//
//   partitions()   ((name, offset, bytes, writable), ...) in flash order
//   stats()        dict of zf_stats_t
//   reset_stats()  clears them and returns the dict they held at that instant
//   PUBLIC_OFFSET, PUBLIC_BYTES, PRIVATE_OFFSET, PRIVATE_BYTES,
//   STORAGE_OFFSET, STORAGE_BYTES, SECTOR_BYTES   layout constants

#include <string.h>

#include "py/obj.h"
#include "py/runtime.h"

#include "zeniba_flash.h"

static mp_obj_t zfm_partitions(void) {
    mp_obj_t items[ZF_PART_COUNT];
    for (unsigned i = 0; i < ZF_PART_COUNT; i++) {
        const zf_partition_t *p = zf_partition((zf_part_t)i);
        mp_obj_t t[4] = {
            mp_obj_new_str(p->name, strlen(p->name)),
            mp_obj_new_int_from_uint(p->offset),
            mp_obj_new_int_from_uint(p->bytes),
            mp_obj_new_bool(p->writable),
        };
        items[i] = mp_obj_new_tuple(4, t);
    }
    return mp_obj_new_tuple(ZF_PART_COUNT, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zfm_partitions_obj, zfm_partitions);

static void put(mp_obj_t d, const char *key, uint64_t v) {
    mp_obj_dict_store(d, mp_obj_new_str(key, strlen(key)), mp_obj_new_int_from_ull(v));
}

static mp_obj_t stats_dict(const zf_stats_t *p) {
    zf_stats_t s = *p;
    mp_obj_t d = mp_obj_new_dict(32);
    put(d, "calls", s.calls);
    put(d, "erased_sectors", s.erased_sectors);
    put(d, "programmed_pages", s.programmed_pages);
    put(d, "critical_sections", s.critical_sections);
    put(d, "stall_max_us", s.stall_max_us);
    put(d, "stall_last_us", s.stall_last_us);
    put(d, "stall_total_us", s.stall_total_us);
    put(d, "park_max_us", s.park_max_us);
    put(d, "parks_skipped", s.parks_skipped);
    put(d, "dma_waits", s.dma_waits);
    put(d, "dma_wait_max_us", s.dma_wait_max_us);
    put(d, "dma_rechecks", s.dma_rechecks);
    put(d, "dma_refused_busy", s.dma_refusals[1]);
    put(d, "dma_refused_chained", s.dma_refusals[2]);
    put(d, "dma_refused_reprogram", s.dma_refusals[3]);
    put(d, "dma_refused_unguarded", s.dma_refusals[4]);
    put(d, "dma_guarded", s.dma_guarded);
    put(d, "dma_last_offender", s.dma_last_offender);
    put(d, "qmi_repairs", s.qmi_repairs);
    put(d, "staged_bytes", s.staged_bytes);
    put(d, "stack_peak_bytes", s.stack_peak_bytes);
    for (int i = 1; i < ZF_STATUS_COUNT; i++) {
        char key[24] = "err_";
        const char *n = zf_status_name((zf_status_t)-i);
        strncat(key, n, sizeof(key) - 5);
        put(d, key, s.errors[i]);
    }
    mp_obj_dict_store(d, MP_OBJ_NEW_QSTR(MP_QSTR_last_error), MP_OBJ_NEW_SMALL_INT(s.last_error));
    return d;
}

static mp_obj_t zfm_stats(void) {
    zf_stats_t s;
    zf_get_stats(&s);
    return stats_dict(&s);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zfm_stats_obj, zfm_stats);

// Returns what it cleared, taken in the same critical section as the
// clear: stats() followed by reset_stats() could miss updates made between
// the two calls, the value returned here cannot.
static mp_obj_t zfm_reset_stats(void) {
    zf_stats_t prior;
    zf_reset_stats(&prior);
    return stats_dict(&prior);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zfm_reset_stats_obj, zfm_reset_stats);

static const mp_rom_map_elem_t zfm_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zeniba_flash) },
    { MP_ROM_QSTR(MP_QSTR_partitions), MP_ROM_PTR(&zfm_partitions_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zfm_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_reset_stats), MP_ROM_PTR(&zfm_reset_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_PUBLIC_OFFSET), MP_ROM_INT(ZF_PUBLIC_OFFSET) },
    { MP_ROM_QSTR(MP_QSTR_PUBLIC_BYTES), MP_ROM_INT(ZF_PUBLIC_BYTES) },
    { MP_ROM_QSTR(MP_QSTR_PRIVATE_OFFSET), MP_ROM_INT(ZF_PRIVATE_OFFSET) },
    { MP_ROM_QSTR(MP_QSTR_PRIVATE_BYTES), MP_ROM_INT(ZF_PRIVATE_BYTES) },
    { MP_ROM_QSTR(MP_QSTR_STORAGE_OFFSET), MP_ROM_INT(ZF_STORAGE_OFFSET) },
    { MP_ROM_QSTR(MP_QSTR_STORAGE_BYTES), MP_ROM_INT(ZF_STORAGE_BYTES) },
    { MP_ROM_QSTR(MP_QSTR_SECTOR_BYTES), MP_ROM_INT(ZF_SECTOR_BYTES) },
};
static MP_DEFINE_CONST_DICT(zfm_globals, zfm_globals_table);

const mp_obj_module_t zeniba_flash_user_cmodule = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zfm_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zeniba_flash, zeniba_flash_user_cmodule);

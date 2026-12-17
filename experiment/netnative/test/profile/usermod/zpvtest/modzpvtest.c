// SPDX-License-Identifier: Apache-2.0
//
// `_zpvtest`: the profile storage adapter (firmware/net/profile_vfs.c) on
// the unix port, for the N18 fixture. One transaction slot, as the adapter
// has. Each call returns the adapter's result code, and read, write and
// rename also the OSError number the transaction kept.
//
// RamDev is a block device in C, like rp2.Flash on the badge: its methods
// report errors as return codes and never raise, and they run without
// allocating, so a finaliser can do real I/O on it. It counts writes and
// can refuse every write from a given one on.

#include <string.h>

#include "py/runtime.h"
#include "py/mperrno.h"
#include "extmod/vfs.h"

#include "profile_vfs.h"

#define BLOCK 512
#define BLOCKS 128

static uint8_t s_disk[BLOCKS * BLOCK];
static mp_int_t s_writes;     // successful writeblocks calls
static mp_int_t s_refused;    // refused writeblocks calls
static mp_int_t s_fail_after; // writes left before refusing; -1 never

static zpv_txn_t s_txn;

static mp_obj_t pair(zpv_result_t r, int e) {
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(r), MP_OBJ_NEW_SMALL_INT(e)};
    return mp_obj_new_tuple(2, items);
}

// ---- RamDev -------------------------------------------------------------

typedef struct {
    mp_obj_base_t base;
} ramdev_obj_t;

static mp_obj_t ramdev_readblocks(mp_obj_t self, mp_obj_t block, mp_obj_t buf) {
    (void)self;
    mp_buffer_info_t b;
    mp_get_buffer_raise(buf, &b, MP_BUFFER_WRITE);
    mp_int_t n = mp_obj_get_int(block);
    if (n < 0 || b.len % BLOCK || (size_t)n * BLOCK + b.len > sizeof(s_disk)) {
        return MP_OBJ_NEW_SMALL_INT(-MP_EIO);
    }
    memcpy(b.buf, s_disk + n * BLOCK, b.len);
    return MP_OBJ_NEW_SMALL_INT(0);
}
static MP_DEFINE_CONST_FUN_OBJ_3(ramdev_readblocks_obj, ramdev_readblocks);

static mp_obj_t ramdev_writeblocks(mp_obj_t self, mp_obj_t block, mp_obj_t buf) {
    (void)self;
    mp_buffer_info_t b;
    mp_get_buffer_raise(buf, &b, MP_BUFFER_READ);
    mp_int_t n = mp_obj_get_int(block);
    if (n < 0 || b.len % BLOCK || (size_t)n * BLOCK + b.len > sizeof(s_disk)) {
        return MP_OBJ_NEW_SMALL_INT(-MP_EIO);
    }
    if (s_fail_after == 0) {
        s_refused++;
        return MP_OBJ_NEW_SMALL_INT(-MP_EIO);
    }
    if (s_fail_after > 0) {
        s_fail_after--;
    }
    memcpy(s_disk + n * BLOCK, b.buf, b.len);
    s_writes++;
    return MP_OBJ_NEW_SMALL_INT(0);
}
static MP_DEFINE_CONST_FUN_OBJ_3(ramdev_writeblocks_obj, ramdev_writeblocks);

static mp_obj_t ramdev_ioctl(mp_obj_t self, mp_obj_t op, mp_obj_t arg) {
    (void)self;
    (void)arg;
    switch (mp_obj_get_int(op)) {
        case MP_BLOCKDEV_IOCTL_BLOCK_COUNT:
            return MP_OBJ_NEW_SMALL_INT(BLOCKS);
        case MP_BLOCKDEV_IOCTL_BLOCK_SIZE:
            return MP_OBJ_NEW_SMALL_INT(BLOCK);
        default:
            return MP_OBJ_NEW_SMALL_INT(0);
    }
}
static MP_DEFINE_CONST_FUN_OBJ_3(ramdev_ioctl_obj, ramdev_ioctl);

static const mp_rom_map_elem_t ramdev_locals_table[] = {
    {MP_ROM_QSTR(MP_QSTR_readblocks), MP_ROM_PTR(&ramdev_readblocks_obj)},
    {MP_ROM_QSTR(MP_QSTR_writeblocks), MP_ROM_PTR(&ramdev_writeblocks_obj)},
    {MP_ROM_QSTR(MP_QSTR_ioctl), MP_ROM_PTR(&ramdev_ioctl_obj)},
};
static MP_DEFINE_CONST_DICT(ramdev_locals, ramdev_locals_table);

static MP_DEFINE_CONST_OBJ_TYPE(ramdev_type, MP_QSTR_RamDev, MP_TYPE_FLAG_NONE, locals_dict, &ramdev_locals);

static const ramdev_obj_t ramdev_obj = {{&ramdev_type}};

// The single device; erase() clears it and the counters.
static mp_obj_t zt_dev(void) {
    return MP_OBJ_FROM_PTR(&ramdev_obj);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_dev_obj, zt_dev);

static mp_obj_t zt_erase(void) {
    memset(s_disk, 0xff, sizeof(s_disk));
    s_writes = 0;
    s_refused = 0;
    s_fail_after = -1;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_erase_obj, zt_erase);

// fail_after(n): n more writes succeed, then every write is refused.
// fail_after(-1) stops refusing.
static mp_obj_t zt_fail_after(mp_obj_t n) {
    s_fail_after = mp_obj_get_int(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_fail_after_obj, zt_fail_after);

static mp_obj_t zt_counts(void) {
    mp_obj_t items[2] = {mp_obj_new_int(s_writes), mp_obj_new_int(s_refused)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_counts_obj, zt_counts);

static mp_obj_t zt_image(void) {
    return mp_obj_new_bytes(s_disk, sizeof(s_disk));
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_image_obj, zt_image);

// scrub(): zeroes 64 KiB of C stack below the caller, so a stale pointer
// left by a finished adapter call cannot keep a dropped file alive in the
// fixture's collections.
static __attribute__((noinline)) void scrub_stack(void) {
    volatile uint8_t pad[65536];
    for (size_t i = 0; i < sizeof(pad); i++) {
        pad[i] = 0;
    }
}

static mp_obj_t zt_scrub(void) {
    scrub_stack();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_scrub_obj, zt_scrub);

// ---- adapter ------------------------------------------------------------

static mp_obj_t zt_attach(mp_obj_t vfs) {
    return MP_OBJ_NEW_SMALL_INT(zpv_attach(vfs));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_attach_obj, zt_attach);

static mp_obj_t zt_detach(void) {
    zpv_detach();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_detach_obj, zt_detach);

static mp_obj_t zt_generation(void) {
    return mp_obj_new_int_from_uint(zpv_generation());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_generation_obj, zt_generation);

static mp_obj_t zt_attached(void) {
    return mp_obj_new_bool(zpv_attached());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_attached_obj, zt_attached);

static mp_obj_t zt_begin(void) {
    return MP_OBJ_NEW_SMALL_INT(zpv_begin(&s_txn));
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_begin_obj, zt_begin);

// begin_other(): a second transaction while the first is open must fail.
static mp_obj_t zt_begin_other(void) {
    zpv_txn_t other = {0};
    zpv_result_t r = zpv_begin(&other);
    zpv_end(&other);
    return MP_OBJ_NEW_SMALL_INT(r);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_begin_other_obj, zt_begin_other);

static mp_obj_t zt_end(void) {
    zpv_end(&s_txn);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_end_obj, zt_end);

// read(name, cap) -> (result, errno, bytes)
static mp_obj_t zt_read(mp_obj_t name, mp_obj_t cap_in) {
    mp_int_t cap = mp_obj_get_int(cap_in);
    if (cap < 0 || cap > 4096) {
        mp_raise_ValueError(MP_ERROR_TEXT("cap"));
    }
    uint8_t buf[4096];
    size_t len = 0;
    zpv_result_t r = zpv_read(&s_txn, (zpv_name_t)mp_obj_get_int(name), buf, (size_t)cap, &len);
    mp_obj_t items[3] = {MP_OBJ_NEW_SMALL_INT(r), MP_OBJ_NEW_SMALL_INT(s_txn.last_errno),
                         mp_obj_new_bytes(buf, len)};
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_read_obj, zt_read);

static mp_obj_t zt_write(mp_obj_t name, mp_obj_t data) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    // The adapter must not keep the pointer: write from a copy and wipe it.
    uint8_t copy[4096];
    if (b.len > sizeof(copy)) {
        mp_raise_ValueError(MP_ERROR_TEXT("len"));
    }
    memcpy(copy, b.buf, b.len);
    zpv_result_t r = zpv_write(&s_txn, (zpv_name_t)mp_obj_get_int(name), copy, b.len);
    memset(copy, 0, sizeof(copy));
    return pair(r, s_txn.last_errno);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_write_obj, zt_write);

static mp_obj_t zt_rename(mp_obj_t from, mp_obj_t to) {
    zpv_result_t r = zpv_rename(&s_txn, (zpv_name_t)mp_obj_get_int(from), (zpv_name_t)mp_obj_get_int(to));
    return pair(r, s_txn.last_errno);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_rename_obj, zt_rename);

// Calls on a transaction that was never begun.
static mp_obj_t zt_unbegun(void) {
    zpv_txn_t none = {0};
    size_t len = 7;
    uint8_t b[1];
    mp_obj_t items[3] = {
        MP_OBJ_NEW_SMALL_INT(zpv_read(&none, ZPV_FILE, b, 1, &len)),
        MP_OBJ_NEW_SMALL_INT(zpv_write(&none, ZPV_FILE, b, 1)),
        MP_OBJ_NEW_SMALL_INT(zpv_rename(&none, ZPV_TMP, ZPV_FILE)),
    };
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_unbegun_obj, zt_unbegun);

static const mp_rom_map_elem_t zt_globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zpvtest)},
    {MP_ROM_QSTR(MP_QSTR_dev), MP_ROM_PTR(&zt_dev_obj)},
    {MP_ROM_QSTR(MP_QSTR_erase), MP_ROM_PTR(&zt_erase_obj)},
    {MP_ROM_QSTR(MP_QSTR_fail_after), MP_ROM_PTR(&zt_fail_after_obj)},
    {MP_ROM_QSTR(MP_QSTR_counts), MP_ROM_PTR(&zt_counts_obj)},
    {MP_ROM_QSTR(MP_QSTR_image), MP_ROM_PTR(&zt_image_obj)},
    {MP_ROM_QSTR(MP_QSTR_scrub), MP_ROM_PTR(&zt_scrub_obj)},
    {MP_ROM_QSTR(MP_QSTR_attach), MP_ROM_PTR(&zt_attach_obj)},
    {MP_ROM_QSTR(MP_QSTR_detach), MP_ROM_PTR(&zt_detach_obj)},
    {MP_ROM_QSTR(MP_QSTR_generation), MP_ROM_PTR(&zt_generation_obj)},
    {MP_ROM_QSTR(MP_QSTR_attached), MP_ROM_PTR(&zt_attached_obj)},
    {MP_ROM_QSTR(MP_QSTR_begin), MP_ROM_PTR(&zt_begin_obj)},
    {MP_ROM_QSTR(MP_QSTR_begin_other), MP_ROM_PTR(&zt_begin_other_obj)},
    {MP_ROM_QSTR(MP_QSTR_end), MP_ROM_PTR(&zt_end_obj)},
    {MP_ROM_QSTR(MP_QSTR_read), MP_ROM_PTR(&zt_read_obj)},
    {MP_ROM_QSTR(MP_QSTR_write), MP_ROM_PTR(&zt_write_obj)},
    {MP_ROM_QSTR(MP_QSTR_rename), MP_ROM_PTR(&zt_rename_obj)},
    {MP_ROM_QSTR(MP_QSTR_unbegun), MP_ROM_PTR(&zt_unbegun_obj)},
    {MP_ROM_QSTR(MP_QSTR_FILE), MP_ROM_INT(ZPV_FILE)},
    {MP_ROM_QSTR(MP_QSTR_TMP), MP_ROM_INT(ZPV_TMP)},
    {MP_ROM_QSTR(MP_QSTR_OK), MP_ROM_INT(ZPV_OK)},
    {MP_ROM_QSTR(MP_QSTR_ENOENT), MP_ROM_INT(ZPV_ENOENT)},
    {MP_ROM_QSTR(MP_QSTR_EIO), MP_ROM_INT(ZPV_EIO)},
    {MP_ROM_QSTR(MP_QSTR_ENODEV), MP_ROM_INT(ZPV_ENODEV)},
    {MP_ROM_QSTR(MP_QSTR_ESTALE), MP_ROM_INT(ZPV_ESTALE)},
    {MP_ROM_QSTR(MP_QSTR_EBUSY), MP_ROM_INT(ZPV_EBUSY)},
    {MP_ROM_QSTR(MP_QSTR_ENOMEM), MP_ROM_INT(ZPV_ENOMEM)},
    {MP_ROM_QSTR(MP_QSTR_EINVAL), MP_ROM_INT(ZPV_EINVAL)},
};
static MP_DEFINE_CONST_DICT(zt_globals, zt_globals_table);

const mp_obj_module_t zpvtest_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&zt_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zpvtest, zpvtest_module);

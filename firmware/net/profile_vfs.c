// SPDX-License-Identifier: Apache-2.0
//
// Profile storage adapter (network plan row N18). See profile_vfs.h for the
// contract. The recovery and commit sequence that uses it is N19.

#include <string.h>

#include "py/mperrno.h"
#include "py/nlr.h"
#include "py/obj.h"
#include "py/runtime.h"
#include "extmod/vfs.h"

#include "profile_vfs.h"

// The attached VFS object, a GC root while attached and MP_OBJ_NULL
// otherwise. The owner detaches before a soft reset.
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_profile_vfs);

static uint32_t s_generation;
static uint8_t s_attached;
static uint8_t s_busy;

static const char *const s_paths[2] = {
    ZPV_ROOT "/wifi.json",
    ZPV_ROOT "/wifi.new",
};

// The same names as the VFS object sees them. They start at the volume's
// root: FatFs resolves a name without a leading slash against the volume's
// current directory, which os.chdir() into a subdirectory of /system sets
// and a later os.chdir() elsewhere leaves in place.
static const char *const s_names[2] = {
    "/wifi.json",
    "/wifi.new",
};

static void advance(void) {
    s_generation++;
    if (s_generation == 0) {
        s_generation = 1;
    }
}

// Whether ZPV_ROOT holds obj itself, as its own mount and not a parent.
static int mounted_at_root(mp_obj_t obj) {
    const char *rest;
    mp_vfs_mount_t *m = mp_vfs_lookup_path(s_paths[ZPV_FILE], &rest);
    if (m == MP_VFS_NONE || m == MP_VFS_ROOT) {
        return 0;
    }
    return m->obj == obj && m->len == sizeof(ZPV_ROOT) - 1 && memcmp(m->str, ZPV_ROOT, m->len) == 0;
}

// Maps a caught exception to a result and keeps its OSError number.
static zpv_result_t from_exception(zpv_txn_t *t, mp_obj_t exc) {
    const mp_obj_type_t *type = mp_obj_get_type(exc);
    if (mp_obj_is_subclass_fast(MP_OBJ_FROM_PTR(type), MP_OBJ_FROM_PTR(&mp_type_MemoryError))) {
        t->last_errno = MP_ENOMEM;
        return ZPV_ENOMEM;
    }
    if (mp_obj_is_subclass_fast(MP_OBJ_FROM_PTR(type), MP_OBJ_FROM_PTR(&mp_type_OSError))) {
        mp_obj_t value = mp_obj_exception_get_value(exc);
        mp_int_t e = 0;
        if (mp_obj_is_small_int(value)) {
            e = MP_OBJ_SMALL_INT_VALUE(value);
        }
        t->last_errno = (int)e;
        if (e == MP_ENOENT) {
            return ZPV_ENOENT;
        }
        if (e == MP_ENOMEM) {
            return ZPV_ENOMEM;
        }
        return ZPV_EIO;
    }
    // Anything else, for example a TypeError from a broken VFS, is an I/O
    // failure to the caller. Its text is not kept.
    t->last_errno = MP_EIO;
    return ZPV_EIO;
}

// Checks the transaction, the generation and the mount before a VFS call.
static zpv_result_t check(zpv_txn_t *t) {
    if (t == NULL || !t->open) {
        return ZPV_EINVAL;
    }
    t->last_errno = 0;
    if (!s_attached || t->generation != s_generation) {
        return ZPV_ESTALE;
    }
    if (!mounted_at_root(MP_STATE_VM(zeniba_profile_vfs))) {
        return ZPV_ENODEV;
    }
    return ZPV_OK;
}

__attribute__((weak)) bool zpv_port_lock(void) {
    return false;
}

__attribute__((weak)) void zpv_port_unlock(bool locked) {
    (void)locked;
}

static int valid_name(zpv_name_t name) {
    return name == ZPV_FILE || name == ZPV_TMP;
}

zpv_result_t zpv_attach(mp_obj_t vfs) {
    mp_obj_t dest[2];
    if (vfs == MP_OBJ_NULL) {
        return ZPV_EINVAL;
    }
    mp_load_method_maybe(vfs, MP_QSTR_open, dest);
    if (dest[0] == MP_OBJ_NULL) {
        return ZPV_EINVAL;
    }
    mp_load_method_maybe(vfs, MP_QSTR_rename, dest);
    if (dest[0] == MP_OBJ_NULL) {
        return ZPV_EINVAL;
    }
    if (!mounted_at_root(vfs)) {
        return ZPV_EINVAL;
    }
    MP_STATE_VM(zeniba_profile_vfs) = vfs;
    s_attached = 1;
    advance();
    return ZPV_OK;
}

void zpv_detach(void) {
    MP_STATE_VM(zeniba_profile_vfs) = MP_OBJ_NULL;
    s_attached = 0;
    advance();
}

uint32_t zpv_generation(void) {
    return s_generation;
}

int zpv_attached(void) {
    return s_attached;
}

zpv_result_t zpv_begin(zpv_txn_t *t) {
    if (t == NULL || t->open) {
        return ZPV_EINVAL;
    }
    t->last_errno = 0;
    if (s_busy) {
        return ZPV_EBUSY;
    }
    if (!s_attached || !mounted_at_root(MP_STATE_VM(zeniba_profile_vfs))) {
        return ZPV_ENODEV;
    }
    s_busy = 1;
    t->open = 1;
    t->generation = s_generation;
    return ZPV_OK;
}

void zpv_end(zpv_txn_t *t) {
    if (t != NULL && t->open) {
        t->open = 0;
        t->generation = 0;
        s_busy = 0;
    }
}

// Only the gated radio lifecycle (N89, -DZNR_RADIO_LIFECYCLE=1) reads this. Compiled
// out otherwise, so the gate-off image links no new code. The gate is a compile
// flag, so this file does not include the lifecycle header.
#if defined(ZNR_RADIO_LIFECYCLE) && ZNR_RADIO_LIFECYCLE
int zpv_writing(void) {
    return s_busy != 0;
}
#endif

// One guarded method call. Only this frame calls nlr_push, and after a
// longjmp it reads nothing but the buffer, so no caller variable can be
// clobbered. Arguments are built inside the guard because building them
// allocates: s0 and s1 become strings, a buf becomes a bytearray over the
// caller's memory that the VFS must not keep.
typedef struct {
    mp_obj_t target;
    qstr method;
    const char *s0;
    const char *s1;
    uint8_t *buf;
    size_t len;
    mp_obj_t ret;
} call_t;

static mp_obj_t guarded(call_t *c) {
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t dest[4];
        size_t n = 0;
        mp_load_method(c->target, c->method, dest);
        if (c->buf != NULL) {
            dest[2 + n++] = mp_obj_new_bytearray_by_ref(c->len, c->buf);
        }
        if (c->s0 != NULL) {
            dest[2 + n++] = mp_obj_new_str(c->s0, strlen(c->s0));
        }
        if (c->s1 != NULL) {
            dest[2 + n++] = mp_obj_new_str(c->s1, strlen(c->s1));
        }
        c->ret = mp_call_method_n_kw(n, 0, dest);
        nlr_pop();
        return MP_OBJ_NULL;
    }
    return MP_OBJ_FROM_PTR(nlr.ret_val);
}

// Calls method on target. Returns the result code; *ret is the return value
// on success.
static zpv_result_t call(zpv_txn_t *t, mp_obj_t target, qstr method, const char *s0, const char *s1,
    uint8_t *buf, size_t len, mp_obj_t *ret) {
    call_t c = {target, method, s0, s1, buf, len, mp_const_none};
    mp_obj_t exc = guarded(&c);
    if (exc != MP_OBJ_NULL) {
        return from_exception(t, exc);
    }
    if (ret != NULL) {
        *ret = c.ret;
    }
    return ZPV_OK;
}

// A count returned by readinto or write, or -1 for anything else (None).
static mp_int_t ret_count(mp_obj_t ret) {
    return mp_obj_is_small_int(ret) ? MP_OBJ_SMALL_INT_VALUE(ret) : -1;
}

// file.close(), once. The file object is dropped whatever close() does: a
// failed close is reported here and never retried by the adapter.
static zpv_result_t close_file(zpv_txn_t *t, mp_obj_t *file) {
    mp_obj_t f = *file;
    *file = MP_OBJ_NULL;
    return call(t, f, MP_QSTR_close, NULL, NULL, NULL, 0, NULL);
}

// Closes after an earlier failure: the earlier result and errno stand.
static zpv_result_t close_after(zpv_txn_t *t, mp_obj_t *file, zpv_result_t r) {
    int e = t->last_errno;
    close_file(t, file);
    t->last_errno = e;
    return r;
}

static zpv_result_t read_record(zpv_txn_t *t, zpv_name_t name, uint8_t *buf, size_t cap, size_t *len) {
    zpv_result_t r = check(t);
    if (r != ZPV_OK) {
        return r;
    }
    if (!valid_name(name) || len == NULL || (buf == NULL && cap != 0)) {
        return ZPV_EINVAL;
    }
    *len = 0;
    mp_obj_t file = MP_OBJ_NULL;
    r = call(t, MP_STATE_VM(zeniba_profile_vfs), MP_QSTR_open, s_names[name], "rb", NULL, 0, &file);
    if (r != ZPV_OK) {
        return r;
    }
    size_t got = 0;
    while (got < cap) {
        size_t want = cap - got;
        mp_obj_t ret = mp_const_none;
        r = call(t, file, MP_QSTR_readinto, NULL, NULL, buf + got, want, &ret);
        if (r != ZPV_OK) {
            return close_after(t, &file, r);
        }
        // None (no data without blocking), a negative count or more than
        // was asked for is an I/O failure.
        mp_int_t n = ret_count(ret);
        if (n < 0 || (size_t)n > want) {
            t->last_errno = MP_EIO;
            return close_after(t, &file, ZPV_EIO);
        }
        if (n == 0) {
            break;
        }
        got += (size_t)n;
    }
    r = close_file(t, &file);
    if (r != ZPV_OK) {
        return r;
    }
    *len = got;
    return ZPV_OK;
}

static zpv_result_t write_record(zpv_txn_t *t, zpv_name_t name, const uint8_t *data, size_t len) {
    zpv_result_t r = check(t);
    if (r != ZPV_OK) {
        return r;
    }
    if (!valid_name(name) || (data == NULL && len != 0)) {
        return ZPV_EINVAL;
    }
    mp_obj_t file = MP_OBJ_NULL;
    r = call(t, MP_STATE_VM(zeniba_profile_vfs), MP_QSTR_open, s_names[name], "wb", NULL, 0, &file);
    if (r != ZPV_OK) {
        return r;
    }
    // The VFS only reads the bytes. An empty write still passes a buffer.
    static uint8_t empty;
    uint8_t *bytes = len ? (uint8_t *)data : &empty;
    mp_obj_t ret = mp_const_none;
    r = call(t, file, MP_QSTR_write, NULL, NULL, bytes, len, &ret);
    if (r != ZPV_OK) {
        return close_after(t, &file, r);
    }
    // V1 _write: a count other than len is EIO. V1 also accepts None; here
    // None is EIO, since a FAT file never returns it.
    mp_int_t n = ret_count(ret);
    if (n < 0 || (size_t)n != len) {
        t->last_errno = MP_EIO;
        return close_after(t, &file, ZPV_EIO);
    }
    r = call(t, file, MP_QSTR_flush, NULL, NULL, NULL, 0, NULL);
    if (r != ZPV_OK) {
        return close_after(t, &file, r);
    }
    return close_file(t, &file);
}

static zpv_result_t rename_record(zpv_txn_t *t, zpv_name_t from, zpv_name_t to) {
    zpv_result_t r = check(t);
    if (r != ZPV_OK) {
        return r;
    }
    if (!valid_name(from) || !valid_name(to) || from == to) {
        return ZPV_EINVAL;
    }
    return call(t, MP_STATE_VM(zeniba_profile_vfs), MP_QSTR_rename, s_names[from], s_names[to], NULL, 0, NULL);
}

// The calls that reach the FAT. None of them leaves by an exception (call() and
// guarded() catch every one), so the lock is always released.
zpv_result_t zpv_read(zpv_txn_t *t, zpv_name_t name, uint8_t *buf, size_t cap, size_t *len) {
    bool locked = zpv_port_lock();
    zpv_result_t r = read_record(t, name, buf, cap, len);
    zpv_port_unlock(locked);
    return r;
}

zpv_result_t zpv_write(zpv_txn_t *t, zpv_name_t name, const uint8_t *data, size_t len) {
    bool locked = zpv_port_lock();
    zpv_result_t r = write_record(t, name, data, len);
    zpv_port_unlock(locked);
    return r;
}

zpv_result_t zpv_rename(zpv_txn_t *t, zpv_name_t from, zpv_name_t to) {
    bool locked = zpv_port_lock();
    zpv_result_t r = rename_record(t, from, to);
    zpv_port_unlock(locked);
    return r;
}

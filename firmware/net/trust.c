// SPDX-License-Identifier: Apache-2.0
//
// Trust anchor reader (network plan row N34). See trust.h for the contract.

#include <string.h>

#include "py/mperrno.h"
#include "py/mpstate.h"
#include "py/nlr.h"
#include "py/obj.h"
#include "py/objint.h"
#include "py/runtime.h"
#include "extmod/vfs.h"

#include "profile_vfs.h"
#include "trust.h"

// The path as the global VFS sees it, and the name the volume object sees.
static const char s_path[] = ZPV_ROOT "/ca.der";
static const char s_name[] = "/ca.der";

static void wipe(zt_anchor_t *a) {
    memset(a->der, 0, sizeof(a->der));
    a->len = 0;
    a->form = ZT_FORM_NONE;
    a->generation = 0;
}

// Whether ZPV_ROOT holds the attached object itself, as its own mount.
static int mounted_at_root(mp_obj_t obj) {
    const char *rest;
    mp_vfs_mount_t *m = mp_vfs_lookup_path(s_path, &rest);
    if (m == MP_VFS_NONE || m == MP_VFS_ROOT || obj == MP_OBJ_NULL) {
        return 0;
    }
    return m->obj == obj && m->len == sizeof(ZPV_ROOT) - 1 && memcmp(m->str, ZPV_ROOT, m->len) == 0;
}

// Checks the generation and the mount before each VFS call.
static zt_result_t check(const zpv_txn_t *t) {
    if (!zpv_attached() || zpv_generation() != t->generation) {
        return ZT_ESTALE;
    }
    if (!mounted_at_root(MP_STATE_VM(zeniba_profile_vfs))) {
        return ZT_ENODEV;
    }
    return ZT_OK;
}

static zt_result_t from_exception(zt_anchor_t *a, mp_obj_t exc) {
    const mp_obj_type_t *type = mp_obj_get_type(exc);
    if (mp_obj_is_subclass_fast(MP_OBJ_FROM_PTR(type), MP_OBJ_FROM_PTR(&mp_type_MemoryError))) {
        a->last_errno = MP_ENOMEM;
        return ZT_ENOMEM;
    }
    if (mp_obj_is_subclass_fast(MP_OBJ_FROM_PTR(type), MP_OBJ_FROM_PTR(&mp_type_OSError))) {
        mp_obj_t value = mp_obj_exception_get_value(exc);
        mp_int_t e = mp_obj_is_small_int(value) ? MP_OBJ_SMALL_INT_VALUE(value) : 0;
        a->last_errno = (int)e;
        if (e == MP_ENOENT) {
            return ZT_MISSING;
        }
        if (e == MP_ENOMEM) {
            return ZT_ENOMEM;
        }
        return ZT_EIO;
    }
    // Any other exception is an I/O failure. Its text is not kept.
    a->last_errno = MP_EIO;
    return ZT_EIO;
}

// One guarded method call, as in profile_vfs.c. Only this frame calls
// nlr_push, and after a longjmp it reads nothing but the struct.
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

static zt_result_t call(zt_anchor_t *a, const zpv_txn_t *t, mp_obj_t target, qstr method, const char *s0,
    const char *s1, uint8_t *buf, size_t len, mp_obj_t *ret) {
    zt_result_t r = check(t);
    if (r != ZT_OK) {
        return r;
    }
    call_t c = {target, method, s0, s1, buf, len, mp_const_none};
    mp_obj_t exc = guarded(&c);
    if (exc != MP_OBJ_NULL) {
        return from_exception(a, exc);
    }
    if (ret != NULL) {
        *ret = c.ret;
    }
    return ZT_OK;
}

// The size field of a stat tuple, or -1.
static mp_int_t stat_size(mp_obj_t st) {
    size_t n;
    mp_obj_t *items;
    if (!mp_obj_is_type(st, &mp_type_tuple)) {
        return -1;
    }
    mp_obj_tuple_get(st, &n, &items);
    if (n < 7 || !mp_obj_is_int(items[6])) {
        return -1;
    }
    if (!mp_obj_is_small_int(items[6])) {
        // A size beyond a small integer (2^30 on the badge) is over ZT_MAX.
        return mp_obj_int_sign(items[6]) > 0 ? (mp_int_t)ZT_MAX + 1 : -1;
    }
    return MP_OBJ_SMALL_INT_VALUE(items[6]);
}

// readinto until want bytes or the end of the file. Returns the count in
// *got. A count that is not a small integer in 0..asked is ZT_EIO.
static zt_result_t read_some(zt_anchor_t *a, const zpv_txn_t *t, mp_obj_t file, uint8_t *buf, size_t want,
    size_t *got) {
    *got = 0;
    while (*got < want) {
        mp_obj_t ret = mp_const_none;
        size_t ask = want - *got;
        zt_result_t r = call(a, t, file, MP_QSTR_readinto, NULL, NULL, buf + *got, ask, &ret);
        if (r != ZT_OK) {
            return r;
        }
        mp_int_t n = mp_obj_is_small_int(ret) ? MP_OBJ_SMALL_INT_VALUE(ret) : -1;
        if (n < 0 || (size_t)n > ask) {
            a->last_errno = MP_EIO;
            return ZT_EIO;
        }
        if (n == 0) {
            break;
        }
        *got += (size_t)n;
    }
    return ZT_OK;
}

// Opens, reads and closes once. The file object is dropped whatever close()
// does. When the read fails and the close fails too, the read error stands.
static zt_result_t read_file(zt_anchor_t *a, const zpv_txn_t *t, mp_int_t size) {
    mp_obj_t vfs = MP_STATE_VM(zeniba_profile_vfs);
    mp_obj_t file = MP_OBJ_NULL;
    zt_result_t r = call(a, t, vfs, MP_QSTR_open, s_name, "rb", NULL, 0, &file);
    if (r != ZT_OK) {
        return r;
    }
    size_t got = 0;
    r = read_some(a, t, file, a->der, ZT_MAX, &got);
    if (r == ZT_OK && got == ZT_MAX) {
        // One probe byte past the limit: a file that grew after the stat.
        size_t extra = 0;
        r = read_some(a, t, file, a->der + ZT_MAX, 1, &extra);
        got += extra;
    }
    int e = a->last_errno;
    // The close runs even when the volume went stale during the read: the
    // file belongs to the object, which is still alive.
    call_t c = {file, MP_QSTR_close, NULL, NULL, NULL, 0, mp_const_none};
    file = MP_OBJ_NULL;
    mp_obj_t exc = guarded(&c);
    if (r != ZT_OK) {
        a->last_errno = e;
        return r;
    }
    if (exc != MP_OBJ_NULL) {
        return from_exception(a, exc);
    }
    r = check(t);
    if (r != ZT_OK) {
        return r;
    }
    if (got != (size_t)size) {
        return ZT_CHANGED;
    }
    a->len = (uint16_t)got;
    return ZT_OK;
}

static zt_result_t load(zt_anchor_t *a, const zpv_txn_t *t) {
    mp_obj_t vfs = MP_STATE_VM(zeniba_profile_vfs);
    mp_obj_t st = mp_const_none;
    zt_result_t r = call(a, t, vfs, MP_QSTR_stat, s_name, NULL, NULL, 0, &st);
    if (r != ZT_OK) {
        return r;
    }
    mp_int_t size = stat_size(st);
    if (size < 0) {
        a->last_errno = MP_EIO;
        return ZT_EIO;
    }
    // V1: "larger than TRUST_MAX bytes; ignored", without opening it.
    if (size > ZT_MAX) {
        return ZT_TOO_LARGE;
    }
    r = read_file(a, t, size);
    if (r != ZT_OK) {
        return r;
    }
    zt_form_t form = zt_form_of(a->der, a->len);
    if (form == ZT_FORM_DER && zt_der_shape(a->der, a->len) != ZT_OK) {
        return ZT_INVALID;
    }
    if (form == ZT_FORM_NONE) {
        return ZT_INVALID;
    }
    // der[len] is 0 here: the probe read nothing or the buffer was wiped.
    a->der[a->len] = 0;
    a->form = (uint8_t)form;
    a->generation = t->generation;
    return ZT_OK;
}

zt_result_t zt_load(zt_anchor_t *a) {
    if (a == NULL) {
        return ZT_EINVAL;
    }
    wipe(a);
    a->last_errno = 0;
    zpv_txn_t t = {0};
    zpv_result_t b = zpv_begin(&t);
    if (b == ZPV_EBUSY) {
        return ZT_EBUSY;
    }
    if (b != ZPV_OK) {
        return ZT_ENODEV;
    }
    zt_result_t r = load(a, &t);
    zpv_end(&t);
    if (r != ZT_OK) {
        wipe(a);
    }
    return r;
}

zt_result_t zt_current(const zt_anchor_t *a) {
    if (a == NULL) {
        return ZT_EINVAL;
    }
    if (a->form == ZT_FORM_NONE || a->generation == 0) {
        return ZT_MISSING;
    }
    if (!zpv_attached() || zpv_generation() != a->generation) {
        return ZT_ESTALE;
    }
    return ZT_OK;
}

size_t zt_parse_len(const zt_anchor_t *a) {
    if (a == NULL || a->form == ZT_FORM_NONE) {
        return 0;
    }
    return a->len + (a->form == ZT_FORM_PEM ? 1u : 0u);
}

void zt_clear(zt_anchor_t *a) {
    if (a != NULL) {
        wipe(a);
        a->last_errno = 0;
    }
}

zt_result_t zt_clock_check(int utc_year) {
    return utc_year < ZT_MIN_UTC_YEAR ? ZT_CLOCK : ZT_OK;
}

zt_form_t zt_form_of(const uint8_t *data, size_t len) {
    static const char tag[] = "-----BEGIN ";
    const size_t n = sizeof(tag) - 1;
    if (data == NULL || len == 0) {
        return ZT_FORM_NONE;
    }
    // V1's binding runs strstr() on the data, which stops at the first NUL.
    const uint8_t *nul = memchr(data, 0, len);
    size_t span = nul != NULL ? (size_t)(nul - data) : len;
    for (size_t i = 0; i + n <= span; i++) {
        if (memcmp(data + i, tag, n) == 0) {
            return ZT_FORM_PEM;
        }
    }
    return ZT_FORM_DER;
}

// One tag and length at *p, inside [*p, end). Long forms of one to four
// bytes, minimal or not, as mbedtls_asn1_get_len accepts. On success *p
// points at the content and *len is its size, which fits before end.
static int get_tl(const uint8_t **p, const uint8_t *end, uint8_t tag, size_t *len) {
    const uint8_t *q = *p;
    if (end - q < 2 || q[0] != tag) {
        return 0;
    }
    q++;
    size_t l = *q++;
    if (l & 0x80) {
        size_t k = l & 0x7f;
        if (k < 1 || k > 4 || (size_t)(end - q) < k) {
            return 0;
        }
        l = 0;
        for (size_t i = 0; i < k; i++) {
            l = (l << 8) | *q++;
        }
    }
    if (l > (size_t)(end - q)) {
        return 0;
    }
    *p = q;
    *len = l;
    return 1;
}

zt_result_t zt_der_shape(const uint8_t *der, size_t len) {
    if (der == NULL || len == 0) {
        return ZT_INVALID;
    }
    const uint8_t *p = der;
    const uint8_t *end = der + len;
    size_t l;
    // Certificate ::= SEQUENCE. Bytes after it are ignored: the pinned
    // Mbed TLS parses the first certificate of a DER buffer and accepts
    // whatever follows (seen in the N34 differential).
    if (!get_tl(&p, end, 0x30, &l)) {
        return ZT_INVALID;
    }
    end = p + l;
    // tbsCertificate SEQUENCE, signatureAlgorithm SEQUENCE,
    // signatureValue BIT STRING, and nothing after.
    static const uint8_t tags[3] = {0x30, 0x30, 0x03};
    for (size_t i = 0; i < 3; i++) {
        if (!get_tl(&p, end, tags[i], &l)) {
            return ZT_INVALID;
        }
        p += l;
    }
    return p == end ? ZT_OK : ZT_INVALID;
}

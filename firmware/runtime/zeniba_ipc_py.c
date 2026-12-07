// SPDX-License-Identifier: Apache-2.0
//
// `zeniba_ipc`: the guest API for service discovery and request/reply
// (task S01), and the value codec. docs/ipc.md is the author's reference.
//
// Every value crosses as bytes in a zeniba_ipc.c record. A request or reply
// is encoded in the sender's callback and decoded into new objects in the
// receiver's callback, so no object is ever shared between instances.
//
// The port supplies the instance bound to the calling thread and the slot's
// operation callback roots: zeniba_runtime.c on the badge and
// tests/unix/zipc/zitest.c on the unix port. Both run this file unchanged.

#include <string.h>

#include "py/objint.h"
#include "py/objstr.h"
#include "py/runtime.h"
#include "py/smallint.h"

#include "zeniba_ipc.h"
#include "zeniba_ipc_py.h"
#include "zeniba_ops.h"
#include "zeniba_op_open.h"

// ---- codec ----
//
// One tag byte per value, little-endian lengths and numbers:
//   0 None, 1 False, 2 True,
//   3 int: 8-byte two's complement,
//   4 float: 8-byte IEEE double,
//   5 str: 2-byte length, UTF-8 bytes,
//   6 list: 2-byte count, items,
//   7 dict: 2-byte count, then per entry a 2-byte key length, the key's
//     UTF-8 bytes and the value.

enum { T_NONE, T_FALSE, T_TRUE, T_INT, T_FLOAT, T_STR, T_LIST, T_DICT };

typedef struct {
    uint8_t *buf;
    uint32_t len;
    uint32_t depth;
    mp_obj_t open[ZI_NEST_MAX];
} enc_t;

static void put(enc_t *e, const void *src, uint32_t n) {
    if (e->len + n > ZI_MSG_MAX) {
        mp_raise_msg_varg(&mp_type_ValueError, MP_ERROR_TEXT("message over %d bytes"), ZI_MSG_MAX);
    }
    memcpy(e->buf + e->len, src, n);
    e->len += n;
}

static void put_u8(enc_t *e, uint8_t v) {
    put(e, &v, 1);
}

static void put_u16(enc_t *e, size_t v) {
    if (v > 0xffff) {
        mp_raise_msg_varg(&mp_type_ValueError, MP_ERROR_TEXT("message over %d bytes"), ZI_MSG_MAX);
    }
    uint8_t b[2] = {(uint8_t)v, (uint8_t)(v >> 8)};
    put(e, b, 2);
}

static void put_text(enc_t *e, mp_obj_t s) {
    GET_STR_DATA_LEN(s, data, len);
    put_u16(e, len);
    put(e, data, (uint32_t)len);
}

static void encode(enc_t *e, mp_obj_t v);

// Refuses an int outside the signed 64-bit range. The pinned MPZ
// to_bytes() overflow check misses some negative values (-(2**64) encodes
// as 0), so the range is compared explicitly before any byte is written.
// A small int always fits: it is at most 63 bits on any port.
static void check_int64(mp_obj_t v) {
    if (mp_obj_is_small_int(v)) {
        return;
    }
    mp_obj_t lo = mp_obj_new_int_from_ll(INT64_MIN);
    mp_obj_t hi = mp_obj_new_int_from_ll(INT64_MAX);
    if (mp_binary_op(MP_BINARY_OP_LESS, v, lo) == mp_const_true
        || mp_binary_op(MP_BINARY_OP_MORE, v, hi) == mp_const_true) {
        mp_raise_msg(&mp_type_OverflowError, MP_ERROR_TEXT("int outside signed 64-bit range"));
    }
}

// Enters a container, refusing a cycle and excess nesting.
static void enter(enc_t *e, mp_obj_t v) {
    for (uint32_t i = 0; i < e->depth; ++i) {
        if (e->open[i] == v) {
            mp_raise_ValueError(MP_ERROR_TEXT("value contains a cycle"));
        }
    }
    if (e->depth >= ZI_NEST_MAX) {
        mp_raise_msg_varg(&mp_type_ValueError, MP_ERROR_TEXT("nested deeper than %d"), ZI_NEST_MAX);
    }
    e->open[e->depth++] = v;
}

static void encode(enc_t *e, mp_obj_t v) {
    if (v == mp_const_none) {
        put_u8(e, T_NONE);
    } else if (mp_obj_is_bool(v)) {
        put_u8(e, v == mp_const_true ? T_TRUE : T_FALSE);
    } else if (mp_obj_is_small_int(v) || mp_obj_is_exact_type(v, &mp_type_int)) {
        uint8_t b[8];
        check_int64(v);
        mp_obj_int_to_bytes(v, sizeof(b), b, false, true, false);
        put_u8(e, T_INT);
        put(e, b, sizeof(b));
    #if MICROPY_PY_BUILTINS_FLOAT
    } else if (mp_obj_is_float(v)) {
        double d = (double)mp_obj_float_get(v);
        put_u8(e, T_FLOAT);
        put(e, &d, sizeof(d));
    #endif
    } else if (mp_obj_is_str(v)) {
        put_u8(e, T_STR);
        put_text(e, v);
    } else if (mp_obj_is_exact_type(v, &mp_type_list)) {
        enter(e, v);
        size_t n;
        mp_obj_t *items;
        mp_obj_list_get(v, &n, &items);
        put_u8(e, T_LIST);
        put_u16(e, n);
        for (size_t i = 0; i < n; ++i) {
            encode(e, items[i]);
        }
        e->depth--;
    } else if (mp_obj_is_exact_type(v, &mp_type_dict)) {
        enter(e, v);
        mp_map_t *map = mp_obj_dict_get_map(v);
        put_u8(e, T_DICT);
        put_u16(e, map->used);
        for (size_t i = 0; i < map->alloc; ++i) {
            if (!mp_map_slot_is_filled(map, i)) {
                continue;
            }
            mp_obj_t key = map->table[i].key;
            if (!mp_obj_is_str(key)) {
                mp_raise_TypeError(MP_ERROR_TEXT("dict keys must be str"));
            }
            put_text(e, key);
            encode(e, map->table[i].value);
        }
        e->depth--;
    } else {
        mp_raise_msg_varg(&mp_type_TypeError,
            MP_ERROR_TEXT("can't send %s: use None, bool, int, float, str, list or dict"),
            mp_obj_get_type_str(v));
    }
}

uint32_t zi_encode(mp_obj_t value, uint8_t *buf) {
    enc_t e = {.buf = buf};
    encode(&e, value);
    return e.len;
}

typedef struct {
    const uint8_t *buf;
    uint32_t len;
    uint32_t pos;
    uint32_t depth;
} dec_t;

static NORETURN void corrupt(void) {
    mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("corrupt IPC message"));
}

static const uint8_t *take(dec_t *d, uint32_t n) {
    if (n > d->len - d->pos) {
        corrupt();
    }
    const uint8_t *p = d->buf + d->pos;
    d->pos += n;
    return p;
}

static uint32_t take_u16(dec_t *d) {
    const uint8_t *p = take(d, 2);
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8);
}

static mp_obj_t take_text(dec_t *d) {
    uint32_t n = take_u16(d);
    return mp_obj_new_str((const char *)take(d, n), n);
}

static mp_obj_t decode(dec_t *d) {
    uint8_t tag = *take(d, 1);
    switch (tag) {
        case T_NONE:
            return mp_const_none;
        case T_FALSE:
            return mp_const_false;
        case T_TRUE:
            return mp_const_true;
        case T_INT: {
            const uint8_t *p = take(d, 8);
            uint64_t u = 0;
            for (int i = 7; i >= 0; --i) {
                u = (u << 8) | p[i];
            }
            long long v = (long long)u;
            if (v >= MP_SMALL_INT_MIN && v <= MP_SMALL_INT_MAX) {
                return MP_OBJ_NEW_SMALL_INT((mp_int_t)v);
            }
            return mp_obj_new_int_from_ll(v);
        }
        #if MICROPY_PY_BUILTINS_FLOAT
        case T_FLOAT: {
            double v;
            memcpy(&v, take(d, sizeof(v)), sizeof(v));
            return mp_obj_new_float((mp_float_t)v);
        }
        #endif
        case T_STR:
            return take_text(d);
        case T_LIST:
        case T_DICT: {
            if (d->depth >= ZI_NEST_MAX) {
                corrupt();
            }
            d->depth++;
            uint32_t n = take_u16(d);
            mp_obj_t out;
            if (tag == T_LIST) {
                // Every item takes at least one byte.
                if (n > d->len - d->pos) {
                    corrupt();
                }
                out = mp_obj_new_list(n, NULL);
                mp_obj_list_t *list = MP_OBJ_TO_PTR(out);
                for (uint32_t i = 0; i < n; ++i) {
                    list->items[i] = mp_const_none;
                }
                for (uint32_t i = 0; i < n; ++i) {
                    list->items[i] = decode(d);
                }
            } else {
                if (n > d->len - d->pos) {
                    corrupt();
                }
                out = mp_obj_new_dict(n);
                for (uint32_t i = 0; i < n; ++i) {
                    mp_obj_t key = take_text(d);
                    mp_obj_dict_store(out, key, decode(d));
                }
            }
            d->depth--;
            return out;
        }
        default:
            corrupt();
    }
}

mp_obj_t zi_decode(const uint8_t *buf, uint32_t len) {
    dec_t d = {.buf = buf, .len = len};
    mp_obj_t v = decode(&d);
    if (d.pos != len) {
        corrupt();
    }
    return v;
}

// ---- guest API ----

static void name_arg(mp_obj_t name, const char **data, uint32_t *len) {
    if (!mp_obj_is_str(name)) {
        mp_raise_TypeError(MP_ERROR_TEXT("service name must be str"));
    }
    size_t n;
    *data = mp_obj_str_get_data(name, &n);
    *len = (uint32_t)n;
    if (!zi_name_valid(*data, *len)) {
        mp_raise_ValueError(MP_ERROR_TEXT("service name: 1-16 of a-z 0-9 _ - ., starting with a letter"));
    }
}

static void drop_operation(uint8_t slot, uint32_t generation, uint32_t handle) {
    zo_close(handle, slot, generation);
    zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
}

// register(name, handler) -> OK or BUSY. The calling instance serves `name`
// until it unregisters or stops. handler(ctx, rid, value) runs on the
// instance's own dispatcher for each request, one at a time.
static mp_obj_t ipc_register(mp_obj_t name_in, mp_obj_t handler) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    const char *name;
    uint32_t len;
    name_arg(name_in, &name, &len);
    mp_obj_t handle_obj = zr_open_operation(slot, generation, ZO_KIND_IPC_SERVICE, handler,
        zi_port_roots(slot), zi_port_now_us, 0, 0);
    uint32_t handle = (uint32_t)mp_obj_get_int_truncated(handle_obj);
    uint32_t token;
    int rc = zi_register(slot, generation, name, len, handle, &token);
    if (rc != ZI_OK) {
        drop_operation(slot, generation, handle);
        if (rc == ZI_ARGUMENT) {
            mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("already registered"));
        }
    }
    return MP_OBJ_NEW_SMALL_INT(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_2(ipc_register_obj, ipc_register);

// unregister() -> bool. Requests not yet answered end with PEER_GONE.
static mp_obj_t ipc_unregister(void) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    uint32_t handle;
    if (zi_unregister(slot, generation, &handle) != ZI_OK) {
        return mp_const_false;
    }
    drop_operation(slot, generation, handle);
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_0(ipc_unregister_obj, ipc_unregister);

// lookup(name) -> token or None. The token names this registration only.
static mp_obj_t ipc_lookup(mp_obj_t name_in) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    const char *name;
    uint32_t len;
    name_arg(name_in, &name, &len);
    uint32_t token;
    if (zi_lookup(name, len, &token) != ZI_OK) {
        return mp_const_none;
    }
    return MP_OBJ_NEW_SMALL_INT(token);
}
static MP_DEFINE_CONST_FUN_OBJ_1(ipc_lookup_obj, ipc_lookup);

// request(service, value, callback[, timeout_ms]) -> rid, or MISSING, BUSY
// or LIMIT. `service` is a name or a token from lookup(). callback(ctx,
// rid, status, value) runs once on the caller's dispatcher with OK and the
// reply, or TIMEOUT or PEER_GONE and None.
static mp_obj_t ipc_request(size_t n_args, const mp_obj_t *args) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    mp_obj_t callback = args[2];
    if (!mp_obj_is_callable(callback)) {
        mp_raise_TypeError(MP_ERROR_TEXT("callback must be callable"));
    }
    mp_int_t timeout_ms = n_args > 3 ? mp_obj_get_int(args[3]) : ZI_TIMEOUT_DEFAULT_MS;
    if (timeout_ms < 1 || timeout_ms > ZI_TIMEOUT_MAX_MS) {
        mp_raise_msg_varg(&mp_type_ValueError, MP_ERROR_TEXT("timeout_ms 1..%d"), ZI_TIMEOUT_MAX_MS);
    }
    uint32_t token;
    if (mp_obj_is_str(args[0])) {
        const char *name;
        uint32_t len;
        name_arg(args[0], &name, &len);
        if (zi_lookup(name, len, &token) != ZI_OK) {
            return MP_OBJ_NEW_SMALL_INT(ZI_MISSING);
        }
    } else {
        token = (uint32_t)mp_obj_get_int_truncated(args[0]);
    }
    uint8_t buf[ZI_MSG_MAX];
    uint32_t len = zi_encode(args[1], buf);

    uint32_t record;
    int rc = zi_reserve(slot, generation, token, &record);
    if (rc != ZI_OK) {
        return MP_OBJ_NEW_SMALL_INT(rc);
    }
    mp_obj_t handle_obj;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        handle_obj = zr_open_operation(slot, generation, ZO_KIND_IPC_REQUEST, callback, zi_port_roots(slot),
            zi_port_now_us, 0, 0);
        nlr_pop();
    } else {
        zi_release(record);
        nlr_jump(nlr.ret_val);
    }
    uint32_t handle = (uint32_t)mp_obj_get_int_truncated(handle_obj);
    uint32_t deadline = zi_port_now_us() + (uint32_t)timeout_ms * 1000u;
    rc = zi_commit(record, handle, buf, len, deadline);
    if (rc != ZI_OK) {
        drop_operation(slot, generation, handle);
        return MP_OBJ_NEW_SMALL_INT(rc);
    }
    return handle_obj;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(ipc_request_obj, 3, 4, ipc_request);

// reply(rid, value) -> bool. Answers a request this instance received. False
// if it has already ended: timed out, cancelled, its client stopped or it
// was answered before.
static mp_obj_t ipc_reply(mp_obj_t rid_in, mp_obj_t value) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    uint32_t rid = (uint32_t)mp_obj_get_int_truncated(rid_in);
    uint8_t buf[ZI_MSG_MAX];
    uint32_t len = zi_encode(value, buf);
    return mp_obj_new_bool(zi_reply(slot, generation, zi_port_now_us(), rid, buf, len) == ZI_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_2(ipc_reply_obj, ipc_reply);

// cancel(rid) -> bool. Abandons one of this instance's requests. Its
// callback does not run and a later reply is dropped.
static mp_obj_t ipc_cancel(mp_obj_t rid_in) {
    uint8_t slot;
    uint32_t generation;
    zi_port_bound(&slot, &generation);
    uint32_t handle = (uint32_t)mp_obj_get_int_truncated(rid_in);
    bool found = zi_cancel(slot, generation, handle);
    if (found) {
        drop_operation(slot, generation, handle);
    }
    return mp_obj_new_bool(found);
}
static MP_DEFINE_CONST_FUN_OBJ_1(ipc_cancel_obj, ipc_cancel);

mp_obj_t zi_deliver(uint8_t kind, uint8_t slot, uint32_t generation, uint32_t handle, mp_obj_t callback,
    mp_obj_t ctx) {
    uint8_t buf[ZI_MSG_MAX];
    uint32_t len;
    if (kind == ZO_KIND_IPC_SERVICE) {
        uint32_t rid;
        if (zi_take_request(slot, generation, zi_port_now_us(), &rid, buf, &len) != ZI_OK) {
            return mp_const_none;
        }
        mp_obj_t args[3] = {ctx, MP_OBJ_NEW_SMALL_INT(rid), zi_decode(buf, len)};
        return mp_call_function_n_kw(callback, 3, 0, args);
    }
    int status;
    int rc = zi_take_result(slot, generation, handle, &status, buf, &len);
    if (rc == ZI_PENDING) {
        return mp_const_none;
    }
    // The request has ended: its handle and root go before any allocation.
    drop_operation(slot, generation, handle);
    if (rc != ZI_OK) {
        return mp_const_none;
    }
    mp_obj_t args[4] = {
        ctx, mp_obj_new_int_from_uint(handle), MP_OBJ_NEW_SMALL_INT(status),
        status == ZI_OK ? zi_decode(buf, len) : mp_const_none,
    };
    return mp_call_function_n_kw(callback, 4, 0, args);
}

static const mp_rom_map_elem_t zeniba_ipc_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_zeniba_ipc) },
    { MP_ROM_QSTR(MP_QSTR_register), MP_ROM_PTR(&ipc_register_obj) },
    { MP_ROM_QSTR(MP_QSTR_unregister), MP_ROM_PTR(&ipc_unregister_obj) },
    { MP_ROM_QSTR(MP_QSTR_lookup), MP_ROM_PTR(&ipc_lookup_obj) },
    { MP_ROM_QSTR(MP_QSTR_request), MP_ROM_PTR(&ipc_request_obj) },
    { MP_ROM_QSTR(MP_QSTR_reply), MP_ROM_PTR(&ipc_reply_obj) },
    { MP_ROM_QSTR(MP_QSTR_cancel), MP_ROM_PTR(&ipc_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_OK), MP_ROM_INT(ZI_OK) },
    { MP_ROM_QSTR(MP_QSTR_MISSING), MP_ROM_INT(ZI_MISSING) },
    { MP_ROM_QSTR(MP_QSTR_BUSY), MP_ROM_INT(ZI_BUSY) },
    { MP_ROM_QSTR(MP_QSTR_LIMIT), MP_ROM_INT(ZI_LIMIT) },
    { MP_ROM_QSTR(MP_QSTR_TIMEOUT), MP_ROM_INT(ZI_TIMEOUT) },
    { MP_ROM_QSTR(MP_QSTR_PEER_GONE), MP_ROM_INT(ZI_PEER_GONE) },
    { MP_ROM_QSTR(MP_QSTR_MSG_MAX), MP_ROM_INT(ZI_MSG_MAX) },
    { MP_ROM_QSTR(MP_QSTR_NEST_MAX), MP_ROM_INT(ZI_NEST_MAX) },
    { MP_ROM_QSTR(MP_QSTR_OUTSTANDING), MP_ROM_INT(ZI_PER_CLIENT) },
    { MP_ROM_QSTR(MP_QSTR_QUEUE_DEPTH), MP_ROM_INT(ZI_QUEUE_DEPTH) },
    { MP_ROM_QSTR(MP_QSTR_NAME_MAX), MP_ROM_INT(ZI_NAME_MAX) },
    { MP_ROM_QSTR(MP_QSTR_TIMEOUT_DEFAULT_MS), MP_ROM_INT(ZI_TIMEOUT_DEFAULT_MS) },
    { MP_ROM_QSTR(MP_QSTR_TIMEOUT_MAX_MS), MP_ROM_INT(ZI_TIMEOUT_MAX_MS) },
};
static MP_DEFINE_CONST_DICT(zeniba_ipc_globals, zeniba_ipc_globals_table);

const mp_obj_module_t zeniba_ipc_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zeniba_ipc_globals,
};

MP_REGISTER_MODULE(MP_QSTR_zeniba_ipc, zeniba_ipc_module);

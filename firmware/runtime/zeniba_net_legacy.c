// SPDX-License-Identifier: Apache-2.0
//
// The native legacy network facade (task N41). zeniba_net_legacy.h describes
// the guest API, the service it calls and the caller duties.
//
// This file turns Python arguments into service calls and service results
// into the V1 objects, exceptions and values. It parses no URL, checks no
// range and decides no transfer state: those are in the service.
//
// Owner. A call from an instance acts for that instance. A call with no
// instance bound is system code: V1 allowed it everywhere except open().
//
// Objects. A Transfer is a thin handle: the service reference, the owner, and
// the fields that never change. Everything else is read from the service on
// each access. Once a call has seen the transfer ended it keeps that final
// state, so a transfer the service has already forgotten still answers like
// V1's object. At most ZNLG_TRANSFERS wrappers are kept, one per service
// record, so transfer(id) returns the object open() returned.
//
// Locking. Counters use zo_port_lock(). No lock is held while the service,
// zeniba_ops or MicroPython is called.

#include <string.h>

#include "py/mphal.h"
#include "py/objexcept.h"
#include "py/objint.h"
#include "py/runtime.h"
#include "py/smallint.h"

#include "zeniba_ipc_py.h"
#include "zeniba_net_legacy.h"
#include "zeniba_ops.h"

// The unix test build names a header that can replace the allocations below.
#ifdef ZNLG_TEST_HEADER
#include ZNLG_TEST_HEADER
#endif

#ifndef ZNLG_STR_NEW
#define ZNLG_STR_NEW(data, len) mp_obj_new_str((data), (len))
#endif

// V1's transfer phases, for a transfer the service has forgotten.
#define PHASE_END 8
// V1 ERR_CANCELLED and ERR_STOPPED.
#define CODE_CANCELLED 14
#define CODE_STOPPED 15
#define CODE_SHUTDOWN 16

MP_REGISTER_ROOT_POINTER(mp_obj_t znlg_objs[ZNLG_TRANSFERS]);

// After the root pointer on purpose. The MicroPython build lists a source file
// in its qstr scan from the first line it finds in it; text that comes from
// an included header before any line of this file breaks that scan.
#include "zeniba_op_open.h"

static const znlg_service_t *service;
static void *service_ctx;
static znlg_stats_t stats;
// znlg_shutdown() ran since the last znlg_reset().
static bool shut_down;

// V1's NetError.
MP_DEFINE_CONST_OBJ_TYPE(
    znlg_type_NetError,
    MP_QSTR_NetError,
    MP_TYPE_FLAG_NONE,
    make_new, mp_obj_exception_make_new,
    print, mp_obj_exception_print,
    attr, mp_obj_exception_attr,
    parent, &mp_type_Exception
    );

typedef struct {
    mp_obj_base_t base;
    znlg_ref_t ref;
    uint8_t slot;
    uint32_t generation;
    uint16_t id;
    uint16_t port;
    uint32_t op; // operation handle, 0 for direct events
    uint32_t created;
    int32_t deadline_ms;
    int32_t idle_ms;
    bool check_clock;
    bool closed;     // this owner called close()
    bool have_final; // the end was seen
    znlg_live_t final;
    mp_obj_t host;
    mp_obj_t path;
} znlg_transfer_t;

void znlg_bind(const znlg_service_t *svc, void *ctx) {
    service = svc;
    service_ctx = ctx;
}

void znlg_reset(void) {
    uint32_t s = zo_port_lock();
    shut_down = false;
    memset(&stats, 0, sizeof(stats));
    zo_port_unlock(s);
    // The cached wrappers belong to the VM that just ended.
    for (size_t i = 0; i < ZNLG_TRANSFERS; ++i) {
        MP_STATE_VM(znlg_objs)[i] = MP_OBJ_NULL;
    }
}

znlg_stats_t znlg_stats(void) {
    uint32_t s = zo_port_lock();
    znlg_stats_t copy = stats;
    zo_port_unlock(s);
    return copy;
}

static void count(uint32_t *field) {
    uint32_t s = zo_port_lock();
    (*field)++;
    zo_port_unlock(s);
}

// ---- core 0 side ---------------------------------------------------------

int znlg_notify(uint8_t slot, uint32_t generation, uint32_t op, uint16_t kind, uint32_t arg) {
    uint32_t s = zo_port_lock();
    stats.notified++;
    zo_port_unlock(s);
    int rc;
    if (op == 0) {
        count(&stats.direct_posts);
        rc = znlg_port_post(slot, generation, kind, arg);
        if (rc != ZNLG_POST_OK && rc != ZNLG_POST_FULL) {
            rc = ZNLG_POST_STALE;
        }
    } else {
        count(&stats.signals);
        // The runtime merges completions and retries a full queue itself.
        rc = zo_signal(op) == ZO_OK ? ZNLG_POST_OK : ZNLG_POST_STALE;
    }
    if (rc == ZNLG_POST_STALE) {
        count(&stats.stale);
    }
    return rc;
}

void znlg_owner_stopped(uint8_t slot, uint32_t generation) {
    if (service != NULL) {
        service->owner_stopped(service_ctx, slot, generation);
    }
}

void znlg_shutdown(void) {
    shut_down = true;
    if (service != NULL) {
        service->shutdown(service_ctx);
    }
}

// ---- helpers -------------------------------------------------------------

static NORETURN void raise_net(const char *message) {
    mp_raise_msg_varg(&znlg_type_NetError, MP_ERROR_TEXT("%s"), message);
}

// Whether an instance is bound to this thread, and which. zi_port_bound()
// raises when none is; that is the V1 "current() is None" case.
static bool current_instance(uint8_t *slot, uint32_t *generation) {
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        zi_port_bound(slot, generation);
        nlr_pop();
        return true;
    }
    return false;
}

static const znlg_service_t *need_service(void) {
    if (service == NULL) {
        raise_net("no network service");
    }
    return service;
}

static mp_obj_t u64_obj(uint64_t value) {
    if (value <= UINT32_MAX) {
        return mp_obj_new_int_from_uint((uint32_t)value);
    }
    return mp_obj_new_int_from_ull(value);
}

// A Python int as the i32 that legacy.rs takes: out of range is saturated,
// which that module refuses like any other out of range value.
static int32_t saturate(mp_obj_t o) {
    if (mp_obj_is_small_int(o) || mp_obj_is_bool(o)) {
        mp_int_t v = mp_obj_get_int(o);
        return v > INT32_MAX ? INT32_MAX : v < INT32_MIN ? INT32_MIN : (int32_t)v;
    }
    if (mp_obj_is_int(o)) {
        return mp_obj_int_sign(o) < 0 ? INT32_MIN : INT32_MAX;
    }
    // Not an integer: the same TypeError V1's comparison gives, or a float.
    return (int32_t)mp_obj_get_int(o);
}

// ---- Transfer ------------------------------------------------------------

static znlg_transfer_t *transfer_ptr(mp_obj_t self_in) {
    return MP_OBJ_TO_PTR(self_in);
}

static void check_owner(const znlg_transfer_t *self) {
    uint8_t slot;
    uint32_t generation;
    if (current_instance(&slot, &generation) && (slot != self->slot || generation != self->generation)) {
        raise_net("not the owner");
    }
}

// The live state: from the service, or the final one once it was seen.
static void live_state(znlg_transfer_t *self, znlg_live_t *out) {
    if (self->have_final) {
        *out = self->final;
        return;
    }
    const znlg_service_t *svc = service;
    int rc = svc != NULL ? svc->live(service_ctx, &self->ref, out) : ZNLG_E_STALE;
    if (rc == ZNLG_OK) {
        if (out->ended) {
            self->final = *out;
            self->final.available = 0;
            self->have_final = true;
        }
        return;
    }
    // The service forgot it, which happens only after an end. This object
    // never saw that end: it ended by the owner's close or the owner's stop.
    memset(out, 0, sizeof(*out));
    out->phase = PHASE_END;
    out->ended = true;
    out->closed = self->closed;
    out->code = self->closed ? CODE_CANCELLED : shut_down ? CODE_SHUTDOWN : CODE_STOPPED;
    out->length = -1;
    self->final = *out;
    self->have_final = true;
}

static mp_obj_t transfer_available(mp_obj_t self_in) {
    znlg_live_t live;
    live_state(transfer_ptr(self_in), &live);
    return mp_obj_new_int_from_uint(live.available);
}
static MP_DEFINE_CONST_FUN_OBJ_1(transfer_available_obj, transfer_available);

static mp_obj_t transfer_readinto(mp_obj_t self_in, mp_obj_t buf_in) {
    znlg_transfer_t *self = transfer_ptr(self_in);
    check_owner(self);
    if (self->closed) {
        raise_net("closed");
    }
    mp_buffer_info_t buf;
    mp_get_buffer_raise(buf_in, &buf, MP_BUFFER_WRITE);
    const znlg_service_t *svc = service;
    int32_t n = svc != NULL ? svc->read(service_ctx, &self->ref, buf.buf, (uint32_t)buf.len) : ZNLG_E_STALE;
    if (n == ZNLG_E_CLOSED) {
        raise_net("closed");
    }
    // A transfer the service forgot has nothing waiting.
    return MP_OBJ_NEW_SMALL_INT(n < 0 ? 0 : n);
}
static MP_DEFINE_CONST_FUN_OBJ_2(transfer_readinto_obj, transfer_readinto);

static mp_obj_t transfer_close(mp_obj_t self_in) {
    znlg_transfer_t *self = transfer_ptr(self_in);
    check_owner(self);
    if (self->closed) {
        return mp_const_none;
    }
    self->closed = true;
    const znlg_service_t *svc = service;
    if (svc != NULL) {
        (void)svc->close(service_ctx, &self->ref);
    }
    // The owner also gives back its operation handle, which drops a
    // completion already queued for it. Only the owner can cancel it.
    uint8_t slot;
    uint32_t generation;
    if (self->op != 0 && current_instance(&slot, &generation)) {
        if (zo_close(self->op, slot, generation) == ZO_OK) {
            zi_port_roots(slot)[ZO_HANDLE_INDEX(self->op)] = MP_OBJ_NULL;
        }
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(transfer_close_obj, transfer_close);

static mp_obj_t transfer_result(mp_obj_t self_in) {
    znlg_live_t live;
    live_state(transfer_ptr(self_in), &live);
    if (!live.ended) {
        return mp_const_none;
    }
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(live.code), u64_obj(live.detail)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(transfer_result_obj, transfer_result);

static mp_obj_t transfer_header(mp_obj_t self_in, mp_obj_t name_in) {
    znlg_transfer_t *self = transfer_ptr(self_in);
    // V1 looks name.lower() up in a dict: an object without lower() raises
    // AttributeError and anything that does not lower to a str is absent.
    mp_obj_t lowered = mp_call_function_0(mp_load_attr(name_in, MP_QSTR_lower));
    if (!mp_obj_is_str(lowered) || service == NULL) {
        return mp_const_none;
    }
    size_t n;
    const char *name = mp_obj_str_get_data(lowered, &n);
    if (n > ZNLG_HEADER_MAX) {
        return mp_const_none;
    }
    uint8_t value[ZNLG_HEADER_MAX];
    int32_t len = service->header(service_ctx, &self->ref, (const uint8_t *)name, (uint32_t)n, value, sizeof(value));
    if (len < 0) {
        return mp_const_none;
    }
    return mp_obj_new_str((const char *)value, (size_t)len);
}
static MP_DEFINE_CONST_FUN_OBJ_2(transfer_header_obj, transfer_header);

static const mp_rom_map_elem_t transfer_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR_available), MP_ROM_PTR(&transfer_available_obj) },
    { MP_ROM_QSTR(MP_QSTR_readinto), MP_ROM_PTR(&transfer_readinto_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&transfer_close_obj) },
    { MP_ROM_QSTR(MP_QSTR_result), MP_ROM_PTR(&transfer_result_obj) },
    { MP_ROM_QSTR(MP_QSTR_header), MP_ROM_PTR(&transfer_header_obj) },
};
static MP_DEFINE_CONST_DICT(transfer_locals, transfer_locals_table);

// The read-only properties. A store fails with AttributeError. Anything that
// is not a property goes on to the methods.
static void transfer_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    znlg_transfer_t *self = transfer_ptr(self_in);
    switch (attr) {
        case MP_QSTR_id:
            dest[0] = MP_OBJ_NEW_SMALL_INT(self->id);
            return;
        case MP_QSTR_owner: {
            mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(self->slot), mp_obj_new_int_from_uint(self->generation)};
            dest[0] = mp_obj_new_tuple(2, items);
            return;
        }
        case MP_QSTR_op:
            dest[0] = self->op == 0 ? mp_const_none : mp_obj_new_int_from_uint(self->op);
            return;
        case MP_QSTR_host:
            dest[0] = self->host;
            return;
        case MP_QSTR_port:
            dest[0] = MP_OBJ_NEW_SMALL_INT(self->port);
            return;
        case MP_QSTR_path:
            dest[0] = self->path;
            return;
        case MP_QSTR_check_clock:
            dest[0] = mp_obj_new_bool(self->check_clock);
            return;
        case MP_QSTR_deadline_ms:
            dest[0] = MP_OBJ_NEW_SMALL_INT(self->deadline_ms);
            return;
        case MP_QSTR_idle_ms:
            dest[0] = MP_OBJ_NEW_SMALL_INT(self->idle_ms);
            return;
        case MP_QSTR_created:
            dest[0] = mp_obj_new_int_from_uint(self->created);
            return;
        case MP_QSTR_phase:
        case MP_QSTR_code:
        case MP_QSTR_detail:
        case MP_QSTR_status:
        case MP_QSTR_length:
        case MP_QSTR_received:
        case MP_QSTR_delivered:
        case MP_QSTR_closed:
        case MP_QSTR_ended: {
            znlg_live_t live;
            live_state(self, &live);
            switch (attr) {
                case MP_QSTR_phase:
                    dest[0] = MP_OBJ_NEW_SMALL_INT(live.phase);
                    break;
                case MP_QSTR_code:
                    dest[0] = MP_OBJ_NEW_SMALL_INT(live.code);
                    break;
                case MP_QSTR_detail:
                    dest[0] = u64_obj(live.detail);
                    break;
                case MP_QSTR_status:
                    dest[0] = MP_OBJ_NEW_SMALL_INT(live.status);
                    break;
                case MP_QSTR_length:
                    dest[0] = mp_obj_new_int(live.length);
                    break;
                case MP_QSTR_received:
                    dest[0] = u64_obj(live.received);
                    break;
                case MP_QSTR_delivered:
                    dest[0] = u64_obj(live.delivered);
                    break;
                case MP_QSTR_closed:
                    dest[0] = mp_obj_new_bool(self->closed || live.closed);
                    break;
                default:
                    dest[0] = mp_obj_new_bool(live.ended);
                    break;
            }
            return;
        }
        default:
            dest[1] = MP_OBJ_SENTINEL;
            return;
    }
}

static MP_DEFINE_CONST_OBJ_TYPE(
    znlg_transfer_type,
    MP_QSTR_Transfer,
    MP_TYPE_FLAG_NONE,
    attr, transfer_attr,
    locals_dict, &transfer_locals
    );

// The wrapper for a record, from the cache if it is the same transfer.
static mp_obj_t wrapper_for(const znlg_info_t *info) {
    mp_obj_t cached = MP_STATE_VM(znlg_objs)[info->ref.index];
    if (cached != MP_OBJ_NULL) {
        znlg_transfer_t *c = transfer_ptr(cached);
        if (c->ref.sequence == info->ref.sequence && c->slot == info->slot && c->generation == info->generation) {
            return cached;
        }
    }
    znlg_transfer_t *t = mp_obj_malloc(znlg_transfer_t, &znlg_transfer_type);
    t->ref = info->ref;
    t->slot = info->slot;
    t->generation = info->generation;
    t->id = info->id;
    t->port = info->port;
    t->op = info->op;
    t->created = info->created;
    t->deadline_ms = info->deadline_ms;
    t->idle_ms = info->idle_ms;
    t->check_clock = info->check_clock;
    t->closed = false;
    t->have_final = false;
    t->host = mp_const_none;
    t->path = mp_const_none;
    mp_obj_t self = MP_OBJ_FROM_PTR(t);
    // Rooted by the local, not yet by the cache: a raise here leaves no entry.
    t->host = ZNLG_STR_NEW(info->host, info->host_len);
    t->path = ZNLG_STR_NEW(info->path, info->path_len);
    MP_STATE_VM(znlg_objs)[info->ref.index] = self;
    return self;
}

// ---- Facade --------------------------------------------------------------

static void release_operation(uint8_t slot, uint32_t generation, uint32_t handle) {
    if (zo_close(handle, slot, generation) == ZO_OK) {
        count(&stats.op_released);
    }
    zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
}

// Opens the operation entry of the callback path. V1 wraps the runtime's
// RuntimeError as NetError("no free operation handle: ...").
static uint32_t open_callback_entry(uint8_t slot, uint32_t generation, mp_obj_t callback) {
    mp_obj_t handle_obj = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        handle_obj = zr_open_operation(slot, generation, ZO_KIND_NATIVE, callback,
            zi_port_roots(slot), NULL, 0, 0);
        nlr_pop();
    } else {
        mp_obj_t exc = MP_OBJ_FROM_PTR(nlr.ret_val);
        if (mp_obj_is_exact_type(exc, &mp_type_RuntimeError)) {
            count(&stats.op_refused);
            mp_obj_t text = mp_obj_exception_get_value(exc);
            mp_raise_msg_varg(&znlg_type_NetError, MP_ERROR_TEXT("no free operation handle: %s"),
                mp_obj_is_str(text) ? mp_obj_str_get_str(text) : "");
        }
        nlr_jump(nlr.ret_val);
    }
    return (uint32_t)mp_obj_get_int_truncated(handle_obj);
}

static mp_obj_t facade_open(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_url, ARG_deadline_ms, ARG_idle_ms, ARG_callback };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_url, MP_ARG_REQUIRED | MP_ARG_OBJ, { .u_rom_obj = MP_ROM_NONE } },
        { MP_QSTR_deadline_ms, MP_ARG_OBJ, { .u_rom_obj = MP_ROM_INT(ZNLG_DEADLINE_MS) } },
        { MP_QSTR_idle_ms, MP_ARG_OBJ, { .u_rom_obj = MP_ROM_INT(ZNLG_IDLE_MS) } },
        { MP_QSTR_callback, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_rom_obj = MP_ROM_NONE } },
    };
    mp_arg_val_t args[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, MP_ARRAY_SIZE(allowed), allowed, args);

    uint8_t slot;
    uint32_t generation;
    if (!current_instance(&slot, &generation)) {
        mp_raise_ValueError(MP_ERROR_TEXT("system code must name an owner"));
    }
    const znlg_service_t *svc = need_service();

    znlg_open_t open;
    memset(&open, 0, sizeof(open));
    open.slot = slot;
    open.generation = generation;
    if (!mp_obj_is_str(args[ARG_url].u_obj)) {
        mp_raise_ValueError(MP_ERROR_TEXT("url"));
    }
    size_t url_len;
    open.url = mp_obj_str_get_data(args[ARG_url].u_obj, &url_len);
    open.url_len = (uint32_t)url_len;
    open.buffer = ZNLG_BUFFER;
    open.deadline_ms = saturate(args[ARG_deadline_ms].u_obj);
    open.idle_ms = saturate(args[ARG_idle_ms].u_obj);
    open.check_clock = true;

    const char *message = "";
    if (svc->validate(service_ctx, &open, &message) != ZNLG_OK) {
        mp_raise_msg_varg(&mp_type_ValueError, MP_ERROR_TEXT("%s"), message);
    }

    // The operation entry comes first, so the service never holds a transfer
    // without its handle. Direct events use none.
    mp_obj_t callback = args[ARG_callback].u_obj;
    uint32_t entry = 0;
    if (callback != mp_const_none) {
        entry = open_callback_entry(slot, generation, callback);
    }
    open.op = entry;

    znlg_open_result_t result;
    memset(&result, 0, sizeof(result));
    int rc = svc->open(service_ctx, &open, &result);
    if (rc != ZNLG_OK) {
        if (entry != 0) {
            release_operation(slot, generation, entry);
        }
        if (rc == ZNLG_E_FULL) {
            count(&stats.refused);
            raise_net("no free transfer handle");
        }
        if (rc == ZNLG_E_MEMORY) {
            mp_raise_type(&mp_type_MemoryError);
        }
        mp_raise_msg_varg(&mp_type_ValueError, MP_ERROR_TEXT("%s"), result.message != NULL ? result.message : "url");
    }
    count(&stats.opened);

    // The transfer exists. If the object cannot be built, close it: it ends
    // silently and the entry goes back.
    mp_obj_t obj = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        obj = wrapper_for(&result.info);
        nlr_pop();
    } else {
        (void)svc->close(service_ctx, &result.info.ref);
        if (entry != 0) {
            release_operation(slot, generation, entry);
        }
        count(&stats.rolled_back);
        nlr_jump(nlr.ret_val);
    }
    return obj;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(facade_open_obj, 2, facade_open);

static mp_obj_t facade_transfer(mp_obj_t self_in, mp_obj_t tid_in) {
    (void)self_in;
    uint8_t slot;
    uint32_t generation;
    // V1 compares ids, so any other value finds nothing. System code finds the
    // transfer of any owner.
    if (service == NULL || !mp_obj_is_small_int(tid_in)) {
        return mp_const_none;
    }
    if (!current_instance(&slot, &generation)) {
        slot = ZNLG_ANY_OWNER;
        generation = 0;
    }
    mp_int_t tid = MP_OBJ_SMALL_INT_VALUE(tid_in);
    if (tid < 1 || tid > 0xFFFF) {
        return mp_const_none;
    }
    znlg_info_t info;
    if (service->find(service_ctx, slot, generation, (uint16_t)tid, &info) != ZNLG_OK) {
        return mp_const_none;
    }
    return wrapper_for(&info);
}
static MP_DEFINE_CONST_FUN_OBJ_2(facade_transfer_obj, facade_transfer);

static mp_obj_t facade_end_id(mp_obj_t self_in, mp_obj_t arg) {
    (void)self_in;
    return MP_OBJ_NEW_SMALL_INT((uint32_t)mp_obj_get_int_truncated(arg) & 0xFFFFu);
}
static MP_DEFINE_CONST_FUN_OBJ_2(facade_end_id_obj, facade_end_id);

static mp_obj_t facade_end_code(mp_obj_t self_in, mp_obj_t arg) {
    (void)self_in;
    return MP_OBJ_NEW_SMALL_INT(((uint32_t)mp_obj_get_int_truncated(arg) >> 16) & 0xFFu);
}
static MP_DEFINE_CONST_FUN_OBJ_2(facade_end_code_obj, facade_end_code);

// time.ticks_ms() and time.ticks_diff() of extmod/modtime.c, which V1's
// facade returned from the port.
static mp_obj_t facade_ticks_ms(mp_obj_t self_in) {
    (void)self_in;
    return MP_OBJ_NEW_SMALL_INT(mp_hal_ticks_ms() & (MICROPY_PY_TIME_TICKS_PERIOD - 1));
}
static MP_DEFINE_CONST_FUN_OBJ_1(facade_ticks_ms_obj, facade_ticks_ms);

static mp_obj_t facade_ticks_diff(mp_obj_t self_in, mp_obj_t end_in, mp_obj_t start_in) {
    (void)self_in;
    mp_uint_t start = mp_obj_get_int(start_in);
    mp_uint_t end = mp_obj_get_int(end_in);
    mp_int_t diff = ((end - start + MICROPY_PY_TIME_TICKS_PERIOD / 2) & (MICROPY_PY_TIME_TICKS_PERIOD - 1))
        - MICROPY_PY_TIME_TICKS_PERIOD / 2;
    return MP_OBJ_NEW_SMALL_INT(diff);
}
static MP_DEFINE_CONST_FUN_OBJ_3(facade_ticks_diff_obj, facade_ticks_diff);

static const mp_rom_map_elem_t facade_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR_EV_NET), MP_ROM_INT(ZNLG_EV_NET) },
    { MP_ROM_QSTR(MP_QSTR_EV_READABLE), MP_ROM_INT(ZNLG_EV_READABLE) },
    { MP_ROM_QSTR(MP_QSTR_EV_END), MP_ROM_INT(ZNLG_EV_END) },
    { MP_ROM_QSTR(MP_QSTR_OK), MP_ROM_INT(ZNLG_OK) },
    { MP_ROM_QSTR(MP_QSTR_NetError), MP_ROM_PTR(&znlg_type_NetError) },
    { MP_ROM_QSTR(MP_QSTR_open), MP_ROM_PTR(&facade_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_transfer), MP_ROM_PTR(&facade_transfer_obj) },
    { MP_ROM_QSTR(MP_QSTR_end_id), MP_ROM_PTR(&facade_end_id_obj) },
    { MP_ROM_QSTR(MP_QSTR_end_code), MP_ROM_PTR(&facade_end_code_obj) },
    { MP_ROM_QSTR(MP_QSTR_ticks_ms), MP_ROM_PTR(&facade_ticks_ms_obj) },
    { MP_ROM_QSTR(MP_QSTR_ticks_diff), MP_ROM_PTR(&facade_ticks_diff_obj) },
};
static MP_DEFINE_CONST_DICT(facade_locals, facade_locals_table);

static MP_DEFINE_CONST_OBJ_TYPE(
    znlg_facade_type,
    MP_QSTR_Facade,
    MP_TYPE_FLAG_NONE,
    locals_dict, &facade_locals
    );

static const mp_obj_base_t facade_instance = { &znlg_facade_type };

mp_obj_t znlg_facade(void) {
    return MP_OBJ_FROM_PTR(&facade_instance);
}

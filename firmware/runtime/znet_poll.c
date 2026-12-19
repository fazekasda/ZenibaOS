// SPDX-License-Identifier: Apache-2.0
//
// The poll ioctl of the managed sockets and the `_znet_poll` module (task
// N58). znet_poll.h describes the guest API, the flags and the guard against
// blocking waits.
//
// A poller holds the objects it was given and their masks in fixed storage.
// A pass asks each object once through its stream ioctl; for a managed
// socket that is znpl_socket_poll(), which asks the service once through
// znsk_ready() (znet_socket.c). Nothing in a pass waits, loops on an object
// or allocates except the result list.

#include <string.h>

#include "py/mperrno.h"
#include "py/runtime.h"
#include "py/stream.h"

#include "znet_poll.h"
#include "znet_socket.h"

// The service's bits are the port's bits, so the ioctl returns them as they
// are.
_Static_assert(ZNSK_READY_IN == MP_STREAM_POLL_RD, "IN");
_Static_assert(ZNSK_READY_OUT == MP_STREAM_POLL_WR, "OUT");
_Static_assert(ZNSK_READY_ERR == MP_STREAM_POLL_ERR, "ERR");
_Static_assert(ZNSK_READY_HUP == MP_STREAM_POLL_HUP, "HUP");
_Static_assert(ZNSK_READY_NVAL == MP_STREAM_POLL_NVAL, "NVAL");

// Reported whether the mask asks for them.
#define ALWAYS (MP_STREAM_POLL_ERR | MP_STREAM_POLL_HUP | MP_STREAM_POLL_NVAL)
// What a mask may ask for.
#define ASKABLE (MP_STREAM_POLL_RD | MP_STREAM_POLL_WR | MP_STREAM_POLL_ERR | MP_STREAM_POLL_HUP)

static znpl_stats_t stats;

#define COUNT(field) ((void)__atomic_fetch_add(&stats.field, 1u, __ATOMIC_RELAXED))

znpl_stats_t znpl_stats(void) {
    znpl_stats_t copy;
    copy.polls = __atomic_load_n(&stats.polls, __ATOMIC_RELAXED);
    copy.rejected = __atomic_load_n(&stats.rejected, __ATOMIC_RELAXED);
    return copy;
}

void znpl_reset(void) {
    stats.polls = 0;
    stats.rejected = 0;
}

// ---- the ioctl -----------------------------------------------------------

mp_uint_t znpl_socket_poll(mp_obj_t sock, uintptr_t requested, int *errcode) {
    uint32_t ready;
    int err = znsk_ready(sock, &ready);
    if (err != 0) {
        *errcode = err;
        return MP_STREAM_ERROR;
    }
    return ready & (requested | ALWAYS);
}

// ---- the poller ----------------------------------------------------------

typedef struct {
    mp_obj_base_t base;
    uint8_t count;
    bool busy; // a pass is running: its objects may call back into the poller
    uint8_t events[ZNPL_WATCH_MAX];
    mp_obj_t obj[ZNPL_WATCH_MAX];
} znpl_poll_t;

static znpl_poll_t *poll_ptr(mp_obj_t self_in) {
    return MP_OBJ_TO_PTR(self_in);
}

// The index of an object by identity, or -1.
static int find(const znpl_poll_t *self, mp_obj_t obj) {
    for (unsigned i = 0; i < self->count; ++i) {
        if (self->obj[i] == obj) {
            return (int)i;
        }
    }
    return -1;
}

// A pass asks Python-level objects (io.IOBase subclasses) whose ioctl is guest
// code, which can call back into this poller. While a pass runs, every call on
// the same poller raises OSError(EBUSY) and changes nothing, so the pass reads
// arrays no one else writes.
static void check_idle(const znpl_poll_t *self) {
    if (self->busy) {
        mp_raise_OSError(MP_EBUSY);
    }
}

// register(obj[, eventmask])
static mp_obj_t znpl_register(size_t n_args, const mp_obj_t *args) {
    znpl_poll_t *self = poll_ptr(args[0]);
    check_idle(self);
    mp_obj_t obj = args[1];
    uint8_t events = (uint8_t)(n_args > 2 ? (mp_obj_get_int(args[2]) & ASKABLE) : (MP_STREAM_POLL_RD | MP_STREAM_POLL_WR));
    (void)mp_get_stream_raise(obj, MP_STREAM_OP_IOCTL);
    int at = find(self, obj);
    if (at >= 0) {
        self->events[at] = events;
        return mp_const_none;
    }
    if (self->count >= ZNPL_WATCH_MAX) {
        mp_raise_OSError(MP_ENOMEM);
    }
    self->obj[self->count] = obj;
    self->events[self->count] = events;
    self->count++;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(znpl_register_obj, 2, 3, znpl_register);

// unregister(obj): nothing for an object that is not registered.
static mp_obj_t znpl_unregister(mp_obj_t self_in, mp_obj_t obj) {
    znpl_poll_t *self = poll_ptr(self_in);
    check_idle(self);
    int at = find(self, obj);
    if (at >= 0) {
        for (unsigned i = (unsigned)at; i + 1u < self->count; ++i) {
            self->obj[i] = self->obj[i + 1u];
            self->events[i] = self->events[i + 1u];
        }
        self->count--;
        self->obj[self->count] = MP_OBJ_NULL;
        self->events[self->count] = 0;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(znpl_unregister_obj, znpl_unregister);

// modify(obj, eventmask)
static mp_obj_t znpl_modify(mp_obj_t self_in, mp_obj_t obj, mp_obj_t mask) {
    znpl_poll_t *self = poll_ptr(self_in);
    check_idle(self);
    int at = find(self, obj);
    if (at < 0) {
        mp_raise_OSError(MP_ENOENT);
    }
    self->events[at] = (uint8_t)(mp_obj_get_int(mask) & ASKABLE);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(znpl_modify_obj, znpl_modify);

// One pass, with the poller marked busy by the caller.
static mp_obj_t pass(znpl_poll_t *self) {
    uint32_t flags[ZNPL_WATCH_MAX];
    size_t ready = 0;
    for (unsigned i = 0; i < self->count; ++i) {
        const mp_stream_p_t *stream_p = mp_get_stream_raise(self->obj[i], MP_STREAM_OP_IOCTL);
        int errcode = 0;
        mp_uint_t got = stream_p->ioctl(self->obj[i], MP_STREAM_POLL, self->events[i], &errcode);
        if (got == MP_STREAM_ERROR) {
            mp_raise_OSError(errcode);
        }
        flags[i] = (uint32_t)got;
        ready += got != 0;
    }
    mp_obj_t list = mp_obj_new_list(ready, NULL);
    mp_obj_list_t *out = MP_OBJ_TO_PTR(list);
    size_t n = 0;
    for (unsigned i = 0; i < self->count && n < ready; ++i) {
        if (flags[i] != 0) {
            mp_obj_t pair[2] = { self->obj[i], MP_OBJ_NEW_SMALL_INT(flags[i]) };
            out->items[n++] = mp_obj_new_tuple(2, pair);
        }
    }
    return list;
}

// poll(0) -> [(obj, flags), ...]
static mp_obj_t znpl_poll(size_t n_args, const mp_obj_t *args) {
    znpl_poll_t *self = poll_ptr(args[0]);
    // Only the timeout 0 is allowed: nothing here waits. A value that is no
    // integer is a TypeError and is not counted.
    if (n_args < 2 || args[1] == mp_const_none || mp_obj_get_int(args[1]) != 0) {
        COUNT(rejected);
        mp_raise_OSError(MP_EOPNOTSUPP);
    }
    // A pass started from inside a pass is refused, not nested.
    check_idle(self);
    COUNT(polls);
    self->busy = true;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t list = pass(self);
        nlr_pop();
        self->busy = false;
        return list;
    }
    // An exception from an object, or an allocation failure: the poller is
    // usable again.
    self->busy = false;
    nlr_jump(nlr.ret_val);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(znpl_poll_obj, 1, 2, znpl_poll);

static const mp_rom_map_elem_t znpl_poll_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR_register), MP_ROM_PTR(&znpl_register_obj) },
    { MP_ROM_QSTR(MP_QSTR_unregister), MP_ROM_PTR(&znpl_unregister_obj) },
    { MP_ROM_QSTR(MP_QSTR_modify), MP_ROM_PTR(&znpl_modify_obj) },
    { MP_ROM_QSTR(MP_QSTR_poll), MP_ROM_PTR(&znpl_poll_obj) },
};
static MP_DEFINE_CONST_DICT(znpl_poll_locals, znpl_poll_locals_table);

static MP_DEFINE_CONST_OBJ_TYPE(
    znpl_poll_type,
    MP_QSTR_poll,
    MP_TYPE_FLAG_NONE,
    locals_dict, &znpl_poll_locals
    );

static mp_obj_t znpl_new_poll(void) {
    znpl_poll_t *self = mp_obj_malloc(znpl_poll_t, &znpl_poll_type);
    self->count = 0;
    self->busy = false;
    memset(self->events, 0, sizeof(self->events));
    for (unsigned i = 0; i < ZNPL_WATCH_MAX; ++i) {
        self->obj[i] = MP_OBJ_NULL;
    }
    return MP_OBJ_FROM_PTR(self);
}
static MP_DEFINE_CONST_FUN_OBJ_0(znpl_new_poll_obj, znpl_new_poll);

// ---- module --------------------------------------------------------------

static const mp_rom_map_elem_t znpl_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__znet_poll) },
    { MP_ROM_QSTR(MP_QSTR_poll), MP_ROM_PTR(&znpl_new_poll_obj) },
    { MP_ROM_QSTR(MP_QSTR_POLLIN), MP_ROM_INT(MP_STREAM_POLL_RD) },
    { MP_ROM_QSTR(MP_QSTR_POLLOUT), MP_ROM_INT(MP_STREAM_POLL_WR) },
    { MP_ROM_QSTR(MP_QSTR_POLLERR), MP_ROM_INT(MP_STREAM_POLL_ERR) },
    { MP_ROM_QSTR(MP_QSTR_POLLHUP), MP_ROM_INT(MP_STREAM_POLL_HUP) },
    { MP_ROM_QSTR(MP_QSTR_POLLNVAL), MP_ROM_INT(MP_STREAM_POLL_NVAL) },
};
static MP_DEFINE_CONST_DICT(znpl_globals, znpl_globals_table);

const mp_obj_module_t znpl_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&znpl_globals,
};

MP_REGISTER_MODULE(MP_QSTR__znet_poll, znpl_module);

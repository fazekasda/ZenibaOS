// SPDX-License-Identifier: Apache-2.0
//
// The HTTP server binding of `znet` (task N68). znet_http_server.h describes
// the guest API, the service it needs and the caller duties.
//
// This file owns guest objects, the bounded per-peer body and transmit
// buffers, the event queue and the transport adapter. All HTTP parsing,
// session fairness, deadlines, reply framing and stale-token rules are in
// firmware/src/net/ffi/http.rs and the N65 to N67 Rust modules.

#include <stddef.h>
#include <string.h>

#include "py/mperrno.h"
#include "py/obj.h"
#include "py/objlist.h"
#include "py/objstr.h"
#include "py/objtuple.h"
#include "py/runtime.h"

#include "net_abi.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"
#include "znet_http_server.h"

// The Rust FFI records and functions, firmware/src/net/ffi/http.rs.
typedef struct {
    uint32_t kind, slot, generation, sequence, status, reason;
} znh_zevent_t;

typedef struct {
    uint32_t consumed, body_written;
    znh_zevent_t event;
} znh_zreceived_t;

typedef struct {
    uint32_t sent, end;
    znh_zevent_t event;
} znh_zsent_t;

typedef struct {
    uint32_t taken, end;
    znh_zevent_t event;
} znh_zwritten_t;

uint32_t znx_http_reset(void);
int32_t znx_http_open(uint32_t service, uint32_t class, uint32_t now, uint32_t *slot, uint32_t *generation);
int32_t znx_http_closed(uint32_t service, uint32_t slot, uint32_t generation);
int32_t znx_http_count(uint32_t service, uint32_t class);
int32_t znx_http_state(uint32_t service, uint32_t slot, uint32_t generation);
int32_t znx_http_receive(uint32_t service, uint32_t slot, uint32_t generation, uint32_t now,
    const uint8_t *input, uint32_t in_len, uint8_t *body_out, uint32_t body_cap, znh_zreceived_t *out);
int32_t znx_http_eof(uint32_t service, uint32_t slot, uint32_t generation, znh_zevent_t *out);
int32_t znx_http_expire(uint32_t service, uint32_t now, znh_zevent_t *out, uint32_t cap);
int32_t znx_http_reply(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    uint32_t status, const uint8_t *ctype, uint32_t ctype_len, const uint8_t *body, uint32_t body_len,
    uint32_t declared, uint32_t declared_length, uint32_t keep_alive);
int32_t znx_http_write_body(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    uint32_t now, const uint8_t *data, uint32_t len, uint8_t *out, uint32_t out_cap, znh_zwritten_t *res);
int32_t znx_http_send(uint32_t service, uint32_t slot, uint32_t generation, uint32_t now,
    uint8_t *out, uint32_t cap, znh_zsent_t *res);
int32_t znx_http_method(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    uint8_t *out, uint32_t cap);
int32_t znx_http_path(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    uint8_t *out, uint32_t cap);
int32_t znx_http_header(uint32_t service, uint32_t slot, uint32_t generation, uint32_t sequence,
    const uint8_t *name, uint32_t name_len, uint8_t *out, uint32_t cap);

// Rooted server objects. The tab is fixed and matched by index and generation.
MP_REGISTER_ROOT_POINTER(mp_obj_t znht_roots[ZNHT_MAX_SERVERS]);

typedef struct {
    mp_obj_base_t base;
    uint32_t service;
    uint32_t generation;
    uint32_t owner_generation;
    uint32_t listener;
    uint16_t port;
    uint8_t slot;        // owner slot
    uint8_t clients;
    uint8_t server_slot;
    bool open;
} http_server_t;

typedef struct {
    mp_obj_base_t base;
    uint32_t service;
    uint32_t server_generation;
    uint32_t owner_generation;
    uint32_t peer_generation;
    uint32_t sequence;
    uint8_t server_slot;
    uint8_t slot;        // owner slot
    uint8_t peer_slot;
    bool open;
} http_request_t;

typedef struct {
    bool used;
    uint32_t generation;
    bool close_pending;
    http_server_t *obj;
} server_entry_t;

typedef struct {
    bool used;
    int8_t server_slot;
    uint32_t server_generation;
    uint8_t owner_slot;
    uint32_t owner_generation;
    uint32_t service;
    uint32_t conn;
    uint8_t peer_slot;
    uint32_t peer_generation;
    bool durable;
    uint32_t event_seq;
    uint32_t request_sequence;
    bool has_request;
    bool request_replied;
    bool request_declared;
    bool request_finished;
    uint32_t declared_left;
    uint8_t in[ZNHT_READ_STEP];
    uint32_t in_len;
    uint8_t tx[ZNHT_READ_STEP];
    uint32_t tx_len;
    bool eof_pending;
    bool eof_sent;
    bool finish_after_tx;
    uint32_t body_len;
    uint32_t body_read;
} peer_t;

typedef struct {
    uint8_t kind;       // ZNHT_EVENT_*
    uint8_t owner_slot;
    uint32_t owner_generation;
    uint8_t server_slot;
    uint32_t server_generation;
    uint32_t service;
    uint8_t peer_slot;
    uint32_t peer_generation;
    uint32_t request_sequence;
} http_event_t;

typedef struct {
    http_event_t items[ZNHT_EVENTS_MAX];
    uint8_t head;
    uint8_t count;
} event_queue_t;

static const znht_transport_t *transport;
static void *transport_ctx;
static uint32_t service_gen;
static uint32_t last_now;
static uint32_t next_server_gen;
static server_entry_t servers[ZNHT_MAX_SERVERS];
static peer_t peers[ZNHT_MAX_PEERS];
static event_queue_t queues[ZO_SLOTS];
static uint8_t peer_cursor;
static znht_stats_t stats;
static uint8_t body_store[ZNHT_MAX_PEERS][ZNHT_BODY_MAX];

static void raise_ffi(int32_t rc) {
    switch (rc) {
        case ZNHT_E_STALE:
        case ZNHT_E_STATE:
        case ZNHT_E_INVAL:
            mp_raise_OSError(MP_EBADF);
        case ZNHT_E_FULL:
            mp_raise_OSError(MP_ENOMEM);
        case ZNHT_E_REPLY:
            mp_raise_ValueError(MP_ERROR_TEXT("invalid reply"));
        case ZNHT_E_OUTPUT:
            mp_raise_OSError(MP_EINVAL);
        default:
            mp_raise_OSError(MP_EIO);
    }
}

static const znht_transport_t *need_transport(void) {
    if (transport == NULL) {
        mp_raise_OSError(MP_ENODEV);
    }
    if (service_gen == 0) {
        service_gen = znx_http_reset();
    }
    return transport;
}

static bool current_instance(uint8_t *slot, uint32_t *generation) {
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        zi_port_bound(slot, generation);
        nlr_pop();
        return true;
    }
    return false;
}

static bool owner_ok(uint8_t slot, uint32_t generation) {
    uint8_t cur_slot;
    uint32_t cur_gen;
    return !current_instance(&cur_slot, &cur_gen) || (cur_slot == slot && cur_gen == generation);
}

static void signal_owner(uint8_t slot, uint32_t generation) {
    uint32_t handle;
    if (zno_watching(slot, generation, &handle)) {
        (void)zo_signal(handle);
    }
}

// ---- event queue ---------------------------------------------------------

static bool queue_push(const http_event_t *event) {
    if (event->owner_slot >= ZO_SLOTS) {
        return false;
    }
    event_queue_t *q = &queues[event->owner_slot];
    if (q->count >= ZNHT_EVENTS_MAX) {
        stats.events_dropped++;
        return false;
    }
    uint8_t at = (uint8_t)((q->head + q->count) % ZNHT_EVENTS_MAX);
    q->items[at] = *event;
    q->count++;
    signal_owner(event->owner_slot, event->owner_generation);
    return true;
}

static bool queue_pop(uint8_t slot, http_event_t *out) {
    if (slot >= ZO_SLOTS) {
        return false;
    }
    event_queue_t *q = &queues[slot];
    if (q->count == 0) {
        return false;
    }
    *out = q->items[q->head];
    q->head = (uint8_t)((q->head + 1) % ZNHT_EVENTS_MAX);
    q->count--;
    return true;
}

static bool queue_has(uint8_t slot) {
    return slot < ZO_SLOTS && queues[slot].count != 0;
}

static void queue_clear(uint8_t slot) {
    if (slot >= ZO_SLOTS) {
        return;
    }
    memset(&queues[slot], 0, sizeof(queues[slot]));
}

// ---- peers ---------------------------------------------------------------

static peer_t *peer_by_token(uint32_t slot, uint32_t generation) {
    if (slot >= ZNHT_MAX_PEERS) {
        return NULL;
    }
    peer_t *p = &peers[slot];
    if (!p->used || p->peer_generation != generation) {
        return NULL;
    }
    return p;
}

static peer_t *peer_by_conn(uint32_t conn) {
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        if (peers[i].used && peers[i].conn == conn) {
            return &peers[i];
        }
    }
    return NULL;
}

static void peer_detach(peer_t *p, bool close_transport) {
    if (!p->used) {
        return;
    }
    uint32_t conn = p->conn;
    uint32_t svc = p->service;
    uint8_t slot = p->peer_slot;
    uint32_t gen = p->peer_generation;
    p->used = false;
    p->conn = 0;
    p->in_len = 0;
    p->tx_len = 0;
    p->body_len = 0;
    p->body_read = 0;
    p->has_request = false;
    if (close_transport && transport != NULL) {
        stats.transport_closes++;
        transport->close(transport_ctx, conn);
    }
    if (svc != 0 && svc == service_gen) {
        (void)znx_http_closed(svc, slot, gen);
    }
    stats.peers_closed++;
}

void znht_conn_closed(uint32_t conn) {
    peer_t *p = peer_by_conn(conn);
    if (p != NULL) {
        peer_detach(p, false);
    }
}

static bool tx_flush_once(peer_t *p) {
    if (p->tx_len == 0) {
        return true;
    }
    if (transport == NULL) {
        peer_detach(p, false);
        return false;
    }
    int32_t n = transport->send(transport_ctx, p->conn, p->tx, p->tx_len);
    if (n == ZNHT_T_WOULD_BLOCK || n == 0) {
        return false;
    }
    if (n < 0 || (uint32_t)n > p->tx_len) {
        if (n > 0) {
            stats.bad_result++;
        }
        peer_detach(p, true);
        return false;
    }
    uint32_t took = (uint32_t)n;
    if (took < p->tx_len) {
        memmove(p->tx, p->tx + took, p->tx_len - took);
    }
    p->tx_len -= took;
    if (p->tx_len == 0 && p->finish_after_tx) {
        peer_detach(p, true);
        return false;
    }
    return p->tx_len == 0;
}

// ---- server lifetime -----------------------------------------------------

static void release_server_entry(uint8_t index) {
    if (index >= ZNHT_MAX_SERVERS) {
        return;
    }
    servers[index].used = false;
    servers[index].close_pending = false;
    servers[index].obj = NULL;
    MP_STATE_VM(znht_roots)[index] = MP_OBJ_NULL;
}

static void server_close_internal(http_server_t *self, bool emit_closed) {
    if (!self->open) {
        return;
    }
    self->open = false;
    if (self->listener != 0 && transport != NULL) {
        transport->listen_close(transport_ctx, self->listener);
        self->listener = 0;
    }
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        peer_t *p = &peers[i];
        if (p->used && p->server_slot == (int8_t)self->server_slot &&
            p->server_generation == self->generation) {
            peer_detach(p, true);
        }
    }
    stats.servers_closed++;
    uint8_t index = self->server_slot;
    if (index < ZNHT_MAX_SERVERS && servers[index].used && servers[index].generation == self->generation) {
        if (emit_closed) {
            http_event_t ev;
            memset(&ev, 0, sizeof(ev));
            ev.kind = ZNHT_EVENT_CLOSED;
            ev.owner_slot = self->slot;
            ev.owner_generation = self->owner_generation;
            ev.server_slot = index;
            ev.server_generation = self->generation;
            ev.service = self->service;
            if (queue_push(&ev)) {
                servers[index].close_pending = true;
                return;
            }
        }
        release_server_entry(index);
    }
}

// ---- guest objects -------------------------------------------------------

static void server_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest);
static mp_obj_t server_close(mp_obj_t self_in);
static mp_obj_t server_del(mp_obj_t self_in);
static mp_obj_t server_enter(mp_obj_t self_in);
static mp_obj_t server_exit(size_t n_args, const mp_obj_t *args);
static const mp_obj_fun_builtin_fixed_t server_close_obj;
static const mp_obj_fun_builtin_fixed_t server_del_obj;
static const mp_obj_fun_builtin_fixed_t server_enter_obj;
static const mp_obj_fun_builtin_var_t server_exit_obj;

static const mp_rom_map_elem_t server_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&server_del_obj) },
    { MP_ROM_QSTR(MP_QSTR___enter__), MP_ROM_PTR(&server_enter_obj) },
    { MP_ROM_QSTR(MP_QSTR___exit__), MP_ROM_PTR(&server_exit_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&server_close_obj) },
};
static MP_DEFINE_CONST_DICT(server_locals, server_locals_table);

static MP_DEFINE_CONST_OBJ_TYPE(
    znht_server_type,
    MP_QSTR_Server,
    MP_TYPE_FLAG_NONE,
    attr, server_attr,
    locals_dict, &server_locals
    );

static void request_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest);
static mp_obj_t request_header(size_t n_args, const mp_obj_t *args);
static mp_obj_t request_readinto(size_t n_args, const mp_obj_t *args);
static mp_obj_t request_reply(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args);
static mp_obj_t request_write(mp_obj_t self_in, mp_obj_t data);
static mp_obj_t request_close(mp_obj_t self_in);
static const mp_obj_fun_builtin_var_t request_header_obj;
static const mp_obj_fun_builtin_var_t request_readinto_obj;
static const mp_obj_fun_builtin_var_t request_reply_obj;
static const mp_obj_fun_builtin_fixed_t request_write_obj;
static const mp_obj_fun_builtin_fixed_t request_close_obj;

static const mp_rom_map_elem_t request_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR_header), MP_ROM_PTR(&request_header_obj) },
    { MP_ROM_QSTR(MP_QSTR_readinto), MP_ROM_PTR(&request_readinto_obj) },
    { MP_ROM_QSTR(MP_QSTR_reply), MP_ROM_PTR(&request_reply_obj) },
    { MP_ROM_QSTR(MP_QSTR_write), MP_ROM_PTR(&request_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&request_close_obj) },
};
static MP_DEFINE_CONST_DICT(request_locals, request_locals_table);

static MP_DEFINE_CONST_OBJ_TYPE(
    znht_request_type,
    MP_QSTR_Request,
    MP_TYPE_FLAG_NONE,
    attr, request_attr,
    locals_dict, &request_locals
    );

static http_server_t *server_ptr(mp_obj_t obj) {
    return MP_OBJ_TO_PTR(obj);
}

// ---- server methods ------------------------------------------------------

static void server_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    http_server_t *self = server_ptr(self_in);
    switch (attr) {
        case MP_QSTR_port:
            dest[0] = MP_OBJ_NEW_SMALL_INT(self->port);
            return;
        case MP_QSTR_clients:
            dest[0] = MP_OBJ_NEW_SMALL_INT(self->clients);
            return;
        case MP_QSTR_closed:
            dest[0] = mp_obj_new_bool(!self->open);
            return;
        default:
            dest[1] = MP_OBJ_SENTINEL;
            return;
    }
}

static mp_obj_t server_close(mp_obj_t self_in) {
    http_server_t *self = server_ptr(self_in);
    if (!owner_ok(self->slot, self->owner_generation)) {
        mp_raise_OSError(MP_EBADF);
    }
    server_close_internal(self, true);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(server_close_obj, server_close);

static mp_obj_t server_del(mp_obj_t self_in) {
    http_server_t *self = server_ptr(self_in);
    if (self->open) {
        server_close_internal(self, false);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(server_del_obj, server_del);

static mp_obj_t server_enter(mp_obj_t self_in) {
    return self_in;
}
static MP_DEFINE_CONST_FUN_OBJ_1(server_enter_obj, server_enter);

static mp_obj_t server_exit(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    return server_close(args[0]);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(server_exit_obj, 1, 4, server_exit);

// ---- request validation --------------------------------------------------

// The peer behind a live request, or NULL. `for_write` permits only the
// length-declared streaming writes after reply(); metadata, readinto, reply
// and close require that reply() has not started.
static peer_t *request_peer(http_request_t *self, bool for_write) {
    if (!self->open || self->service != service_gen || self->server_slot >= ZNHT_MAX_SERVERS) {
        return NULL;
    }
    server_entry_t *entry = &servers[self->server_slot];
    if (!entry->used || entry->generation != self->server_generation || entry->obj == NULL ||
        !entry->obj->open) {
        return NULL;
    }
    if (!owner_ok(self->slot, self->owner_generation)) {
        return NULL;
    }
    peer_t *p = peer_by_token(self->peer_slot, self->peer_generation);
    if (p == NULL || !p->has_request || p->service != self->service ||
        p->server_slot != (int8_t)self->server_slot || p->server_generation != self->server_generation ||
        p->request_sequence != self->sequence) {
        return NULL;
    }
    if (for_write) {
        if (!p->request_replied || !p->request_declared || p->request_finished) {
            return NULL;
        }
    } else if (p->request_replied || p->request_finished) {
        return NULL;
    }
    return p;
}

static peer_t *need_live(http_request_t *self) {
    peer_t *p = request_peer(self, false);
    if (p == NULL) {
        mp_raise_OSError(MP_EBADF);
    }
    return p;
}

static mp_obj_t request_str_field(http_request_t *self, bool path) {
    peer_t *p = need_live(self);
    uint8_t buf[260];
    int32_t n = path
        ? znx_http_path(service_gen, self->peer_slot, self->peer_generation, self->sequence, buf,
              (uint32_t)sizeof(buf))
        : znx_http_method(service_gen, self->peer_slot, self->peer_generation, self->sequence, buf,
              (uint32_t)sizeof(buf));
    (void)p;
    if (n < 0) {
        raise_ffi(n);
    }
    return mp_obj_new_str((const char *)buf, (size_t)n);
}

static void request_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    http_request_t *self = MP_OBJ_TO_PTR(self_in);
    if (attr == MP_QSTR_method) {
        dest[0] = request_str_field(self, false);
        return;
    }
    if (attr == MP_QSTR_path) {
        dest[0] = request_str_field(self, true);
        return;
    }
    dest[1] = MP_OBJ_SENTINEL;
}

static void text_arg(mp_obj_t o, const uint8_t **p, size_t *len) {
    if (!mp_obj_is_str_or_bytes(o)) {
        mp_raise_TypeError(MP_ERROR_TEXT("str or bytes expected"));
    }
    GET_STR_DATA_LEN(o, data, n);
    *p = data;
    *len = n;
}

static mp_obj_t request_header(size_t n_args, const mp_obj_t *args) {
    http_request_t *self = MP_OBJ_TO_PTR(args[0]);
    need_live(self);
    const uint8_t *name;
    size_t name_len;
    text_arg(args[1], &name, &name_len);
    mp_obj_t fallback = n_args > 2 ? args[2] : mp_const_none;
    uint8_t buf[2048];
    int32_t n = znx_http_header(service_gen, self->peer_slot, self->peer_generation, self->sequence,
        name, (uint32_t)name_len, buf, (uint32_t)sizeof(buf));
    if (n == ZNHT_E_NOTFOUND) {
        return fallback;
    }
    if (n < 0) {
        raise_ffi(n);
    }
    return mp_obj_new_str((const char *)buf, (size_t)n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(request_header_obj, 2, 3, request_header);

static mp_obj_t request_readinto(size_t n_args, const mp_obj_t *args) {
    http_request_t *self = MP_OBJ_TO_PTR(args[0]);
    peer_t *p = need_live(self);
    mp_buffer_info_t buf;
    mp_get_buffer_raise(args[1], &buf, MP_BUFFER_WRITE);
    size_t cap = buf.len;
    if (n_args > 2) {
        mp_int_t n = mp_obj_get_int(args[2]);
        if (n < 0) {
            mp_raise_ValueError(MP_ERROR_TEXT("negative length"));
        }
        if ((size_t)n < cap) {
            cap = (size_t)n;
        }
    }
    uint32_t left = p->body_len - p->body_read;
    if (cap > left) {
        cap = left;
    }
    if (cap > 0) {
        memcpy(buf.buf, &body_store[self->peer_slot][p->body_read], cap);
        p->body_read += (uint32_t)cap;
    }
    return mp_obj_new_int_from_uint(cap);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(request_readinto_obj, 2, 3, request_readinto);

static mp_obj_t request_reply(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_status, ARG_body, ARG_content_type, ARG_length, ARG_keep_alive };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_status, MP_ARG_REQUIRED | MP_ARG_INT, { .u_int = -1 } },
        { MP_QSTR_body, MP_ARG_OBJ, { .u_obj = MP_OBJ_FROM_PTR(&mp_const_empty_bytes_obj) } },
        { MP_QSTR_content_type, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_length, MP_ARG_KW_ONLY | MP_ARG_OBJ, { .u_obj = mp_const_none } },
        { MP_QSTR_keep_alive, MP_ARG_KW_ONLY | MP_ARG_BOOL, { .u_bool = false } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args - 1, pos_args + 1, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    http_request_t *self = MP_OBJ_TO_PTR(pos_args[0]);
    peer_t *p = need_live(self);

    mp_buffer_info_t body;
    mp_get_buffer_raise(a[ARG_body].u_obj, &body, MP_BUFFER_READ);
    bool declared = a[ARG_length].u_obj != mp_const_none;
    uint32_t declared_length = 0;
    if (declared) {
        mp_int_t len = mp_obj_get_int(a[ARG_length].u_obj);
        if (len < 0 || (uint64_t)len > UINT32_MAX) {
            mp_raise_ValueError(MP_ERROR_TEXT("length out of range"));
        }
        declared_length = (uint32_t)len;
        if (body.len != 0) {
            mp_raise_ValueError(MP_ERROR_TEXT("length reply takes no body"));
        }
    } else if (body.len > ZNHT_REPLY_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("body over one-shot limit"));
    }
    const uint8_t *ctype = NULL;
    size_t ctype_len = 0;
    if (a[ARG_content_type].u_obj != mp_const_none) {
        text_arg(a[ARG_content_type].u_obj, &ctype, &ctype_len);
    }
    mp_int_t status = a[ARG_status].u_int;
    if (status < 0 || status > 65535) {
        mp_raise_ValueError(MP_ERROR_TEXT("status out of range"));
    }
    int32_t rc = znx_http_reply(service_gen, self->peer_slot, self->peer_generation, self->sequence,
        (uint32_t)status, ctype, (uint32_t)ctype_len, body.buf, (uint32_t)body.len,
        declared ? 3u : 2u, declared_length, a[ARG_keep_alive].u_bool ? 1u : 0u);
    if (rc != 0) {
        if (rc == ZNHT_E_REPLY) {
            mp_raise_ValueError(MP_ERROR_TEXT("invalid reply"));
        }
        raise_ffi(rc);
    }
    p->request_replied = true;
    p->request_declared = declared;
    p->declared_left = declared_length;
    p->request_finished = false;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(request_reply_obj, 2, request_reply);

static mp_obj_t request_write(mp_obj_t self_in, mp_obj_t data) {
    http_request_t *self = MP_OBJ_TO_PTR(self_in);
    peer_t *p = request_peer(self, true);
    if (p == NULL) {
        mp_raise_OSError(MP_EBADF);
    }
    mp_buffer_info_t buf;
    mp_get_buffer_raise(data, &buf, MP_BUFFER_READ);
    if (buf.len > p->declared_left) {
        mp_raise_OSError(MP_EINVAL);
    }
    if (buf.len == 0) {
        return MP_OBJ_NEW_SMALL_INT(0);
    }

    // Flush the head (and any previous body bytes) before offering more.
    for (int pass = 0; pass < 4; ++pass) {
        if (p->tx_len > 0) {
            tx_flush_once(p);
            if (!p->used) {
                mp_raise_OSError(MP_EBADF);
            }
            if (p->tx_len > 0) {
                return MP_OBJ_NEW_SMALL_INT(0);
            }
        }
        int32_t st = znx_http_state(service_gen, p->peer_slot, p->peer_generation);
        if (st != 3) {
            if (st == 5) {
                peer_detach(p, true);
            }
            mp_raise_OSError(MP_EBADF);
        }
        znh_zsent_t sent;
        memset(&sent, 0, sizeof(sent));
        int32_t rc = znx_http_send(service_gen, p->peer_slot, p->peer_generation, last_now, p->tx,
            ZNHT_READ_STEP, &sent);
        if (rc != 0) {
            raise_ffi(rc);
        }
        if (sent.event.kind == 4) {
            p->finish_after_tx = true;
        }
        if (sent.end != 0) {
            p->request_finished = true;
            p->has_request = false;
        }
        if (sent.sent > 0) {
            p->tx_len = sent.sent;
            continue;
        }
        break;
    }
    if (p->tx_len > 0) {
        tx_flush_once(p);
        if (!p->used) {
            if (p->request_finished) {
                return MP_OBJ_NEW_SMALL_INT(0);
            }
            mp_raise_OSError(MP_EBADF);
        }
        if (p->tx_len > 0) {
            return MP_OBJ_NEW_SMALL_INT(0);
        }
    }
    if (p->request_finished) {
        mp_raise_OSError(MP_EBADF);
    }

    znh_zwritten_t written;
    memset(&written, 0, sizeof(written));
    int32_t rc = znx_http_write_body(service_gen, p->peer_slot, p->peer_generation, self->sequence, last_now,
        buf.buf, (uint32_t)buf.len, p->tx, ZNHT_READ_STEP, &written);
    if (rc != 0) {
        raise_ffi(rc);
    }
    uint32_t taken = written.taken;
    p->declared_left -= taken;
    p->tx_len = taken;
    if (written.event.kind == 4) {
        p->finish_after_tx = true;
    }
    if (written.end != 0) {
        p->request_finished = true;
        p->has_request = false;
    }
    if (p->tx_len > 0) {
        tx_flush_once(p);
    }
    return mp_obj_new_int_from_uint(taken);
}
static MP_DEFINE_CONST_FUN_OBJ_2(request_write_obj, request_write);

static mp_obj_t request_close(mp_obj_t self_in) {
    http_request_t *self = MP_OBJ_TO_PTR(self_in);
    peer_t *p = need_live(self);
    peer_detach(p, true);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(request_close_obj, request_close);

// ---- module function -----------------------------------------------------

static mp_obj_t znht_http_listen(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_port, ARG_clients };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_port, MP_ARG_INT, { .u_int = 8080 } },
        { MP_QSTR_clients, MP_ARG_INT, { .u_int = 4 } },
    };
    mp_arg_val_t a[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, a);
    mp_int_t port = a[ARG_port].u_int;
    mp_int_t clients = a[ARG_clients].u_int;
    if (port < 1 || port > 65535) {
        mp_raise_ValueError(MP_ERROR_TEXT("port 1..65535"));
    }
    if (clients < 1 || clients > 4) {
        mp_raise_ValueError(MP_ERROR_TEXT("clients 1..4"));
    }
    uint8_t slot;
    uint32_t generation;
    if (!current_instance(&slot, &generation)) {
        mp_raise_ValueError(MP_ERROR_TEXT("system code must name an owner"));
    }
    const znht_transport_t *svc = need_transport();
    uint8_t index = ZNHT_MAX_SERVERS;
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        if (!servers[i].used) {
            index = i;
            break;
        }
    }
    if (index == ZNHT_MAX_SERVERS) {
        mp_raise_OSError(MP_ENOMEM);
    }
    http_server_t *self = mp_obj_malloc_with_finaliser(http_server_t, &znht_server_type);
    memset(&self->service, 0, sizeof(*self) - offsetof(http_server_t, service));
    self->service = service_gen;
    self->slot = slot;
    self->owner_generation = generation;
    self->port = (uint16_t)port;
    self->clients = (uint8_t)clients;
    self->server_slot = index;
    next_server_gen = next_server_gen + 1u == 0 ? 1u : next_server_gen + 1u;
    self->generation = next_server_gen;
    self->open = false;
    uint32_t listener = 0;
    int32_t rc = svc->listen_open(transport_ctx, slot, generation, (uint16_t)port, &listener);
    if (rc != 0) {
        if (rc == ZNHT_T_BUSY) {
            mp_raise_OSError(MP_EADDRINUSE);
        }
        if (rc == ZNHT_T_NOMEM) {
            mp_raise_OSError(MP_ENOMEM);
        }
        mp_raise_OSError(MP_EIO);
    }
    self->listener = listener;
    self->open = true;
    servers[index].used = true;
    servers[index].generation = self->generation;
    servers[index].close_pending = false;
    servers[index].obj = self;
    MP_STATE_VM(znht_roots)[index] = MP_OBJ_FROM_PTR(self);
    stats.servers_open++;
    return MP_OBJ_FROM_PTR(self);
}
MP_DEFINE_CONST_FUN_OBJ_KW(znht_http_listen_obj, 0, znht_http_listen);

// ---- event delivery ------------------------------------------------------

static mp_obj_t make_request_obj(const http_event_t *ev) {
    http_request_t *req = mp_obj_malloc(http_request_t, &znht_request_type);
    memset(&req->service, 0, sizeof(*req) - offsetof(http_request_t, service));
    req->service = ev->service;
    req->server_generation = ev->server_generation;
    req->owner_generation = ev->owner_generation;
    req->peer_generation = ev->peer_generation;
    req->sequence = ev->request_sequence;
    req->server_slot = ev->server_slot;
    req->slot = ev->owner_slot;
    req->peer_slot = ev->peer_slot;
    req->open = true;
    return MP_OBJ_FROM_PTR(req);
}

static const qstr znht_event_fields[4] = {
    MP_QSTR_source, MP_QSTR_kind, MP_QSTR_value, MP_QSTR_error,
};

static mp_obj_t make_record(mp_obj_t source, mp_int_t kind, mp_obj_t value) {
    mp_obj_t items[4] = { source, MP_OBJ_NEW_SMALL_INT(kind), value, MP_OBJ_NEW_SMALL_INT(0) };
    return mp_obj_new_attrtuple(znht_event_fields, 4, items);
}

mp_obj_t znht_append_events(uint8_t slot, uint32_t generation, mp_obj_t list, uint32_t max) {
    uint32_t appended = 0;
    http_event_t ev;
    while (appended < max && queue_pop(slot, &ev)) {
        if (ev.owner_slot != slot || ev.owner_generation != generation || ev.server_slot >= ZNHT_MAX_SERVERS) {
            continue;
        }
        server_entry_t *entry = &servers[ev.server_slot];
        if (!entry->used || entry->generation != ev.server_generation || entry->obj == NULL) {
            continue;
        }
        mp_obj_t source = MP_OBJ_FROM_PTR(entry->obj);
        if (ev.kind == ZNHT_EVENT_REQUEST) {
            peer_t *p = peer_by_token(ev.peer_slot, ev.peer_generation);
            if (p == NULL || !entry->obj->open || !p->has_request ||
                p->request_sequence != ev.request_sequence) {
                continue;
            }
            mp_obj_t req = make_request_obj(&ev);
            mp_obj_list_append(list, make_record(source, ZNHT_EVENT_REQUEST, req));
            appended++;
        } else if (ev.kind == ZNHT_EVENT_CLOSED) {
            mp_obj_list_append(list, make_record(source, ZNHT_EVENT_CLOSED, mp_const_none));
            appended++;
            if (entry->close_pending) {
                release_server_entry(ev.server_slot);
            }
        }
    }
    if (queue_has(slot)) {
        signal_owner(slot, generation);
    }
    return list;
}

// ---- transport stepping --------------------------------------------------

static void handle_event(peer_t *p, const znh_zevent_t *ev) {
    switch (ev->kind) {
        case 1: // Head: a body follows; start a fresh body buffer for this request.
            if (ev->sequence != p->event_seq) {
                p->event_seq = ev->sequence;
                p->body_len = 0;
                p->body_read = 0;
                p->has_request = false;
                p->request_replied = false;
                p->request_declared = false;
                p->request_finished = false;
                p->declared_left = 0;
            }
            break;
        case 2: { // Request: complete request, queue the guest event.
            if (ev->sequence != p->event_seq) {
                p->event_seq = ev->sequence;
                p->body_len = 0;
                p->body_read = 0;
                p->request_replied = false;
                p->request_declared = false;
                p->request_finished = false;
                p->declared_left = 0;
            }
            p->request_sequence = ev->sequence;
            p->has_request = true;
            stats.requests++;
            http_event_t out;
            memset(&out, 0, sizeof(out));
            out.kind = ZNHT_EVENT_REQUEST;
            out.owner_slot = p->owner_slot;
            out.owner_generation = p->owner_generation;
            out.server_slot = (uint8_t)p->server_slot;
            out.server_generation = p->server_generation;
            out.service = p->service;
            out.peer_slot = p->peer_slot;
            out.peer_generation = p->peer_generation;
            out.request_sequence = ev->sequence;
            if (!queue_push(&out)) {
                peer_detach(p, true);
            }
            break;
        }
        case 3: // Rejected: the error reply is already queued in the session.
            stats.rejected++;
            break;
        case 4: // Close: the session says close the transport.
            peer_detach(p, true);
            break;
        default:
            break;
    }
}

static int32_t server_count_durable(uint8_t server_slot, uint32_t server_gen) {
    int32_t n = 0;
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        peer_t *p = &peers[i];
        if (p->used && p->server_slot == (int8_t)server_slot && p->server_generation == server_gen &&
            p->durable) {
            n++;
        }
    }
    return n;
}

static bool accept_one(uint8_t server_index, uint32_t now) {
    http_server_t *s = servers[server_index].obj;
    if (s == NULL || !s->open || transport == NULL) {
        return false;
    }
    uint32_t conn = 0;
    int32_t rc = transport->accept(transport_ctx, s->listener, &conn);
    if (rc != 0) {
        if (rc < 0) {
            stats.bad_result++;
        }
        return false;
    }
    uint8_t free_peer = ZNHT_MAX_PEERS;
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        if (!peers[i].used) {
            free_peer = i;
            break;
        }
    }
    if (free_peer == ZNHT_MAX_PEERS) {
        transport->close(transport_ctx, conn);
        stats.transport_closes++;
        stats.refused++;
        return true;
    }
    uint32_t class = 0;
    uint32_t ps = 0;
    uint32_t pg = 0;
    int32_t opened = 1;
    if (server_count_durable(server_index, s->generation) < (int32_t)s->clients) {
        opened = znx_http_open(service_gen, 1, now, &ps, &pg);
        if (opened == 0) {
            class = 1;
        }
    }
    if (class == 0) {
        opened = znx_http_open(service_gen, 2, now, &ps, &pg);
        if (opened == 0) {
            class = 2;
        }
    }
    if (class == 0) {
        if (opened != ZNHT_E_FULL) {
            stats.bad_result++;
        }
        transport->close(transport_ctx, conn);
        stats.transport_closes++;
        stats.refused++;
        return true;
    }
    if (ps >= ZNHT_MAX_PEERS) {
        stats.bad_result++;
        (void)znx_http_closed(service_gen, ps, pg);
        transport->close(transport_ctx, conn);
        stats.transport_closes++;
        stats.refused++;
        return true;
    }
    peer_t *p = &peers[ps];
    memset(p, 0, sizeof(*p));
    p->used = true;
    p->server_slot = (int8_t)server_index;
    p->server_generation = s->generation;
    p->owner_slot = s->slot;
    p->owner_generation = s->owner_generation;
    p->service = service_gen;
    p->conn = conn;
    p->peer_slot = (uint8_t)ps;
    p->peer_generation = pg;
    p->durable = class == 1;
    stats.accepted++;
    stats.peers_open++;
    return true;
}

static void process_peer(peer_t *p, uint32_t now) {
    if (!p->used || transport == NULL) {
        return;
    }
    if (p->tx_len > 0) {
        tx_flush_once(p);
        if (!p->used || p->tx_len > 0) {
            return;
        }
    }
    if (!p->used) {
        return;
    }
    if (p->finish_after_tx) {
        peer_detach(p, true);
        return;
    }
    int32_t state = znx_http_state(service_gen, p->peer_slot, p->peer_generation);
    if (state < 0) {
        if (state == ZNHT_E_STALE) {
            peer_detach(p, false);
        } else {
            stats.bad_result++;
        }
        return;
    }
    if (state == 5) {
        peer_detach(p, true);
        return;
    }

    // Receive and feed input while the session is reading a request or idle
    // between requests.
    if (state == 0 || state == 1 || state == 4) {
        if (p->in_len == 0 && !p->eof_pending && !p->eof_sent) {
            int32_t got = transport->recv(transport_ctx, p->conn, p->in, ZNHT_READ_STEP);
            if (got > (int32_t)ZNHT_READ_STEP) {
                stats.bad_result++;
                peer_detach(p, true);
                return;
            }
            if (got > 0) {
                p->in_len = (uint32_t)got;
            } else if (got == 0) {
                p->eof_pending = true;
            } else if (got != ZNHT_T_WOULD_BLOCK) {
                peer_detach(p, true);
                return;
            }
        }
        if (p->in_len > 0) {
            znh_zreceived_t got;
            memset(&got, 0, sizeof(got));
            uint32_t room = ZNHT_BODY_MAX - p->body_len;
            uint8_t *body_out = room > 0 ? &body_store[p->peer_slot][p->body_len] : NULL;
            int32_t rc = znx_http_receive(service_gen, p->peer_slot, p->peer_generation, now, p->in,
                p->in_len, body_out, room, &got);
            if (rc != 0) {
                if (rc == ZNHT_E_STALE) {
                    peer_detach(p, false);
                } else {
                    stats.bad_result++;
                    peer_detach(p, true);
                }
                return;
            }
            if (got.consumed > p->in_len || got.body_written > room) {
                stats.bad_result++;
                peer_detach(p, true);
                return;
            }
            if (got.consumed > 0) {
                uint32_t left = p->in_len - got.consumed;
                if (left > 0) {
                    memmove(p->in, p->in + got.consumed, left);
                }
                p->in_len = left;
            }
            p->body_len += got.body_written;
            if (got.event.kind != 0) {
                handle_event(p, &got.event);
                if (!p->used) {
                    return;
                }
            }
        }
        if (p->in_len == 0 && p->eof_pending && !p->eof_sent) {
            znh_zevent_t ev;
            memset(&ev, 0, sizeof(ev));
            int32_t rc = znx_http_eof(service_gen, p->peer_slot, p->peer_generation, &ev);
            if (rc == 0) {
                p->eof_sent = true;
                if (ev.kind != 0) {
                    handle_event(p, &ev);
                    if (!p->used) {
                        return;
                    }
                }
            } else if (rc == ZNHT_E_STALE) {
                peer_detach(p, false);
                return;
            } else {
                stats.bad_result++;
                peer_detach(p, true);
                return;
            }
        }
    }

    // Drain a queued reply through the bounded N67 send step.
    if (p->used && p->tx_len == 0 && !p->finish_after_tx) {
        state = znx_http_state(service_gen, p->peer_slot, p->peer_generation);
        if (state == 3) {
            znh_zsent_t sent;
            memset(&sent, 0, sizeof(sent));
            int32_t rc = znx_http_send(service_gen, p->peer_slot, p->peer_generation, now, p->tx,
                ZNHT_READ_STEP, &sent);
            if (rc != 0) {
                if (rc == ZNHT_E_STALE) {
                    peer_detach(p, false);
                } else {
                    stats.bad_result++;
                    peer_detach(p, true);
                }
                return;
            }
            if (sent.sent > ZNHT_READ_STEP) {
                stats.bad_result++;
                peer_detach(p, true);
                return;
            }
            if (sent.event.kind == 4) {
                p->finish_after_tx = true;
            }
            if (sent.end != 0) {
                p->request_finished = true;
                p->has_request = false;
            }
            if (sent.sent > 0) {
                p->tx_len = sent.sent;
                tx_flush_once(p);
                if (!p->used) {
                    return;
                }
            }
            if (p->tx_len == 0 && p->finish_after_tx && p->used) {
                peer_detach(p, true);
            }
        } else if (state == 5) {
            peer_detach(p, true);
        }
    }
}

void znht_step(uint32_t now) {
    last_now = now;
    if (transport == NULL || service_gen == 0) {
        return;
    }
    // Expire first with the step clock.
    znh_zevent_t evs[ZNHT_MAX_PEERS];
    memset(evs, 0, sizeof(evs));
    int32_t n = znx_http_expire(service_gen, now, evs, ZNHT_MAX_PEERS);
    if (n < 0) {
        if (n != ZNHT_E_STALE) {
            stats.bad_result++;
        }
    } else {
        for (int32_t i = 0; i < n && i < (int32_t)ZNHT_MAX_PEERS; ++i) {
            if (evs[i].kind == 4) {
                peer_t *p = peer_by_token(evs[i].slot, evs[i].generation);
                if (p != NULL) {
                    peer_detach(p, true);
                }
            }
        }
    }
    // Accept queued connections, bounded by the peer slots.
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        if (!servers[i].used || servers[i].obj == NULL || !servers[i].obj->open) {
            continue;
        }
        for (int tries = 0; tries < (int)(ZNHT_MAX_PEERS + 2u); ++tries) {
            if (!accept_one(i, now)) {
                break;
            }
        }
    }
    // One fair turn per active peer, rotating over the N67 slots.
    for (uint8_t step = 0; step < ZNHT_MAX_PEERS; ++step) {
        uint8_t index = (uint8_t)((peer_cursor + step) % ZNHT_MAX_PEERS);
        if (peers[index].used) {
            process_peer(&peers[index], now);
        }
    }
    peer_cursor = (uint8_t)((peer_cursor + ZNHT_MAX_PEERS - 1u) % ZNHT_MAX_PEERS);
}

// ---- binding lifecycle ---------------------------------------------------

void znht_bind(const znht_transport_t *svc, void *ctx) {
    transport = svc;
    transport_ctx = ctx;
    if (svc != NULL && service_gen == 0) {
        service_gen = znx_http_reset();
    }
}

static void close_all(bool emit_closed) {
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        if (servers[i].used && servers[i].obj != NULL) {
            server_close_internal(servers[i].obj, emit_closed);
        }
        if (servers[i].used) {
            release_server_entry(i);
        }
    }
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        if (peers[i].used) {
            peer_detach(&peers[i], true);
        }
    }
}

void znht_shutdown(void) {
    close_all(false);
    for (uint8_t i = 0; i < ZO_SLOTS; ++i) {
        queue_clear(i);
    }
    service_gen = znx_http_reset();
}

void znht_reset(void) {
    close_all(false);
    for (uint8_t i = 0; i < ZO_SLOTS; ++i) {
        queue_clear(i);
    }
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        release_server_entry(i);
    }
    memset(peers, 0, sizeof(peers));
    memset(&stats, 0, sizeof(stats));
    peer_cursor = 0;
    last_now = 0;
    service_gen = znx_http_reset();
}

void znht_owner_stopped(uint8_t slot, uint32_t generation) {
    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {
        if (servers[i].used && servers[i].obj != NULL && servers[i].obj->slot == slot &&
            servers[i].obj->owner_generation == generation) {
            server_close_internal(servers[i].obj, false);
            if (servers[i].used) {
                release_server_entry(i);
            }
        }
    }
    for (uint8_t i = 0; i < ZNHT_MAX_PEERS; ++i) {
        if (peers[i].used && peers[i].owner_slot == slot && peers[i].owner_generation == generation) {
            peer_detach(&peers[i], true);
        }
    }
    if (slot < ZO_SLOTS) {
        queue_clear(slot);
    }
}

znht_stats_t znht_stats(void) {
    return stats;
}

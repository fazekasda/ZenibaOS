// SPDX-License-Identifier: Apache-2.0
//
// The `znet.request` HTTP/HTTPS client binding (plan row N64).
// znet_http_client.h describes the guest API, the service table and the
// caller duties.
//
// The binding owns the Python objects and the request lifecycle. The N62
// serializer and N63 response parser live in Rust and are reached through
// firmware/src/net/ffi/http.rs. The network is the znh_service_t table:
// nonblocking DNS/connect/verified TLS and stream I/O, supplied by the native
// service on the badge and by the real lwIP/TLS fixture in the host test.
//
// Locks. No lock is held while the service, Rust FFI or MicroPython is
// called. The service guards its own state and holds no lock while it calls
// back into nothing.

#include <string.h>

#include "py/mperrno.h"
#include "py/mphal.h"
#include "py/obj.h"
#include "py/objstr.h"
#include "py/runtime.h"

#include "net_abi.h"
#include "zeniba_ipc_py.h"
#include "znet_http_client.h"

// ---- Rust FFI (firmware/src/net/ffi/http.rs) --------------------------------

typedef struct {
    const uint8_t *name;
    uint32_t name_len;
    const uint8_t *value;
    uint32_t value_len;
} znh_header_t;

int32_t znx_http_method(const uint8_t *name, uint32_t len);
int32_t znx_http_parse_url(const uint8_t *url, uint32_t url_len, uint32_t *scheme,
    uint16_t *port, uint8_t *host, uint32_t host_cap, uint32_t *host_len, uint8_t *target,
    uint32_t target_cap, uint32_t *target_len);
int32_t znx_http_request_head(uint32_t method, uint32_t scheme, const uint8_t *host,
    uint32_t host_len, uint16_t port, const uint8_t *target, uint32_t target_len,
    const znh_header_t *headers, uint32_t header_count, uint32_t body_kind, uint32_t body_len,
    uint8_t *out, uint32_t out_cap);
int32_t znx_http_parser_new(uint32_t method);
void znx_http_parser_free(uint32_t slot);
uint32_t znx_http_parser_want(uint32_t slot);
int32_t znx_http_parser_state(uint32_t slot);
int32_t znx_http_parser_status(uint32_t slot);
int32_t znx_http_parser_feed(uint32_t slot, const uint8_t *data, uint32_t len);
int32_t znx_http_parser_eof(uint32_t slot, uint32_t clean);
int32_t znx_http_parser_drained(uint32_t slot);
uint32_t znx_http_parser_available(uint32_t slot);
uint32_t znx_http_parser_read(uint32_t slot, uint8_t *out, uint32_t cap);
uint32_t znx_http_parser_header_count(uint32_t slot);
int32_t znx_http_parser_header_at(uint32_t slot, uint32_t index, uint8_t *name_out,
    uint32_t name_cap, uint32_t *name_len, uint8_t *value_out, uint32_t value_cap,
    uint32_t *value_len);
int32_t znx_http_parser_header(uint32_t slot, const uint8_t *name, uint32_t name_len,
    uint8_t *value_out, uint32_t value_cap, uint32_t *value_len);

// ---- service ---------------------------------------------------------------

static const znh_service_t *service;
static void *service_ctx;

// ---- types -----------------------------------------------------------------

typedef struct znh_request_t znh_request_t;

typedef struct {
    mp_obj_base_t base;
    mp_obj_t req; // parent Request, keeps the service/parser alive
} znh_response_t;

#define ZNH_HEADERS_MAX 16u

enum {
    PH_CONNECT = 0,
    PH_SEND_HEAD,
    PH_SEND_BODY,
    PH_READ,
    PH_END,
};

typedef struct znh_request_t {
    mp_obj_base_t base;
    zn_identity_t id;
    uint8_t slot;
    uint32_t generation;
    uint8_t method;
    uint8_t scheme;
    uint16_t port;
    uint16_t head_len;
    uint16_t head_off;
    int16_t parser; // Rust parser slot, -1 if none
    uint32_t timeout_ms;
    uint32_t created_ms;
    uint32_t body_len;
    uint32_t body_off;
    uint8_t phase;
    bool has_resource;
    bool transport_closed;
    bool closed;
    bool released;
    bool cancelled;
    bool failed;
    bool head_ready;
    int32_t error; // -ZNH_E_*
    uint8_t head[ZNH_HEAD_MAX];
    uint8_t pending[ZNH_READ_MAX];
    uint16_t pending_len;
    uint16_t pending_off;
    mp_obj_t body_obj;
    mp_obj_t result_obj;
} znh_request_t;

// The Rust parser table has ZNH_RESPONSE_SLOTS entries. This table remembers
// which live Request owns each slot so close, cancel, owner stop, shutdown
// and soft reset release the slot exactly once.
static znh_request_t *parser_owners[ZNH_RESPONSE_SLOTS];

extern const mp_obj_type_t znh_request_type;
extern const mp_obj_type_t znh_response_type;

static NORETURN void raise_errno(int err) {
    mp_raise_OSError(err);
}

static int errno_of(int32_t code) {
    switch (code) {
        case ZNH_E_AGAIN: return MP_EAGAIN;
        case ZNH_E_INVAL: return MP_EINVAL;
        case ZNH_E_BADF: return MP_EBADF;
        case ZNH_E_NOMEM: return MP_ENOMEM;
        case ZNH_E_CONNRESET: return MP_ECONNRESET;
        case ZNH_E_CONNREFUSED: return MP_ECONNREFUSED;
        case ZNH_E_CONNABORTED: return MP_ECONNABORTED;
        case ZNH_E_TIMEDOUT: return MP_ETIMEDOUT;
        case ZNH_E_HOSTUNREACH: return MP_EHOSTUNREACH;
        case ZNH_E_IO: return MP_EIO;
        case ZNH_E_CLOCK:
        case ZNH_E_CERT_CHAIN:
        case ZNH_E_CERT_NAME:
        case ZNH_E_CERT_TIME:
        case ZNH_E_TLS:
            return MP_EACCES;
        case ZNH_E_NOSERVICE: return MP_ENODEV;
        default: return MP_EIO;
    }
}

static NORETURN void raise_code(int32_t code) {
    raise_errno(errno_of(code < 0 ? -code : code));
}

void znh_bind(const znh_service_t *svc, void *ctx) {
    service = svc;
    service_ctx = ctx;
}

static void release_request(znh_request_t *r);

void znh_owner_stopped(uint8_t slot, uint32_t generation) {
    for (uint32_t i = 0; i < ZNH_RESPONSE_SLOTS; ++i) {
        znh_request_t *r = parser_owners[i];
        if (r != NULL && r->slot == slot && r->generation == generation) {
            release_request(r);
        }
    }
    if (service != NULL) {
        service->owner_stopped(service_ctx, slot, generation);
    }
}

static void release_all_requests(void) {
    for (uint32_t i = 0; i < ZNH_RESPONSE_SLOTS; ++i) {
        znh_request_t *r = parser_owners[i];
        if (r != NULL) {
            release_request(r);
        }
    }
    // Explicitly clear every Rust parser slot even if tracking and the Rust
    // table ever disagree (for example a VM that died without finalisers).
    for (uint32_t i = 0; i < ZNH_RESPONSE_SLOTS; ++i) {
        parser_owners[i] = NULL;
        znx_http_parser_free(i);
    }
}

void znh_shutdown(void) {
    release_all_requests();
    if (service != NULL) {
        service->shutdown(service_ctx);
    }
}

void znh_reset(void) {
    release_all_requests();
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

static bool owner_ok(const znh_request_t *self) {
    uint8_t slot;
    uint32_t generation;
    return !current_instance(&slot, &generation) ||
           (slot == self->slot && generation == self->generation);
}

// ---- release ---------------------------------------------------------------

static void free_parser(znh_request_t *r) {
    if (r->parser >= 0) {
        uint32_t slot = (uint32_t)r->parser;
        if (slot < ZNH_RESPONSE_SLOTS) {
            if (parser_owners[slot] == r) {
                parser_owners[slot] = NULL;
                znx_http_parser_free(slot);
            }
        } else {
            znx_http_parser_free(slot);
        }
        r->parser = -1;
    }
}

static void close_transport(znh_request_t *r) {
    if (!r->transport_closed && r->has_resource && service != NULL) {
        (void)service->close(service_ctx, &r->id);
    }
    r->transport_closed = true;
    r->has_resource = false;
}

static void fail_request(znh_request_t *r, int32_t code) {
    if (r->failed || r->cancelled) {
        return;
    }
    // A complete head stays readable after a body failure. Set head_ready
    // before the terminal handling and keep the parser until close/cancel.
    if (r->parser >= 0 && znx_http_parser_status((uint32_t)r->parser) >= 0) {
        r->head_ready = true;
    }
    r->failed = true;
    r->error = code < 0 ? -code : code;
    if (r->error == 0) {
        r->error = ZNH_E_IO;
    }
    r->phase = PH_END;
    close_transport(r);
    if (!r->head_ready) {
        free_parser(r);
    }
}

static void release_request(znh_request_t *r) {
    if (r->released) {
        return;
    }
    r->released = true;
    r->phase = PH_END;
    close_transport(r);
    free_parser(r);
}

// ---- request advance -------------------------------------------------------

static void note_parser(znh_request_t *r) {
    if (r->parser < 0) {
        return;
    }
    int32_t state = znx_http_parser_state((uint32_t)r->parser);
    if (state < 0) {
        fail_request(r, ZNH_E_BADF);
        return;
    }
    if (!r->head_ready && znx_http_parser_status((uint32_t)r->parser) >= 0) {
        r->head_ready = true;
    }
    if (state == 2) {
        fail_request(r, ZNH_E_IO);
        return;
    }
    if (state == 1) {
        // The whole body is in the parser ring (or the response is
        // bodyless). Close the transport; the ring drains to the owner.
        close_transport(r);
        r->phase = PH_END;
    }
}

static void feed_bytes(znh_request_t *r, const uint8_t *data, uint32_t len) {
    uint32_t off = 0;
    while (off < len && r->parser >= 0 && !r->failed) {
        int32_t state = znx_http_parser_state((uint32_t)r->parser);
        if (state == 1) {
            note_parser(r);
            return; // bytes behind the response are dropped with the connection
        }
        if (state < 0) {
            fail_request(r, ZNH_E_BADF);
            return;
        }
        int32_t want = (int32_t)znx_http_parser_want((uint32_t)r->parser);
        if (want <= 0) {
            uint32_t rem = len - off;
            if (rem > ZNH_READ_MAX) {
                fail_request(r, ZNH_E_IO);
                return;
            }
            memcpy(r->pending, data + off, rem);
            r->pending_len = (uint16_t)rem;
            r->pending_off = 0;
            return;
        }
        int32_t taken = znx_http_parser_feed((uint32_t)r->parser, data + off, len - off);
        if (taken < 0) {
            fail_request(r, ZNH_E_IO);
            return;
        }
        off += (uint32_t)taken;
        note_parser(r);
        if (r->failed) {
            return;
        }
        if (taken == 0) {
            uint32_t rem = len - off;
            if (rem > ZNH_READ_MAX) {
                fail_request(r, ZNH_E_IO);
                return;
            }
            memcpy(r->pending, data + off, rem);
            r->pending_len = (uint16_t)rem;
            r->pending_off = 0;
            return;
        }
    }
}

static void feed_pending(znh_request_t *r) {
    if (r->pending_off >= r->pending_len) {
        r->pending_len = 0;
        r->pending_off = 0;
        return;
    }
    uint8_t tmp[ZNH_READ_MAX];
    uint32_t len = (uint32_t)(r->pending_len - r->pending_off);
    memcpy(tmp, r->pending + r->pending_off, len);
    r->pending_len = 0;
    r->pending_off = 0;
    feed_bytes(r, tmp, len);
}

static void read_more(znh_request_t *r) {
    if (r->parser < 0) {
        fail_request(r, ZNH_E_BADF);
        return;
    }
    feed_pending(r);
    if (r->failed || r->pending_len > 0) {
        return;
    }
    int32_t state = znx_http_parser_state((uint32_t)r->parser);
    if (state == 1) {
        note_parser(r);
        return;
    }
    if (state < 0) {
        fail_request(r, ZNH_E_BADF);
        return;
    }
    int32_t want = (int32_t)znx_http_parser_want((uint32_t)r->parser);
    if (want <= 0) {
        return; // ring full: the owner must read first
    }
    uint32_t cap = (uint32_t)want > ZNH_READ_MAX ? ZNH_READ_MAX : (uint32_t)want;
    uint8_t buf[ZNH_READ_MAX];
    uint32_t n = 0;
    uint8_t clean = 0;
    const znh_service_t *svc = service;
    if (svc == NULL) {
        fail_request(r, ZNH_E_NOSERVICE);
        return;
    }
    int32_t rc = svc->read(service_ctx, &r->id, buf, cap, &n, &clean);
    if (rc == -ZNH_E_AGAIN) {
        return;
    }
    if (rc < 0) {
        fail_request(r, -rc);
        return;
    }
    if (n > cap) {
        fail_request(r, ZNH_E_IO);
        return;
    }
    if (n > 0) {
        feed_bytes(r, buf, n);
        return;
    }
    // EOF: let the N63 parser decide whether the framing is complete.
    int32_t end = znx_http_parser_eof((uint32_t)r->parser, clean);
    if (end < 0) {
        fail_request(r, ZNH_E_BADF);
        return;
    }
    if (end == 2) {
        fail_request(r, ZNH_E_IO);
        return;
    }
    if (end == 1) {
        if (znx_http_parser_status((uint32_t)r->parser) >= 0) {
            r->head_ready = true;
        }
        close_transport(r);
        r->phase = PH_END;
        return;
    }
    fail_request(r, ZNH_E_IO);
}

static void advance(znh_request_t *r) {
    if (r->closed || r->released || r->failed || r->cancelled || r->phase == PH_END) {
        return;
    }
    uint32_t now = mp_hal_ticks_ms();
    if ((int32_t)(now - r->created_ms) >= (int32_t)r->timeout_ms) {
        fail_request(r, ZNH_E_TIMEDOUT);
        return;
    }
    const znh_service_t *svc = service;
    if (svc == NULL) {
        fail_request(r, ZNH_E_NOSERVICE);
        return;
    }
    switch (r->phase) {
        case PH_CONNECT: {
            znh_state_t st;
            memset(&st, 0, sizeof(st));
            int32_t rc = svc->state(service_ctx, &r->id, &st);
            if (rc < 0) {
                fail_request(r, -rc);
                return;
            }
            if (st.kind == 0) {
                return;
            }
            if (st.kind == 2) {
                fail_request(r, st.code < 0 ? -st.code : ZNH_E_IO);
                return;
            }
            if (st.kind != 1) {
                fail_request(r, ZNH_E_IO);
                return;
            }
            r->phase = PH_SEND_HEAD;
            return;
        }
        case PH_SEND_HEAD: {
            if (r->head_off >= r->head_len) {
                r->phase = r->body_len > 0 ? PH_SEND_BODY : PH_READ;
                return;
            }
            uint32_t written = 0;
            int32_t rc = svc->write(service_ctx, &r->id, r->head + r->head_off,
                                    (uint32_t)(r->head_len - r->head_off), &written);
            if (rc == -ZNH_E_AGAIN) {
                return;
            }
            if (rc < 0) {
                fail_request(r, -rc);
                return;
            }
            if (written > (uint32_t)(r->head_len - r->head_off)) {
                fail_request(r, ZNH_E_IO);
                return;
            }
            r->head_off = (uint16_t)(r->head_off + written);
            if (r->head_off >= r->head_len) {
                r->phase = r->body_len > 0 ? PH_SEND_BODY : PH_READ;
            }
            return;
        }
        case PH_SEND_BODY: {
            if (r->body_len == 0 || r->body_off >= r->body_len) {
                r->phase = PH_READ;
                return;
            }
            if (r->body_obj == MP_OBJ_NULL) {
                fail_request(r, ZNH_E_IO);
                return;
            }
            size_t blen = 0;
            const uint8_t *bp = (const uint8_t *)mp_obj_str_get_data(r->body_obj, &blen);
            if (blen < r->body_len) {
                fail_request(r, ZNH_E_IO);
                return;
            }
            uint32_t remaining = r->body_len - r->body_off;
            uint32_t chunk = remaining > ZNH_READ_MAX ? ZNH_READ_MAX : remaining;
            uint32_t written = 0;
            int32_t rc = svc->write(service_ctx, &r->id, bp + r->body_off, chunk, &written);
            if (rc == -ZNH_E_AGAIN) {
                return;
            }
            if (rc < 0) {
                fail_request(r, -rc);
                return;
            }
            if (written > chunk) {
                fail_request(r, ZNH_E_IO);
                return;
            }
            r->body_off += written;
            if (r->body_off >= r->body_len) {
                r->phase = PH_READ;
            }
            return;
        }
        case PH_READ:
            read_more(r);
            return;
        default:
            return;
    }
}

// ---- objects ---------------------------------------------------------------

static znh_request_t *req_ptr(mp_obj_t obj) {
    return MP_OBJ_TO_PTR(obj);
}

static znh_request_t *live_req(mp_obj_t self_in) {
    znh_request_t *r = req_ptr(self_in);
    if (r->closed || r->released || !owner_ok(r)) {
        raise_errno(MP_EBADF);
    }
    return r;
}

static znh_request_t *live_resp_req(mp_obj_t self_in) {
    znh_response_t *self = MP_OBJ_TO_PTR(self_in);
    if (self->req == MP_OBJ_NULL) {
        raise_errno(MP_EBADF);
    }
    return live_req(self->req);
}

// ---- Request methods -------------------------------------------------------

static mp_obj_t request_done(mp_obj_t self_in) {
    znh_request_t *r = live_req(self_in);
    advance(r);
    return mp_obj_new_bool(r->head_ready || r->failed || r->cancelled);
}
static MP_DEFINE_CONST_FUN_OBJ_1(request_done_obj, request_done);

static mp_obj_t request_result(mp_obj_t self_in) {
    znh_request_t *r = live_req(self_in);
    if (r->cancelled) {
        raise_errno(MP_ECANCELED);
    }
    if (!r->head_ready) {
        advance(r);
        if (r->cancelled) {
            raise_errno(MP_ECANCELED);
        }
        if (!r->head_ready) {
            if (r->failed) {
                raise_code(r->error);
            }
            raise_errno(MP_EAGAIN);
        }
    }
    if (r->result_obj != MP_OBJ_NULL) {
        return r->result_obj;
    }
    znh_response_t *resp = mp_obj_malloc(znh_response_t, &znh_response_type);
    resp->req = self_in;
    r->result_obj = MP_OBJ_FROM_PTR(resp);
    return r->result_obj;
}
static MP_DEFINE_CONST_FUN_OBJ_1(request_result_obj, request_result);

static mp_obj_t request_cancel(mp_obj_t self_in) {
    znh_request_t *r = live_req(self_in);
    if (r->cancelled) {
        return mp_const_none;
    }
    r->cancelled = true;
    r->phase = PH_END;
    close_transport(r);
    free_parser(r);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(request_cancel_obj, request_cancel);

static mp_obj_t request_close(mp_obj_t self_in) {
    znh_request_t *r = req_ptr(self_in);
    if (r->closed) {
        return mp_const_none;
    }
    r->closed = true;
    release_request(r);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(request_close_obj, request_close);

static mp_obj_t request_del(mp_obj_t self_in) {
    znh_request_t *r = req_ptr(self_in);
    if (!r->closed) {
        r->closed = true;
        release_request(r);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(request_del_obj, request_del);

static void request_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    znh_request_t *r = req_ptr(self_in);
    if (attr == MP_QSTR_closed) {
        dest[0] = mp_obj_new_bool(r->closed);
        return;
    }
    dest[1] = MP_OBJ_SENTINEL;
}

static const mp_rom_map_elem_t request_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR_done), MP_ROM_PTR(&request_done_obj) },
    { MP_ROM_QSTR(MP_QSTR_result), MP_ROM_PTR(&request_result_obj) },
    { MP_ROM_QSTR(MP_QSTR_cancel), MP_ROM_PTR(&request_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&request_close_obj) },
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&request_del_obj) },
};
static MP_DEFINE_CONST_DICT(request_locals, request_locals_table);

MP_DEFINE_CONST_OBJ_TYPE(
    znh_request_type,
    MP_QSTR_Request,
    MP_TYPE_FLAG_NONE,
    attr, request_attr,
    locals_dict, &request_locals
    );

// ---- Response methods ------------------------------------------------------

static mp_obj_t response_status_attr(mp_obj_t self_in) {
    znh_request_t *r = live_resp_req(self_in);
    if (!r->head_ready || r->parser < 0) {
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    int32_t status = znx_http_parser_status((uint32_t)r->parser);
    return MP_OBJ_NEW_SMALL_INT(status < 0 ? 0 : status);
}

static mp_obj_t response_headers_attr(mp_obj_t self_in) {
    znh_request_t *r = live_resp_req(self_in);
    if (r->parser < 0) {
        return mp_obj_new_tuple(0, NULL);
    }
    uint32_t count = znx_http_parser_header_count((uint32_t)r->parser);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    uint8_t name[ZNH_HEAD_MAX];
    uint8_t value[ZNH_HEAD_MAX];
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t nl = 0;
        uint32_t vl = 0;
        int32_t rc = znx_http_parser_header_at((uint32_t)r->parser, i, name, sizeof(name), &nl,
                                               value, sizeof(value), &vl);
        if (rc != 0) {
            continue;
        }
        mp_obj_t pair[2] = { mp_obj_new_bytes(name, nl), mp_obj_new_bytes(value, vl) };
        mp_obj_list_append(list, mp_obj_new_tuple(2, pair));
    }
    size_t n = 0;
    mp_obj_t *items = NULL;
    mp_obj_list_get(list, &n, &items);
    return mp_obj_new_tuple(n, items);
}

static void response_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    if (attr == MP_QSTR_status) {
        dest[0] = response_status_attr(self_in);
        return;
    }
    if (attr == MP_QSTR_headers) {
        dest[0] = response_headers_attr(self_in);
        return;
    }
    dest[1] = MP_OBJ_SENTINEL;
}

static mp_obj_t response_header(mp_obj_t self_in, mp_obj_t name_in) {
    znh_request_t *r = live_resp_req(self_in);
    if (!mp_obj_is_str_or_bytes(name_in)) {
        mp_raise_TypeError(MP_ERROR_TEXT("header name must be str or bytes"));
    }
    size_t name_len = 0;
    const char *name = mp_obj_str_get_data(name_in, &name_len);
    if (r->parser < 0) {
        return mp_const_none;
    }
    uint8_t value[ZNH_HEAD_MAX];
    uint32_t vl = 0;
    int32_t rc = znx_http_parser_header((uint32_t)r->parser, (const uint8_t *)name,
                                        (uint32_t)name_len, value, sizeof(value), &vl);
    if (rc == 0) {
        return mp_obj_new_bytes(value, vl);
    }
    if (rc == -2) {
        raise_errno(MP_EIO);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(response_header_obj, response_header);

// Body read: >0 bytes, 0 EOF, -ZNH_E_AGAIN blocked, or another negative error.
// Cancellation is reported as -1000 so the callers can raise ECANCELED.
#define ZNH_READ_CANCELLED (-1000)
static int32_t body_read(znh_request_t *r, void *buf, uint32_t cap) {
    advance(r);
    if (r->cancelled) {
        return ZNH_READ_CANCELLED;
    }
    if (r->failed) {
        return -(r->error != 0 ? r->error : ZNH_E_IO);
    }
    if (r->parser < 0) {
        return -ZNH_E_BADF;
    }
    if (cap > 0) {
        uint32_t n = znx_http_parser_read((uint32_t)r->parser, buf, cap);
        if (n > 0) {
            return (int32_t)n;
        }
    }
    int32_t state = znx_http_parser_state((uint32_t)r->parser);
    if (state == 1 && znx_http_parser_drained((uint32_t)r->parser)) {
        return 0;
    }
    if (state == 2) {
        return -ZNH_E_IO;
    }
    return -ZNH_E_AGAIN;
}

static mp_obj_t response_readinto(mp_obj_t self_in, mp_obj_t buf_in) {
    znh_request_t *r = live_resp_req(self_in);
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(buf_in, &bufinfo, MP_BUFFER_WRITE);
    if (r->cancelled) {
        raise_errno(MP_ECANCELED);
    }
    if (bufinfo.len == 0) {
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    uint32_t cap = bufinfo.len > 1024u ? 1024u : (uint32_t)bufinfo.len;
    int32_t rc = body_read(r, bufinfo.buf, cap);
    if (rc == ZNH_READ_CANCELLED) {
        raise_errno(MP_ECANCELED);
    }
    if (rc == -ZNH_E_AGAIN) {
        return mp_const_none;
    }
    if (rc < 0) {
        raise_code(-rc);
    }
    return MP_OBJ_NEW_SMALL_INT(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_2(response_readinto_obj, response_readinto);

static mp_obj_t response_read(mp_obj_t self_in, mp_obj_t n_in) {
    znh_request_t *r = live_resp_req(self_in);
    mp_int_t n = mp_obj_get_int(n_in);
    if (n < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("negative size"));
    }
    if (r->cancelled) {
        raise_errno(MP_ECANCELED);
    }
    if (n == 0) {
        return mp_obj_new_bytes(NULL, 0);
    }
    uint32_t cap = (uint32_t)n > 1024u ? 1024u : (uint32_t)n;
    uint8_t buf[1024];
    int32_t rc = body_read(r, buf, cap);
    if (rc == ZNH_READ_CANCELLED) {
        raise_errno(MP_ECANCELED);
    }
    if (rc == -ZNH_E_AGAIN) {
        return mp_const_none;
    }
    if (rc < 0) {
        raise_code(-rc);
    }
    if (rc == 0) {
        return mp_obj_new_bytes(NULL, 0);
    }
    return mp_obj_new_bytes(buf, (size_t)rc);
}
static MP_DEFINE_CONST_FUN_OBJ_2(response_read_obj, response_read);

static mp_obj_t response_cancel(mp_obj_t self_in) {
    znh_response_t *self = MP_OBJ_TO_PTR(self_in);
    if (self->req == MP_OBJ_NULL) {
        raise_errno(MP_EBADF);
    }
    return request_cancel(self->req);
}
static MP_DEFINE_CONST_FUN_OBJ_1(response_cancel_obj, response_cancel);

static mp_obj_t response_close(mp_obj_t self_in) {
    znh_response_t *self = MP_OBJ_TO_PTR(self_in);
    if (self->req == MP_OBJ_NULL) {
        raise_errno(MP_EBADF);
    }
    return request_close(self->req);
}
static MP_DEFINE_CONST_FUN_OBJ_1(response_close_obj, response_close);

static const mp_rom_map_elem_t response_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR_header), MP_ROM_PTR(&response_header_obj) },
    { MP_ROM_QSTR(MP_QSTR_readinto), MP_ROM_PTR(&response_readinto_obj) },
    { MP_ROM_QSTR(MP_QSTR_read), MP_ROM_PTR(&response_read_obj) },
    { MP_ROM_QSTR(MP_QSTR_cancel), MP_ROM_PTR(&response_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&response_close_obj) },
};
static MP_DEFINE_CONST_DICT(response_locals, response_locals_table);

MP_DEFINE_CONST_OBJ_TYPE(
    znh_response_type,
    MP_QSTR_Response,
    MP_TYPE_FLAG_NONE,
    attr, response_attr,
    locals_dict, &response_locals
    );

// ---- argument preparation --------------------------------------------------

static void raise_head_error(int32_t head_len) {
    const char *msg = "request";
    switch (head_len) {
        case -1: msg = "port"; break;
        case -2: msg = "host"; break;
        case -3: msg = "target"; break;
        case -4: msg = "body not allowed"; break;
        case -5: msg = "too many headers"; break;
        case -6: msg = "header name"; break;
        case -7: msg = "reserved header"; break;
        case -8: msg = "header value"; break;
        case -9: msg = "headers too long"; break;
        case -10: msg = "header text"; break;
        default: break;
    }
    mp_raise_msg_varg(&mp_type_ValueError, MP_ERROR_TEXT("%s"), msg);
}

// Drains a declared-length upload writer into one C-owned bytes object. Runs
// only after the request head is validated and serialized.
static mp_obj_t drain_upload_writer(const mp_obj_t *readinto, const mp_obj_t *read,
                                    uint32_t length) {
    vstr_t vstr;
    vstr_init(&vstr, (size_t)length > 0 ? (size_t)length : 1u);
    size_t got = 0;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        while (got < (size_t)length) {
            size_t remaining = (size_t)length - got;
            size_t chunk = remaining > 512u ? 512u : remaining;
            if (readinto[0] != MP_OBJ_NULL) {
                static const uint8_t zeros[512];
                mp_obj_t buf_obj = mp_obj_new_bytearray(chunk, zeros);
                mp_obj_t call[3] = { readinto[0], readinto[1], buf_obj };
                mp_obj_t res = mp_call_method_n_kw(1, 0, call);
                mp_int_t n = mp_obj_get_int(res);
                if (n <= 0 || (size_t)n > chunk) {
                    mp_raise_ValueError(MP_ERROR_TEXT("short upload"));
                }
                mp_buffer_info_t cb;
                mp_get_buffer_raise(buf_obj, &cb, MP_BUFFER_WRITE);
                if (cb.len < (size_t)n) {
                    mp_raise_ValueError(MP_ERROR_TEXT("short upload"));
                }
                vstr_add_strn(&vstr, (const char *)cb.buf, (size_t)n);
                got += (size_t)n;
            } else {
                mp_obj_t n_obj = mp_obj_new_int_from_uint(chunk);
                mp_obj_t call[3] = { read[0], read[1], n_obj };
                mp_obj_t res = mp_call_method_n_kw(1, 0, call);
                if (!mp_obj_is_str_or_bytes(res)) {
                    mp_raise_TypeError(MP_ERROR_TEXT("read must return bytes"));
                }
                size_t n = 0;
                const char *p = mp_obj_str_get_data(res, &n);
                if (n == 0 || n > chunk) {
                    mp_raise_ValueError(MP_ERROR_TEXT("short upload"));
                }
                vstr_add_strn(&vstr, p, n);
                got += n;
            }
        }
        nlr_pop();
    } else {
        vstr_clear(&vstr);
        nlr_jump(nlr.ret_val);
    }
    return mp_obj_new_bytes_from_vstr(&vstr);
}

// ---- znet.request ----------------------------------------------------------

static mp_obj_t znh_request(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_method, ARG_url, ARG_headers, ARG_body, ARG_timeout_ms };
    static const mp_arg_t allowed[] = {
        { MP_QSTR_method, MP_ARG_REQUIRED | MP_ARG_OBJ, { .u_obj = MP_OBJ_NULL } },
        { MP_QSTR_url, MP_ARG_REQUIRED | MP_ARG_OBJ, { .u_obj = MP_OBJ_NULL } },
        { MP_QSTR_headers, MP_ARG_OBJ, { .u_rom_obj = MP_ROM_NONE } },
        { MP_QSTR_body, MP_ARG_OBJ, { .u_rom_obj = MP_ROM_NONE } },
        { MP_QSTR_timeout_ms, MP_ARG_INT, { .u_int = (mp_int_t)ZNH_TIMEOUT_DEFAULT } },
    };
    mp_arg_val_t args[MP_ARRAY_SIZE(allowed)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed), allowed, args);

    uint8_t slot;
    uint32_t generation;
    if (!current_instance(&slot, &generation)) {
        mp_raise_ValueError(MP_ERROR_TEXT("system code must name an owner"));
    }
    if (service == NULL) {
        raise_errno(MP_ENODEV);
    }
    if (!mp_obj_is_str_or_bytes(args[ARG_method].u_obj)) {
        mp_raise_TypeError(MP_ERROR_TEXT("method must be str"));
    }
    size_t method_len = 0;
    const char *method = mp_obj_str_get_data(args[ARG_method].u_obj, &method_len);
    int32_t method_num = znx_http_method((const uint8_t *)method, (uint32_t)method_len);
    if (method_num < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("method"));
    }
    if (!mp_obj_is_str_or_bytes(args[ARG_url].u_obj)) {
        mp_raise_TypeError(MP_ERROR_TEXT("url must be str"));
    }
    size_t url_len = 0;
    const char *url = mp_obj_str_get_data(args[ARG_url].u_obj, &url_len);
    uint8_t host[256];
    uint8_t target[257];
    uint32_t scheme = 0;
    uint16_t port = 0;
    uint32_t host_len = 0;
    uint32_t target_len = 0;
    int32_t urc = znx_http_parse_url((const uint8_t *)url, (uint32_t)url_len, &scheme, &port,
        host, sizeof(host), &host_len, target, sizeof(target), &target_len);
    if (urc != 0) {
        const char *msg = "url";
        if (urc == -2) msg = "host";
        else if (urc == -3) msg = "port";
        else if (urc == -4) msg = "target";
        else if (urc == -5) msg = "userinfo";
        else if (urc == -6) msg = "fragment";
        mp_raise_msg_varg(&mp_type_ValueError, MP_ERROR_TEXT("%s"), msg);
    }
    mp_int_t timeout_ms = args[ARG_timeout_ms].u_int;
    if (timeout_ms < 1 || timeout_ms > (mp_int_t)ZNH_TIMEOUT_MAX) {
        mp_raise_ValueError(MP_ERROR_TEXT("timeout_ms"));
    }

    znh_header_t hdrs[ZNH_HEADERS_MAX];
    memset(hdrs, 0, sizeof(hdrs));
    uint32_t hcount = 0;
    mp_obj_t headers = args[ARG_headers].u_obj;
    if (headers != mp_const_none && headers != MP_OBJ_NULL) {
        if (!mp_obj_is_exact_type(headers, &mp_type_dict)) {
            mp_raise_TypeError(MP_ERROR_TEXT("headers must be a dict"));
        }
        mp_map_t *map = mp_obj_dict_get_map(headers);
        if (map->used > ZNH_HEADERS_MAX) {
            mp_raise_ValueError(MP_ERROR_TEXT("too many headers"));
        }
        for (size_t i = 0; i < map->alloc; ++i) {
            if (!mp_map_slot_is_filled(map, i)) {
                continue;
            }
            mp_obj_t key = map->table[i].key;
            mp_obj_t val = map->table[i].value;
            if (!mp_obj_is_str_or_bytes(key) || !mp_obj_is_str_or_bytes(val)) {
                mp_raise_TypeError(MP_ERROR_TEXT("header names and values must be str or bytes"));
            }
            size_t kl = 0;
            size_t vl = 0;
            const char *kp = mp_obj_str_get_data(key, &kl);
            const char *vp = mp_obj_str_get_data(val, &vl);
            if (hcount >= ZNH_HEADERS_MAX) {
                mp_raise_ValueError(MP_ERROR_TEXT("too many headers"));
            }
            hdrs[hcount].name = (const uint8_t *)kp;
            hdrs[hcount].name_len = (uint32_t)kl;
            hdrs[hcount].value = (const uint8_t *)vp;
            hdrs[hcount].value_len = (uint32_t)vl;
            hcount++;
        }
    }

    uint32_t body_len = 0;
    uint32_t body_kind = 0;
    mp_obj_t body_obj = MP_OBJ_NULL;
    bool is_writer = false;
    mp_obj_t body_arg = args[ARG_body].u_obj;
    if (body_arg != mp_const_none) {
        if (mp_obj_is_str(body_arg)) {
            mp_raise_TypeError(MP_ERROR_TEXT("body must be bytes or a writer"));
        }
        mp_buffer_info_t bb;
        if (mp_get_buffer(body_arg, &bb, MP_BUFFER_READ)) {
            if (bb.len > ZNH_BODY_MAX) {
                mp_raise_ValueError(MP_ERROR_TEXT("body too long"));
            }
            body_kind = 1;
            body_len = (uint32_t)bb.len;
            body_obj = mp_obj_new_bytes(bb.buf, bb.len);
        } else {
            // A declared-length upload writer. Its length is not read yet:
            // validate the head before invoking any guest writer code.
            is_writer = true;
            body_kind = 2;
            body_len = 0;
        }
    }

    // Prevalidate with the raw header pointers before any Python callback
    // (writer .length/readinto/read) can mutate the dict or collect garbage.
    uint8_t head[ZNH_HEAD_MAX];
    int32_t head_len = znx_http_request_head((uint32_t)method_num, scheme, host, host_len, port,
        target, target_len, hdrs, hcount, body_kind, body_len, head, sizeof(head));
    if (head_len < 0) {
        raise_head_error(head_len);
    }

    // Copy the validated header names and values into bounded C-owned storage.
    // The serialized head fits ZNH_HEAD_MAX, so their total fits it too.
    znh_header_t chdrs[ZNH_HEADERS_MAX];
    memset(chdrs, 0, sizeof(chdrs));
    uint8_t hcopy[ZNH_HEAD_MAX];
    size_t hoff = 0;
    for (uint32_t i = 0; i < hcount; ++i) {
        size_t nl = hdrs[i].name_len;
        size_t vl = hdrs[i].value_len;
        if (nl + vl > sizeof(hcopy) - hoff) {
            raise_head_error(-9);
        }
        if (nl > 0) {
            memcpy(hcopy + hoff, hdrs[i].name, nl);
        }
        chdrs[i].name = hcopy + hoff;
        chdrs[i].name_len = (uint32_t)nl;
        hoff += nl;
        if (vl > 0) {
            memcpy(hcopy + hoff, hdrs[i].value, vl);
        }
        chdrs[i].value = hcopy + hoff;
        chdrs[i].value_len = (uint32_t)vl;
        hoff += vl;
    }

    mp_obj_t readinto[2] = { MP_OBJ_NULL, MP_OBJ_NULL };
    mp_obj_t read[2] = { MP_OBJ_NULL, MP_OBJ_NULL };
    if (is_writer) {
        mp_obj_t ld[2] = { MP_OBJ_NULL, MP_OBJ_NULL };
        mp_load_method_maybe(body_arg, MP_QSTR_length, ld);
        if (ld[0] == MP_OBJ_NULL || ld[1] != MP_OBJ_NULL) {
            mp_raise_TypeError(MP_ERROR_TEXT("body must be bytes or a writer with length"));
        }
        mp_int_t length = mp_obj_get_int(ld[0]);
        if (length < 0 || length > (mp_int_t)ZNH_BODY_MAX) {
            mp_raise_ValueError(MP_ERROR_TEXT("body length"));
        }
        body_kind = 2;
        body_len = (uint32_t)length;
    }

    // Serialize with the C-owned header copy. No Python callback runs between
    // the copy and this call, and the actual body length is known now.
    head_len = znx_http_request_head((uint32_t)method_num, scheme, host, host_len, port,
        target, target_len, chdrs, hcount, body_kind, body_len, head, sizeof(head));
    if (head_len < 0) {
        raise_head_error(head_len);
    }

    if (is_writer) {
        mp_load_method_maybe(body_arg, MP_QSTR_readinto, readinto);
        mp_load_method_maybe(body_arg, MP_QSTR_read, read);
        if (readinto[0] == MP_OBJ_NULL && read[0] == MP_OBJ_NULL) {
            mp_raise_TypeError(MP_ERROR_TEXT("writer needs readinto or read"));
        }
        body_obj = drain_upload_writer(readinto, read, body_len);
    }

    znh_request_t *r = mp_obj_malloc_with_finaliser(znh_request_t, &znh_request_type);
    memset(r, 0, sizeof(*r));
    r->base.type = &znh_request_type;
    r->slot = slot;
    r->generation = generation;
    r->method = (uint8_t)method_num;
    r->scheme = (uint8_t)scheme;
    r->port = port;
    r->parser = -1;
    r->body_obj = MP_OBJ_NULL;
    r->result_obj = MP_OBJ_NULL;
    r->timeout_ms = (uint32_t)timeout_ms;
    r->created_ms = mp_hal_ticks_ms();
    r->head_len = (uint16_t)head_len;
    memcpy(r->head, head, (size_t)head_len);
    r->body_len = body_len;
    r->body_obj = body_obj;
    r->phase = PH_CONNECT;

    int32_t parser = znx_http_parser_new((uint32_t)method_num);
    if (parser < 0 || (uint32_t)parser >= ZNH_RESPONSE_SLOTS) {
        if (parser >= 0) {
            znx_http_parser_free((uint32_t)parser);
        }
        r->closed = true;
        release_request(r);
        raise_errno(MP_ENOMEM);
    }
    r->parser = (int16_t)parser;
    parser_owners[(uint32_t)parser] = r;

    zn_identity_t id;
    memset(&id, 0, sizeof(id));
    int32_t rc = service->open(service_ctx, slot, generation, (uint8_t)scheme, host, host_len,
                               port, 1u, r->created_ms, &id);
    if (rc < 0 || rc > 0) {
        r->closed = true;
        release_request(r);
        raise_code(rc < 0 ? -rc : ZNH_E_IO);
    }
    if (id.slot != slot || id.generation != generation) {
        r->closed = true;
        if (service != NULL) {
            (void)service->close(service_ctx, &id);
        }
        release_request(r);
        raise_errno(MP_EIO);
    }
    r->id = id;
    r->has_resource = true;
    return MP_OBJ_FROM_PTR(r);
}
MP_DEFINE_CONST_FUN_OBJ_KW(znh_request_obj, 2, znh_request);

// SPDX-License-Identifier: Apache-2.0
//
// The `_znet_socket` module (task N57). znet_socket.h describes the guest
// API, the service the objects call and the caller duties.
//
// An object holds the full zn_identity_t of its resource and nothing else:
// no pointer to storage of the service, no buffer, no PCB. Every call names
// the resource by that identity, so a resource that ended, an owner that
// stopped and a VM that was reset all answer for themselves.
//
// Lifetime. The object is allocated before the service creates the resource
// (socket(), accept()), so a failed allocation consumes nothing, and a
// failure after the service created it closes it at once. A socket that is
// collected unclosed is closed by its finaliser through the same path. The
// stream protocol serves readinto and write, and its ioctl serves close and
// the poll request, which znet_poll.c answers.
//
// Locking. This file holds no lock. Its counters are atomic, the service
// pointer is set at boot, and a call into the service never happens inside
// a nlr handler that allocates.

#include <stdio.h>
#include <string.h>

#include "py/mperrno.h"
#include "py/runtime.h"
#include "py/stream.h"

#include "net_abi.h"
#include "zeniba_ipc_py.h"
#include "znet_poll.h"
#include "znet_socket.h"

// Python-visible numbers. The socket options keep the vendor's values where
// the pinned modlwip has them (SOL_SOCKET 1, SO_REUSEADDR 4, SO_BROADCAST
// 0x20, IPPROTO_IP 0, IP_ADD_MEMBERSHIP 0x400, IP_DROP_MEMBERSHIP 0x401,
// MSG_DONTWAIT 2); the rest continue its numbering.
#define ZNSK_AF_INET 2
#define ZNSK_AF_INET6 10
#define ZNSK_SOCK_STREAM 1
#define ZNSK_SOCK_DGRAM 2
#define ZNSK_SOCK_RAW 3
#define ZNSK_IPPROTO_IP 0
#define ZNSK_IPPROTO_TCP 6
#define ZNSK_IPPROTO_UDP 17
#define ZNSK_SOL_SOCKET 1
#define ZNSK_SO_REUSEADDR 0x04
#define ZNSK_SO_BROADCAST 0x20
#define ZNSK_SO_ERROR 0x1007
#define ZNSK_SO_TYPE 0x1008
#define ZNSK_IP_ADD_MEMBERSHIP 0x400
#define ZNSK_IP_DROP_MEMBERSHIP 0x401
#define ZNSK_IP_MULTICAST_TTL 0x402
#define ZNSK_MSG_DONTWAIT 0x02

static const znsk_service_t *service;
static void *service_ctx;
static znsk_stats_t stats;

#define COUNT(field) ((void)__atomic_fetch_add(&stats.field, 1u, __ATOMIC_RELAXED))

// The unix test build names a hook that runs where accept() builds its result.
#ifndef ZNSK_ALLOC_HOOK
#define ZNSK_ALLOC_HOOK() ((void)0)
#endif

typedef struct {
    mp_obj_base_t base;
    zn_identity_t id;
    uint8_t kind;      // ZNSK_STREAM or ZNSK_DGRAM
    bool open;         // holds a resource of the service
    bool truncated;    // the last datagram taken lost bytes
    uint8_t options;   // bit 0 SO_REUSEADDR, bit 1 SO_BROADCAST, as set
} znsk_socket_t;

static znsk_socket_t *new_socket(uint8_t kind);

void znsk_bind(const znsk_service_t *svc, void *ctx) {
    service = svc;
    service_ctx = ctx;
}

void znsk_reset(void) {
    stats.opened = 0;
    stats.accepted = 0;
    stats.refused = 0;
    stats.closed = 0;
    stats.finalised = 0;
    stats.bad_result = 0;
}

znsk_stats_t znsk_stats(void) {
    znsk_stats_t copy;
    copy.opened = __atomic_load_n(&stats.opened, __ATOMIC_RELAXED);
    copy.accepted = __atomic_load_n(&stats.accepted, __ATOMIC_RELAXED);
    copy.refused = __atomic_load_n(&stats.refused, __ATOMIC_RELAXED);
    copy.closed = __atomic_load_n(&stats.closed, __ATOMIC_RELAXED);
    copy.finalised = __atomic_load_n(&stats.finalised, __ATOMIC_RELAXED);
    copy.bad_result = __atomic_load_n(&stats.bad_result, __ATOMIC_RELAXED);
    return copy;
}

void znsk_owner_stopped(uint8_t slot, uint32_t generation) {
    if (service != NULL) {
        service->owner_stopped(service_ctx, slot, generation);
    }
}

void znsk_shutdown(void) {
    if (service != NULL) {
        service->shutdown(service_ctx);
    }
}

// ---- errors --------------------------------------------------------------

int32_t znsk_error_from_status(uint8_t op, zn_status_t status) {
    switch (status) {
        case ZN_STATUS_OK:
            return 0;
        case ZN_STATUS_WOULD_BLOCK:
            return -(op == ZNSK_OP_CONNECT ? ZNSK_E_INPROGRESS : ZNSK_E_AGAIN);
        case ZN_STATUS_INVALID:
            return -ZNSK_E_INVAL;
        case ZN_STATUS_STALE:
            return -ZNSK_E_BADF;
        case ZN_STATUS_BUSY:
            return -(op == ZNSK_OP_BIND ? ZNSK_E_ADDRINUSE : op == ZNSK_OP_CONNECT ? ZNSK_E_ALREADY : ZNSK_E_AGAIN);
        case ZN_STATUS_NO_SPACE:
            return -ZNSK_E_NOMEM;
        case ZN_STATUS_CLOSED:
            return -(op == ZNSK_OP_SEND ? ZNSK_E_PIPE : ZNSK_E_NOTCONN);
        case ZN_STATUS_CANCELLED:
            return -ZNSK_E_CONNABORTED;
        default:
            return -ZNSK_E_IO;
    }
}

// The one table from a service error to the port's errno.
static int errno_of(int32_t code) {
    switch (code) {
        case ZNSK_E_AGAIN: return MP_EAGAIN;
        case ZNSK_E_INPROGRESS: return MP_EINPROGRESS;
        case ZNSK_E_ALREADY: return MP_EALREADY;
        case ZNSK_E_ISCONN: return MP_EISCONN;
        case ZNSK_E_NOTCONN: return MP_ENOTCONN;
        case ZNSK_E_INVAL: return MP_EINVAL;
        case ZNSK_E_BADF: return MP_EBADF;
        case ZNSK_E_ADDRINUSE: return MP_EADDRINUSE;
        case ZNSK_E_NOMEM: return MP_ENOMEM;
        case ZNSK_E_CONNRESET: return MP_ECONNRESET;
        case ZNSK_E_CONNREFUSED: return MP_ECONNREFUSED;
        case ZNSK_E_CONNABORTED: return MP_ECONNABORTED;
        case ZNSK_E_TIMEDOUT: return MP_ETIMEDOUT;
        case ZNSK_E_PIPE: return MP_EPIPE;
        case ZNSK_E_MSGSIZE: return MP_EINVAL;
        case ZNSK_E_NETDOWN: return MP_EHOSTUNREACH;
        case ZNSK_E_HOSTUNREACH: return MP_EHOSTUNREACH;
        case ZNSK_E_OPNOTSUPP: return MP_EOPNOTSUPP;
        case ZNSK_E_ADDRNOTAVAIL: return MP_EINVAL;
        default: return MP_EIO;
    }
}

// A service result: a count from 0 to max_ok, or a listed error. Anything
// else is a defect of the service; it is counted and reads as EIO.
static int32_t sane(int32_t rc, uint32_t max_ok) {
    if (rc >= 0) {
        if ((uint32_t)rc <= max_ok) {
            return rc;
        }
    } else if (rc >= -ZNSK_E_IO) {
        return rc;
    }
    COUNT(bad_result);
    return -ZNSK_E_IO;
}

static NORETURN void raise_errno(int err) {
    mp_raise_OSError(err);
}

static NORETURN void raise_code(int32_t rc) {
    raise_errno(errno_of(-rc));
}

// ---- helpers -------------------------------------------------------------

// Whether an instance is bound to this thread, and which. zi_port_bound()
// raises when none is; system code has none.
static bool current_instance(uint8_t *slot, uint32_t *generation) {
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        zi_port_bound(slot, generation);
        nlr_pop();
        return true;
    }
    return false;
}

static znsk_socket_t *socket_ptr(mp_obj_t self_in) {
    return MP_OBJ_TO_PTR(self_in);
}

static const znsk_service_t *need_service(void) {
    if (service == NULL) {
        raise_errno(MP_ENODEV);
    }
    return service;
}

// The caller owns the socket: the bound instance matches, or none is bound.
static bool owner_ok(const znsk_socket_t *self) {
    uint8_t slot;
    uint32_t generation;
    return !current_instance(&slot, &generation) || (slot == self->id.slot && generation == self->id.generation);
}

// An open socket the caller owns, else EBADF.
static znsk_socket_t *live(mp_obj_t self_in) {
    znsk_socket_t *self = socket_ptr(self_in);
    if (!self->open || !owner_ok(self)) {
        raise_errno(MP_EBADF);
    }
    return self;
}

static znsk_socket_t *live_kind(mp_obj_t self_in, uint8_t kind) {
    znsk_socket_t *self = live(self_in);
    if (self->kind != kind) {
        raise_errno(MP_EOPNOTSUPP);
    }
    return self;
}

// Frees the resource once. Never raises.
static void close_socket(znsk_socket_t *self, bool finalising) {
    if (!self->open) {
        return;
    }
    self->open = false;
    COUNT(closed);
    if (finalising) {
        COUNT(finalised);
    }
    if (service != NULL) {
        (void)service->close(service_ctx, &self->id);
    }
}

static bool parse_ipv4(const char *s, size_t len, uint8_t ip[4]) {
    if (len == 0) {
        memset(ip, 0, 4);
        return true;
    }
    size_t i = 0;
    for (unsigned part = 0; part < 4; ++part) {
        unsigned value = 0;
        unsigned digits = 0;
        while (i < len && s[i] >= '0' && s[i] <= '9' && digits < 4) {
            value = value * 10u + (unsigned)(s[i] - '0');
            digits++;
            i++;
        }
        if (digits == 0 || digits > 3 || value > 255u) {
            return false;
        }
        ip[part] = (uint8_t)value;
        if (part < 3) {
            if (i >= len || s[i] != '.') {
                return false;
            }
            i++;
        }
    }
    return i == len;
}

// (host, port) with a dotted quad or "" and a port from 0 to 65535.
static void parse_addr(mp_obj_t obj, znsk_addr_t *out) {
    mp_obj_t *items;
    mp_obj_get_array_fixed_n(obj, 2, &items);
    size_t len;
    const char *host = mp_obj_str_get_data(items[0], &len);
    mp_int_t port = mp_obj_get_int(items[1]);
    if (!parse_ipv4(host, len, out->ip) || port < 0 || port > 65535) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid arguments"));
    }
    out->port = (uint16_t)port;
}

static mp_obj_t format_addr(const znsk_addr_t *a) {
    char text[16];
    int n = snprintf(text, sizeof(text), "%u.%u.%u.%u", a->ip[0], a->ip[1], a->ip[2], a->ip[3]);
    mp_obj_t items[2] = { mp_obj_new_str(text, (size_t)n), MP_OBJ_NEW_SMALL_INT(a->port) };
    return mp_obj_new_tuple(2, items);
}

// flags of recv, send and recvfrom: 0 or MSG_DONTWAIT.
static void check_flags(size_t n_args, const mp_obj_t *args, size_t index) {
    if (n_args > index) {
        mp_int_t flags = mp_obj_get_int(args[index]);
        if ((flags & ~ZNSK_MSG_DONTWAIT) != 0) {
            raise_errno(MP_EOPNOTSUPP);
        }
    }
}

// ---- I/O -----------------------------------------------------------------

// One send step. Stream: at most ZNSK_IO_MAX bytes, and zero taken for a
// nonempty buffer is not progress. Datagram: the whole buffer or an error.
// Returns the count or -ZNSK_E_*.
static int32_t do_send(znsk_socket_t *self, const void *buf, size_t len, const znsk_addr_t *to) {
    const znsk_service_t *svc = need_service();
    if (self->kind == ZNSK_STREAM) {
        uint32_t n = len > ZNSK_IO_MAX ? ZNSK_IO_MAX : (uint32_t)len;
        int32_t rc = sane(svc->send(service_ctx, &self->id, buf, n), n);
        return rc == 0 && n > 0 ? -ZNSK_E_AGAIN : rc;
    }
    if (len > INT32_MAX) {
        return -ZNSK_E_MSGSIZE;
    }
    return sane(svc->sendto(service_ctx, &self->id, buf, (uint32_t)len, to), (uint32_t)len);
}

// One receive step into buf of cap bytes (1 to ZNSK_IO_MAX). meta may be NULL.
static int32_t do_recv(znsk_socket_t *self, void *buf, uint32_t cap, znsk_meta_t *meta) {
    const znsk_service_t *svc = need_service();
    if (self->kind == ZNSK_STREAM) {
        return sane(svc->recv(service_ctx, &self->id, buf, cap), cap);
    }
    znsk_meta_t local;
    memset(&local, 0, sizeof(local));
    int32_t rc = sane(svc->recvfrom(service_ctx, &self->id, buf, cap, &local), cap);
    if (rc >= 0) {
        self->truncated = local.truncated != 0 || local.size > (uint32_t)rc;
        if (meta != NULL) {
            *meta = local;
        }
    }
    return rc;
}

static mp_uint_t znsk_stream_read(mp_obj_t self_in, void *buf, mp_uint_t size, int *errcode) {
    znsk_socket_t *self = socket_ptr(self_in);
    if (!self->open || !owner_ok(self)) {
        *errcode = MP_EBADF;
        return MP_STREAM_ERROR;
    }
    if (size == 0) {
        return 0;
    }
    int32_t rc = do_recv(self, buf, size > ZNSK_IO_MAX ? ZNSK_IO_MAX : (uint32_t)size, NULL);
    if (rc < 0) {
        *errcode = errno_of(-rc);
        return MP_STREAM_ERROR;
    }
    return (mp_uint_t)rc;
}

static mp_uint_t znsk_stream_write(mp_obj_t self_in, const void *buf, mp_uint_t size, int *errcode) {
    znsk_socket_t *self = socket_ptr(self_in);
    if (!self->open || !owner_ok(self)) {
        *errcode = MP_EBADF;
        return MP_STREAM_ERROR;
    }
    if (size == 0) {
        return 0;
    }
    int32_t rc = do_send(self, buf, size, NULL);
    if (rc < 0) {
        *errcode = errno_of(-rc);
        return MP_STREAM_ERROR;
    }
    return (mp_uint_t)rc;
}

// The readiness of one socket for znet_poll.c: one question to the service,
// no raise. A socket that is closed, or that the service no longer knows
// (its owner stopped, shutdown, a reused index), is POLLNVAL, so a pass over
// many sockets still answers for the others. The wrong instance is EBADF.
int znsk_ready(mp_obj_t obj, uint32_t *ready) {
    znsk_socket_t *self = socket_ptr(obj);
    *ready = ZNSK_READY_NVAL;
    if (!self->open) {
        return 0;
    }
    if (!owner_ok(self)) {
        return MP_EBADF;
    }
    if (service == NULL) {
        return 0;
    }
    uint32_t bits = 0;
    int32_t rc = service->poll(service_ctx, &self->id, &bits);
    if (rc == -ZNSK_E_BADF) {
        return 0;
    }
    if (rc != 0 || (bits & ~ZNSK_READY_MASK) != 0) {
        COUNT(bad_result);
        return MP_EIO;
    }
    *ready = bits;
    return 0;
}

// Close and poll. The poll request is answered by znet_poll.c.
static mp_uint_t znsk_stream_ioctl(mp_obj_t self_in, mp_uint_t request, uintptr_t arg, int *errcode) {
    switch (request) {
        case MP_STREAM_POLL:
            return znpl_socket_poll(self_in, arg, errcode);
        case MP_STREAM_CLOSE: {
            znsk_socket_t *self = socket_ptr(self_in);
            if (self->open && !owner_ok(self)) {
                *errcode = MP_EBADF;
                return MP_STREAM_ERROR;
            }
            close_socket(self, false);
            return 0;
        }
        default:
            *errcode = MP_EINVAL;
            return MP_STREAM_ERROR;
    }
}

static const mp_stream_p_t znsk_stream_p = {
    .read = znsk_stream_read,
    .write = znsk_stream_write,
    .ioctl = znsk_stream_ioctl,
};

static mp_obj_t znsk_del(mp_obj_t self_in) {
    znsk_socket_t *self = socket_ptr(self_in);
    if (self->open) {
        close_socket(self, true);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(znsk_del_obj, znsk_del);

// ---- methods -------------------------------------------------------------

static mp_obj_t znsk_bind_method(mp_obj_t self_in, mp_obj_t addr) {
    znsk_socket_t *self = live(self_in);
    znsk_addr_t local;
    parse_addr(addr, &local);
    int32_t rc = sane(need_service()->bind(service_ctx, &self->id, &local), 0);
    if (rc < 0) {
        raise_code(rc);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(znsk_bind_obj, znsk_bind_method);

static mp_obj_t znsk_listen_method(size_t n_args, const mp_obj_t *args) {
    znsk_socket_t *self = live_kind(args[0], ZNSK_STREAM);
    mp_int_t backlog = n_args > 1 ? mp_obj_get_int(args[1]) : 1;
    if (backlog < 1) {
        backlog = 1;
    } else if (backlog > (mp_int_t)ZNSK_BACKLOG_MAX) {
        backlog = ZNSK_BACKLOG_MAX;
    }
    int32_t rc = sane(need_service()->listen(service_ctx, &self->id, (uint8_t)backlog), 0);
    if (rc < 0) {
        raise_code(rc);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(znsk_listen_obj, 1, 2, znsk_listen_method);

static mp_obj_t znsk_accept_method(mp_obj_t self_in) {
    znsk_socket_t *self = live_kind(self_in, ZNSK_STREAM);
    const znsk_service_t *svc = need_service();
    // Allocate first: a failure here consumes no connection.
    znsk_socket_t *child = new_socket(ZNSK_STREAM);
    mp_obj_t child_obj = MP_OBJ_FROM_PTR(child);
    zn_identity_t id;
    znsk_addr_t peer;
    memset(&id, 0, sizeof(id));
    memset(&peer, 0, sizeof(peer));
    int32_t rc = sane(svc->accept(service_ctx, &self->id, &id, &peer), 0);
    if (rc < 0) {
        if (rc == -ZNSK_E_NOMEM) {
            COUNT(refused);
        }
        raise_code(rc);
    }
    // The child belongs to the accepting instance, which owns the listener.
    if (id.slot != self->id.slot || id.generation != self->id.generation) {
        COUNT(bad_result);
        (void)svc->close(service_ctx, &id);
        raise_errno(MP_EIO);
    }
    child->id = id;
    child->open = true;
    COUNT(opened);
    COUNT(accepted);
    mp_obj_t result = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        ZNSK_ALLOC_HOOK();
        mp_obj_t items[2] = { child_obj, format_addr(&peer) };
        result = mp_obj_new_tuple(2, items);
        nlr_pop();
    } else {
        close_socket(child, false);
        nlr_jump(nlr.ret_val);
    }
    return result;
}
static MP_DEFINE_CONST_FUN_OBJ_1(znsk_accept_obj, znsk_accept_method);

static mp_obj_t znsk_connect_method(mp_obj_t self_in, mp_obj_t addr) {
    znsk_socket_t *self = live(self_in);
    znsk_addr_t remote;
    parse_addr(addr, &remote);
    int32_t rc = sane(need_service()->connect(service_ctx, &self->id, &remote), 0);
    if (rc < 0) {
        raise_code(rc);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(znsk_connect_obj, znsk_connect_method);

static mp_obj_t znsk_send_method(size_t n_args, const mp_obj_t *args) {
    znsk_socket_t *self = live(args[0]);
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(args[1], &bufinfo, MP_BUFFER_READ);
    check_flags(n_args, args, 2);
    int32_t rc = do_send(self, bufinfo.buf, bufinfo.len, NULL);
    if (rc < 0) {
        raise_code(rc);
    }
    return MP_OBJ_NEW_SMALL_INT(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(znsk_send_obj, 2, 3, znsk_send_method);

static mp_obj_t znsk_sendto_method(mp_obj_t self_in, mp_obj_t data, mp_obj_t addr) {
    znsk_socket_t *self = live_kind(self_in, ZNSK_DGRAM);
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(data, &bufinfo, MP_BUFFER_READ);
    znsk_addr_t to;
    parse_addr(addr, &to);
    int32_t rc = do_send(self, bufinfo.buf, bufinfo.len, &to);
    if (rc < 0) {
        raise_code(rc);
    }
    return MP_OBJ_NEW_SMALL_INT(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_3(znsk_sendto_obj, znsk_sendto_method);

// recv(n) and recvfrom(n): the bytes and, for recvfrom, the sender.
static mp_obj_t recv_common(size_t n_args, const mp_obj_t *args, bool from) {
    znsk_socket_t *self = from ? live_kind(args[0], ZNSK_DGRAM) : live(args[0]);
    mp_int_t n = mp_obj_get_int(args[1]);
    if (n < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("negative size"));
    }
    check_flags(n_args, args, 2);
    uint32_t cap = n > (mp_int_t)ZNSK_IO_MAX ? ZNSK_IO_MAX : (uint32_t)n;
    mp_obj_t data;
    znsk_meta_t meta;
    memset(&meta, 0, sizeof(meta));
    if (cap == 0) {
        data = mp_obj_new_bytes(NULL, 0);
    } else {
        vstr_t vstr;
        vstr_init_len(&vstr, cap);
        int32_t rc = do_recv(self, vstr.buf, cap, &meta);
        if (rc < 0) {
            vstr_clear(&vstr);
            raise_code(rc);
        }
        vstr.len = (size_t)rc;
        data = mp_obj_new_bytes_from_vstr(&vstr);
    }
    if (!from) {
        return data;
    }
    mp_obj_t items[2] = { data, format_addr(&meta.from) };
    return mp_obj_new_tuple(2, items);
}

static mp_obj_t znsk_recv_method(size_t n_args, const mp_obj_t *args) {
    return recv_common(n_args, args, false);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(znsk_recv_obj, 2, 3, znsk_recv_method);

static mp_obj_t znsk_recvfrom_method(size_t n_args, const mp_obj_t *args) {
    return recv_common(n_args, args, true);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(znsk_recvfrom_obj, 2, 3, znsk_recvfrom_method);

static mp_obj_t name_common(mp_obj_t self_in, bool peer) {
    znsk_socket_t *self = live(self_in);
    znsk_addr_t a;
    memset(&a, 0, sizeof(a));
    int32_t rc = sane(need_service()->name(service_ctx, &self->id, peer, &a), 0);
    if (rc < 0) {
        raise_code(rc);
    }
    return format_addr(&a);
}

static mp_obj_t znsk_getsockname(mp_obj_t self_in) {
    return name_common(self_in, false);
}
static MP_DEFINE_CONST_FUN_OBJ_1(znsk_getsockname_obj, znsk_getsockname);

static mp_obj_t znsk_getpeername(mp_obj_t self_in) {
    return name_common(self_in, true);
}
static MP_DEFINE_CONST_FUN_OBJ_1(znsk_getpeername_obj, znsk_getpeername);

// Every socket is nonblocking; the calls that ask for it succeed and the
// calls that ask for a wait are refused.
static mp_obj_t znsk_setblocking(mp_obj_t self_in, mp_obj_t flag) {
    (void)live(self_in);
    if (mp_obj_is_true(flag)) {
        raise_errno(MP_EOPNOTSUPP);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(znsk_setblocking_obj, znsk_setblocking);

static mp_obj_t znsk_settimeout(mp_obj_t self_in, mp_obj_t value) {
    (void)live(self_in);
    if (value == mp_const_none) {
        raise_errno(MP_EOPNOTSUPP);
    }
    mp_int_t seconds = mp_obj_get_int(value);
    if (seconds < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("timeout"));
    }
    if (seconds != 0) {
        raise_errno(MP_EOPNOTSUPP);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(znsk_settimeout_obj, znsk_settimeout);

static mp_obj_t znsk_gettimeout(mp_obj_t self_in) {
    (void)live(self_in);
    return MP_OBJ_NEW_SMALL_INT(0);
}
static MP_DEFINE_CONST_FUN_OBJ_1(znsk_gettimeout_obj, znsk_gettimeout);

static uint32_t be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

// setsockopt(level, option, value)
static mp_obj_t znsk_setsockopt(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    znsk_socket_t *self = live(args[0]);
    mp_int_t level = mp_obj_get_int(args[1]);
    mp_int_t opt = mp_obj_get_int(args[2]);
    mp_obj_t value = args[3];
    const znsk_service_t *svc = need_service();
    uint8_t option;
    uint32_t a = 0;
    uint32_t b = 0;
    if (level == ZNSK_SOL_SOCKET && (opt == ZNSK_SO_REUSEADDR || opt == ZNSK_SO_BROADCAST)) {
        if (opt == ZNSK_SO_BROADCAST && self->kind != ZNSK_DGRAM) {
            raise_errno(MP_EOPNOTSUPP);
        }
        option = opt == ZNSK_SO_REUSEADDR ? ZNSK_OPT_REUSEADDR : ZNSK_OPT_BROADCAST;
        a = mp_obj_get_int(value) != 0 ? 1u : 0u;
    } else if (level == ZNSK_IPPROTO_IP && self->kind == ZNSK_DGRAM &&
               (opt == ZNSK_IP_ADD_MEMBERSHIP || opt == ZNSK_IP_DROP_MEMBERSHIP)) {
        mp_buffer_info_t bufinfo;
        mp_get_buffer_raise(value, &bufinfo, MP_BUFFER_READ);
        if (bufinfo.len != 8) {
            mp_raise_ValueError(MP_ERROR_TEXT("need 8 bytes"));
        }
        option = opt == ZNSK_IP_ADD_MEMBERSHIP ? ZNSK_OPT_JOIN : ZNSK_OPT_LEAVE;
        a = be32((const uint8_t *)bufinfo.buf);
        b = be32((const uint8_t *)bufinfo.buf + 4);
    } else if (level == ZNSK_IPPROTO_IP && self->kind == ZNSK_DGRAM && opt == ZNSK_IP_MULTICAST_TTL) {
        mp_int_t ttl = mp_obj_get_int(value);
        if (ttl < 0 || ttl > 255) {
            mp_raise_ValueError(MP_ERROR_TEXT("ttl"));
        }
        option = ZNSK_OPT_MCAST_TTL;
        a = (uint32_t)ttl;
    } else {
        raise_errno(MP_EOPNOTSUPP);
    }
    int32_t rc = sane(svc->option(service_ctx, &self->id, option, a, b), 0);
    if (rc < 0) {
        raise_code(rc);
    }
    if (option == ZNSK_OPT_REUSEADDR || option == ZNSK_OPT_BROADCAST) {
        uint8_t bit = option == ZNSK_OPT_REUSEADDR ? 1u : 2u;
        self->options = a != 0 ? (uint8_t)(self->options | bit) : (uint8_t)(self->options & ~bit);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(znsk_setsockopt_obj, 4, 4, znsk_setsockopt);

// getsockopt(level, option)
static mp_obj_t znsk_getsockopt(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    znsk_socket_t *self = live(args[0]);
    mp_int_t level = mp_obj_get_int(args[1]);
    mp_int_t opt = mp_obj_get_int(args[2]);
    if (level != ZNSK_SOL_SOCKET) {
        raise_errno(MP_EOPNOTSUPP);
    }
    switch (opt) {
        case ZNSK_SO_ERROR: {
            int32_t rc = sane(need_service()->take_error(service_ctx, &self->id), 0);
            return MP_OBJ_NEW_SMALL_INT(rc < 0 ? errno_of(-rc) : 0);
        }
        case ZNSK_SO_TYPE:
            return MP_OBJ_NEW_SMALL_INT(self->kind == ZNSK_STREAM ? ZNSK_SOCK_STREAM : ZNSK_SOCK_DGRAM);
        case ZNSK_SO_REUSEADDR:
            return MP_OBJ_NEW_SMALL_INT((self->options & 1u) != 0);
        case ZNSK_SO_BROADCAST:
            return MP_OBJ_NEW_SMALL_INT((self->options & 2u) != 0);
        default:
            raise_errno(MP_EOPNOTSUPP);
    }
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(znsk_getsockopt_obj, 3, 4, znsk_getsockopt);

static const mp_rom_map_elem_t znsk_locals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___del__), MP_ROM_PTR(&znsk_del_obj) },
    { MP_ROM_QSTR(MP_QSTR___enter__), MP_ROM_PTR(&mp_identity_obj) },
    { MP_ROM_QSTR(MP_QSTR___exit__), MP_ROM_PTR(&mp_stream___exit___obj) },
    { MP_ROM_QSTR(MP_QSTR_close), MP_ROM_PTR(&mp_stream_close_obj) },
    { MP_ROM_QSTR(MP_QSTR_bind), MP_ROM_PTR(&znsk_bind_obj) },
    { MP_ROM_QSTR(MP_QSTR_listen), MP_ROM_PTR(&znsk_listen_obj) },
    { MP_ROM_QSTR(MP_QSTR_accept), MP_ROM_PTR(&znsk_accept_obj) },
    { MP_ROM_QSTR(MP_QSTR_connect), MP_ROM_PTR(&znsk_connect_obj) },
    { MP_ROM_QSTR(MP_QSTR_send), MP_ROM_PTR(&znsk_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_sendto), MP_ROM_PTR(&znsk_sendto_obj) },
    { MP_ROM_QSTR(MP_QSTR_recv), MP_ROM_PTR(&znsk_recv_obj) },
    { MP_ROM_QSTR(MP_QSTR_recvfrom), MP_ROM_PTR(&znsk_recvfrom_obj) },
    // One call each: a datagram is never joined with the next.
    { MP_ROM_QSTR(MP_QSTR_readinto), MP_ROM_PTR(&mp_stream_readinto1_obj) },
    { MP_ROM_QSTR(MP_QSTR_write), MP_ROM_PTR(&mp_stream_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_getsockname), MP_ROM_PTR(&znsk_getsockname_obj) },
    { MP_ROM_QSTR(MP_QSTR_getpeername), MP_ROM_PTR(&znsk_getpeername_obj) },
    { MP_ROM_QSTR(MP_QSTR_setblocking), MP_ROM_PTR(&znsk_setblocking_obj) },
    { MP_ROM_QSTR(MP_QSTR_settimeout), MP_ROM_PTR(&znsk_settimeout_obj) },
    { MP_ROM_QSTR(MP_QSTR_gettimeout), MP_ROM_PTR(&znsk_gettimeout_obj) },
    { MP_ROM_QSTR(MP_QSTR_setsockopt), MP_ROM_PTR(&znsk_setsockopt_obj) },
    { MP_ROM_QSTR(MP_QSTR_getsockopt), MP_ROM_PTR(&znsk_getsockopt_obj) },
};
static MP_DEFINE_CONST_DICT(znsk_locals, znsk_locals_table);

// The read-only attributes. A store fails with AttributeError. Anything
// that is not an attribute goes on to the methods.
static void znsk_attr(mp_obj_t self_in, qstr attr, mp_obj_t *dest) {
    if (dest[0] != MP_OBJ_NULL) {
        return;
    }
    znsk_socket_t *self = socket_ptr(self_in);
    switch (attr) {
        case MP_QSTR_truncated:
            dest[0] = mp_obj_new_bool(self->truncated);
            return;
        case MP_QSTR_closed:
            dest[0] = mp_obj_new_bool(!self->open);
            return;
        case MP_QSTR_resource: {
            if (!self->open) {
                dest[0] = mp_const_none;
                return;
            }
            mp_obj_t items[2] = { MP_OBJ_NEW_SMALL_INT(self->id.index), mp_obj_new_int_from_uint(self->id.sequence) };
            dest[0] = mp_obj_new_tuple(2, items);
            return;
        }
        default:
            dest[1] = MP_OBJ_SENTINEL;
            return;
    }
}

static mp_obj_t znsk_make_new(const mp_obj_type_t *type, size_t n_args, size_t n_kw, const mp_obj_t *args);

static MP_DEFINE_CONST_OBJ_TYPE(
    znsk_socket_type,
    MP_QSTR_socket,
    MP_TYPE_FLAG_NONE,
    make_new, znsk_make_new,
    protocol, &znsk_stream_p,
    attr, znsk_attr,
    locals_dict, &znsk_locals
    );

static znsk_socket_t *new_socket(uint8_t kind) {
    znsk_socket_t *s = mp_obj_malloc_with_finaliser(znsk_socket_t, &znsk_socket_type);
    memset(&s->id, 0, sizeof(s->id));
    s->kind = kind;
    s->open = false;
    s->truncated = false;
    s->options = 0;
    return s;
}

static mp_obj_t znsk_make_new(const mp_obj_type_t *type, size_t n_args, size_t n_kw, const mp_obj_t *args) {
    (void)type;
    mp_arg_check_num(n_args, n_kw, 0, 3, false);
    mp_int_t af = n_args > 0 ? mp_obj_get_int(args[0]) : ZNSK_AF_INET;
    mp_int_t type_in = n_args > 1 ? mp_obj_get_int(args[1]) : ZNSK_SOCK_STREAM;
    mp_int_t proto = n_args > 2 ? mp_obj_get_int(args[2]) : 0;
    if (af != ZNSK_AF_INET) {
        raise_errno(MP_EAFNOSUPPORT);
    }
    if (type_in != ZNSK_SOCK_STREAM && type_in != ZNSK_SOCK_DGRAM) {
        raise_errno(MP_EOPNOTSUPP);
    }
    if (proto != 0 && !(proto == ZNSK_IPPROTO_TCP && type_in == ZNSK_SOCK_STREAM) &&
        !(proto == ZNSK_IPPROTO_UDP && type_in == ZNSK_SOCK_DGRAM)) {
        raise_errno(MP_EINVAL);
    }
    uint8_t slot;
    uint32_t generation;
    if (!current_instance(&slot, &generation)) {
        mp_raise_ValueError(MP_ERROR_TEXT("system code must name an owner"));
    }
    const znsk_service_t *svc = need_service();
    znsk_socket_t *self = new_socket(type_in == ZNSK_SOCK_STREAM ? ZNSK_STREAM : ZNSK_DGRAM);
    mp_obj_t obj = MP_OBJ_FROM_PTR(self);
    zn_identity_t id;
    memset(&id, 0, sizeof(id));
    int32_t rc = sane(svc->open(service_ctx, slot, generation, self->kind, &id), 0);
    if (rc < 0) {
        if (rc == -ZNSK_E_NOMEM) {
            COUNT(refused);
        }
        raise_code(rc);
    }
    if (id.slot != slot || id.generation != generation) {
        COUNT(bad_result);
        (void)svc->close(service_ctx, &id);
        raise_errno(MP_EIO);
    }
    self->id = id;
    self->open = true;
    COUNT(opened);
    return obj;
}

bool znsk_identity(mp_obj_t obj, zn_identity_t *out) {
    if (!mp_obj_is_type(obj, (const mp_obj_type_t *)&znsk_socket_type)) {
        return false;
    }
    const znsk_socket_t *self = socket_ptr(obj);
    if (!self->open) {
        return false;
    }
    *out = self->id;
    return true;
}

// ---- module --------------------------------------------------------------

static const mp_rom_map_elem_t znsk_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__znet_socket) },
    { MP_ROM_QSTR(MP_QSTR_socket), MP_ROM_PTR(&znsk_socket_type) },
    { MP_ROM_QSTR(MP_QSTR_AF_INET), MP_ROM_INT(ZNSK_AF_INET) },
    { MP_ROM_QSTR(MP_QSTR_AF_INET6), MP_ROM_INT(ZNSK_AF_INET6) },
    { MP_ROM_QSTR(MP_QSTR_SOCK_STREAM), MP_ROM_INT(ZNSK_SOCK_STREAM) },
    { MP_ROM_QSTR(MP_QSTR_SOCK_DGRAM), MP_ROM_INT(ZNSK_SOCK_DGRAM) },
    { MP_ROM_QSTR(MP_QSTR_SOCK_RAW), MP_ROM_INT(ZNSK_SOCK_RAW) },
    { MP_ROM_QSTR(MP_QSTR_SOL_SOCKET), MP_ROM_INT(ZNSK_SOL_SOCKET) },
    { MP_ROM_QSTR(MP_QSTR_SO_REUSEADDR), MP_ROM_INT(ZNSK_SO_REUSEADDR) },
    { MP_ROM_QSTR(MP_QSTR_SO_BROADCAST), MP_ROM_INT(ZNSK_SO_BROADCAST) },
    { MP_ROM_QSTR(MP_QSTR_SO_ERROR), MP_ROM_INT(ZNSK_SO_ERROR) },
    { MP_ROM_QSTR(MP_QSTR_SO_TYPE), MP_ROM_INT(ZNSK_SO_TYPE) },
    { MP_ROM_QSTR(MP_QSTR_IPPROTO_IP), MP_ROM_INT(ZNSK_IPPROTO_IP) },
    { MP_ROM_QSTR(MP_QSTR_IPPROTO_TCP), MP_ROM_INT(ZNSK_IPPROTO_TCP) },
    { MP_ROM_QSTR(MP_QSTR_IPPROTO_UDP), MP_ROM_INT(ZNSK_IPPROTO_UDP) },
    { MP_ROM_QSTR(MP_QSTR_IP_ADD_MEMBERSHIP), MP_ROM_INT(ZNSK_IP_ADD_MEMBERSHIP) },
    { MP_ROM_QSTR(MP_QSTR_IP_DROP_MEMBERSHIP), MP_ROM_INT(ZNSK_IP_DROP_MEMBERSHIP) },
    { MP_ROM_QSTR(MP_QSTR_IP_MULTICAST_TTL), MP_ROM_INT(ZNSK_IP_MULTICAST_TTL) },
    { MP_ROM_QSTR(MP_QSTR_MSG_DONTWAIT), MP_ROM_INT(ZNSK_MSG_DONTWAIT) },
};
static MP_DEFINE_CONST_DICT(znsk_globals, znsk_globals_table);

const mp_obj_module_t znsk_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&znsk_globals,
};

MP_REGISTER_MODULE(MP_QSTR__znet_socket, znsk_module);

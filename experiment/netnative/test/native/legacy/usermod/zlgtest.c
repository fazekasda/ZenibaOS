// SPDX-License-Identifier: Apache-2.0
//
// `_zlgtest`: plays the runtime and core 0 around firmware/runtime/
// zeniba_net_legacy.c on the unix port. It binds an instance to the thread as
// dispatch() does on the badge, keeps the operation callback roots, delivers
// operation completions and direct events the way the runtime's dispatch()
// does, queues supervisor events with the limit and the stale rule of the
// supervisor, and connects the facade to the Rust bridge (legacy_bridge.rs),
// which runs the real transfer.rs behind the znlg_service_t table.
//
// Single threaded, so the port lock is a counter. The counter also shows
// whether guest code or the service ran under it.

#include <string.h>

#include "py/runtime.h"

#include "zeniba_ipc_py.h"
#include "zeniba_net_legacy.h"
#include "zeniba_ops.h"

#include "zlgtest.h"

// ---- the Rust bridge --------------------------------------------------------

typedef struct {
    uint64_t detail, received, delivered;
    uint32_t phase, ended, closed;
    int32_t code;
    uint32_t status;
    int32_t length;
    uint32_t available;
} zlb_live_t;

typedef struct {
    uint32_t index, sequence, id, slot, generation, op, created;
    int32_t deadline_ms, idle_ms;
    uint32_t check_clock, port, host_len, path_len;
    uint8_t host[256];
    uint8_t path[260];
    zlb_live_t live;
} zlb_info_t;

typedef struct {
    uint32_t requests, closes, dns_cancels, dns_started, request_len;
} zlb_conn_t;

int32_t zlb_validate(const uint8_t *url, uint32_t len, int32_t buffer, int32_t deadline_ms, int32_t idle_ms,
    const uint8_t **msg);
int32_t zlb_open(uint32_t slot, uint32_t generation, const uint8_t *url, uint32_t len, int32_t buffer,
    int32_t deadline_ms, int32_t idle_ms, uint32_t check_clock, uint32_t op, zlb_info_t *out,
    const uint8_t **msg);
int32_t zlb_find(uint32_t slot, uint32_t generation, uint32_t id, zlb_info_t *out);
int32_t zlb_live(uint32_t index, uint32_t sequence, zlb_live_t *out);
int32_t zlb_read(uint32_t index, uint32_t sequence, uint8_t *buf, uint32_t len);
int32_t zlb_close(uint32_t index, uint32_t sequence);
int32_t zlb_header(uint32_t index, uint32_t sequence, const uint8_t *name, uint32_t name_len, uint8_t *out,
    uint32_t cap);
void zlb_owner_stopped(uint32_t slot, uint32_t generation);
void zlb_shutdown(void);
void zlb_poll(int32_t link, uint32_t now);
void zlb_reset(void);
void zlb_script(const uint8_t *response, uint32_t len, uint32_t pace, uint32_t dns_wait, uint32_t dns_fail,
    uint32_t connect_wait, uint32_t connect_fail, uint32_t stall_at, uint32_t notify);
void zlb_set_year(int32_t year);
void zlb_fail_open(uint32_t n);
int32_t zlb_conn(uint32_t index, zlb_conn_t *out, uint8_t *request, uint32_t cap);
uint32_t zlb_held(void);
int32_t zlb_index_of(uint32_t id);

int32_t zlb_notify(uint32_t slot, uint32_t generation, uint32_t op, uint32_t kind, uint32_t arg) {
    return znlg_notify((uint8_t)slot, generation, op, (uint16_t)kind, arg);
}

// ---- the service table ----------------------------------------------------

static void copy_info(znlg_info_t *dst, const zlb_info_t *src) {
    memset(dst, 0, sizeof(*dst));
    dst->ref.index = (uint8_t)src->index;
    dst->ref.sequence = src->sequence;
    dst->id = (uint16_t)src->id;
    dst->slot = (uint8_t)src->slot;
    dst->generation = src->generation;
    dst->op = src->op;
    dst->created = src->created;
    dst->deadline_ms = src->deadline_ms;
    dst->idle_ms = src->idle_ms;
    dst->check_clock = src->check_clock != 0;
    dst->port = (uint16_t)src->port;
    dst->host_len = (uint16_t)src->host_len;
    dst->path_len = (uint16_t)src->path_len;
    memcpy(dst->host, src->host, src->host_len);
    memcpy(dst->path, src->path, src->path_len);
    dst->live = (znlg_live_t){
        .phase = (uint8_t)src->live.phase,
        .ended = src->live.ended != 0,
        .closed = src->live.closed != 0,
        .code = (int16_t)src->live.code,
        .detail = src->live.detail,
        .status = (uint16_t)src->live.status,
        .length = src->live.length,
        .available = src->live.available,
        .received = src->live.received,
        .delivered = src->live.delivered,
    };
}

static int svc_validate(void *ctx, const znlg_open_t *a, const char **message) {
    (void)ctx;
    const uint8_t *msg = NULL;
    if (zlb_validate((const uint8_t *)a->url, a->url_len, a->buffer, a->deadline_ms, a->idle_ms, &msg) != 0) {
        *message = (const char *)msg;
        return ZNLG_E_ARGUMENT;
    }
    return ZNLG_OK;
}

static int svc_open(void *ctx, const znlg_open_t *a, znlg_open_result_t *out) {
    (void)ctx;
    zlb_info_t info;
    const uint8_t *msg = NULL;
    int32_t rc = zlb_open(a->slot, a->generation, (const uint8_t *)a->url, a->url_len, a->buffer, a->deadline_ms,
        a->idle_ms, a->check_clock, a->op, &info, &msg);
    if (rc == 0) {
        copy_info(&out->info, &info);
        return ZNLG_OK;
    }
    out->message = (const char *)msg;
    return rc == -1 ? ZNLG_E_ARGUMENT : rc == -2 ? ZNLG_E_FULL : ZNLG_E_MEMORY;
}

static int svc_find(void *ctx, uint8_t slot, uint32_t generation, uint16_t id, znlg_info_t *out) {
    (void)ctx;
    zlb_info_t info;
    if (zlb_find(slot, generation, id, &info) != 0) {
        return ZNLG_E_STALE;
    }
    copy_info(out, &info);
    return ZNLG_OK;
}

static int svc_live(void *ctx, const znlg_ref_t *ref, znlg_live_t *out) {
    (void)ctx;
    zlb_live_t live;
    if (zlb_live(ref->index, ref->sequence, &live) != 0) {
        return ZNLG_E_STALE;
    }
    zlb_info_t tmp;
    memset(&tmp, 0, sizeof(tmp));
    tmp.live = live;
    znlg_info_t info;
    copy_info(&info, &tmp);
    *out = info.live;
    return ZNLG_OK;
}

static int32_t svc_read(void *ctx, const znlg_ref_t *ref, uint8_t *buf, uint32_t len) {
    (void)ctx;
    int32_t n = zlb_read(ref->index, ref->sequence, buf, len);
    return n == -5 ? ZNLG_E_CLOSED : n == -4 ? ZNLG_E_STALE : n;
}

static int svc_close(void *ctx, const znlg_ref_t *ref) {
    (void)ctx;
    return zlb_close(ref->index, ref->sequence) == 0 ? ZNLG_OK : ZNLG_E_STALE;
}

static int32_t svc_header(void *ctx, const znlg_ref_t *ref, const uint8_t *name, uint32_t name_len, uint8_t *out,
    uint32_t cap) {
    (void)ctx;
    int32_t n = zlb_header(ref->index, ref->sequence, name, name_len, out, cap);
    return n == -4 ? ZNLG_E_STALE : n;
}

static void svc_owner_stopped(void *ctx, uint8_t slot, uint32_t generation) {
    (void)ctx;
    zlb_owner_stopped(slot, generation);
}

static void svc_shutdown(void *ctx) {
    (void)ctx;
    zlb_shutdown();
}

static const znlg_service_t svc = {
    .validate = svc_validate,
    .open = svc_open,
    .find = svc_find,
    .live = svc_live,
    .read = svc_read,
    .close = svc_close,
    .header = svc_header,
    .owner_stopped = svc_owner_stopped,
    .shutdown = svc_shutdown,
};

// ---- the runtime ------------------------------------------------------------

#define EVENT_QUEUE 8u

typedef struct {
    uint16_t kind;
    uint32_t arg;
} event_t;

static bool bound;
static uint8_t bound_slot;
static uint32_t bound_generation;
static uint32_t occupant[ZO_SLOTS]; // generation running in the slot, 0 if none
static event_t queue[ZO_SLOTS][EVENT_QUEUE];
static uint32_t queued[ZO_SLOTS];
static uint32_t queue_limit[ZO_SLOTS];
static uint32_t posts_full[ZO_SLOTS];
static uint32_t lock_depth;
static uint32_t str_fail_in;

MP_REGISTER_ROOT_POINTER(mp_obj_t zlgtest_roots[ZO_SLOTS * ZO_PER_SLOT]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zlgtest_ctx[ZO_SLOTS]);

uint32_t zo_port_lock(void) {
    lock_depth++;
    return 0;
}

void zo_port_unlock(uint32_t state) {
    (void)state;
    lock_depth--;
}

mp_obj_t zlgtest_str_new(const char *data, size_t len) {
    if (str_fail_in != 0 && --str_fail_in == 0) {
        mp_raise_type(&mp_type_MemoryError);
    }
    return mp_obj_new_str(data, len);
}

void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    if (!bound) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance on this thread"));
    }
    *slot = bound_slot;
    *generation = bound_generation;
}

mp_obj_t *zi_port_roots(uint8_t slot) {
    return &MP_STATE_VM(zlgtest_roots)[slot * ZO_PER_SLOT];
}

// The supervisor's post: stale for another generation, full at the limit.
int znlg_port_post(uint8_t slot, uint32_t generation, uint16_t kind, uint32_t arg) {
    if (slot >= ZO_SLOTS || occupant[slot] != generation || generation == 0) {
        return ZNLG_POST_STALE;
    }
    if (queued[slot] >= queue_limit[slot]) {
        posts_full[slot]++;
        return ZNLG_POST_FULL;
    }
    queue[slot][queued[slot]++] = (event_t){kind, arg};
    return ZNLG_POST_OK;
}

static uint8_t slot_arg(mp_obj_t o) {
    mp_int_t s = mp_obj_get_int(o);
    if (s < 0 || s >= ZO_SLOTS) {
        mp_raise_ValueError(MP_ERROR_TEXT("slot"));
    }
    return (uint8_t)s;
}

static uint32_t u32(mp_obj_t o) {
    return (uint32_t)mp_obj_get_int_truncated(o);
}

static void clear_roots(uint8_t slot) {
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        zi_port_roots(slot)[i] = MP_OBJ_NULL;
    }
}

static mp_obj_t zt_reset(void) {
    (void)zo_shutdown();
    zo_reset();
    znlg_reset();
    znlg_bind(&svc, NULL);
    zlb_reset();
    for (uint8_t s = 0; s < ZO_SLOTS; ++s) {
        clear_roots(s);
        MP_STATE_VM(zlgtest_ctx)[s] = MP_OBJ_NULL;
        occupant[s] = 0;
        queued[s] = 0;
        queue_limit[s] = EVENT_QUEUE;
        posts_full[s] = 0;
    }
    // znlg_reset() drops the cached transfer objects itself.
    for (size_t i = 0; i < ZNLG_TRANSFERS; ++i) {
        if (MP_STATE_VM(znlg_objs)[i] != MP_OBJ_NULL) {
            mp_raise_msg(&mp_type_AssertionError, MP_ERROR_TEXT("znlg_reset kept a transfer object"));
        }
    }
    bound = false;
    str_fail_in = 0;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_reset_obj, zt_reset);

// unbind(): the facade has no service, as before the boot installed it.
static mp_obj_t zt_unbind(void) {
    znlg_bind(NULL, NULL);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_unbind_obj, zt_unbind);

// launch(slot, generation): the instance's ctx, as the runtime's Launch.
static mp_obj_t zt_launch(mp_obj_t slot_in, mp_obj_t gen_in) {
    uint8_t slot = slot_arg(slot_in);
    occupant[slot] = u32(gen_in);
    queued[slot] = 0;
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(slot), mp_obj_new_int_from_uint(u32(gen_in))};
    MP_STATE_VM(zlgtest_ctx)[slot] = mp_obj_new_tuple(2, items);
    return MP_STATE_VM(zlgtest_ctx)[slot];
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_launch_obj, zt_launch);

static mp_obj_t zt_facade(void) {
    return znlg_facade();
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_facade_obj, zt_facade);

// call(slot, generation, fn): runs fn(ctx) with the instance bound, or with
// none bound when slot is None (system code).
static mp_obj_t zt_call(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t fn) {
    mp_obj_t ctx = mp_const_none;
    bool was_bound = bound;
    uint8_t was_slot = bound_slot;
    uint32_t was_gen = bound_generation;
    if (slot_in != mp_const_none) {
        uint8_t slot = slot_arg(slot_in);
        bound = true;
        bound_slot = slot;
        bound_generation = u32(gen_in);
        ctx = MP_STATE_VM(zlgtest_ctx)[slot];
        if (ctx == MP_OBJ_NULL) {
            ctx = mp_const_none;
        }
    } else {
        bound = false;
    }
    mp_obj_t r = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        r = mp_call_function_1(fn, ctx);
        nlr_pop();
    } else {
        bound = was_bound;
        bound_slot = was_slot;
        bound_generation = was_gen;
        nlr_jump(nlr.ret_val);
    }
    bound = was_bound;
    bound_slot = was_slot;
    bound_generation = was_gen;
    return r;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zt_call_obj, zt_call);

// dispatch(slot) -> callbacks run. Posts and delivers every ready operation
// of the slot as the runtime does.
static mp_obj_t zt_dispatch(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_int_t ran = 0;
    uint32_t generation, handle;
    while (zo_next_ready(slot, 0, &generation, &handle)) {
        uint8_t kind;
        if (zo_deliver(handle, slot, generation, 0, &kind) != ZO_OK) {
            continue;
        }
        mp_obj_t callback = zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)];
        if (callback == MP_OBJ_NULL) {
            continue;
        }
        bound = true;
        bound_slot = slot;
        bound_generation = generation;
        mp_obj_t args[2] = {MP_STATE_VM(zlgtest_ctx)[slot], mp_obj_new_int_from_uint(handle)};
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {
            mp_call_function_n_kw(callback, 2, 0, args);
            nlr_pop();
        } else {
            bound = false;
            nlr_jump(nlr.ret_val);
        }
        bound = false;
        ran++;
    }
    return MP_OBJ_NEW_SMALL_INT(ran);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_dispatch_obj, zt_dispatch);

// deliver(slot, fn) -> events run: fn(ctx, kind, arg) for each queued event
// in order, with the instance bound, as the dispatcher runs on_event.
static mp_obj_t zt_deliver(mp_obj_t slot_in, mp_obj_t fn) {
    uint8_t slot = slot_arg(slot_in);
    mp_int_t ran = 0;
    while (queued[slot] > 0) {
        event_t e = queue[slot][0];
        memmove(&queue[slot][0], &queue[slot][1], (queued[slot] - 1u) * sizeof(event_t));
        queued[slot]--;
        bound = true;
        bound_slot = slot;
        bound_generation = occupant[slot];
        mp_obj_t args[3] = {MP_STATE_VM(zlgtest_ctx)[slot], MP_OBJ_NEW_SMALL_INT(e.kind),
            mp_obj_new_int_from_uint(e.arg)};
        nlr_buf_t nlr;
        if (nlr_push(&nlr) == 0) {
            mp_call_function_n_kw(fn, 3, 0, args);
            nlr_pop();
        } else {
            bound = false;
            nlr_jump(nlr.ret_val);
        }
        bound = false;
        ran++;
    }
    return MP_OBJ_NEW_SMALL_INT(ran);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_deliver_obj, zt_deliver);

// pending(slot) -> [(kind, arg), ...] without delivering.
static mp_obj_t zt_pending(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (uint32_t i = 0; i < queued[slot]; ++i) {
        mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(queue[slot][i].kind), mp_obj_new_int_from_uint(queue[slot][i].arg)};
        mp_obj_list_append(list, mp_obj_new_tuple(2, items));
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_pending_obj, zt_pending);

// stop(slot, notify=True): a Stop's teardown. The slot's events are dropped,
// its operations cancelled and rooted callbacks cleared. With notify the
// runtime also tells the facade, as the N44 seam does; without it nothing
// does, which the facade cannot repair.
static mp_obj_t zt_stop(size_t n_args, const mp_obj_t *args) {
    uint8_t slot = slot_arg(args[0]);
    bool notify = n_args < 2 || mp_obj_is_true(args[1]);
    uint32_t generation = occupant[slot];
    occupant[slot] = 0;
    queued[slot] = 0;
    uint32_t n = zo_stop_slot(slot);
    clear_roots(slot);
    MP_STATE_VM(zlgtest_ctx)[slot] = MP_OBJ_NULL;
    if (notify) {
        znlg_owner_stopped(slot, generation);
    }
    return mp_obj_new_int_from_uint(n);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_stop_obj, 1, 2, zt_stop);

static mp_obj_t zt_shutdown(void) {
    znlg_shutdown();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_shutdown_obj, zt_shutdown);

// cancel(slot, generation, handle) -> bool, as _zeniba.cancel().
static mp_obj_t zt_cancel(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t h) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t handle = u32(h);
    if (zo_close(handle, slot, u32(gen_in)) != ZO_OK) {
        return mp_const_false;
    }
    zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zt_cancel_obj, zt_cancel);

// fill(slot, generation, n) -> handles: n more native operation entries,
// opened as _zeniba.listen() does, with a callback that does nothing.
static mp_obj_t zt_fill(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t n_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (mp_int_t i = 0; i < mp_obj_get_int(n_in); ++i) {
        uint32_t handle;
        if (zo_open(slot, u32(gen_in), ZO_KIND_NATIVE, &handle) != ZO_OK) {
            break;
        }
        zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = mp_const_none;
        mp_obj_list_append(list, mp_obj_new_int_from_uint(handle));
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zt_fill_obj, zt_fill);

static mp_obj_t zt_poll(mp_obj_t link, mp_obj_t now) {
    zlb_poll((int32_t)mp_obj_get_int(link), u32(now));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_poll_obj, zt_poll);

// script(response, pace=700, dns_wait=0, dns_fail=0, connect_wait=0,
//        connect_fail=0, stall_at=-1, notify=True)
static mp_obj_t zt_script(size_t n_args, const mp_obj_t *args) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(args[0], &b, MP_BUFFER_READ);
    uint32_t v[7] = {700, 0, 0, 0, 0, UINT32_MAX, 1};
    for (size_t i = 1; i < n_args && i < 8; ++i) {
        v[i - 1] = u32(args[i]);
    }
    zlb_script(b.buf, (uint32_t)b.len, v[0], v[1], v[2], v[3], v[4], v[5], v[6]);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zt_script_obj, 1, 8, zt_script);

static mp_obj_t zt_year(mp_obj_t y) {
    zlb_set_year((int32_t)mp_obj_get_int(y));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_year_obj, zt_year);

static mp_obj_t zt_fail_open(mp_obj_t n) {
    zlb_fail_open(u32(n));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_fail_open_obj, zt_fail_open);

static mp_obj_t zt_fail_str(mp_obj_t n) {
    str_fail_in = u32(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_fail_str_obj, zt_fail_str);

static mp_obj_t zt_limit(mp_obj_t slot_in, mp_obj_t n) {
    queue_limit[slot_arg(slot_in)] = u32(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zt_limit_obj, zt_limit);

// conn(index) -> (requests, closes, dns_cancels, dns_started, request bytes)
static mp_obj_t zt_conn(mp_obj_t index) {
    zlb_conn_t c;
    uint8_t request[512];
    if (zlb_conn(u32(index), &c, request, sizeof(request)) != 0) {
        return mp_const_none;
    }
    uint32_t n = c.request_len < sizeof(request) ? c.request_len : (uint32_t)sizeof(request);
    mp_obj_t items[5] = {mp_obj_new_int_from_uint(c.requests), mp_obj_new_int_from_uint(c.closes),
        mp_obj_new_int_from_uint(c.dns_cancels), mp_obj_new_int_from_uint(c.dns_started),
        mp_obj_new_bytes(request, n)};
    return mp_obj_new_tuple(5, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_conn_obj, zt_conn);

static mp_obj_t zt_held(void) {
    return mp_obj_new_int_from_uint(zlb_held());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_held_obj, zt_held);

static mp_obj_t zt_index_of(mp_obj_t id) {
    return MP_OBJ_NEW_SMALL_INT(zlb_index_of(u32(id)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_index_of_obj, zt_index_of);

// state(slot) -> (operations, roots, queued events, full posts, lock depth)
static mp_obj_t zt_state(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_int_t roots = 0;
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        roots += zi_port_roots(slot)[i] != MP_OBJ_NULL;
    }
    mp_obj_t items[5] = {mp_obj_new_int_from_uint(zo_count(slot)), MP_OBJ_NEW_SMALL_INT(roots),
        mp_obj_new_int_from_uint(queued[slot]), mp_obj_new_int_from_uint(posts_full[slot]),
        mp_obj_new_int_from_uint(lock_depth)};
    return mp_obj_new_tuple(5, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zt_state_obj, zt_state);

// stats() -> (opened, refused, op_refused, op_released, rolled_back,
//             notified, direct_posts, signals, stale)
static mp_obj_t zt_stats(void) {
    znlg_stats_t s = znlg_stats();
    mp_obj_t items[9] = {
        mp_obj_new_int_from_uint(s.opened), mp_obj_new_int_from_uint(s.refused),
        mp_obj_new_int_from_uint(s.op_refused), mp_obj_new_int_from_uint(s.op_released),
        mp_obj_new_int_from_uint(s.rolled_back), mp_obj_new_int_from_uint(s.notified),
        mp_obj_new_int_from_uint(s.direct_posts), mp_obj_new_int_from_uint(s.signals),
        mp_obj_new_int_from_uint(s.stale),
    };
    return mp_obj_new_tuple(9, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zt_stats_obj, zt_stats);

static const mp_rom_map_elem_t zt_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zlgtest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zt_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_unbind), MP_ROM_PTR(&zt_unbind_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch), MP_ROM_PTR(&zt_launch_obj) },
    { MP_ROM_QSTR(MP_QSTR_facade), MP_ROM_PTR(&zt_facade_obj) },
    { MP_ROM_QSTR(MP_QSTR_call), MP_ROM_PTR(&zt_call_obj) },
    { MP_ROM_QSTR(MP_QSTR_dispatch), MP_ROM_PTR(&zt_dispatch_obj) },
    { MP_ROM_QSTR(MP_QSTR_deliver), MP_ROM_PTR(&zt_deliver_obj) },
    { MP_ROM_QSTR(MP_QSTR_pending), MP_ROM_PTR(&zt_pending_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zt_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_shutdown), MP_ROM_PTR(&zt_shutdown_obj) },
    { MP_ROM_QSTR(MP_QSTR_cancel), MP_ROM_PTR(&zt_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_fill), MP_ROM_PTR(&zt_fill_obj) },
    { MP_ROM_QSTR(MP_QSTR_poll), MP_ROM_PTR(&zt_poll_obj) },
    { MP_ROM_QSTR(MP_QSTR_script), MP_ROM_PTR(&zt_script_obj) },
    { MP_ROM_QSTR(MP_QSTR_year), MP_ROM_PTR(&zt_year_obj) },
    { MP_ROM_QSTR(MP_QSTR_fail_open), MP_ROM_PTR(&zt_fail_open_obj) },
    { MP_ROM_QSTR(MP_QSTR_fail_str), MP_ROM_PTR(&zt_fail_str_obj) },
    { MP_ROM_QSTR(MP_QSTR_limit), MP_ROM_PTR(&zt_limit_obj) },
    { MP_ROM_QSTR(MP_QSTR_conn), MP_ROM_PTR(&zt_conn_obj) },
    { MP_ROM_QSTR(MP_QSTR_held), MP_ROM_PTR(&zt_held_obj) },
    { MP_ROM_QSTR(MP_QSTR_index_of), MP_ROM_PTR(&zt_index_of_obj) },
    { MP_ROM_QSTR(MP_QSTR_state), MP_ROM_PTR(&zt_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zt_stats_obj) },
};
static MP_DEFINE_CONST_DICT(zt_globals, zt_globals_table);

const mp_obj_module_t zlgtest_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zt_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zlgtest, zlgtest_module);

// SPDX-License-Identifier: Apache-2.0
//
// `_zhtest`: plays the runtime and the transport around firmware/runtime/
// znet_http_server.c on the unix port. It binds an instance to the calling
// thread, keeps the operation callback roots, delivers watch callbacks the
// way the runtime does, publishes link snapshots, and models the TCP
// transport of znet_http_server.h with scripted peers:
//
//  - listen_open/listen_close keep bounded listeners by port (ML_MAX).
//  - connect(port) queues a scripted peer; accept() hands it to the binding.
//  - the script pushes request bytes, sends EOF, limits transport writes so
//    they arrive short, reads the server's output, or closes the peer and
//    calls znht_conn_closed() as a TCP close callback would.
//
// Single threaded. All model data is synthetic.

#include <string.h>

#include "py/runtime.h"

#include "modznet.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"
#include "znet_http_server.h"

#define MP_MAX 12u
#define MP_RX 8192u
#define MP_TX 32768u
#define ML_MAX 128u

typedef struct {
    bool used;
    uint32_t token;      // transport connection token
    uint8_t state;       // 1 queued, 2 open, 3 closed by server, 4 closed by peer
    uint32_t listener;   // listener token while queued
    uint8_t rx[MP_RX];
    uint32_t rx_len;
    uint8_t tx[MP_TX];
    uint32_t tx_len;
    bool eof;
    uint32_t send_cap;   // 0 unlimited, else bytes per transport send
    bool paused;         // slow reader: transport send accepts nothing
} model_peer_t;

typedef struct {
    bool used;
    uint32_t token;      // index + 1
    uint32_t slot;
    uint32_t generation;
    uint16_t port;
} model_listener_t;

static model_peer_t mpeers[MP_MAX];
static model_listener_t mlisteners[ML_MAX];
static uint32_t next_token = 1;
static uint32_t next_listener = 1;
static uint32_t tstat[6];

static uint32_t clock_ms;
static bool bound;
static uint8_t bound_slot;
static uint32_t bound_generation;
static bool installed;

MP_REGISTER_ROOT_POINTER(mp_obj_t zhtest_roots[ZO_SLOTS * ZO_PER_SLOT]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zhtest_ctx[ZO_SLOTS]);

static uint32_t lock_depth; // nonzero while a port lock is held
static uint32_t lock_acquires;
static uint32_t lock_releases;
// Lock depth observed at each ZNHT_TEST mutation point (op 1..8), and how many
// of those observations had no port lock held.
static uint32_t mut_seen[8];
static uint32_t mut_bad[8];
// The dual-flag modznet.c compile in run.sh needs the HTTP client entry's request
// qstr in this variant's generated table.
static const qstr zhtest_http_client_qstr __attribute__((unused)) = MP_QSTR_request;
static uint32_t hook_depth; // lock depth observed at the armed transport hook
static bool hook_ran;

void znht_test_note_mutation(uint8_t op) {
    if (op >= 1 && op <= 8) {
        mut_seen[op - 1]++;
        if (lock_depth == 0) {
            mut_bad[op - 1]++;
        }
    }
}

uint32_t zo_port_lock(void) {
    lock_depth++;
    return 0;
}
void zo_port_unlock(uint32_t state) {
    (void)state;
    lock_depth--;
}
uint32_t zno_port_lock(void) {
    lock_depth++;
    lock_acquires++;
    return 0;
}
void zno_port_unlock(uint32_t state) {
    (void)state;
    lock_depth--;
    lock_releases++;
}

void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    if (!bound) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance"));
    }
    *slot = bound_slot;
    *generation = bound_generation;
}

mp_obj_t *zi_port_roots(uint8_t slot) {
    return &MP_STATE_VM(zhtest_roots)[slot * ZO_PER_SLOT];
}

static uint8_t hook_op;      // 0 none, 1 recv, 2 send, 3 close, 4 accept, 5 listen_open
static uint8_t hook_slot;
static uint32_t hook_generation;
static mp_obj_t hook_fn;
static mp_obj_t alloc_hook_fn;
static bool alloc_hook_ran;
static uint32_t alloc_hook_depth;

// Called by znet_ws.c after popping an event and unlocking, before building
// its Python record. Lets a case re-enter the binding in that gap.
void znht_test_alloc_hook(void) {
    if (alloc_hook_fn == MP_OBJ_NULL) {
        return;
    }
    mp_obj_t fn = alloc_hook_fn;
    alloc_hook_fn = MP_OBJ_NULL;
    alloc_hook_ran = true;
    alloc_hook_depth = lock_depth;
    if (!mp_obj_is_callable(fn)) {
        return;
    }
    mp_obj_t ctx = bound ? MP_STATE_VM(zhtest_ctx)[bound_slot] : MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_call_function_1(fn, ctx);
        nlr_pop();
    } else {
        nlr_jump(nlr.ret_val);
    }
}

// Runs an armed guest hook from inside a transport callback, with the worker
// slot bound, to interleave a guest call with core 0. Never called with a
// port lock held by the binding; captures the depth so the test can assert 0.
static void maybe_hook(uint8_t op) {
    if (hook_op != op) {
        return;
    }
    hook_op = 0;
    hook_ran = true;
    hook_depth = lock_depth;
    if (hook_fn == MP_OBJ_NULL || !mp_obj_is_callable(hook_fn)) {
        return;
    }
    bool saved_bound = bound;
    uint8_t saved_slot = bound_slot;
    uint32_t saved_gen = bound_generation;
    bound = true;
    bound_slot = hook_slot;
    bound_generation = hook_generation;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_call_function_1(hook_fn, MP_STATE_VM(zhtest_ctx)[hook_slot]);
        nlr_pop();
        bound = saved_bound;
        bound_slot = saved_slot;
        bound_generation = saved_gen;
    } else {
        bound = false;
        nlr_jump(nlr.ret_val);
    }
}

static uint32_t u32(mp_obj_t o) {
    return (uint32_t)mp_obj_get_int_truncated(o);
}

static uint8_t slot_arg(mp_obj_t o) {
    mp_int_t s = mp_obj_get_int(o);
    if (s < 0 || s >= ZO_SLOTS) {
        mp_raise_ValueError(MP_ERROR_TEXT("slot"));
    }
    return (uint8_t)s;
}

static void clear_roots(uint8_t slot) {
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        zi_port_roots(slot)[i] = MP_OBJ_NULL;
    }
}

// ---- model ---------------------------------------------------------------

static model_peer_t *peer_token(uint32_t token) {
    for (uint8_t i = 0; i < MP_MAX; ++i) {
        if (mpeers[i].used && mpeers[i].token == token) {
            return &mpeers[i];
        }
    }
    return NULL;
}

static void model_reset(void) {
    memset(mpeers, 0, sizeof(mpeers));
    memset(mlisteners, 0, sizeof(mlisteners));
    memset(tstat, 0, sizeof(tstat));
    next_token = 1;
    next_listener = 1;
}

static int32_t t_listen_open(void *ctx, uint8_t slot, uint32_t generation, uint16_t port, uint32_t *listener) {
    (void)ctx;
    tstat[0]++;
    maybe_hook(5);
    for (uint8_t i = 0; i < ML_MAX; ++i) {
        if (mlisteners[i].used && mlisteners[i].port == port) {
            return ZNHT_T_BUSY;
        }
    }
    for (uint8_t i = 0; i < ML_MAX; ++i) {
        if (!mlisteners[i].used) {
            mlisteners[i].used = true;
            mlisteners[i].token = next_listener++;
            if (next_listener == 0) {
                next_listener = 1;
            }
            mlisteners[i].slot = slot;
            mlisteners[i].generation = generation;
            mlisteners[i].port = port;
            *listener = mlisteners[i].token;
            return 0;
        }
    }
    return ZNHT_T_NOMEM;
}

static void t_listen_close(void *ctx, uint32_t listener) {
    (void)ctx;
    tstat[1]++;
    for (uint8_t i = 0; i < ML_MAX; ++i) {
        if (mlisteners[i].used && mlisteners[i].token == listener) {
            mlisteners[i].used = false;
            for (uint8_t p = 0; p < MP_MAX; ++p) {
                if (mpeers[p].used && mpeers[p].state == 1 && mpeers[p].listener == listener) {
                    mpeers[p].state = 3;
                    mpeers[p].rx_len = 0;
                }
            }
            return;
        }
    }
}

static int32_t t_accept(void *ctx, uint32_t listener, uint32_t *conn) {
    (void)ctx;
    maybe_hook(4);
    for (uint8_t p = 0; p < MP_MAX; ++p) {
        if (mpeers[p].used && mpeers[p].state == 1 && mpeers[p].listener == listener) {
            mpeers[p].state = 2;
            *conn = mpeers[p].token;
            tstat[2]++;
            return 0;
        }
    }
    return 1;
}

static int32_t t_recv(void *ctx, uint32_t conn, void *buf, uint32_t cap) {
    (void)ctx;
    tstat[3]++;
    maybe_hook(1);
    model_peer_t *p = peer_token(conn);
    if (p == NULL || p->state != 2) {
        return ZNHT_T_IO;
    }
    if (p->rx_len > 0) {
        uint32_t n = p->rx_len < cap ? p->rx_len : cap;
        memcpy(buf, p->rx, n);
        if (n < p->rx_len) {
            memmove(p->rx, p->rx + n, p->rx_len - n);
        }
        p->rx_len -= n;
        return (int32_t)n;
    }
    if (p->eof) {
        return 0;
    }
    return ZNHT_T_WOULD_BLOCK;
}

static int32_t t_send(void *ctx, uint32_t conn, const void *buf, uint32_t len) {
    (void)ctx;
    tstat[4]++;
    maybe_hook(2);
    model_peer_t *p = peer_token(conn);
    if (p == NULL || p->state != 2) {
        return ZNHT_T_IO;
    }
    if (p->paused) {
        return ZNHT_T_WOULD_BLOCK;
    }
    uint32_t n = len;
    if (p->send_cap > 0 && n > p->send_cap) {
        n = p->send_cap;
    }
    if (p->tx_len + n > MP_TX) {
        n = MP_TX - p->tx_len;
    }
    if (n == 0) {
        return ZNHT_T_WOULD_BLOCK;
    }
    memcpy(p->tx + p->tx_len, buf, n);
    p->tx_len += n;
    return (int32_t)n;
}

static void t_close(void *ctx, uint32_t conn) {
    (void)ctx;
    tstat[5]++;
    maybe_hook(3);
    model_peer_t *p = peer_token(conn);
    if (p != NULL && p->state == 2) {
        p->state = 3;
        p->rx_len = 0;
    }
    // The real transport may synchronously call znht_conn_closed() from its
    // close callback; the binding must treat it as idempotent.
    znht_conn_closed(conn);
}

static const znht_transport_t transport = {
    t_listen_open, t_listen_close, t_accept, t_recv, t_send, t_close,
};

// ---- model API -----------------------------------------------------------

static mp_obj_t zh_reset(size_t n_args, const mp_obj_t *args) {
    if (!installed) {
        zno_install();
        installed = true;
    }
    (void)zo_shutdown();
    zo_reset();
    zno_reset();
    znb_reset();
    for (uint8_t s = 0; s < ZO_SLOTS; ++s) {
        clear_roots(s);
        MP_STATE_VM(zhtest_ctx)[s] = MP_OBJ_NULL;
    }
    bound = false;
    hook_op = 0;
    hook_fn = MP_OBJ_NULL;
    hook_ran = false;
    hook_depth = 0xffffffffu;
    alloc_hook_fn = MP_OBJ_NULL;
    alloc_hook_ran = false;
    alloc_hook_depth = 0xffffffffu;
    znht_reset();
    // znht_reset queues transport closes for core 0; run one step while the
    // model still exists so a fresh model never inherits stale tokens.
    znht_step(clock_ms);
    model_reset();
    clock_ms = 1000;
    znht_bind((n_args == 0 || mp_obj_is_true(args[0])) ? &transport : NULL, NULL);
    lock_acquires = 0;
    lock_releases = 0;
    memset(mut_seen, 0, sizeof(mut_seen));
    memset(mut_bad, 0, sizeof(mut_bad));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zh_reset_obj, 0, 1, zh_reset);

static mp_obj_t zh_restart(void) {
    znht_reset();
    znht_step(clock_ms);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zh_restart_obj, zh_restart);

static mp_obj_t zh_launch(mp_obj_t slot_in, mp_obj_t gen_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(slot), mp_obj_new_int_from_uint(u32(gen_in))};
    MP_STATE_VM(zhtest_ctx)[slot] = mp_obj_new_tuple(2, items);
    return MP_STATE_VM(zhtest_ctx)[slot];
}
static MP_DEFINE_CONST_FUN_OBJ_2(zh_launch_obj, zh_launch);

static mp_obj_t zh_call(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t fn) {
    uint8_t slot = slot_arg(slot_in);
    bound = true;
    bound_slot = slot;
    bound_generation = u32(gen_in);
    mp_obj_t r = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        r = mp_call_function_1(fn, MP_STATE_VM(zhtest_ctx)[slot]);
        nlr_pop();
    } else {
        bound = false;
        nlr_jump(nlr.ret_val);
    }
    bound = false;
    return r;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zh_call_obj, zh_call);

static mp_obj_t zh_dispatch(mp_obj_t slot_in) {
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
        mp_obj_t args[2] = {MP_STATE_VM(zhtest_ctx)[slot], mp_obj_new_int_from_uint(handle)};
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
static MP_DEFINE_CONST_FUN_OBJ_1(zh_dispatch_obj, zh_dispatch);

static mp_obj_t zh_stop(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t n = zo_stop_slot(slot);
    clear_roots(slot);
    MP_STATE_VM(zhtest_ctx)[slot] = MP_OBJ_NULL;
    return mp_obj_new_int_from_uint(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_stop_obj, zh_stop);

static mp_obj_t zh_owner_stopped(mp_obj_t slot_in, mp_obj_t gen_in) {
    znht_owner_stopped(slot_arg(slot_in), u32(gen_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zh_owner_stopped_obj, zh_owner_stopped);

// publish(mode, phase, cause, interface_epoch, sequence, error)
static mp_obj_t zh_publish(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    zn_link_snapshot_t s;
    memset(&s, 0, sizeof(s));
    s.mode = (zn_link_mode_t)mp_obj_get_int(args[0]);
    s.phase = (zn_link_phase_t)mp_obj_get_int(args[1]);
    s.cause = (zn_link_cause_t)mp_obj_get_int(args[2]);
    s.interface_epoch = u32(args[3]);
    s.sequence = u32(args[4]);
    znb_publish(&s, (zn_status_t)mp_obj_get_int(args[5]));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zh_publish_obj, 6, 6, zh_publish);

static mp_obj_t zh_clock(mp_obj_t ms) {
    clock_ms += u32(ms);
    return mp_obj_new_int_from_uint(clock_ms);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_clock_obj, zh_clock);

// step() calls znht_step() at the current clock; step(ms) advances first.
static mp_obj_t zh_step(size_t n_args, const mp_obj_t *args) {
    if (n_args > 0) {
        clock_ms += u32(args[0]);
    }
    znht_step(clock_ms);
    return mp_obj_new_int_from_uint(clock_ms);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zh_step_obj, 0, 1, zh_step);

static mp_obj_t zh_connect(mp_obj_t port_in) {
    mp_int_t port = mp_obj_get_int(port_in);
    uint32_t listener = 0;
    for (uint8_t i = 0; i < ML_MAX; ++i) {
        if (mlisteners[i].used && mlisteners[i].port == port) {
            listener = mlisteners[i].token;
            break;
        }
    }
    if (listener == 0) {
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    for (uint8_t i = 0; i < MP_MAX; ++i) {
        if (!mpeers[i].used) {
            model_peer_t *p = &mpeers[i];
            memset(p, 0, sizeof(*p));
            p->used = true;
            p->token = next_token++;
            if (next_token == 0) {
                next_token = 1;
            }
            p->state = 1;
            p->listener = listener;
            return mp_obj_new_int_from_uint(p->token);
        }
    }
    mp_raise_OSError(12); // ENOMEM
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_connect_obj, zh_connect);

static mp_obj_t zh_send(mp_obj_t peer_in, mp_obj_t data) {
    model_peer_t *p = peer_token(u32(peer_in));
    if (p == NULL || p->state == 4) {
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    mp_buffer_info_t buf;
    mp_get_buffer_raise(data, &buf, MP_BUFFER_READ);
    if (buf.len > MP_RX - p->rx_len) {
        mp_raise_ValueError(MP_ERROR_TEXT("script rx full"));
    }
    if (buf.len > 0) {
        memcpy(p->rx + p->rx_len, buf.buf, buf.len);
        p->rx_len += (uint32_t)buf.len;
    }
    return MP_OBJ_NEW_SMALL_INT(buf.len);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zh_send_obj, zh_send);

static mp_obj_t zh_eof(mp_obj_t peer_in) {
    model_peer_t *p = peer_token(u32(peer_in));
    if (p != NULL) {
        p->eof = true;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_eof_obj, zh_eof);

// close_peer(peer): the peer resets/closes and the TCP close callback fires.
static mp_obj_t zh_close_peer(mp_obj_t peer_in) {
    uint32_t token = u32(peer_in);
    model_peer_t *p = peer_token(token);
    if (p != NULL) {
        p->state = 4;
        p->rx_len = 0;
        znht_conn_closed(token);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_close_peer_obj, zh_close_peer);

static mp_obj_t zh_output(mp_obj_t peer_in) {
    model_peer_t *p = peer_token(u32(peer_in));
    if (p == NULL) {
        return mp_obj_new_bytes((const byte *)"", 0);
    }
    mp_obj_t result = mp_obj_new_bytes(p->tx, p->tx_len);
    p->tx_len = 0;
    return result;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_output_obj, zh_output);

static mp_obj_t zh_limit(mp_obj_t peer_in, mp_obj_t cap_in) {
    model_peer_t *p = peer_token(u32(peer_in));
    if (p != NULL) {
        mp_int_t cap = mp_obj_get_int(cap_in);
        if (cap < 0) {
            mp_raise_ValueError(MP_ERROR_TEXT("cap"));
        }
        p->send_cap = (uint32_t)cap;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zh_limit_obj, zh_limit);

static mp_obj_t zh_pause(mp_obj_t peer_in, mp_obj_t on_in) {
    model_peer_t *p = peer_token(u32(peer_in));
    if (p != NULL) {
        p->paused = mp_obj_is_true(on_in);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zh_pause_obj, zh_pause);

static mp_obj_t zh_state(mp_obj_t peer_in) {
    model_peer_t *p = peer_token(u32(peer_in));
    return MP_OBJ_NEW_SMALL_INT(p == NULL ? 0 : p->state);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_state_obj, zh_state);

static mp_obj_t zh_tstats(void) {
    mp_obj_t items[6];
    for (size_t i = 0; i < 6; ++i) {
        items[i] = mp_obj_new_int_from_uint(tstat[i]);
    }
    return mp_obj_new_tuple(6, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zh_tstats_obj, zh_tstats);

static mp_obj_t zh_hstats(void) {
    znht_stats_t s = znht_stats();
    mp_obj_t items[11] = {
        mp_obj_new_int_from_uint(s.servers_open), mp_obj_new_int_from_uint(s.servers_closed),
        mp_obj_new_int_from_uint(s.peers_open), mp_obj_new_int_from_uint(s.accepted),
        mp_obj_new_int_from_uint(s.refused), mp_obj_new_int_from_uint(s.requests),
        mp_obj_new_int_from_uint(s.rejected), mp_obj_new_int_from_uint(s.peers_closed),
        mp_obj_new_int_from_uint(s.transport_closes), mp_obj_new_int_from_uint(s.events_dropped),
        mp_obj_new_int_from_uint(s.bad_result),
    };
    return mp_obj_new_tuple(11, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zh_hstats_obj, zh_hstats);

static mp_obj_t zh_shutdown(void) {
    znht_shutdown();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zh_shutdown_obj, zh_shutdown);

// hook(op, slot, generation, fn): op 1 recv, 2 send, 3 close, 4 accept.
static mp_obj_t zh_hook(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    mp_int_t op = mp_obj_get_int(args[0]);
    if (op < 1 || op > 5) {
        mp_raise_ValueError(MP_ERROR_TEXT("op 1..5"));
    }
    hook_op = (uint8_t)op;
    hook_slot = slot_arg(args[1]);
    hook_generation = u32(args[2]);
    hook_fn = args[3];
    hook_ran = false;
    hook_depth = 0xffffffffu;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zh_hook_obj, 4, 4, zh_hook);

static mp_obj_t zh_hook_state(void) {
    mp_obj_t items[2] = { mp_obj_new_bool(hook_ran), mp_obj_new_int_from_uint(hook_depth) };
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zh_hook_state_obj, zh_hook_state);

static mp_obj_t zh_lock_depth(void) {
    return mp_obj_new_int_from_uint(lock_depth);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zh_lock_depth_obj, zh_lock_depth);

// (acquires, releases, mutation-seen tuple[8], mutation-unlocked tuple[8])
static mp_obj_t zh_lock_stats(void) {
    mp_obj_t seen[8];
    mp_obj_t bad[8];
    for (size_t i = 0; i < 8; ++i) {
        seen[i] = mp_obj_new_int_from_uint(mut_seen[i]);
        bad[i] = mp_obj_new_int_from_uint(mut_bad[i]);
    }
    mp_obj_t items[4] = {
        mp_obj_new_int_from_uint(lock_acquires),
        mp_obj_new_int_from_uint(lock_releases),
        mp_obj_new_tuple(8, seen),
        mp_obj_new_tuple(8, bad),
    };
    return mp_obj_new_tuple(4, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zh_lock_stats_obj, zh_lock_stats);

static mp_obj_t zh_pending(void) {
    return mp_obj_new_bool(znht_step_pending());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zh_pending_obj, zh_pending);

static mp_obj_t zh_alloc_hook(mp_obj_t fn_in) {
    alloc_hook_fn = fn_in;
    alloc_hook_ran = false;
    alloc_hook_depth = 0xffffffffu;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_alloc_hook_obj, zh_alloc_hook);

static mp_obj_t zh_alloc_hook_state(void) {
    mp_obj_t items[2] = {
        mp_obj_new_bool(alloc_hook_ran),
        mp_obj_new_int_from_uint(alloc_hook_depth),
    };
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zh_alloc_hook_state_obj, zh_alloc_hook_state);

#ifdef ZNHT_TEST
extern uint32_t znht_test_fill_events(uint8_t slot, uint32_t generation, uint32_t count);
extern void znws_test_fail_append_after(uint32_t count);
static mp_obj_t zh_fill_events(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t count_in) {
    uint32_t pushed = znht_test_fill_events(slot_arg(slot_in), u32(gen_in), u32(count_in));
    return mp_obj_new_int_from_uint(pushed);
}
static MP_DEFINE_CONST_FUN_OBJ_3(zh_fill_events_obj, zh_fill_events);

extern void znht_test_fill_on_raise(uint32_t count);
static mp_obj_t zh_append_fail(mp_obj_t count_in) {
    znht_test_fail_append_after(u32(count_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_append_fail_obj, zh_append_fail);

static mp_obj_t zh_fill_on_raise(mp_obj_t count_in) {
    znht_test_fill_on_raise(u32(count_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_fill_on_raise_obj, zh_fill_on_raise);

static mp_obj_t zh_ws_append_fail(mp_obj_t count_in) {
    znws_test_fail_append_after(u32(count_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_ws_append_fail_obj, zh_ws_append_fail);
#endif

static const mp_rom_map_elem_t zh_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zhtest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zh_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_restart), MP_ROM_PTR(&zh_restart_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch), MP_ROM_PTR(&zh_launch_obj) },
    { MP_ROM_QSTR(MP_QSTR_call), MP_ROM_PTR(&zh_call_obj) },
    { MP_ROM_QSTR(MP_QSTR_dispatch), MP_ROM_PTR(&zh_dispatch_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zh_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_shutdown), MP_ROM_PTR(&zh_shutdown_obj) },
    { MP_ROM_QSTR(MP_QSTR_hook), MP_ROM_PTR(&zh_hook_obj) },
    { MP_ROM_QSTR(MP_QSTR_hook_state), MP_ROM_PTR(&zh_hook_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_lock_depth), MP_ROM_PTR(&zh_lock_depth_obj) },
    { MP_ROM_QSTR(MP_QSTR_lock_stats), MP_ROM_PTR(&zh_lock_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_pending), MP_ROM_PTR(&zh_pending_obj) },
    { MP_ROM_QSTR(MP_QSTR_alloc_hook), MP_ROM_PTR(&zh_alloc_hook_obj) },
    { MP_ROM_QSTR(MP_QSTR_alloc_hook_state), MP_ROM_PTR(&zh_alloc_hook_state_obj) },
#ifdef ZNHT_TEST
    { MP_ROM_QSTR(MP_QSTR_fill_events), MP_ROM_PTR(&zh_fill_events_obj) },
    { MP_ROM_QSTR(MP_QSTR_http_append_fail), MP_ROM_PTR(&zh_append_fail_obj) },
    { MP_ROM_QSTR(MP_QSTR_fill_on_raise), MP_ROM_PTR(&zh_fill_on_raise_obj) },
    { MP_ROM_QSTR(MP_QSTR_append_fail), MP_ROM_PTR(&zh_ws_append_fail_obj) },
#endif
    { MP_ROM_QSTR(MP_QSTR_owner_stopped), MP_ROM_PTR(&zh_owner_stopped_obj) },
    { MP_ROM_QSTR(MP_QSTR_publish), MP_ROM_PTR(&zh_publish_obj) },
    { MP_ROM_QSTR(MP_QSTR_clock), MP_ROM_PTR(&zh_clock_obj) },
    { MP_ROM_QSTR(MP_QSTR_step), MP_ROM_PTR(&zh_step_obj) },
    { MP_ROM_QSTR(MP_QSTR_connect), MP_ROM_PTR(&zh_connect_obj) },
    { MP_ROM_QSTR(MP_QSTR_send), MP_ROM_PTR(&zh_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_eof), MP_ROM_PTR(&zh_eof_obj) },
    { MP_ROM_QSTR(MP_QSTR_close_peer), MP_ROM_PTR(&zh_close_peer_obj) },
    { MP_ROM_QSTR(MP_QSTR_output), MP_ROM_PTR(&zh_output_obj) },
    { MP_ROM_QSTR(MP_QSTR_limit), MP_ROM_PTR(&zh_limit_obj) },
    { MP_ROM_QSTR(MP_QSTR_pause), MP_ROM_PTR(&zh_pause_obj) },
    { MP_ROM_QSTR(MP_QSTR_state), MP_ROM_PTR(&zh_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_tstats), MP_ROM_PTR(&zh_tstats_obj) },
    { MP_ROM_QSTR(MP_QSTR_hstats), MP_ROM_PTR(&zh_hstats_obj) },
};
static MP_DEFINE_CONST_DICT(zh_globals, zh_globals_table);

const mp_obj_module_t zhtest_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zh_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zhtest, zhtest_module);

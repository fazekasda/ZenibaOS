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
#include "znet_portal.h"

#define MP_MAX 12u
#define MP_RX 8192u
#define MP_TX 32768u
#define ML_MAX 64u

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
// Simulated core of the current execution and of the top-level script (which
// runs finalisers when GC collects there). Service callbacks record any run
// outside core 0 so the test can flag a core contract violation.
static uint32_t cur_core;
static uint32_t ambient_core;
static uint32_t svc_offcore;
static void svc_note_core(void) {
    if (cur_core != 0) {
        svc_offcore++;
    }
}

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

bool zi_port_core0(void) {
    return cur_core == 0;
}

static uint8_t hook_op;      // 0 none, 1 recv, 2 send, 3 close, 4 accept
static uint8_t hook_slot;
static uint32_t hook_generation;
static mp_obj_t hook_fn;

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

static bool portal_stop_armed;
static uint8_t portal_stop_slot;
static uint32_t portal_stop_gen;

// Runs inside Server.portal() between validation and publication, with the
// port lock held. Stops the armed owner from C without allocating, which
// closes its servers and exercises the publication race deterministically.
static void zhtest_portal_publication_hook(void *ctx) {
    (void)ctx;
    if (!portal_stop_armed) {
        return;
    }
    portal_stop_armed = false;
    znht_owner_stopped(portal_stop_slot, portal_stop_gen);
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
    tstat[2]++;
    maybe_hook(4);
    for (uint8_t p = 0; p < MP_MAX; ++p) {
        if (mpeers[p].used && mpeers[p].state == 1 && mpeers[p].listener == listener) {
            mpeers[p].state = 2;
            *conn = mpeers[p].token;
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

// ---- N78 portal service model -------------------------------------------

typedef struct {
    bool ap_active;
    uint32_t ap_address;
    uint8_t ap_slot;
    uint32_t ap_gen;
    uint32_t epoch, vm_epoch, pgen;
    uint16_t index;
    uint8_t pslot;
    bool port_fail, dhcp_fail, dns_close_fail, dhcp_off_fail;
    int32_t dns_fail_code;
    uint32_t epoch_after_port;
    bool port_held;
    uint16_t held_port;
    bool dns_enabled;
    uint32_t dns_seq;
    uint32_t dns_epoch;
    uint32_t dns_address;
    bool dns_ap_active;
    uint32_t last_dns_seq;
    bool dhcp_dns;
    uint32_t dhcp_address;
    bool lease_bound;
    uint32_t ap_queries, port_acquires, port_releases, dns_opens, dns_closes, dhcp_calls;
    uint16_t acquired_ports[32];
    uint32_t acquired_n;
    uint16_t released_ports[32];
    uint32_t released_n;
} svc_model_t;

static svc_model_t svc;

static void svc_model_reset(void) {
    memset(&svc, 0, sizeof(svc));
    svc_offcore = 0;
    svc.ap_address = 0x0104a8c0u; // 192.168.4.1 in network byte order in memory
    svc.epoch = 7;
    svc.vm_epoch = 1;
    svc.pgen = 3;
    svc.index = 5;
    svc.pslot = 1;
}

static void port_log_add(uint16_t *log, uint32_t *n, uint16_t port) {
    if (*n < 32) {
        log[(*n)++] = port;
    }
}

static int s_ap_query(void *ctx, uint8_t slot, uint32_t generation, znp_ap_t *out) {
    (void)ctx;
    svc_note_core();
    svc.ap_queries++;
    memset(out, 0, sizeof(*out));
    if (svc.ap_active && slot == svc.ap_slot && generation == svc.ap_gen) {
        out->active = true;
        out->address = svc.ap_address;
        out->interface_epoch = svc.epoch;
        out->vm_epoch = svc.vm_epoch;
        out->generation = svc.pgen;
        out->index = svc.index;
        out->slot = svc.pslot;
    }
    return 0;
}

static int s_port_acquire(void *ctx, uint16_t port) {
    (void)ctx;
    svc_note_core();
    svc.port_acquires++;
    port_log_add(svc.acquired_ports, &svc.acquired_n, port);
    if (svc.port_fail) {
        return -1;
    }
    if (svc.port_held) {
        return -1;
    }
    svc.port_held = true;
    svc.held_port = port;
    if (svc.epoch_after_port != 0) {
        svc.epoch = svc.epoch_after_port;
        svc.epoch_after_port = 0;
    }
    return 0;
}

static void s_port_release(void *ctx, uint16_t port) {
    (void)ctx;
    svc_note_core();
    svc.port_releases++;
    port_log_add(svc.released_ports, &svc.released_n, port);
    if (svc.port_held && svc.held_port == port) {
        svc.port_held = false;
        svc.held_port = 0;
    }
}

static int s_dns_open(void *ctx, const zn_identity_t *id, uint32_t interface_epoch, uint32_t address,
                      bool ap_active) {
    (void)ctx;
    svc_note_core();
    svc.dns_opens++;
    if (svc.dns_fail_code != 0) {
        return svc.dns_fail_code;
    }
    if (!svc.ap_active || !ap_active) {
        return ZN_STATUS_WOULD_BLOCK;
    }
    if (id == NULL || id->reserved != 0 || id->interface_epoch != interface_epoch) {
        return ZN_STATUS_STALE;
    }
    if (svc.dns_enabled) {
        return ZN_STATUS_BUSY;
    }
    if (id->sequence == 0 || id->sequence == svc.last_dns_seq) {
        return ZN_STATUS_BUSY;
    }
    svc.dns_enabled = true;
    svc.dns_seq = id->sequence;
    svc.last_dns_seq = id->sequence;
    svc.dns_ap_active = ap_active;
    svc.dns_epoch = interface_epoch;
    svc.dns_address = address;
    return ZN_STATUS_OK;
}

static int s_dns_close(void *ctx) {
    (void)ctx;
    svc_note_core();
    svc.dns_closes++;
    svc.dns_enabled = false;
    return svc.dns_close_fail ? ZN_STATUS_IO : ZN_STATUS_OK;
}

static int s_dhcp_dns(void *ctx, bool on, uint32_t address) {
    (void)ctx;
    svc_note_core();
    svc.dhcp_calls++;
    if (on && svc.dhcp_fail) {
        return -1;
    }
    if (!on && svc.dhcp_off_fail) {
        return -1;
    }
    svc.dhcp_dns = on;
    if (on) {
        svc.dhcp_address = address;
    }
    return 0;
}

static const znp_service_t portal_service = {
    s_ap_query, s_port_acquire, s_port_release, s_dns_open, s_dns_close, s_dhcp_dns,
};

static mp_obj_t zhp_ap(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    svc.ap_active = mp_obj_is_true(args[0]);
    svc.ap_slot = slot_arg(args[1]);
    svc.ap_gen = u32(args[2]);
    if (svc.ap_active) {
        svc.epoch = svc.epoch == 0 ? 7 : svc.epoch;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zhp_ap_obj, 3, 3, zhp_ap);

static mp_obj_t zhp_epoch(mp_obj_t epoch_in) {
    svc.epoch = u32(epoch_in);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zhp_epoch_obj, zhp_epoch);

// fault(kind, on): 1 port conflict, 2 DNS open, 3 DHCP on, 4 DNS close, 5 DHCP off.
static mp_obj_t zhp_fault(mp_obj_t kind_in, mp_obj_t on_in) {
    mp_int_t kind = mp_obj_get_int(kind_in);
    bool on = mp_obj_is_true(on_in);
    switch (kind) {
        case 1: svc.port_fail = on; break;
        case 2: svc.dns_fail_code = on ? ZN_STATUS_IO : 0; break;
        case 3: svc.dhcp_fail = on; break;
        case 4: svc.dns_close_fail = on; break;
        case 5: svc.dhcp_off_fail = on; break;
        default: mp_raise_ValueError(MP_ERROR_TEXT("fault 1..5"));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zhp_fault_obj, zhp_fault);

// Inject an exact negative ZN_STATUS_* code from dns_open (0 clears it).
static mp_obj_t zhp_dns_fault(mp_obj_t code_in) {
    svc.dns_fail_code = (int32_t)mp_obj_get_int(code_in);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zhp_dns_fault_obj, zhp_dns_fault);

// Change the service interface epoch on the next successful port_acquire.
static mp_obj_t zhp_epoch_on_port(mp_obj_t epoch_in) {
    svc.epoch_after_port = u32(epoch_in);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zhp_epoch_on_port_obj, zhp_epoch_on_port);

// Test-only: make the next enable transaction's configure step fail.
static mp_obj_t zhp_fail_configure(mp_obj_t code_in) {
#ifdef ZNHT_TEST
    znpt_test_fail_configure((znp_error_t)mp_obj_get_int(code_in));
#else
    (void)code_in;
#endif
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zhp_fail_configure_obj, zhp_fail_configure);

// DNS query from netif 1 (AP) or 2 (station): the AP address only while the
// real portal DNS state is enabled on the AP netif in the current epoch.
static mp_obj_t zhp_dns_query(mp_obj_t netif_in) {
    mp_int_t netif = mp_obj_get_int(netif_in);
    bool ok = svc.dns_enabled && svc.dns_ap_active && svc.ap_active && netif == 1 &&
              svc.dns_epoch == svc.epoch;
    if (!ok) {
        return mp_obj_new_bytes((const byte *)"", 0);
    }
    static const uint8_t answer[4] = {192, 168, 4, 1};
    return mp_obj_new_bytes(answer, 4);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zhp_dns_query_obj, zhp_dns_query);

static mp_obj_t dhcp_options(mp_obj_t type_in) {
    uint8_t b[24];
    size_t n = 0;
    uint8_t type = (uint8_t)mp_obj_get_int(type_in);
    b[n++] = 53;
    b[n++] = 1;
    b[n++] = type;
    if (svc.dhcp_dns) {
        b[n++] = 6;
        b[n++] = 4;
        memcpy(b + n, &svc.dhcp_address, 4);
        n += 4;
    }
    b[n++] = 255;
    return mp_obj_new_bytes(b, n);
}

static mp_obj_t zhp_dhcp_offer(void) {
    return dhcp_options(MP_OBJ_NEW_SMALL_INT(2)); // OFFER
}
static MP_DEFINE_CONST_FUN_OBJ_0(zhp_dhcp_offer_obj, zhp_dhcp_offer);

static mp_obj_t zhp_dhcp_request(void) {
    svc.lease_bound = true;
    return dhcp_options(MP_OBJ_NEW_SMALL_INT(5)); // ACK
}
static MP_DEFINE_CONST_FUN_OBJ_0(zhp_dhcp_request_obj, zhp_dhcp_request);

static mp_obj_t zhp_dhcp_renew(void) {
    if (!svc.lease_bound) {
        return mp_obj_new_bytes((const byte *)"", 0);
    }
    return dhcp_options(MP_OBJ_NEW_SMALL_INT(5)); // ACK
}
static MP_DEFINE_CONST_FUN_OBJ_0(zhp_dhcp_renew_obj, zhp_dhcp_renew);

static mp_obj_t zhp_release(void) {
    svc.lease_bound = false;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zhp_release_obj, zhp_release);

// (port_held, held_port, dns_enabled, dhcp_dns, dhcp_address, port_acquires,
//  port_releases, dns_opens, dns_closes, dhcp_calls, last_dns_seq, ap_queries)
static mp_obj_t zhp_svc(void) {
    mp_obj_t items[12] = {
        mp_obj_new_bool(svc.port_held), MP_OBJ_NEW_SMALL_INT(svc.held_port),
        mp_obj_new_bool(svc.dns_enabled), mp_obj_new_bool(svc.dhcp_dns),
        mp_obj_new_int_from_uint(svc.dhcp_address),
        mp_obj_new_int_from_uint(svc.port_acquires),
        mp_obj_new_int_from_uint(svc.port_releases),
        mp_obj_new_int_from_uint(svc.dns_opens), mp_obj_new_int_from_uint(svc.dns_closes),
        mp_obj_new_int_from_uint(svc.dhcp_calls),
        mp_obj_new_int_from_uint(svc.last_dns_seq),
        mp_obj_new_int_from_uint(svc.ap_queries),
    };
    return mp_obj_new_tuple(12, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zhp_svc_obj, zhp_svc);

static mp_obj_t zhp_ports(void) {
    mp_obj_t acq = mp_obj_new_list(0, NULL);
    mp_obj_t rel = mp_obj_new_list(0, NULL);
    for (uint32_t i = 0; i < svc.acquired_n; ++i) {
        mp_obj_list_append(acq, MP_OBJ_NEW_SMALL_INT(svc.acquired_ports[i]));
    }
    for (uint32_t i = 0; i < svc.released_n; ++i) {
        mp_obj_list_append(rel, MP_OBJ_NEW_SMALL_INT(svc.released_ports[i]));
    }
    mp_obj_t items[2] = {acq, rel};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zhp_ports_obj, zhp_ports);

// (enables, rollbacks, teardowns, redirects, server_closes, owner_stops,
//  link_teardowns, resets, errors)
static mp_obj_t zhp_stats(void) {
    znp_stats_t s = znpt_stats();
    mp_obj_t items[9] = {
        mp_obj_new_int_from_uint(s.enables), mp_obj_new_int_from_uint(s.rollbacks),
        mp_obj_new_int_from_uint(s.teardowns), mp_obj_new_int_from_uint(s.redirects),
        mp_obj_new_int_from_uint(s.server_closes), mp_obj_new_int_from_uint(s.owner_stops),
        mp_obj_new_int_from_uint(s.link_teardowns), mp_obj_new_int_from_uint(s.resets),
        mp_obj_new_int_from_uint(s.errors),
    };
    return mp_obj_new_tuple(9, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zhp_stats_obj, zhp_stats);

static mp_obj_t zhp_portal_reset(void) {
    uint32_t saved = cur_core;
    cur_core = 0;
    znpt_reset();
    cur_core = saved;
    return mp_const_none;
}

static mp_obj_t zhp_offcore(void) {
    return mp_obj_new_int_from_uint(svc_offcore);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zhp_offcore_obj, zhp_offcore);

// Set the simulated core used by top-level script calls (and by finalisers
// run during gc.collect() there). Guest dispatcher calls use their slot's
// core; call_core() overrides that for one call.
static mp_obj_t zh_core(mp_obj_t core_in) {
    mp_int_t c = mp_obj_get_int(core_in);
    if (c != 0 && c != 1) {
        mp_raise_ValueError(MP_ERROR_TEXT("core 0 or 1"));
    }
    ambient_core = (uint32_t)c;
    cur_core = (uint32_t)c;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_core_obj, zh_core);
static MP_DEFINE_CONST_FUN_OBJ_0(zhp_portal_reset_obj, zhp_portal_reset);

// ---- model API -----------------------------------------------------------

static mp_obj_t zh_reset(size_t n_args, const mp_obj_t *args) {
    uint32_t saved = cur_core;
    cur_core = 0;
    ambient_core = 0;
    if (!installed) {
        zno_install();
        installed = true;
    }
    znpt_reset();
    svc_model_reset();
    znpt_bind(&portal_service, NULL);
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
    portal_stop_armed = false;
    znpt_test_set_publication_hook(NULL, NULL);
    znht_reset();
    // znht_reset queues transport closes for core 0; run one step while the
    // model still exists so a fresh model never inherits stale tokens.
    znht_step(clock_ms);
    model_reset();
    znpt_reset();
    clock_ms = 1000;
    znht_bind((n_args == 0 || mp_obj_is_true(args[0])) ? &transport : NULL, NULL);
    lock_acquires = 0;
    lock_releases = 0;
    memset(mut_seen, 0, sizeof(mut_seen));
    memset(mut_bad, 0, sizeof(mut_bad));
    cur_core = saved;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zh_reset_obj, 0, 1, zh_reset);

static mp_obj_t zh_restart(void) {
    uint32_t saved = cur_core;
    cur_core = 0;
    znht_reset();
    znht_step(clock_ms);
    cur_core = saved;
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

static mp_obj_t call_on_core(uint8_t slot, uint32_t gen, uint32_t core, mp_obj_t fn) {
    uint32_t saved_core = cur_core;
    cur_core = core;
    bound = true;
    bound_slot = slot;
    bound_generation = gen;
    mp_obj_t r = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        r = mp_call_function_1(fn, MP_STATE_VM(zhtest_ctx)[slot]);
        nlr_pop();
    } else {
        bound = false;
        cur_core = saved_core;
        nlr_jump(nlr.ret_val);
    }
    bound = false;
    cur_core = saved_core;
    return r;
}

// Call with the slot's core: slot 0 foreground on core 0, slot 1 worker on
// core 1.
static mp_obj_t zh_call(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t fn) {
    uint8_t slot = slot_arg(slot_in);
    return call_on_core(slot, u32(gen_in), slot == 0 ? 0u : 1u, fn);
}
static MP_DEFINE_CONST_FUN_OBJ_3(zh_call_obj, zh_call);

// call_core(slot, generation, core, fn): guest call on an explicit core.
static mp_obj_t zh_call_core(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    mp_int_t c = mp_obj_get_int(args[2]);
    if (c != 0 && c != 1) {
        mp_raise_ValueError(MP_ERROR_TEXT("core 0 or 1"));
    }
    return call_on_core(slot_arg(args[0]), u32(args[1]), (uint32_t)c, args[3]);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zh_call_core_obj, 4, 4, zh_call_core);

static mp_obj_t zh_dispatch(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t saved_core = cur_core;
    cur_core = slot == 0 ? 0u : 1u;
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
            cur_core = saved_core;
            nlr_jump(nlr.ret_val);
        }
        bound = false;
        ran++;
    }
    cur_core = saved_core;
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
    uint32_t saved = cur_core;
    cur_core = ambient_core;
    znht_owner_stopped(slot_arg(slot_in), u32(gen_in));
    cur_core = saved;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zh_owner_stopped_obj, zh_owner_stopped);

// publish(mode, phase, cause, interface_epoch, sequence, error)
// portal_publication_stop(slot, generation) stops that owner at the next
// Server.portal() validation-to-publication boundary; no args disarms it.
static mp_obj_t zh_portal_publication_hook(size_t n_args, const mp_obj_t *args) {
    if (n_args == 0 || args[0] == mp_const_none) {
        portal_stop_armed = false;
        znpt_test_set_publication_hook(NULL, NULL);
    } else {
        if (n_args != 2) {
            mp_raise_ValueError(MP_ERROR_TEXT("slot, generation expected"));
        }
        portal_stop_armed = true;
        portal_stop_slot = slot_arg(args[0]);
        portal_stop_gen = u32(args[1]);
        znpt_test_set_publication_hook(zhtest_portal_publication_hook, NULL);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zh_portal_publication_hook_obj, 0, 2,
                                           zh_portal_publication_hook);

static mp_obj_t zh_publish(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    zn_link_snapshot_t s;
    memset(&s, 0, sizeof(s));
    s.mode = (zn_link_mode_t)mp_obj_get_int(args[0]);
    s.phase = (zn_link_phase_t)mp_obj_get_int(args[1]);
    s.cause = (zn_link_cause_t)mp_obj_get_int(args[2]);
    s.interface_epoch = u32(args[3]);
    s.sequence = u32(args[4]);
    // Model the N79 ap_query() contract for the new published link state:
    // a mode switch away from an up hotspot or an interface epoch change
    // invalidates the live claim (active false), and the epoch reflects the
    // snapshot.
    bool hotspot_up = s.mode == 2 && s.phase == 2;
    bool same_epoch = s.interface_epoch == svc.epoch;
    if (!hotspot_up || !same_epoch) {
        svc.ap_active = false;
    }
    svc.epoch = s.interface_epoch;
    uint32_t saved = cur_core;
    cur_core = 0;
    znb_publish(&s, (zn_status_t)mp_obj_get_int(args[5]));
    cur_core = saved;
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
    uint32_t saved = cur_core;
    cur_core = 0;
    znht_step(clock_ms);
    cur_core = saved;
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
        if (!mpeers[i].used || mpeers[i].state == 3 || mpeers[i].state == 4) {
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
    uint32_t saved = cur_core;
    cur_core = 0;
    znht_shutdown();
    cur_core = saved;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zh_shutdown_obj, zh_shutdown);

// hook(op, slot, generation, fn): op 1 recv, 2 send, 3 close, 4 accept.
static mp_obj_t zh_hook(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    mp_int_t op = mp_obj_get_int(args[0]);
    if (op < 1 || op > 4) {
        mp_raise_ValueError(MP_ERROR_TEXT("op 1..4"));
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

#ifdef ZNHT_TEST
extern uint32_t znht_test_fill_events(uint8_t slot, uint32_t generation, uint32_t count);
static mp_obj_t zh_fill_events(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t count_in) {
    uint32_t pushed = znht_test_fill_events(slot_arg(slot_in), u32(gen_in), u32(count_in));
    return mp_obj_new_int_from_uint(pushed);
}
static MP_DEFINE_CONST_FUN_OBJ_3(zh_fill_events_obj, zh_fill_events);

static mp_obj_t zh_append_fail(mp_obj_t count_in) {
    znht_test_fail_append_after(u32(count_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zh_append_fail_obj, zh_append_fail);
#endif

static const mp_rom_map_elem_t zh_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zptest) },
    { MP_ROM_QSTR(MP_QSTR_ap), MP_ROM_PTR(&zhp_ap_obj) },
    { MP_ROM_QSTR(MP_QSTR_epoch), MP_ROM_PTR(&zhp_epoch_obj) },
    { MP_ROM_QSTR(MP_QSTR_fault), MP_ROM_PTR(&zhp_fault_obj) },
    { MP_ROM_QSTR(MP_QSTR_dns_fault), MP_ROM_PTR(&zhp_dns_fault_obj) },
    { MP_ROM_QSTR(MP_QSTR_epoch_on_port), MP_ROM_PTR(&zhp_epoch_on_port_obj) },
    { MP_ROM_QSTR(MP_QSTR_fail_configure), MP_ROM_PTR(&zhp_fail_configure_obj) },
    { MP_ROM_QSTR(MP_QSTR_dns_query), MP_ROM_PTR(&zhp_dns_query_obj) },
    { MP_ROM_QSTR(MP_QSTR_dhcp_offer), MP_ROM_PTR(&zhp_dhcp_offer_obj) },
    { MP_ROM_QSTR(MP_QSTR_dhcp_request), MP_ROM_PTR(&zhp_dhcp_request_obj) },
    { MP_ROM_QSTR(MP_QSTR_dhcp_renew), MP_ROM_PTR(&zhp_dhcp_renew_obj) },
    { MP_ROM_QSTR(MP_QSTR_dhcp_release), MP_ROM_PTR(&zhp_release_obj) },
    { MP_ROM_QSTR(MP_QSTR_svc), MP_ROM_PTR(&zhp_svc_obj) },
    { MP_ROM_QSTR(MP_QSTR_ports), MP_ROM_PTR(&zhp_ports_obj) },
    { MP_ROM_QSTR(MP_QSTR_pstats), MP_ROM_PTR(&zhp_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_offcore), MP_ROM_PTR(&zhp_offcore_obj) },
    { MP_ROM_QSTR(MP_QSTR_portal_reset), MP_ROM_PTR(&zhp_portal_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_core), MP_ROM_PTR(&zh_core_obj) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zh_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_restart), MP_ROM_PTR(&zh_restart_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch), MP_ROM_PTR(&zh_launch_obj) },
    { MP_ROM_QSTR(MP_QSTR_call), MP_ROM_PTR(&zh_call_obj) },
    { MP_ROM_QSTR(MP_QSTR_call_core), MP_ROM_PTR(&zh_call_core_obj) },
    { MP_ROM_QSTR(MP_QSTR_dispatch), MP_ROM_PTR(&zh_dispatch_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zh_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_shutdown), MP_ROM_PTR(&zh_shutdown_obj) },
    { MP_ROM_QSTR(MP_QSTR_hook), MP_ROM_PTR(&zh_hook_obj) },
    { MP_ROM_QSTR(MP_QSTR_hook_state), MP_ROM_PTR(&zh_hook_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_lock_depth), MP_ROM_PTR(&zh_lock_depth_obj) },
    { MP_ROM_QSTR(MP_QSTR_lock_stats), MP_ROM_PTR(&zh_lock_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_pending), MP_ROM_PTR(&zh_pending_obj) },
#ifdef ZNHT_TEST
    { MP_ROM_QSTR(MP_QSTR_fill_events), MP_ROM_PTR(&zh_fill_events_obj) },
    { MP_ROM_QSTR(MP_QSTR_append_fail), MP_ROM_PTR(&zh_append_fail_obj) },
#endif
    { MP_ROM_QSTR(MP_QSTR_owner_stopped), MP_ROM_PTR(&zh_owner_stopped_obj) },
    { MP_ROM_QSTR(MP_QSTR_publish), MP_ROM_PTR(&zh_publish_obj) },
    { MP_ROM_QSTR(MP_QSTR_portal_publication_stop), MP_ROM_PTR(&zh_portal_publication_hook_obj) },
    { MP_ROM_QSTR(MP_QSTR_clock), MP_ROM_PTR(&zh_clock_obj) },
    { MP_ROM_QSTR(MP_QSTR_step), MP_ROM_PTR(&zh_step_obj) },
    { MP_ROM_QSTR(MP_QSTR_connect), MP_ROM_PTR(&zh_connect_obj) },
    { MP_ROM_QSTR(MP_QSTR_send), MP_ROM_PTR(&zh_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_eof), MP_ROM_PTR(&zh_eof_obj) },
    { MP_ROM_QSTR(MP_QSTR_close_peer), MP_ROM_PTR(&zh_close_peer_obj) },
    { MP_ROM_QSTR(MP_QSTR_output), MP_ROM_PTR(&zh_output_obj) },
    { MP_ROM_QSTR(MP_QSTR_limit), MP_ROM_PTR(&zh_limit_obj) },
    { MP_ROM_QSTR(MP_QSTR_state), MP_ROM_PTR(&zh_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_tstats), MP_ROM_PTR(&zh_tstats_obj) },
    { MP_ROM_QSTR(MP_QSTR_hstats), MP_ROM_PTR(&zh_hstats_obj) },
};
static MP_DEFINE_CONST_DICT(zh_globals, zh_globals_table);

const mp_obj_module_t zptest_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zh_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zptest, zptest_module);

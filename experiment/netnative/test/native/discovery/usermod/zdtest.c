// SPDX-License-Identifier: Apache-2.0
//
// `_zdtest`: plays the runtime, the HTTP server transport and the lwIP
// responder around firmware/runtime/znet_discovery.c and its N74/N75 modules
// on the unix port. It binds an instance to the calling thread, keeps the
// operation callback roots, delivers watch callbacks the way the runtime
// does, publishes link snapshots, and drives the pinned lwIP core with IGMP
// and the real mDNS responder/search code:
//
//  - one IP-layer netif whose output goes to a bounded wire queue; crafted
//    mDNS queries, conflict answers and browse responses are delivered as a
//    peer's datagrams would be, and what the stack sent is read back from
//    the wire.
//  - a clock only the test advances (sys_now + sys_check_timeouts).
//  - a scripted HTTP server transport: listeners by port with an N54
//    zn_tcp_listen_info_t record so advertise() sees a live or ended
//    listener; no connections.
//  - the znd_port_t hooks the binding needs, a counter of port-lock entries
//    off core 0 and an lwIP core-lock assertion (LWIP_ASSERT_CORE_LOCKED).
//
// Single threaded. All model data is synthetic.

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "py/objlist.h"
#include "py/objtuple.h"
#include "py/runtime.h"

#include "lwip/apps/mdns.h"
#include "lwip/apps/mdns_out.h"
#include "lwip/igmp.h"
#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/sys.h"
#include "lwip/timeouts.h"
#include "lwip/udp.h"

#include "modznet.h"
#include "zeniba_ipc_py.h"
#include "zeniba_net_ops.h"
#include "zeniba_ops.h"
#include "znet_discovery.h"
#include "znet_http_server.h"

#define ZD_LISTENERS 8u
#define ZD_LISTENER_PORT 0u

#define WIRE_SLOTS 64u
#define FRAME_MAX 1600u
#define DEFAULT_HOST "zeniba-test"

#define A(a, b, c, d) ((uint32_t)(a) | (uint32_t)(b) << 8 | (uint32_t)(c) << 16 | (uint32_t)(d) << 24)
static const uint32_t HOST = A(10, 0, 0, 1);
static const uint32_t PEER = A(10, 0, 0, 2);
static const uint32_t MDNS_GROUP = A(224, 0, 0, 251);

// ---- runtime port fakes ----------------------------------------------------

static bool installed;
static bool bound;
static uint8_t bound_slot;
static uint32_t bound_generation;
static uint32_t cur_core; // 0 outside a guest call
static uint32_t bind_lock_depth;
static uint32_t lwip_lock_depth;
static uint32_t lock_acquires;
static uint32_t lock_releases;
static uint32_t offcore_calls;

MP_REGISTER_ROOT_POINTER(mp_obj_t zdtest_roots[ZO_SLOTS * ZO_PER_SLOT]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zdtest_ctx[ZO_SLOTS]);

// The all-feature modznet.c/znet_http_server.c compile in run.sh needs the
// WebSocket entry and portal attribute qstrs in this variant's table.
static const qstr zdtest_ws_text_qstr __attribute__((unused)) = MP_QSTR_TEXT;
static const qstr zdtest_ws_binary_qstr __attribute__((unused)) = MP_QSTR_BINARY;
static const qstr zdtest_ws_writable_qstr __attribute__((unused)) = MP_QSTR_WRITABLE;
static const qstr zdtest_ws_upgrade_qstr __attribute__((unused)) = MP_QSTR_upgrade_websocket;
static const qstr zdtest_portal_qstr __attribute__((unused)) = MP_QSTR_portal;

uint32_t zo_port_lock(void) {
    bind_lock_depth++;
    return 0;
}

void zo_port_unlock(uint32_t state) {
    (void)state;
    bind_lock_depth--;
}

uint32_t zno_port_lock(void) {
    bind_lock_depth++;
    lock_acquires++;
    return 0;
}

void zno_port_unlock(uint32_t state) {
    (void)state;
    bind_lock_depth--;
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
    return &MP_STATE_VM(zdtest_roots)[slot * ZO_PER_SLOT];
}

static uint32_t mut_seen[8];
static uint32_t mut_bad[8];

void znht_test_note_mutation(uint8_t op) {
    if (op >= 1 && op <= 8) {
        mut_seen[op - 1]++;
        if (bind_lock_depth == 0) {
            mut_bad[op - 1]++;
        }
    }
}

void zdtest_core_locked(void) {
    if (lwip_lock_depth == 0) {
        fprintf(stderr, "FAIL lwIP core entered without the port lock held\n");
        abort();
    }
}

// ---- lwIP harness ----------------------------------------------------------

static uint32_t rand_state = 1;
unsigned int harness_rand(void) {
    rand_state = rand_state * 1103515245u + 12345u;
    return rand_state >> 8;
}

static uint32_t now_ms = 0xfffff000u;
u32_t sys_now(void) {
    return now_ms;
}

struct frame {
    uint16_t len;
    uint8_t data[FRAME_MAX];
};
static struct netif nif;
static struct frame wire[WIRE_SLOTS];
static unsigned wire_head, wire_count;
static bool lwip_ready;

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)dst;
    (void)n;
    if (wire_count == WIRE_SLOTS || p->tot_len > FRAME_MAX) {
        return ERR_OK;
    }
    struct frame *f = &wire[(wire_head + wire_count) % WIRE_SLOTS];
    f->len = (uint16_t)pbuf_copy_partial(p, f->data, p->tot_len, 0);
    wire_count++;
    return ERR_OK;
}

static err_t init_netif(struct netif *n) {
    n->name[0] = 'm';
    n->name[1] = 'd';
    n->output = fake_output;
    n->mtu = 1500;
    n->flags = NETIF_FLAG_BROADCAST | NETIF_FLAG_IGMP;
    return ERR_OK;
}

static void wire_clear(void) {
    wire_head = 0;
    wire_count = 0;
}

static void lwip_enter(void) {
    lwip_lock_depth++;
}

static void lwip_leave(void) {
    lwip_lock_depth--;
}

static void advance_time(uint32_t ms) {
    for (uint32_t t = 0; t < ms; t += 10) {
        now_ms += 10;
        lwip_enter();
        sys_check_timeouts();
        lwip_leave();
    }
}

static void lwip_harness_init(void) {
    if (lwip_ready) {
        return;
    }
    lwip_enter();
    lwip_init();
    mdns_resp_init();
    ip4_addr_t a, m, g;
    ip4_addr_set_u32(&a, HOST);
    ip4_addr_set_u32(&m, 0x00ffffffu); // 255.255.255.0 in network order memory
    ip4_addr_set_u32(&g, 0);
    netif_add(&nif, &a, &m, &g, NULL, init_netif, ip4_input);
    netif_set_default(&nif);
    netif_set_up(&nif);
    netif_set_link_up(&nif);
    mdns_resp_add_netif(&nif, DEFAULT_HOST);
    lwip_leave();
    advance_time(4000);
    lwip_ready = true;
}

static void set_netif_addr(uint32_t addr) {
    ip4_addr_t a;
    ip4_addr_set_u32(&a, addr);
    lwip_enter();
    netif_set_ipaddr(&nif, &a);
    lwip_leave();
}

// The port adds the responder netif once, under the default host name. It
// stays active across cases: a reset is observed by the binding withdrawing
// its services, not by the harness rebuilding the responder.
static void responder_reset(void) {
    set_netif_addr(HOST);
    lwip_enter();
    netif_set_up(&nif);
    netif_set_link_up(&nif);
    lwip_leave();
    advance_time(2000);
    wire_clear();
}

// ---- packet build and delivery ---------------------------------------------

static uint32_t sum16(const uint8_t *b, size_t n, uint32_t acc) {
    for (size_t i = 0; i + 1 < n; i += 2) {
        acc += (uint32_t)(b[i] << 8 | b[i + 1]);
    }
    if (n & 1) {
        acc += (uint32_t)(b[n - 1] << 8);
    }
    return acc;
}

static uint16_t fold(uint32_t acc) {
    while (acc >> 16) {
        acc = (acc & 0xffffu) + (acc >> 16);
    }
    return (uint16_t)~acc;
}

static void put16(uint8_t *b, uint16_t v) {
    b[0] = (uint8_t)(v >> 8);
    b[1] = (uint8_t)v;
}

static uint16_t get16(const uint8_t *b) {
    return (uint16_t)(b[0] << 8 | b[1]);
}

static uint8_t pkt[FRAME_MAX];

static uint16_t build_udp(uint8_t *out, uint32_t src, uint16_t sport, uint32_t dst,
                          uint16_t dport, const void *payload, uint16_t plen) {
    uint16_t ulen = (uint16_t)(8u + plen);
    uint16_t tlen = (uint16_t)(20u + ulen);
    memset(out, 0, tlen);
    out[0] = 0x45;
    put16(out + 2, tlen);
    put16(out + 4, 0x1234);
    out[8] = 1;
    out[9] = 17;
    memcpy(out + 12, &src, 4);
    memcpy(out + 16, &dst, 4);
    put16(out + 10, fold(sum16(out, 20, 0)));
    uint8_t *u = out + 20;
    put16(u, sport);
    put16(u + 2, dport);
    put16(u + 4, ulen);
    if (plen != 0) {
        memcpy(u + 8, payload, plen);
    }
    uint8_t pseudo[12] = {0};
    memcpy(pseudo, &src, 4);
    memcpy(pseudo + 4, &dst, 4);
    pseudo[9] = 17;
    put16(pseudo + 10, ulen);
    uint16_t c = fold(sum16(u, ulen, sum16(pseudo, 12, 0)));
    put16(u + 6, c == 0 ? 0xffff : c);
    return tlen;
}

static void deliver_raw(const void *payload, uint16_t plen) {
    uint16_t len = build_udp(pkt, PEER, 5353, MDNS_GROUP, 5353, payload, plen);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, len, PBUF_POOL);
    if (p == NULL) {
        return;
    }
    p->if_idx = netif_get_index(&nif);
    pbuf_take(p, pkt, len);
    lwip_enter();
    if (nif.input(p, &nif) != ERR_OK) {
        pbuf_free(p);
    }
    lwip_leave();
}

static uint16_t put_name(uint8_t *o, const char *dotted) {
    uint16_t n = 0;
    while (*dotted != '\0') {
        const char *dot = strchr(dotted, '.');
        size_t len = dot != NULL ? (size_t)(dot - dotted) : strlen(dotted);
        o[n++] = (uint8_t)len;
        memcpy(o + n, dotted, len);
        n = (uint16_t)(n + len);
        dotted += len + (dot != NULL ? 1 : 0);
    }
    o[n++] = 0;
    return n;
}

static uint8_t qbuf[512];

static uint16_t dns_query(uint8_t *out, const char *dotted, uint16_t qtype) {
    memset(out, 0, 12);
    put16(out + 4, 1);
    uint16_t n = (uint16_t)(12 + put_name(out + 12, dotted));
    put16(out + n, qtype);
    put16(out + n + 2, 1);
    return (uint16_t)(n + 4);
}

static uint16_t dns_answer_a(uint8_t *out, const char *dotted, const uint8_t ip[4]) {
    memset(out, 0, 12);
    put16(out + 2, 0x8400);
    put16(out + 6, 1);
    uint16_t n = (uint16_t)(12 + put_name(out + 12, dotted));
    put16(out + n, 1);
    put16(out + n + 2, 0x8001);
    uint32_t ttl = 120;
    out[n + 4] = (uint8_t)(ttl >> 24);
    out[n + 5] = (uint8_t)(ttl >> 16);
    out[n + 6] = (uint8_t)(ttl >> 8);
    out[n + 7] = (uint8_t)ttl;
    put16(out + n + 8, 4);
    memcpy(out + n + 10, ip, 4);
    return (uint16_t)(n + 14);
}

struct sent {
    uint32_t src, dst;
    uint16_t sport, dport, plen;
    const uint8_t *payload;
};

static bool parse_udp(const struct frame *f, struct sent *s) {
    const uint8_t *d = f->data;
    if (f->len < 28 || d[0] != 0x45 || d[9] != 17 || get16(d + 2) != f->len ||
        fold(sum16(d, 20, 0)) != 0) {
        return false;
    }
    uint16_t ulen = get16(d + 24);
    if (ulen != f->len - 20) {
        return false;
    }
    memcpy(&s->src, d + 12, 4);
    memcpy(&s->dst, d + 16, 4);
    s->sport = get16(d + 20);
    s->dport = get16(d + 22);
    s->plen = (uint16_t)(ulen - 8);
    s->payload = d + 28;
    return true;
}

// ---- model: listeners and discovery port hooks -----------------------------

typedef struct {
    bool used;
    uint32_t token;
    zn_tcp_listen_info_t info;
} model_listener_t;

#define ZD_PEERS 4u
typedef struct {
    bool used;
    uint32_t token;
    uint8_t state; // 1 queued, 2 open, 3 closed
    uint32_t listener;
    uint8_t rx[512];
    uint32_t rx_len;
} model_peer_t;

static model_listener_t mlisteners[ZD_LISTENERS];
static uint32_t next_listener = 1;
static model_peer_t mpeers[ZD_PEERS];
static uint32_t next_peer_token = 1;

static int32_t t_listen_open(void *ctx, uint8_t slot, uint32_t generation, uint16_t port,
                             uint32_t *listener) {
    (void)ctx;
    (void)slot;
    (void)generation;
    for (uint8_t i = 0; i < ZD_LISTENERS; i++) {
        if (mlisteners[i].used && mlisteners[i].info.port == port) {
            return ZNHT_T_BUSY;
        }
    }
    for (uint8_t i = 0; i < ZD_LISTENERS; i++) {
        if (!mlisteners[i].used) {
            memset(&mlisteners[i], 0, sizeof(mlisteners[i]));
            mlisteners[i].used = true;
            mlisteners[i].token = next_listener++;
            if (next_listener == 0) {
                next_listener = 1;
            }
            mlisteners[i].info.state = ZN_TCP_LISTEN_OPEN;
            mlisteners[i].info.port = port;
            mlisteners[i].info.address = HOST;
            *listener = mlisteners[i].token;
            return 0;
        }
    }
    return ZNHT_T_NOMEM;
}

static void t_listen_close(void *ctx, uint32_t listener) {
    (void)ctx;
    for (uint8_t i = 0; i < ZD_LISTENERS; i++) {
        if (mlisteners[i].used && mlisteners[i].token == listener) {
            mlisteners[i].used = false;
            return;
        }
    }
}

static model_peer_t *peer_token(uint32_t token) {
    for (uint8_t i = 0; i < ZD_PEERS; i++) {
        if (mpeers[i].used && mpeers[i].token == token) {
            return &mpeers[i];
        }
    }
    return NULL;
}

static int32_t t_accept(void *ctx, uint32_t listener, uint32_t *conn) {
    (void)ctx;
    for (uint8_t i = 0; i < ZD_PEERS; i++) {
        if (mpeers[i].used && mpeers[i].state == 1 && mpeers[i].listener == listener) {
            mpeers[i].state = 2;
            *conn = mpeers[i].token;
            return 0;
        }
    }
    return 1;
}

static int32_t t_recv(void *ctx, uint32_t conn, void *buf, uint32_t cap) {
    (void)ctx;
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
    return ZNHT_T_WOULD_BLOCK;
}

static int32_t t_send(void *ctx, uint32_t conn, const void *buf, uint32_t len) {
    (void)ctx;
    (void)buf;
    model_peer_t *p = peer_token(conn);
    if (p == NULL || p->state != 2) {
        return ZNHT_T_IO;
    }
    return (int32_t)len;
}

static void t_close(void *ctx, uint32_t conn) {
    (void)ctx;
    model_peer_t *p = peer_token(conn);
    if (p != NULL && p->state == 2) {
        p->state = 3;
        p->rx_len = 0;
    }
    znht_conn_closed(conn);
}

static const znht_transport_t transport = {
    t_listen_open, t_listen_close, t_accept, t_recv, t_send, t_close,
};

static uint32_t zd_epoch_value = 7;
static uint32_t zd_vm_value = 1;
static uint8_t zd_netif_value;

static void port_lock(void *ctx) {
    (void)ctx;
    if (cur_core != 0) {
        offcore_calls++;
    }
    lwip_lock_depth++;
}

static void port_unlock(void *ctx) {
    (void)ctx;
    lwip_lock_depth--;
}

static uint32_t port_vm_epoch(void *ctx) {
    (void)ctx;
    return zd_vm_value;
}

static uint32_t port_interface_epoch(void *ctx) {
    (void)ctx;
    return zd_epoch_value;
}

static uint8_t port_netif_index(void *ctx) {
    (void)ctx;
    if (zd_netif_value != 0) {
        return zd_netif_value;
    }
    return netif_get_index(&nif);
}

static bool port_listener_info(void *ctx, uint32_t token, zn_tcp_listen_info_t *out) {
    (void)ctx;
    for (uint8_t i = 0; i < ZD_LISTENERS; i++) {
        if (mlisteners[i].used && mlisteners[i].token == token) {
            *out = mlisteners[i].info;
            return true;
        }
    }
    return false;
}

static bool port_on_core0(void *ctx) {
    (void)ctx;
    return cur_core == 0;
}

static const znd_port_t port_hooks = {
    port_lock, port_unlock, port_vm_epoch, port_interface_epoch,
    port_netif_index, port_listener_info, port_on_core0,
};

static void model_reset(void) {
    memset(mlisteners, 0, sizeof(mlisteners));
    next_listener = 1;
    memset(mpeers, 0, sizeof(mpeers));
    next_peer_token = 1;
    wire_clear();
    memset(mut_seen, 0, sizeof(mut_seen));
    memset(mut_bad, 0, sizeof(mut_bad));
}

// ---- runtime and test API --------------------------------------------------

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

static mp_obj_t zd_reset(size_t n_args, const mp_obj_t *args) {
    bool bind = n_args == 0 || mp_obj_is_true(args[0]);
    if (!installed) {
        zno_install();
        installed = true;
    }
    cur_core = 0;
    (void)zo_shutdown();
    zo_reset();
    zno_reset();
    znb_reset();
    for (uint8_t s = 0; s < ZO_SLOTS; ++s) {
        clear_roots(s);
        MP_STATE_VM(zdtest_ctx)[s] = MP_OBJ_NULL;
    }
    bound = false;
    znd_reset();
    znht_reset();
    znht_step(now_ms);
    lwip_harness_init();
    responder_reset();
    model_reset();
    zd_epoch_value = 7;
    zd_vm_value = 1;
    zd_netif_value = 0;
    offcore_calls = 0;
    lock_acquires = 0;
    lock_releases = 0;
    znd_test_fail_append_after(0xffffffffu);
    if (bind) {
        if (!znd_bind(&port_hooks, NULL, DEFAULT_HOST)) {
            mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("znd_bind failed"));
        }
        znht_bind(&transport, NULL);
    } else {
        (void)znd_bind(NULL, NULL, NULL);
        znht_bind(NULL, NULL);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zd_reset_obj, 0, 1, zd_reset);

static mp_obj_t zd_launch(mp_obj_t slot_in, mp_obj_t gen_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(slot), mp_obj_new_int_from_uint(u32(gen_in))};
    MP_STATE_VM(zdtest_ctx)[slot] = mp_obj_new_tuple(2, items);
    return MP_STATE_VM(zdtest_ctx)[slot];
}
static MP_DEFINE_CONST_FUN_OBJ_2(zd_launch_obj, zd_launch);

static mp_obj_t call_on_core(uint8_t slot, uint32_t gen, uint32_t core, mp_obj_t fn) {
    bound = true;
    bound_slot = slot;
    bound_generation = gen;
    uint32_t saved_core = cur_core;
    cur_core = core;
    mp_obj_t r = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        r = mp_call_function_1(fn, MP_STATE_VM(zdtest_ctx)[slot]);
        nlr_pop();
        bound = false;
        cur_core = saved_core;
    } else {
        bound = false;
        cur_core = saved_core;
        nlr_jump(nlr.ret_val);
    }
    return r;
}

// call(slot, generation, fn): slot 0 foreground on core 0, slot 1 worker on core 1.
static mp_obj_t zd_call(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t fn) {
    uint8_t slot = slot_arg(slot_in);
    return call_on_core(slot, u32(gen_in), slot == 0 ? 0u : 1u, fn);
}
static MP_DEFINE_CONST_FUN_OBJ_3(zd_call_obj, zd_call);

static mp_obj_t zd_call_core(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    return call_on_core(slot_arg(args[0]), u32(args[1]), u32(args[2]), args[3]);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zd_call_core_obj, 4, 4, zd_call_core);

static mp_obj_t zd_dispatch(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    mp_int_t ran = 0;
    uint32_t generation, handle;
    uint32_t saved_core = cur_core;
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
        cur_core = slot == 0 ? 0u : 1u;
        mp_obj_t args[2] = {MP_STATE_VM(zdtest_ctx)[slot], mp_obj_new_int_from_uint(handle)};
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
        cur_core = saved_core;
        ran++;
    }
    return MP_OBJ_NEW_SMALL_INT(ran);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_dispatch_obj, zd_dispatch);

static mp_obj_t zd_stop(mp_obj_t slot_in) {
    uint8_t slot = slot_arg(slot_in);
    uint32_t n = zo_stop_slot(slot);
    clear_roots(slot);
    MP_STATE_VM(zdtest_ctx)[slot] = MP_OBJ_NULL;
    return mp_obj_new_int_from_uint(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_stop_obj, zd_stop);

static mp_obj_t zd_owner_stopped(mp_obj_t slot_in, mp_obj_t gen_in) {
    uint32_t saved_core = cur_core;
    cur_core = 0;
    znht_owner_stopped(slot_arg(slot_in), u32(gen_in));
    cur_core = saved_core;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zd_owner_stopped_obj, zd_owner_stopped);

// publish(mode, phase, cause, interface_epoch, sequence, error)
static mp_obj_t zd_publish(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    zn_link_snapshot_t s;
    memset(&s, 0, sizeof(s));
    s.mode = (zn_link_mode_t)mp_obj_get_int(args[0]);
    s.phase = (zn_link_phase_t)mp_obj_get_int(args[1]);
    s.cause = (zn_link_cause_t)mp_obj_get_int(args[2]);
    s.interface_epoch = u32(args[3]);
    s.sequence = u32(args[4]);
    zd_epoch_value = s.interface_epoch;
    znb_publish(&s, (zn_status_t)mp_obj_get_int(args[5]));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zd_publish_obj, 6, 6, zd_publish);

static mp_obj_t zd_epoch(mp_obj_t epoch_in) {
    zn_link_snapshot_t s;
    memset(&s, 0, sizeof(s));
    s.mode = (zn_link_mode_t)1;
    s.phase = (zn_link_phase_t)ZN_LINK_PHASE_UP;
    s.interface_epoch = u32(epoch_in);
    zd_epoch_value = s.interface_epoch;
    znb_publish(&s, ZN_STATUS_OK);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_epoch_obj, zd_epoch);

static mp_obj_t zd_netif_override(mp_obj_t v) {
    zd_netif_value = (uint8_t)mp_obj_get_int(v);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_netif_override_obj, zd_netif_override);

static mp_obj_t zd_vm_epoch(mp_obj_t v) {
    zd_vm_value = u32(v);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_vm_epoch_obj, zd_vm_epoch);

static mp_obj_t zd_step(void) {
    uint32_t saved_core = cur_core;
    cur_core = 0;
    znht_step(now_ms);
    znd_step();
    cur_core = saved_core;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zd_step_obj, zd_step);

// step_from(core): runs the core 0 step with the harness claiming `core`, to
// prove znd_step() ignores a call off core 0.
static mp_obj_t zd_step_from(mp_obj_t core_in) {
    uint32_t saved_core = cur_core;
    cur_core = u32(core_in);
    znd_step();
    cur_core = saved_core;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_step_from_obj, zd_step_from);

static mp_obj_t zd_advance(mp_obj_t ms_in) {
    uint32_t saved_core = cur_core;
    cur_core = 0;
    advance_time(u32(ms_in));
    znht_step(now_ms);
    znd_step();
    cur_core = saved_core;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_advance_obj, zd_advance);

static mp_obj_t zd_pending(void) {
    return mp_obj_new_bool(znd_step_pending());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zd_pending_obj, zd_pending);

static mp_obj_t zd_offcore(void) {
    return mp_obj_new_int_from_uint(offcore_calls);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zd_offcore_obj, zd_offcore);

static mp_obj_t zd_locks(void) {
    mp_obj_t items[2] = {mp_obj_new_int_from_uint(lock_acquires),
                         mp_obj_new_int_from_uint(lock_releases)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zd_locks_obj, zd_locks);

static mp_obj_t zd_stats(void) {
    znd_stats_t st = znd_stats();
    mp_obj_t items[] = {
        mp_obj_new_int_from_uint(st.advertised), mp_obj_new_int_from_uint(st.withdrawn),
        mp_obj_new_int_from_uint(st.renames), mp_obj_new_int_from_uint(st.failed),
        mp_obj_new_int_from_uint(st.browses), mp_obj_new_int_from_uint(st.cancelled),
        mp_obj_new_int_from_uint(st.invalidated), mp_obj_new_int_from_uint(st.entries_added),
        mp_obj_new_int_from_uint(st.entries_changed), mp_obj_new_int_from_uint(st.entries_removed),
        mp_obj_new_int_from_uint(st.untracked), mp_obj_new_int_from_uint(st.data_dropped),
        mp_obj_new_int_from_uint(st.requeued), mp_obj_new_int_from_uint(st.late),
    };
    return mp_obj_new_tuple(MP_ARRAY_SIZE(items), items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zd_stats_obj, zd_stats);

static mp_obj_t zd_fail_append_after(mp_obj_t n_in) {
    znd_test_fail_append_after(u32(n_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_fail_append_after_obj, zd_fail_append_after);

static mp_obj_t zd_http_connect(mp_obj_t port_in) {
    mp_int_t port = mp_obj_get_int(port_in);
    uint32_t listener = 0;
    for (uint8_t i = 0; i < ZD_LISTENERS; i++) {
        if (mlisteners[i].used && mlisteners[i].info.port == port) {
            listener = mlisteners[i].token;
            break;
        }
    }
    if (listener == 0) {
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    for (uint8_t i = 0; i < ZD_PEERS; i++) {
        if (!mpeers[i].used) {
            memset(&mpeers[i], 0, sizeof(mpeers[i]));
            mpeers[i].used = true;
            mpeers[i].token = next_peer_token++;
            if (next_peer_token == 0) {
                next_peer_token = 1;
            }
            mpeers[i].state = 1;
            mpeers[i].listener = listener;
            return mp_obj_new_int_from_uint(mpeers[i].token);
        }
    }
    mp_raise_OSError(12);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_http_connect_obj, zd_http_connect);

static mp_obj_t zd_http_send(mp_obj_t token_in, mp_obj_t data) {
    model_peer_t *p = peer_token(u32(token_in));
    if (p == NULL || (p->state != 1 && p->state != 2)) {
        return MP_OBJ_NEW_SMALL_INT(0);
    }
    mp_buffer_info_t buf;
    mp_get_buffer_raise(data, &buf, MP_BUFFER_READ);
    if (buf.len > sizeof(p->rx) - p->rx_len) {
        mp_raise_ValueError(MP_ERROR_TEXT("script rx full"));
    }
    if (buf.len > 0) {
        memcpy(p->rx + p->rx_len, buf.buf, buf.len);
        p->rx_len += (uint32_t)buf.len;
    }
    return MP_OBJ_NEW_SMALL_INT(buf.len);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zd_http_send_obj, zd_http_send);

// ---- wire and responder helpers --------------------------------------------

static mp_obj_t zd_wire_clear(void) {
    wire_clear();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zd_wire_clear_obj, zd_wire_clear);

static mp_obj_t zd_mdns_payloads(void) {
    mp_obj_t list = mp_obj_new_list(0, NULL);
    while (wire_count > 0) {
        struct frame f = wire[wire_head];
        wire_head = (wire_head + 1u) % WIRE_SLOTS;
        wire_count--;
        struct sent s;
        if (!parse_udp(&f, &s) || s.sport != 5353 || s.dport != 5353 || s.plen < 12) {
            continue;
        }
        mp_obj_list_append(list, mp_obj_new_bytes(s.payload, s.plen));
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zd_mdns_payloads_obj, zd_mdns_payloads);

static mp_obj_t zd_query(mp_obj_t name_in, mp_obj_t qtype_in) {
    const char *name = mp_obj_str_get_str(name_in);
    mp_int_t qtype = mp_obj_get_int(qtype_in);
    wire_clear();
    uint16_t n = dns_query(qbuf, name, (uint16_t)qtype);
    deliver_raw(qbuf, n);
    advance_time(1200);
    return zd_mdns_payloads();
}
static MP_DEFINE_CONST_FUN_OBJ_2(zd_query_obj, zd_query);

static mp_obj_t zd_inject(mp_obj_t payload_in) {
    mp_buffer_info_t buf;
    mp_get_buffer_raise(payload_in, &buf, MP_BUFFER_READ);
    deliver_raw(buf.buf, (uint16_t)buf.len);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_inject_obj, zd_inject);

static mp_obj_t zd_conflict(mp_obj_t name_in) {
    const char *name = mp_obj_str_get_str(name_in);
    static const uint8_t ip[4] = {10, 0, 0, 9};
    uint16_t n = dns_answer_a(qbuf, name, ip);
    deliver_raw(qbuf, n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_conflict_obj, zd_conflict);

static mp_obj_t zd_addr(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    uint32_t addr = (uint32_t)(mp_obj_get_int(args[0]) & 0xff) |
                    (uint32_t)(mp_obj_get_int(args[1]) & 0xff) << 8 |
                    (uint32_t)(mp_obj_get_int(args[2]) & 0xff) << 16 |
                    (uint32_t)(mp_obj_get_int(args[3]) & 0xff) << 24;
    set_netif_addr(addr);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zd_addr_obj, 4, 4, zd_addr);

static mp_obj_t zd_listener_kill(mp_obj_t port_in) {
    mp_int_t port = mp_obj_get_int(port_in);
    for (uint8_t i = 0; i < ZD_LISTENERS; i++) {
        if (mlisteners[i].used && mlisteners[i].info.port == (uint16_t)port) {
            mlisteners[i].info.state = ZN_TCP_LISTEN_ENDED;
        }
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_listener_kill_obj, zd_listener_kill);

static mp_obj_t zd_listener_port(mp_obj_t port_in) {
    mp_int_t port = mp_obj_get_int(port_in);
    for (uint8_t i = 0; i < ZD_LISTENERS; i++) {
        if (mlisteners[i].used && mlisteners[i].info.port == (uint16_t)port) {
            return mp_obj_new_int_from_uint(mlisteners[i].info.state);
        }
    }
    return MP_OBJ_NEW_SMALL_INT(-1);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zd_listener_port_obj, zd_listener_port);

static mp_obj_t zd_timeouts(void) {
    uint32_t n = 0;
    for (struct sys_timeo *t = *sys_timeouts_get_next_timeout(); t != NULL; t = t->next) {
        n++;
    }
    return mp_obj_new_int_from_uint(n);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zd_timeouts_obj, zd_timeouts);

static mp_obj_t zd_core_locked(void) {
    return mp_obj_new_int_from_uint(lwip_lock_depth);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zd_core_locked_obj, zd_core_locked);

static mp_obj_t zd_mutations(void) {
    uint32_t seen = 0, bad = 0;
    for (uint8_t i = 0; i < 8; i++) {
        seen += mut_seen[i];
        bad += mut_bad[i];
    }
    mp_obj_t items[2] = {mp_obj_new_int_from_uint(seen), mp_obj_new_int_from_uint(bad)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zd_mutations_obj, zd_mutations);

static const mp_rom_map_elem_t zdtest_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zdtest) },
    { MP_ROM_QSTR(MP_QSTR_reset), MP_ROM_PTR(&zd_reset_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch), MP_ROM_PTR(&zd_launch_obj) },
    { MP_ROM_QSTR(MP_QSTR_call), MP_ROM_PTR(&zd_call_obj) },
    { MP_ROM_QSTR(MP_QSTR_call_core), MP_ROM_PTR(&zd_call_core_obj) },
    { MP_ROM_QSTR(MP_QSTR_dispatch), MP_ROM_PTR(&zd_dispatch_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zd_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_owner_stopped), MP_ROM_PTR(&zd_owner_stopped_obj) },
    { MP_ROM_QSTR(MP_QSTR_publish), MP_ROM_PTR(&zd_publish_obj) },
    { MP_ROM_QSTR(MP_QSTR_epoch), MP_ROM_PTR(&zd_epoch_obj) },
    { MP_ROM_QSTR(MP_QSTR_netif_override), MP_ROM_PTR(&zd_netif_override_obj) },
    { MP_ROM_QSTR(MP_QSTR_vm_epoch), MP_ROM_PTR(&zd_vm_epoch_obj) },
    { MP_ROM_QSTR(MP_QSTR_step), MP_ROM_PTR(&zd_step_obj) },
    { MP_ROM_QSTR(MP_QSTR_step_from), MP_ROM_PTR(&zd_step_from_obj) },
    { MP_ROM_QSTR(MP_QSTR_advance), MP_ROM_PTR(&zd_advance_obj) },
    { MP_ROM_QSTR(MP_QSTR_pending), MP_ROM_PTR(&zd_pending_obj) },
    { MP_ROM_QSTR(MP_QSTR_offcore), MP_ROM_PTR(&zd_offcore_obj) },
    { MP_ROM_QSTR(MP_QSTR_locks), MP_ROM_PTR(&zd_locks_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zd_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_fail_append_after), MP_ROM_PTR(&zd_fail_append_after_obj) },
    { MP_ROM_QSTR(MP_QSTR_http_connect), MP_ROM_PTR(&zd_http_connect_obj) },
    { MP_ROM_QSTR(MP_QSTR_http_send), MP_ROM_PTR(&zd_http_send_obj) },
    { MP_ROM_QSTR(MP_QSTR_wire_clear), MP_ROM_PTR(&zd_wire_clear_obj) },
    { MP_ROM_QSTR(MP_QSTR_mdns_payloads), MP_ROM_PTR(&zd_mdns_payloads_obj) },
    { MP_ROM_QSTR(MP_QSTR_query), MP_ROM_PTR(&zd_query_obj) },
    { MP_ROM_QSTR(MP_QSTR_inject), MP_ROM_PTR(&zd_inject_obj) },
    { MP_ROM_QSTR(MP_QSTR_conflict), MP_ROM_PTR(&zd_conflict_obj) },
    { MP_ROM_QSTR(MP_QSTR_addr), MP_ROM_PTR(&zd_addr_obj) },
    { MP_ROM_QSTR(MP_QSTR_listener_kill), MP_ROM_PTR(&zd_listener_kill_obj) },
    { MP_ROM_QSTR(MP_QSTR_listener_state), MP_ROM_PTR(&zd_listener_port_obj) },
    { MP_ROM_QSTR(MP_QSTR_timeouts), MP_ROM_PTR(&zd_timeouts_obj) },
    { MP_ROM_QSTR(MP_QSTR_core_locked), MP_ROM_PTR(&zd_core_locked_obj) },
    { MP_ROM_QSTR(MP_QSTR_mutations), MP_ROM_PTR(&zd_mutations_obj) },
};
static MP_DEFINE_CONST_DICT(zdtest_module_globals, zdtest_module_globals_table);

const mp_obj_module_t zdtest_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zdtest_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zdtest, zdtest_module);

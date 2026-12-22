// SPDX-License-Identifier: Apache-2.0
//
// `_nhttest`: raw lwIP clients for the CTF11 HTTP transport test, and the two
// seams of znet_http_lwip.c. The clients run on the stack of `_nsvctest`,
// whose fake wire carries the segments of both ends. Everything they do holds
// the port lock, so a lock violation counted by `_nsvctest` is the
// transport's.

#include <string.h>

#include "py/obj.h"
#include "py/runtime.h"

#include "lwip/memp.h"
#include "lwip/priv/tcp_priv.h"
#include "lwip/tcp.h"

#include "cyw43.h"
#include "znet_http_lwip.h"
#include "znet_http_server.h"
#include "seams.h"

#define PEERS 12u
#define IN_MAX 70000u
#define FILL_MAX 24u

typedef struct {
    struct tcp_pcb *pcb;
    bool connected, fin, hold;
    err_t err;
    uint32_t in_len, owed;
    uint8_t in[IN_MAX];
} peer_t;

static peer_t peers[PEERS];
static struct tcp_pcb *filler[FILL_MAX];

// ---- the seams --------------------------------------------------------------

static int core;
MP_REGISTER_ROOT_POINTER(mp_obj_t nhttest_on_wait);

int nht_core(void) {
    return core;
}

// Core 1 waits: the test's callable plays core 0 for a moment. It may raise,
// which leaves the wait as the retirement of core 1 does.
void nht_relax(void) {
    mp_obj_t f = MP_STATE_VM(nhttest_on_wait);
    if (f == MP_OBJ_NULL) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("core 1 waits for nobody"));
    }
    int was = core;
    core = 0;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_call_function_0(f);
        nlr_pop();
        core = was;
    } else {
        core = was;
        nlr_jump(nlr.ret_val);
    }
}

static mp_obj_t t_core(mp_obj_t n, mp_obj_t f) {
    core = (int)mp_obj_get_int(n);
    MP_STATE_VM(nhttest_on_wait) = f == mp_const_none ? MP_OBJ_NULL : f;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_core_obj, t_core);

// ---- clients ----------------------------------------------------------------

static peer_t *peer(mp_obj_t i_in) {
    mp_int_t i = mp_obj_get_int(i_in);
    if (i < 0 || i >= (mp_int_t)PEERS) {
        mp_raise_ValueError(MP_ERROR_TEXT("peer"));
    }
    return &peers[i];
}

static err_t on_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)err;
    peer_t *c = arg;
    if (p == NULL) {
        c->fin = true;
        return ERR_OK;
    }
    if (c->in_len + p->tot_len > IN_MAX) {
        return ERR_MEM;
    }
    pbuf_copy_partial(p, c->in + c->in_len, p->tot_len, 0);
    c->in_len += p->tot_len;
    if (c->hold) {
        c->owed += p->tot_len; // the window stays shut
    } else {
        tcp_recved(pcb, p->tot_len);
    }
    pbuf_free(p);
    return ERR_OK;
}

static void on_err(void *arg, err_t err) {
    peer_t *c = arg;
    c->pcb = NULL;
    c->err = err;
}

static err_t on_connected(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)pcb;
    (void)err;
    ((peer_t *)arg)->connected = true;
    return ERR_OK;
}

static void drop(peer_t *c, bool abort) {
    if (c->pcb != NULL) {
        tcp_arg(c->pcb, NULL);
        tcp_recv(c->pcb, NULL);
        tcp_err(c->pcb, NULL);
        if (abort || tcp_close(c->pcb) != ERR_OK) {
            tcp_abort(c->pcb);
        }
        c->pcb = NULL;
    }
}

// connect(peer, port, hold): the netif's own address, so the wire returns it.
static mp_obj_t t_connect(mp_obj_t i, mp_obj_t port, mp_obj_t hold) {
    peer_t *c = peer(i);
    CYW43_THREAD_ENTER
    drop(c, true);
    memset(c, 0, sizeof *c);
    c->hold = mp_obj_is_true(hold);
    err_t err = ERR_MEM;
    c->pcb = tcp_new_ip_type(IPADDR_TYPE_V4);
    if (c->pcb != NULL) {
        tcp_arg(c->pcb, c);
        tcp_recv(c->pcb, on_recv);
        tcp_err(c->pcb, on_err);
        err = tcp_connect(c->pcb, netif_ip_addr4(&cyw43_state.netif[CYW43_ITF_STA]),
            (u16_t)mp_obj_get_int(port), on_connected);
        if (err != ERR_OK) {
            drop(c, true);
        }
    }
    CYW43_THREAD_EXIT
    return MP_OBJ_NEW_SMALL_INT(err);
}
static MP_DEFINE_CONST_FUN_OBJ_3(t_connect_obj, t_connect);

static mp_obj_t t_send(mp_obj_t i, mp_obj_t data) {
    peer_t *c = peer(i);
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    CYW43_THREAD_ENTER
    err_t err = c->pcb == NULL ? ERR_CONN : tcp_write(c->pcb, b.buf, (u16_t)b.len, TCP_WRITE_FLAG_COPY);
    if (err == ERR_OK) {
        tcp_output(c->pcb);
    }
    CYW43_THREAD_EXIT
    return MP_OBJ_NEW_SMALL_INT(err);
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_send_obj, t_send);

// Opens the window of a held client again.
static mp_obj_t t_release(mp_obj_t i) {
    peer_t *c = peer(i);
    CYW43_THREAD_ENTER
    c->hold = false;
    while (c->pcb != NULL && c->owed > 0) {
        u16_t n = c->owed > 0xffffu ? 0xffffu : (u16_t)c->owed;
        tcp_recved(c->pcb, n);
        c->owed -= n;
    }
    CYW43_THREAD_EXIT
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_release_obj, t_release);

// end(peer, how): 0 close, 1 abort, 2 close the sending side only.
static mp_obj_t t_end(mp_obj_t i, mp_obj_t how) {
    peer_t *c = peer(i);
    int h = (int)mp_obj_get_int(how);
    CYW43_THREAD_ENTER
    if (h == 2) {
        if (c->pcb != NULL) {
            (void)tcp_shutdown(c->pcb, 0, 1);
        }
    } else {
        drop(c, h == 1);
    }
    CYW43_THREAD_EXIT
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_end_obj, t_end);

static mp_obj_t t_received(mp_obj_t i) {
    peer_t *c = peer(i);
    return mp_obj_new_bytes(c->in, c->in_len);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_received_obj, t_received);

// (connected, the server closed its side, the lwIP error that ended it or 0)
static mp_obj_t t_state(mp_obj_t i) {
    peer_t *c = peer(i);
    mp_obj_t items[3] = {mp_obj_new_bool(c->connected), mp_obj_new_bool(c->fin), MP_OBJ_NEW_SMALL_INT(c->err)};
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_state_obj, t_state);

// Takes PCBs until only `spare` are left, or gives all back with -1.
static mp_obj_t t_spare_pcbs(mp_obj_t spare_in) {
    mp_int_t spare = mp_obj_get_int(spare_in);
    uint32_t n = 0;
    CYW43_THREAD_ENTER
    for (uint32_t i = 0; i < FILL_MAX; ++i) {
        if (filler[i] != NULL) {
            memp_free(MEMP_TCP_PCB, filler[i]);
            filler[i] = NULL;
        }
    }
    if (spare >= 0) {
        // memp directly: tcp_new() would evict a live connection.
        while (n < FILL_MAX && (filler[n] = memp_malloc(MEMP_TCP_PCB)) != NULL) {
            memset(filler[n], 0, sizeof *filler[n]);
            ++n;
        }
        for (mp_int_t k = 0; k < spare && n > 0; ++k) {
            memp_free(MEMP_TCP_PCB, filler[--n]);
            filler[n] = NULL;
        }
    }
    CYW43_THREAD_EXIT
    return MP_OBJ_NEW_SMALL_INT(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_spare_pcbs_obj, t_spare_pcbs);

static uint32_t count(struct tcp_pcb *p) {
    uint32_t n = 0;
    for (; p != NULL; p = p->next) {
        ++n;
    }
    return n;
}

// (listening PCBs, active PCBs, PCBs in TIME_WAIT)
static mp_obj_t t_pcbs(void) {
    CYW43_THREAD_ENTER
    uint32_t l = 0, a = count(tcp_active_pcbs), w = count(tcp_tw_pcbs);
    for (struct tcp_pcb_listen *p = tcp_listen_pcbs.listen_pcbs; p != NULL; p = p->next) {
        ++l;
    }
    CYW43_THREAD_EXIT
    mp_obj_t items[3] = {MP_OBJ_NEW_SMALL_INT(l), MP_OBJ_NEW_SMALL_INT(a), MP_OBJ_NEW_SMALL_INT(w)};
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_pcbs_obj, t_pcbs);

static mp_obj_t t_transport(void) {
    znhl_stats_t s = znhl_stats();
    mp_obj_t items[8] = {
        mp_obj_new_int_from_uint(s.opened), mp_obj_new_int_from_uint(s.refused),
        mp_obj_new_int_from_uint(s.remote), mp_obj_new_int_from_uint(s.withdrawn),
        mp_obj_new_int_from_uint(s.expired), mp_obj_new_int_from_uint(s.ended),
        mp_obj_new_int_from_uint(s.accepted), mp_obj_new_int_from_uint(s.full),
    };
    return mp_obj_new_tuple(8, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_transport_obj, t_transport);

// (servers opened, peers opened, peers closed, refused connections, bad
// transport results) of the binding.
static mp_obj_t t_binding(void) {
    znht_stats_t s = znht_stats();
    mp_obj_t items[5] = {
        mp_obj_new_int_from_uint(s.servers_open), mp_obj_new_int_from_uint(s.peers_open),
        mp_obj_new_int_from_uint(s.peers_closed), mp_obj_new_int_from_uint(s.refused),
        mp_obj_new_int_from_uint(s.bad_result),
    };
    return mp_obj_new_tuple(5, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_binding_obj, t_binding);

static const mp_rom_map_elem_t globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__nhttest)},
    {MP_ROM_QSTR(MP_QSTR_core), MP_ROM_PTR(&t_core_obj)},
    {MP_ROM_QSTR(MP_QSTR_connect), MP_ROM_PTR(&t_connect_obj)},
    {MP_ROM_QSTR(MP_QSTR_send), MP_ROM_PTR(&t_send_obj)},
    {MP_ROM_QSTR(MP_QSTR_release), MP_ROM_PTR(&t_release_obj)},
    {MP_ROM_QSTR(MP_QSTR_end), MP_ROM_PTR(&t_end_obj)},
    {MP_ROM_QSTR(MP_QSTR_received), MP_ROM_PTR(&t_received_obj)},
    {MP_ROM_QSTR(MP_QSTR_state), MP_ROM_PTR(&t_state_obj)},
    {MP_ROM_QSTR(MP_QSTR_spare_pcbs), MP_ROM_PTR(&t_spare_pcbs_obj)},
    {MP_ROM_QSTR(MP_QSTR_pcbs), MP_ROM_PTR(&t_pcbs_obj)},
    {MP_ROM_QSTR(MP_QSTR_transport), MP_ROM_PTR(&t_transport_obj)},
    {MP_ROM_QSTR(MP_QSTR_binding), MP_ROM_PTR(&t_binding_obj)},
};
static MP_DEFINE_CONST_DICT(globals, globals_table);

const mp_obj_module_t nhttest_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&globals,
};
MP_REGISTER_MODULE(MP_QSTR__nhttest, nhttest_module);

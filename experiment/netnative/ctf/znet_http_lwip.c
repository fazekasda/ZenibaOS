// SPDX-License-Identifier: Apache-2.0
//
// The production transport of the HTTP server binding (task CTF11). See
// znet_http_lwip.h for the cores, the mailbox, the interface rule and the
// tokens.

#include "znet_http_lwip.h"

#include <stdatomic.h>
#include <string.h>

#include "py/mphal.h"

#include "cyw43.h"
#include "pico/multicore.h"

#include "../net/tcp_listen.h"
#include "../net/tcp_tx.h"
#include "zeniba_net_life.h"
#include "znet_http_server.h"

#define CLOSE_MS 1000u

// Host tests replace both: the core a call claims to run on, and what the
// waiting core does between two reads of the mailbox.
#ifndef ZNHL_CORE
#define ZNHL_CORE() get_core_num()
#endif
#ifndef ZNHL_RELAX
#define ZNHL_RELAX() __asm__ volatile("" ::: "memory")
#endif

_Static_assert(ZNHL_LISTENERS == ZNHT_MAX_SERVERS, "one listener per server");
_Static_assert(ZNHL_CONNS == ZNHT_MAX_PEERS + 1u, "one connection more than peers");
_Static_assert(ZNHL_RX_FIRST + ZNHL_CONNS <= ZN_TCP_RX_INDICES, "streams fit the receive table");

typedef struct {
    uint32_t token; // 0 when free
    zn_identity_t id;
} listener_t;

typedef struct {
    uint32_t token; // 0 when free
    zn_identity_t id;
    zn_tcp_tx_t tx;
} conn_t;

enum { IDLE = 0, POSTED, TAKEN, DONE };

static struct {
    bool running;
    znhl_port_t port;
    uint32_t epoch, address;
    uint32_t counter;
    zn_tcp_listen_t listen;
    listener_t listeners[ZNHL_LISTENERS];
    conn_t conns[ZNHL_CONNS];
    znhl_stats_t stats;
} T;

static struct {
    _Atomic uint32_t state;
    // Core 1 writes port before POSTED; core 0 writes the rest before DONE.
    uint16_t port;
    int32_t rc;
    uint32_t listener;
    uint32_t done_ms;
    _Atomic uint32_t withdrawn; // core 1's count
} M;

static bool move(uint32_t from, uint32_t to) {
    return atomic_compare_exchange_strong(&M.state, &from, to);
}

static uint32_t new_token(uint32_t place) {
    T.counter = (T.counter + 1u) & 0xffffffu;
    if (T.counter == 0) {
        T.counter = 1;
    }
    return T.counter << 8 | place;
}

static listener_t *listener_of(uint32_t token) {
    uint32_t i = token & 0xffu;
    return token != 0 && i < ZNHL_LISTENERS && T.listeners[i].token == token ? &T.listeners[i] : NULL;
}

static conn_t *conn_of(uint32_t token) {
    uint32_t i = token & 0xffu;
    return token != 0 && i < ZNHL_CONNS && T.conns[i].token == token ? &T.conns[i] : NULL;
}

static void signal_none(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
}

// ---- the transport table, core 0 --------------------------------------------

static int32_t open_here(uint16_t port, uint32_t *out) {
    int32_t rc = ZNHT_T_IO;
    if (T.running && T.address != 0) {
        rc = ZNHT_T_NOMEM;
        for (uint32_t i = 0; i < ZNHL_LISTENERS; ++i) {
            listener_t *l = &T.listeners[i];
            if (l->token != 0) {
                continue;
            }
            l->id = T.port.identity(i);
            CYW43_THREAD_ENTER
            zn_status_t st = zn_tcp_listen_open(&T.listen, &l->id, T.epoch, T.address, port,
                ZN_TCP_LISTEN_BACKLOG_MAX);
            CYW43_THREAD_EXIT
            if (st == ZN_STATUS_OK) {
                l->token = new_token(i);
                *out = l->token;
                T.stats.opened++;
                return 0;
            }
            rc = st == ZN_STATUS_BUSY ? ZNHT_T_BUSY : st == ZN_STATUS_NO_SPACE ? ZNHT_T_NOMEM : ZNHT_T_IO;
            break;
        }
    }
    T.stats.refused++;
    return rc;
}

static void t_listen_close(void *ctx, uint32_t token) {
    (void)ctx;
    listener_t *l = listener_of(token);
    if (l == NULL) {
        return;
    }
    CYW43_THREAD_ENTER
    (void)zn_tcp_listen_close(&T.listen, &l->id);
    CYW43_THREAD_EXIT
    l->token = 0;
}

static int32_t t_accept(void *ctx, uint32_t token, uint32_t *out) {
    (void)ctx;
    listener_t *l = listener_of(token);
    if (l == NULL) {
        return ZNHT_T_IO;
    }
    uint32_t i = 0;
    while (i < ZNHL_CONNS && T.conns[i].token != 0) {
        ++i;
    }
    if (i == ZNHL_CONNS) {
        T.stats.full++;
        return 1; // it stays queued
    }
    conn_t *c = &T.conns[i];
    c->id = T.port.identity(ZNHL_RX_FIRST + i);
    CYW43_THREAD_ENTER
    // Under the same lock as the adoption: a sent or poll callback of the
    // stream finds its record ready.
    zn_tcp_tx_init(&c->tx);
    zn_status_t st = zn_tcp_listen_accept(&T.listen, &l->id, T.port.rx, &c->id);
    CYW43_THREAD_EXIT
    if (st == ZN_STATUS_WOULD_BLOCK) {
        return 1;
    }
    if (st != ZN_STATUS_OK) {
        return ZNHT_T_IO;
    }
    c->token = new_token(i);
    *out = c->token;
    T.stats.accepted++;
    return 0;
}

static int32_t t_recv(void *ctx, uint32_t token, void *buf, uint32_t cap) {
    (void)ctx;
    conn_t *c = conn_of(token);
    if (c == NULL) {
        return ZNHT_T_IO;
    }
    size_t n = 0;
    CYW43_THREAD_ENTER
    zn_status_t st = zn_tcp_rx_read(T.port.rx, &c->id, buf, cap, &n);
    CYW43_THREAD_EXIT
    if (st == ZN_STATUS_OK) {
        return (int32_t)n;
    }
    return st == ZN_STATUS_WOULD_BLOCK ? ZNHT_T_WOULD_BLOCK : ZNHT_T_IO;
}

static int32_t t_send(void *ctx, uint32_t token, const void *buf, uint32_t len) {
    (void)ctx;
    conn_t *c = conn_of(token);
    if (c == NULL) {
        return ZNHT_T_IO;
    }
    uint32_t n = 0;
    CYW43_THREAD_ENTER
    // NULL once the stream was lost or ended; the write then says CLOSED.
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(T.port.rx, &c->id);
    zn_status_t st = zn_tcp_tx_write(&c->tx, pcb, buf, len, &n);
    CYW43_THREAD_EXIT
    if (st == ZN_STATUS_OK) {
        return (int32_t)n;
    }
    return st == ZN_STATUS_WOULD_BLOCK ? ZNHT_T_WOULD_BLOCK : ZNHT_T_IO;
}

static void t_close(void *ctx, uint32_t token) {
    (void)ctx;
    conn_t *c = conn_of(token);
    if (c == NULL) {
        return;
    }
    CYW43_THREAD_ENTER
    (void)zn_tcp_close_stream(T.port.close, T.port.rx, &c->id, mp_hal_ticks_ms(), CLOSE_MS);
    CYW43_THREAD_EXIT
    c->token = 0;
}

// ---- listen_open from either core -------------------------------------------

static int32_t t_listen_open(void *ctx, uint8_t slot, uint32_t generation, uint16_t port, uint32_t *out) {
    (void)ctx;
    (void)slot;
    (void)generation;
    if (ZNHL_CORE() == 0) {
        return open_here(port, out);
    }
    // Core 1 is the only poster. A place that is not idle holds an answer
    // left by a retired thread; core 0 clears it.
    if (atomic_load(&M.state) != IDLE) {
        return ZNHT_T_IO;
    }
    M.port = port;
    atomic_store(&M.state, POSTED);
    uint32_t start = mp_hal_ticks_ms();
    for (;;) {
        uint32_t state = atomic_load(&M.state);
        if (state == DONE) {
            int32_t rc = M.rc;
            uint32_t listener = M.listener;
            // Core 0 may have given up on this answer just now; then it
            // closed the listener.
            if (!move(DONE, IDLE)) {
                return ZNHT_T_IO;
            }
            *out = listener;
            return rc;
        }
        if (state == IDLE) {
            return ZNHT_T_IO; // the service stopped
        }
        // TAKEN needs no bound: core 0 is inside one lwIP call.
        if (state == POSTED && (uint32_t)(mp_hal_ticks_ms() - start) >= ZNHL_WAIT_MS &&
            move(POSTED, IDLE)) {
            atomic_fetch_add(&M.withdrawn, 1);
            return ZNHT_T_IO;
        }
        ZNHL_RELAX();
    }
}

static void serve_mailbox(uint32_t now) {
    if (atomic_load(&M.state) == DONE && (uint32_t)(now - M.done_ms) >= ZNHL_WAIT_MS) {
        uint32_t listener = M.rc == 0 ? M.listener : 0;
        if (move(DONE, IDLE)) {
            t_listen_close(NULL, listener);
            T.stats.expired++;
        }
    }
    if (!move(POSTED, TAKEN)) {
        return;
    }
    M.listener = 0;
    M.rc = open_here(M.port, &M.listener);
    M.done_ms = now;
    T.stats.remote++;
    atomic_store(&M.state, DONE);
}

static const znht_transport_t transport = {
    t_listen_open, t_listen_close, t_accept, t_recv, t_send, t_close,
};

// ---- the service's calls ----------------------------------------------------

void znhl_start(const znhl_port_t *port) {
    // The token counter goes on, so a close still queued from an earlier run
    // of the service names nothing of this one.
    uint32_t counter = T.counter;
    memset(&T, 0, sizeof T);
    T.counter = counter;
    T.port = *port;
    (void)zn_tcp_listen_init(&T.listen, signal_none, NULL);
    T.running = true;
    znht_reset();
    znht_bind(&transport, NULL);
}

void znhl_stop(uint32_t now) {
    if (!T.running) {
        return;
    }
    // The binding marks everything closed; its step then runs the closes
    // through the table above, while it is still bound.
    znht_shutdown();
    znht_step(now);
    znht_bind(NULL, NULL);
    T.running = false;
    // A request core 0 has not taken is refused. An answer not collected
    // names a listener that ends with the table below.
    (void)move(POSTED, IDLE);
    (void)move(DONE, IDLE);
    CYW43_THREAD_ENTER
    for (uint32_t i = 0; i < ZNHL_CONNS; ++i) {
        if (T.conns[i].token != 0) {
            (void)zn_tcp_close_abort(T.port.close, T.port.rx, &T.conns[i].id);
            T.conns[i].token = 0;
        }
    }
    (void)zn_tcp_listen_reset(&T.listen, znl_epoch() + 1u);
    CYW43_THREAD_EXIT
    for (uint32_t i = 0; i < ZNHL_LISTENERS; ++i) {
        T.listeners[i].token = 0;
    }
}

void znhl_interface(uint32_t epoch, uint32_t address) {
    if (!T.running) {
        return;
    }
    T.address = address;
    if (T.epoch == epoch) {
        return;
    }
    T.epoch = epoch;
    CYW43_THREAD_ENTER
    T.stats.ended += zn_tcp_listen_interface(&T.listen, epoch);
    CYW43_THREAD_EXIT
}

void znhl_step(uint32_t now) {
    if (!T.running) {
        return;
    }
    znht_step(now);
    // After the step, which ran the listener closes: a port the guest closed
    // and opens again is free.
    serve_mailbox(now);
}

uint32_t znhl_tx_sent(uint16_t index, struct tcp_pcb *pcb, uint16_t len) {
    uint32_t i = (uint32_t)index - ZNHL_RX_FIRST;
    return i < ZNHL_CONNS ? zn_tcp_tx_sent(&T.conns[i].tx, pcb, len) : 0;
}

uint32_t znhl_tx_poll(uint16_t index, struct tcp_pcb *pcb) {
    uint32_t i = (uint32_t)index - ZNHL_RX_FIRST;
    return i < ZNHL_CONNS ? zn_tcp_tx_poll(&T.conns[i].tx, pcb) : 0;
}

znhl_stats_t znhl_stats(void) {
    znhl_stats_t s = T.stats;
    s.withdrawn = atomic_load(&M.withdrawn);
    return s;
}

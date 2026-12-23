// SPDX-License-Identifier: Apache-2.0
//
// The production transport of the HTTP server binding (task CTF11). See
// znet_http_lwip.h for the cores, the mailbox, the interface rule and the
// tokens.

#include "znet_http_lwip.h"

#include <stdatomic.h>
#include <string.h>

#include "py/mphal.h"

#include "lwip/priv/tcp_priv.h" // tcp_active_pcbs

#include "cyw43.h"
#include "pico/multicore.h"

#include "../net/tcp_listen.h"
#include "../net/tcp_tx.h"
#include "zeniba_net_life.h"
#include "znet_http_server.h"

// How long the close table retries a close that lwIP refused.
#define REFUSED_CLOSE_MS 1000u

// Host tests replace these: the core a call claims to run on, what the
// waiting core does between two reads of the mailbox, and what happens
// between its reading an answer and taking it.
#ifndef ZNHL_CORE
#define ZNHL_CORE() get_core_num()
#endif
#ifndef ZNHL_RELAX
#define ZNHL_RELAX() __asm__ volatile("" ::: "memory")
#endif

#ifndef ZNHL_BEFORE_COLLECT
#define ZNHL_BEFORE_COLLECT() ((void)0)
#endif

_Static_assert(ZNHL_LISTENERS == ZNHT_MAX_SERVERS, "one listener per server");
_Static_assert(ZNHL_CONNS == ZNHT_MAX_PEERS + 1u,
               "one place for a closing connection beside the peers");
_Static_assert(ZNHL_RX_FIRST + ZNHL_CONNS <= ZN_TCP_RX_INDICES, "streams fit the receive table");
// The idle limits of session.rs are 15 s too; the host test covers those.
_Static_assert(ZN_TCP_LISTEN_WAIT_MS >= ZNHL_STALL_MS + 5000u,
               "a client behind stalled ones waits long enough for a place");

typedef struct {
    uint32_t token; // 0 when free
    uint16_t port;
    zn_identity_t id;
} listener_t;

// A place keeps its connection until lwIP is rid of it, not only until the
// binding closed it.
enum {
    FREE = 0,
    LIVE,     // the binding's
    DRAINING, // closed by the binding; sent bytes wait for their ACK
    ENDING,   // tcp_close() done; the PCB is lwIP's and only looked up
};

typedef struct {
    uint32_t token; // the binding's name for it while LIVE, else 0
    uint8_t phase;
    bool refused; // lwIP took no byte at the last send, with none on its way
    uint16_t mss; // the PCB's at the accept
    zn_identity_t id;
    zn_tcp_tx_t tx;
    uint32_t mark_ms;    // the last progress
    uint32_t mark_acked; // tx.acked then
    uint32_t goal;       // what tx.acked must grow by for the next one
    uint32_t close_ms;   // when the binding closed it
    struct tcp_pcb *pcb; // ENDING only; compared, never followed unseen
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

// ---- the deadlines of a connection, core 0 with the port lock held ----------

// The clock is read under the lock. The caller's step time can be older than
// a mark set by a callback since.
static void mark(conn_t *c) {
    c->mark_ms = mp_hal_ticks_ms();
    c->mark_acked = c->tx.acked;
    c->goal = LWIP_MIN(c->tx.in_flight, ZNHL_PROGRESS);
}

static bool since(uint32_t start, uint32_t ms) {
    return (uint32_t)(mp_hal_ticks_ms() - start) >= ms;
}

static bool stalled(const conn_t *c) {
    return (c->tx.in_flight > 0 || c->refused) && since(c->mark_ms, ZNHL_STALL_MS);
}

// lwIP restarts its own limit of a half-open connection with every segment of
// the peer. Its poll timer goes on, so that one ends it.
static err_t half_open_late(void *arg, struct tcp_pcb *pcb) {
    (void)arg;
    if (pcb->state != SYN_RCVD) {
        // Not reached: the listener replaces this handler when it queues.
        return ERR_OK;
    }
    T.stats.half_open++;
    tcp_abort(pcb);
    return ERR_ABRT;
}

static void watch_half_open(void) {
    for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
        for (uint32_t i = 0; p->state == SYN_RCVD && p->poll == NULL && i < ZNHL_LISTENERS; ++i) {
            if (T.listeners[i].token != 0 && T.listeners[i].port == p->local_port) {
                tcp_poll(p, half_open_late, ZNHL_HANDSHAKE_MS / TCP_SLOW_INTERVAL);
            }
        }
    }
}

// Nobody reads a closed connection. Its pbufs go back to the pool that all
// connections share, and the window stays open.
static void discard(const conn_t *c) {
    uint8_t buf[128];
    size_t n;
    do {
        n = 0;
        (void)zn_tcp_rx_read(T.port.rx, &c->id, buf, sizeof buf, &n);
    } while (n > 0);
}

// The PCB of an ENDING place while lwIP still has it on the active list. In
// TIME_WAIT it counts as gone: lwIP takes that PCB back when it needs one. A
// new connection can reuse the memory, but not with this argument and closed.
static struct tcp_pcb *ending_pcb(const conn_t *c) {
    for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
        if (p == c->pcb) {
            return p->callback_arg == c && (p->flags & TF_RXCLOSED) != 0 ? p : NULL;
        }
    }
    return NULL;
}

static void cut(conn_t *c) {
    if (c->phase == ENDING) {
        struct tcp_pcb *pcb = ending_pcb(c);
        if (pcb != NULL) {
            tcp_arg(pcb, NULL);
            tcp_abort(pcb);
        }
    } else if (c->phase != FREE) {
        (void)zn_tcp_close_abort(T.port.close, T.port.rx, &c->id);
    }
    c->token = 0;
    c->phase = FREE;
}

// Puts the MSS of the accept back. lwIP takes the option from every segment,
// also from one that it then drops for its sequence number, so anybody who
// knows the ports can send it. tcp_write() expects that no queued segment is
// longer than the MSS, and the peer accepts none longer than it first said.
// lwIP also makes the MSS its congestion window before it repeats lost bytes.
// With a tiny one no queued segment fits, so that is put right too.
static void keep_mss(const conn_t *c, struct tcp_pcb *pcb) {
    if (pcb == NULL) {
        return;
    }
    if (pcb->mss != c->mss) {
        T.stats.remss++;
        pcb->mss = c->mss;
    }
    if (pcb->cwnd < c->mss) {
        pcb->cwnd = c->mss;
        (void)tcp_output(pcb);
    }
}

// One turn of a place: its deadlines, and the close once the binding is done
// with it.
static void turn(conn_t *c) {
    bool late = since(c->close_ms, ZNHL_CLOSE_MS);
    if (c->phase == LIVE || c->phase == DRAINING) {
        // Each step too: lwIP also sizes what it sends again with it.
        keep_mss(c, zn_tcp_rx_pcb(T.port.rx, &c->id));
    }
    if (c->phase == LIVE) {
        if (stalled(c)) {
            T.stats.stalled++;
            cut(c); // the binding learns it from its next call
        }
    } else if (c->phase == DRAINING) {
        // Without a reply, unread bytes make lwIP reset the connection at once.
        if (c->tx.accepted > 0) {
            discard(c);
        }
        struct tcp_pcb *pcb = zn_tcp_rx_pcb(T.port.rx, &c->id);
        if (pcb != NULL && c->tx.in_flight > 0) {
            if (late || stalled(c)) {
                T.stats.cut++;
                cut(c);
            }
            return;
        }
        // Everything arrived, or the connection is gone.
        uint32_t closed = T.port.close->closed;
        (void)zn_tcp_close_stream(T.port.close, T.port.rx, &c->id, mp_hal_ticks_ms(), REFUSED_CLOSE_MS);
        c->phase = FREE;
        if (pcb == NULL || T.port.close->closed == closed) {
            // A refused close is the close table's. lwIP 2.2.1 refuses none:
            // it keeps a FIN that it has no memory for and says ERR_OK.
            return;
        }
        for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
            if (p == pcb) {
                tcp_arg(p, c);
                c->pcb = p;
                c->phase = ENDING;
                mark(c);
            }
        }
    } else if (c->phase == ENDING) {
        if (ending_pcb(c) == NULL) {
            c->phase = FREE;
        } else if (late || since(c->mark_ms, ZNHL_STALL_MS)) {
            T.stats.cut++;
            cut(c);
        }
    }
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
                l->port = port;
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
    while (i < ZNHL_CONNS && T.conns[i].phase != FREE) {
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
    c->refused = false;
    zn_status_t st = zn_tcp_listen_accept(&T.listen, &l->id, T.port.rx, &c->id);
    struct tcp_pcb *pcb = st == ZN_STATUS_OK ? zn_tcp_rx_pcb(T.port.rx, &c->id) : NULL;
    if (pcb != NULL) {
        // tcp_write() cuts segments of this size.
        if (LWIP_MIN(pcb->mss, pcb->snd_wnd_max / 2) < ZNHL_SEGMENT_MIN) {
            T.stats.small++;
            (void)zn_tcp_close_abort(T.port.close, T.port.rx, &c->id);
            st = ZN_STATUS_WOULD_BLOCK; // the next one gets its turn in the next step
        } else {
            c->mss = pcb->mss;
            tcp_nagle_disable(pcb);
        }
    }
    CYW43_THREAD_EXIT
    if (st == ZN_STATUS_WOULD_BLOCK) {
        return 1;
    }
    if (st != ZN_STATUS_OK) {
        return ZNHT_T_IO;
    }
    c->token = new_token(i);
    c->phase = LIVE;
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
    zn_status_t st;
    keep_mss(c, pcb);
    if (pcb != NULL && (c->tx.in_flight >= ZNHL_SEND_MAX || tcp_sndqueuelen(pcb) >= ZNHL_QUEUE_MAX)) {
        st = ZN_STATUS_WOULD_BLOCK;
    } else {
        bool first = c->tx.in_flight == 0;
        uint32_t room = ZNHL_SEND_MAX - c->tx.in_flight;
        st = zn_tcp_tx_write(&c->tx, pcb, buf, len < room ? len : room, &n);
        // A refused write leaves nothing that a peer could acknowledge. The
        // clock then runs from the first refusal, not from the last.
        bool nothing = first && st == ZN_STATUS_WOULD_BLOCK;
        if (first && !(nothing && c->refused)) {
            mark(c);
        }
        c->refused = nothing;
    }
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
    c->token = 0;
    CYW43_THREAD_ENTER
    c->phase = DRAINING;
    c->close_ms = mp_hal_ticks_ms();
    turn(c);
    CYW43_THREAD_EXIT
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
    // that core 1 was stopped before collecting; core 0 clears it.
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
            ZNHL_BEFORE_COLLECT();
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
        cut(&T.conns[i]);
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
    // Nobody can answer a close of the old link. The service ended the LIVE
    // ones, and the binding finds that out by itself.
    for (uint32_t i = 0; i < ZNHL_CONNS; ++i) {
        if (T.conns[i].phase != LIVE) {
            cut(&T.conns[i]);
        }
    }
    CYW43_THREAD_EXIT
}

void znhl_step(uint32_t now) {
    if (!T.running) {
        return;
    }
    CYW43_THREAD_ENTER
    for (uint32_t i = 0; i < ZNHL_CONNS; ++i) {
        turn(&T.conns[i]);
    }
    watch_half_open();
    CYW43_THREAD_EXIT
    znht_step(now);
    // After the step, which ran the listener closes: a port the guest closed
    // and opens again is free.
    serve_mailbox(now);
}

uint32_t znhl_tx_sent(uint16_t index, struct tcp_pcb *pcb, uint16_t len) {
    uint32_t i = (uint32_t)index - ZNHL_RX_FIRST;
    if (i >= ZNHL_CONNS) {
        return 0;
    }
    conn_t *c = &T.conns[i];
    uint32_t wake = zn_tcp_tx_sent(&c->tx, pcb, len);
    if (c->tx.acked - c->mark_acked >= c->goal) {
        mark(c);
    }
    return wake;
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

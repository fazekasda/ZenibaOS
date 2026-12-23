/* N33: host tests for firmware/net/tcp_close.c over the pinned raw lwIP
 * core, with tcp_connect.c (N30) making the connections, tcp_rx.c (N31)
 * owning the open streams and tcp_tx.c (N32) writing to them.
 *
 * The fakes follow the N31 harness: a clock only the test advances,
 * starting below the u32 wrap; an IP-layer netif whose output goes to a
 * wire queue that the test loops back into the same stack; and mem_malloc
 * and memp_malloc wrapped at link time so a case can fail chosen
 * allocations and every case checks for leaks. The peer is a listener on
 * the same stack that records the bytes, the FIN and the reset it sees.
 *
 * Release once and no use after release. The memp wrappers keep the set of
 * live TCP PCBs: freeing one that is not live counts as a double release.
 * Under AddressSanitizer a freed PCB is poisoned (all but lwIP's free-list
 * link) until lwIP hands it out again, so any read or write of a released
 * PCB stops the run. tcp_close is wrapped too, so a case can make lwIP
 * refuse a close: the pinned lwIP returns ERR_OK for an established
 * stream even when its FIN cannot be allocated.
 *
 * The deadline of a closed connection (K06): the peer is silent, holds its
 * window closed, or takes a little now and then, and zn_tcp_close_poll()
 * runs every 100 ms as the service's step does.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "tcp close host tests: ok".
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/mem.h"
#include "lwip/memp.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/priv/tcp_priv.h"
#include "lwip/tcp.h"
#include "lwip/timeouts.h"

#include "tcp_close.h"
#include "tcp_connect.h"
#include "tcp_rx.h"
#include "tcp_tx.h"

#if defined(__SANITIZE_ADDRESS__)
#include <sanitizer/asan_interface.h>
#define POISON(p, n) ASAN_POISON_MEMORY_REGION(p, n)
#define UNPOISON(p, n) ASAN_UNPOISON_MEMORY_REGION(p, n)
#else
#define POISON(p, n) ((void)(p), (void)(n))
#define UNPOISON(p, n) ((void)(p), (void)(n))
#endif

static int failures;
static const char *current;

#define CHECK(cond)                                                          \
    do {                                                                     \
        if (!(cond)) {                                                       \
            printf("FAIL %s: %s (line %d)\n", current, #cond, __LINE__);     \
            failures++;                                                      \
            return;                                                          \
        }                                                                    \
    } while (0)

/* ---- fakes -------------------------------------------------------------- */

static uint32_t rand_state = 1;
unsigned int harness_rand(void) {
    rand_state = rand_state * 1103515245u + 12345u;
    return rand_state >> 8;
}

#define CLOCK_START 0xfffff000u
static uint32_t now_ms = CLOCK_START;
u32_t sys_now(void) { return now_ms; }

void *__real_mem_malloc(mem_size_t size);
void __real_mem_free(void *mem);
void *__real_memp_malloc(memp_t type);
void __real_memp_free(memp_t type, void *mem);

static uint32_t alloc_calls, fail_at, fail_len = 1, alloc_refused;
static int32_t live_heap, live_pool, live_tcp, live_pbuf_pool;

static bool alloc_fails(void) {
    alloc_calls++;
    if (fail_at != 0 && alloc_calls >= fail_at && alloc_calls - fail_at < fail_len) {
        alloc_refused++;
        return true;
    }
    return false;
}

void *__wrap_mem_malloc(mem_size_t size) {
    if (alloc_fails())
        return NULL;
    void *p = __real_mem_malloc(size);
    if (p != NULL)
        live_heap++;
    return p;
}

void __wrap_mem_free(void *mem) {
    if (mem != NULL)
        live_heap--;
    __real_mem_free(mem);
}

/* Live TCP PCBs, to catch a second release of the same PCB. */
#define LIVE_PCBS 16
static void *live_pcbs[LIVE_PCBS];
static uint32_t double_release;

static void pcb_track(void *p, bool add) {
    for (unsigned i = 0; i < LIVE_PCBS; i++) {
        if (add ? live_pcbs[i] == NULL : live_pcbs[i] == p) {
            live_pcbs[i] = add ? p : NULL;
            return;
        }
    }
    if (!add)
        double_release++;
}

/* Poison a free PCB except the free-list link lwIP keeps at its start. */
#define LINK sizeof(void *)

void *__wrap_memp_malloc(memp_t type) {
    if (type != MEMP_SYS_TIMEOUT && alloc_fails())
        return NULL;
    void *p = __real_memp_malloc(type);
    if (p != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool++;
    if (p != NULL && type == MEMP_TCP_PCB) {
        UNPOISON((char *)p + LINK, sizeof(struct tcp_pcb) - LINK);
        live_tcp++;
        pcb_track(p, true);
    }
    if (p != NULL && type == MEMP_PBUF_POOL)
        live_pbuf_pool++;
    return p;
}

void __wrap_memp_free(memp_t type, void *mem) {
    if (mem != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool--;
    if (mem != NULL && type == MEMP_TCP_PCB) {
        live_tcp--;
        pcb_track(mem, false);
    }
    if (mem != NULL && type == MEMP_PBUF_POOL)
        live_pbuf_pool--;
    __real_memp_free(type, mem);
    if (mem != NULL && type == MEMP_TCP_PCB)
        POISON((char *)mem + LINK, sizeof(struct tcp_pcb) - LINK);
}

/* tcp_close refused while refuse_close > 0, without calling lwIP. */
err_t __real_tcp_close(struct tcp_pcb *pcb);
static uint32_t refuse_close, close_calls;
static struct tcp_pcb *refuse_pcb; /* only this PCB is refused */
err_t __wrap_tcp_close(struct tcp_pcb *pcb) {
    close_calls++;
    if (refuse_close > 0 && pcb == refuse_pcb) {
        refuse_close--;
        return ERR_MEM;
    }
    return __real_tcp_close(pcb);
}

#define WIRE_SLOTS 64
#define FRAME_MAX 1600
struct frame {
    uint16_t len;
    uint8_t data[FRAME_MAX];
};
static struct netif nif;
static struct frame wire[WIRE_SLOTS];
static unsigned wire_head, wire_count;
static bool drop_tx;
static unsigned split_first, split_piece; /* 0: one pbuf per frame */
static unsigned dropped_rx;               /* frames the pbuf pool could not hold */

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    if (drop_tx || wire_count == WIRE_SLOTS || p->tot_len > FRAME_MAX)
        return ERR_OK;
    struct frame *f = &wire[(wire_head + wire_count) % WIRE_SLOTS];
    f->len = (uint16_t)pbuf_copy_partial(p, f->data, p->tot_len, 0);
    wire_count++;
    return ERR_OK;
}

static err_t fake_init(struct netif *n) {
    n->name[0] = 'h';
    n->name[1] = 't';
    n->output = fake_output;
    n->mtu = 1500;
    return ERR_OK;
}

/* A frame as one pool pbuf, or as a chain: split_first bytes (the headers
 * and a little data), then split_piece bytes per pbuf. */
static struct pbuf *frame_pbuf(const struct frame *f) {
    if (split_first == 0 || f->len <= split_first) {
        struct pbuf *p = pbuf_alloc(PBUF_RAW, f->len, PBUF_POOL);
        if (p != NULL)
            pbuf_take(p, f->data, f->len);
        return p;
    }
    struct pbuf *head = pbuf_alloc(PBUF_RAW, (u16_t)split_first, PBUF_POOL);
    if (head == NULL)
        return NULL;
    for (unsigned off = split_first; off < f->len; off += split_piece) {
        unsigned n = f->len - off < split_piece ? f->len - off : split_piece;
        struct pbuf *q = pbuf_alloc(PBUF_RAW, (u16_t)n, PBUF_POOL);
        if (q == NULL) {
            pbuf_free(head);
            return NULL;
        }
        /* pbuf_alloc may itself chain; keep each piece one pbuf. */
        if (q->next != NULL) {
            pbuf_free(q);
            pbuf_free(head);
            return NULL;
        }
        pbuf_cat(head, q);
    }
    pbuf_take(head, f->data, f->len);
    return head;
}

static void deliver(struct frame *f) {
    struct pbuf *p = frame_pbuf(f);
    if (p == NULL) {
        dropped_rx++;
        return;
    }
    if (nif.input(p, &nif) != ERR_OK)
        pbuf_free(p);
}

static void pump(void) {
    unsigned guard = 0;
    while (wire_count > 0 && guard++ < 10000) {
        struct frame *f = &wire[wire_head];
        wire_head = (wire_head + 1) % WIRE_SLOTS;
        wire_count--;
        deliver(f);
    }
}

static void advance(uint32_t ms, bool loop_wire) {
    for (uint32_t i = 0; i < ms; i++) {
        now_ms++;
        sys_check_timeouts();
        if (loop_wire)
            pump();
    }
}

/* ---- the peer: a listener on the same stack ---------------------------- */

#define HOST_ADDR PP_HTONL(LWIP_MAKEU32(10, 0, 0, 1))
#define PORT_OPEN 80
#define PEERS 4

static struct tcp_pcb *listener;
static struct {
    struct tcp_pcb *pcb;
    uint32_t got;    /* bytes received, checked against the pattern */
    bool bad;        /* a byte did not match */
    bool fin;        /* saw the FIN */
    bool data_after_fin;
    int8_t err;      /* err callback code, 0 if none */
    bool close_on_fin;
    bool hold;       /* take no byte: the window closes */
    uint32_t held;   /* bytes not yet credited */
} peer[PEERS];
static int last_peer = -1;

static uint8_t pattern(uint32_t pos) { return (uint8_t)(pos * 7u + (pos >> 8) * 13u + 1u); }

static void peer_forget(struct tcp_pcb *pcb) {
    tcp_arg(pcb, NULL);
    tcp_err(pcb, NULL);
    tcp_recv(pcb, NULL);
}

static void peer_err(void *arg, err_t err) {
    int i = (int)(uintptr_t)arg;
    peer[i].pcb = NULL;
    peer[i].err = (int8_t)err;
}

static err_t peer_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)err;
    int i = (int)(uintptr_t)arg;
    if (p == NULL) {
        peer[i].fin = true;
        if (peer[i].close_on_fin) {
            peer_forget(pcb);
            peer[i].pcb = NULL;
            if (tcp_close(pcb) != ERR_OK) {
                tcp_abort(pcb);
                return ERR_ABRT;
            }
        }
        return ERR_OK;
    }
    if (peer[i].fin)
        peer[i].data_after_fin = true;
    for (struct pbuf *q = p; q != NULL; q = q->next)
        for (uint16_t k = 0; k < q->len; k++)
            if (((uint8_t *)q->payload)[k] != pattern(peer[i].got++))
                peer[i].bad = true;
    if (peer[i].hold)
        peer[i].held += p->tot_len;
    else
        tcp_recved(pcb, p->tot_len);
    pbuf_free(p);
    return ERR_OK;
}

/* The application of the peer takes n held bytes, and the peer says so. */
static void peer_take(int i, uint32_t n) {
    if (n > peer[i].held)
        n = peer[i].held;
    peer[i].held -= n;
    if (peer[i].pcb != NULL && n > 0) {
        tcp_recved(peer[i].pcb, (u16_t)n);
        tcp_ack_now(peer[i].pcb);
        tcp_output(peer[i].pcb);
    }
}

static err_t peer_accept(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    if (err != ERR_OK || pcb == NULL)
        return ERR_VAL;
    for (uintptr_t i = 0; i < PEERS; i++) {
        if (peer[i].pcb == NULL) {
            memset(&peer[i], 0, sizeof peer[i]);
            peer[i].pcb = pcb;
            peer[i].close_on_fin = true;
            last_peer = (int)i;
            tcp_arg(pcb, (void *)i);
            tcp_err(pcb, peer_err);
            tcp_recv(pcb, peer_recv);
            tcp_nagle_disable(pcb);
            return ERR_OK;
        }
    }
    tcp_abort(pcb);
    return ERR_ABRT;
}

static void peers_close(void) {
    for (int i = 0; i < PEERS; i++) {
        if (peer[i].pcb != NULL) {
            struct tcp_pcb *p = peer[i].pcb;
            peer[i].pcb = NULL;
            peer_forget(p);
            tcp_abort(p);
        }
    }
}

/* Writes n pattern bytes from the peer. */
static void peer_send(int i, uint32_t n) {
    uint8_t buf[512];
    static uint32_t pos;
    for (uint32_t k = 0; k < n && k < sizeof buf; k++)
        buf[k] = pattern(pos + k);
    pos += n;
    tcp_write(peer[i].pcb, buf, (u16_t)n, TCP_WRITE_FLAG_COPY);
    tcp_output(peer[i].pcb);
}

/* ---- setup -------------------------------------------------------------- */

static void ignore(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
}

static zn_tcp_connect_t table;
static zn_tcp_rx_t rx;
static zn_tcp_close_t cl;
static int32_t base_heap, base_pool, base_tcp;
static uint32_t sequence = 1;

static zn_identity_t ident(uint16_t index, uint32_t iface) {
    zn_identity_t id = {.vm_epoch = 1, .generation = 3, .interface_epoch = iface,
                        .sequence = sequence++, .index = index, .slot = 2, .reserved = 0};
    return id;
}

static void drain(void) {
    fail_at = 0;
    drop_tx = false;
    refuse_close = 0;
    refuse_pcb = NULL;
    peers_close();
    advance(2 * TCP_MSL + 5000, true);
}

/* A failed case returns early; free what it left so later cases run clean. */
static void cleanup_after_failure(void) {
    bool dirty = false;
    for (unsigned i = 0; i < ZN_TCP_RX_INDICES; i++) {
        if (rx.entries[i].info.state != ZN_TCP_RX_FREE) {
            zn_tcp_rx_release(&rx, &rx.entries[i].identity);
            dirty = true;
        }
        if (table.entries[i].result.state != ZN_TCP_CONNECT_FREE) {
            zn_tcp_connect_release(&table, &table.entries[i].identity);
            dirty = true;
        }
    }
    if (cl.waiting != 0) {
        zn_tcp_close_reset(&cl, 0xffffffffu);
        dirty = true;
    }
    if (dirty)
        drain();
}

static void start(const char *name) {
    static bool ready;
    cleanup_after_failure();
    current = name;
    printf("case %s\n", name);
    wire_head = wire_count = 0;
    drop_tx = false;
    fail_at = 0;
    fail_len = 1;
    close_calls = 0;
    refuse_close = 0;
    refuse_pcb = NULL;
    last_peer = -1;
    if (!ready) {
        lwip_init();
        ip4_addr_t a, m, g;
        IP4_ADDR(&a, 10, 0, 0, 1);
        IP4_ADDR(&m, 255, 255, 255, 0);
        IP4_ADDR(&g, 0, 0, 0, 0);
        netif_add(&nif, &a, &m, &g, NULL, fake_init, ip4_input);
        netif_set_default(&nif);
        netif_set_up(&nif);
        netif_set_link_up(&nif);
        struct tcp_pcb *l = tcp_new_ip_type(IPADDR_TYPE_V4);
        tcp_bind(l, IP4_ADDR_ANY, PORT_OPEN);
        listener = tcp_listen_with_backlog(l, 8);
        tcp_accept(listener, peer_accept);
        ready = true;
    }
    zn_tcp_connect_init(&table, ignore, NULL);
    zn_tcp_rx_init(&rx, ignore, NULL, 1024, 12);
    zn_tcp_close_init(&cl);
    base_heap = live_heap;
    base_pool = live_pool;
}

static bool no_leak(void) {
    if (live_heap != base_heap || live_pool != base_pool || live_tcp != base_tcp ||
        double_release != 0) {
        printf("     live heap %d (start %d), pool %d (start %d), tcp %d (start %d), "
               "double release %u\n",
               live_heap, base_heap, live_pool, base_pool, live_tcp, base_tcp, double_release);
        return false;
    }
    return true;
}

/* Every stream taken went exactly one way. */
static bool balanced(uint32_t taken) {
    uint32_t sum = cl.closed + cl.aborted + cl.lost + cl.released + cl.waiting;
    if (sum != taken)
        printf("     closed %u aborted %u lost %u released %u waiting %u, taken %u\n",
               cl.closed, cl.aborted, cl.lost, cl.released, cl.waiting, taken);
    return sum == taken;
}

static void finish(void) { printf("ok   %s\n", current); }

/* Connects index to the listener and adopts the stream. Returns the peer. */
static int open_stream(const zn_identity_t *id) {
    last_peer = -1;
    if (zn_tcp_connect_start(&table, id, id->interface_epoch, HOST_ADDR, PORT_OPEN, now_ms,
                             5000) != ZN_STATUS_OK)
        return -1;
    pump();
    if (last_peer < 0 || zn_tcp_rx_adopt(&rx, &table, id) != ZN_STATUS_OK) {
        zn_tcp_connect_release(&table, id); /* no stream: nothing left behind */
        return -1;
    }
    return last_peer;
}

/* Writes n pattern bytes on the stream through N32. */
static uint32_t stream_write(const zn_identity_t *id, zn_tcp_tx_t *tx, uint32_t n) {
    static uint8_t buf[TCP_SND_BUF];
    uint32_t done = 0;
    for (uint32_t k = 0; k < n; k++)
        buf[k] = pattern(tx->accepted + k);
    zn_tcp_tx_write(tx, zn_tcp_rx_pcb(&rx, id), buf, n, &done);
    return done;
}

/* ---- cases -------------------------------------------------------------- */

static void case_args(void) {
    start("arguments, stale and repeated close");
    zn_identity_t id = ident(1, 7);
    int p = open_stream(&id);
    CHECK(p >= 0);
    zn_identity_t other = id;
    other.sequence++;
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, now_ms, 0) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, now_ms, ZN_TCP_CLOSE_TIMEOUT_MAX + 1) ==
          ZN_STATUS_INVALID);
    CHECK(zn_tcp_close_stream(NULL, &rx, &id, now_ms, 100) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_close_stream(&cl, &rx, NULL, now_ms, 100) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_close_abort(&cl, NULL, &id) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_close_stream(&cl, &rx, &other, now_ms, 100) == ZN_STATUS_STALE);
    CHECK(zn_tcp_close_abort(&cl, &rx, &other) == ZN_STATUS_STALE);
    struct tcp_pcb *out = (struct tcp_pcb *)1;
    CHECK(zn_tcp_rx_detach(&rx, &other, &out) == ZN_STATUS_STALE && out == NULL);
    CHECK(zn_tcp_rx_detach(&rx, &id, NULL) == ZN_STATUS_INVALID);
    CHECK(rx.entries[1].info.state == ZN_TCP_RX_OPEN && close_calls == 0);
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, now_ms, ZN_TCP_CLOSE_TIMEOUT_MAX) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, now_ms, 100) == ZN_STATUS_STALE);
    CHECK(zn_tcp_close_abort(&cl, &rx, &id) == ZN_STATUS_STALE);
    CHECK(zn_tcp_rx_release(&rx, &id) == ZN_STATUS_STALE);
    CHECK(cl.closed == 1 && cl.aborted == 0 && balanced(1));
    advance(10, true);
    CHECK(peer[p].fin && peer[p].err == 0);
    /* Detach alone hands over the PCB with no handler left. */
    zn_identity_t d = ident(1, 7);
    int q = open_stream(&d);
    CHECK(q >= 0);
    CHECK(zn_tcp_rx_detach(&rx, &d, &out) == ZN_STATUS_OK && out != NULL);
    CHECK(out->callback_arg == NULL && out->recv == NULL && out->errf == NULL &&
          out->sent == NULL && out->poll == NULL);
    CHECK(rx.entries[1].info.state == ZN_TCP_RX_FREE);
    tcp_abort(out);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_fin(void) {
    start("graceful close sends queued bytes, then FIN");
    zn_identity_t id = ident(2, 7);
    int p = open_stream(&id);
    CHECK(p >= 0);
    peer[p].close_on_fin = false;
    zn_tcp_tx_t tx;
    zn_tcp_tx_init(&tx);
    /* Bytes written and not yet acknowledged: not drained. */
    uint32_t w = stream_write(&id, &tx, 3000);
    CHECK(w == 3000 && !zn_tcp_tx_drained(&tx));
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &id);
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, now_ms, 1000) == ZN_STATUS_OK);
    /* lwIP owns it now, with none of our handlers. */
    CHECK(pcb->callback_arg == NULL && pcb->recv == NULL && pcb->errf == NULL &&
          pcb->sent == NULL && pcb->poll == NULL);
    CHECK(pcb->state == FIN_WAIT_1 && cl.waiting == 0 && cl.closed == 1);
    CHECK(zn_tcp_rx_pcb(&rx, &id) == NULL && rx.entries[2].info.state == ZN_TCP_RX_FREE);
    advance(50, true);
    CHECK(peer[p].got == 3000 && !peer[p].bad && peer[p].fin && !peer[p].data_after_fin);
    CHECK(peer[p].err == 0);
    /* The peer closes too; both PCBs go after TIME_WAIT. */
    peer_forget(peer[p].pcb);
    CHECK(tcp_close(peer[p].pcb) == ERR_OK);
    peer[p].pcb = NULL;
    advance(2 * TCP_MSL + 2000, true);
    CHECK(live_tcp == base_tcp);
    CHECK(balanced(1));
    drain();
    CHECK(no_leak());
    finish();
}

static void case_after_peer_fin(void) {
    start("close after the peer's FIN, and both at once");
    zn_identity_t a = ident(3, 7);
    int pa = open_stream(&a);
    CHECK(pa >= 0);
    peer[pa].close_on_fin = false;
    peer_forget(peer[pa].pcb);
    CHECK(tcp_close(peer[pa].pcb) == ERR_OK);
    peer[pa].pcb = NULL;
    advance(5, true);
    zn_tcp_rx_info_t r;
    CHECK(zn_tcp_rx_info(&rx, &a, &r) == ZN_STATUS_OK && r.fin == 1);
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &a);
    CHECK(pcb->state == CLOSE_WAIT);
    CHECK(zn_tcp_close_stream(&cl, &rx, &a, now_ms, 1000) == ZN_STATUS_OK);
    CHECK(pcb->state == LAST_ACK);
    advance(50, true);
    CHECK(cl.closed == 1 && cl.waiting == 0);

    /* Simultaneous: both sides close before any segment moves. */
    zn_identity_t b = ident(4, 7);
    int pb = open_stream(&b);
    CHECK(pb >= 0);
    struct tcp_pcb *pp = peer[pb].pcb;
    peer_forget(pp);
    peer[pb].pcb = NULL;
    CHECK(tcp_close(pp) == ERR_OK);
    CHECK(zn_tcp_close_stream(&cl, &rx, &b, now_ms, 1000) == ZN_STATUS_OK);
    CHECK(wire_count >= 2);
    advance(50, true);
    CHECK(cl.closed == 2 && balanced(2) && cl.late == 0);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_reset(void) {
    start("unread bytes turn the close into a reset");
    zn_identity_t id = ident(5, 7);
    int p = open_stream(&id);
    CHECK(p >= 0);
    peer_send(p, 200);
    advance(5, true);
    zn_tcp_rx_info_t r;
    CHECK(zn_tcp_rx_info(&rx, &id, &r) == ZN_STATUS_OK && r.queued == 200);
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, now_ms, 1000) == ZN_STATUS_OK);
    CHECK(rx.pool_bytes == 0 && rx.pool_pbufs == 0);
    advance(5, true);
    CHECK(peer[p].err == ERR_RST && !peer[p].fin);
    CHECK(cl.closed == 1 && balanced(1));
    /* Gone at once, no TIME_WAIT: the peer's PCB went with its reset. */
    CHECK(live_tcp == base_tcp);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_refused(void) {
    start("a refused close waits, consumes data and retries");
    zn_identity_t id = ident(6, 7);
    int p = open_stream(&id);
    CHECK(p >= 0);
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &id);
    refuse_pcb = pcb;
    refuse_close = 3;
    uint32_t t0 = now_ms;
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, t0, 5000) == ZN_STATUS_OK);
    CHECK(cl.waiting == 1 && cl.refused == 1 && cl.closed == 0);
    CHECK(rx.entries[6].info.state == ZN_TCP_RX_FREE);
    /* Only the close module's handlers, on a token. */
    CHECK(pcb->recv != NULL && pcb->errf != NULL && pcb->sent == NULL && pcb->poll == NULL);
    CHECK(pcb->callback_arg != NULL && pcb->callback_arg == (void *)(uintptr_t)cl.slots[0].token);
    /* The index is free for a new stream at once. */
    zn_identity_t next = ident(6, 7);
    int q = open_stream(&next);
    CHECK(q >= 0);
    CHECK(zn_tcp_close_abort(&cl, &rx, &next) == ZN_STATUS_OK && cl.aborted == 1);
    /* Data arriving while the close waits is consumed and credited. */
    peer_send(p, 300);
    advance(5, true);
    CHECK(pcb->rcv_wnd == TCP_WND && pcb->refused_data == NULL);
    CHECK(zn_tcp_close_poll(&cl, t0 + 10) == 0 && cl.refused == 2);
    /* Handlers come back after each refused retry. */
    CHECK(pcb->recv != NULL && pcb->errf != NULL &&
          pcb->callback_arg == (void *)(uintptr_t)cl.slots[0].token);
    CHECK(zn_tcp_close_poll(&cl, t0 + 20) == 0 && cl.refused == 3);
    CHECK(cl.slots[0].attempts == 3 && cl.waiting == 1);
    CHECK(zn_tcp_close_poll(&cl, t0 + 30) == 1);
    CHECK(cl.waiting == 0 && cl.closed == 1 && cl.slots[0].pcb == NULL);
    CHECK(pcb->callback_arg == NULL && pcb->recv == NULL && pcb->errf == NULL);
    advance(50, true);
    CHECK(peer[p].fin && peer[p].err == 0);
    CHECK(zn_tcp_close_poll(&cl, t0 + 40) == 0 && cl.late == 0);
    CHECK(balanced(2));
    drain();
    CHECK(no_leak());
    finish();
}

static void case_deadline(void) {
    start("a close refused until the deadline is aborted");
    zn_identity_t id = ident(7, 7);
    int p = open_stream(&id);
    CHECK(p >= 0);
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &id);
    refuse_pcb = pcb;
    refuse_close = 1000;
    uint32_t t0 = now_ms; /* below the wrap: the deadline crosses it */
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, t0, 0x2000) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_poll(&cl, t0 + 0x1fff) == 0 && cl.waiting == 1);
    CHECK(zn_tcp_close_poll(&cl, t0 + 0x2000) == 1);
    CHECK(cl.waiting == 0 && cl.deadline == 1 && cl.aborted == 1 && cl.closed == 0);
    CHECK(refuse_close == 998);
    advance(5, true);
    CHECK(peer[p].err == ERR_RST);
    CHECK(balanced(1));
    drain();
    CHECK(no_leak());
    finish();
}

static void case_lost(void) {
    start("a peer reset while the close waits frees the slot once");
    zn_identity_t id = ident(8, 7);
    int p = open_stream(&id);
    CHECK(p >= 0);
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &id);
    refuse_pcb = pcb;
    refuse_close = 1000;
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, now_ms, 5000) == ZN_STATUS_OK);
    int32_t tcp_before = live_tcp;
    struct tcp_pcb *pp = peer[p].pcb;
    peer_forget(pp);
    peer[p].pcb = NULL;
    tcp_abort(pp);
    advance(5, true);
    /* lwIP freed our PCB and told the slot; nobody touches it again. */
    CHECK(cl.lost == 1 && cl.waiting == 0 && cl.slots[0].pcb == NULL);
    CHECK(live_tcp == tcp_before - 2);
    uint32_t calls = close_calls;
    CHECK(zn_tcp_close_poll(&cl, now_ms) == 0 && close_calls == calls);
    CHECK(zn_tcp_close_reset(&cl, 99) == 0 && zn_tcp_close_interface(&cl, 99) == 0);
    CHECK(cl.aborted == 0 && balanced(1));
    drain();
    CHECK(no_leak());
    finish();
}

static void case_abort(void) {
    start("forced abort of open, lost and ended streams");
    zn_identity_t a = ident(9, 7);
    int pa = open_stream(&a);
    CHECK(pa >= 0);
    peer_send(pa, 100);
    advance(5, true);
    CHECK(zn_tcp_close_abort(&cl, &rx, &a) == ZN_STATUS_OK);
    CHECK(rx.pool_bytes == 0 && cl.aborted == 1 && close_calls == 0);
    advance(5, true);
    CHECK(peer[pa].err == ERR_RST);
    CHECK(zn_tcp_close_abort(&cl, &rx, &a) == ZN_STATUS_STALE);

    /* lwIP lost the PCB (peer reset): only the entry goes. */
    zn_identity_t b = ident(10, 7);
    int pb = open_stream(&b);
    CHECK(pb >= 0);
    peer_send(pb, 40);
    struct tcp_pcb *pp = peer[pb].pcb;
    peer_forget(pp);
    peer[pb].pcb = NULL;
    advance(5, true);
    tcp_abort(pp);
    advance(5, true);
    zn_tcp_rx_info_t r;
    CHECK(zn_tcp_rx_info(&rx, &b, &r) == ZN_STATUS_OK && r.state == ZN_TCP_RX_LOST &&
          r.queued == 40);
    CHECK(zn_tcp_close_stream(&cl, &rx, &b, now_ms, 100) == ZN_STATUS_OK);
    CHECK(cl.released == 1 && rx.pool_bytes == 0);

    /* N31 ended it (cancel): only the entry goes. */
    zn_identity_t c = ident(11, 7);
    CHECK(open_stream(&c) >= 0);
    CHECK(zn_tcp_rx_cancel(&rx, &c) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_abort(&cl, &rx, &c) == ZN_STATUS_OK);
    CHECK(cl.released == 2 && cl.aborted == 1 && balanced(3));
    drain();
    CHECK(no_leak());
    finish();
}

static void case_stale(void) {
    start("stale callbacks after a finished close touch nothing");
    zn_identity_t id = ident(12, 7);
    int p = open_stream(&id);
    CHECK(p >= 0);
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &id);
    tcp_recv_fn rx_recv = pcb->recv;
    tcp_err_fn rx_err = pcb->errf;
    void *rx_arg = pcb->callback_arg;
    refuse_pcb = pcb;
    refuse_close = 1;
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, now_ms, 5000) == ZN_STATUS_OK);
    tcp_recv_fn old_recv = pcb->recv;
    tcp_err_fn old_err = pcb->errf;
    void *old_arg = pcb->callback_arg;
    CHECK(old_recv != NULL && old_err != NULL && old_arg != NULL);
    CHECK(zn_tcp_close_poll(&cl, now_ms) == 1 && cl.closed == 1);
    advance(50, true);
    /* A second stream takes slot 0 again with a new token. */
    zn_identity_t b = ident(12, 7);
    int pb = open_stream(&b);
    CHECK(pb >= 0);
    struct tcp_pcb *pcb_b = zn_tcp_rx_pcb(&rx, &b);
    refuse_pcb = pcb_b;
    refuse_close = 1000;
    CHECK(zn_tcp_close_stream(&cl, &rx, &b, now_ms, 5000) == ZN_STATUS_OK);
    CHECK(cl.slots[0].pcb == pcb_b && pcb_b->callback_arg != old_arg);
    int32_t tcp_now = live_tcp;

    /* Old token: data is freed, nothing else happens. */
    struct pbuf *q = pbuf_alloc(PBUF_RAW, 10, PBUF_RAM);
    CHECK(old_recv(old_arg, pcb_b, q, ERR_OK) == ERR_OK);
    CHECK(old_recv(old_arg, pcb_b, NULL, ERR_OK) == ERR_OK);
    old_err(old_arg, ERR_RST);
    /* New token with the wrong PCB is late too. */
    struct tcp_pcb *stray = tcp_new_ip_type(IPADDR_TYPE_V4);
    CHECK(stray != NULL);
    q = pbuf_alloc(PBUF_RAW, 10, PBUF_RAM);
    CHECK(old_recv(pcb_b->callback_arg, stray, q, ERR_OK) == ERR_OK);
    CHECK(stray->rcv_wnd == TCP_WND);
    tcp_abort(stray);
    /* The N31 handlers of the first stream: late there too. */
    CHECK(rx_recv(rx_arg, stray = tcp_new_ip_type(IPADDR_TYPE_V4), NULL, ERR_OK) == ERR_ABRT);
    rx_err(rx_arg, ERR_RST);
    CHECK(cl.late == 4 && cl.waiting == 1 && cl.slots[0].pcb == pcb_b && cl.lost == 0);
    CHECK(live_tcp == tcp_now);
    CHECK(zn_tcp_close_reset(&cl, 1) == 0 && zn_tcp_close_reset(&cl, 2) == 1);
    CHECK(cl.aborted == 1 && balanced(2) && double_release == 0);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_stop(void) {
    start("simultaneous stop: interface, VM reset and closes together");
    /* Two streams fit the PCB pool beside their peers. */
    zn_identity_t a = ident(13, 7), b = ident(14, 8);
    int pa = open_stream(&a), pb = open_stream(&b);
    CHECK(pa >= 0 && pb >= 0);
    struct tcp_pcb *pcb_a = zn_tcp_rx_pcb(&rx, &a);
    refuse_pcb = pcb_a;
    refuse_close = 1000;
    CHECK(zn_tcp_close_stream(&cl, &rx, &a, now_ms, 5000) == ZN_STATUS_OK);
    CHECK(cl.waiting == 1);
    /* Interface 8 is current: the waiting close of 7 aborts, b stays. */
    CHECK(zn_tcp_close_interface(&cl, 8) == 1 && cl.aborted == 1);
    CHECK(zn_tcp_rx_interface(&rx, 8) == 0);
    /* The peer's reset and our stop in the same step. */
    struct tcp_pcb *pp = peer[pb].pcb;
    peer_forget(pp);
    peer[pb].pcb = NULL;
    tcp_abort(pp);
    CHECK(zn_tcp_close_reset(&cl, 2) == 0);
    CHECK(zn_tcp_rx_reset(&rx, 2) == 1);
    CHECK(zn_tcp_close_stream(&cl, &rx, &b, now_ms, 100) == ZN_STATUS_STALE);
    advance(10, true);
    CHECK(peer[pa].err == ERR_RST);
    CHECK(cl.late == 0 && cl.waiting == 0 && balanced(1));

    /* Both reset paths with a waiting close and an open stream. */
    zn_identity_t c = ident(15, 7), d = ident(16, 7);
    CHECK(open_stream(&c) >= 0 && open_stream(&d) >= 0);
    refuse_pcb = zn_tcp_rx_pcb(&rx, &c);
    CHECK(zn_tcp_close_stream(&cl, &rx, &c, now_ms, 5000) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_reset(&cl, 2) == 1 && zn_tcp_close_reset(&cl, 2) == 0);
    CHECK(zn_tcp_rx_reset(&rx, 2) == 1 && zn_tcp_rx_reset(&rx, 2) == 0);
    CHECK(zn_tcp_close_poll(&cl, now_ms + 10000) == 0);
    CHECK(zn_tcp_close_abort(&cl, &rx, &d) == ZN_STATUS_STALE);
    CHECK(cl.aborted == 2 && balanced(2));
    drain();
    CHECK(no_leak());
    finish();
}

static void case_full(void) {
    start("no free slot: a refused close is aborted at once");
    zn_identity_t id = ident(17, 7);
    int p = open_stream(&id);
    CHECK(p >= 0);
    refuse_pcb = zn_tcp_rx_pcb(&rx, &id);
    refuse_close = 1000;
    static struct tcp_pcb dummy;
    for (unsigned i = 0; i < ZN_TCP_CLOSE_SLOTS; i++)
        cl.slots[i].pcb = &dummy; /* occupied, never resolved */
    CHECK(zn_tcp_close_stream(&cl, &rx, &id, now_ms, 5000) == ZN_STATUS_OK);
    for (unsigned i = 0; i < ZN_TCP_CLOSE_SLOTS; i++)
        cl.slots[i].pcb = NULL;
    CHECK(cl.full == 1 && cl.aborted == 1 && cl.waiting == 0 && balanced(1));
    advance(5, true);
    CHECK(peer[p].err == ERR_RST);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_pressure(void) {
    start("close under heap and pool pressure frees every PCB once");
    for (uint32_t at = 1; at <= 12; at++) {
        zn_identity_t id = ident(18, 7);
        int p = open_stream(&id);
        CHECK(p >= 0);
        zn_tcp_tx_t tx;
        zn_tcp_tx_init(&tx);
        stream_write(&id, &tx, 1000);
        alloc_calls = 0;
        fail_at = at;
        fail_len = 4;
        CHECK(zn_tcp_close_stream(&cl, &rx, &id, now_ms, 3000) == ZN_STATUS_OK);
        fail_at = 0;
        for (int k = 0; k < 40 && cl.waiting > 0; k++) {
            zn_tcp_close_poll(&cl, now_ms);
            advance(100, true);
        }
        advance(200, true);
        CHECK(cl.waiting == 0);
        CHECK(peer[p].got == 1000 && !peer[p].bad && peer[p].err == 0 && peer[p].fin);
        drain();
        CHECK(no_leak());
    }
    CHECK(balanced(12) && cl.closed == 12);
    finish();
}

/* Random operations on two indices against a model of where each stream
 * is: open in rx, waiting in a slot, or gone. After every step the
 * counters, the slots and the live PCB count must match the model. */
static void case_random(void) {
    start("random close, abort, reset and peer events match the model");
    uint32_t steps = 0, taken = 0, mismatches = 0;
    for (uint32_t seed = 1; seed <= 8; seed++) {
        rand_state = seed;
        zn_identity_t id[2];
        bool open[2] = {false, false};
        uint32_t vm = 1;
        for (uint32_t k = 0; k < 150; k++, steps++) {
            unsigned i = harness_rand() % 2;
            unsigned op = harness_rand() % 9;
            if (!open[i] && op < 6) {
                id[i] = ident((uint16_t)(20 + i), 7);
                id[i].vm_epoch = vm;
                if (open_stream(&id[i]) >= 0)
                    open[i] = true;
                continue;
            }
            switch (op) {
            case 0: /* graceful, maybe refused */
                if (harness_rand() % 2) {
                    refuse_pcb = zn_tcp_rx_pcb(&rx, &id[i]);
                    refuse_close = harness_rand() % 4;
                }
                CHECK(zn_tcp_close_stream(&cl, &rx, &id[i], now_ms, 200 + harness_rand() % 400) ==
                      ZN_STATUS_OK);
                open[i] = false;
                taken++;
                break;
            case 1:
                CHECK(zn_tcp_close_abort(&cl, &rx, &id[i]) == ZN_STATUS_OK);
                open[i] = false;
                taken++;
                break;
            case 2: { /* the peer resets */
                for (int p = 0; p < PEERS; p++)
                    if (peer[p].pcb != NULL && harness_rand() % 2) {
                        struct tcp_pcb *pp = peer[p].pcb;
                        peer_forget(pp);
                        peer[p].pcb = NULL;
                        tcp_abort(pp);
                    }
                break;
            }
            case 3: /* VM reset: rx and waiting closes of the old epoch */
                vm++;
                zn_tcp_close_reset(&cl, vm);
                zn_tcp_rx_reset(&rx, vm);
                open[0] = open[1] = false;
                break;
            case 4:
                if (open[i]) {
                    for (int p = 0; p < PEERS; p++)
                        if (peer[p].pcb != NULL) {
                            peer_send(p, 1 + harness_rand() % 200);
                            break;
                        }
                }
                break;
            case 5:
                if (open[i])
                    CHECK(zn_tcp_rx_cancel(&rx, &id[i]) != ZN_STATUS_STALE);
                break;
            default:
                zn_tcp_close_poll(&cl, now_ms);
                advance(1 + harness_rand() % 300, true);
                break;
            }
            uint32_t used = 0;
            for (unsigned s2 = 0; s2 < ZN_TCP_CLOSE_SLOTS; s2++)
                used += cl.slots[s2].pcb != NULL;
            if (used != cl.waiting || double_release != 0 || !balanced(taken))
                mismatches++;
            CHECK(mismatches == 0);
        }
        for (unsigned i = 0; i < 2; i++)
            if (open[i]) {
                CHECK(zn_tcp_close_stream(&cl, &rx, &id[i], now_ms, 100) == ZN_STATUS_OK);
                taken++;
            }
        refuse_close = 0;
        zn_tcp_close_poll(&cl, now_ms);
        CHECK(cl.waiting == 0 && balanced(taken));
        drain();
        CHECK(no_leak());
    }
    printf("note random: 8 seeds, %u steps, %u streams, %u mismatches\n", steps, taken,
           mismatches);
    finish();
}

/* ---- the deadline of a closed connection (K06) -------------------------- */

static bool listed(const struct tcp_pcb *pcb) {
    for (const struct tcp_pcb *q = tcp_active_pcbs; q != NULL; q = q->next)
        if (q == pcb)
            return true;
    return false;
}

/* ms of the service: the stack's timers, the wire and the close poll. */
static void serve(uint32_t ms) {
    while (ms > 0) {
        uint32_t step = ms < 100 ? ms : 100;
        advance(step, true);
        zn_tcp_close_poll(&cl, now_ms);
        ms -= step;
    }
}

static struct tcp_pcb *close_at_once(const zn_identity_t *id) {
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, id);
    if (zn_tcp_close_stream(&cl, &rx, id, now_ms, 1000) != ZN_STATUS_OK)
        return NULL;
    zn_tcp_close_poll(&cl, now_ms); /* the first sight of it */
    return pcb;
}

/* The peers are on the same stack, so one of theirs that was closed too can
 * be cut beside ours. */
static bool cut_at_deadline(const struct tcp_pcb *pcb) {
    uint32_t before = cl.expired;
    serve(ZN_TCP_CLOSE_STALL_MS - 500);
    if (!listed(pcb) || cl.expired != before) {
        printf("     gone before the deadline\n");
        return false;
    }
    serve(1000);
    if (listed(pcb) || cl.expired == before) {
        printf("     still there after the deadline: listed %d, expired %u\n", listed(pcb),
               cl.expired - before);
        return false;
    }
    return true;
}

/* Runs first: the clock still stands CLOCK_START below the u32 wrap, so the
 * deadline of the closed connection lies past it. */
static void case_wrap(void) {
    start("a closed connection's deadline crosses the millisecond wrap");
    CHECK(now_ms >= CLOCK_START);
    zn_identity_t id = ident(9, 7);
    CHECK(open_stream(&id) >= 0);
    zn_tcp_tx_t tx;
    zn_tcp_tx_init(&tx);
    drop_tx = true;
    CHECK(stream_write(&id, &tx, 3000) == 3000);
    struct tcp_pcb *pcb = close_at_once(&id);
    CHECK(pcb != NULL && pcb->state == FIN_WAIT_1);
    CHECK(cut_at_deadline(pcb));
    CHECK(now_ms < CLOCK_START);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_silent(void) {
    start("a closed connection to a silent peer is freed at the deadline");
    /* FIN_WAIT_1 with bytes the peer never acknowledges. */
    zn_identity_t id = ident(1, 7);
    CHECK(open_stream(&id) >= 0);
    zn_tcp_tx_t tx;
    zn_tcp_tx_init(&tx);
    drop_tx = true;
    CHECK(stream_write(&id, &tx, 3000) == 3000);
    struct tcp_pcb *pcb = close_at_once(&id);
    CHECK(pcb != NULL && pcb->state == FIN_WAIT_1);
    CHECK(cut_at_deadline(pcb));
    drain();
    CHECK(no_leak());

    /* LAST_ACK: the peer closed first, the last ACK never comes. */
    zn_identity_t a = ident(2, 7);
    int p = open_stream(&a);
    CHECK(p >= 0);
    struct tcp_pcb *pp = peer[p].pcb;
    peer_forget(pp);
    peer[p].pcb = NULL;
    CHECK(tcp_close(pp) == ERR_OK);
    advance(5, true);
    drop_tx = true;
    pcb = close_at_once(&a);
    CHECK(pcb != NULL && pcb->state == LAST_ACK);
    CHECK(cut_at_deadline(pcb));
    drain();
    CHECK(no_leak());

    /* CLOSING: both FINs cross, the ACKs are lost. */
    zn_identity_t b = ident(3, 7);
    int q = open_stream(&b);
    CHECK(q >= 0);
    pp = peer[q].pcb;
    peer_forget(pp);
    peer[q].pcb = NULL;
    CHECK(tcp_close(pp) == ERR_OK);
    pcb = close_at_once(&b);
    CHECK(pcb != NULL);
    drop_tx = true;
    pump();
    CHECK(pcb->state == CLOSING);
    CHECK(cut_at_deadline(pcb));
    drain();
    CHECK(no_leak());

    /* FIN_WAIT_2: the peer took the FIN and never closes. lwIP ends this
     * one after 20 s of its own too. */
    zn_identity_t c = ident(4, 7);
    int r = open_stream(&c);
    CHECK(r >= 0);
    peer[r].close_on_fin = false;
    pcb = close_at_once(&c);
    CHECK(pcb != NULL);
    advance(500, true);
    CHECK(listed(pcb) && pcb->state == FIN_WAIT_2);
    serve(ZN_TCP_CLOSE_STALL_MS + 1000);
    CHECK(!listed(pcb));
    drain();
    CHECK(no_leak());
    finish();
}

/* A stream whose peer holds its window closed, with queued bytes unsent. */
static struct tcp_pcb *held_stream(const zn_identity_t *id, int *p, zn_tcp_tx_t *tx) {
    *p = open_stream(id);
    if (*p < 0)
        return NULL;
    peer[*p].hold = true;
    peer[*p].close_on_fin = false;
    zn_tcp_tx_init(tx);
    if (stream_write(id, tx, TCP_SND_BUF) != TCP_SND_BUF)
        return NULL;
    advance(1000, true); /* acknowledged: the send buffer is free again */
    if (stream_write(id, tx, TCP_SND_BUF) != TCP_SND_BUF)
        return NULL;
    advance(1000, true);
    if (peer[*p].got != TCP_WND)
        return NULL;
    return close_at_once(id);
}

static void case_window(void) {
    start("a peer that answers and takes nothing is cut at the deadline");
    zn_identity_t id = ident(5, 7);
    int p;
    zn_tcp_tx_t tx;
    struct tcp_pcb *pcb = held_stream(&id, &p, &tx);
    CHECK(pcb != NULL && pcb->unacked == NULL && pcb->unsent != NULL);
    /* The zero window probes are answered: lwIP alone would keep it. */
    CHECK(cut_at_deadline(pcb));
    CHECK(peer[p].got == TCP_WND);
    /* A closed window also drops our reset. The next segment of the peer
     * meets no PCB and gets another. */
    peer_take(p, TCP_WND);
    advance(5, true);
    CHECK(peer[p].err == ERR_RST && peer[p].got == TCP_WND);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_slow(void) {
    start("a slow peer that acknowledges gets all its bytes after the close");
    zn_identity_t id = ident(6, 7);
    int p;
    zn_tcp_tx_t tx;
    struct tcp_pcb *pcb = held_stream(&id, &p, &tx);
    CHECK(pcb != NULL);
    uint32_t start_ms = now_ms;
    while (peer[p].got < 2 * TCP_SND_BUF && now_ms - start_ms < 100000) {
        serve(15000);
        CHECK(peer[p].err == 0);
        peer_take(p, 2 * TCP_MSS);
    }
    serve(2000);
    CHECK(peer[p].got == 2 * TCP_SND_BUF && !peer[p].bad && peer[p].fin && peer[p].err == 0);
    CHECK(now_ms - start_ms > 2 * ZN_TCP_CLOSE_STALL_MS && cl.expired == 0);
    printf("note slow: %u bytes in %u s after the close\n", (unsigned)peer[p].got,
           (unsigned)(now_ms - start_ms) / 1000);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_cap(void) {
    start("a close that only trickles ends at the longest time allowed");
    zn_identity_t id = ident(7, 7);
    int p;
    zn_tcp_tx_t tx;
    struct tcp_pcb *pcb = held_stream(&id, &p, &tx);
    CHECK(pcb != NULL);
    uint32_t start_ms = now_ms;
    /* One segment every 18 s: progress, and too slow to ever end in time. */
    while (now_ms - start_ms + 18000 < ZN_TCP_CLOSE_LINGER_MS) {
        serve(18000);
        CHECK(listed(pcb) && cl.expired == 0);
        peer_take(p, TCP_MSS);
    }
    serve(ZN_TCP_CLOSE_LINGER_MS - (now_ms - start_ms) - 500);
    CHECK(listed(pcb) && cl.expired == 0);
    serve(1000);
    CHECK(!listed(pcb) && cl.expired == 1);
    CHECK(peer[p].got > TCP_WND && peer[p].got < 2 * TCP_SND_BUF);
    peer_take(p, TCP_WND);
    advance(5, true);
    CHECK(peer[p].err == ERR_RST);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_spared(void) {
    start("open, half-closed and half-open connections are never cut");
    zn_identity_t a = ident(8, 7), b = ident(9, 7);
    CHECK(open_stream(&a) >= 0);
    int pb = open_stream(&b);
    CHECK(pb >= 0);
    /* b: the peer closed its side, we did not. */
    CHECK(tcp_shutdown(peer[pb].pcb, 0, 1) == ERR_OK);
    serve(ZN_TCP_CLOSE_LINGER_MS + 10000);
    CHECK(zn_tcp_rx_pcb(&rx, &a) != NULL && listed(zn_tcp_rx_pcb(&rx, &a)));
    CHECK(zn_tcp_rx_pcb(&rx, &b) != NULL && zn_tcp_rx_pcb(&rx, &b)->state == CLOSE_WAIT);
    CHECK(cl.expired == 0);
    CHECK(zn_tcp_close_abort(&cl, &rx, &a) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_abort(&cl, &rx, &b) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());

    /* The send side shut down and the receive side still read. */
    zn_identity_t c = ident(10, 7);
    int pc = open_stream(&c);
    CHECK(pc >= 0);
    peer[pc].close_on_fin = false;
    struct tcp_pcb *pcb = NULL;
    CHECK(zn_tcp_rx_detach(&rx, &c, &pcb) == ZN_STATUS_OK);
    CHECK(tcp_shutdown(pcb, 0, 1) == ERR_OK);
    serve(ZN_TCP_CLOSE_LINGER_MS + 10000);
    CHECK(listed(pcb) && pcb->state == FIN_WAIT_2 && cl.expired == 0);
    tcp_abort(pcb);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_reused(void) {
    start("a PCB used again starts its own deadline");
    zn_identity_t a = ident(11, 7);
    CHECK(open_stream(&a) >= 0);
    drop_tx = true;
    struct tcp_pcb *first = close_at_once(&a);
    CHECK(first != NULL);
    serve(ZN_TCP_CLOSE_STALL_MS - 1000);
    CHECK(listed(first));
    uint16_t local_port = first->local_port, remote_port = first->remote_port;
    uint32_t snd_lbb = first->snd_lbb, lastack = first->lastack;
    /* It goes, and the next connection takes its memory before a poll: lwIP
     * hands out the PCB freed last first. */
    peers_close();
    advance(5, true);
    tcp_abort(first);
    /* Longer than any close may last, without a poll to notice. */
    advance(ZN_TCP_CLOSE_LINGER_MS, true);
    drop_tx = false;
    zn_identity_t b = ident(11, 7);
    CHECK(open_stream(&b) >= 0);
    drop_tx = true;
    struct tcp_pcb *second = zn_tcp_rx_pcb(&rx, &b);
    CHECK(zn_tcp_close_stream(&cl, &rx, &b, now_ms, 1000) == ZN_STATUS_OK);
    CHECK(second == first && listed(second));
    /* Model a coincident sequence and port reuse without sending any more
     * segments. The address and all the old identity fields now match. */
    second->local_port = local_port;
    second->remote_port = remote_port;
    second->snd_lbb = snd_lbb;
    second->lastack = lastack;
    zn_tcp_close_poll(&cl, now_ms);
    CHECK(listed(second) && cl.expired == 0);
    CHECK(cut_at_deadline(second));
    drain();
    CHECK(no_leak());
    finish();
}

static void case_cut(void) {
    start("a stop cuts every closed connection at once and no open one");
    zn_identity_t a = ident(12, 7), b = ident(13, 7);
    CHECK(open_stream(&a) >= 0);
    CHECK(open_stream(&b) >= 0);
    drop_tx = true;
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &a);
    CHECK(zn_tcp_close_stream(&cl, &rx, &a, now_ms, 1000) == ZN_STATUS_OK);
    CHECK(listed(pcb));
    CHECK(zn_tcp_close_cut(&cl) == 1 && !listed(pcb));
    CHECK(zn_tcp_close_cut(&cl) == 0);
    CHECK(listed(zn_tcp_rx_pcb(&rx, &b)));
    CHECK(zn_tcp_close_abort(&cl, &rx, &b) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("tcp close host tests: lwIP %s\n", LWIP_VERSION_STRING);
    case_wrap();
    case_args();
    case_fin();
    case_after_peer_fin();
    case_reset();
    case_refused();
    case_deadline();
    case_lost();
    case_abort();
    case_stale();
    case_stop();
    case_full();
    case_pressure();
    case_random();
    case_silent();
    case_window();
    case_slow();
    case_cap();
    case_spared();
    case_reused();
    case_cut();
    cleanup_after_failure();
    if (failures != 0) {
        printf("tcp close host tests: %d failed\n", failures);
        return 1;
    }
    printf("tcp close host tests: ok\n");
    return 0;
}

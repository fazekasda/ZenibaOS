/* N31: host tests for firmware/net/tcp_rx.c over the pinned raw lwIP core,
 * with firmware/net/tcp_connect.c (N30) making the connections and
 * firmware/net/tcp_tx.c (N32) behind the sent and poll hooks.
 *
 * The fakes follow the N07 and N30 harnesses: a clock only the test
 * advances, starting below the u32 wrap; an IP-layer netif whose output goes
 * to a fixed wire queue that the test loops back into the same stack; and
 * mem_malloc and memp_malloc wrapped at link time so a case can fail chosen
 * allocations and every case checks for leaks. The peer is a listener on the
 * same stack that the test drives with tcp_write. The wire can deliver each
 * frame as a chain of small pool pbufs, so lwIP hands the receiver chained
 * pbufs, and can hold frames back to make lwIP join out-of-order segments
 * into one oversized chain.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "tcp rx host tests: ok".
 */
#include <stdbool.h>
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

#include "tcp_connect.h"
#include "tcp_rx.h"
#include "tcp_tx.h"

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

void *__wrap_memp_malloc(memp_t type) {
    if (type != MEMP_SYS_TIMEOUT && alloc_fails())
        return NULL;
    void *p = __real_memp_malloc(type);
    if (p != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool++;
    if (p != NULL && type == MEMP_TCP_PCB)
        live_tcp++;
    if (p != NULL && type == MEMP_PBUF_POOL)
        live_pbuf_pool++;
    return p;
}

void __wrap_memp_free(memp_t type, void *mem) {
    if (mem != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool--;
    if (mem != NULL && type == MEMP_TCP_PCB)
        live_tcp--;
    if (mem != NULL && type == MEMP_PBUF_POOL)
        live_pbuf_pool--;
    __real_memp_free(type, mem);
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
#define PEERS 8

static struct tcp_pcb *listener;
static struct tcp_pcb *peers[PEERS];
static int last_peer = -1;

static void peer_err(void *arg, err_t err) {
    (void)err;
    peers[(uintptr_t)arg] = NULL;
}

static err_t peer_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)err;
    if (p == NULL) {
        tcp_arg(pcb, NULL);
        tcp_err(pcb, NULL);
        tcp_recv(pcb, NULL);
        peers[(uintptr_t)arg] = NULL;
        if (tcp_close(pcb) != ERR_OK) {
            tcp_abort(pcb);
            return ERR_ABRT;
        }
        return ERR_OK;
    }
    tcp_recved(pcb, p->tot_len);
    pbuf_free(p);
    return ERR_OK;
}

static err_t peer_accept(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    if (err != ERR_OK || pcb == NULL)
        return ERR_VAL;
    for (uintptr_t i = 0; i < PEERS; i++) {
        if (peers[i] == NULL) {
            peers[i] = pcb;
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
        if (peers[i] != NULL) {
            struct tcp_pcb *p = peers[i];
            peers[i] = NULL;
            tcp_arg(p, NULL);
            tcp_err(p, NULL);
            tcp_recv(p, NULL);
            tcp_abort(p);
        }
    }
}

/* Queues up to n bytes of pattern on a peer; returns how many it took.
 * Both ends share one 8,000-byte lwIP heap here. A peer that queues many
 * small segments can fill it, and then the receiver cannot allocate the
 * ACK that would free them: both stall. The cap keeps the harness out of
 * that state, which a real peer with its own heap does not share. */
#define PEER_QUEUE_MAX 12
static uint8_t pattern(uint32_t pos) { return (uint8_t)(pos * 7u + (pos >> 8) * 13u + 1u); }

static uint32_t peer_write(struct tcp_pcb *peer, uint32_t *pos, uint32_t n) {
    uint8_t buf[512];
    uint32_t done = 0;
    while (done < n) {
        uint32_t room = tcp_sndbuf(peer);
        uint32_t k = n - done;
        if (k > sizeof buf)
            k = sizeof buf;
        if (k > room)
            k = room;
        if (k == 0 || tcp_sndqueuelen(peer) >= PEER_QUEUE_MAX)
            break;
        for (uint32_t i = 0; i < k; i++)
            buf[i] = pattern(*pos + i);
        if (tcp_write(peer, buf, (u16_t)k, TCP_WRITE_FLAG_COPY) != ERR_OK)
            break;
        *pos += k;
        done += k;
    }
    tcp_output(peer);
    return done;
}

/* ---- signals ------------------------------------------------------------ */

#define SIGNALS 512
static struct {
    uint16_t index;
    uint32_t generation, flags;
} sig[SIGNALS];
static unsigned nsig;

static void record(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    if (nsig < SIGNALS) {
        sig[nsig].index = index;
        sig[nsig].generation = generation;
        sig[nsig].flags = flags;
    }
    nsig++;
}

static unsigned connect_signals;
static void connect_record(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
    connect_signals++;
}

static unsigned signals_for(uint16_t index, uint32_t generation, uint32_t flags) {
    unsigned n = 0;
    for (unsigned i = 0; i < nsig && i < SIGNALS; i++)
        if (sig[i].index == index && sig[i].generation == generation && sig[i].flags == flags)
            n++;
    return n;
}

/* ---- setup -------------------------------------------------------------- */

static zn_tcp_connect_t table;
static zn_tcp_rx_t rx;
static int32_t base_heap, base_pool, base_tcp;
static uint32_t sequence = 1;

#define STREAM_MAX 1024u
#define POOL_MAX 12u

static zn_identity_t ident(uint16_t index, uint32_t iface) {
    zn_identity_t id = {.vm_epoch = 1, .generation = 3, .interface_epoch = iface,
                        .sequence = sequence++, .index = index, .slot = 2, .reserved = 0};
    return id;
}

/* A failed case returns early; free what it left so later cases run clean. */
static void cleanup_after_failure(void) {
    bool dirty = false;
    for (unsigned i = 0; i < ZN_TCP_RX_INDICES; i++) {
        zn_tcp_rx_entry_t *e = &rx.entries[i];
        if (e->info.state != ZN_TCP_RX_FREE) {
            zn_tcp_rx_release(&rx, &e->identity);
            dirty = true;
        }
        zn_tcp_connect_entry_t *c = &table.entries[i];
        if (c->result.state != ZN_TCP_CONNECT_FREE) {
            zn_tcp_connect_release(&table, &c->identity);
            dirty = true;
        }
    }
    if (dirty) {
        fail_at = 0;
        drop_tx = false;
        split_first = 0;
        peers_close();
        advance(2 * TCP_MSL + 5000, true);
    }
}

static void start_with(const char *name, uint32_t stream_max, uint32_t pool_max) {
    static bool ready;
    cleanup_after_failure();
    current = name;
    wire_head = wire_count = 0;
    drop_tx = false;
    fail_at = 0;
    fail_len = 1;
    nsig = 0;
    split_first = split_piece = 0;
    dropped_rx = 0;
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
    zn_tcp_connect_init(&table, connect_record, NULL);
    zn_tcp_rx_init(&rx, record, NULL, stream_max, pool_max);
    base_heap = live_heap;
    base_pool = live_pool;
    base_tcp = live_tcp;
}

static void start(const char *name) { start_with(name, STREAM_MAX, POOL_MAX); }

static void drain(void) {
    fail_at = 0;
    drop_tx = false;
    split_first = 0;
    peers_close();
    advance(2 * TCP_MSL + 5000, true);
}

static bool no_leak(void) {
    if (live_heap != base_heap || live_pool != base_pool || live_tcp != base_tcp) {
        printf("     live heap %d (start %d), pool %d (start %d), tcp %d (start %d)\n",
               live_heap, base_heap, live_pool, base_pool, live_tcp, base_tcp);
        return false;
    }
    return true;
}

static bool rx_empty(void) {
    for (unsigned i = 0; i < ZN_TCP_RX_INDICES; i++)
        if (rx.entries[i].info.state != ZN_TCP_RX_FREE || rx.entries[i].pcb != NULL ||
            rx.entries[i].chain != NULL)
            return false;
    return rx.pool_pbufs == 0 && rx.pool_bytes == 0;
}

/* Pool accounting matches the chains held. */
static bool accounted(void) {
    uint32_t pbufs = 0, bytes = 0;
    for (unsigned i = 0; i < ZN_TCP_RX_INDICES; i++) {
        const zn_tcp_rx_entry_t *e = &rx.entries[i];
        uint32_t len = e->chain != NULL ? e->chain->tot_len : 0;
        uint32_t clen = e->chain != NULL ? pbuf_clen(e->chain) : 0;
        if (len != e->info.queued || clen != e->pbufs)
            return false;
        pbufs += clen;
        bytes += len;
    }
    return pbufs == rx.pool_pbufs && bytes == rx.pool_bytes;
}

static void finish(void) {
    printf("ok   %s\n", current);
}

static zn_tcp_rx_info_t info_of(const zn_identity_t *id) {
    zn_tcp_rx_info_t r;
    memset(&r, 0xee, sizeof r);
    if (zn_tcp_rx_info(&rx, id, &r) != ZN_STATUS_OK)
        r.state = 0xff;
    return r;
}

/* Connects index to the listener and adopts the stream. Returns the peer. */
static struct tcp_pcb *open_stream(const zn_identity_t *id) {
    last_peer = -1;
    if (zn_tcp_connect_start(&table, id, id->interface_epoch, HOST_ADDR, PORT_OPEN, now_ms,
                             5000) != ZN_STATUS_OK)
        return NULL;
    pump();
    if (last_peer < 0 || zn_tcp_rx_adopt(&rx, &table, id) != ZN_STATUS_OK)
        return NULL;
    return peers[last_peer];
}

/* Reads everything readable now and checks it against the pattern. */
static bool read_check(const zn_identity_t *id, uint32_t *pos, size_t chunk, uint32_t *total) {
    uint8_t buf[4096];
    for (;;) {
        size_t n = 0;
        zn_status_t st = zn_tcp_rx_read(&rx, id, buf, chunk, &n);
        if (st == ZN_STATUS_WOULD_BLOCK || (st == ZN_STATUS_OK && n == 0))
            return true;
        if (st != ZN_STATUS_OK || n > chunk)
            return false;
        for (size_t i = 0; i < n; i++)
            if (buf[i] != pattern(*pos + (uint32_t)i)) {
                printf("     byte %u: got %u want %u\n", *pos + (unsigned)i, buf[i],
                       pattern(*pos + (uint32_t)i));
                return false;
            }
        *pos += (uint32_t)n;
        if (total != NULL)
            *total += (uint32_t)n;
    }
}

/* ---- cases -------------------------------------------------------------- */

static void case_credit(void) {
    start("credit returns only for bytes read and the peer waits for it");
    zn_identity_t id = ident(3, 7);
    struct tcp_pcb *peer = open_stream(&id);
    CHECK(peer != NULL);
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &id);
    CHECK(pcb != NULL && pcb->recv != NULL && pcb->errf != NULL && pcb->callback_arg != NULL);
    CHECK(table.entries[3].result.state == ZN_TCP_CONNECT_FREE);
    CHECK(pcb->rcv_wnd == TCP_WND && nsig == 0);
    size_t n = 7;
    uint8_t buf[2048];
    CHECK(zn_tcp_rx_read(&rx, &id, buf, sizeof buf, &n) == ZN_STATUS_WOULD_BLOCK && n == 0);

    /* The peer fills its send buffer, one window; more follows below. */
    uint32_t wpos = 0, rpos = 0;
    CHECK(peer_write(peer, &wpos, TCP_SND_BUF) > TCP_WND / 2);
    advance(600, true);
    zn_tcp_rx_info_t r = info_of(&id);
    CHECK(r.state == ZN_TCP_RX_OPEN && r.queued > 0 && r.queued <= TCP_WND);
    CHECK(pcb->rcv_wnd + r.queued + (pcb->refused_data ? pcb->refused_data->tot_len : 0) ==
          TCP_WND);
    CHECK(nsig == 1 && signals_for(3, id.sequence, ZN_TCP_RX_SIGNAL_READABLE) == 1);
    CHECK(accounted());

    /* Reading 100 bytes gives exactly 100 bytes of window back. */
    tcpwnd_size_t wnd = pcb->rcv_wnd;
    uint32_t queued = r.queued;
    CHECK(zn_tcp_rx_read(&rx, &id, buf, 100, &n) == ZN_STATUS_OK && n == 100);
    for (unsigned i = 0; i < 100; i++)
        CHECK(buf[i] == pattern(i));
    rpos = 100;
    r = info_of(&id);
    CHECK(pcb->rcv_wnd == wnd + 100 || (r.queued > queued - 100));
    CHECK(nsig == 1 && accounted());

    /* Holding: the peer never gets more than one window ahead. */
    for (int k = 0; k < 20; k++) {
        advance(300, true);
        r = info_of(&id);
        CHECK(r.queued + (pcb->refused_data ? pcb->refused_data->tot_len : 0) <= TCP_WND);
    }
    /* Read in odd sizes until the peer's data is all through. */
    for (int k = 0; k < 400 && rpos < wpos; k++) {
        CHECK(read_check(&id, &rpos, 333, NULL));
        if (wpos < 4 * TCP_WND)
            peer_write(peer, &wpos, 4 * TCP_WND - wpos);
        advance(50, true);
    }
    CHECK(rpos == wpos && wpos == 4 * TCP_WND);
    CHECK(pcb->rcv_wnd == TCP_WND && info_of(&id).queued == 0 && accounted());
    CHECK(zn_tcp_rx_read(&rx, &id, buf, sizeof buf, &n) == ZN_STATUS_WOULD_BLOCK);
    CHECK(zn_tcp_rx_read(&rx, &id, buf, 0, &n) == ZN_STATUS_OK && n == 0);
    CHECK(zn_tcp_rx_read(&rx, &id, NULL, 1, &n) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_read(&rx, &id, buf, 1, NULL) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_release(&rx, &id) == ZN_STATUS_OK && rx_empty());
    CHECK(zn_tcp_rx_read(&rx, &id, buf, 1, &n) == ZN_STATUS_STALE);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_chained(void) {
    start("chained pbufs read whole, a byte at a time and split anywhere");
    split_first = 52;
    split_piece = 64;
    zn_identity_t id = ident(5, 7);
    struct tcp_pcb *peer = open_stream(&id);
    CHECK(peer != NULL);
    uint32_t wpos = 0, rpos = 0;
    peer_write(peer, &wpos, 700);
    advance(5, true);
    zn_tcp_rx_info_t r = info_of(&id);
    CHECK(r.queued == 700 && rx.entries[5].pbufs >= 8 && rx.entries[5].chain->next != NULL);
    CHECK(accounted());
    /* One byte at a time across every pbuf boundary. */
    uint8_t b;
    size_t n;
    for (unsigned i = 0; i < 700; i++) {
        CHECK(zn_tcp_rx_read(&rx, &id, &b, 1, &n) == ZN_STATUS_OK && n == 1);
        CHECK(b == pattern(rpos));
        rpos++;
        CHECK(accounted() && info_of(&id).queued == 699 - i);
    }
    CHECK(rx.entries[5].chain == NULL && rx.pool_pbufs == 0);
    /* Every read size from 1 to 120 over fresh chains. */
    for (size_t chunk = 1; chunk <= 120; chunk += 7) {
        peer_write(peer, &wpos, 500);
        advance(5, true);
        CHECK(read_check(&id, &rpos, chunk, NULL) && accounted());
        advance(300, true);
        CHECK(read_check(&id, &rpos, chunk, NULL));
    }
    CHECK(rpos == wpos);
    CHECK(zn_tcp_rx_release(&rx, &id) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_oversized(void) {
    start_with("an oversized chain is kept, later chains wait and resume on read", 300, POOL_MAX);
    zn_identity_t id = ident(6, 7);
    struct tcp_pcb *peer = open_stream(&id);
    CHECK(peer != NULL);
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &id);
    uint32_t wpos = 0, rpos = 0;
    /* Three full segments. Hold the first back so lwIP queues the other two
     * out of order, then delivers all three as one chain. */
    CHECK(peer_write(peer, &wpos, 3 * TCP_MSS) == 3 * TCP_MSS);
    CHECK(wire_count == 3);
    struct frame first = wire[wire_head];
    wire_head = (wire_head + 1) % WIRE_SLOTS;
    wire_count--;
    pump();
    CHECK(info_of(&id).queued == 0 && nsig == 0);
    deliver(&first);
    zn_tcp_rx_info_t r = info_of(&id);
    CHECK(r.queued == 3 * TCP_MSS && r.queued > rx.stream_max);
    CHECK(rx.refused == 0 && nsig == 1);
    CHECK(pcb->rcv_wnd == TCP_WND - 3 * TCP_MSS);

    /* A second chain while bytes are held exceeds stream_max: refused. */
    CHECK(peer_write(peer, &wpos, 200) == 200);
    advance(2, true);
    CHECK(rx.refused >= 1 && pcb->refused_data != NULL && info_of(&id).queued == 3 * TCP_MSS);
    unsigned refused = rx.refused;
    /* Partial reads that leave bytes keep refusing; draining takes it at
     * once, with no timer tick in between. */
    CHECK(read_check(&id, &rpos, 3 * TCP_MSS, NULL));
    CHECK(rpos == 3 * TCP_MSS + 200 && pcb->refused_data == NULL);
    CHECK(rx.refused == refused && accounted());
    /* The refused chain landed in the emptied entry during the read: a new
     * READABLE edge, so a reader that got less than it asked hears of it. */
    CHECK(nsig == 2);
    /* Small chains append while they fit stream_max. */
    peer_write(peer, &wpos, 100);
    advance(1, true);
    peer_write(peer, &wpos, 100);
    advance(1, true);
    CHECK(info_of(&id).queued == 200 && rx.entries[6].pbufs == 2 && rx.refused == refused);
    peer_write(peer, &wpos, 150);
    advance(1, true);
    CHECK(info_of(&id).queued == 200 && rx.refused == refused + 1);
    advance(600, true);
    CHECK(read_check(&id, &rpos, 50, NULL) && rpos == wpos && accounted());
    CHECK(zn_tcp_rx_release(&rx, &id) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_bounded(void) {
    start_with("retention stays within stream and pool bounds with stalled readers", 1600, 6);
    split_first = 52;
    split_piece = 400;
    enum { N = 2 }; /* two streams and their peers: MEMP_NUM_TCP_PCB is 5 */
    zn_identity_t ids[N];
    struct tcp_pcb *peer[N];
    uint32_t wpos[N] = {0}, rpos[N] = {0};
    for (int i = 0; i < N; i++) {
        ids[i] = ident((uint16_t)(10 + i), 7);
        peer[i] = open_stream(&ids[i]);
        CHECK(peer[i] != NULL);
    }
    /* Every peer pushes in small segments; nobody reads. */
    for (int k = 0; k < 40; k++) {
        for (int i = 0; i < N; i++)
            peer_write(peer[i], &wpos[i], 300);
        advance(30, true);
        CHECK(accounted());
        for (int i = 0; i < N; i++) {
            zn_tcp_rx_info_t r = info_of(&ids[i]);
            /* The first chain may be any size up to the window; a second
             * one only joins within stream_max. */
            CHECK(r.queued <= TCP_WND);
            CHECK(rx.entries[10 + i].pbufs <= 1 + 2 || r.queued <= rx.stream_max);
        }
        CHECK(rx.pool_pbufs <= rx.pool_pbufs_max + N * 4);
    }
    CHECK(rx.refused > 0 && rx.peak_pbufs >= rx.pool_pbufs);
    /* Each peer still has data it could not send. */
    for (int i = 0; i < N; i++)
        CHECK(wpos[i] > info_of(&ids[i]).queued);
    /* Readers wake up: everything arrives, in order. */
    for (int k = 0; k < 400; k++) {
        bool done = true;
        for (int i = 0; i < N; i++) {
            CHECK(read_check(&ids[i], &rpos[i], 256, NULL));
            if (rpos[i] < wpos[i])
                done = false;
        }
        if (done)
            break;
        advance(50, true);
    }
    for (int i = 0; i < N; i++) {
        CHECK(rpos[i] == wpos[i]);
        CHECK(zn_tcp_rx_release(&rx, &ids[i]) == ZN_STATUS_OK);
    }
    CHECK(rx_empty());
    drain();
    CHECK(no_leak());
    finish();
}

static void case_eof(void) {
    start("EOF follows queued bytes and repeats");
    zn_identity_t id = ident(7, 7);
    struct tcp_pcb *peer = open_stream(&id);
    CHECK(peer != NULL);
    uint32_t wpos = 0, rpos = 0;
    peer_write(peer, &wpos, 300);
    int p = last_peer;
    peers[p] = NULL;
    tcp_arg(peer, NULL);
    tcp_err(peer, NULL);
    tcp_recv(peer, NULL);
    CHECK(tcp_close(peer) == ERR_OK);
    advance(5, true);
    zn_tcp_rx_info_t r = info_of(&id);
    CHECK(r.queued == 300 && r.fin == 1 && r.state == ZN_TCP_RX_OPEN);
    CHECK(nsig == 1 && signals_for(7, id.sequence, ZN_TCP_RX_SIGNAL_READABLE) == 1);
    uint8_t buf[64];
    size_t n;
    CHECK(zn_tcp_rx_read(&rx, &id, buf, 64, &n) == ZN_STATUS_OK && n == 64);
    rpos = 64;
    uint32_t total = 0;
    CHECK(read_check(&id, &rpos, 100, &total) && rpos == 300);
    for (int k = 0; k < 3; k++) {
        n = 9;
        CHECK(zn_tcp_rx_read(&rx, &id, buf, 64, &n) == ZN_STATUS_OK && n == 0);
    }
    CHECK(nsig == 1);
    /* The stream is half closed: the PCB stays for writes (N32). */
    CHECK(zn_tcp_rx_pcb(&rx, &id) != NULL);
    CHECK(zn_tcp_rx_release(&rx, &id) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_before_take(void) {
    start("peer_fin and refused data before take reach the reader");
    /* A FIN with nothing refused: recorded in the N30 result. */
    zn_identity_t a = ident(20, 7);
    CHECK(zn_tcp_connect_start(&table, &a, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    pump();
    CHECK(last_peer >= 0);
    struct tcp_pcb *peer = peers[last_peer];
    peers[last_peer] = NULL;
    tcp_arg(peer, NULL);
    tcp_err(peer, NULL);
    tcp_recv(peer, NULL);
    CHECK(tcp_close(peer) == ERR_OK);
    advance(5, true);
    zn_tcp_connect_result_t cr;
    CHECK(zn_tcp_connect_result(&table, &a, &cr) == ZN_STATUS_OK && cr.peer_fin == 1);
    CHECK(zn_tcp_rx_adopt(&rx, &table, &a) == ZN_STATUS_OK);
    CHECK(info_of(&a).fin == 1 && nsig == 1);
    size_t n = 5;
    uint8_t buf[64];
    CHECK(zn_tcp_rx_read(&rx, &a, buf, 64, &n) == ZN_STATUS_OK && n == 0);
    CHECK(zn_tcp_rx_release(&rx, &a) == ZN_STATUS_OK);

    /* Data before take is refused by N30 and offered again at adopt. */
    zn_identity_t b = ident(21, 7);
    CHECK(zn_tcp_connect_start(&table, &b, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    pump();
    peer = peers[last_peer];
    uint32_t wpos = 0, rpos = 0;
    peer_write(peer, &wpos, 40);
    advance(2, true);
    CHECK(table.entries[21].pcb->refused_data != NULL);
    nsig = 0;
    CHECK(zn_tcp_rx_adopt(&rx, &table, &b) == ZN_STATUS_OK);
    CHECK(info_of(&b).queued == 40 && nsig == 1);
    CHECK(zn_tcp_rx_pcb(&rx, &b)->refused_data == NULL);
    /* Then the FIN comes after the data. */
    peers[last_peer] = NULL;
    tcp_arg(peer, NULL);
    tcp_err(peer, NULL);
    tcp_recv(peer, NULL);
    CHECK(tcp_close(peer) == ERR_OK);
    advance(600, true);
    CHECK(info_of(&b).fin == 1 && nsig == 1);
    CHECK(read_check(&b, &rpos, 64, NULL) && rpos == 40);
    CHECK(zn_tcp_rx_read(&rx, &b, buf, 64, &n) == ZN_STATUS_OK && n == 0);
    CHECK(zn_tcp_rx_release(&rx, &b) == ZN_STATUS_OK);

    /* Adopt errors leave both tables as they were. */
    zn_identity_t c = ident(22, 7);
    drop_tx = true;
    CHECK(zn_tcp_connect_start(&table, &c, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    CHECK(zn_tcp_rx_adopt(&rx, &table, &c) == ZN_STATUS_WOULD_BLOCK);
    CHECK(rx.entries[22].info.state == ZN_TCP_RX_FREE);
    zn_identity_t other = c;
    other.sequence++;
    CHECK(zn_tcp_rx_adopt(&rx, &table, &other) == ZN_STATUS_STALE);
    CHECK(zn_tcp_connect_cancel(&table, &c) == ZN_STATUS_OK);
    CHECK(zn_tcp_rx_adopt(&rx, &table, &c) == ZN_STATUS_CLOSED);
    CHECK(zn_tcp_connect_release(&table, &c) == ZN_STATUS_OK);
    drop_tx = false;
    /* BUSY: the index already holds a stream; the connect stays. */
    zn_identity_t d = ident(23, 7);
    CHECK(open_stream(&d) != NULL);
    zn_identity_t e = ident(23, 7);
    CHECK(zn_tcp_connect_start(&table, &e, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    pump();
    CHECK(zn_tcp_rx_adopt(&rx, &table, &e) == ZN_STATUS_BUSY);
    CHECK(table.entries[23].result.state == ZN_TCP_CONNECT_CONNECTED);
    CHECK(zn_tcp_connect_release(&table, &e) == ZN_STATUS_OK);
    CHECK(zn_tcp_rx_adopt(&rx, NULL, &d) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_release(&rx, &d) == ZN_STATUS_OK);
    CHECK(rx_empty());
    drain();
    CHECK(no_leak());
    finish();
}

static void case_reset_after_data(void) {
    start("a reset after queued bytes reads the bytes, then CLOSED");
    zn_identity_t id = ident(8, 7);
    struct tcp_pcb *peer = open_stream(&id);
    CHECK(peer != NULL);
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &id);
    CHECK(zn_tcp_rx_resolve(pcb->callback_arg, pcb) == 8);
    uint32_t wpos = 0, rpos = 0;
    peer_write(peer, &wpos, 500);
    advance(5, true);
    CHECK(info_of(&id).queued == 500 && nsig == 1);
    peers_close(); /* the peer aborts: a reset */
    advance(5, true);
    zn_tcp_rx_info_t r = info_of(&id);
    CHECK(r.state == ZN_TCP_RX_LOST && r.lwip_err == ERR_RST && r.status == ZN_STATUS_CLOSED);
    CHECK(r.queued == 500 && rx.entries[8].pcb == NULL && rx.entries[8].token == 0);
    CHECK(nsig == 2 && signals_for(8, id.sequence, ZN_TCP_RX_SIGNAL_LOST) == 1);
    CHECK(zn_tcp_rx_pcb(&rx, &id) == NULL);
    CHECK(read_check(&id, &rpos, 128, NULL) == false); /* data, then the error */
    CHECK(rpos == 500);
    uint8_t buf[8];
    size_t n;
    CHECK(zn_tcp_rx_read(&rx, &id, buf, 8, &n) == ZN_STATUS_CLOSED && n == 0);
    CHECK(zn_tcp_rx_cancel(&rx, &id) == ZN_STATUS_CLOSED);
    CHECK(zn_tcp_rx_release(&rx, &id) == ZN_STATUS_OK);

    /* A reset on an empty stream signals READABLE with LOST. */
    zn_identity_t id2 = ident(8, 7);
    nsig = 0;
    CHECK(open_stream(&id2) != NULL);
    peers_close();
    advance(5, true);
    CHECK(nsig == 1 &&
          signals_for(8, id2.sequence, ZN_TCP_RX_SIGNAL_LOST | ZN_TCP_RX_SIGNAL_READABLE) == 1);
    CHECK(zn_tcp_rx_read(&rx, &id2, buf, 8, &n) == ZN_STATUS_CLOSED);
    CHECK(zn_tcp_rx_release(&rx, &id2) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

/* The owner of both sides forwards sent and poll to the real N32 tcp_tx. */
static zn_tcp_tx_t txs[ZN_TCP_RX_INDICES];
static unsigned sent_calls, poll_calls;
static uint32_t hook_sent(void *ctx, uint16_t index, struct tcp_pcb *pcb, uint16_t len) {
    (void)ctx;
    sent_calls++;
    return zn_tcp_tx_sent(&txs[index], pcb, len);
}
static uint32_t hook_poll(void *ctx, uint16_t index, struct tcp_pcb *pcb) {
    (void)ctx;
    poll_calls++;
    return zn_tcp_tx_poll(&txs[index], pcb);
}

static void case_end(void) {
    start("sent and poll reach N32 hooks; cancel, interface and VM epoch end streams");
    zn_identity_t a = ident(1, 7), c = ident(4, 8);
    struct tcp_pcb *pa = open_stream(&a);
    struct tcp_pcb *pc = open_stream(&c);
    CHECK(pa != NULL && pc != NULL);
    uint32_t wa = 0, wc = 0;
    peer_write(pa, &wa, 200);
    advance(5, true);
    CHECK(nsig == 1);
    /* The stream context forwards sent and poll to N32 through the hooks;
     * tcp_tx itself installs nothing on the PCB. */
    zn_tcp_rx_hooks_t hooks = {.sent = hook_sent, .poll = hook_poll, .ctx = NULL};
    zn_tcp_rx_hooks(&rx, &hooks);
    sent_calls = poll_calls = 0;
    struct tcp_pcb *pcb_a = zn_tcp_rx_pcb(&rx, &a);
    CHECK(pcb_a->sent != NULL && pcb_a->poll != NULL && pcb_a->pollinterval == ZN_TCP_RX_POLL_INTERVAL);
    zn_tcp_tx_init(&txs[1]);
    uint32_t written = 0;
    CHECK(zn_tcp_tx_write(&txs[1], pcb_a, "ping", 4, &written) == ZN_STATUS_OK && written == 4);
    advance(1200, true); /* the peer acks on its delayed-ACK timer */
    CHECK(sent_calls >= 1 && poll_calls >= 1 && zn_tcp_tx_drained(&txs[1]));
    CHECK(signals_for(1, a.sequence, ZN_TCP_TX_WAKE_DRAINED << ZN_TCP_RX_SIGNAL_TX_SHIFT) == 1);
    unsigned tx_signals = nsig - 1;
    /* A sent or poll with a stale token or another PCB forwards nothing. */
    unsigned late = rx.late;
    CHECK(pcb_a->sent((void *)(uintptr_t)1, pcb_a, 4) == ERR_OK);
    CHECK(pcb_a->poll(pcb_a->callback_arg, pc) == ERR_OK);
    CHECK(rx.late == late + 2 && sent_calls >= 1 && nsig == 1 + tx_signals);

    /* The interface moved on to 8: a ends, c stays. */
    CHECK(zn_tcp_rx_interface(&rx, 8) == 1);
    zn_tcp_rx_info_t r = info_of(&a);
    CHECK(r.state == ZN_TCP_RX_ENDED && r.reason == ZN_TCP_RX_REASON_INTERFACE &&
          r.status == ZN_STATUS_CANCELLED && r.queued == 0);
    CHECK(rx.entries[1].pcb == NULL && rx.entries[1].chain == NULL && accounted());
    CHECK(nsig == 1 + tx_signals); /* a was already readable */
    uint8_t buf[8];
    size_t n;
    CHECK(zn_tcp_rx_read(&rx, &a, buf, 8, &n) == ZN_STATUS_CANCELLED);
    CHECK(zn_tcp_rx_interface(&rx, 8) == 0);
    CHECK(info_of(&c).state == ZN_TCP_RX_OPEN);
    /* Cancel c with nothing queued: READABLE once. */
    CHECK(zn_tcp_rx_cancel(&rx, &c) == ZN_STATUS_OK);
    CHECK(nsig == 2 + tx_signals && signals_for(4, c.sequence, ZN_TCP_RX_SIGNAL_READABLE) == 1);
    CHECK(zn_tcp_rx_cancel(&rx, &c) == ZN_STATUS_CLOSED);
    advance(50, true);
    unsigned calls = sent_calls + poll_calls;
    advance(3000, true);
    CHECK(sent_calls + poll_calls == calls); /* detached with the PCB */
    zn_tcp_rx_hooks(&rx, NULL);

    /* A VM reset frees ended and open entries of the old epoch only. */
    zn_identity_t d = ident(9, 8);
    d.vm_epoch = 2;
    CHECK(open_stream(&d) != NULL);
    CHECK(zn_tcp_rx_reset(&rx, 2) == 0);
    CHECK(rx.entries[1].info.state == ZN_TCP_RX_FREE && rx.entries[4].info.state == ZN_TCP_RX_FREE);
    CHECK(info_of(&d).state == ZN_TCP_RX_OPEN);
    zn_identity_t e = ident(11, 8);
    CHECK(open_stream(&e) != NULL);
    peer_write(peers[last_peer], &wc, 100);
    advance(5, true);
    CHECK(info_of(&e).queued == 100);
    CHECK(zn_tcp_rx_reset(&rx, 3) == 1 + 1);
    CHECK(rx_empty());
    drain();
    CHECK(no_leak());
    finish();
}

static void case_late(void) {
    start("late callbacks after release and reuse touch nothing");
    zn_identity_t a = ident(12, 7);
    CHECK(open_stream(&a) != NULL);
    struct tcp_pcb *pcb = zn_tcp_rx_pcb(&rx, &a);
    tcp_recv_fn old_recv = pcb->recv;
    tcp_err_fn old_err = pcb->errf;
    void *old_arg = pcb->callback_arg;
    CHECK(zn_tcp_rx_release(&rx, &a) == ZN_STATUS_OK);
    zn_identity_t b = ident(12, 7);
    struct tcp_pcb *peer = open_stream(&b);
    CHECK(peer != NULL);
    uint32_t wpos = 0;
    peer_write(peer, &wpos, 50);
    advance(5, true);
    CHECK(info_of(&b).queued == 50 && rx.late == 0);
    unsigned before = nsig;

    /* A recv for the old token on some PCB: it is freed, that PCB aborted. */
    struct tcp_pcb *stray = tcp_new_ip_type(IPADDR_TYPE_V4);
    CHECK(stray != NULL);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, 10, PBUF_RAM);
    CHECK(old_recv(old_arg, stray, p, ERR_OK) == ERR_ABRT);
    /* The new token with the wrong PCB is late too. */
    stray = tcp_new_ip_type(IPADDR_TYPE_V4);
    void *new_arg = zn_tcp_rx_pcb(&rx, &b)->callback_arg;
    CHECK(new_arg != old_arg);
    CHECK(old_recv(new_arg, stray, NULL, ERR_OK) == ERR_ABRT);
    CHECK(zn_tcp_rx_resolve(new_arg, stray) == -1 && zn_tcp_rx_resolve(old_arg, pcb) == -1);
    old_err(old_arg, ERR_RST);
    CHECK(rx.late == 3 && nsig == before);
    zn_tcp_rx_info_t r = info_of(&b);
    CHECK(r.state == ZN_TCP_RX_OPEN && r.queued == 50 && r.fin == 0);
    CHECK(zn_tcp_rx_release(&rx, &b) == ZN_STATUS_OK);
    CHECK(zn_tcp_rx_release(&rx, &b) == ZN_STATUS_STALE);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_pressure(void) {
    start_with("cleanup under pool and heap pressure frees every pbuf and PCB", 0xffff, 64);
    split_first = 52;
    split_piece = 64;
    enum { N = 2 }; /* two streams and their peers: MEMP_NUM_TCP_PCB is 5 */
    zn_identity_t ids[N];
    struct tcp_pcb *peer[N];
    uint32_t wpos[N] = {0};
    for (int i = 0; i < N; i++) {
        ids[i] = ident((uint16_t)(24 + i), 7);
        peer[i] = open_stream(&ids[i]);
        CHECK(peer[i] != NULL);
    }
    /* Stalled readers hold small pool pbufs until the pool runs out and
     * the wire drops frames. */
    for (int k = 0; k < 30; k++) {
        for (int i = 0; i < N; i++)
            peer_write(peer[i], &wpos[i], 400);
        advance(20, true);
    }
    CHECK(dropped_rx > 0 && rx.pool_pbufs > 0 && accounted());
    CHECK(live_pbuf_pool >= (int32_t)rx.pool_pbufs);
    /* Release one while heap allocations fail: the close may be refused
     * (no FIN segment) and falls back to abort. Either way nothing leaks. */
    fail_at = alloc_calls + 1;
    fail_len = 100000;
    CHECK(zn_tcp_rx_release(&rx, &ids[0]) == ZN_STATUS_OK);
    fail_at = 0;
    CHECK(rx.entries[24].chain == NULL && accounted());
    /* The pool recovered: the last reader reads everything sent. */
    uint32_t rpos = 0;
    for (int k = 0; k < 400 && rpos < wpos[1]; k++) {
        CHECK(read_check(&ids[1], &rpos, 512, NULL));
        advance(50, true);
    }
    CHECK(rpos == wpos[1]);
    CHECK(zn_tcp_rx_release(&rx, &ids[1]) == ZN_STATUS_OK);
    CHECK(rx_empty());
    drain();
    CHECK(no_leak() && live_pbuf_pool == 0);
    finish();
}

static void case_random(void) {
    start("random writes, reads and chains match a byte model");
    /* The differential: the stream must deliver exactly the bytes the peer
     * queued, in order, whatever the chain shapes, read sizes and timing. */
    uint32_t seeds = 0, bytes = 0, reads = 0;
    for (uint32_t seed = 1; seed <= 12; seed++) {
        rand_state = seed * 2654435761u;
        split_first = (harness_rand() & 1) ? 52 + harness_rand() % 40 : 0;
        split_piece = 16 + harness_rand() % 300;
        uint32_t smax = 64 + harness_rand() % 4000;
        zn_tcp_rx_init(&rx, record, NULL, smax, 2 + harness_rand() % 20);
        zn_identity_t id = ident((uint16_t)(seed % ZN_TCP_RX_INDICES), 7);
        struct tcp_pcb *peer = open_stream(&id);
        CHECK(peer != NULL);
        uint32_t wpos = 0, rpos = 0;
        uint32_t target = 20000 + harness_rand() % 20000;
        bool closed = false;
        /* 4000 random steps, then a finishing phase that writes, reads and
         * lets retransmit timers run until the peer's FIN is through. */
        for (int step = 0; step < 8000; step++) {
            unsigned op = step < 4000 ? harness_rand() % 4 : (unsigned)step % 3;
            if (op == 0 && wpos < target)
                peer_write(peer, &wpos, 1 + harness_rand() % 1500);
            else if (op == 1) {
                CHECK(read_check(&id, &rpos, 1 + harness_rand() % 900, &reads));
            } else
                advance(step < 4000 ? 1 + harness_rand() % 40 : 100, true);
            CHECK(accounted());
            CHECK(info_of(&id).queued <= (smax > TCP_WND ? smax : TCP_WND));
            if (wpos >= target && !closed && tcp_sndqueuelen(peer) == 0) {
                peers[last_peer] = NULL;
                tcp_arg(peer, NULL);
                tcp_err(peer, NULL);
                tcp_recv(peer, NULL);
                CHECK(tcp_close(peer) == ERR_OK);
                closed = true;
            }
            if (closed && rpos == wpos && info_of(&id).fin)
                break;
        }
        CHECK(closed && rpos == wpos && info_of(&id).fin == 1);
        size_t n;
        uint8_t b;
        CHECK(zn_tcp_rx_read(&rx, &id, &b, 1, &n) == ZN_STATUS_OK && n == 0);
        CHECK(zn_tcp_rx_release(&rx, &id) == ZN_STATUS_OK);
        seeds++;
        bytes += wpos;
        advance(2 * TCP_MSL + 1000, true);
    }
    printf("note random: %u seeds, %u bytes, 0 differences\n", seeds, bytes);
    (void)reads;
    drain();
    CHECK(no_leak());
    finish();
}

static void case_init(void) {
    start("init rejects bad limits");
    zn_tcp_rx_t t;
    CHECK(zn_tcp_rx_init(&t, NULL, NULL, 10, 10) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_init(&t, record, NULL, 0, 10) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_init(&t, record, NULL, 0x10000, 10) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_init(&t, record, NULL, 10, 0) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_init(NULL, record, NULL, 10, 10) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_init(&rx, record, NULL, 0xffff, 1) == ZN_STATUS_OK);
    zn_identity_t id = ident(0, 7);
    zn_tcp_rx_info_t r;
    CHECK(zn_tcp_rx_info(&rx, &id, &r) == ZN_STATUS_STALE);
    CHECK(zn_tcp_rx_pcb(&rx, &id) == NULL);
    CHECK(zn_tcp_rx_release(&rx, &id) == ZN_STATUS_STALE);
    CHECK(zn_tcp_rx_cancel(&rx, &id) == ZN_STATUS_STALE);
    CHECK(zn_tcp_rx_resolve(NULL, NULL) == -1);
    finish();
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("tcp rx host tests: lwIP %s\n", LWIP_VERSION_STRING);
    case_init();
    case_credit();
    case_chained();
    case_oversized();
    case_bounded();
    case_eof();
    case_before_take();
    case_reset_after_data();
    case_end();
    case_late();
    case_pressure();
    case_random();
    if (failures != 0) {
        printf("tcp rx host tests: %d failed\n", failures);
        return 1;
    }
    printf("tcp rx host tests: ok\n");
    return 0;
}

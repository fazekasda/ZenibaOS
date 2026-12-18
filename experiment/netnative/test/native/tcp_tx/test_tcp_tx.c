/* N32: host tests for firmware/net/tcp_tx.c over the pinned raw lwIP core.
 *
 * The fakes follow the N07 harness and the N30 test: a clock only the test
 * advances, starting below the u32 wrap; an IP-layer netif whose output
 * goes to a fixed wire queue that the test loops back into the same stack
 * (or drops); and mem_malloc and memp_malloc wrapped at link time so a case
 * can fail chosen allocations and every case checks for leaks. The stream
 * is a real tcp_connect.c (N30) connect handed over by take; the peer is a
 * listener on the same stack that records every byte it receives.
 *
 * The test's common context stands in for the stream context of N31 and
 * N33: it owns tcp_arg, recv, err, sent and poll and forwards sent and poll
 * to tcp_tx. tcp_tx itself installs nothing.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "tcp tx host tests: ok".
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
static int32_t live_heap, live_pool, live_tcp;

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
    return p;
}

void __wrap_memp_free(memp_t type, void *mem) {
    if (mem != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool--;
    if (mem != NULL && type == MEMP_TCP_PCB)
        live_tcp--;
    __real_memp_free(type, mem);
}

/* Fail every allocation from the next one on, or stop failing. */
static void starve(bool on) {
    fail_at = on ? alloc_calls + 1 : 0;
    fail_len = on ? 0xffffffffu : 1;
}

#define WIRE_SLOTS 128
#define FRAME_MAX 1600
struct frame {
    uint16_t len;
    uint8_t data[FRAME_MAX];
};
static struct netif nif;
static struct frame wire[WIRE_SLOTS];
static unsigned wire_head, wire_count;
static bool drop_tx;
static uint32_t frames_out;

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    frames_out++;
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

static void pump(void) {
    unsigned guard = 0;
    while (wire_count > 0 && guard++ < 10000) {
        struct frame *f = &wire[wire_head];
        wire_head = (wire_head + 1) % WIRE_SLOTS;
        wire_count--;
        struct pbuf *p = pbuf_alloc(PBUF_RAW, f->len, PBUF_POOL);
        if (p == NULL)
            continue;
        pbuf_take(p, f->data, f->len);
        if (nif.input(p, &nif) != ERR_OK)
            pbuf_free(p);
    }
}

static void advance(uint32_t ms, bool loop_wire) {
    for (uint32_t i = 0; i < ms; i++) {
        if (loop_wire)
            pump(); // frames in flight arrive before any timer runs
        now_ms++;
        sys_check_timeouts();
        if (loop_wire)
            pump();
    }
}

/* ---- the peer: a listener that records what it receives ---------------- */

#define HOST_ADDR PP_HTONL(LWIP_MAKEU32(10, 0, 0, 1))
#define PORT_OPEN 80
#define RX_MAX (1u << 20)

static struct tcp_pcb *listener, *peer;
static uint8_t rx[RX_MAX];
static uint32_t rx_len;
static bool rx_overflow;

static void peer_err(void *arg, err_t err) {
    (void)arg;
    (void)err;
    peer = NULL;
}

static err_t peer_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)arg;
    (void)err;
    if (p == NULL)
        return ERR_OK;
    if (rx_len + p->tot_len > RX_MAX)
        rx_overflow = true;
    else
        rx_len += pbuf_copy_partial(p, rx + rx_len, p->tot_len, 0);
    tcp_recved(pcb, p->tot_len);
    pbuf_free(p);
    return ERR_OK;
}

static err_t peer_accept(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    if (err != ERR_OK || pcb == NULL || peer != NULL)
        return ERR_VAL;
    peer = pcb;
    tcp_err(pcb, peer_err);
    tcp_recv(pcb, peer_recv);
    return ERR_OK;
}

static void peer_close(void) {
    if (peer != NULL) {
        struct tcp_pcb *p = peer;
        peer = NULL;
        tcp_err(p, NULL);
        tcp_recv(p, NULL);
        tcp_abort(p);
    }
}

/* The byte at stream offset i. */
static uint8_t pattern(uint32_t i) { return (uint8_t)(i * 7u + (i >> 8) + 3u); }

static bool rx_is_prefix(uint32_t n) {
    if (rx_overflow || rx_len != n)
        return false;
    for (uint32_t i = 0; i < n; i++)
        if (rx[i] != pattern(i))
            return false;
    return true;
}

/* ---- the common context (stands in for N31 and N33) -------------------- */

static void signal_sink(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
}

struct stream {
    struct tcp_pcb *pcb;
    zn_tcp_tx_t tx;
    uint32_t writable, drained, sent_calls, polls;
    bool lost;
};

static err_t ctx_sent(void *arg, struct tcp_pcb *pcb, u16_t len) {
    struct stream *s = arg;
    s->sent_calls++;
    uint32_t f = zn_tcp_tx_sent(&s->tx, pcb, len);
    if (f & ZN_TCP_TX_WAKE_WRITABLE)
        s->writable++;
    if (f & ZN_TCP_TX_WAKE_DRAINED)
        s->drained++;
    return ERR_OK;
}

static err_t ctx_poll(void *arg, struct tcp_pcb *pcb) {
    struct stream *s = arg;
    s->polls++;
    if (zn_tcp_tx_poll(&s->tx, pcb) & ZN_TCP_TX_WAKE_WRITABLE)
        s->writable++;
    return ERR_OK;
}

static err_t ctx_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)arg;
    (void)err;
    if (p != NULL) {
        tcp_recved(pcb, p->tot_len);
        pbuf_free(p);
    }
    return ERR_OK;
}

static void ctx_err(void *arg, err_t err) {
    struct stream *s = arg;
    (void)err;
    s->pcb = NULL;
    s->lost = true;
}

static zn_tcp_connect_t table;
static int32_t base_heap, base_pool, base_tcp;
static uint32_t sequence = 1;

/* Connects through N30 and takes the PCB. The result (peer_fin) is read
 * before take, and the handlers are installed with take, under the one
 * "lock" the test runs in. */
static struct stream *last_stream;

static void close_stream(struct stream *s);

static bool open_stream(struct stream *s) {
    memset(s, 0, sizeof(*s));
    last_stream = s;
    zn_identity_t id = {.vm_epoch = 1, .generation = 3, .interface_epoch = 7,
                        .sequence = sequence++, .index = 5, .slot = 2, .reserved = 0};
    if (zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) != ZN_STATUS_OK)
        return false;
    pump();
    zn_tcp_connect_result_t r;
    if (zn_tcp_connect_result(&table, &id, &r) != ZN_STATUS_OK ||
        r.state != ZN_TCP_CONNECT_CONNECTED || r.peer_fin != 0)
        return false;
    if (zn_tcp_connect_take(&table, &id, &s->pcb) != ZN_STATUS_OK)
        return false;
    zn_tcp_tx_init(&s->tx);
    tcp_arg(s->pcb, s);
    tcp_recv(s->pcb, ctx_recv);
    tcp_err(s->pcb, ctx_err);
    tcp_sent(s->pcb, ctx_sent);
    tcp_poll(s->pcb, ctx_poll, 1);
    return peer != NULL;
}

static void close_stream(struct stream *s) {
    if (s->pcb != NULL) {
        struct tcp_pcb *p = s->pcb;
        s->pcb = NULL;
        tcp_arg(p, NULL);
        tcp_recv(p, NULL);
        tcp_err(p, NULL);
        tcp_sent(p, NULL);
        tcp_poll(p, NULL, 0);
        tcp_abort(p);
    }
}

static void start(const char *name) {
    static bool ready;
    current = name;
    wire_head = wire_count = 0;
    drop_tx = false;
    starve(false);
    rx_len = 0;
    rx_overflow = false;
    if (last_stream != NULL)
        close_stream(last_stream); // left open by a failed case
    peer_close();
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
    netif_set_up(&nif);
    zn_tcp_connect_init(&table, signal_sink, NULL);
    base_heap = live_heap;
    base_pool = live_pool;
    base_tcp = live_tcp;
}

static void drain(struct stream *s) {
    starve(false);
    drop_tx = false;
    close_stream(s);
    peer_close();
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

static bool handlers_ours(const struct stream *s) {
    const struct tcp_pcb *p = s->pcb;
    return p->callback_arg == s && p->recv == ctx_recv && p->errf == ctx_err &&
           p->sent == ctx_sent && p->poll == ctx_poll;
}

static void finish(void) { printf("ok   %s\n", current); }

static uint8_t src[1u << 17];

static void fill_src(uint32_t from, uint32_t n) {
    for (uint32_t i = 0; i < n; i++)
        src[i] = pattern(from + i);
}

/* ---- the V1 reference: modlwip lwip_tcp_send with P07, timeout 0 -------- */

/* Transcribed from the pinned extmod/modlwip.c with
 * experiment/network-service/c/modlwip-nonblocking-send.patch, for an
 * established non-blocking socket with no pending error. Returns the count,
 * -1 for EAGAIN or -2 for any other error. */
static int32_t v1_send(struct tcp_pcb *pcb, const uint8_t *buf, uint32_t len) {
    u16_t available = tcp_sndbuf(pcb);
    if (available == 0)
        return -1;
    u16_t write_len = (u16_t)(len < available ? len : available);
    err_t err = ERR_OK;
    for (int i = 0; i < 200; ++i) {
        err = tcp_write(pcb, buf, write_len, TCP_WRITE_FLAG_COPY);
        if (err != ERR_MEM)
            break;
        err = tcp_output(pcb);
        if (err != ERR_OK)
            break;
        return -1; /* P07: socket->timeout == 0 */
    }
    if (err == ERR_OK)
        err = tcp_output_nagle(pcb);
    if (err != ERR_OK)
        return -2;
    return write_len;
}

static int32_t zn_send(struct stream *s, const uint8_t *buf, uint32_t len) {
    uint32_t w = 0xdead;
    zn_status_t st = zn_tcp_tx_write(&s->tx, s->pcb, buf, len, &w);
    if (st == ZN_STATUS_OK)
        return (int32_t)w;
    if (w != 0)
        return -3;
    return st == ZN_STATUS_WOULD_BLOCK ? -1 : -2;
}

/* Pumps the wire and moves time on in small steps until cond holds. */
#define SETTLE(cond, ms)                                                     \
    do {                                                                     \
        pump();                                                              \
        for (uint32_t t_ = 0; !(cond) && t_ < (ms); t_++)                    \
            advance(1, true);                                                \
    } while (0)

/* ---- cases -------------------------------------------------------------- */

static void case_short(void) {
    start("short writes take what fits and one ACK wakes the writer");
    static struct stream s;
    CHECK(open_stream(&s));
    const uint32_t total = 20000;
    fill_src(0, total);
    uint32_t w = 0;
    CHECK(tcp_sndbuf(s.pcb) == TCP_SND_BUF);
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src, total, &w) == ZN_STATUS_OK);
    CHECK(w == TCP_SND_BUF && w < total);
    CHECK(s.tx.accepted == w && s.tx.in_flight == w && !zn_tcp_tx_drained(&s.tx));
    CHECK(tcp_sndbuf(s.pcb) == 0);
    /* Full: nothing is accepted and the wakeup is armed. */
    uint32_t w2 = 0xdead;
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src + w, total - w, &w2) == ZN_STATUS_WOULD_BLOCK);
    CHECK(w2 == 0 && s.tx.full == 1 && s.tx.armed == 1);
    /* V1 oddity kept: len 0 on a full buffer is WOULD_BLOCK, as V1 says EAGAIN. */
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src, 0, &w2) == ZN_STATUS_WOULD_BLOCK && w2 == 0);
    CHECK(v1_send(s.pcb, src, 0) == -1);
    CHECK(s.writable == 0 && s.tx.wakes == 0);
    SETTLE(s.writable > 0, 2000);
    CHECK(s.writable == 1 && s.tx.wakes == 1 && s.tx.armed == 0);
    /* More ACKs give no second wake. */
    SETTLE(zn_tcp_tx_drained(&s.tx), 2000);
    CHECK(s.writable == 1 && s.drained == 1 && s.tx.acked == w);
    uint32_t sent = w;
    for (unsigned guard = 0; sent < total && guard < 2000; guard++) {
        zn_status_t st = zn_tcp_tx_write(&s.tx, s.pcb, src + sent, total - sent, &w);
        if (st == ZN_STATUS_OK) {
            CHECK(w > 0 && w <= total - sent);
            sent += w;
        } else {
            CHECK(st == ZN_STATUS_WOULD_BLOCK && w == 0);
            uint32_t before = s.writable;
            SETTLE(s.writable > before, 2000);
            CHECK(s.writable == before + 1);
        }
    }
    CHECK(sent == total);
    SETTLE(zn_tcp_tx_drained(&s.tx) && rx_len == total, 3000);
    CHECK(rx_is_prefix(total));
    CHECK(s.tx.accepted == total && s.tx.acked == total && s.tx.in_flight == 0);
    /* Two refusals (the len 0 one included) came before the first wake. */
    CHECK(s.tx.wakes == s.tx.full + s.tx.mem - 1 && s.writable == s.tx.wakes);
    CHECK(handlers_ours(&s));
    drain(&s);
    CHECK(no_leak());
    finish();
}

static void case_unarmed(void) {
    start("an unarmed stream gets no wake and len 0 calls nothing");
    static struct stream s;
    CHECK(open_stream(&s));
    fill_src(0, 20);
    uint32_t w = 0xdead;
    u16_t buf = tcp_sndbuf(s.pcb), qlen = tcp_sndqueuelen(s.pcb);
    uint32_t frames = frames_out;
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src, 0, &w) == ZN_STATUS_OK && w == 0);
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, NULL, 0, &w) == ZN_STATUS_OK && w == 0);
    CHECK(tcp_sndbuf(s.pcb) == buf && tcp_sndqueuelen(s.pcb) == qlen && frames_out == frames);
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src, 10, &w) == ZN_STATUS_OK && w == 10);
    /* Nagle holds a small write while one is unacknowledged, as in V1. */
    CHECK(s.pcb->unacked != NULL);
    frames = frames_out;
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src + 10, 10, &w) == ZN_STATUS_OK && w == 10);
    CHECK(frames_out == frames && s.pcb->unsent != NULL);
    SETTLE(zn_tcp_tx_drained(&s.tx), 2000);
    CHECK(s.writable == 0 && s.tx.wakes == 0 && s.sent_calls >= 1 && s.drained >= 1);
    /* lwIP reporting more than is in flight never goes below zero. */
    CHECK(zn_tcp_tx_sent(&s.tx, s.pcb, 500) == 0);
    CHECK(s.tx.acked == 20 && s.tx.in_flight == 0);
    CHECK(zn_tcp_tx_poll(&s.tx, s.pcb) == 0);
    CHECK(rx_is_prefix(20));
    CHECK(handlers_ours(&s));
    drain(&s);
    CHECK(no_leak());
    finish();
}

static void case_segments(void) {
    start("segment exhaustion with space left refuses, repeats and resumes once");
    static struct stream s;
    CHECK(open_stream(&s));
    tcp_nagle_disable(s.pcb);
    const uint32_t total = 3000;
    fill_src(0, total);
    drop_tx = true;
    uint32_t sent = 0, w = 0;
    zn_status_t st = ZN_STATUS_OK;
    for (unsigned i = 0; i < 200 && st == ZN_STATUS_OK; i++) {
        st = zn_tcp_tx_write(&s.tx, s.pcb, src + sent, 1, &w);
        sent += w;
    }
    CHECK(st == ZN_STATUS_WOULD_BLOCK && w == 0);
    CHECK(s.tx.mem == 1 && s.tx.full == 0 && s.tx.armed == 1);
    u16_t buf = tcp_sndbuf(s.pcb), qlen = tcp_sndqueuelen(s.pcb);
    CHECK(buf > 0 && buf == TCP_SND_BUF - sent);
    CHECK(qlen >= TCP_SND_QUEUELEN);
    CHECK(s.tx.last_output_err == ERR_OK);
    /* Repeated ERR_MEM: each write refuses at once and queues nothing. */
    for (unsigned i = 0; i < 5; i++) {
        uint32_t w2 = 0xdead;
        CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src + sent, total - sent, &w2) == ZN_STATUS_WOULD_BLOCK);
        CHECK(w2 == 0);
    }
    CHECK(s.tx.mem == 6 && tcp_sndbuf(s.pcb) == buf && tcp_sndqueuelen(s.pcb) == qlen);
    CHECK(s.tx.accepted == sent);
    /* No room yet: a poll flushes but does not wake. */
    CHECK(zn_tcp_tx_poll(&s.tx, s.pcb) == 0 && s.tx.armed == 1);
    CHECK(s.writable == 0);
    drop_tx = false;
    SETTLE(s.writable > 0, 10000);
    CHECK(s.writable == 1 && s.tx.armed == 0);
    for (unsigned guard = 0; sent < total && guard < 5000; guard++) {
        st = zn_tcp_tx_write(&s.tx, s.pcb, src + sent, total - sent < 7 ? total - sent : 7, &w);
        if (st == ZN_STATUS_OK) {
            sent += w;
        } else {
            CHECK(st == ZN_STATUS_WOULD_BLOCK);
            uint32_t before = s.writable;
            SETTLE(s.writable > before, 10000);
            CHECK(s.writable == before + 1);
        }
    }
    CHECK(sent == total);
    SETTLE(zn_tcp_tx_drained(&s.tx) && rx_len == total, 10000);
    CHECK(rx_is_prefix(total));
    /* Six refusals came before the first wake; every later one woke once. */
    CHECK(s.tx.wakes == s.tx.full + s.tx.mem - 5 && s.writable == s.tx.wakes);
    CHECK(handlers_ours(&s));
    drain(&s);
    CHECK(no_leak());
    finish();
}

static void case_heap(void) {
    start("pbuf exhaustion with space left refuses each time and wakes at the next poll");
    static struct stream s;
    CHECK(open_stream(&s));
    fill_src(0, 600);
    uint32_t w = 0;
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src, 100, &w) == ZN_STATUS_OK && w == 100);
    SETTLE(zn_tcp_tx_drained(&s.tx), 2000);
    u16_t buf = tcp_sndbuf(s.pcb), qlen = tcp_sndqueuelen(s.pcb);
    starve(true);
    for (unsigned i = 0; i < 3; i++) {
        uint32_t w2 = 0xdead;
        CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src + 100, 500, &w2) == ZN_STATUS_WOULD_BLOCK);
        CHECK(w2 == 0);
    }
    CHECK(s.tx.mem == 3 && s.tx.full == 0 && s.tx.armed == 1 && alloc_refused > 0);
    CHECK(tcp_sndbuf(s.pcb) == buf && buf > 0 && tcp_sndqueuelen(s.pcb) == qlen);
    CHECK(s.tx.accepted == 100);
    /* Neither limit is reached: the next poll wakes, once. */
    CHECK(zn_tcp_tx_poll(&s.tx, s.pcb) == ZN_TCP_TX_WAKE_WRITABLE);
    CHECK(zn_tcp_tx_poll(&s.tx, s.pcb) == 0 && s.tx.wakes == 1);
    starve(false);
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src + 100, 500, &w) == ZN_STATUS_OK && w == 500);
    SETTLE(zn_tcp_tx_drained(&s.tx) && rx_len == 600, 2000);
    CHECK(rx_is_prefix(600));
    CHECK(handlers_ours(&s));
    drain(&s);
    CHECK(no_leak());
    finish();
}

static void case_output(void) {
    start("a failed flush after an accepted write never reports the bytes as unsent");
    static struct stream s;
    CHECK(open_stream(&s));
    fill_src(0, 1250);
    uint32_t w = 0;
    netif_set_down(&nif);
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src, 300, &w) == ZN_STATUS_OK && w == 300);
    CHECK(s.tx.last_output_err == ERR_RTE && s.tx.accepted == 300);
    /* The V1 function reports the same situation as an error. */
    CHECK(v1_send(s.pcb, src + 300, 50) == -2);
    /* That V1 call queued its 50 bytes anyway; count them as sent. */
    s.tx.accepted += 50;
    s.tx.in_flight += 50;
    /* ERR_MEM (more than the unsent segment can take), then a flush that
     * fails: nothing is queued and the error
     * comes back, as in V1. */
    starve(true);
    uint32_t w2 = 0xdead;
    zn_status_t st = zn_tcp_tx_write(&s.tx, s.pcb, src + 350, 900, &w2);
    starve(false);
    CHECK(st == ZN_STATUS_IO && w2 == 0 && s.tx.last_output_err == ERR_RTE);
    CHECK(s.tx.accepted == 350 && s.tx.armed == 1);
    netif_set_up(&nif);
    /* lwIP's poll timer sends the queued bytes; nothing is sent twice. */
    SETTLE(zn_tcp_tx_drained(&s.tx) && rx_len == 350, 5000);
    CHECK(rx_is_prefix(350));
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src + 350, 900, &w) == ZN_STATUS_OK && w == 900);
    SETTLE(zn_tcp_tx_drained(&s.tx) && rx_len == 1250, 2000);
    CHECK(rx_is_prefix(1250));
    CHECK(handlers_ours(&s));
    drain(&s);
    CHECK(no_leak());
    finish();
}

static void case_closed(void) {
    start("closed and invalid writes accept nothing");
    static struct stream s;
    CHECK(open_stream(&s));
    fill_src(0, 10);
    uint32_t w = 0xdead;
    CHECK(zn_tcp_tx_write(NULL, s.pcb, src, 10, &w) == ZN_STATUS_INVALID && w == 0);
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src, 10, NULL) == ZN_STATUS_INVALID);
    w = 0xdead;
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, NULL, 10, &w) == ZN_STATUS_INVALID && w == 0);
    w = 0xdead;
    CHECK(zn_tcp_tx_write(&s.tx, NULL, src, 10, &w) == ZN_STATUS_CLOSED && w == 0);
    CHECK(zn_tcp_tx_sent(NULL, s.pcb, 10) == 0 && zn_tcp_tx_poll(NULL, s.pcb) == 0);
    CHECK(zn_tcp_tx_poll(&s.tx, NULL) == 0 && !zn_tcp_tx_drained(NULL));
    CHECK(s.tx.accepted == 0 && s.tx.armed == 0);
    /* The local side closed: lwIP refuses with ERR_CONN. */
    CHECK(tcp_shutdown(s.pcb, 0, 1) == ERR_OK);
    w = 0xdead;
    CHECK(zn_tcp_tx_write(&s.tx, s.pcb, src, 10, &w) == ZN_STATUS_CLOSED && w == 0);
    CHECK(s.tx.accepted == 0 && s.tx.armed == 0);
    CHECK(handlers_ours(&s));
    pump();
    CHECK(rx_len == 0);
    drain(&s);
    CHECK(no_leak());
    finish();
}

/* ---- differential against the V1 reference ------------------------------ */

#define STEPS 1000
#define SEEDS 64
static int32_t trace[2][STEPS];
static uint32_t trace_len[STEPS], mem_refusals;
static uint32_t trace_total[2], trace_rx[2];
static uint32_t phase_base;

static bool run_script(int which, uint32_t seed, struct stream *s) {
    uint32_t r = seed, total = 0, fail_skip = 0, fail_n = 0;
    while (now_ms % 1000 != phase_base)
        advance(1, true);
    if (!open_stream(s))
        return false;
    for (unsigned i = 0; i < STEPS; i++) {
        r = r * 1664525u + 1013904223u;
        uint32_t op = (r >> 24) % 10, arg = r >> 8;
        int32_t out = 0;
        if (op <= 5) {
            uint32_t len = 1 + arg % (op == 0 ? 9000 : 900);
            fill_src(total, len);
            if (fail_n > 0) {
                fail_at = alloc_calls + 1 + fail_skip;
                fail_len = fail_n;
            }
            trace_len[i] = len;
            out = which == 0 ? v1_send(s->pcb, src, len) : zn_send(s, src, len);
            starve(false);
            fail_n = 0;
            if (out > 0)
                total += (uint32_t)out;
        } else if (op == 6) {
            pump();
        } else if (op == 7) {
            fail_skip = arg % 3;
            fail_n = 1 + (arg >> 4) % 4;
        } else if (op == 8) {
            if (arg & 1)
                tcp_nagle_disable(s->pcb);
            else
                tcp_nagle_enable(s->pcb);
        } else {
            advance(250, true);
        }
        trace[which][i] = out;
    }
    starve(false);
    SETTLE(rx_len == total && s->pcb->unacked == NULL && s->pcb->unsent == NULL, 20000);
    trace_total[which] = total;
    trace_rx[which] = rx_len;
    if (which == 1)
        mem_refusals += s->tx.mem;
    /* Every byte the peer got is the next byte of the stream: none lost,
     * none twice. A script can stall short of total: the peer shares the
     * 8000-byte lwIP heap with the stream, and once the copied send data
     * fills it the peer cannot allocate its ACK (see the PR notes). */
    return rx_len <= total && rx_is_prefix(rx_len);
}

static void case_differential(void) {
    start("writes match V1 modlwip with P07 on random scripts");
    phase_base = now_ms % 1000;
    unsigned steps = 0, differ = 0, accepted = 0, shorts = 0, again = 0, errors = 0;
    unsigned delivered = 0;
    mem_refusals = 0;
    for (uint32_t seed = 1; seed <= SEEDS; seed++) {
        for (int which = 0; which < 2; which++) {
            static struct stream s;
            rx_len = 0;
            rand_state = seed;
            bool ok = run_script(which, seed, &s);
            if (!ok)
                printf("     seed %u %s: the peer got bytes out of order or twice\n", seed,
                       which ? "zn" : "v1");
            CHECK(ok);
            drain(&s);
            CHECK(no_leak());
        }
        CHECK(trace_total[0] == trace_total[1] && trace_rx[0] == trace_rx[1]);
        if (trace_rx[1] == trace_total[1])
            delivered++;
        for (unsigned i = 0; i < STEPS; i++) {
            steps++;
            if (trace[0][i] != trace[1][i]) {
                if (differ < 5)
                    printf("     seed %u step %u: v1 %d zn %d\n", seed, i, trace[0][i], trace[1][i]);
                differ++;
            }
            if (trace[1][i] > 0)
                accepted++;
            if (trace[1][i] > 0 && (uint32_t)trace[1][i] < trace_len[i])
                shorts++;
            if (trace[1][i] == -1)
                again++;
            if (trace[1][i] < -1)
                errors++;
        }
    }
    printf("note differential scripts %u steps %u accepted %u short %u eagain %u "
           "err_mem %u errors %u fully delivered %u differ %u\n",
           SEEDS, steps, accepted, shorts, again, mem_refusals, errors, delivered, differ);
    CHECK(differ == 0);
    CHECK(accepted > 1000 && shorts > 100 && again > 100 && mem_refusals > 100);
    CHECK(delivered > SEEDS / 4);
    finish();
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("tcp tx host tests: lwIP %s\n", LWIP_VERSION_STRING);
    case_short();
    case_unarmed();
    case_segments();
    case_heap();
    case_output();
    case_closed();
    case_differential();
    if (failures != 0) {
        printf("tcp tx host tests: %d failed\n", failures);
        return 1;
    }
    printf("tcp tx host tests: ok\n");
    return 0;
}

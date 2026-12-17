/* N07: the pinned raw lwIP core on the host, without a board.
 *
 * The harness links the unmodified lwIP 2.2.1 core sources pinned in
 * reference/tufty2350/sources.nix with three fakes:
 *
 *   clock       sys_now() returns a counter that only the test advances.
 *               The counter starts just below the u32 wrap, so every
 *               timer test also crosses it.
 *   netif       an IP-layer interface. Output copies each packet into a
 *               fixed queue (the wire); the test delivers frames from it
 *               or from its own packet builder. Output can fail, the link
 *               and the interface can go down and the queue can fill.
 *   allocation  mem_malloc and memp_malloc are wrapped at link time
 *               (-Wl,--wrap). The real lwIP heap and pools stay in use;
 *               the wrapper can fail the n-th allocation and counts live
 *               blocks so every case checks for leaks.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>" and the run
 * ends with "lwip host tests: ok" when all passed. Building with
 * -DMUTANT=<n> breaks one fake on purpose; run.sh requires each mutant
 * to fail.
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
#include "lwip/priv/tcp_priv.h" /* TCP_MSL */
#include "lwip/tcp.h"
#include "lwip/timeouts.h"
#include "lwip/udp.h"

#ifndef MUTANT
#define MUTANT 0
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

/* ---- deterministic random numbers --------------------------------------- */

static uint32_t rand_state;

unsigned int harness_rand(void) {
    rand_state = rand_state * 1103515245u + 12345u;
    return rand_state >> 8;
}

/* ---- fake clock --------------------------------------------------------- */

#define CLOCK_START 0xfffff000u
static uint32_t now_ms;

u32_t sys_now(void) {
#if MUTANT == 1
    /* Mutant 1: the clock lags one millisecond. */
    return now_ms - 1u;
#else
    return now_ms;
#endif
}

/* ---- fake allocation ---------------------------------------------------- */

void *__real_mem_malloc(mem_size_t size);
void __real_mem_free(void *mem);
void *__real_memp_malloc(memp_t type);
void __real_memp_free(memp_t type, void *mem);

static uint32_t alloc_calls;   /* every attempt, heap and pools */
static uint32_t fail_at;       /* first attempt to fail; 0 = never */
static uint32_t fail_len;      /* how many attempts in a row fail */
static uint32_t alloc_refused; /* attempts the fake failed */
static int32_t live_heap, live_pool; /* pool blocks other than timeouts */
static int32_t live_timeouts;        /* MEMP_SYS_TIMEOUT entries */

static bool alloc_fails(void) {
    alloc_calls++;
#if MUTANT == 3
    /* Mutant 3: fault injection does nothing. */
    return false;
#else
    if (fail_at != 0 && alloc_calls >= fail_at && alloc_calls - fail_at < fail_len) {
        alloc_refused++;
        return true;
    }
    return false;
#endif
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
    /* lwIP asserts when it cannot re-arm a cyclic timer (timeouts.c,
     * sys_timeout), and without assertions the timer stops for good. That
     * pool is sized statically and never failed here; see the README. */
    if (type != MEMP_SYS_TIMEOUT && alloc_fails())
        return NULL;
    void *p = __real_memp_malloc(type);
    if (p != NULL && type == MEMP_SYS_TIMEOUT)
        live_timeouts++;
    else if (p != NULL)
        live_pool++;
    return p;
}

void __wrap_memp_free(memp_t type, void *mem) {
    if (mem != NULL && type == MEMP_SYS_TIMEOUT)
        live_timeouts--;
    else if (mem != NULL)
        live_pool--;
    __real_memp_free(type, mem);
}

/* ---- fake netif and wire ------------------------------------------------ */

#define WIRE_SLOTS 32
#define FRAME_MAX 1600

struct frame {
    uint16_t len;
    uint32_t at; /* sys_now() when lwIP sent it */
    uint8_t data[FRAME_MAX];
};

static struct netif nif;
static struct frame wire[WIRE_SLOTS];
static unsigned wire_head, wire_count;
static err_t output_result; /* ERR_OK, or the error the driver reports */
static unsigned tx_frames, tx_dropped_full, rx_dropped_alloc;
static bool drop_tx; /* lose every sent frame, as on a dead link */

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
#if MUTANT == 4
    /* Mutant 4: the driver error is never reported. */
#else
    if (output_result != ERR_OK)
        return output_result;
#endif
    tx_frames++;
    if (drop_tx)
        return ERR_OK;
    if (wire_count == WIRE_SLOTS || p->tot_len > FRAME_MAX) {
        tx_dropped_full++;
        return ERR_OK; /* a driver drops on a full ring; lwIP retransmits */
    }
    struct frame *f = &wire[(wire_head + wire_count) % WIRE_SLOTS];
    f->len = (uint16_t)pbuf_copy_partial(p, f->data, p->tot_len, 0);
    f->at = now_ms;
    wire_count++;
    return ERR_OK;
}

static err_t fake_init(struct netif *n) {
    n->name[0] = 'h';
    n->name[1] = 't';
    n->output = fake_output;
    n->mtu = 1500;
    n->flags = 0;
    return ERR_OK;
}

static bool wire_pop(struct frame *out) {
    if (wire_count == 0)
        return false;
    *out = wire[wire_head];
    wire_head = (wire_head + 1) % WIRE_SLOTS;
    wire_count--;
    return true;
}

/* Hands one frame to lwIP as a driver would: a pool pbuf, then input. */
static bool deliver(const uint8_t *data, uint16_t len) {
    struct pbuf *p = pbuf_alloc(PBUF_RAW, len, PBUF_POOL);
    if (p == NULL) {
        rx_dropped_alloc++;
        return false;
    }
    pbuf_take(p, data, len);
#if MUTANT == 2
    /* Mutant 2: the netif flips the last byte on receive. */
    if (len > 0)
        pbuf_put_at(p, (u16_t)(len - 1), (u8_t)(pbuf_get_at(p, (u16_t)(len - 1)) ^ 0x01));
#endif
    if (nif.input(p, &nif) != ERR_OK)
        pbuf_free(p);
    return true;
}

/* Delivers queued frames back into the stack (the stack talks to itself
 * through its own address) until the wire is empty. */
static void pump(void) {
    struct frame f;
    unsigned guard = 0;
    while (wire_pop(&f) && guard++ < 10000)
        deliver(f.data, f.len);
}

/* Advances the clock one millisecond at a time, running due timers at
 * each step, as a main loop that polls every millisecond would. */
static void advance(uint32_t ms, bool loop_wire) {
    for (uint32_t i = 0; i < ms; i++) {
        now_ms++;
        sys_check_timeouts();
        if (loop_wire)
            pump();
    }
}

/* ---- independent packet builder and checker ---------------------------- */

static uint32_t sum16(const uint8_t *b, size_t n, uint32_t acc) {
    for (size_t i = 0; i + 1 < n; i += 2)
        acc += (uint32_t)(b[i] << 8 | b[i + 1]);
    if (n & 1)
        acc += (uint32_t)(b[n - 1] << 8);
    return acc;
}

static uint16_t fold(uint32_t acc) {
    while (acc >> 16)
        acc = (acc & 0xffff) + (acc >> 16);
    return (uint16_t)~acc;
}

static void put16(uint8_t *b, uint16_t v) {
    b[0] = (uint8_t)(v >> 8);
    b[1] = (uint8_t)v;
}

static uint16_t get16(const uint8_t *b) {
    return (uint16_t)(b[0] << 8 | b[1]);
}

/* IPv4 + UDP, checksums computed here, not by lwIP. */
static uint16_t build_udp(uint8_t *out, const uint8_t src[4], uint16_t sport,
                          const uint8_t dst[4], uint16_t dport,
                          const void *payload, uint16_t plen) {
    uint16_t ulen = (uint16_t)(8 + plen), tlen = (uint16_t)(20 + ulen);
    memset(out, 0, tlen);
    out[0] = 0x45;
    put16(out + 2, tlen);
    put16(out + 4, 0x1234);
    out[8] = 64;
    out[9] = 17;
    memcpy(out + 12, src, 4);
    memcpy(out + 16, dst, 4);
    put16(out + 10, fold(sum16(out, 20, 0)));
    uint8_t *u = out + 20;
    put16(u, sport);
    put16(u + 2, dport);
    put16(u + 4, ulen);
    memcpy(u + 8, payload, plen);
    uint8_t pseudo[12] = {0};
    memcpy(pseudo, src, 4);
    memcpy(pseudo + 4, dst, 4);
    pseudo[9] = 17;
    put16(pseudo + 10, ulen);
    uint16_t c = fold(sum16(u, ulen, sum16(pseudo, 12, 0)));
    put16(u + 6, c == 0 ? 0xffff : c);
    return tlen;
}

static bool ip_header_ok(const uint8_t *f, uint16_t len) {
    return len >= 20 && f[0] == 0x45 && get16(f + 2) == len && fold(sum16(f, 20, 0)) == 0;
}

static bool udp_checksum_ok(const uint8_t *f) {
    uint16_t ulen = get16(f + 24);
    uint8_t pseudo[12] = {0};
    memcpy(pseudo, f + 12, 8);
    pseudo[9] = 17;
    put16(pseudo + 10, ulen);
    return fold(sum16(f + 20, ulen, sum16(pseudo, 12, 0))) == 0;
}

static bool is_tcp_syn(const struct frame *f) {
    return f->len >= 40 && f->data[9] == 6 && (f->data[33] & 0x12) == 0x02;
}

/* ---- stack setup and leak accounting ----------------------------------- */

static const uint8_t HOST[4] = {10, 0, 0, 1};
static const uint8_t PEER[4] = {10, 0, 0, 2};
static int32_t base_heap, base_pool;
static bool stack_ready;

static void reset_fakes(void) {
    wire_head = wire_count = 0;
    output_result = ERR_OK;
    drop_tx = false;
    tx_frames = tx_dropped_full = rx_dropped_alloc = 0;
    fail_at = 0;
    fail_len = 1;
    alloc_calls = alloc_refused = 0;
}

/* lwIP keeps static state and cannot be torn down, so the stack starts
 * once; each case restores the fakes and must leave no PCB behind. */
static void start(const char *name) {
    current = name;
    reset_fakes();
    if (!stack_ready) {
        rand_state = 1;
        now_ms = CLOCK_START;
        lwip_init();
        ip4_addr_t a, m, g;
        IP4_ADDR(&a, HOST[0], HOST[1], HOST[2], HOST[3]);
        IP4_ADDR(&m, 255, 255, 255, 0);
        IP4_ADDR(&g, 0, 0, 0, 0);
        netif_add(&nif, &a, &m, &g, NULL, fake_init, ip4_input);
        netif_set_default(&nif);
        stack_ready = true;
    }
    netif_set_up(&nif);
    netif_set_link_up(&nif);
    base_heap = live_heap;
    base_pool = live_pool;
}

static void finish(void) {
    printf("ok   %s\n", current);
}

/* Lets TIME_WAIT and other PCB timers run out. */
static void drain(void) {
    fail_at = 0;
    advance(2 * TCP_MSL + 5000, true);
}

static bool no_leak(void) {
    if (live_heap != base_heap || live_pool != base_pool) {
        printf("     live heap %d (start %d), live pool %d (start %d)\n",
               live_heap, base_heap, live_pool, base_pool);
        return false;
    }
    return true;
}

/* ---- UDP ---------------------------------------------------------------- */

static struct {
    unsigned count;
    uint16_t len;
    uint8_t data[64];
    uint16_t port;
} udp_seen;

static void udp_rx(void *arg, struct udp_pcb *pcb, struct pbuf *p,
                   const ip_addr_t *addr, u16_t port) {
    (void)arg;
    (void)pcb;
    (void)addr;
    udp_seen.count++;
    udp_seen.len = (uint16_t)pbuf_copy_partial(p, udp_seen.data, sizeof udp_seen.data, 0);
    udp_seen.port = port;
    pbuf_free(p);
}

static struct udp_pcb *udp_open(uint16_t port) {
    struct udp_pcb *pcb = udp_new();
    if (pcb == NULL)
        return NULL;
    if (udp_bind(pcb, IP4_ADDR_ANY, port) != ERR_OK) {
        udp_remove(pcb);
        return NULL;
    }
    memset(&udp_seen, 0, sizeof udp_seen);
    udp_recv(pcb, udp_rx, NULL);
    return pcb;
}

static err_t udp_send_text(struct udp_pcb *pcb, const char *text, uint16_t len) {
    struct pbuf *p = pbuf_alloc(PBUF_TRANSPORT, len, PBUF_RAM);
    if (p == NULL)
        return ERR_MEM;
    pbuf_take(p, text, len);
    ip_addr_t peer;
    IP_ADDR4(&peer, PEER[0], PEER[1], PEER[2], PEER[3]);
    err_t e = udp_sendto(pcb, p, &peer, 5000);
    pbuf_free(p);
    return e;
}

/* A datagram from the peer reaches the bound PCB intact, a zero-length
 * one too, and a reply leaves with correct headers and checksums. */
static void test_udp_delivery(void) {
    start("udp delivery in and out");
    struct udp_pcb *pcb = udp_open(7);
    CHECK(pcb != NULL);
    uint8_t f[128];
    uint16_t n = build_udp(f, PEER, 5000, HOST, 7, "ping", 4);
    CHECK(deliver(f, n));
    CHECK(udp_seen.count == 1);
    CHECK(udp_seen.len == 4 && memcmp(udp_seen.data, "ping", 4) == 0);
    CHECK(udp_seen.port == 5000);

    n = build_udp(f, PEER, 5000, HOST, 7, "", 0);
    CHECK(deliver(f, n));
    CHECK(udp_seen.count == 2 && udp_seen.len == 0);

    CHECK(udp_send_text(pcb, "pong!", 5) == ERR_OK);
    struct frame out;
    CHECK(wire_pop(&out));
    CHECK(ip_header_ok(out.data, out.len));
    CHECK(out.data[9] == 17);
    CHECK(memcmp(out.data + 12, HOST, 4) == 0 && memcmp(out.data + 16, PEER, 4) == 0);
    CHECK(get16(out.data + 20) == 7 && get16(out.data + 22) == 5000);
    CHECK(get16(out.data + 24) == 8 + 5);
    CHECK(udp_checksum_ok(out.data));
    CHECK(memcmp(out.data + 28, "pong!", 5) == 0);
    CHECK(wire_count == 0);
    udp_remove(pcb);
    CHECK(no_leak());
    finish();
}

/* Damaged or misaddressed packets never reach the PCB and leak nothing. */
static void test_udp_rejects(void) {
    start("udp rejects bad checksum, wrong port, short packet");
    struct udp_pcb *pcb = udp_open(7);
    CHECK(pcb != NULL);
    uint8_t f[128];
    uint16_t n = build_udp(f, PEER, 5000, HOST, 7, "ping", 4);
    f[n - 1] ^= 0x40; /* payload byte: UDP checksum fails */
    CHECK(deliver(f, n));
    n = build_udp(f, PEER, 5000, HOST, 7, "ping", 4);
    f[8] ^= 1; /* TTL: IP header checksum fails */
    CHECK(deliver(f, n));
    n = build_udp(f, PEER, 5000, HOST, 9, "ping", 4);
    CHECK(deliver(f, n)); /* closed port: ICMP unreachable goes out */
    n = build_udp(f, PEER, 5000, HOST, 7, "ping", 4);
    CHECK(deliver(f, 19)); /* shorter than an IP header */
    CHECK(udp_seen.count == 0);
    struct frame out;
    CHECK(wire_pop(&out));
    CHECK(ip_header_ok(out.data, out.len) && out.data[9] == 1 && out.data[20] == 3);
    CHECK(wire_count == 0);
    udp_remove(pcb);
    CHECK(no_leak());
    finish();
}

/* ---- timers ------------------------------------------------------------- */

static uint32_t fired_at[4];
static unsigned fired_order[4], fired_n;

static void on_timer(void *arg) {
    unsigned id = (unsigned)(uintptr_t)arg;
    fired_at[id] = sys_now();
    if (fired_n < 4)
        fired_order[fired_n++] = id;
}

/* A timeout fires on the exact millisecond, across the u32 wrap, in
 * registration order for equal deadlines, and never after untimeout. */
static void test_timer_expiry(void) {
    start("timer expires on the exact millisecond across the wrap");
    memset(fired_at, 0, sizeof fired_at);
    fired_n = 0;
    int32_t timeouts_before = live_timeouts;
    uint32_t t0 = now_ms;
    CHECK((uint32_t)(t0 + 5000u) < t0); /* the run below crosses the wrap */
    sys_timeout(5000, on_timer, (void *)(uintptr_t)1);
    sys_timeout(5000, on_timer, (void *)(uintptr_t)2);
    sys_timeout(4999, on_timer, (void *)(uintptr_t)0);
    sys_timeout(3000, on_timer, (void *)(uintptr_t)3);
    sys_untimeout(on_timer, (void *)(uintptr_t)3);
    advance(4998, false);
    CHECK(fired_n == 0);
    advance(1, false);
    CHECK(fired_n == 1 && fired_order[0] == 0 && fired_at[0] == t0 + 4999u);
    advance(1, false);
    CHECK(fired_n == 3);
    CHECK(fired_order[1] == 1 && fired_order[2] == 2);
    CHECK(fired_at[1] == t0 + 5000u && fired_at[2] == t0 + 5000u);
    advance(5000, false);
    CHECK(fired_n == 3); /* 3 was cancelled */
    CHECK(live_timeouts == timeouts_before);
    CHECK(no_leak());
    finish();
}

/* A lost SYN is sent again by lwIP's own TCP timer at a fixed time, and
 * the same inputs give the same schedule on a second run. */
static void syn_schedule(uint32_t out[4]) {
    struct tcp_pcb *pcb = tcp_new();
    if (pcb == NULL)
        return;
    ip_addr_t peer;
    IP_ADDR4(&peer, PEER[0], PEER[1], PEER[2], PEER[3]);
    drop_tx = false;
    uint32_t t0 = now_ms;
    tcp_connect(pcb, &peer, 80, NULL);
    unsigned seen = 0;
    for (uint32_t i = 0; i < 20000 && seen < 4; i++) {
        struct frame f;
        while (wire_pop(&f))
            if (is_tcp_syn(&f) && seen < 4)
                out[seen++] = f.at - t0;
        advance(1, false);
    }
    tcp_abort(pcb);
}

static void test_syn_retransmit(void) {
    start("tcp SYN retransmit at deterministic times");
    /* Align with lwIP's 250 ms TCP timer so both runs start at the
     * same phase. */
    while ((now_ms - CLOCK_START) % 250 != 0)
        advance(1, false);
    uint32_t a[4] = {0}, b[4] = {0};
    syn_schedule(a);
    advance(1000, false);
    syn_schedule(b);
    printf("     SYN sent at +%u, +%u, +%u, +%u ms\n", a[0], a[1], a[2], a[3]);
    CHECK(a[0] == 0);
    /* lwIP 2.2.1 resends a SYN on a fixed 3 s RTO (LWIP_TCP_RTO_TIME, six
     * 500 ms slow-timer ticks) without backoff: tcp_slowtmr skips the
     * backoff in SYN_SENT. The first resend comes 250 ms early because
     * the connect falls between two slow ticks, which run on every other
     * 250 ms tcp_tmr call. */
    static const uint32_t expect[4] = {0, 2750, 5750, 8750};
    CHECK(memcmp(a, expect, sizeof a) == 0);
    CHECK(memcmp(a, b, sizeof a) == 0);
    CHECK(no_leak());
    finish();
}

/* ---- TCP over the looped wire ------------------------------------------ */

#define TCP_BYTES 3000 /* more than three 800-byte segments */

struct conn {
    struct tcp_pcb *pcb;
    uint8_t rx[TCP_BYTES];
    uint32_t rxn;
    bool err;
    bool remote_closed;
};

static struct conn client, server;
static struct tcp_pcb *listener;

static uint8_t pattern(uint32_t i) {
    return (uint8_t)(i * 7u + 3u);
}

static err_t on_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    struct conn *c = arg;
    (void)err;
    if (p == NULL) {
        c->remote_closed = true;
        if (tcp_close(pcb) != ERR_OK) {
            tcp_abort(pcb);
            c->pcb = NULL;
            return ERR_ABRT;
        }
        c->pcb = NULL;
        return ERR_OK;
    }
    uint16_t room = (uint16_t)(sizeof c->rx - c->rxn);
    c->rxn += pbuf_copy_partial(p, c->rx + c->rxn, p->tot_len < room ? p->tot_len : room, 0);
    tcp_recved(pcb, p->tot_len);
    pbuf_free(p);
    return ERR_OK;
}

static void on_err(void *arg, err_t err) {
    struct conn *c = arg;
    (void)err;
    c->err = true;
    c->pcb = NULL; /* lwIP has freed it */
}

static void attach(struct conn *c, struct tcp_pcb *pcb) {
    c->pcb = pcb;
    tcp_arg(pcb, c);
    tcp_recv(pcb, on_recv);
    tcp_err(pcb, on_err);
}

static err_t on_accept(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    if (err != ERR_OK || pcb == NULL)
        return ERR_VAL;
    if (server.pcb != NULL) {
        tcp_abort(pcb);
        return ERR_ABRT;
    }
    attach(&server, pcb);
    return ERR_OK;
}

enum outcome { DELIVERED, FAILED_CLEANLY, BROKEN };

/* Client sends TCP_BYTES to the listener through the fake netif and
 * closes. Returns DELIVERED when every byte arrived in order,
 * FAILED_CLEANLY when lwIP reported an error and the bytes that did
 * arrive are a correct prefix, BROKEN otherwise. */
static enum outcome tcp_exchange(void) {
    memset(&client, 0, sizeof client);
    memset(&server, 0, sizeof server);
    enum outcome result = BROKEN;
    struct tcp_pcb *l = tcp_new();
    if (l == NULL)
        return FAILED_CLEANLY;
    if (tcp_bind(l, IP4_ADDR_ANY, 80) != ERR_OK) {
        tcp_abort(l);
        return BROKEN;
    }
    listener = tcp_listen(l); /* frees l unless it returns it */
    if (listener == NULL) {
        tcp_abort(l);
        return FAILED_CLEANLY;
    }
    tcp_accept(listener, on_accept);

    struct tcp_pcb *pcb = tcp_new();
    if (pcb == NULL) {
        tcp_close(listener);
        return FAILED_CLEANLY;
    }
    attach(&client, pcb);
    ip_addr_t self;
    IP_ADDR4(&self, HOST[0], HOST[1], HOST[2], HOST[3]);
    if (tcp_connect(pcb, &self, 80, NULL) != ERR_OK) {
        tcp_abort(pcb);
        client.pcb = NULL;
        client.err = true;
    }
    uint8_t data[TCP_BYTES];
    for (uint32_t i = 0; i < TCP_BYTES; i++)
        data[i] = pattern(i);
    uint32_t queued = 0;
    bool closed = false;
    for (uint32_t ms = 0; ms < 60000; ms++) {
        pump();
        if (client.pcb != NULL && client.pcb->state == ESTABLISHED && queued < TCP_BYTES) {
            uint32_t room = tcp_sndbuf(client.pcb), want = TCP_BYTES - queued;
            uint16_t n = (uint16_t)(want < room ? want : room);
            if (n > 0 && tcp_write(client.pcb, data + queued, n, TCP_WRITE_FLAG_COPY) == ERR_OK) {
                queued += n;
                tcp_output(client.pcb);
            }
        }
        if (!closed && client.pcb != NULL && queued == TCP_BYTES && server.rxn == TCP_BYTES) {
            if (tcp_close(client.pcb) == ERR_OK) {
                client.pcb = NULL;
                closed = true;
            }
        }
        if (closed && server.remote_closed)
            break;
        if (client.err && client.pcb == NULL && (server.pcb == NULL || server.err))
            break;
        advance(1, false);
    }
    pump();

    bool prefix = true;
    for (uint32_t i = 0; i < server.rxn; i++)
        if (server.rx[i] != pattern(i))
            prefix = false;
    if (prefix && server.rxn == TCP_BYTES && closed && server.remote_closed && !client.err)
        result = DELIVERED;
    else if (prefix && (client.err || server.err || queued < TCP_BYTES || !closed))
        result = FAILED_CLEANLY;

    /* Tear down whatever is left. */
    if (client.pcb != NULL)
        tcp_abort(client.pcb);
    if (server.pcb != NULL)
        tcp_abort(server.pcb);
    client.pcb = server.pcb = NULL;
    tcp_close(listener);
    listener = NULL;
    return result;
}

static void test_tcp_delivery(void) {
    start("tcp connect, 3000 bytes in 800-byte segments, close");
    unsigned sent_before = tx_frames;
    enum outcome r = tcp_exchange();
    CHECK(r == DELIVERED);
    CHECK(tx_frames - sent_before >= 3 + 4 + 4); /* handshake, data, close */
    drain();
    CHECK(no_leak());
    finish();
}

/* Every single allocation the exchange makes is failed once, in turn.
 * Each case must end DELIVERED or FAILED_CLEANLY, never with wrong
 * bytes, an assertion, a sanitizer report or a leak. */
static void test_tcp_alloc_sweep(void) {
    start("tcp exchange survives each single allocation failure");
    alloc_calls = 0;
    CHECK(tcp_exchange() == DELIVERED);
    drain();
    uint32_t total = alloc_calls;
    printf("     the clean exchange makes %u allocations\n", total);
    CHECK(total > 20);
    unsigned delivered = 0, failed = 0;
    for (uint32_t k = 1; k <= total; k++) {
        alloc_calls = 0;
        alloc_refused = 0;
        fail_at = k;
        enum outcome r = tcp_exchange();
        bool hit = alloc_refused == 1;
        drain();
        if (r == BROKEN || !hit) {
            printf("     failure at allocation %u: outcome %d, refused %u\n", k, (int)r,
                   alloc_refused);
            CHECK(r != BROKEN && hit);
        }
        if (!no_leak()) {
            printf("     leak after failing allocation %u\n", k);
            CHECK(false);
        }
        if (r == DELIVERED)
            delivered++;
        else
            failed++;
    }
    printf("     %u cases: %u delivered after recovery, %u failed cleanly\n", total, delivered,
           failed);
    CHECK(delivered > 0);
    finish();
}

/* ---- direct allocation failures ---------------------------------------- */

static void test_alloc_failures(void) {
    start("allocation failures: receive pbuf, send pbuf, PCB");
    struct udp_pcb *pcb = udp_open(7);
    CHECK(pcb != NULL);
    uint8_t f[128];
    uint16_t n = build_udp(f, PEER, 5000, HOST, 7, "ping", 4);

    /* The receive pool is out: the driver drops the frame. */
    fail_at = alloc_calls + 1;
    CHECK(!deliver(f, n));
    CHECK(rx_dropped_alloc == 1 && udp_seen.count == 0);
    /* The next frame gets through. */
    CHECK(deliver(f, n) && udp_seen.count == 1);

    /* The heap is out when lwIP builds the send pbuf. */
    fail_at = alloc_calls + 1;
    CHECK(udp_send_text(pcb, "pong", 4) == ERR_MEM);
    CHECK(wire_count == 0);
    CHECK(udp_send_text(pcb, "pong", 4) == ERR_OK && wire_count == 1);
    wire_head = wire_count = 0;

    /* The PCB pool is out. */
    fail_at = alloc_calls + 1;
    CHECK(udp_new() == NULL);
    /* For a TCP PCB lwIP first kills a TIME_WAIT or lower-priority PCB
     * and retries, so the pool must refuse every attempt. */
    fail_at = alloc_calls + 1;
    fail_len = 100;
    CHECK(tcp_new() == NULL);
    fail_len = 1;
    CHECK(alloc_refused >= 4);
    udp_remove(pcb);
    CHECK(no_leak());
    finish();
}

/* The real pools run out at the device counts, and recover. */
static void test_pool_exhaustion(void) {
    start("udp PCB pool runs out at MEMP_NUM_UDP_PCB");
    struct udp_pcb *pcbs[MEMP_NUM_UDP_PCB + 1];
    unsigned got = 0;
    for (unsigned i = 0; i < MEMP_NUM_UDP_PCB + 1; i++) {
        pcbs[i] = udp_new();
        if (pcbs[i] != NULL)
            got++;
    }
    CHECK(got == MEMP_NUM_UDP_PCB);
    CHECK(pcbs[MEMP_NUM_UDP_PCB] == NULL);
    for (unsigned i = 0; i < MEMP_NUM_UDP_PCB; i++)
        udp_remove(pcbs[i]);
    struct udp_pcb *again = udp_new();
    CHECK(again != NULL);
    udp_remove(again);
    CHECK(no_leak());
    finish();
}

/* ---- netif failures ----------------------------------------------------- */

static void test_netif_failures(void) {
    start("netif output error, link down, interface down, full ring");
    struct udp_pcb *pcb = udp_open(7);
    CHECK(pcb != NULL);

    output_result = ERR_IF;
    CHECK(udp_send_text(pcb, "x", 1) == ERR_IF);
    CHECK(wire_count == 0);
    output_result = ERR_OK;

    netif_set_link_down(&nif);
    CHECK(udp_send_text(pcb, "x", 1) == ERR_RTE);
    netif_set_link_up(&nif);

    netif_set_down(&nif);
    CHECK(udp_send_text(pcb, "x", 1) == ERR_RTE);
    /* A frame for a down interface is not delivered to the PCB. */
    uint8_t f[128];
    uint16_t n = build_udp(f, PEER, 5000, HOST, 7, "ping", 4);
    CHECK(deliver(f, n));
    CHECK(udp_seen.count == 0);
    netif_set_up(&nif);
    CHECK(deliver(f, n) && udp_seen.count == 1);

    /* The driver ring is full: lwIP sees success, the frame is gone. */
    for (unsigned i = 0; i < WIRE_SLOTS + 3; i++)
        CHECK(udp_send_text(pcb, "x", 1) == ERR_OK);
    CHECK(wire_count == WIRE_SLOTS && tx_dropped_full == 3);
    wire_head = wire_count = 0;
    udp_remove(pcb);
    CHECK(no_leak());
    finish();
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("lwip host tests: lwIP %s, mutant %d\n", LWIP_VERSION_STRING, MUTANT);
    test_udp_delivery();
    test_udp_rejects();
    test_timer_expiry();
    test_syn_retransmit();
    test_alloc_failures();
    test_pool_exhaustion();
    test_netif_failures();
    test_tcp_delivery();
    test_tcp_alloc_sweep();
    if (failures != 0) {
        printf("lwip host tests: %d failed\n", failures);
        return 1;
    }
    printf("lwip host tests: ok\n");
    return 0;
}

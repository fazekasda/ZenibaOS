/* SPDX-License-Identifier: Apache-2.0
 *
 * K06: the receive pool of the native image, on the unmodified lwIP core.
 *
 * The badge's side is the real stack: zn_tcp_connect and zn_tcp_rx with the
 * limits the network service gives them, lwIP's resolver, and the pool and
 * out-of-order limit of firmware/net/znet_pools.h and tcp_rx.c. The peers are written here at
 * packet level, so they choose the size and the order of every segment and ignore
 * what the badge acknowledges. Every frame from them takes pool buffers, as
 * the radio driver's frames do.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "pool host tests: ok". With the argument "loss" it prints how long a
 * download takes over a lossy link with this build's out-of-order limit.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "lwip/dns.h"
#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/memp.h"
#include "lwip/netif.h"
#include "lwip/priv/tcp_priv.h"
#include "lwip/stats.h"
#include "lwip/tcp.h"
#include "lwip/timeouts.h"
#include "tcp_connect.h"
#include "tcp_rx.h"

#define STREAMS 5
#define DEVICE_ADDR PP_HTONL(LWIP_MAKEU32(10, 0, 0, 1))
#define PEER_ADDR PP_HTONL(LWIP_MAKEU32(10, 0, 0, 2))
#define PEER_PORT 80
#define PEER_ISS 1000u

_Static_assert(MEMP_NUM_TCP_PCB == STREAMS, "the image's PCB count");

static uint32_t now_ms;
static uint32_t rand_state = 0x6b06b06bu;
u32_t sys_now(void) { return now_ms; }
unsigned int harness_rand(void) {
    rand_state ^= rand_state << 13;
    rand_state ^= rand_state >> 17;
    rand_state ^= rand_state << 5;
    return rand_state;
}

static int failures;
static const char *case_name;
static bool case_failed;

#define CHECK(cond)                                                          \
    do {                                                                     \
        if (!(cond) && !case_failed) {                                       \
            printf("FAIL %s: line %d: %s\n", case_name, __LINE__, #cond);    \
            case_failed = true;                                              \
            failures++;                                                      \
        }                                                                    \
    } while (0)

/* ---- the wire ----------------------------------------------------------- */

static struct netif nif;
static uint32_t lost_frames; /* the pool had no buffer for them */

/* What the badge sent: a TCP segment of one stream, or a DNS query. */
static struct {
    bool syn_seen;
    uint16_t local_port;
    uint32_t iss; /* the badge's */
} conn[STREAMS];
static unsigned conns;

static struct {
    bool seen;
    uint16_t port;
    uint8_t data[128];
    uint16_t len;
} query;

static uint16_t get16(const uint8_t *p) { return (uint16_t)(p[0] << 8 | p[1]); }
static uint32_t get32(const uint8_t *p) { return (uint32_t)get16(p) << 16 | get16(p + 2); }
static void put16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}
static void put32(uint8_t *p, uint32_t v) {
    put16(p, (uint16_t)(v >> 16));
    put16(p + 2, (uint16_t)v);
}

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    uint8_t f[1600];
    if (p->tot_len > sizeof f)
        return ERR_OK;
    uint16_t len = pbuf_copy_partial(p, f, p->tot_len, 0);
    const uint8_t *t = f + (f[0] & 0x0f) * 4;
    if (f[9] == 6 && get16(t + 2) == PEER_PORT && (t[13] & 0x3f) == 0x02) { /* SYN */
        uint16_t port = get16(t);
        unsigned i = 0;
        while (i < conns && conn[i].local_port != port)
            i++;
        if (i < STREAMS) {
            conn[i].local_port = port;
            conn[i].iss = get32(t + 4);
            conn[i].syn_seen = true;
            if (i == conns)
                conns++;
        }
    } else if (f[9] == 17 && get16(t + 2) == 53 && len - (t - f) - 8 <= (int)sizeof query.data) {
        query.seen = true;
        query.port = get16(t);
        query.len = (uint16_t)(len - (t - f) - 8);
        memcpy(query.data, t + 8, query.len);
    }
    return ERR_OK;
}

static err_t fake_init(struct netif *n) {
    n->name[0] = 'k';
    n->name[1] = '6';
    n->output = fake_output;
    n->mtu = 1500;
    return ERR_OK;
}

/* One IPv4 packet from the peers. Checksums are off on this interface. */
static bool inject(uint8_t proto, const uint8_t *body, uint16_t body_len) {
    uint8_t f[1600];
    memset(f, 0, 20);
    f[0] = 0x45;
    put16(f + 2, (uint16_t)(20 + body_len));
    f[8] = 64;
    f[9] = proto;
    uint32_t src = PEER_ADDR, dst = DEVICE_ADDR;
    memcpy(f + 12, &src, 4);
    memcpy(f + 16, &dst, 4);
    memcpy(f + 20, body, body_len);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, (u16_t)(20 + body_len), PBUF_POOL);
    if (p == NULL) {
        lost_frames++;
        return false;
    }
    pbuf_take(p, f, p->tot_len);
    if (nif.input(p, &nif) != ERR_OK)
        pbuf_free(p);
    return true;
}

/* The byte at this offset of stream i. */
static uint8_t pattern(unsigned i, uint32_t offset) { return (uint8_t)(i * 31u + offset * 7u); }

/* A segment of stream i: len bytes from offset. */
static bool segment(unsigned i, uint32_t offset, uint16_t len, uint8_t flags) {
    uint8_t t[24 + 1460];
    unsigned head = (flags & 0x02) != 0 ? 24 : 20;
    memset(t, 0, head);
    put16(t, PEER_PORT);
    put16(t + 2, conn[i].local_port);
    put32(t + 4, PEER_ISS + ((flags & 0x02) != 0 ? 0 : 1 + offset));
    put32(t + 8, conn[i].iss + 1);
    t[12] = (uint8_t)(head / 4 << 4);
    t[13] = flags;
    put16(t + 14, 0xffff);
    if (head == 24) {
        t[20] = 2;
        t[21] = 4;
        put16(t + 22, TCP_MSS);
    }
    for (uint16_t k = 0; k < len; k++)
        t[head + k] = pattern(i, offset + k);
    return inject(6, t, (uint16_t)(head + len));
}

static bool data(unsigned i, uint32_t offset, uint16_t len) { return segment(i, offset, len, 0x18); }

/* ---- the badge's side ---------------------------------------------------- */

static zn_tcp_connect_t tcn;
static zn_tcp_rx_t rx;
static uint32_t generation;

static void signal_none(void *ctx, uint16_t index, uint32_t gen, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)gen;
    (void)flags;
}

static zn_identity_t ident(unsigned i) {
    zn_identity_t id = {.vm_epoch = 1, .interface_epoch = 1, .sequence = generation,
                        .index = (uint16_t)(i + 1), .slot = 0xff};
    return id;
}

/* n streams, connected and adopted as the service does it. */
static bool open_streams(unsigned n) {
    for (unsigned i = 0; i < n; i++) {
        zn_identity_t id = ident(i);
        ip4_addr_t a = {PEER_ADDR};
        if (zn_tcp_connect_start(&tcn, &id, 1, ip4_addr_get_u32(&a), PEER_PORT, now_ms, 5000) !=
                ZN_STATUS_OK ||
            conns != i + 1)
            return false;
        if (!segment(i, 0, 0, 0x12)) /* SYN, ACK */
            return false;
        if (zn_tcp_rx_adopt(&rx, &tcn, &id) != ZN_STATUS_OK)
            return false;
    }
    return true;
}

static size_t stream_read(unsigned i, uint8_t *buf, size_t cap) {
    zn_identity_t id = ident(i);
    size_t total = 0, n = 0;
    while (total < cap && zn_tcp_rx_read(&rx, &id, buf + total, cap - total, &n) == ZN_STATUS_OK &&
           n > 0)
        total += n;
    return total;
}

static bool intact(unsigned i, const uint8_t *buf, uint32_t offset, size_t len) {
    for (size_t k = 0; k < len; k++)
        if (buf[k] != pattern(i, offset + (uint32_t)k))
            return false;
    return true;
}

static unsigned pool_used(void) { return lwip_stats.memp[MEMP_PBUF_POOL]->used; }

static unsigned ooseq_pbufs(unsigned *most) {
    unsigned total = 0;
    *most = 0;
    for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
        unsigned n = 0;
        for (struct tcp_seg *s = p->ooseq; s != NULL; s = s->next)
            n += pbuf_clen(s->p);
        total += n;
        if (n > *most)
            *most = n;
    }
    return total;
}

/* ---- DNS ----------------------------------------------------------------- */

static uint32_t answered;

static void found(const char *name, const ip_addr_t *addr, void *arg) {
    (void)name;
    (void)arg;
    if (addr != NULL)
        answered = ip4_addr_get_u32(ip_2_ip4(addr));
}

#define ANSWER PP_HTONL(LWIP_MAKEU32(192, 0, 2, 7))

/* The server's one reply to the query on the wire. */
static bool dns_reply(void) {
    uint8_t u[8 + sizeof query.data + 16];
    uint16_t n = query.len;
    uint8_t *d = u + 8;
    memcpy(d, query.data, n);
    put16(d + 2, 0x8180);
    put16(d + 6, 1);
    static const uint8_t record[] = {0xc0, 0x0c, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4};
    memcpy(d + n, record, sizeof record);
    uint32_t a = ANSWER;
    memcpy(d + n + sizeof record, &a, 4);
    n = (uint16_t)(n + sizeof record + 4);
    put16(u, 53);
    put16(u + 2, query.port);
    put16(u + 4, (uint16_t)(8 + n));
    put16(u + 6, 0);
    return inject(17, u, (uint16_t)(8 + n));
}

/* A lookup that the first reply answers: nothing is sent again. */
static bool dns_works(const char *name) {
    ip_addr_t a;
    answered = 0;
    query.seen = false;
    if (dns_gethostbyname(name, &a, found, NULL) != ERR_INPROGRESS || !query.seen)
        return false;
    return dns_reply() && answered == ANSWER;
}

/* ---- cases --------------------------------------------------------------- */

static void start(const char *name) {
    case_name = name;
    case_failed = false;
    generation++;
    conns = 0;
    memset(conn, 0, sizeof conn);
    lost_frames = 0;
    printf("case %s\n", name);
    zn_tcp_connect_init(&tcn, signal_none, NULL);
    /* As start_service() does. */
    zn_tcp_rx_init(&rx, signal_none, NULL, TCP_WND, ZNS_RX_PBUFS);
}

static void finish(void) {
    zn_tcp_rx_reset(&rx, 2);
    zn_tcp_connect_reset(&tcn, 2);
    for (unsigned i = 0; i < 20; i++) {
        now_ms += 250;
        sys_check_timeouts();
    }
    CHECK(pool_used() == 0 && tcp_active_pcbs == NULL);
    if (!case_failed)
        printf("ok   %s\n", case_name);
}

/* count segments of len bytes, in order from offset 0. */
static void fill(unsigned i, unsigned count, uint16_t len) {
    for (unsigned k = 0; k < count; k++)
        (void)data(i, k * len, len);
}

static void case_unread(void) {
    start("two unread streams of small segments leave room for DNS and another stream");
    CHECK(open_streams(3));
    fill(0, 60, 8);
    fill(1, 60, 8);
    /* The table is full. The first segment of the second stream is kept over its
     * limit, and lwIP holds the next one of each stream. */
    CHECK(rx.pool_pbufs >= ZNS_RX_PBUFS && rx.refused > 0);
    CHECK(lost_frames == 0);
    CHECK(dns_works("unread.example"));
    uint8_t buf[512];
    CHECK(data(2, 0, 100) && stream_read(2, buf, sizeof buf) == 100 && intact(2, buf, 0, 100));
    printf("note two unread streams: %u of %u buffers in use\n", pool_used(), PBUF_POOL_SIZE);
    /* What was kept is readable and in order. */
    CHECK(stream_read(0, buf, sizeof buf) > 0 && intact(0, buf, 0, 8));
    finish();
}

static void case_five_unread(void) {
    start("five unread streams of small segments leave room for DNS");
    CHECK(open_streams(STREAMS));
    for (unsigned i = 0; i < STREAMS; i++)
        fill(i, 60, 8);
    CHECK(lost_frames == 0);
    CHECK(dns_works("five.example"));
    printf("note five unread streams: %u of %u buffers in use\n", pool_used(), PBUF_POOL_SIZE);
    CHECK(pool_used() + 2 <= PBUF_POOL_SIZE);
    finish();
}

static void case_ooseq(void) {
    start("segments out of order on every connection leave room for DNS");
    CHECK(open_streams(STREAMS));
    /* The first 100 bytes never came; 60 segments after the hole. */
    for (unsigned i = 0; i < STREAMS; i++)
        for (unsigned k = 0; k < 60; k++)
            (void)data(i, 100 + k * 10, 10);
    unsigned most, total = ooseq_pbufs(&most);
    printf("note out of order: %u buffers kept, %u at most on a connection, %u of %u in use\n",
           total, most, pool_used(), PBUF_POOL_SIZE);
    CHECK(lost_frames == 0);
    /* One window without its first segment, whoever holds it. */
    CHECK(total == ZN_OOSEQ_PBUFS && most == total);
    CHECK(dns_works("ooseq.example"));
    /* The hole fills: the segments kept after it follow at once. */
    for (unsigned i = 0; i < STREAMS; i++) {
        uint8_t buf[256];
        CHECK(data(i, 0, 100));
        size_t kept = i == 0 ? ZN_OOSEQ_PBUFS * 10u : 0;
        CHECK(stream_read(i, buf, sizeof buf) == 100 + kept && intact(i, buf, 0, 100 + kept));
    }
    finish();
}

static void case_unread_ooseq(void) {
    start("two unread streams and segments out of order on the rest leave room for DNS");
    CHECK(open_streams(STREAMS));
    fill(0, 60, 8);
    fill(1, 60, 8);
    for (unsigned i = 2; i < STREAMS; i++)
        for (unsigned k = 0; k < 60; k++)
            (void)data(i, 100 + k * 10, 10);
    CHECK(lost_frames == 0);
    CHECK(dns_works("both.example"));
    printf("note unread and out of order: %u of %u buffers in use\n", pool_used(), PBUF_POOL_SIZE);
    finish();
}

/* The sum is no bound: every connection holds both a refused segment and
 * segments out of order. lwIP then takes the latter back, one connection at a
 * time, and DNS asks again. */
static void case_hostile(void) {
    start("peers that fill the pool cost frames, and lwIP's retries still get through");
    CHECK(open_streams(STREAMS));
    for (unsigned i = 0; i < STREAMS; i++)
        for (unsigned k = 0; k < 2; k++)
            (void)data(i, 3000 + k * 10, 10);
    for (unsigned i = 0; i < STREAMS; i++)
        fill(i, 60, 8);
    CHECK(pool_used() == PBUF_POOL_SIZE && lost_frames > 0);
    ip_addr_t a;
    answered = 0;
    query.seen = false;
    CHECK(dns_gethostbyname("hostile.example", &a, found, NULL) == ERR_INPROGRESS && query.seen);
    uint32_t lost = lost_frames;
    CHECK(!dns_reply() && lost_frames == lost + 1);
    query.seen = false;
    for (unsigned i = 0; i < 5000 && !query.seen; i++) {
        now_ms++;
        sys_check_timeouts();
    }
    CHECK(query.seen && dns_reply() && answered == ANSWER);
    finish();
}

/* ---- a download over a lossy link (a measurement) ------------------------ */

/* The sender is a PCB of the same stack, so no TCP sender is written here: each
 * frame swaps its two addresses on the way back in, which makes the other end a
 * peer. Frames of the sender are lost at random. Each way takes 20 ms. */
#define ONE_WAY_MS 20u
#define WIRE_SLOTS 128
static struct {
    uint32_t due;
    uint16_t len;
    uint8_t data[900];
} wire[WIRE_SLOTS];
static unsigned wire_head, wire_count, loss_permille;
static uint32_t drop_state;

static err_t lossy_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    if (wire_count == WIRE_SLOTS || p->tot_len > sizeof wire[0].data)
        return ERR_OK;
    unsigned i = (wire_head + wire_count) % WIRE_SLOTS;
    uint8_t *f = wire[i].data;
    wire[i].len = pbuf_copy_partial(p, f, p->tot_len, 0);
    if (get16(f + (f[0] & 0x0f) * 4) == PEER_PORT) { /* from the sender */
        drop_state ^= drop_state << 13;
        drop_state ^= drop_state >> 17;
        drop_state ^= drop_state << 5;
        if (drop_state % 1000u < loss_permille)
            return ERR_OK;
    }
    uint8_t a[4];
    memcpy(a, f + 12, 4);
    memcpy(f + 12, f + 16, 4);
    memcpy(f + 16, a, 4);
    wire[i].due = now_ms + ONE_WAY_MS;
    wire_count++;
    return ERR_OK;
}

#define TOTAL (400u * 1024u)
static uint32_t sent_bytes, got_bytes;
static struct tcp_pcb *server;

static void push(void) {
    static const uint8_t block[TCP_MSS];
    while (server != NULL && sent_bytes < TOTAL && tcp_sndbuf(server) >= sizeof block &&
           tcp_write(server, block, sizeof block, 0) == ERR_OK)
        sent_bytes += sizeof block;
    if (server != NULL)
        (void)tcp_output(server);
}

static err_t server_sent(void *arg, struct tcp_pcb *pcb, u16_t len) {
    (void)arg;
    (void)pcb;
    (void)len;
    push();
    return ERR_OK;
}

static err_t server_accept(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    (void)err;
    server = pcb;
    tcp_sent(pcb, server_sent);
    push();
    return ERR_OK;
}

static uint32_t download(unsigned permille, uint32_t seed) {
    loss_permille = 0;
    drop_state = seed;
    sent_bytes = got_bytes = 0;
    server = NULL;
    wire_head = wire_count = 0;
    generation++;
    zn_tcp_connect_init(&tcn, signal_none, NULL);
    zn_tcp_rx_init(&rx, signal_none, NULL, TCP_WND, ZNS_RX_PBUFS);
    struct tcp_pcb *l = tcp_new();
    tcp_bind(l, IP_ANY_TYPE, PEER_PORT);
    l = tcp_listen(l);
    tcp_accept(l, server_accept);
    zn_identity_t id = ident(0);
    zn_tcp_connect_start(&tcn, &id, 1, PEER_ADDR, PEER_PORT, now_ms, 60000);
    uint32_t began = now_ms;
    bool adopted = false;
    while (got_bytes < TOTAL && now_ms - began < 3600000u) {
        now_ms++;
        sys_check_timeouts();
        while (wire_count > 0 && wire[wire_head].due <= now_ms) {
            struct pbuf *p = pbuf_alloc(PBUF_RAW, wire[wire_head].len, PBUF_POOL);
            if (p != NULL) {
                pbuf_take(p, wire[wire_head].data, p->tot_len);
                if (nif.input(p, &nif) != ERR_OK)
                    pbuf_free(p);
            }
            wire_head = (wire_head + 1) % WIRE_SLOTS;
            wire_count--;
        }
        if (!adopted && zn_tcp_rx_adopt(&rx, &tcn, &id) == ZN_STATUS_OK)
            adopted = true;
        if (adopted) {
            uint8_t buf[1024];
            got_bytes += (uint32_t)stream_read(0, buf, sizeof buf);
            loss_permille = permille;
        }
    }
    uint32_t took = now_ms - began;
    zn_tcp_rx_reset(&rx, 2);
    if (server != NULL)
        tcp_abort(server);
    tcp_close(l);
    wire_head = wire_count = 0;
    for (unsigned i = 0; i < 20; i++) {
        now_ms += 250;
        sys_check_timeouts();
        wire_head = wire_count = 0;
    }
    return took;
}

static void loss(void) {
    static const unsigned permille[] = {0, 10, 30, 100};
    nif.output = lossy_output;
    for (unsigned i = 0; i < sizeof permille / sizeof permille[0]; i++) {
        uint32_t total = 0;
        for (uint32_t seed = 1; seed <= 8; seed++)
            total += download(permille[i], seed * 0x9e3779b9u);
        printf("loss %u.%u %%: %u KiB in %u.%u s, mean of 8\n", permille[i] / 10,
               permille[i] % 10, TOTAL / 1024, total / 8 / 1000, total / 8 % 1000 / 100);
    }
}

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IONBF, 0);
    lwip_init();
    ip4_addr_t a = {DEVICE_ADDR}, mask, gw = {PEER_ADDR};
    IP4_ADDR(&mask, 255, 255, 255, 0);
    netif_add(&nif, &a, &mask, &gw, NULL, fake_init, ip4_input);
    netif_set_default(&nif);
    netif_set_up(&nif);
    netif_set_link_up(&nif);
    NETIF_SET_CHECKSUM_CTRL(&nif, NETIF_CHECKSUM_DISABLE_ALL);
    if (argc > 1 && strcmp(argv[1], "loss") == 0) {
        loss();
        return 0;
    }
    ip_addr_t server_addr = IPADDR4_INIT(PEER_ADDR);
    dns_setserver(0, &server_addr);
    printf("pool host tests: pool %u, table %u, out of order %u in all\n", PBUF_POOL_SIZE,
           (unsigned)ZNS_RX_PBUFS, (unsigned)ZN_OOSEQ_PBUFS);
    case_unread();
    case_five_unread();
    case_ooseq();
    case_unread_ooseq();
    case_hostile();
    if (failures != 0) {
        printf("pool host tests: %d failed\n", failures);
        return 1;
    }
    printf("pool host tests: ok\n");
    return 0;
}

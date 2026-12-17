/* N27: host tests for firmware/net/udp.c over the pinned raw lwIP core.
 *
 * The fakes follow the N07 harness (experiment/netnative/test/lwip): a clock
 * only the test advances; an IP-layer netif (10.0.0.1/24) whose output goes
 * to a fixed wire queue the test reads with its own parser; and mem_malloc
 * and memp_malloc wrapped at link time so a case can fail chosen allocations
 * and every case checks that heap and pool blocks, pbufs included, balance.
 * Inbound datagrams are built here with checksums computed here, not by
 * lwIP, and handed to the netif as a driver would.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "udp host tests: ok".
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/mem.h"
#include "lwip/memp.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/timeouts.h"
#include "lwip/udp.h"

#include "udp.h"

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

static uint32_t now_ms = 0xfffff000u;
u32_t sys_now(void) { return now_ms; }

void *__real_mem_malloc(mem_size_t size);
void __real_mem_free(void *mem);
void *__real_memp_malloc(memp_t type);
void __real_memp_free(memp_t type, void *mem);

static uint32_t alloc_calls, fail_at, fail_len = 1, alloc_refused;
static int32_t live_heap, live_pool, live_pbuf_pool, live_udp;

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
    if (p != NULL && type == MEMP_PBUF_POOL)
        live_pbuf_pool++;
    if (p != NULL && type == MEMP_UDP_PCB)
        live_udp++;
    return p;
}

void __wrap_memp_free(memp_t type, void *mem) {
    if (mem != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool--;
    if (mem != NULL && type == MEMP_PBUF_POOL)
        live_pbuf_pool--;
    if (mem != NULL && type == MEMP_UDP_PCB)
        live_udp--;
    __real_memp_free(type, mem);
}

#define WIRE_SLOTS 16
#define FRAME_MAX 1600
struct frame {
    uint16_t len;
    uint8_t data[FRAME_MAX];
};
static struct netif nif;
static struct frame wire[WIRE_SLOTS];
static unsigned wire_head, wire_count;
static err_t output_result;

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    if (output_result != ERR_OK)
        return output_result;
    if (wire_count == WIRE_SLOTS || p->tot_len > FRAME_MAX)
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
    n->flags = NETIF_FLAG_BROADCAST; /* directed broadcast needs it */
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

static uint16_t get16(const uint8_t *b) { return (uint16_t)(b[0] << 8 | b[1]); }

#define A(a, b, c, d) ((uint32_t)(a) | (uint32_t)(b) << 8 | (uint32_t)(c) << 16 | (uint32_t)(d) << 24)
static const uint32_t HOST = A(10, 0, 0, 1);
static const uint32_t PEER = A(10, 0, 0, 2);
static const uint32_t OTHER = A(10, 0, 0, 3);
static const uint32_t SUBNET_BCAST = A(10, 0, 0, 255);
static const uint32_t ALL_BCAST = 0xffffffffu;
static const uint32_t MCAST = A(224, 0, 0, 251);

static uint8_t pkt[FRAME_MAX];

/* IPv4 + UDP with addresses in network order as stored in memory. */
static uint16_t build_udp(uint8_t *out, uint32_t src, uint16_t sport, uint32_t dst,
                          uint16_t dport, const void *payload, uint16_t plen) {
    uint16_t ulen = (uint16_t)(8 + plen), tlen = (uint16_t)(20 + ulen);
    memset(out, 0, tlen);
    out[0] = 0x45;
    put16(out + 2, tlen);
    put16(out + 4, 0x1234);
    out[8] = 64;
    out[9] = 17;
    memcpy(out + 12, &src, 4);
    memcpy(out + 16, &dst, 4);
    put16(out + 10, fold(sum16(out, 20, 0)));
    uint8_t *u = out + 20;
    put16(u, sport);
    put16(u + 2, dport);
    put16(u + 4, ulen);
    if (plen)
        memcpy(u + 8, payload, plen);
    uint8_t pseudo[12] = {0};
    memcpy(pseudo, &src, 4);
    memcpy(pseudo + 4, &dst, 4);
    pseudo[9] = 17;
    put16(pseudo + 10, ulen);
    uint16_t c = fold(sum16(u, ulen, sum16(pseudo, 12, 0)));
    put16(u + 6, c == 0 ? 0xffff : c);
    return tlen;
}

/* Hands one datagram to lwIP as a driver would: a pool pbuf, then input. */
static void deliver(uint32_t src, uint16_t sport, uint32_t dst, uint16_t dport,
                    const void *payload, uint16_t plen) {
    uint16_t len = build_udp(pkt, src, sport, dst, dport, payload, plen);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, len, PBUF_POOL);
    if (p == NULL)
        return;
    pbuf_take(p, pkt, len);
    if (nif.input(p, &nif) != ERR_OK)
        pbuf_free(p);
}

/* A sent frame, parsed and checked here. */
struct sent {
    uint32_t src, dst;
    uint16_t sport, dport, plen;
    const uint8_t *payload;
};

static bool parse_sent(const struct frame *f, struct sent *s) {
    const uint8_t *d = f->data;
    if (f->len < 28 || d[0] != 0x45 || d[9] != 17 || get16(d + 2) != f->len ||
        fold(sum16(d, 20, 0)) != 0)
        return false;
    uint16_t ulen = get16(d + 24);
    if (ulen != f->len - 20)
        return false;
    uint8_t pseudo[12] = {0};
    memcpy(pseudo, d + 12, 8);
    pseudo[9] = 17;
    put16(pseudo + 10, ulen);
    if (get16(d + 26) != 0 && fold(sum16(d + 20, ulen, sum16(pseudo, 12, 0))) != 0)
        return false;
    memcpy(&s->src, d + 12, 4);
    memcpy(&s->dst, d + 16, 4);
    s->sport = get16(d + 20);
    s->dport = get16(d + 22);
    s->plen = (uint16_t)(ulen - 8);
    s->payload = d + 28;
    return true;
}

/* ---- signals ------------------------------------------------------------ */

#define SIGNALS 1024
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

static unsigned signals_for(uint16_t index, uint32_t generation, uint32_t flags) {
    unsigned n = 0;
    for (unsigned i = 0; i < nsig && i < SIGNALS; i++)
        if (sig[i].index == index && sig[i].generation == generation && sig[i].flags == flags)
            n++;
    return n;
}

/* ---- setup -------------------------------------------------------------- */

static zn_udp_t table;
static int32_t base_heap, base_pool, base_udp;
static uint32_t sequence = 1;

static zn_identity_t ident(uint16_t index, uint32_t iface) {
    zn_identity_t id = {.vm_epoch = 1, .generation = 3, .interface_epoch = iface,
                        .sequence = sequence++, .index = index, .slot = 2, .reserved = 0};
    return id;
}

static void start(const char *name) {
    static bool ready;
    current = name;
    wire_head = wire_count = 0;
    output_result = ERR_OK;
    fail_at = 0;
    fail_len = 1;
    nsig = 0;
    if (!ready) {
        lwip_init();
        ip4_addr_t a, m, g;
        IP4_ADDR(&a, 10, 0, 0, 1);
        IP4_ADDR(&m, 255, 255, 255, 0);
        IP4_ADDR(&g, 0, 0, 0, 0);
        netif_add(&nif, &a, &m, &g, NULL, fake_init, ip4_input);
        netif_set_default(&nif);
        ready = true;
    }
    netif_set_up(&nif);
    netif_set_link_up(&nif);
    zn_udp_init(&table, record, NULL);
    base_heap = live_heap;
    base_pool = live_pool;
    base_udp = live_udp;
}

static bool balanced(void) {
    if (live_heap != base_heap || live_pool != base_pool || live_udp != base_udp ||
        live_pbuf_pool != 0) {
        printf("     live heap %d (start %d), pool %d (start %d), udp %d (start %d), "
               "pbuf pool %d\n",
               live_heap, base_heap, live_pool, base_pool, live_udp, base_udp, live_pbuf_pool);
        return false;
    }
    return true;
}

static bool table_empty(void) {
    for (unsigned i = 0; i < ZN_UDP_ENDPOINTS; i++)
        if (table.entries[i].state != ZN_UDP_FREE || table.entries[i].pcb != NULL ||
            table.entries[i].token != 0)
            return false;
    return true;
}

static void finish(void) {
    fail_at = 0;
    output_result = ERR_OK;
    wire_head = wire_count = 0;
    printf("ok   %s\n", current);
}

static zn_udp_stats_t stats_of(const zn_identity_t *id) {
    zn_udp_stats_t s;
    memset(&s, 0xee, sizeof s);
    zn_udp_stats(&table, id, &s);
    return s;
}

/* ---- cases -------------------------------------------------------------- */

static void case_bound(void) {
    start("bound endpoint receives datagrams in order with their source");
    zn_identity_t id = ident(4, 7);
    CHECK(zn_udp_open(&table, &id, 7, 5000, 0) == ZN_STATUS_OK);
    CHECK(zn_udp_local_port(&table, &id) == 5000);
    CHECK(live_udp == base_udp + 1);
    deliver(PEER, 7000, HOST, 5000, "abc", 3);
    deliver(OTHER, 7001, HOST, 5000, "de", 2);
    CHECK(signals_for(4, id.sequence, ZN_UDP_SIGNAL_READABLE) == 2);
    CHECK(nsig == 2);
    CHECK(zn_udp_pending(&table, &id) == 2);
    CHECK(live_pbuf_pool == 0); /* no pbuf held for the endpoint */
    uint8_t buf[16];
    zn_udp_meta_t m;
    CHECK(zn_udp_recv(&table, &id, buf, sizeof buf, &m) == ZN_STATUS_OK);
    CHECK(m.length == 3 && m.size == 3 && !m.truncated && memcmp(buf, "abc", 3) == 0);
    CHECK(m.address == PEER && m.port == 7000);
    CHECK(zn_udp_recv(&table, &id, buf, sizeof buf, &m) == ZN_STATUS_OK);
    CHECK(m.length == 2 && m.address == OTHER && m.port == 7001 && memcmp(buf, "de", 2) == 0);
    CHECK(zn_udp_recv(&table, &id, buf, sizeof buf, &m) == ZN_STATUS_WOULD_BLOCK);
    zn_udp_stats_t s = stats_of(&id);
    CHECK(s.received == 2 && s.taken == 2);
    CHECK(zn_udp_close(&table, &id) == ZN_STATUS_OK);
    CHECK(table_empty());
    CHECK(balanced());
    finish();
}

static void case_zero_length(void) {
    start("zero-length datagrams are data both ways");
    zn_identity_t id = ident(1, 7);
    CHECK(zn_udp_open(&table, &id, 7, 5001, 0) == ZN_STATUS_OK);
    deliver(PEER, 7000, HOST, 5001, NULL, 0);
    CHECK(zn_udp_pending(&table, &id) == 1);
    CHECK(signals_for(1, id.sequence, ZN_UDP_SIGNAL_READABLE) == 1);
    zn_udp_meta_t m;
    CHECK(zn_udp_recv(&table, &id, NULL, 0, &m) == ZN_STATUS_OK);
    CHECK(m.length == 0 && m.size == 0 && !m.truncated && m.port == 7000);
    CHECK(zn_udp_recv(&table, &id, NULL, 0, &m) == ZN_STATUS_WOULD_BLOCK);
    CHECK(zn_udp_send(&table, &id, PEER, 9, NULL, 0) == ZN_STATUS_OK);
    struct frame f;
    struct sent s;
    CHECK(wire_pop(&f) && parse_sent(&f, &s));
    CHECK(s.plen == 0 && s.dst == PEER && s.dport == 9 && s.sport == 5001 && s.src == HOST);
    CHECK(zn_udp_close(&table, &id) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_connected(void) {
    start("connected endpoint sends to its peer and takes only its peer");
    zn_identity_t id = ident(2, 7);
    CHECK(zn_udp_open(&table, &id, 7, 0, 0) == ZN_STATUS_OK);
    uint16_t local = zn_udp_local_port(&table, &id);
    CHECK(local != 0);
    CHECK(zn_udp_send(&table, &id, 0, 0, "x", 1) == ZN_STATUS_INVALID); /* not connected */
    CHECK(zn_udp_connect(&table, &id, 0, 123) == ZN_STATUS_INVALID);
    CHECK(zn_udp_connect(&table, &id, PEER, 0) == ZN_STATUS_INVALID);
    CHECK(zn_udp_connect(&table, &id, PEER, 123) == ZN_STATUS_OK);
    CHECK(zn_udp_send(&table, &id, 0, 0, "hello", 5) == ZN_STATUS_OK);
    struct frame f;
    struct sent s;
    CHECK(wire_pop(&f) && parse_sent(&f, &s));
    CHECK(s.src == HOST && s.dst == PEER && s.sport == local && s.dport == 123);
    CHECK(s.plen == 5 && memcmp(s.payload, "hello", 5) == 0);
    /* An explicit address still works on a connected endpoint. */
    CHECK(zn_udp_send(&table, &id, OTHER, 77, "y", 1) == ZN_STATUS_OK);
    CHECK(wire_pop(&f) && parse_sent(&f, &s) && s.dst == OTHER && s.dport == 77);
    /* Other sources never reach the ring. */
    deliver(PEER, 124, HOST, local, "bad", 3);
    deliver(OTHER, 123, HOST, local, "bad", 3);
    CHECK(zn_udp_pending(&table, &id) == 0);
    deliver(PEER, 123, HOST, local, "ok", 2);
    CHECK(zn_udp_pending(&table, &id) == 1);
    zn_udp_meta_t m;
    uint8_t buf[4];
    CHECK(zn_udp_recv(&table, &id, buf, sizeof buf, &m) == ZN_STATUS_OK);
    CHECK(m.address == PEER && m.port == 123 && m.length == 2);
    CHECK(zn_udp_stats(&table, &id, &(zn_udp_stats_t){0}) == ZN_STATUS_OK);
    CHECK(stats_of(&id).sent == 2);
    while (wire_pop(&f)) /* ICMP port unreachable for the refused ones */
        ;
    CHECK(zn_udp_close(&table, &id) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_source(void) {
    start("source validation drops port 0 and foreign peers after connect");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_udp_open(&table, &id, 7, 5003, 0) == ZN_STATUS_OK);
    deliver(PEER, 0, HOST, 5003, "z", 1);
    CHECK(zn_udp_pending(&table, &id) == 0);
    CHECK(stats_of(&id).dropped_source == 1);
    deliver(PEER, 1, HOST, 5003, "a", 1);
    CHECK(zn_udp_pending(&table, &id) == 1);
    /* Connect keeps what is queued; later foreign datagrams are dropped by
     * lwIP's own match or by the entry's check. */
    CHECK(zn_udp_connect(&table, &id, PEER, 1) == ZN_STATUS_OK);
    CHECK(zn_udp_pending(&table, &id) == 1);
    deliver(PEER, 0, HOST, 5003, "z", 1);
    CHECK(zn_udp_pending(&table, &id) == 1);
    CHECK(nsig == 1);
    CHECK(zn_udp_close(&table, &id) == ZN_STATUS_OK);
    struct frame f;
    while (wire_pop(&f))
        ;
    CHECK(balanced());
    finish();
}

static void case_broadcast(void) {
    start("broadcast needs the opt-in, multicast is refused");
    zn_identity_t plain = ident(5, 7), opted = ident(6, 7);
    CHECK(zn_udp_open(&table, &plain, 7, 6000, 0) == ZN_STATUS_OK);
    CHECK(zn_udp_open(&table, &opted, 7, 6001, ZN_UDP_BROADCAST) == ZN_STATUS_OK);
    CHECK(zn_udp_open(&table, &(zn_identity_t){.index = 9, .interface_epoch = 7}, 7, 6002, 2) ==
          ZN_STATUS_INVALID);
    deliver(PEER, 7000, SUBNET_BCAST, 6000, "b", 1);
    deliver(PEER, 7000, ALL_BCAST, 6000, "b", 1);
    deliver(PEER, 7000, MCAST, 6000, "m", 1);
    CHECK(zn_udp_pending(&table, &plain) == 0);
    CHECK(stats_of(&plain).dropped_dest == 3);
    deliver(PEER, 7000, SUBNET_BCAST, 6001, "b", 1);
    deliver(PEER, 7000, ALL_BCAST, 6001, "c", 1);
    deliver(PEER, 7000, MCAST, 6001, "m", 1);
    CHECK(zn_udp_pending(&table, &opted) == 2);
    CHECK(stats_of(&opted).dropped_dest == 1);
    CHECK(zn_udp_send(&table, &plain, SUBNET_BCAST, 9, "x", 1) == ZN_STATUS_INVALID);
    CHECK(zn_udp_send(&table, &plain, ALL_BCAST, 9, "x", 1) == ZN_STATUS_INVALID);
    CHECK(zn_udp_send(&table, &plain, MCAST, 9, "x", 1) == ZN_STATUS_INVALID);
    CHECK(zn_udp_connect(&table, &plain, ALL_BCAST, 9) == ZN_STATUS_INVALID);
    CHECK(zn_udp_connect(&table, &opted, MCAST, 9) == ZN_STATUS_INVALID);
    CHECK(wire_count == 0);
    CHECK(zn_udp_send(&table, &opted, ALL_BCAST, 9, "x", 1) == ZN_STATUS_OK);
    CHECK(zn_udp_send(&table, &opted, SUBNET_BCAST, 9, "x", 1) == ZN_STATUS_OK);
    CHECK(zn_udp_send(&table, &opted, MCAST, 9, "x", 1) == ZN_STATUS_INVALID);
    struct frame f;
    struct sent s;
    CHECK(wire_pop(&f) && parse_sent(&f, &s) && s.dst == ALL_BCAST);
    CHECK(wire_pop(&f) && parse_sent(&f, &s) && s.dst == SUBNET_BCAST);
    CHECK(zn_udp_close(&table, &plain) == ZN_STATUS_OK);
    CHECK(zn_udp_close(&table, &opted) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static uint8_t big[1500];

static void case_truncation(void) {
    start("truncation keeps a prefix and reports the wire size");
    for (unsigned i = 0; i < sizeof big; i++)
        big[i] = (uint8_t)(i * 7 + 1);
    zn_identity_t id = ident(7, 7);
    CHECK(zn_udp_open(&table, &id, 7, 5007, 0) == ZN_STATUS_OK);
    static uint8_t buf[1500];
    zn_udp_meta_t m;
    static const uint16_t sizes[] = {1199, 1200, 1201, 1472};
    for (unsigned k = 0; k < 4; k++) {
        uint16_t n = sizes[k];
        deliver(PEER, 1, HOST, 5007, big, n);
        CHECK(zn_udp_pending(&table, &id) == 1);
        memset(buf, 0, sizeof buf);
        CHECK(zn_udp_recv(&table, &id, buf, sizeof buf, &m) == ZN_STATUS_OK);
        uint16_t kept = n > ZN_UDP_DATAGRAM_MAX ? ZN_UDP_DATAGRAM_MAX : n;
        CHECK(m.size == n && m.length == kept && m.truncated == (kept < n));
        CHECK(memcmp(buf, big, kept) == 0 && buf[kept] == 0);
    }
    CHECK(stats_of(&id).truncated == 2);
    /* A short caller buffer: prefix, full size, datagram consumed. */
    deliver(PEER, 1, HOST, 5007, big, 100);
    deliver(PEER, 1, HOST, 5007, big + 1, 5);
    CHECK(zn_udp_recv(&table, &id, buf, 10, &m) == ZN_STATUS_OK);
    CHECK(m.length == 10 && m.size == 100 && m.truncated && memcmp(buf, big, 10) == 0);
    CHECK(zn_udp_recv(&table, &id, buf, 5, &m) == ZN_STATUS_OK);
    CHECK(m.length == 5 && m.size == 5 && !m.truncated && memcmp(buf, big + 1, 5) == 0);
    deliver(PEER, 1, HOST, 5007, big, 3);
    CHECK(zn_udp_recv(&table, &id, NULL, 0, &m) == ZN_STATUS_OK);
    CHECK(m.length == 0 && m.size == 3 && m.truncated);
    CHECK(zn_udp_recv(&table, &id, NULL, 4, &m) == ZN_STATUS_INVALID);
    /* Oversize sends are refused before any allocation. */
    uint32_t calls = alloc_calls;
    CHECK(zn_udp_send(&table, &id, PEER, 9, big, ZN_UDP_DATAGRAM_MAX + 1) == ZN_STATUS_INVALID);
    CHECK(alloc_calls == calls);
    CHECK(zn_udp_send(&table, &id, PEER, 9, big, ZN_UDP_DATAGRAM_MAX) == ZN_STATUS_OK);
    struct frame f;
    struct sent s;
    CHECK(wire_pop(&f) && parse_sent(&f, &s) && s.plen == ZN_UDP_DATAGRAM_MAX);
    CHECK(memcmp(s.payload, big, ZN_UDP_DATAGRAM_MAX) == 0);
    CHECK(zn_udp_close(&table, &id) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_full(void) {
    start("a full ring drops the newest datagram and keeps the queued ones");
    zn_identity_t id = ident(8, 7);
    CHECK(zn_udp_open(&table, &id, 7, 5008, 0) == ZN_STATUS_OK);
    char c = 'a';
    for (unsigned i = 0; i < ZN_UDP_QUEUED + 2; i++, c++)
        deliver(PEER, 1, HOST, 5008, &c, 1);
    CHECK(zn_udp_pending(&table, &id) == ZN_UDP_QUEUED);
    CHECK(stats_of(&id).dropped_full == 2);
    CHECK(signals_for(8, id.sequence, ZN_UDP_SIGNAL_READABLE) == ZN_UDP_QUEUED);
    CHECK(live_pbuf_pool == 0);
    char b;
    zn_udp_meta_t m;
    CHECK(zn_udp_recv(&table, &id, &b, 1, &m) == ZN_STATUS_OK && b == 'a');
    c = 'z';
    deliver(PEER, 1, HOST, 5008, &c, 1);
    CHECK(zn_udp_recv(&table, &id, &b, 1, &m) == ZN_STATUS_OK && b == 'b');
    CHECK(zn_udp_recv(&table, &id, &b, 1, &m) == ZN_STATUS_OK && b == 'z');
    CHECK(zn_udp_recv(&table, &id, &b, 1, &m) == ZN_STATUS_WOULD_BLOCK);
    CHECK(zn_udp_close(&table, &id) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_pressure(void) {
    start("allocation pressure and netif errors free everything");
    zn_identity_t id = ident(9, 7);
    /* Open: the PCB pool refuses. */
    fail_at = alloc_calls + 1;
    CHECK(zn_udp_open(&table, &id, 7, 5009, 0) == ZN_STATUS_NO_SPACE);
    CHECK(table_empty() && balanced());
    CHECK(zn_udp_open(&table, &id, 7, 5009, 0) == ZN_STATUS_OK);
    /* Each allocation of a send fails once in turn. */
    unsigned refused = 0, ok = 0;
    for (uint32_t k = 1; k <= 8; k++) {
        fail_at = alloc_calls + k;
        zn_status_t st = zn_udp_send(&table, &id, PEER, 9, "abcd", 4);
        fail_at = 0;
        CHECK(st == ZN_STATUS_OK || st == ZN_STATUS_NO_SPACE);
        if (st == ZN_STATUS_OK)
            ok++;
        else
            refused++;
        CHECK(live_heap == base_heap && live_pbuf_pool == 0);
    }
    CHECK(refused >= 1 && ok >= 1);
    CHECK(stats_of(&id).send_refused == refused);
    wire_head = wire_count = 0;
    /* Driver error, link down. */
    output_result = ERR_IF;
    CHECK(zn_udp_send(&table, &id, PEER, 9, "a", 1) == ZN_STATUS_IO);
    output_result = ERR_OK;
    netif_set_link_down(&nif);
    CHECK(zn_udp_send(&table, &id, PEER, 9, "a", 1) == ZN_STATUS_IO);
    netif_set_link_up(&nif);
    wire_head = wire_count = 0;
    /* Receive pbufs are released even while the ring is full and the
     * datagram is dropped. */
    for (int i = 0; i < 20; i++)
        deliver(PEER, 1, HOST, 5009, big, 900);
    CHECK(live_pbuf_pool == 0);
    CHECK(zn_udp_close(&table, &id) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_capacity(void) {
    start("busy index, taken port and full tables are refused cleanly");
    zn_identity_t ids[ZN_UDP_ENDPOINTS + 1];
    for (unsigned i = 0; i <= ZN_UDP_ENDPOINTS; i++)
        ids[i] = ident((uint16_t)(10 + i), 7);
    CHECK(zn_udp_open(&table, &ids[0], 7, 5100, 0) == ZN_STATUS_OK);
    zn_identity_t again = ident(10, 7);
    CHECK(zn_udp_open(&table, &again, 7, 5101, 0) == ZN_STATUS_BUSY);
    CHECK(zn_udp_open(&table, &ids[1], 7, 5100, 0) == ZN_STATUS_BUSY); /* port */
    CHECK(live_udp == base_udp + 1);
    for (unsigned i = 1; i < ZN_UDP_ENDPOINTS; i++)
        CHECK(zn_udp_open(&table, &ids[i], 7, (uint16_t)(5100 + i), 0) == ZN_STATUS_OK);
    CHECK(zn_udp_open(&table, &ids[ZN_UDP_ENDPOINTS], 7, 5200, 0) == ZN_STATUS_NO_SPACE);
    CHECK(live_udp == base_udp + (int32_t)ZN_UDP_ENDPOINTS);
    for (unsigned i = 0; i < ZN_UDP_ENDPOINTS; i++)
        CHECK(zn_udp_close(&table, &ids[i]) == ZN_STATUS_OK);
    /* lwIP's PCB pool runs out before the table does. */
    struct udp_pcb *hold[MEMP_NUM_UDP_PCB];
    unsigned held = 0;
    while (held < MEMP_NUM_UDP_PCB - 1 && (hold[held] = udp_new()) != NULL)
        held++;
    zn_identity_t a = ident(20, 7), b = ident(21, 7);
    CHECK(zn_udp_open(&table, &a, 7, 0, 0) == ZN_STATUS_OK);
    CHECK(zn_udp_open(&table, &b, 7, 0, 0) == ZN_STATUS_NO_SPACE);
    CHECK(zn_udp_close(&table, &a) == ZN_STATUS_OK);
    while (held > 0)
        udp_remove(hold[--held]);
    CHECK(table_empty());
    CHECK(balanced());
    finish();
}

static void case_identity(void) {
    start("only the full identity names an endpoint");
    zn_identity_t id = ident(11, 7);
    CHECK(zn_udp_open(&table, &id, 8, 5011, 0) == ZN_STATUS_STALE); /* other epoch */
    zn_identity_t bad = id;
    bad.reserved = 1;
    CHECK(zn_udp_open(&table, &bad, 7, 5011, 0) == ZN_STATUS_INVALID);
    CHECK(table_empty());
    CHECK(zn_udp_open(&table, &id, 7, 5011, 0) == ZN_STATUS_OK);
    deliver(PEER, 1, HOST, 5011, "q", 1);
    zn_identity_t variants[6];
    for (int i = 0; i < 6; i++)
        variants[i] = id;
    variants[0].vm_epoch++;
    variants[1].generation++;
    variants[2].interface_epoch++;
    variants[3].sequence++;
    variants[4].slot++;
    variants[5].index++;
    zn_udp_meta_t m;
    for (int i = 0; i < 6; i++) {
        CHECK(zn_udp_recv(&table, &variants[i], NULL, 0, &m) == ZN_STATUS_STALE);
        CHECK(zn_udp_send(&table, &variants[i], PEER, 1, "x", 1) == ZN_STATUS_STALE);
        CHECK(zn_udp_connect(&table, &variants[i], PEER, 1) == ZN_STATUS_STALE);
        CHECK(zn_udp_pending(&table, &variants[i]) == 0);
        CHECK(zn_udp_local_port(&table, &variants[i]) == 0);
        CHECK(zn_udp_close(&table, &variants[i]) == ZN_STATUS_STALE);
    }
    CHECK(zn_udp_pending(&table, &id) == 1);
    CHECK(wire_count == 0);
    CHECK(zn_udp_close(&table, &id) == ZN_STATUS_OK);
    CHECK(zn_udp_close(&table, &id) == ZN_STATUS_STALE);
    CHECK(balanced());
    finish();
}

static void case_interface(void) {
    start("an interface epoch change ends old endpoints once");
    zn_identity_t old1 = ident(12, 7), old2 = ident(13, 7), fresh = ident(14, 8);
    CHECK(zn_udp_open(&table, &old1, 7, 5012, 0) == ZN_STATUS_OK);
    CHECK(zn_udp_open(&table, &old2, 7, 5013, 0) == ZN_STATUS_OK);
    deliver(PEER, 1, HOST, 5012, "q", 1);
    CHECK(zn_udp_pending(&table, &old1) == 1);
    nsig = 0;
    CHECK(zn_udp_interface(&table, 8) == 2);
    CHECK(nsig == 2);
    CHECK(signals_for(12, old1.sequence, ZN_UDP_SIGNAL_ENDED) == 1);
    CHECK(signals_for(13, old2.sequence, ZN_UDP_SIGNAL_ENDED) == 1);
    CHECK(live_udp == base_udp); /* PCBs gone at once */
    CHECK(zn_udp_interface(&table, 8) == 0 && nsig == 2);
    zn_udp_meta_t m;
    CHECK(zn_udp_recv(&table, &old1, NULL, 0, &m) == ZN_STATUS_CANCELLED);
    CHECK(zn_udp_send(&table, &old1, PEER, 1, "x", 1) == ZN_STATUS_CANCELLED);
    CHECK(zn_udp_connect(&table, &old1, PEER, 1) == ZN_STATUS_CANCELLED);
    CHECK(zn_udp_pending(&table, &old1) == 0);
    CHECK(zn_udp_local_port(&table, &old1) == 0);
    /* The old port is free and the index stays taken until close. */
    deliver(PEER, 1, HOST, 5012, "q", 1);
    CHECK(nsig == 2);
    CHECK(zn_udp_open(&table, &fresh, 8, 5012, 0) == ZN_STATUS_OK);
    zn_identity_t reuse = ident(12, 8);
    CHECK(zn_udp_open(&table, &reuse, 8, 5014, 0) == ZN_STATUS_BUSY);
    CHECK(zn_udp_close(&table, &old1) == ZN_STATUS_OK);
    CHECK(zn_udp_open(&table, &reuse, 8, 5014, 0) == ZN_STATUS_OK);
    deliver(PEER, 1, HOST, 5012, "r", 1);
    CHECK(zn_udp_pending(&table, &fresh) == 1);
    CHECK(zn_udp_interface(&table, 8) == 0);
    CHECK(zn_udp_close(&table, &old2) == ZN_STATUS_OK);
    CHECK(zn_udp_close(&table, &fresh) == ZN_STATUS_OK);
    CHECK(zn_udp_close(&table, &reuse) == ZN_STATUS_OK);
    struct frame f;
    while (wire_pop(&f))
        ;
    CHECK(table_empty() && balanced());
    finish();
}

static void case_reset(void) {
    start("a VM epoch reset frees old endpoints without a signal");
    zn_identity_t old = ident(15, 7), ended = ident(16, 7), keep = ident(17, 7);
    keep.vm_epoch = 2;
    CHECK(zn_udp_open(&table, &old, 7, 5015, 0) == ZN_STATUS_OK);
    CHECK(zn_udp_open(&table, &ended, 7, 5016, 0) == ZN_STATUS_OK);
    CHECK(zn_udp_open(&table, &keep, 7, 5017, 0) == ZN_STATUS_OK);
    deliver(PEER, 1, HOST, 5015, "q", 1);
    nsig = 0;
    CHECK(zn_udp_reset(&table, 2) == 2);
    CHECK(nsig == 0);
    CHECK(zn_udp_close(&table, &old) == ZN_STATUS_STALE);
    CHECK(zn_udp_close(&table, &ended) == ZN_STATUS_STALE);
    CHECK(zn_udp_pending(&table, &keep) == 0);
    CHECK(zn_udp_local_port(&table, &keep) == 5017);
    CHECK(live_udp == base_udp + 1);
    CHECK(zn_udp_reset(&table, 2) == 0);
    CHECK(zn_udp_close(&table, &keep) == ZN_STATUS_OK);
    struct frame f;
    while (wire_pop(&f))
        ;
    CHECK(table_empty() && balanced());
    finish();
}

static void case_late(void) {
    start("a late callback with an old token frees its pbuf and changes nothing");
    zn_identity_t id = ident(18, 7);
    CHECK(zn_udp_open(&table, &id, 7, 5018, 0) == ZN_STATUS_OK);
    struct udp_pcb *pcb = table.entries[0].pcb;
    udp_recv_fn fn = pcb->recv;
    void *arg = pcb->recv_arg;
    CHECK(fn != NULL && arg != NULL && (uintptr_t)arg != (uintptr_t)&table.entries[0]);
    CHECK(zn_udp_close(&table, &id) == ZN_STATUS_OK);
    zn_identity_t next = ident(18, 7);
    CHECK(zn_udp_open(&table, &next, 7, 5018, 0) == ZN_STATUS_OK);
    CHECK(table.entries[0].token != (uint32_t)(uintptr_t)arg);
    struct udp_pcb *now = table.entries[0].pcb;
    ip_addr_t src;
    ip_addr_set_ip4_u32(&src, PEER);
    struct pbuf *p = pbuf_alloc(PBUF_TRANSPORT, 3, PBUF_RAM);
    CHECK(p != NULL);
    pbuf_take(p, "old", 3);
    nsig = 0;
    fn(arg, now, p, &src, 1); /* the old token against the new PCB */
    CHECK(nsig == 0);
    CHECK(zn_udp_pending(&table, &next) == 0);
    CHECK(table.late == 1);
    CHECK(zn_udp_close(&table, &next) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

/* ---- differential against a model -------------------------------------- */

struct model_dgram {
    uint16_t size;
    uint32_t addr;
    uint16_t port;
    uint8_t seed;
};
struct model {
    bool open, ended, connected, bcast;
    uint32_t raddr;
    uint16_t rport, lport;
    struct model_dgram q[ZN_UDP_QUEUED];
    unsigned head, count;
    zn_identity_t id;
};

static uint32_t rng;
static uint32_t rnd(uint32_t n) {
    rng ^= rng << 13;
    rng ^= rng >> 17;
    rng ^= rng << 5;
    return rng % n;
}

static void fill(uint8_t *b, uint16_t n, uint8_t seed) {
    for (uint16_t i = 0; i < n; i++)
        b[i] = (uint8_t)(seed + i * 31);
}

static void case_random(void) {
    start("random operations match an independent model");
    static uint8_t payload[1500], buf[1500], want[1500];
    unsigned ops = 0, seeds = 0;
    for (uint32_t seed = 1; seed <= 16; seed++) {
        rng = seed * 2654435761u;
        struct model m[2];
        memset(m, 0, sizeof m);
        uint32_t epoch = 7;
        for (unsigned step = 0; step < 2000; step++, ops++) {
            unsigned e = rnd(2);
            struct model *x = &m[e];
            switch (rnd(8)) {
            case 0: /* open or close */
                if (!x->open) {
                    x->id = ident((uint16_t)(24 + e), epoch);
                    x->bcast = rnd(2);
                    x->lport = (uint16_t)(6100 + e);
                    CHECK(zn_udp_open(&table, &x->id, epoch, x->lport,
                                      x->bcast ? ZN_UDP_BROADCAST : 0) == ZN_STATUS_OK);
                    x->open = true;
                    x->ended = x->connected = false;
                    x->head = x->count = 0;
                } else {
                    CHECK(zn_udp_close(&table, &x->id) == ZN_STATUS_OK);
                    x->open = false;
                }
                break;
            case 1: /* connect */
                if (x->open) {
                    uint16_t port = (uint16_t)(1 + rnd(3));
                    zn_status_t want_st = x->ended ? ZN_STATUS_CANCELLED : ZN_STATUS_OK;
                    CHECK(zn_udp_connect(&table, &x->id, PEER, port) == want_st);
                    if (!x->ended) {
                        x->connected = true;
                        x->raddr = PEER;
                        x->rport = port;
                    }
                }
                break;
            case 2: case 3: case 4: { /* datagram arrives */
                uint32_t src = rnd(4) == 0 ? OTHER : PEER;
                uint16_t sport = (uint16_t)rnd(4); /* 0 is invalid */
                uint32_t r = rnd(6);
                uint32_t dst = r == 0 ? SUBNET_BCAST : r == 1 ? ALL_BCAST : HOST;
                uint16_t size = (uint16_t)(rnd(5) == 0 ? 1190 + rnd(60) : rnd(40));
                uint8_t s = (uint8_t)rnd(256);
                fill(payload, size, s);
                deliver(src, sport, dst, (uint16_t)(6100 + e), payload, size);
                bool live = x->open && !x->ended;
                bool lwip_match = live && (!x->connected || (src == x->raddr && sport == x->rport));
                bool src_ok = sport != 0;
                bool dst_ok = dst == HOST || x->bcast;
                if (lwip_match && src_ok && dst_ok && x->count < ZN_UDP_QUEUED) {
                    x->q[(x->head + x->count) % ZN_UDP_QUEUED] =
                        (struct model_dgram){size, src, sport, s};
                    x->count++;
                }
                break;
            }
            case 5: case 6: { /* recv */
                if (!x->open)
                    break;
                size_t cap = rnd(3) == 0 ? rnd(8) : sizeof buf;
                zn_udp_meta_t mt;
                zn_status_t st = zn_udp_recv(&table, &x->id, buf, cap, &mt);
                if (x->ended) {
                    CHECK(st == ZN_STATUS_CANCELLED);
                } else if (x->count == 0) {
                    CHECK(st == ZN_STATUS_WOULD_BLOCK);
                } else {
                    struct model_dgram d = x->q[x->head];
                    x->head = (x->head + 1) % ZN_UDP_QUEUED;
                    x->count--;
                    uint16_t kept = d.size > ZN_UDP_DATAGRAM_MAX ? ZN_UDP_DATAGRAM_MAX : d.size;
                    uint16_t n = kept < cap ? kept : (uint16_t)cap;
                    CHECK(st == ZN_STATUS_OK);
                    CHECK(mt.size == d.size && mt.length == n && mt.truncated == (n < d.size));
                    CHECK(mt.address == d.addr && mt.port == d.port);
                    fill(want, n, d.seed);
                    CHECK(memcmp(buf, want, n) == 0);
                }
                break;
            }
            case 7: /* rarely, the interface epoch moves on */
                if (rnd(20) == 0) {
                    epoch++;
                    unsigned n = 0;
                    for (int i = 0; i < 2; i++)
                        if (m[i].open && !m[i].ended && m[i].id.interface_epoch != epoch) {
                            m[i].ended = true;
                            m[i].count = 0;
                            n++;
                        }
                    CHECK(zn_udp_interface(&table, epoch) == n);
                }
                break;
            }
            for (int i = 0; i < 2; i++)
                if (m[i].open)
                    CHECK(zn_udp_pending(&table, &m[i].id) == (m[i].ended ? 0 : m[i].count));
            CHECK(live_pbuf_pool == 0);
        }
        for (int i = 0; i < 2; i++)
            if (m[i].open)
                CHECK(zn_udp_close(&table, &m[i].id) == ZN_STATUS_OK);
        wire_head = wire_count = 0;
        CHECK(table_empty() && balanced());
        seeds++;
    }
    printf("note differential: %u seeds, %u operations, 0 differences\n", seeds, ops);
    finish();
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("udp host tests: lwIP %s\n", LWIP_VERSION_STRING);
    case_bound();
    case_zero_length();
    case_connected();
    case_source();
    case_broadcast();
    case_truncation();
    case_full();
    case_pressure();
    case_capacity();
    case_identity();
    case_interface();
    case_reset();
    case_late();
    case_random();
    if (failures != 0) {
        printf("udp host tests: %d failed\n", failures);
        return 1;
    }
    printf("udp host tests: ok\n");
    return 0;
}

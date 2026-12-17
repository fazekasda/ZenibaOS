// SPDX-License-Identifier: Apache-2.0
//
// N23 host harness: firmware/net/resolver.c over the pinned lwIP 2.2.1 core,
// patched with experiment/netnative/patches/lwip-dns-flush.patch.
//
// Fakes: a clock that only the test advances, a port lock with depth checks,
// an IP-layer netif that queues every packet lwIP sends, and a DNS server the
// test drives by hand: it reads a queued query and injects an answer with a
// chosen source address, transaction ID and IPv4 address.
//
// Every case runs in its own forked process, so lwIP's global DNS table
// starts empty each time. A case prints "FAIL <case>: <detail>" on the first
// broken check. run.sh relies on that prefix to name the case that caught a
// mutant.
//
// Built with -DCONTROL against the unpatched lwIP, dns_flush_all is a no-op
// here and the two control cases require the stale behaviour the patch
// removes: an old network's cached answer, and an old network's answer to a
// query a new lookup joined.

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#include "lwip/dns.h"
#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/ip4_addr.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/timeouts.h"
#include "lwip/udp.h"

#include "resolver.h"

// ---- fake clock, random source and lock ----

static uint32_t now_ms = 0xfffff000u; // crosses the u32 wrap
static unsigned rand_state = 12345u;
static int lock_depth;
static int lock_violations;

u32_t sys_now(void) {
    return now_ms;
}

unsigned int harness_rand(void) {
    rand_state = rand_state * 1103515245u + 12345u;
    return rand_state >> 1;
}

void harness_core_locked(void) {
    if (lock_depth != 1) {
        lock_violations++;
    }
}

static void port_lock(void *ctx) {
    (void)ctx;
    if (lock_depth++ != 0) {
        lock_violations++;
    }
}

static void port_unlock(void *ctx) {
    (void)ctx;
    if (--lock_depth != 0) {
        lock_violations++;
    }
}

#ifdef CONTROL
void dns_flush_all(void) {
}
#endif

// ---- signal record ----

static int signals;
static zn_identity_t signal_identity;
static uint32_t signal_operation;

static void port_signal(void *ctx, const zn_identity_t *identity, uint32_t operation) {
    (void)ctx;
    if (lock_depth != 1) {
        lock_violations++;
    }
    signals++;
    signal_identity = *identity;
    signal_operation = operation;
}

// ---- netif and DNS server ----

#define OUT_MAX 32
#define PKT_MAX 600

typedef struct {
    uint8_t bytes[PKT_MAX];
    uint16_t length;
} packet_t;

static struct netif nif;
static packet_t out[OUT_MAX];
static int out_count;

static err_t nif_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    if (out_count < OUT_MAX && p->tot_len <= PKT_MAX) {
        out[out_count].length = pbuf_copy_partial(p, out[out_count].bytes, p->tot_len, 0);
        out_count++;
    }
    return ERR_OK;
}

static err_t nif_init(struct netif *n) {
    n->output = nif_output;
    n->mtu = 1500;
    n->flags = NETIF_FLAG_BROADCAST;
    n->name[0] = 't';
    n->name[1] = 'e';
    return ERR_OK;
}

static uint32_t ip(uint8_t a, uint8_t b, uint8_t c, uint8_t d) {
    return ((uint32_t)a << 24) | ((uint32_t)b << 16) | ((uint32_t)c << 8) | d;
}

static uint32_t be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

static uint16_t be16(const uint8_t *p) {
    return (uint16_t)((p[0] << 8) | p[1]);
}

static void put16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}

static void put32(uint8_t *p, uint32_t v) {
    put16(p, (uint16_t)(v >> 16));
    put16(p + 2, (uint16_t)v);
}

#define LOCAL_IP ip(10, 0, 0, 2)
#define SERVER_IP ip(10, 0, 0, 1)

// The parts of a queued query.
typedef struct {
    uint32_t dst;
    uint16_t sport;
    uint16_t dport;
    uint16_t txid;
    char name[260];
    uint16_t question_length; // qname + qtype + qclass
    const uint8_t *question;
} query_t;

static bool parse_query(int k, query_t *q) {
    if (k < 0 || k >= out_count) {
        return false;
    }
    const uint8_t *b = out[k].bytes;
    unsigned ihl = (unsigned)(b[0] & 15u) * 4u;
    if (b[9] != 17 || out[k].length < ihl + 8 + 12) {
        return false;
    }
    q->dst = be32(b + 16);
    const uint8_t *u = b + ihl;
    q->sport = be16(u);
    q->dport = be16(u + 2);
    const uint8_t *d = u + 8;
    q->txid = be16(d);
    const uint8_t *s = d + 12;
    const uint8_t *end = b + out[k].length;
    size_t n = 0;
    const uint8_t *p = s;
    while (p < end && *p != 0) {
        unsigned len = *p++;
        if (p + len > end || n + len + 1 >= sizeof(q->name)) {
            return false;
        }
        if (n != 0) {
            q->name[n++] = '.';
        }
        memcpy(q->name + n, p, len);
        n += len;
        p += len;
    }
    q->name[n] = 0;
    if (p + 5 > end) {
        return false;
    }
    q->question = s;
    q->question_length = (uint16_t)(p + 5 - s);
    return true;
}

static uint16_t ip_checksum(const uint8_t *h, unsigned len) {
    uint32_t sum = 0;
    for (unsigned i = 0; i < len; i += 2) {
        sum += be16(h + i);
    }
    while (sum >> 16) {
        sum = (sum & 0xffffu) + (sum >> 16);
    }
    return (uint16_t)~sum;
}

// Answers query k from source src with one A record, or with rcode 3
// (NXDOMAIN) when address is 0. txid_delta changes the transaction ID.
static void answer_from(int k, uint32_t src, uint32_t address, uint16_t txid_delta) {
    query_t q;
    if (!parse_query(k, &q)) {
        printf("harness: no query %d to answer\n", k);
        return;
    }
    uint8_t pkt[PKT_MAX];
    memset(pkt, 0, sizeof(pkt));
    uint8_t *d = pkt + 28;
    put16(d, (uint16_t)(q.txid + txid_delta));
    put16(d + 2, address != 0 ? 0x8180 : 0x8183);
    put16(d + 4, 1);
    put16(d + 6, address != 0 ? 1 : 0);
    memcpy(d + 12, q.question, q.question_length);
    unsigned n = 12u + q.question_length;
    if (address != 0) {
        uint8_t *a = d + n;
        put16(a, 0xc00c);
        put16(a + 2, 1);
        put16(a + 4, 1);
        put32(a + 6, 300);
        put16(a + 10, 4);
        put32(a + 12, address);
        n += 16;
    }
    unsigned total = 28 + n;
    pkt[0] = 0x45;
    put16(pkt + 2, (uint16_t)total);
    pkt[8] = 64;
    pkt[9] = 17;
    put32(pkt + 12, src);
    put32(pkt + 16, LOCAL_IP);
    put16(pkt + 10, ip_checksum(pkt, 20));
    put16(pkt + 20, 53);
    put16(pkt + 22, q.sport);
    put16(pkt + 24, (uint16_t)(8 + n));
    // UDP checksum 0: none, which IPv4 allows.
    struct pbuf *p = pbuf_alloc(PBUF_RAW, (u16_t)total, PBUF_POOL);
    if (p == NULL) {
        printf("harness: no pbuf\n");
        return;
    }
    pbuf_take(p, pkt, (u16_t)total);
    port_lock(NULL);
    nif.input(p, &nif);
    port_unlock(NULL);
}

static void answer(int k, uint32_t address) {
    answer_from(k, SERVER_IP, address, 0);
}

static void advance(uint32_t ms) {
    while (ms-- > 0) {
        now_ms++;
        port_lock(NULL);
        sys_check_timeouts();
        port_unlock(NULL);
    }
}

static void set_server(uint32_t address) {
    ip_addr_t a;
    ip_addr_set_ip4_u32_val(a, lwip_htonl(address));
    port_lock(NULL);
    dns_setserver(0, &a);
    port_unlock(NULL);
}

static int udp_pcb_count(void) {
    int n = 0;
    port_lock(NULL);
    for (struct udp_pcb *p = udp_pcbs; p != NULL; p = p->next) {
        n++;
    }
    port_unlock(NULL);
    return n;
}

// ---- resolver under test ----

static zn_resolver_t R;

static zn_identity_t ident(uint32_t epoch, uint16_t index) {
    zn_identity_t id = {
        .vm_epoch = 7, .generation = 3, .interface_epoch = epoch, .sequence = 1,
        .index = index, .slot = 1, .reserved = 0};
    return id;
}

static void setup(void) {
    port_lock(NULL);
    lwip_init();
    ip4_addr_t a, m, g;
    IP4_ADDR(&a, 10, 0, 0, 2);
    IP4_ADDR(&m, 255, 255, 255, 0);
    IP4_ADDR(&g, 10, 0, 0, 1);
    netif_add(&nif, &a, &m, &g, NULL, nif_init, ip4_input);
    netif_set_default(&nif);
    netif_set_up(&nif);
    netif_set_link_up(&nif);
    port_unlock(NULL);
    set_server(SERVER_IP);
    zn_resolver_port_t port = {
        .lock = port_lock, .unlock = port_unlock, .signal = port_signal, .ctx = NULL};
    zn_resolver_init(&R, &port, 1);
}

// ---- checks ----

static const char *current;
static bool failed;

#define CHECK(cond, ...) do { \
    if (!failed && !(cond)) { \
        failed = true; \
        printf("FAIL %s: line %d: %s: ", current, __LINE__, #cond); \
        printf(__VA_ARGS__); \
        printf("\n"); \
    } \
} while (0)

static zn_status_t start(uint32_t epoch, uint16_t index, uint32_t op, const char *name,
                         zn_resolver_answer_t *a) {
    zn_identity_t id = ident(epoch, index);
    return zn_resolver_start(&R, &id, op, name, strlen(name), a);
}

static zn_status_t take(uint32_t epoch, uint16_t index, uint32_t op, zn_resolver_answer_t *a) {
    zn_identity_t id = ident(epoch, index);
    return zn_resolver_take(&R, &id, op, a);
}

static zn_status_t cancel(uint32_t epoch, uint16_t index, uint32_t op) {
    zn_identity_t id = ident(epoch, index);
    return zn_resolver_cancel(&R, &id, op);
}

static uint32_t addr_of(const zn_resolver_answer_t *a) {
    return be32(a->address);
}

static zn_resolver_stats_t stats(void) {
    zn_resolver_stats_t s;
    zn_resolver_stats(&R, &s);
    return s;
}

static bool query_is(int k, const char *name, uint32_t dst) {
    query_t q;
    return parse_query(k, &q) && strcmp(q.name, name) == 0 && q.dst == dst && q.dport == 53;
}

// ---- cases ----

static void case_numeric(void) {
    zn_resolver_answer_t a;
    CHECK(start(1, 1, 1, "10.0.0.9", &a) == ZN_STATUS_OK, "numeric");
    CHECK(addr_of(&a) == ip(10, 0, 0, 9), "address %08x", addr_of(&a));
    // lwIP's ip4addr_aton forms, accepted by V1 through dns_gethostbyname.
    CHECK(start(1, 1, 2, "10.1", &a) == ZN_STATUS_OK && addr_of(&a) == ip(10, 0, 0, 1),
          "short form");
    CHECK(start(1, 1, 3, "0x7f.1", &a) == ZN_STATUS_OK && addr_of(&a) == ip(127, 0, 0, 1),
          "hex form");
    CHECK(out_count == 0, "no query sent, %d", out_count);
    CHECK(zn_resolver_in_use(&R) == 0, "no entry");
    CHECK(stats().numeric == 3 && stats().started == 3, "numeric %u", stats().numeric);
    // Numeric names are immediate even with all entries busy.
    for (uint16_t i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        char name[16];
        snprintf(name, sizeof(name), "n%u.test", i);
        CHECK(start(1, i, 9, name, &a) == ZN_STATUS_WOULD_BLOCK, "pending %u", i);
    }
    CHECK(start(1, 9, 1, "192.168.4.1", &a) == ZN_STATUS_OK, "numeric while full");
    CHECK(signals == 0, "no signal");
}

static void case_delayed(void) {
    zn_resolver_answer_t a;
    CHECK(start(1, 2, 5, "a.test", &a) == ZN_STATUS_WOULD_BLOCK, "pending");
    CHECK(out_count == 1 && query_is(0, "a.test", SERVER_IP), "one query to the server");
    CHECK(take(1, 2, 5, &a) == ZN_STATUS_WOULD_BLOCK, "still pending");
    advance(300);
    CHECK(signals == 0, "no signal before the answer");
    answer(0, ip(93, 184, 216, 34));
    CHECK(signals == 1, "one signal, %d", signals);
    zn_identity_t id = ident(1, 2);
    CHECK(memcmp(&signal_identity, &id, sizeof(id)) == 0 && signal_operation == 5,
          "signal names the owner");
    CHECK(take(1, 2, 5, &a) == ZN_STATUS_OK && addr_of(&a) == ip(93, 184, 216, 34), "answer");
    CHECK(take(1, 2, 5, &a) == ZN_STATUS_STALE, "taken once");
    CHECK(zn_resolver_in_use(&R) == 0, "entry free");
    CHECK(stats().resolved == 1 && stats().started == 1, "stats");
    // Cached: the same name completes at once, case-insensitive, with a dot.
    CHECK(start(1, 3, 6, "a.test", &a) == ZN_STATUS_OK && addr_of(&a) == ip(93, 184, 216, 34),
          "cached");
    CHECK(start(1, 3, 7, "A.Test.", &a) == ZN_STATUS_OK, "cached, other case, trailing dot");
    CHECK(out_count == 1, "no second query, %d", out_count);
    CHECK(stats().cached == 2 && zn_resolver_in_use(&R) == 0, "cached stats");
    CHECK(signals == 1, "no signal for a cached answer");
}

static void case_failure(void) {
    zn_resolver_answer_t a;
    CHECK(start(1, 1, 1, "nx.test", &a) == ZN_STATUS_WOULD_BLOCK, "pending");
    answer(0, 0); // NXDOMAIN
    CHECK(signals == 1, "signal");
    CHECK(take(1, 1, 1, &a) == ZN_STATUS_IO, "no address is IO");
    CHECK(take(1, 1, 1, &a) == ZN_STATUS_STALE, "once");
    // Timeout: no answer at all.
    CHECK(start(1, 1, 2, "slow.test", &a) == ZN_STATUS_WOULD_BLOCK, "pending");
    uint32_t waited = 0;
    while (signals == 1 && waited < 60000) {
        advance(100);
        waited += 100;
    }
    CHECK(signals == 2, "timeout signalled");
    CHECK(take(1, 1, 2, &a) == ZN_STATUS_IO, "timeout is IO");
    int queries = 0;
    for (int k = 1; k < out_count; k++) {
        queries += query_is(k, "slow.test", SERVER_IP);
    }
    CHECK(queries == 4, "DNS_MAX_RETRIES queries, %d", queries);
    CHECK(stats().failed == 2 && zn_resolver_in_use(&R) == 0, "stats");
    // No server: lwIP refuses at once.
    set_server(0);
    CHECK(start(1, 1, 3, "x.test", &a) == ZN_STATUS_IO, "no server");
    CHECK(zn_resolver_in_use(&R) == 0, "entry freed");
}

static void case_cancel_late(void) {
    zn_resolver_answer_t a;
    CHECK(start(1, 1, 1, "b.test", &a) == ZN_STATUS_WOULD_BLOCK, "pending");
    CHECK(cancel(1, 1, 1) == ZN_STATUS_OK, "cancel");
    CHECK(cancel(1, 1, 1) == ZN_STATUS_STALE, "cancel once");
    CHECK(zn_resolver_in_use(&R) == 0, "entry free at once");
    answer(0, ip(1, 2, 3, 4));
    CHECK(signals == 0, "no signal for a cancelled lookup");
    CHECK(stats().late == 1 && stats().cancelled == 1, "late %u", stats().late);
    CHECK(take(1, 1, 1, &a) == ZN_STATUS_STALE, "nothing to take");
    // Cancel of a finished result frees it too.
    CHECK(start(1, 1, 2, "c.test", &a) == ZN_STATUS_WOULD_BLOCK, "pending");
    answer(1, ip(5, 6, 7, 8));
    CHECK(cancel(1, 1, 2) == ZN_STATUS_OK && take(1, 1, 2, &a) == ZN_STATUS_STALE, "finished");
    CHECK(stats().cancelled == 1, "only pending lookups count as cancelled");
}

static void case_reused(void) {
    zn_resolver_answer_t a;
    CHECK(start(1, 1, 1, "c.test", &a) == ZN_STATUS_WOULD_BLOCK, "first");
    CHECK(cancel(1, 1, 1) == ZN_STATUS_OK, "cancel");
    CHECK(start(1, 2, 1, "d.test", &a) == ZN_STATUS_WOULD_BLOCK, "reuses entry 0");
    answer(0, ip(1, 1, 1, 1)); // the cancelled c.test
    CHECK(signals == 0 && stats().late == 1, "old token is late");
    CHECK(take(1, 2, 1, &a) == ZN_STATUS_WOULD_BLOCK, "d still pending");
    answer(1, ip(2, 2, 2, 2));
    CHECK(signals == 1 && take(1, 2, 1, &a) == ZN_STATUS_OK && addr_of(&a) == ip(2, 2, 2, 2),
          "d answered");
    // A wrong identity field or operation names nothing.
    CHECK(start(1, 4, 9, "e.test", &a) == ZN_STATUS_WOULD_BLOCK, "pending");
    zn_identity_t id = ident(1, 4);
    id.generation++;
    CHECK(zn_resolver_take(&R, &id, 9, &a) == ZN_STATUS_STALE, "generation");
    id = ident(1, 4);
    id.vm_epoch++;
    CHECK(zn_resolver_cancel(&R, &id, 9) == ZN_STATUS_STALE, "vm epoch");
    CHECK(take(1, 4, 8, &a) == ZN_STATUS_STALE, "operation");
    CHECK(take(1, 4, 9, &a) == ZN_STATUS_WOULD_BLOCK, "the right one");
}

static void case_full(void) {
    zn_resolver_answer_t a;
    char name[32];
    for (uint16_t i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        snprintf(name, sizeof(name), "f%u.test", i);
        CHECK(start(1, i, 1, name, &a) == ZN_STATUS_WOULD_BLOCK, "pending %u", i);
    }
    CHECK(start(1, 8, 1, "g.test", &a) == ZN_STATUS_NO_SPACE, "fifth refused");
    CHECK(stats().busy == 1 && stats().in_use_peak == ZN_RESOLVER_SLOTS, "busy");
    for (uint16_t i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        CHECK(cancel(1, i, 1) == ZN_STATUS_OK, "cancel %u", i);
    }
    // lwIP still asks for all four names, so its table has no room.
    CHECK(start(1, 8, 2, "g.test", &a) == ZN_STATUS_NO_SPACE, "lwIP table full");
    CHECK(zn_resolver_in_use(&R) == 0, "refused start frees the entry");
    // Joining the query for the same name needs a free lwIP request, and the
    // four cancelled lookups still hold all four.
    CHECK(start(1, 8, 3, "f1.test", &a) == ZN_STATUS_NO_SPACE, "no request to join f1");
    answer(1, ip(9, 9, 9, 1));
    CHECK(signals == 0 && stats().late == 1, "f1 answer is late");
    CHECK(start(1, 8, 3, "f1.test", &a) == ZN_STATUS_OK && addr_of(&a) == ip(9, 9, 9, 1),
          "f1 cached");
    uint32_t waited = 0;
    while (stats().late < 4 && waited < 60000) {
        advance(100);
        waited += 100;
    }
    CHECK(stats().late == 4, "the other three time out late, late %u", stats().late);
    CHECK(start(1, 8, 4, "g.test", &a) == ZN_STATUS_WOULD_BLOCK, "room again");
}

static void case_invalid(void) {
    zn_resolver_answer_t a;
    zn_identity_t id = ident(1, 1);
    char name[300];
    memset(name, 'a', sizeof(name));
    CHECK(zn_resolver_start(&R, &id, 1, name, 0, &a) == ZN_STATUS_INVALID, "empty");
    CHECK(zn_resolver_start(&R, &id, 1, name, 254, &a) == ZN_STATUS_INVALID, "254 bytes");
    CHECK(zn_resolver_start(&R, &id, 1, "a\0b", 3, &a) == ZN_STATUS_INVALID, "NUL");
    CHECK(zn_resolver_start(&R, &id, 0, "a.test", 6, &a) == ZN_STATUS_INVALID, "operation 0");
    CHECK(zn_resolver_start(&R, &id, 1, NULL, 1, &a) == ZN_STATUS_INVALID, "no name");
    // 253 bytes in labels of 63: the longest name, accepted.
    for (int i = 63; i < 253; i += 64) {
        name[i] = '.';
    }
    CHECK(zn_resolver_start(&R, &id, 1, name, 253, &a) == ZN_STATUS_WOULD_BLOCK, "253 bytes");
    // Only the bytes given count, not what follows them.
    CHECK(zn_resolver_start(&R, &id, 2, "h.test-garbage", 6, &a) == ZN_STATUS_WOULD_BLOCK,
          "length bounds the name");
    CHECK(query_is(1, "h.test", SERVER_IP), "queried h.test");
    // A wrong epoch: before and after the current one.
    CHECK(start(0, 1, 3, "a.test", &a) == ZN_STATUS_STALE, "old epoch");
    CHECK(start(2, 1, 3, "a.test", &a) == ZN_STATUS_STALE, "future epoch");
    CHECK(start(2, 1, 3, "10.0.0.1", &a) == ZN_STATUS_STALE, "numeric needs the epoch too");
    CHECK(stats().started == 2 && zn_resolver_in_use(&R) == 2, "no entry for refusals");
}

// The old network answered e.test and lwIP cached it. After the epoch
// change, the same server address on the new network must be asked again.
static void case_epoch_cache(void) {
    zn_resolver_answer_t a;
    CHECK(start(1, 1, 1, "e.test", &a) == ZN_STATUS_WOULD_BLOCK, "pending");
    answer(0, ip(1, 1, 1, 1));
    CHECK(take(1, 1, 1, &a) == ZN_STATUS_OK && addr_of(&a) == ip(1, 1, 1, 1), "old answer");
    zn_resolver_epoch(&R, 2);
    zn_status_t rc = start(2, 1, 2, "e.test", &a);
#ifdef CONTROL
    CHECK(rc == ZN_STATUS_OK && addr_of(&a) == ip(1, 1, 1, 1),
          "unpatched lwIP answers from the old network's cache, rc %d", (int)rc);
    CHECK(out_count == 1, "and sends no query");
#else
    CHECK(rc == ZN_STATUS_WOULD_BLOCK, "asks again, rc %d", (int)rc);
    CHECK(out_count == 2 && query_is(1, "e.test", SERVER_IP), "a new query");
    answer(1, ip(2, 2, 2, 2));
    CHECK(take(2, 1, 2, &a) == ZN_STATUS_OK && addr_of(&a) == ip(2, 2, 2, 2), "new answer");
    CHECK(stats().flushes == 1, "one flush");
#endif
}

// f.test is in flight on the old network when the epoch changes. A lookup
// of the same name on the new network must send its own query, and the old
// network's answer, from the same server address, must not complete it.
static void case_epoch_inflight(void) {
    zn_resolver_answer_t a;
    CHECK(start(1, 1, 1, "f.test", &a) == ZN_STATUS_WOULD_BLOCK, "pending");
    zn_resolver_epoch(&R, 2);
    CHECK(signals == 1, "old owner signalled once, %d", signals);
    CHECK(take(1, 1, 1, &a) == ZN_STATUS_CANCELLED, "old owner gets CANCELLED");
    CHECK(take(1, 1, 1, &a) == ZN_STATUS_STALE, "once");
    CHECK(start(2, 1, 2, "f.test", &a) == ZN_STATUS_WOULD_BLOCK, "new lookup pending");
#ifdef CONTROL
    CHECK(out_count == 1, "unpatched lwIP joins the old query, %d queries", out_count);
    answer(0, ip(1, 1, 1, 1));
    CHECK(take(2, 1, 2, &a) == ZN_STATUS_OK && addr_of(&a) == ip(1, 1, 1, 1),
          "and the old network's answer completes the new lookup");
#else
    CHECK(out_count == 2 && query_is(1, "f.test", SERVER_IP), "a new query, %d", out_count);
    answer(0, ip(1, 1, 1, 1)); // the old network's answer arrives late
    CHECK(signals == 1, "old answer dropped");
    CHECK(take(2, 1, 2, &a) == ZN_STATUS_WOULD_BLOCK, "still pending");
    // An answer with the new query's source port but a wrong ID is dropped.
    answer_from(1, SERVER_IP, ip(3, 3, 3, 3), 1);
    CHECK(take(2, 1, 2, &a) == ZN_STATUS_WOULD_BLOCK, "wrong ID dropped");
    answer(1, ip(2, 2, 2, 2));
    CHECK(signals == 2 && take(2, 1, 2, &a) == ZN_STATUS_OK && addr_of(&a) == ip(2, 2, 2, 2),
          "the new network's answer");
#endif
}

// An answer that arrived but was not taken belongs to the old network.
static void case_epoch_unread(void) {
    zn_resolver_answer_t a;
    CHECK(start(1, 1, 1, "g.test", &a) == ZN_STATUS_WOULD_BLOCK, "pending");
    answer(0, ip(1, 1, 1, 1));
    CHECK(signals == 1, "signalled");
    zn_resolver_epoch(&R, 2);
    CHECK(signals == 1, "no second signal for a finished lookup");
    CHECK(take(1, 1, 1, &a) == ZN_STATUS_CANCELLED, "old address withheld");
    CHECK(zn_resolver_in_use(&R) == 0, "freed by the take");
    zn_resolver_epoch(&R, 2);
    CHECK(stats().flushes == 1, "the same epoch again flushes nothing");
}

// The flush ends in-flight lwIP requests at once: their callbacks count as
// late, their source port PCBs go away and all four lwIP entries are free.
static void case_epoch_release(void) {
    zn_resolver_answer_t a;
    int base = udp_pcb_count();
    CHECK(start(1, 1, 1, "h1.test", &a) == ZN_STATUS_WOULD_BLOCK, "h1");
    CHECK(start(1, 2, 1, "h2.test", &a) == ZN_STATUS_WOULD_BLOCK, "h2");
    CHECK(udp_pcb_count() > base, "lwIP opened source port PCBs");
    zn_resolver_epoch(&R, 2);
#ifndef CONTROL
    CHECK(stats().late == 2, "two late callbacks from the flush, %u", stats().late);
    CHECK(udp_pcb_count() == base, "PCBs released, %d of %d", udp_pcb_count(), base);
#endif
    CHECK(take(1, 1, 1, &a) == ZN_STATUS_CANCELLED && take(1, 2, 1, &a) == ZN_STATUS_CANCELLED,
          "both cancelled");
    char name[32];
    for (uint16_t i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        snprintf(name, sizeof(name), "k%u.test", i);
        CHECK(start(2, i, 3, name, &a) == ZN_STATUS_WOULD_BLOCK, "new lookup %u", i);
    }
    answer(0, ip(1, 1, 1, 1));
    answer(1, ip(1, 1, 1, 2));
    CHECK(signals == 2, "only the epoch signals, %d", signals);
}

// A new VM forgets everything without signals; the lwIP cache stays.
static void case_reset(void) {
    zn_resolver_answer_t a;
    CHECK(start(1, 1, 1, "r1.test", &a) == ZN_STATUS_WOULD_BLOCK, "r1");
    CHECK(start(1, 2, 1, "r2.test", &a) == ZN_STATUS_WOULD_BLOCK, "r2");
    zn_resolver_reset(&R);
    CHECK(zn_resolver_in_use(&R) == 0 && stats().cancelled == 2, "freed");
    answer(0, ip(1, 1, 1, 1));
    answer(1, ip(1, 1, 1, 2));
    CHECK(signals == 0 && stats().late == 2, "late answers after reset");
    CHECK(cancel(1, 1, 1) == ZN_STATUS_STALE, "old identity gone");
    zn_identity_t id = ident(1, 1);
    id.vm_epoch = 8;
    CHECK(zn_resolver_start(&R, &id, 1, "r1.test", 7, &a) == ZN_STATUS_OK &&
          addr_of(&a) == ip(1, 1, 1, 1), "new VM reads the same network's cache");
    CHECK(stats().flushes == 0, "reset does not flush");
}

static void case_init(void) {
    zn_resolver_t r;
    zn_resolver_port_t none = {0};
    CHECK(zn_resolver_init(&r, NULL, 1) == ZN_STATUS_INVALID, "no port");
    CHECK(zn_resolver_init(&r, &none, 1) == ZN_STATUS_INVALID, "no lock");
    // Without a signal hook lookups still finish.
    zn_resolver_port_t quiet = {.lock = port_lock, .unlock = port_unlock};
    CHECK(zn_resolver_init(&R, &quiet, 1) == ZN_STATUS_OK, "quiet");
    zn_resolver_answer_t a;
    CHECK(start(1, 1, 1, "q.test", &a) == ZN_STATUS_WOULD_BLOCK, "pending");
    answer(0, ip(4, 4, 4, 4));
    zn_resolver_epoch(&R, 2);
    CHECK(signals == 0 && take(1, 1, 1, &a) == ZN_STATUS_CANCELLED, "no hook, no signal");
}

typedef struct {
    const char *name;
    void (*run)(void);
    bool control; // also runs, with its control checks, in the control build
} case_t;

static const case_t cases[] = {
    {"numeric", case_numeric, false},
    {"delayed and cached", case_delayed, false},
    {"failure and timeout", case_failure, false},
    {"cancelled then late", case_cancel_late, false},
    {"reused entry", case_reused, false},
    {"full", case_full, false},
    {"invalid names and stale epoch", case_invalid, false},
    {"epoch: old cache", case_epoch_cache, true},
    {"epoch: in-flight same name", case_epoch_inflight, true},
    {"epoch: unread answer", case_epoch_unread, false},
    {"epoch: release", case_epoch_release, false},
    {"reset", case_reset, false},
    {"init", case_init, false},
};

static int run_case(const case_t *c) {
    current = c->name;
    setup();
    c->run();
    CHECK(lock_violations == 0, "lock violations %d", lock_violations);
    CHECK(lock_depth == 0, "lock depth %d", lock_depth);
    fflush(stdout);
    return failed ? 1 : 0;
}

int main(void) {
    int status = 0;
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
#ifdef CONTROL
        if (!cases[i].control) {
            continue;
        }
#endif
        fflush(stdout);
        pid_t pid = fork();
        if (pid == 0) {
            _exit(run_case(&cases[i]));
        }
        int ws = 0;
        waitpid(pid, &ws, 0);
        if (WIFEXITED(ws) && WEXITSTATUS(ws) == 0) {
            printf("ok   %s\n", cases[i].name);
        } else {
            if (!WIFEXITED(ws)) {
                printf("FAIL %s: crashed\n", cases[i].name);
            }
            status = 1;
        }
    }
#ifdef CONTROL
    printf(status == 0 ? "resolver control: stale paths shown\n" : "resolver control: FAIL\n");
#else
    printf(status == 0 ? "resolver host tests: ok\n" : "resolver host tests: FAIL\n");
#endif
    return status;
}

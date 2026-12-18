// SPDX-License-Identifier: Apache-2.0
//
// N29 host harness: firmware/net/time_query.c with the real resolver.c
// (N23), udp.c (N27) and the rules of firmware/src/net/sntp.rs (N28,
// through sntp_rules.rs), over the pinned lwIP 2.2.1 core with the N23 DNS
// flush patch.
//
// Fakes: a clock only the test advances, a port lock with depth checks, a
// counting random source that can fail, an IP-layer netif that queues every
// packet lwIP sends, a DNS server and an NTP server the test drives by hand.
// No packet leaves the process.
//
// The cases port the V1 time fixture, QueryTests in
// experiment/network-service/test/test_network_time.py; each names the V1
// test it covers. "a download beside a flooded query" runs the fixture's
// two-transfer comparison against a simulated download on a second UDP
// endpoint. "differential" compares the binding with an independent model
// of V1 TimeQuery (zeniba_net.py _step_time and _finish_time) over random
// event sequences.
//
// Every case runs in its own forked process, so lwIP's tables and the rules
// start empty. A case prints "FAIL <case>: <detail>" on the first broken
// check; run.sh relies on that prefix to name the case that caught a mutant.

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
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
#include "time_query.h"
#include "udp.h"

// ---- the rules: sntp_rules.rs ----

uint32_t zt_sntp_wait_ms(void *, uint32_t);
int zt_sntp_query(void *, uint16_t, uint32_t, uint32_t *, uint32_t *);
uint32_t zt_sntp_poll(void *, uint32_t, int);
void zt_sntp_lookup_refused(void *, uint32_t, uint32_t);
void zt_sntp_lookup_failed(void *, uint32_t, uint32_t, uint32_t);
bool zt_sntp_resolved(void *, uint32_t, uint32_t, const uint8_t *, uint32_t, uint8_t *);
void zt_sntp_io_failed(void *, uint32_t, uint32_t, uint32_t);
void zt_sntp_datagram(void *, uint32_t, uint32_t, uint16_t, const uint8_t *, size_t, uint32_t);
void zt_sntp_cancel(void *, uint32_t);
void zt_sntp_link_ended(void *, uint8_t);
void zt_sntp_shutdown(void *);
bool zt_sntp_running(void *, uint32_t);
bool zt_sntp_result(void *, uint32_t, uint8_t *, uint32_t *);
bool zt_sntp_utc(void *, uint32_t, uint32_t, uint32_t *);
bool zt_sntp_rtt_ms(void *, uint32_t, int32_t *);
bool zt_sntp_ignored(void *, uint32_t, uint32_t *);

static const zn_time_rules_t RULES = {
    .ctx = NULL,
    .wait_ms = zt_sntp_wait_ms,
    .query = zt_sntp_query,
    .poll = zt_sntp_poll,
    .lookup_refused = zt_sntp_lookup_refused,
    .lookup_failed = zt_sntp_lookup_failed,
    .resolved = zt_sntp_resolved,
    .io_failed = zt_sntp_io_failed,
    .datagram = zt_sntp_datagram,
    .cancel = zt_sntp_cancel,
    .link_ended = zt_sntp_link_ended,
    .shutdown = zt_sntp_shutdown,
    .running = zt_sntp_running,
    .result = zt_sntp_result,
    .utc = zt_sntp_utc,
    .rtt_ms = zt_sntp_rtt_ms,
    .ignored = zt_sntp_ignored,
};

// ---- fake clock, random sources and lock ----

static uint32_t now_ms = 0xfffff000u; // crosses the u32 wrap
static unsigned rand_state = 12345u;
static int lock_depth;
static int lock_violations;
static unsigned cookies;    // random() calls; the cookie is 8 copies of the count
static bool random_fails;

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

static uint32_t port_now(void *ctx) {
    (void)ctx;
    if (lock_depth != 0) {
        lock_violations++; // the binding never reads the clock under the lock
    }
    return now_ms;
}

static bool port_random(void *ctx, uint8_t *out, size_t n) {
    (void)ctx;
    if (random_fails) {
        return false;
    }
    cookies++;
    memset(out, (int)(cookies & 0xffu), n);
    return true;
}

static void resolver_signal(void *ctx, const zn_identity_t *identity, uint32_t operation) {
    (void)ctx;
    (void)identity;
    (void)operation;
}

static int udp_signals;
static void udp_signal(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
    udp_signals++;
}

// ---- netif, DNS and NTP servers ----

#define OUT_MAX 4096
#define PKT_MAX 1600

typedef struct {
    uint8_t bytes[PKT_MAX];
    uint16_t length;
} packet_t;

static struct netif nif;
static packet_t out[OUT_MAX];
static int out_count;
static int out_total;

static err_t nif_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    out_total++;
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
#define DNS_IP ip(10, 0, 0, 1)
#define NTP_IP ip(10, 0, 0, 9)
#define PEER_IP ip(10, 0, 0, 7) // the download's sender

// A UDP packet lwIP sent.
typedef struct {
    uint32_t dst;
    uint16_t sport, dport;
    const uint8_t *payload;
    uint16_t length;
} sent_t;

static bool sent_at(int k, sent_t *s) {
    if (k < 0 || k >= out_count) {
        return false;
    }
    const uint8_t *b = out[k].bytes;
    unsigned ihl = (unsigned)(b[0] & 15u) * 4u;
    if (b[9] != 17 || out[k].length < ihl + 8) {
        return false;
    }
    s->dst = be32(b + 16);
    s->sport = be16(b + ihl);
    s->dport = be16(b + ihl + 2);
    s->payload = b + ihl + 8;
    s->length = (uint16_t)(out[k].length - ihl - 8);
    return true;
}

// Packets sent to a port, and the index of the last.
static int count_to(uint16_t dport, int *last) {
    int n = 0;
    for (int k = 0; k < out_count; k++) {
        sent_t s;
        if (sent_at(k, &s) && s.dport == dport) {
            n++;
            if (last != NULL) {
                *last = k;
            }
        }
    }
    return n;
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

// Delivers one UDP datagram to the stack.
static void inject(uint32_t src, uint16_t sport, uint16_t dport, const uint8_t *data,
                   unsigned n) {
    static uint8_t pkt[PKT_MAX];
    if (28u + n > sizeof(pkt)) {
        printf("harness: datagram too long\n");
        return;
    }
    memset(pkt, 0, 28);
    unsigned total = 28 + n;
    pkt[0] = 0x45;
    put16(pkt + 2, (uint16_t)total);
    pkt[8] = 64;
    pkt[9] = 17;
    put32(pkt + 12, src);
    put32(pkt + 16, LOCAL_IP);
    put16(pkt + 10, ip_checksum(pkt, 20));
    put16(pkt + 20, sport);
    put16(pkt + 22, dport);
    put16(pkt + 24, (uint16_t)(8 + n));
    if (n != 0) {
        memcpy(pkt + 28, data, n);
    }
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

// Answers the k-th sent packet, a DNS query, with one A record, or with
// NXDOMAIN when address is 0.
static bool dns_answer_at(int k, uint32_t address) {
    sent_t s;
    if (!sent_at(k, &s) || s.dport != 53 || s.length < 17) {
        printf("harness: packet %d is no DNS query\n", k);
        return false;
    }
    uint8_t d[600];
    const uint8_t *q = s.payload;
    unsigned qlen = s.length - 12u; // question only: lwIP sends no other section
    memset(d, 0, sizeof(d));
    memcpy(d, q, 2);
    put16(d + 2, address != 0 ? 0x8180 : 0x8183);
    put16(d + 4, 1);
    put16(d + 6, address != 0 ? 1 : 0);
    memcpy(d + 12, q + 12, qlen);
    unsigned n = 12 + qlen;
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
    inject(DNS_IP, 53, s.sport, d, n);
    return true;
}

// Answers the last DNS query.
static bool dns_answer(uint32_t address) {
    int last = -1;
    if (count_to(53, &last) == 0) {
        printf("harness: no DNS query\n");
        return false;
    }
    return dns_answer_at(last, address);
}

#define NTP_UNIX 2208988800u
#define UTC_2026 1797120000u // 2026-12-13T00:00:00Z
#define MIN_UTC 1735689600u

typedef struct {
    uint32_t utc;
    uint32_t fraction;
    int leap, version, mode, stratum;
    bool raw_seconds; // use seconds as the wire value
    uint32_t seconds;
} reply_t;

static reply_t good(void) {
    reply_t r = {.utc = UTC_2026, .fraction = 0x80000000u, .leap = 0, .version = 4,
                 .mode = 4, .stratum = 2};
    return r;
}

static void build_reply(uint8_t m[48], const uint8_t cookie[8], reply_t r) {
    memset(m, 0, 48);
    m[0] = (uint8_t)(r.leap << 6 | r.version << 3 | r.mode);
    m[1] = (uint8_t)r.stratum;
    memcpy(m + 24, cookie, 8);
    put32(m + 40, r.raw_seconds ? r.seconds : r.utc + NTP_UNIX);
    put32(m + 44, r.fraction);
}

// The last request sent to port 123.
static bool last_request(sent_t *s) {
    int last = -1;
    return count_to(123, &last) > 0 && sent_at(last, s);
}

// Sends a reply to the last request from the NTP server, length n (48 for a
// valid reply), with the request's cookie unless cookie is given.
static void ntp_reply(reply_t r, const uint8_t *cookie, unsigned n, uint32_t src, uint16_t sport) {
    sent_t s;
    if (!last_request(&s)) {
        printf("harness: no request to answer\n");
        return;
    }
    uint8_t m[64];
    memset(m, 0, sizeof(m));
    build_reply(m, cookie != NULL ? cookie : s.payload + 40, r);
    inject(src, sport, s.sport, m, n);
}

static void answer(reply_t r) {
    ntp_reply(r, NULL, 48, NTP_IP, 123);
}

static void advance(uint32_t ms) {
    now_ms += ms;
    port_lock(NULL);
    sys_check_timeouts();
    port_unlock(NULL);
}

static void set_server(uint32_t address) {
    ip_addr_t a;
    ip_addr_set_ip4_u32_val(a, lwip_htonl(address));
    port_lock(NULL);
    dns_setserver(0, &a);
    port_unlock(NULL);
}

// UDP PCBs other than lwIP's own DNS request PCBs, which stay until their
// query is answered or times out, whatever the resolver does.
static bool dns_source_port(uint16_t port) {
    for (int k = 0; k < out_count; k++) {
        sent_t s;
        if (sent_at(k, &s) && s.dport == 53 && s.sport == port) {
            return true;
        }
    }
    return false;
}

static int udp_pcb_count(void) {
    int n = 0;
    port_lock(NULL);
    for (struct udp_pcb *p = udp_pcbs; p != NULL; p = p->next) {
        n += !dns_source_port(p->local_port);
    }
    port_unlock(NULL);
    return n;
}

// ---- under test ----

#define LINK_OFF 0
#define LINK_JOINING 1
#define LINK_UP 2
#define LINK_LOST 3
#define LINK_FAILED 4

static zn_resolver_t R;
static zn_udp_t U;
static zn_time_t T;
static uint32_t epoch = 1;
static int base_pcbs;

static zn_identity_t ident(uint16_t index) {
    zn_identity_t id = {
        .vm_epoch = 7, .generation = 1, .interface_epoch = epoch, .sequence = 1,
        .index = index, .slot = 0, .reserved = 0};
    return id;
}

static zn_time_port_t time_port(void) {
    zn_time_port_t p = {.lock = port_lock, .unlock = port_unlock, .now = port_now,
                        .random = port_random, .ctx = NULL};
    return p;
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
    zn_udp_init(&U, udp_signal, NULL);
    port_unlock(NULL);
    set_server(DNS_IP);
    zn_resolver_port_t rp = {
        .lock = port_lock, .unlock = port_unlock, .signal = resolver_signal, .ctx = NULL};
    zn_resolver_init(&R, &rp, epoch);
    zn_time_port_t tp = time_port();
    zn_time_init(&T, &RULES, &tp, &R, &U);
    base_pcbs = udp_pcb_count();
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

static uint32_t ask_host(const char *host) {
    zn_identity_t id = ident(0);
    uint32_t q = 0, wait = 0;
    zn_status_t rc = zn_time_query(&T, &id, host, strlen(host), 123, &q, &wait);
    CHECK(rc == ZN_STATUS_OK, "query %s: %d", host, (int)rc);
    return q;
}

static void step(void) {
    zn_time_step(&T, LINK_UP, true);
}

// V1 ask(): query_time() and one poll. The DNS server answers the
// first poll's lookup at once, so the request goes out in the second step,
// unless dns is false.
// Each query asks for a new name: lwIP would answer a repeated name from
// its cache, or join a lookup of it still in flight.
static unsigned names;
static uint32_t ask_with(bool dns) {
    char host[32];
    snprintf(host, sizeof(host), "ntp%u.test", names++);
    uint32_t q = ask_host(host);
    step();
    if (dns) {
        dns_answer(NTP_IP);
        step();
    }
    return q;
}

static uint32_t ask(void) {
    return ask_with(true);
}

static bool result_is(uint32_t q, uint8_t code, uint32_t detail) {
    uint8_t c = 0xff;
    uint32_t d = 0;
    return zn_time_result(&T, q, &c, &d) && c == code && d == detail;
}

static void show(uint32_t q) {
    uint8_t c = 0xff;
    uint32_t d = 0;
    if (zn_time_result(&T, q, &c, &d)) {
        printf("(result %u, %u) ", c, d);
    } else {
        printf("(running) ");
    }
}

#define CHECK_RESULT(q, code, detail) do { \
    if (!failed && !result_is(q, code, detail)) { \
        failed = true; \
        printf("FAIL %s: line %d: want (%u, %u), got ", current, __LINE__, \
               (unsigned)(code), (unsigned)(detail)); \
        show(q); \
        printf("\n"); \
    } \
} while (0)

static bool is_running(uint32_t q) {
    uint8_t c;
    uint32_t d;
    return !zn_time_result(&T, q, &c, &d);
}

// V1 released(): no lookup, no endpoint, no extra PCB.
static void released(int line) {
    unsigned used = 0;
    for (unsigned i = 0; i < ZN_UDP_ENDPOINTS; i++) {
        used += U.entries[i].state != ZN_UDP_FREE;
    }
    if (!failed && (zn_time_holds(&T) || zn_resolver_in_use(&R) != 0 || used != 0 ||
                    udp_pcb_count() != base_pcbs)) {
        failed = true;
        printf("FAIL %s: line %d: not released: holds %d, lookups %u, endpoints %u, pcbs %d/%d\n",
               current, line, zn_time_holds(&T), zn_resolver_in_use(&R), used,
               udp_pcb_count(), base_pcbs);
    }
}
#define RELEASED() released(__LINE__)

static uint32_t utc_of(uint32_t q) {
    uint32_t s = 0;
    return zn_time_utc(&T, q, &s) ? s : 0;
}

// ---- cases ----

// test_good_query
static void case_good(void) {
    uint32_t q = ask_with(false);
    CHECK(is_running(q) && utc_of(q) == 0, "runs, no time");
    CHECK(count_to(53, NULL) == 1 && count_to(123, NULL) == 0, "one lookup, no request yet");
    dns_answer(NTP_IP);
    step();
    sent_t s;
    CHECK(count_to(123, NULL) == 1 && last_request(&s), "one request");
    uint8_t want[48] = {0x23};
    memset(want + 40, 1, 8);
    CHECK(s.dst == NTP_IP && s.length == 48 && memcmp(s.payload, want, 48) == 0,
          "request bytes and peer");
    advance(40);
    answer(good());
    step();
    CHECK_RESULT(q, ZN_TIME_OK, 0);
    int32_t rtt = -1;
    uint32_t ignored = 9;
    CHECK(utc_of(q) == UTC_2026, "utc %u", utc_of(q));
    CHECK(zn_time_rtt_ms(&T, q, &rtt) && rtt == 40, "rtt %d", rtt);
    CHECK(zn_time_ignored(&T, q, &ignored) && ignored == 0, "ignored %u", ignored);
    RELEASED();
    for (int i = 0; i < 100; i++) {
        advance(10);
        step();
    }
    CHECK(count_to(123, NULL) == 1 && count_to(53, NULL) == 1, "nothing more sent");
    CHECK(T.stats.ended[ZN_TIME_OK] == 1 && T.stats.queries == 1, "stats");
}

// test_utc_advances_and_expires
static void case_utc_age(void) {
    uint32_t q = ask();
    answer(good()); // .5 s
    step();
    advance(499);
    CHECK(utc_of(q) == UTC_2026, "at 499 ms");
    advance(1);
    CHECK(utc_of(q) == UTC_2026 + 1, "at 500 ms");
    advance(60000 - 500);
    CHECK(utc_of(q) == UTC_2026 + 60, "at 60 s: %u", utc_of(q));
    advance(1);
    CHECK(utc_of(q) == 0, "expired");
    step();
    now_ms -= 1000; // ticks that wrapped back near the reading
    CHECK(utc_of(q) == 0, "stays expired");
    CHECK_RESULT(q, ZN_TIME_OK, 0);
}

// test_utc_after_new_query_or_shutdown
static void case_utc_after(void) {
    uint32_t q = ask();
    answer(good());
    step();
    advance(15000);
    CHECK(utc_of(q) == UTC_2026 + 15, "15 s later");
    uint32_t q2 = ask();
    CHECK(utc_of(q) == 0, "old answer gone with the new query");
    answer(good());
    step();
    CHECK(utc_of(q2) == UTC_2026, "new answer");
    zn_time_shutdown(&T);
    CHECK(utc_of(q2) == 0, "shutdown drops it");
}

// test_bad_replies_end_the_query
static void case_bad_replies(void) {
    struct {
        reply_t r;
        uint32_t reason;
    } rows[7];
    for (int i = 0; i < 7; i++) {
        rows[i].r = good();
    }
    rows[0].r.mode = 3, rows[0].reason = 2;
    rows[1].r.version = 3, rows[1].reason = 3;
    rows[2].r.stratum = 0, rows[2].reason = 4;
    rows[3].r.leap = 3, rows[3].reason = 5;
    rows[4].r.stratum = 16, rows[4].reason = 6;
    rows[5].r.raw_seconds = true, rows[5].r.seconds = 0, rows[5].r.fraction = 0, rows[5].reason = 7;
    rows[6].r.utc = MIN_UTC - 1, rows[6].reason = 8;
    for (int i = 0; i < 7 && !failed; i++) {
        uint32_t q = ask();
        answer(rows[i].r);
        answer(good()); // a good one behind it is not read
        step();
        CHECK_RESULT(q, ZN_TIME_ERR_PROTOCOL, rows[i].reason);
        CHECK(utc_of(q) == 0, "no time");
        RELEASED();
        advance(15000);
        step();
    }
}

// test_foreign_datagrams_are_ignored. A sender other than the server never
// reaches the rules: lwIP drops it on the connected PCB.
static void case_foreign(void) {
    uint32_t q = ask();
    sent_t s;
    last_request(&s);
    uint8_t other[8];
    memset(other, 2, 8);
    ntp_reply(good(), NULL, 48, NTP_IP, 124);  // another port
    ntp_reply(good(), NULL, 48, PEER_IP, 123); // another host
    step();
    ntp_reply(good(), NULL, 47, NTP_IP, 123);
    ntp_reply(good(), NULL, 49, NTP_IP, 123);
    step();
    ntp_reply(good(), other, 48, NTP_IP, 123);
    step();
    uint32_t ignored = 0;
    CHECK(is_running(q), "still runs");
    CHECK(zn_time_ignored(&T, q, &ignored) && ignored == 3, "ignored %u", ignored);
    answer(good());
    step();
    CHECK_RESULT(q, ZN_TIME_OK, 0);
    RELEASED();
}

// test_flood_is_bounded_per_poll_and_by_the_deadline
static void case_flood(void) {
    uint32_t q = ask();
    uint32_t elapsed = 0;
    for (int i = 0; i < 499 && !failed; i++) {
        for (int k = 0; k < 50; k++) {
            ntp_reply(good(), NULL, 0, NTP_IP, 123); // empty datagrams
        }
        uint32_t before = T.stats.reads;
        advance(10);
        elapsed += 10;
        step();
        uint32_t reads = T.stats.reads - before;
        CHECK(reads >= 1 && reads <= ZN_TIME_READS, "reads %u", reads);
        if (elapsed + 10 >= 5000) {
            break;
        }
    }
    CHECK(is_running(q), "runs until the deadline");
    advance(5000 - elapsed);
    step();
    CHECK_RESULT(q, ZN_TIME_ERR_TIMEOUT, 5);
    RELEASED();
}

// test_deadline_covers_the_lookup
static void case_deadline(void) {
    uint32_t q = ask_with(false);
    advance(4999);
    step();
    CHECK(is_running(q), "runs at 4999");
    advance(1);
    step();
    CHECK_RESULT(q, ZN_TIME_ERR_TIMEOUT, 2);
    CHECK(count_to(123, NULL) == 0, "no request");
    RELEASED();
    // One deadline for both steps.
    advance(15000);
    step();
    q = ask_with(false);
    advance(4000);
    dns_answer(NTP_IP);
    step();
    CHECK(count_to(123, NULL) == 1, "request after the late lookup");
    answer(good());
    advance(1000);
    step();
    CHECK_RESULT(q, ZN_TIME_ERR_TIMEOUT, 5);
    RELEASED();
}

// test_lookup_failure: NXDOMAIN gives the resolver's IO.
static void case_lookup_failure(void) {
    uint32_t q = ask_with(false);
    dns_answer(0);
    step();
    CHECK_RESULT(q, ZN_TIME_ERR_DNS, 7);
    RELEASED();
    CHECK(zn_time_wait_ms(&T) == 15000, "the lookup ran, so the interval counts");
}

// test_port_exceptions_release_everything: the failures this stack can
// have. A lookup that cannot start costs no interval.
static void case_failures(void) {
    // Every resolver entry taken: the lookup is refused.
    zn_resolver_answer_t a;
    for (uint16_t i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        zn_identity_t id = ident((uint16_t)(10 + i));
        char name[16];
        snprintf(name, sizeof(name), "f%u.test", i);
        zn_resolver_start(&R, &id, 1, name, strlen(name), &a);
    }
    uint32_t q = ask_with(false);
    CHECK_RESULT(q, ZN_TIME_ERR_DNS, 5);
    CHECK(zn_time_wait_ms(&T) == 0, "no interval");
    CHECK(!zn_time_holds(&T), "holds nothing");
    for (uint16_t i = 0; i < ZN_RESOLVER_SLOTS; i++) {
        zn_identity_t id = ident((uint16_t)(10 + i));
        zn_resolver_cancel(&R, &id, 1);
    }
    // A numeric host needs no lookup. The random source fails.
    random_fails = true;
    q = ask_host("10.0.0.9");
    step();
    CHECK_RESULT(q, ZN_TIME_ERR_IO, 5);
    RELEASED();
    random_fails = false;
    advance(15000);
    step();
    // Every UDP endpoint taken.
    port_lock(NULL);
    for (uint16_t i = 0; i < ZN_UDP_ENDPOINTS; i++) {
        zn_identity_t id = ident((uint16_t)(20 + i));
        zn_udp_open(&U, &id, epoch, 0, 0);
    }
    port_unlock(NULL);
    q = ask_host("10.0.0.9");
    step();
    CHECK_RESULT(q, ZN_TIME_ERR_IO, 5);
    CHECK(!zn_time_holds(&T), "holds nothing");
    port_lock(NULL);
    for (uint16_t i = 0; i < ZN_UDP_ENDPOINTS; i++) {
        zn_identity_t id = ident((uint16_t)(20 + i));
        zn_udp_close(&U, &id);
    }
    port_unlock(NULL);
    RELEASED();
    // The identity's interface epoch is not the resolver's: refused.
    advance(15000);
    step();
    zn_identity_t old = ident(0);
    old.interface_epoch = epoch + 5;
    uint32_t wait = 0;
    CHECK(zn_time_query(&T, &old, "ntp.test", 8, 123, &q, &wait) == ZN_STATUS_OK, "starts");
    step();
    CHECK_RESULT(q, ZN_TIME_ERR_DNS, 3);
    RELEASED();
}

// The phases a query can be ended in (V1 phases()): before its first step,
// while the lookup runs, and while it waits for the reply.
static uint32_t phase(int k) {
    if (k == 0) {
        char host[32];
        snprintf(host, sizeof(host), "ntp%u.test", names++);
        return ask_host(host);
    }
    return ask_with(k == 2);
}

// test_cancel
static void case_cancel(void) {
    for (int k = 0; k < 3 && !failed; k++) {
        uint32_t q = phase(k);
        zn_time_cancel(&T, q);
        CHECK_RESULT(q, ZN_TIME_ERR_CANCELLED, 0);
        RELEASED();
        zn_time_cancel(&T, q);
        for (int i = 0; i < 10; i++) {
            step();
        }
        CHECK(T.stats.ended[ZN_TIME_ERR_CANCELLED] == (uint32_t)k + 1, "counted once");
        RELEASED();
        advance(15000);
        step();
    }
}

// test_cancel_after_the_answer_keeps_it
static void case_cancel_after(void) {
    uint32_t q = ask();
    answer(good());
    step();
    zn_time_cancel(&T, q);
    CHECK_RESULT(q, ZN_TIME_OK, 0);
    CHECK(utc_of(q) == UTC_2026, "kept");
}

// test_link_loss
static void case_link_loss(void) {
    for (int k = 0; k < 3 && !failed; k++) {
        uint32_t q = phase(k);
        zn_time_step(&T, LINK_LOST, false);
        CHECK_RESULT(q, ZN_TIME_ERR_LINK, LINK_LOST);
        RELEASED();
        advance(15000);
        step();
    }
}

// test_leave_join_and_shutdown_end_it_at_once, and join/leave
// cancellation: the resources go back inside the call.
static void case_leave_join(void) {
    for (int end = 0; end < 3 && !failed; end++) {
        for (int k = 0; k < 3 && !failed; k++) {
            uint32_t q = phase(k);
            if (end == 0) {
                zn_time_leave(&T, LINK_UP);
            } else if (end == 1) {
                zn_time_join(&T, LINK_UP);
            } else {
                zn_time_shutdown(&T);
            }
            if (end == 2) {
                CHECK_RESULT(q, ZN_TIME_ERR_SHUTDOWN, 0);
            } else {
                CHECK_RESULT(q, ZN_TIME_ERR_LINK, LINK_UP);
            }
            RELEASED();
            int sent = count_to(53, NULL) + count_to(123, NULL);
            if (k == 1) {
                dns_answer(NTP_IP); // the old network answers late
            }
            if (k == 2) {
                answer(good());
            }
            zn_time_join(&T, LINK_UP);
            step();
            // lwIP may answer the late packets with ICMP; no UDP goes out.
            CHECK(count_to(53, NULL) + count_to(123, NULL) == sent, "nothing sent after the end");
            RELEASED();
            advance(15000);
            step();
        }
    }
}

// The resolver and the UDP table end the old network's work when the
// interface epoch advances, even before leave or join reach the binding.
static void case_epoch(void) {
    uint32_t q = ask_with(false);
    zn_resolver_epoch(&R, epoch + 1);
    step();
    CHECK_RESULT(q, ZN_TIME_ERR_LINK, LINK_UP);
    RELEASED();
    advance(15000);
    epoch++;
    step();
    q = ask();
    port_lock(NULL);
    uint32_t ended = zn_udp_interface(&U, epoch + 1);
    port_unlock(NULL);
    CHECK(ended == 1, "endpoint ended");
    answer(good());
    step();
    CHECK_RESULT(q, ZN_TIME_ERR_LINK, LINK_UP);
    RELEASED();
}

// test_link_not_up_sends_nothing
static void case_not_up(void) {
    int states[3] = {LINK_OFF, LINK_JOINING, LINK_FAILED};
    for (int i = 0; i < 3 && !failed; i++) {
        uint32_t q = ask_host("ntp.test");
        zn_time_step(&T, (uint8_t)states[i], false);
        CHECK_RESULT(q, ZN_TIME_ERR_LINK, (uint32_t)states[i]);
        CHECK(out_total == 0, "nothing sent");
        CHECK(zn_time_wait_ms(&T) == 0, "no interval");
    }
    // After a leave the driver can report the link up for a while.
    zn_time_leave(&T, LINK_UP);
    uint32_t q = ask_host("ntp.test");
    step();
    CHECK_RESULT(q, ZN_TIME_ERR_LINK, LINK_UP);
    CHECK(out_total == 0, "no lookup after leave");
}

// test_trial_join_around_a_query
static void case_trial_join(void) {
    uint32_t q = ask();
    zn_time_leave(&T, LINK_UP);
    zn_time_join(&T, LINK_UP);
    CHECK_RESULT(q, ZN_TIME_ERR_LINK, LINK_UP);
    RELEASED();
    zn_time_step(&T, LINK_JOINING, false);
    step();
    advance(zn_time_wait_ms(&T));
    q = ask();
    answer(good());
    step();
    CHECK_RESULT(q, ZN_TIME_OK, 0);
}

// test_one_at_a_time_and_interval: one query, and 15 s between lookups.
static void case_one_query(void) {
    zn_identity_t id = ident(0);
    uint32_t q = ask_host("a.test"), q2 = 0, wait = 0;
    for (int i = 0; i < 2; i++) {
        CHECK(zn_time_query(&T, &id, "ntp.test", 8, 123, &q2, &wait) == ZN_STATUS_BUSY, "busy");
        step();
    }
    CHECK(count_to(53, NULL) == 1, "one lookup");
    zn_time_cancel(&T, q);
    CHECK(zn_time_wait_ms(&T) == 15000, "interval %u", zn_time_wait_ms(&T));
    advance(14999);
    CHECK(zn_time_query(&T, &id, "ntp.test", 8, 123, &q2, &wait) == ZN_STATUS_WOULD_BLOCK &&
              wait == 1,
          "too soon, wait %u", wait);
    CHECK(T.stats.queries == 1, "queries %u", T.stats.queries);
    advance(1);
    q2 = ask_host("b.test");
    CHECK(q2 != q, "new id");
    step();
    CHECK(T.stats.lookups == 2, "second lookup");
    // A late call for the old query changes nothing.
    zn_time_cancel(&T, q);
    CHECK(is_running(q2), "new query unaffected");
}

// test_interval_survives_tick_wrap
static void case_wrap(void) {
    zn_time_cancel(&T, ask_with(false));
    advance(15000);
    step();
    now_ms -= 10000;
    CHECK(zn_time_wait_ms(&T) == 0, "wait %u", zn_time_wait_ms(&T));
}

// test_arguments
static void case_arguments(void) {
    zn_identity_t id = ident(0);
    const char *bad[] = {"a b", "a/b", "h\n", "caf\xe9", "a_b"};
    uint32_t q = 0, wait = 0;
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        CHECK(zn_time_query(&T, &id, bad[i], strlen(bad[i]), 123, &q, &wait) == ZN_STATUS_INVALID,
              "%s", bad[i]);
    }
    char long_host[300];
    memset(long_host, 'x', sizeof(long_host));
    CHECK(zn_time_query(&T, &id, long_host, 254, 123, &q, &wait) == ZN_STATUS_INVALID, "254");
    CHECK(zn_time_query(&T, &id, "", 0, 123, &q, &wait) == ZN_STATUS_INVALID, "empty");
    CHECK(zn_time_query(&T, &id, NULL, 3, 123, &q, &wait) == ZN_STATUS_INVALID, "null");
    CHECK(zn_time_query(&T, &id, "ntp.test", 8, 0, &q, &wait) == ZN_STATUS_INVALID, "port 0");
    CHECK(T.stats.queries == 0 && T.id == 0, "nothing started");
    CHECK(zn_time_query(&T, &id, long_host, 253, 123, &q, &wait) == ZN_STATUS_OK, "253");
    zn_time_cancel(&T, q);
    advance(15000);
    q = ask_host("NTP.Test");
    CHECK(strcmp(T.host, "ntp.test") == 0, "lowercased: %s", T.host);
    step();
    sent_t s;
    CHECK(count_to(53, NULL) == 1 && sent_at(0, &s) && memcmp(s.payload + 12, "\3ntp\4test", 9) == 0,
          "asks for the lowercase name");
}

// test_nothing_starts_by_itself
static void case_nothing_by_itself(void) {
    zn_time_join(&T, LINK_UP);
    for (int i = 0; i < 3000; i++) {
        advance(10);
        step();
    }
    CHECK(out_total == 0 && T.stats.queries == 0 && T.stats.lookups == 0, "nothing sent");
}

// The simulated download: a second endpoint, a sender that offers one
// 100-byte chunk whenever the ring has room, and a reader that takes one
// chunk per step. Returns the steps to finish 3,000 bytes.
static int download(bool with_query) {
    zn_identity_t did = ident(1);
    port_lock(NULL);
    zn_status_t rc = zn_udp_open(&U, &did, epoch, 4000, 0);
    port_unlock(NULL);
    CHECK(rc == ZN_STATUS_OK, "download endpoint");
    uint32_t q = with_query ? ask_host("ntp.test") : 0;
    unsigned sent = 0, got = 0;
    uint32_t sum_sent = 0, sum_got = 0;
    int steps = 0;
    bool resolved = false;
    while (got < 3000 && !failed) {
        steps++;
        CHECK(steps < 200, "too many steps");
        port_lock(NULL);
        uint32_t pending = zn_udp_pending(&U, &did);
        port_unlock(NULL);
        if (sent < 3000 && pending < ZN_UDP_QUEUED) {
            uint8_t chunk[100];
            for (int i = 0; i < 100; i++) {
                chunk[i] = (uint8_t)(sent + (unsigned)i);
                sum_sent = sum_sent * 31u + chunk[i];
            }
            inject(PEER_IP, 5000, 4000, chunk, 100);
            sent += 100;
        }
        zn_time_step(&T, LINK_UP, true);
        if (with_query && !resolved && count_to(53, NULL) == 1) {
            dns_answer(NTP_IP);
            resolved = true;
        }
        if (with_query && is_running(q) && count_to(123, NULL) == 1) {
            for (int i = 0; i < 4; i++) {
                ntp_reply(good(), NULL, 4, NTP_IP, 123); // junk that fills the ring
            }
        }
        uint8_t buf[200];
        zn_udp_meta_t meta;
        port_lock(NULL);
        rc = zn_udp_recv(&U, &did, buf, sizeof(buf), &meta);
        port_unlock(NULL);
        if (rc == ZN_STATUS_OK) {
            for (unsigned i = 0; i < meta.length; i++) {
                sum_got = sum_got * 31u + buf[i];
            }
            got += meta.length;
        }
        advance(10);
    }
    CHECK(got == 3000 && sum_got == sum_sent, "bytes %u, digest %08x/%08x", got, sum_got, sum_sent);
    if (with_query) {
        CHECK(is_running(q), "query still runs beside the download");
        uint32_t ignored = 0;
        CHECK(zn_time_ignored(&T, q, &ignored) && ignored > 0, "flood ignored: %u", ignored);
        step();
        step(); // drain the junk
        answer(good());
        step();
        CHECK_RESULT(q, ZN_TIME_OK, 0);
        CHECK(count_to(123, NULL) == 1 && count_to(53, NULL) == 1, "one lookup, one request");
    }
    port_lock(NULL);
    zn_udp_close(&U, &did);
    port_unlock(NULL);
    RELEASED();
    return steps;
}

// test_two_transfers_run_beside_a_query: the download takes the same number
// of steps with and without a flooded query beside it.
static void case_download(void) {
    int alone = download(false);
    advance(15000);
    int beside = download(true);
    CHECK(alone == beside, "steps %d alone, %d beside a query", alone, beside);
}

// test_query_ends_beside_a_stalled_transfer: a full download ring does not
// hold the query.
static void case_stalled(void) {
    zn_identity_t did = ident(1);
    port_lock(NULL);
    zn_udp_open(&U, &did, epoch, 4000, 0);
    port_unlock(NULL);
    uint8_t chunk[100] = {0};
    for (int i = 0; i < 5; i++) {
        inject(PEER_IP, 5000, 4000, chunk, 100);
    }
    uint32_t q = ask();
    answer(good());
    step();
    CHECK_RESULT(q, ZN_TIME_OK, 0);
    port_lock(NULL);
    CHECK(zn_udp_pending(&U, &did) == ZN_UDP_QUEUED, "download ring untouched");
    zn_udp_close(&U, &did);
    port_unlock(NULL);
}

// ---- differential against a model of V1 TimeQuery ----
//
// The model is written from zeniba_net.py (_poll_time, _step_time,
// _finish_time, query_time, time_wait_ms, TimeQuery.utc) and parse_time,
// not from sntp.rs or time_query.c. It sees the events the harness
// creates. A DNS answer or a datagram reaches it only when it is in the
// matching phase, which is what V1's port would deliver.

enum { M_NONE, M_NEW, M_RESOLVING, M_HEAD, M_END };

typedef struct {
    int phase;
    uint32_t created, sent, read, asked;
    bool has_asked;
    uint8_t code;
    uint32_t detail;
    uint32_t utc, ms;
    bool expired;
    uint32_t ignored;
    uint8_t cookie;
    bool left;
    uint8_t link;
    bool dns_done;
    uint32_t dns_address; // 0: NXDOMAIN
} model_t;

static model_t M;
static unsigned model_cookies;

static int32_t diff(uint32_t a, uint32_t b) {
    return (int32_t)(a - b);
}

static uint32_t m_wait(uint32_t now) {
    if (!M.has_asked) {
        return 0;
    }
    int32_t left = 15000 - diff(now, M.asked);
    return left > 0 ? (uint32_t)left : 0;
}

static void m_finish(uint8_t code, uint32_t detail) {
    if (M.phase == M_END || M.phase == M_NONE) {
        return;
    }
    M.phase = M_END;
    M.code = code;
    M.detail = detail;
}

static bool m_utc(uint32_t now, uint32_t *out) {
    if (M.phase != M_END || M.code != 0 || M.expired) {
        return false;
    }
    uint32_t age = now - M.read;
    if (age > 60000) {
        return false;
    }
    *out = M.utc + (M.ms + age) / 1000;
    return true;
}

// V1 parse_time: 1 foreign, else the TIME_ reason, 0 OK.
static uint32_t m_parse(const uint8_t *d, unsigned n, uint32_t *utc, uint32_t *ms) {
    if (n != 48) {
        return 1;
    }
    for (int i = 0; i < 8; i++) {
        if (d[24 + i] != M.cookie) {
            return 1;
        }
    }
    if ((d[0] & 7) != 4) {
        return 2;
    }
    if (((d[0] >> 3) & 7) != 4) {
        return 3;
    }
    if (d[1] == 0) {
        return 4;
    }
    if ((d[0] >> 6) == 3) {
        return 5;
    }
    if (d[1] > 15) {
        return 6;
    }
    uint32_t s = be32(d + 40), f = be32(d + 44);
    if (s == 0 && f == 0) {
        return 7;
    }
    uint32_t unix_s = s - NTP_UNIX; // era 1 when below, as V1's mod arithmetic
    if (unix_s < MIN_UTC || unix_s > 4102444799u) {
        return 8;
    }
    *utc = unix_s;
    *ms = (uint32_t)(((uint64_t)f * 1000u) >> 32);
    return 0;
}

static void m_step(uint32_t now, bool up) {
    if (M.has_asked && m_wait(now) == 0) {
        M.has_asked = false;
    }
    if (M.phase == M_END) {
        uint32_t u;
        if (M.code != 0 || !m_utc(now, &u)) {
            M.expired = true;
        }
        return;
    }
    if (M.phase == M_NONE) {
        return;
    }
    if (!up || M.left) {
        m_finish(2, M.link);
        return;
    }
    if (diff(now, M.created) >= 5000) {
        m_finish(9, M.phase == M_NEW ? 0 : M.phase == M_RESOLVING ? 2 : 5);
        return;
    }
    if (M.phase == M_NEW) {
        M.phase = M_RESOLVING;
        M.dns_done = false;
        M.has_asked = true;
        M.asked = now;
    }
    if (M.phase == M_RESOLVING) {
        if (!M.dns_done) {
            return;
        }
        if (M.dns_address == 0) {
            m_finish(3, 7);
            return;
        }
        M.phase = M_HEAD;
        M.cookie = (uint8_t)++model_cookies;
        M.sent = now;
    }
}

static void m_datagram(uint32_t now, const uint8_t *d, unsigned n) {
    if (M.phase != M_HEAD) {
        return;
    }
    if (diff(now, M.created) >= 5000) {
        return; // the binding's next step ends it; V1 reads in its own poll
    }
    uint32_t utc = 0, ms = 0;
    uint32_t reason = m_parse(d, n, &utc, &ms);
    if (reason == 1) {
        M.ignored++;
    } else if (reason != 0) {
        m_finish(10, reason);
    } else {
        M.read = now;
        M.utc = utc;
        M.ms = ms;
        m_finish(0, 0);
    }
}

static int m_query(uint32_t now) {
    if (M.phase != M_NONE && M.phase != M_END) {
        return 2;
    }
    if (m_wait(now) != 0) {
        return 3;
    }
    bool left = M.left;
    bool has_asked = M.has_asked;
    uint32_t asked = M.asked;
    uint8_t link = M.link;
    memset(&M, 0, sizeof(M));
    M.phase = M_NEW;
    M.created = now;
    M.left = left;
    M.has_asked = has_asked;
    M.asked = asked;
    M.link = link;
    return 0;
}

static void compare(uint32_t q, int line, unsigned seed, int event) {
    uint8_t c = 0xff;
    uint32_t d = 0, u = 0, mu = 0, ign = 0;
    bool br = zn_time_result(&T, q, &c, &d);
    bool mr = M.phase == M_END;
    bool bu = zn_time_utc(&T, q, &u);
    bool mutc = m_utc(now_ms, &mu);
    bool bi = zn_time_ignored(&T, q, &ign);
    bool same = br == mr && (!br || (c == M.code && d == M.detail)) && bu == mutc &&
                (!bu || u == mu) && zn_time_wait_ms(&T) == m_wait(now_ms) &&
                (!bi || ign == M.ignored);
    if (!failed && !same) {
        failed = true;
        printf("FAIL %s: line %d: seed %u event %d: binding (%d %u %u, utc %d %u, wait %u, "
               "ignored %u) model (%d %u %u, utc %d %u, wait %u, ignored %u)\n",
               current, line, seed, event, br, c, d, bu, u, zn_time_wait_ms(&T), ign, mr,
               M.code, M.detail, mutc, mu, m_wait(now_ms), M.ignored);
    }
}

#define DIFF_SEEDS 16u
#define DIFF_EVENTS 1500

static unsigned diff_rand_state;
static unsigned rnd(unsigned n) {
    diff_rand_state = diff_rand_state * 1664525u + 1013904223u;
    return (diff_rand_state >> 8) % n;
}

static unsigned diff_events;

static void differential_seed(unsigned seed) {
    diff_rand_state = seed * 2654435761u + 1;
    memset(&M, 0, sizeof(M));
    M.link = LINK_UP;
    model_cookies = cookies;
    uint32_t q = 0;
    unsigned hosts = 0;
    int dns_seen = count_to(53, NULL);
    for (int e = 0; e < DIFF_EVENTS && !failed; e++) {
        unsigned r = rnd(100);
        if (r < 12) {
            // A new query; a fresh name, so lwIP's cache never answers.
            char name[32];
            snprintf(name, sizeof(name), "s%u-%u.test", seed, hosts++);
            zn_identity_t id = ident(0);
            uint32_t nq = 0, wait = 0;
            zn_status_t rc = zn_time_query(&T, &id, name, strlen(name), 123, &nq, &wait);
            int mrc = m_query(now_ms);
            int want = mrc == 0 ? ZN_STATUS_OK : mrc == 2 ? ZN_STATUS_BUSY : ZN_STATUS_WOULD_BLOCK;
            CHECK(rc == want, "seed %u event %d: query %d, model %d", seed, e, (int)rc, mrc);
            if (rc == ZN_STATUS_OK) {
                q = nq;
            }
        } else if (r < 40) {
            bool up = rnd(20) != 0;
            uint8_t link = up ? LINK_UP : LINK_LOST;
            M.link = link;
            zn_time_step(&T, link, up);
            m_step(now_ms, up);
        } else if (r < 58) {
            advance(rnd(4) == 0 ? rnd(16000) : rnd(1200));
        } else if (r < 66) {
            // The DNS server answers the newest unanswered query.
            int n = count_to(53, NULL);
            if (n > dns_seen) {
                int last = -1;
                count_to(53, &last);
                dns_seen = n;
                uint32_t addr = rnd(6) == 0 ? 0 : NTP_IP;
                dns_answer_at(last, addr);
                if (M.phase == M_RESOLVING) {
                    M.dns_done = true;
                    M.dns_address = addr;
                }
            }
        } else if (r < 82) {
            // A datagram from the server: good, refused or foreign.
            sent_t s;
            if (last_request(&s) && M.phase == M_HEAD && zn_time_holds(&T)) {
                reply_t rep = good();
                unsigned kind = rnd(10), n = 48;
                uint8_t cookie[8];
                memcpy(cookie, s.payload + 40, 8);
                if (kind == 0) {
                    cookie[rnd(8)] ^= 1;
                } else if (kind == 1) {
                    n = rnd(2) ? 47 : 49;
                } else if (kind == 2) {
                    rep.stratum = (int)rnd(2) * 16;
                } else if (kind == 3) {
                    rep.utc = MIN_UTC - 1 + rnd(3);
                } else if (kind == 4) {
                    rep.leap = (int)rnd(4);
                }
                uint8_t m[64] = {0};
                build_reply(m, cookie, rep);
                inject(NTP_IP, 123, s.sport, m, n);
                // V1 reads at the next poll with the poll's clock.
                zn_time_step(&T, LINK_UP, true);
                M.link = LINK_UP;
                m_step(now_ms, true);
                if (M.phase == M_HEAD) {
                    m_datagram(now_ms, m, n);
                }
            }
        } else if (r < 86) {
            zn_time_cancel(&T, q);
            m_finish(14, 0);
        } else if (r < 90) {
            zn_time_leave(&T, LINK_UP);
            M.left = true;
            m_finish(2, LINK_UP);
        } else if (r < 95) {
            zn_time_join(&T, LINK_UP);
            M.left = false;
            m_finish(2, LINK_UP);
        } else if (r < 96) {
            zn_time_shutdown(&T);
            M.left = true;
            m_finish(16, 0);
            M.expired = true;
        } else {
            uint32_t u;
            (void)zn_time_utc(&T, q, &u);
        }
        if (M.phase != M_HEAD && M.phase != M_RESOLVING) {
            CHECK(!zn_time_holds(&T), "seed %u event %d: holds after the end", seed, e);
        }
        if (q != 0) {
            compare(q, __LINE__, seed, e);
        }
    }
    zn_time_shutdown(&T);
    RELEASED();
}

static void case_differential(void) {
    for (unsigned seed = 1; seed <= DIFF_SEEDS && !failed; seed++) {
        pid_t pid = fork();
        if (pid == 0) {
            // A fresh stack and rules per seed.
            differential_seed(seed);
            fflush(stdout);
            _exit(failed ? 1 : 0);
        }
        int ws = 0;
        waitpid(pid, &ws, 0);
        CHECK(WIFEXITED(ws) && WEXITSTATUS(ws) == 0, "seed %u", seed);
        diff_events += DIFF_EVENTS;
    }
    if (!failed) {
        printf("note differential: %u seeds, %u events, 0 differences\n", DIFF_SEEDS, diff_events);
    }
}

// ---- table ----

typedef struct {
    const char *name;
    void (*run)(void);
} case_t;

static const case_t cases[] = {
    {"good query", case_good},
    {"utc ages and expires", case_utc_age},
    {"utc after a new query or shutdown", case_utc_after},
    {"bad replies end the query", case_bad_replies},
    {"foreign datagrams are ignored", case_foreign},
    {"flood is bounded per step and by the deadline", case_flood},
    {"deadline covers the lookup", case_deadline},
    {"lookup failure", case_lookup_failure},
    {"failures release everything", case_failures},
    {"cancel in every phase", case_cancel},
    {"cancel after the answer keeps it", case_cancel_after},
    {"link loss in every phase", case_link_loss},
    {"leave, join and shutdown end it at once", case_leave_join},
    {"interface epoch ends the old work", case_epoch},
    {"link not up sends nothing", case_not_up},
    {"trial join around a query", case_trial_join},
    {"one query at a time and the interval", case_one_query},
    {"interval survives the tick wrap", case_wrap},
    {"arguments", case_arguments},
    {"nothing starts by itself", case_nothing_by_itself},
    {"a download beside a flooded query", case_download},
    {"a stalled download does not hold the query", case_stalled},
    {"differential", case_differential},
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
    printf(status == 0 ? "time query host tests: ok\n" : "time query host tests: FAIL\n");
    return status;
}

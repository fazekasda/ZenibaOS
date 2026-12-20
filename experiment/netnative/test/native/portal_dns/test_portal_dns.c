/* N77: host tests for firmware/net/portal_dns.c over the pinned raw lwIP
 * core and the real N27 udp.c.
 *
 * The fakes follow the N27 harness (experiment/netnative/test/native/udp):
 * a clock only the test advances, two IP-layer netifs (the access point at
 * 192.168.4.1/24 and a station at 10.0.0.1/24) whose output goes to a fixed
 * wire queue tagged with the emitting netif, and mem_malloc and memp_malloc
 * wrapped at link time so a case can fail chosen allocations and every case
 * checks that heap and pool blocks, pbufs included, balance. Inbound
 * datagrams are built here with checksums computed here, not by lwIP, and
 * handed to a chosen netif as a driver would. DNS queries are built and
 * answers parsed here, independently of the code under test.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "portal dns host tests: ok".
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

#include "portal_dns.h"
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

#define WIRE_SLOTS 32
#define FRAME_MAX 1600
struct frame {
    uint16_t len;
    const struct netif *from;
    uint8_t data[FRAME_MAX];
};
static struct netif sta_nif, ap_nif;
static struct frame wire[WIRE_SLOTS];
static unsigned wire_head, wire_count;
static err_t output_result;

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)dst;
    if (output_result != ERR_OK)
        return output_result;
    if (wire_count == WIRE_SLOTS || p->tot_len > FRAME_MAX)
        return ERR_OK;
    struct frame *f = &wire[(wire_head + wire_count) % WIRE_SLOTS];
    f->len = (uint16_t)pbuf_copy_partial(p, f->data, p->tot_len, 0);
    f->from = n;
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

static int wire_pop(struct frame *out) {
    if (wire_count == 0)
        return 0;
    *out = wire[wire_head];
    wire_head = (wire_head + 1) % WIRE_SLOTS;
    wire_count--;
    return 1;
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
static const uint32_t STA_HOST = A(10, 0, 0, 1);
static const uint32_t STA_PEER = A(10, 0, 0, 2);
static const uint32_t AP_HOST = A(192, 168, 4, 1);
static const uint32_t AP_PEER = A(192, 168, 4, 2);
static const uint8_t AP_BYTES[4] = {192, 168, 4, 1};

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

/* Hands one datagram to lwIP as a driver would on the chosen netif. */
static void deliver_on(struct netif *nif, uint32_t src, uint16_t sport, uint32_t dst,
                       uint16_t dport, const void *payload, uint16_t plen) {
    uint16_t len = build_udp(pkt, src, sport, dst, dport, payload, plen);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, len, PBUF_POOL);
    if (p == NULL)
        return;
    pbuf_take(p, pkt, len);
    if (nif->input(p, nif) != ERR_OK)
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

/* ---- independent DNS builder and checker -------------------------------- */

#define T_A    1u
#define T_MX   15u
#define T_AAAA 28u
#define T_ANY  255u
#define C_IN   1u
#define C_CH   3u

#define F_QR 0x8000u
#define F_AA 0x0400u
#define F_RD 0x0100u

static size_t q_begin(uint8_t *out, uint16_t id, uint16_t flags, uint16_t qd) {
    put16(out, id);
    put16(out + 2, flags);
    put16(out + 4, qd);
    put16(out + 6, 0);
    put16(out + 8, 0);
    put16(out + 10, 0);
    return 12;
}

static size_t q_add_name(uint8_t *out, size_t pos, const char *name) {
    const char *p = name;
    while (*p != '\0') {
        const char *dot = strchr(p, '.');
        size_t n = dot != NULL ? (size_t)(dot - p) : strlen(p);
        out[pos++] = (uint8_t)n;
        memcpy(out + pos, p, n);
        pos += n;
        if (dot == NULL)
            break;
        p = dot + 1;
    }
    out[pos++] = 0;
    return pos;
}

static size_t q_finish(uint8_t *out, size_t pos, uint16_t qtype, uint16_t qclass) {
    put16(out + pos, qtype);
    put16(out + pos + 2, qclass);
    return pos + 4;
}

static size_t simple_query(uint8_t *out, uint16_t id, uint16_t flags, const char *name,
                           uint16_t qtype, uint16_t qclass) {
    size_t pos = q_begin(out, id, flags, 1);
    pos = q_add_name(out, pos, name);
    return q_finish(out, pos, qtype, qclass);
}

/* A response, parsed here. */
struct dns_seen {
    uint16_t id, flags, qd, an, ns, ar;
    uint16_t qtype, qclass;
    uint16_t qname_len; // wire name, terminator included
    size_t an_off;      // offset of the first answer, when an > 0 and parsed
};

struct dns_frame {
    struct frame f;
    struct sent s;
    struct dns_seen m;
    int dns_ok;
};

static int dns_seen_parse(const uint8_t *d, uint16_t len, struct dns_seen *m) {
    memset(m, 0, sizeof(*m));
    if (len < 12)
        return 0;
    m->id = get16(d);
    m->flags = get16(d + 2);
    m->qd = get16(d + 4);
    m->an = get16(d + 6);
    m->ns = get16(d + 8);
    m->ar = get16(d + 10);
    if (m->qd != 1)
        return 1; /* an error response has no question */
    size_t pos = 12;
    while (pos < len && d[pos] != 0) {
        uint8_t label = d[pos];
        if ((label & 0xc0u) != 0 || pos + 1u + label > len)
            return 0;
        pos += 1u + label;
    }
    if (pos >= len)
        return 0;
    pos++;
    if (pos + 4u > len)
        return 0;
    m->qname_len = (uint16_t)(pos - 12);
    m->qtype = get16(d + pos);
    m->qclass = get16(d + pos + 2);
    m->an_off = pos + 4u;
    return 1;
}

/* Drains the wire and returns every UDP frame sent from port 53. */
static int collect_dns(struct dns_frame *out, int max) {
    int n = 0;
    struct frame f;
    while (wire_pop(&f)) {
        struct sent s;
        if (!parse_sent(&f, &s) || s.sport != 53)
            continue;
        if (n < max) {
            out[n].f = f;
            out[n].dns_ok = parse_sent(&out[n].f, &out[n].s) &&
                            dns_seen_parse(out[n].s.payload, out[n].s.plen, &out[n].m);
        }
        n++;
    }
    return n;
}

static int is_error_response(const struct dns_frame *r, const struct netif *from, uint16_t id,
                             uint16_t query_flags, uint8_t rcode, uint32_t dst, uint16_t dport) {
    if (!r->dns_ok || r->f.from != from || r->s.src != AP_HOST || r->s.dst != dst ||
        r->s.dport != dport || r->s.plen != 12)
        return 0;
    uint16_t want = (uint16_t)(F_QR | (query_flags & 0x7900u) | rcode);
    return r->m.id == id && r->m.flags == want && r->m.qd == 0 && r->m.an == 0 &&
           r->m.ns == 0 && r->m.ar == 0;
}

static int is_a_answer(const struct dns_frame *r, const struct netif *from, uint16_t id,
                       uint16_t query_flags, const uint8_t *query, size_t query_len,
                       uint32_t dst, uint16_t dport) {
    if (!r->dns_ok || r->f.from != from || r->s.src != AP_HOST || r->s.dst != dst ||
        r->s.dport != dport)
        return 0;
    size_t qlen = query_len - 12u; /* question bytes end at the query end */
    if (r->m.id != id || r->m.flags != (uint16_t)(F_QR | F_AA | (query_flags & F_RD)) ||
        r->m.qd != 1 || r->m.an != 1 || r->m.ns != 0 || r->m.ar != 0)
        return 0;
    if (r->m.qname_len != qlen - 4u || r->m.qtype != T_A || r->m.qclass != C_IN)
        return 0;
    if (r->s.plen != 12u + qlen + 16u || r->s.plen > ZN_PORTAL_DNS_MESSAGE_MAX)
        return 0;
    if (memcmp(r->s.payload + 12, query + 12, qlen) != 0)
        return 0;
    const uint8_t *a = r->s.payload + r->m.an_off;
    return r->m.an_off == 12u + qlen && get16(a) == 0xc00cu && get16(a + 2) == T_A &&
           get16(a + 4) == C_IN && get16(a + 6) == 0 && get16(a + 8) == ZN_PORTAL_DNS_TTL &&
           get16(a + 10) == 4 && memcmp(a + 12, AP_BYTES, 4) == 0;
}

static int is_nodata_response(const struct dns_frame *r, const struct netif *from, uint16_t id,
                              uint16_t query_flags, const uint8_t *query, size_t query_len,
                              uint32_t dst, uint16_t dport) {
    if (!r->dns_ok || r->f.from != from || r->s.src != AP_HOST || r->s.dst != dst ||
        r->s.dport != dport)
        return 0;
    size_t qlen = query_len - 12u;
    return r->m.id == id && r->m.flags == (uint16_t)(F_QR | F_AA | (query_flags & F_RD)) &&
           r->m.qd == 1 && r->m.an == 0 && r->m.ns == 0 && r->m.ar == 0 &&
           r->s.plen == 12u + qlen && r->m.qname_len == qlen - 4u &&
           memcmp(r->s.payload + 12, query + 12, qlen) == 0;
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

/* ---- port lock fakes ---------------------------------------------------- */

static int lock_calls, unlock_calls, lock_depth;

static void fake_lock(void *ctx) {
    (void)ctx;
    lock_calls++;
    lock_depth++;
}

static void fake_unlock(void *ctx) {
    (void)ctx;
    unlock_calls++;
    lock_depth--;
}

static const zn_portal_dns_port_t port = {fake_lock, fake_unlock, NULL};

/* ---- setup -------------------------------------------------------------- */

static zn_udp_t table;
static zn_portal_dns_t portal;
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
    lock_calls = unlock_calls = lock_depth = 0;
    if (!ready) {
        lwip_init();
        ip4_addr_t sa, sa_mask, ap, ap_mask, gw;
        IP4_ADDR(&sa, 10, 0, 0, 1);
        IP4_ADDR(&ap, 192, 168, 4, 1);
        IP4_ADDR(&sa_mask, 255, 255, 255, 0);
        IP4_ADDR(&ap_mask, 255, 255, 255, 0);
        IP4_ADDR(&gw, 0, 0, 0, 0);
        netif_add(&sta_nif, &sa, &sa_mask, &gw, NULL, fake_init, ip4_input);
        netif_add(&ap_nif, &ap, &ap_mask, &gw, NULL, fake_init, ip4_input);
        netif_set_default(&ap_nif);
        ready = true;
    }
    netif_set_up(&sta_nif);
    netif_set_link_up(&sta_nif);
    netif_set_up(&ap_nif);
    netif_set_link_up(&ap_nif);
    zn_udp_init(&table, record, NULL);
    zn_portal_dns_init(&portal, &table, &port);
    base_heap = live_heap;
    base_pool = live_pool;
    base_udp = live_udp;
}

static bool balanced(void) {
    if (live_heap != base_heap || live_pool != base_pool || live_udp != base_udp ||
        live_pbuf_pool != 0 || lock_calls != unlock_calls || lock_depth != 0) {
        printf("     live heap %d (start %d), pool %d (start %d), udp %d (start %d), "
               "pbuf pool %d, locks %d/%d depth %d\n",
               live_heap, base_heap, live_pool, base_pool, live_udp, base_udp, live_pbuf_pool,
               lock_calls, unlock_calls, lock_depth);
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
    printf("ok   %s\n", current);
}

/* ---- cases -------------------------------------------------------------- */

static void case_a_answer(void) {
    start("A queries for any name get one answer with the AP address");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    CHECK(zn_portal_dns_enabled(&portal));
    CHECK(live_udp == base_udp + 1);

    uint8_t q[ZN_PORTAL_DNS_MESSAGE_MAX];
    size_t qn = simple_query(q, 0x1234, F_RD, "connectivitycheck.gstatic.com", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0x1234, F_RD, q, qn, AP_PEER, 5353));
    CHECK(r[0].m.flags == (F_QR | F_AA | F_RD));
    CHECK((r[0].m.flags & 0x0080u) == 0); /* RA is clear: no recursion */
    CHECK(portal.stats.datagrams == 1 && portal.stats.answered == 1);
    CHECK(portal.stats.nodata == 0 && portal.stats.formerr == 0 &&
          portal.stats.notimp == 0 && portal.stats.dropped == 0 &&
          portal.stats.send_failed == 0 && portal.stats.refused == 0);

    /* Another name with RD clear: the bit is echoed, the rest of the header
     * is not. */
    qn = simple_query(q, 0x0001, 0, "example.com", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5354, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0x0001, 0, q, qn, AP_PEER, 5354));
    CHECK(r[0].m.flags == (F_QR | F_AA));

    /* The root name too. */
    qn = simple_query(q, 0x2222, F_RD, "", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5355, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0x2222, F_RD, q, qn, AP_PEER, 5355));
    CHECK(portal.stats.datagrams == 3 && portal.stats.answered == 3);

    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(live_udp == base_udp);
    CHECK(balanced());
    finish();
}

static void case_other_types(void) {
    start("AAAA, MX, ANY and a non-IN class get NOERROR with no answer");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    const uint16_t types[] = {T_AAAA, T_MX, T_ANY, T_A};
    const uint16_t classes[] = {C_IN, C_IN, C_IN, C_CH};
    uint16_t portno = 5300;
    uint8_t q[ZN_PORTAL_DNS_MESSAGE_MAX];
    for (unsigned i = 0; i < 4; i++) {
        size_t qn = simple_query(q, (uint16_t)(0x3000 + i), F_RD, "probe.example", types[i],
                                 classes[i]);
        deliver_on(&ap_nif, AP_PEER, portno, AP_HOST, 53, q, (uint16_t)qn);
        zn_portal_dns_step(&portal);
        struct dns_frame r[4];
        CHECK(collect_dns(r, 4) == 1);
        CHECK(is_nodata_response(&r[0], &ap_nif, (uint16_t)(0x3000 + i), F_RD, q, qn, AP_PEER,
                                 portno));
        CHECK(portal.stats.nodata == i + 1);
        portno++;
    }
    CHECK(portal.stats.answered == 0 && portal.stats.datagrams == 4);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_other_opcode(void) {
    start("a non-QUERY opcode gets NOTIMP and no question");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[64];
    /* Opcode 2 (STATUS) with a well-formed question: only the opcode is bad. */
    size_t qn = simple_query(q, 0x4101, (uint16_t)(2u << 11 | F_RD), "example.com", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x4101, (uint16_t)(2u << 11 | F_RD), 4, AP_PEER,
                            5353));
    /* Opcode 5 (UPDATE). */
    qn = simple_query(q, 0x4102, (uint16_t)(5u << 11), "example.com", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5354, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x4102, (uint16_t)(5u << 11), 4, AP_PEER, 5354));
    CHECK(portal.stats.notimp == 2 && portal.stats.formerr == 0);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_response_bit(void) {
    start("a datagram with QR set is dropped, not answered");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[64];
    size_t qn = simple_query(q, 0x5001, (uint16_t)(F_QR | F_RD), "example.com", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 0);
    CHECK(portal.stats.datagrams == 1 && portal.stats.dropped == 1);
    /* The listener still answers a real query. */
    qn = simple_query(q, 0x5002, F_RD, "example.com", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0x5002, F_RD, q, qn, AP_PEER, 5353));
    CHECK(portal.stats.datagrams == 2 && portal.stats.dropped == 1 &&
          portal.stats.answered == 1);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_malformed_headers(void) {
    start("malformed headers and truncated questions get FORMERR");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[512];
    struct dns_frame r[4];
    uint16_t flags = F_RD;

    /* QDCOUNT 0. */
    size_t qn = q_begin(q, 0x6001, flags, 0);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x6001, flags, 1, AP_PEER, 5353));

    /* QDCOUNT 2 with two valid questions. */
    qn = q_begin(q, 0x6002, flags, 2);
    qn = q_finish(q, q_add_name(q, qn, "a.test"), T_A, C_IN);
    qn = q_finish(q, q_add_name(q, qn, "b.test"), T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x6002, flags, 1, AP_PEER, 5353));

    /* ANCOUNT 1 with a valid question. */
    qn = q_begin(q, 0x6003, flags, 1);
    put16(q + 6, 1);
    qn = q_finish(q, q_add_name(q, qn, "a.test"), T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x6003, flags, 1, AP_PEER, 5353));

    /* NSCOUNT 1 with a valid question. */
    qn = q_begin(q, 0x6004, flags, 1);
    put16(q + 8, 1);
    qn = q_finish(q, q_add_name(q, qn, "a.test"), T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x6004, flags, 1, AP_PEER, 5353));

    /* A label that runs past the datagram. */
    qn = q_begin(q, 0x6005, flags, 1);
    q[qn++] = 5;
    q[qn++] = 'a';
    q[qn++] = 'b';
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x6005, flags, 1, AP_PEER, 5353));

    /* Question name present but QCLASS cut short. */
    qn = q_begin(q, 0x6006, flags, 1);
    qn = q_add_name(q, qn, "a.test");
    put16(q + qn, T_A);
    qn += 2;
    q[qn++] = 0;
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x6006, flags, 1, AP_PEER, 5353));

    /* QDCOUNT 1 but no question bytes at all. */
    qn = q_begin(q, 0x6007, flags, 1);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x6007, flags, 1, AP_PEER, 5353));

    /* A datagram shorter than a header and an empty one are dropped. */
    memset(q, 0x55, 11);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, 11);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, 0);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 0);
    CHECK(portal.stats.formerr == 7 && portal.stats.dropped == 2 &&
          portal.stats.datagrams == 9);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_compression(void) {
    start("compression pointers and reserved label types are refused unfollowed");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[512];
    struct dns_frame r[4];
    uint16_t flags = F_RD;
    size_t qn;

    /* A pointer padded so that treating 0xc0 as a 192-byte label would still
     * parse: the explicit pointer refusal is what rejects it. */
    memset(q, 0x41, 512);
    qn = q_begin(q, 0x7001, flags, 1);
    q[12] = 0xc0;
    q[13] = 0x0c;
    memset(q + 14, 0x41, 191);
    q[205] = 0; /* terminator after the bogus 192-byte label */
    put16(q + 206, T_A);
    put16(q + 208, C_IN);
    qn = 210;
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x7001, flags, 1, AP_PEER, 5353));

    /* A pointer that points at itself: never followed, so no loop. */
    qn = q_begin(q, 0x7002, flags, 1);
    q[qn++] = 0xc0;
    q[qn++] = 0x0c;
    put16(q + qn, T_A);
    qn += 2;
    put16(q + qn, C_IN);
    qn += 2;
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x7002, flags, 1, AP_PEER, 5353));

    /* A reserved label type (0x40 in the upper bits) padded the same way. */
    qn = q_begin(q, 0x7003, flags, 1);
    memset(q + 12, 0x42, 65);
    q[12] = 0x41;
    q[78] = 0;
    put16(q + 79, T_A);
    put16(q + 81, C_IN);
    qn = 83;
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x7003, flags, 1, AP_PEER, 5353));

    CHECK(portal.stats.formerr == 3 && portal.stats.answered == 0 &&
          portal.stats.datagrams == 3);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_oversize(void) {
    start("queries over 512 bytes are dropped and 512 is the boundary");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[700];
    struct dns_frame r[4];

    size_t qn = simple_query(q, 0x8001, F_RD, "boundary.example", T_A, C_IN);
    memset(q + qn, 0, sizeof(q) - qn);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, 512);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0x8001, F_RD, q, qn, AP_PEER, 5353));
    CHECK(r[0].s.plen == qn + 16u); /* the padding is never echoed */

    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, 513);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, 600);
    zn_portal_dns_step(&portal);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 0);
    CHECK(portal.stats.datagrams == 3 && portal.stats.answered == 1 &&
          portal.stats.dropped == 2);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static size_t long_name_query(uint8_t *q, uint16_t id, const uint8_t *lens, unsigned count) {
    size_t pos = q_begin(q, id, F_RD, 1);
    for (unsigned i = 0; i < count; i++) {
        q[pos++] = lens[i];
        memset(q + pos, (int)('a' + i), lens[i]);
        pos += lens[i];
    }
    q[pos++] = 0;
    return q_finish(q, pos, T_A, C_IN);
}

static void case_name_limit(void) {
    start("a 255-octet name is answered in 287 bytes; a longer one is FORMERR");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[512];
    struct dns_frame r[4];

    static const uint8_t max_lens[] = {63, 63, 63, 61};
    size_t qn = long_name_query(q, 0x9001, max_lens, 4);
    CHECK(qn == 12u + 255u + 4u);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0x9001, F_RD, q, qn, AP_PEER, 5353));
    CHECK(r[0].s.plen == 12u + 259u + 16u);
    CHECK(r[0].s.plen <= 512);
    CHECK(r[0].m.qname_len == 255u);

    static const uint8_t over_lens[] = {63, 63, 63, 62};
    qn = long_name_query(q, 0x9002, over_lens, 4);
    CHECK(qn == 12u + 256u + 4u);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_error_response(&r[0], &ap_nif, 0x9002, F_RD, 1, AP_PEER, 5353));
    CHECK(portal.stats.answered == 1 && portal.stats.formerr == 1);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void put32_local(uint8_t *b, uint32_t v) {
    b[0] = (uint8_t)(v >> 24);
    b[1] = (uint8_t)(v >> 16);
    b[2] = (uint8_t)(v >> 8);
    b[3] = (uint8_t)v;
}

static void case_ap_active_and_epoch(void) {
    start("enable needs an active AP and the current interface epoch");
    zn_identity_t id = ident(3, 7);
    /* The station netif holds the AP address: the address alone is not proof of an AP. */
    ip4_addr_t old = *netif_ip4_addr(&sta_nif);
    ip4_addr_t ap;
    ip4_addr_set_u32(&ap, AP_HOST);
    netif_set_addr(&sta_nif, &ap, netif_ip4_netmask(&sta_nif), netif_ip4_gw(&sta_nif));
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, false) == ZN_STATUS_WOULD_BLOCK);
    CHECK(!zn_portal_dns_enabled(&portal));
    CHECK(live_udp == base_udp);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    netif_set_addr(&sta_nif, &old, netif_ip4_netmask(&sta_nif), netif_ip4_gw(&sta_nif));
    /* An identity from another epoch is STALE and never allocates. */
    zn_identity_t old_epoch = id;
    old_epoch.interface_epoch = 6;
    CHECK(zn_portal_dns_enable(&portal, &old_epoch, 7, AP_HOST, true) == ZN_STATUS_STALE);
    CHECK(!zn_portal_dns_enabled(&portal));
    CHECK(live_udp == base_udp);
    CHECK(table_empty());
    CHECK(balanced());
    finish();
}

static void case_edns_arcount(void) {
    start("EDNS ARCOUNT is accepted and ignored, response ARCOUNT is zero");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[128];
    size_t qn = simple_query(q, 0x6201, F_RD, "edns.test", T_A, C_IN);
    size_t qlen = qn - 12u;
    /* OPT RR: root name, type 41, UDP size 1232, ext rcode/version/flags, rdlen 0. */
    q[qn++] = 0;
    put16(q + qn, 41);
    qn += 2;
    put16(q + qn, 1232);
    qn += 2;
    put32_local(q + qn, 0);
    qn += 4;
    put16(q + qn, 0);
    qn += 2;
    put16(q + 4, 1);
    put16(q + 10, 1);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0x6201, F_RD, q, 12u + qlen, AP_PEER, 5353));
    CHECK(r[0].m.ar == 0 && r[0].m.ns == 0);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_station_mode(void) {
    start("enable refuses without an up AP netif and leaves no listener");
    netif_set_down(&ap_nif);
    netif_set_link_down(&ap_nif);
    netif_set_default(&sta_nif);
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_WOULD_BLOCK);
    CHECK(!zn_portal_dns_enabled(&portal));
    CHECK(zn_portal_dns_advertise(&portal, NULL) == false);
    CHECK(live_udp == base_udp);
    CHECK(portal.stats.refused == 1);

    /* Bad identity and bad addresses are refused before any allocation. */
    CHECK(zn_portal_dns_enable(&portal, NULL, 7, AP_HOST, true) == ZN_STATUS_INVALID);
    zn_identity_t bad = id;
    bad.reserved = 1;
    CHECK(zn_portal_dns_enable(&portal, &bad, 7, AP_HOST, true) == ZN_STATUS_INVALID);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, 0, true) == ZN_STATUS_INVALID);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, 0xffffffffu, true) == ZN_STATUS_INVALID);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, A(224, 0, 0, 251), true) == ZN_STATUS_INVALID);
    CHECK(live_udp == base_udp);

    /* Nothing listens on the station netif's port 53. */
    uint8_t q[128];
    size_t qn = simple_query(q, 0x9101, F_RD, "portal.test", T_A, C_IN);
    deliver_on(&sta_nif, STA_PEER, 5353, STA_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 0);
    CHECK(portal.stats.datagrams == 0);
    CHECK(live_udp == base_udp);

    /* With the AP up the same request enables and answers. */
    netif_set_up(&ap_nif);
    netif_set_link_up(&ap_nif);
    netif_set_default(&ap_nif);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    CHECK(zn_portal_dns_enabled(&portal));
    CHECK(live_udp == base_udp + 1);
    zn_identity_t other = ident(4, 7);
    CHECK(zn_portal_dns_enable(&portal, &other, 7, AP_HOST, true) == ZN_STATUS_BUSY);
    CHECK(live_udp == base_udp + 1);
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0x9101, F_RD, q, qn, AP_PEER, 5353));
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(live_udp == base_udp);
    CHECK(balanced());
    finish();
}

static void case_ap_only(void) {
    start("the listener is bound to the AP netif only");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[128];
    size_t qn = simple_query(q, 0x9201, F_RD, "via.station", T_A, C_IN);
    /* Addressed to the AP address but received on the station interface. */
    deliver_on(&sta_nif, STA_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 0);
    CHECK(portal.stats.datagrams == 0);
    CHECK(live_udp == base_udp + 1);

    /* Delivered on the AP interface it answers there. */
    deliver_on(&ap_nif, AP_PEER, 5353, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0x9201, F_RD, q, qn, AP_PEER, 5353));
    CHECK(portal.stats.datagrams == 1);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_queue_full(void) {
    start("a full endpoint queue drops the newest query");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[128];
    size_t qn[3];
    for (unsigned i = 0; i < 3; i++) {
        qn[i] = simple_query(q, (uint16_t)(0xa000 + i), F_RD, "burst.test", T_A, C_IN);
        deliver_on(&ap_nif, AP_PEER, (uint16_t)(5400 + i), AP_HOST, 53, q, (uint16_t)qn[i]);
    }
    zn_udp_stats_t us;
    CHECK(zn_udp_stats(&table, &id, &us) == ZN_STATUS_OK);
    CHECK(us.received == ZN_UDP_QUEUED && us.dropped_full == 1);
    zn_portal_dns_step(&portal);
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 2);
    CHECK(is_a_answer(&r[0], &ap_nif, 0xa000, F_RD, q, qn[0], AP_PEER, 5400));
    CHECK(is_a_answer(&r[1], &ap_nif, 0xa001, F_RD, q, qn[1], AP_PEER, 5401));
    CHECK(portal.stats.datagrams == 2 && portal.stats.answered == 2);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 0);
    CHECK(zn_udp_pending(&table, &id) == 0);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_disable_queued(void) {
    start("disable drops queued queries and releases the endpoint");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[128];
    size_t qn = simple_query(q, 0xa101, F_RD, "queued.test", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5501, AP_HOST, 53, q, (uint16_t)qn);
    deliver_on(&ap_nif, AP_PEER, 5502, AP_HOST, 53, q, (uint16_t)qn);
    CHECK(zn_udp_pending(&table, &id) == 2);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(!zn_portal_dns_enabled(&portal));
    CHECK(zn_portal_dns_advertise(&portal, NULL) == false);
    CHECK(live_udp == base_udp);
    CHECK(zn_udp_pending(&table, &id) == 0);
    zn_portal_dns_step(&portal);
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 0);

    /* Enable again: the old queued queries are gone, new ones answer. */
    zn_identity_t id2 = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id2, 7, AP_HOST, true) == ZN_STATUS_OK);
    CHECK(live_udp == base_udp + 1);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 0);
    qn = simple_query(q, 0xa102, F_RD, "fresh.test", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5503, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0xa102, F_RD, q, qn, AP_PEER, 5503));
    CHECK(portal.stats.datagrams == 1 && portal.stats.answered == 1);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_idempotent_disable(void) {
    start("disable is idempotent and the DHCP hook follows the listener");
    CHECK(!zn_portal_dns_enabled(&portal));
    CHECK(zn_portal_dns_advertise(&portal, NULL) == false);
    uint32_t address = 0xdeadbeefu;
    CHECK(zn_portal_dns_advertise(&portal, &address) == false && address == 0xdeadbeefu);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    zn_portal_dns_step(&portal);
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 0);

    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    CHECK(zn_portal_dns_enabled(&portal));
    address = 0;
    CHECK(zn_portal_dns_advertise(&portal, &address) == true && address == AP_HOST);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_BUSY);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(!zn_portal_dns_enabled(&portal));
    address = 0xdeadbeefu;
    CHECK(zn_portal_dns_advertise(&portal, &address) == false && address == 0xdeadbeefu);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(live_udp == base_udp);

    /* Two full enable/disable cycles reuse the identity and stay balanced. */
    for (unsigned i = 0; i < 2; i++) {
        zn_identity_t again = ident(3, 7);
        CHECK(zn_portal_dns_enable(&portal, &again, 7, AP_HOST, true) == ZN_STATUS_OK);
        CHECK(live_udp == base_udp + 1);
        CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
        CHECK(live_udp == base_udp);
        CHECK(table_empty());
    }
    CHECK(balanced());
    finish();
}

static void case_interface_epoch(void) {
    start("an interface epoch change stops the responder and frees its entry");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[128];
    size_t qn = simple_query(q, 0xb001, F_RD, "epoch.test", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5601, AP_HOST, 53, q, (uint16_t)qn);
    CHECK(zn_udp_pending(&table, &id) == 1);
    CHECK(zn_udp_interface(&table, 8) == 1);
    CHECK(signals_for(3, id.sequence, ZN_UDP_SIGNAL_ENDED) == 1);
    CHECK(live_udp == base_udp); /* udp.c took the PCB off the ended entry */
    zn_portal_dns_step(&portal);
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 0);
    CHECK(!zn_portal_dns_enabled(&portal));
    CHECK(zn_portal_dns_advertise(&portal, NULL) == false);
    CHECK(table_empty());
    CHECK(portal.stats.datagrams == 0);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 0);

    /* Enable again in the new epoch. */
    zn_identity_t id2 = ident(3, 8);
    CHECK(zn_portal_dns_enable(&portal, &id2, 8, AP_HOST, true) == ZN_STATUS_OK);
    CHECK(live_udp == base_udp + 1);
    deliver_on(&ap_nif, AP_PEER, 5602, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0xb001, F_RD, q, qn, AP_PEER, 5602));
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_send_failure(void) {
    start("a refused reply allocation is counted and leaks nothing");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[128];
    size_t qn = simple_query(q, 0xc001, F_RD, "fail.test", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5701, AP_HOST, 53, q, (uint16_t)qn);
    fail_at = alloc_calls + 1; /* the next allocation is the reply pbuf */
    fail_len = 1;
    zn_portal_dns_step(&portal);
    fail_at = 0;
    struct dns_frame r[4];
    CHECK(collect_dns(r, 4) == 0);
    CHECK(portal.stats.datagrams == 1 && portal.stats.send_failed == 1 &&
          portal.stats.answered == 0);
    /* Only the one open endpoint (one PCB pool block) is live. */
    CHECK(live_heap == base_heap && live_pool == base_pool + 1 &&
          live_udp == base_udp + 1 && live_pbuf_pool == 0 &&
          lock_calls == unlock_calls && lock_depth == 0);
    /* The next query is answered and the endpoint is still healthy. */
    qn = simple_query(q, 0xc002, F_RD, "ok.test", T_A, C_IN);
    deliver_on(&ap_nif, AP_PEER, 5702, AP_HOST, 53, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(collect_dns(r, 4) == 1);
    CHECK(is_a_answer(&r[0], &ap_nif, 0xc002, F_RD, q, qn, AP_PEER, 5702));
    CHECK(portal.stats.datagrams == 2 && portal.stats.send_failed == 1 &&
          portal.stats.answered == 1);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

static void case_random(void) {
    start("random queries never produce an oversized or forwarded response");
    zn_identity_t id = ident(3, 7);
    CHECK(zn_portal_dns_enable(&portal, &id, 7, AP_HOST, true) == ZN_STATUS_OK);
    uint8_t q[700];
    struct dns_frame r[8];
    uint32_t responses = 0;
    rand_state = 77;
    for (unsigned i = 0; i < 200; i++) {
        uint16_t len;
        uint16_t pending_port = (uint16_t)(5800 + (i % 7));
        if (i % 4 == 0) {
            char name[32];
            snprintf(name, sizeof name, "n%u.test", i);
            len = (uint16_t)simple_query(q, (uint16_t)(0xd000 + i), F_RD, name, T_A, C_IN);
        } else if (i % 4 == 1) {
            len = (uint16_t)simple_query(q, (uint16_t)(0xd000 + i), F_RD, "v6.test", T_AAAA,
                                         C_IN);
        } else if (i % 4 == 2) {
            len = (uint16_t)(harness_rand() % 80u);
            for (uint16_t k = 0; k < len; k++)
                q[k] = (uint8_t)harness_rand();
            if (len >= 12 && (i % 8 == 2)) {
                put16(q, (uint16_t)(0xd000 + i));
                put16(q + 2, F_RD);
                put16(q + 4, 1);
                put16(q + 6, 0);
                put16(q + 8, 0);
                put16(q + 10, 0);
                len = (uint16_t)simple_query(q, (uint16_t)(0xd000 + i), F_RD, "r.test", T_A, C_IN);
            }
        } else {
            len = (uint16_t)(harness_rand() % 620u);
            for (uint16_t k = 0; k < len; k++)
                q[k] = (uint8_t)harness_rand();
        }
        deliver_on(&ap_nif, AP_PEER, pending_port, AP_HOST, 53, q, len);
        zn_portal_dns_step(&portal);
        int n = collect_dns(r, 8);
        for (int k = 0; k < n && k < 8; k++) {
            CHECK(r[k].f.from == &ap_nif);
            CHECK(r[k].dns_ok);
            CHECK(r[k].s.src == AP_HOST && r[k].s.sport == 53);
            CHECK(r[k].s.dst == AP_PEER && r[k].s.dport == pending_port);
            CHECK(r[k].s.plen <= 512);
            CHECK((r[k].m.flags & F_QR) != 0);
        }
        responses += (uint32_t)n;
        CHECK(live_pbuf_pool == 0);
    }
    const zn_portal_dns_stats_t *st = &portal.stats;
    CHECK(st->datagrams == 200);
    CHECK(st->answered + st->nodata + st->formerr + st->notimp + st->dropped == 200);
    CHECK(st->answered + st->nodata + st->formerr + st->notimp == responses);
    CHECK(st->send_failed == 0);
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

int main(void) {
    case_a_answer();
    case_other_types();
    case_other_opcode();
    case_response_bit();
    case_malformed_headers();
    case_edns_arcount();
    case_compression();
    case_oversize();
    case_name_limit();
    case_ap_active_and_epoch();
    case_station_mode();
    case_ap_only();
    case_queue_full();
    case_disable_queued();
    case_idempotent_disable();
    case_interface_epoch();
    case_send_failure();
    case_random();
    if (failures != 0) {
        printf("FAILED %d case(s)\n", failures);
        return 1;
    }
    printf("portal dns harness: ok\n");
    return 0;
}

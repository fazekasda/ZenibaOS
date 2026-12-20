/* N75: host tests for firmware/net/mdns_browse.c over the pinned raw lwIP
 * core with IGMP and the real lwIP mDNS responder/search code.
 *
 * The fakes follow the N74 harness: a clock only the test advances, an
 * IP-layer netif whose output goes to one wire queue, and mem_malloc,
 * mem_calloc, memp_malloc wrapped at link time so every case checks that
 * heap and pool blocks balance. Crafted mDNS responses are handed to the
 * netif as a driver would; what the module sent is read back from the wire.
 *
 * Responses are built here from synthetic PTR/SRV/TXT/A records and are
 * never derived from calls into the code under test.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "mdns browse host tests: ok".
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lwip/apps/mdns.h"
#include "lwip/apps/mdns_out.h"
#include "lwip/igmp.h"
#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/mem.h"
#include "lwip/memp.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/sys.h"
#include "lwip/timeouts.h"
#include "lwip/udp.h"

#include "mdns_browse.h"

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

static memp_t fail_type = MEMP_MAX;
static int32_t live_heap, live_pool, live_pbuf_pool, live_igmp;

static bool alloc_fails(memp_t type) {
    (void)type;
    (void)fail_type;
    return false;
}

void *__wrap_mem_malloc(mem_size_t size) {
    if (alloc_fails(MEMP_MAX))
        return NULL;
    void *p = __real_mem_malloc(size);
    if (p != NULL)
        live_heap++;
    return p;
}

void *__real_mem_calloc(mem_size_t count, mem_size_t size);
void *__wrap_mem_calloc(mem_size_t count, mem_size_t size) {
    if (alloc_fails(MEMP_MAX))
        return NULL;
    void *p = __real_mem_calloc(count, size);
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
    if (type != MEMP_SYS_TIMEOUT && alloc_fails(type))
        return NULL;
    void *p = __real_memp_malloc(type);
    if (p != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool++;
    if (p != NULL && type == MEMP_PBUF_POOL)
        live_pbuf_pool++;
    if (p != NULL && type == MEMP_IGMP_GROUP)
        live_igmp++;
    return p;
}

void __wrap_memp_free(memp_t type, void *mem) {
    if (mem != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool--;
    if (mem != NULL && type == MEMP_PBUF_POOL)
        live_pbuf_pool--;
    if (mem != NULL && type == MEMP_IGMP_GROUP)
        live_igmp--;
    __real_memp_free(type, mem);
}

#define WIRE_SLOTS 64
#define FRAME_MAX 1600
struct frame {
    uint16_t len;
    uint8_t netif;
    uint8_t data[FRAME_MAX];
};
static struct netif nif, plainif, noipif;
static struct frame wire[WIRE_SLOTS];
static unsigned wire_head, wire_count;

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)dst;
    if (wire_count == WIRE_SLOTS || p->tot_len > FRAME_MAX)
        return ERR_OK;
    struct frame *f = &wire[(wire_head + wire_count) % WIRE_SLOTS];
    f->len = (uint16_t)pbuf_copy_partial(p, f->data, p->tot_len, 0);
    f->netif = netif_get_index(n);
    wire_count++;
    return ERR_OK;
}

static err_t igmp_init_netif(struct netif *n) {
    n->name[0] = 'm';
    n->name[1] = 'c';
    n->output = fake_output;
    n->mtu = 1500;
    n->flags = NETIF_FLAG_BROADCAST | NETIF_FLAG_IGMP;
    return ERR_OK;
}

static err_t plain_init_netif(struct netif *n) {
    n->name[0] = 'p';
    n->name[1] = 'l';
    n->output = fake_output;
    n->mtu = 1500;
    n->flags = NETIF_FLAG_BROADCAST;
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

static void wire_clear(void) { wire_head = wire_count = 0; }

static void advance(uint32_t ms) {
    for (uint32_t t = 0; t < ms; t += 10) {
        now_ms += 10;
        sys_check_timeouts();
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

static void put32(uint8_t *b, uint32_t v) {
    b[0] = (uint8_t)(v >> 24);
    b[1] = (uint8_t)(v >> 16);
    b[2] = (uint8_t)(v >> 8);
    b[3] = (uint8_t)v;
}

static uint16_t get16(const uint8_t *b) { return (uint16_t)(b[0] << 8 | b[1]); }

#define A(a, b, c, d) ((uint32_t)(a) | (uint32_t)(b) << 8 | (uint32_t)(c) << 16 | (uint32_t)(d) << 24)
static const uint32_t HOST = A(10, 0, 0, 1);
static const uint32_t PEER = A(10, 0, 0, 2);
static const uint32_t OTHER_HOST = A(10, 0, 0, 5);
static const uint32_t MDNS_GROUP = A(224, 0, 0, 251);

static uint8_t pkt[FRAME_MAX];

static uint16_t build_udp(uint8_t *out, uint32_t src, uint16_t sport, uint32_t dst,
                          uint16_t dport, const void *payload, uint16_t plen) {
    uint16_t ulen = (uint16_t)(8 + plen), tlen = (uint16_t)(20 + ulen);
    memset(out, 0, tlen);
    out[0] = 0x45;
    put16(out + 2, tlen);
    put16(out + 4, 0x1234);
    out[8] = 1;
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

static void deliver(uint32_t src, uint16_t sport, uint32_t dst, uint16_t dport,
                    const void *payload, uint16_t plen) {
    uint16_t len = build_udp(pkt, src, sport, dst, dport, payload, plen);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, len, PBUF_POOL);
    if (p == NULL)
        return;
    p->if_idx = netif_get_index(&nif);
    pbuf_take(p, pkt, len);
    if (nif.input(p, &nif) != ERR_OK)
        pbuf_free(p);
}

struct sent {
    uint32_t src, dst;
    uint16_t sport, dport, plen;
    uint8_t ttl, netif;
    const uint8_t *payload;
};

static bool parse_udp(const struct frame *f, struct sent *s) {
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
    s->ttl = d[8];
    s->netif = f->netif;
    s->sport = get16(d + 20);
    s->dport = get16(d + 22);
    s->plen = (uint16_t)(ulen - 8);
    s->payload = d + 28;
    return true;
}

static uint8_t cap[16384];
static size_t cap_len;

static void capture(void) {
    struct frame f;
    struct sent s;
    cap_len = 0;
    while (wire_pop(&f)) {
        if (!parse_udp(&f, &s) || s.sport != 5353 || s.dport != 5353 || s.plen < 12)
            continue;
        if (cap_len + s.plen <= sizeof cap) {
            memcpy(cap + cap_len, s.payload, s.plen);
            cap_len += s.plen;
        }
    }
}

static bool has_bytes(const void *pat, size_t n) {
    for (size_t i = 0; i + n <= cap_len; i++)
        if (memcmp(cap + i, pat, n) == 0)
            return true;
    return false;
}

static uint16_t put_name(uint8_t *o, const char *dotted) {
    uint16_t n = 0;
    while (*dotted != '\0') {
        const char *dot = strchr(dotted, '.');
        size_t len = dot != NULL ? (size_t)(dot - dotted) : strlen(dotted);
        o[n++] = (uint8_t)len;
        memcpy(o + n, dotted, len);
        n = (uint16_t)(n + len);
        dotted += len + (dot != NULL ? 1 : 0);
    }
    o[n++] = 0;
    return n;
}

static bool has_question(const char *dotted, uint16_t type) {
    uint8_t pat[300];
    uint16_t n = put_name(pat, dotted);
    put16(pat + n, type);
    put16(pat + n + 2, 1);
    return has_bytes(pat, (size_t)n + 4);
}

/* ---- crafted responses --------------------------------------------------- */

struct rec {
    const char *name;
    uint16_t type;
    uint32_t ttl;
    const uint8_t *rdata;
    uint16_t rdlen;
};

static uint8_t resp[1500];

static uint16_t build_response(uint8_t *out, const struct rec *recs, unsigned count) {
    memset(out, 0, 12);
    put16(out + 2, 0x8400);
    put16(out + 6, (uint16_t)count);
    uint16_t n = 12;
    for (unsigned i = 0; i < count; i++) {
        n = (uint16_t)(n + put_name(out + n, recs[i].name));
        put16(out + n, recs[i].type);
        put16(out + n + 2, 0x8001);
        put32(out + n + 4, recs[i].ttl);
        put16(out + n + 8, recs[i].rdlen);
        if (recs[i].rdlen != 0)
            memcpy(out + n + 10, recs[i].rdata, recs[i].rdlen);
        n = (uint16_t)(n + 10 + recs[i].rdlen);
    }
    return n;
}

static void deliver_records(const struct rec *recs, unsigned count) {
    wire_clear();
    memset(resp, 0, sizeof resp);
    uint16_t n = build_response(resp, recs, count);
    deliver(PEER, 5353, MDNS_GROUP, 5353, resp, n);
}

static uint16_t ptr_rdata(uint8_t *o, const char *instance, const char *type) {
    char dotted[300];
    snprintf(dotted, sizeof dotted, "%s.%s._tcp.local", instance, type);
    return put_name(o, dotted);
}

static uint16_t srv_rdata(uint8_t *o, uint16_t port, const char *host) {
    memset(o, 0, 6);
    put16(o + 4, port);
    char dotted[150];
    snprintf(dotted, sizeof dotted, "%s.local", host);
    return (uint16_t)(6 + put_name(o + 6, dotted));
}

static uint16_t bad_domain_rdata(uint8_t *o, const char *dotted) { return put_name(o, dotted); }

static uint8_t rd[512];
static uint8_t rd2[512], rd3[512];

static const uint8_t GOOD_TXT[] = {3, 'v', '=', '1'};

static uint16_t begin_response(uint8_t *out, uint16_t answers) {
    memset(out, 0, 12);
    put16(out + 2, 0x8400);
    put16(out + 6, answers);
    return 12;
}

/* Append one RR header and avail rdata bytes; rdlen may exceed avail. */
static uint16_t put_rr(uint8_t *out, uint16_t n, const char *name, uint16_t type,
                       uint32_t ttl, uint16_t rdlen, const uint8_t *rdata, uint16_t avail) {
    n = (uint16_t)(n + put_name(out + n, name));
    put16(out + n, type);
    put16(out + n + 2, 0x8001);
    put32(out + n + 4, ttl);
    put16(out + n + 8, rdlen);
    if (avail != 0)
        memcpy(out + n + 10, rdata, avail);
    return (uint16_t)(n + 10 + avail);
}

static void deliver_raw(const uint8_t *payload, uint16_t len) {
    wire_clear();
    deliver(PEER, 5353, MDNS_GROUP, 5353, payload, len);
}

static void seed_demo(void) {
    uint16_t pn = ptr_rdata(rd, "demo", "_http");
    uint16_t sn = srv_rdata(rd2, 8080, "badge");
    static const uint8_t addr[4] = {10, 0, 0, 1};
    struct rec recs[4] = {
        {"_http._tcp.local", 12, 120, rd, pn},
        {"demo._http._tcp.local", 33, 120, rd2, sn},
        {"demo._http._tcp.local", 16, 120, GOOD_TXT, sizeof GOOD_TXT},
        {"badge.local", 1, 120, addr, 4},
    };
    deliver_records(recs, 4);
}

static int demo_intact(const zn_mdns_browse_snapshot_t *snap, uint32_t seq) {
    return snap->sequence == seq && snap->count == 1 && snap->overflow == 0 &&
           strcmp(snap->entries[0].instance, "demo") == 0 &&
           strcmp(snap->entries[0].host, "badge") == 0 &&
           snap->entries[0].port == 8080 && snap->entries[0].has_srv &&
           snap->entries[0].has_txt &&
           snap->entries[0].txt_len == sizeof GOOD_TXT &&
           memcmp(snap->entries[0].txt, GOOD_TXT, sizeof GOOD_TXT) == 0 &&
           snap->entries[0].has_a && snap->entries[0].address == HOST;
}

static uint32_t malformed_count(void) { return mdns_search_malformed_count(); }
static unsigned active_searches(void) { return mdns_search_active_count(); }

/* ---- setup --------------------------------------------------------------- */

static zn_mdns_browse_t mb;
static unsigned nsig;
static uint32_t sig_flags;
static uint16_t sig_index;
static uint32_t sig_generation;
static int32_t base_heap, base_pool, base_igmp;
static uint8_t NIF, PLAIN, NOIP;
static uint32_t sequence = 1;
static uint32_t ident_vm_epoch = 1;

static void record(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    nsig++;
    sig_flags |= flags;
    sig_index = index;
    sig_generation = generation;
}

static void clear_sig(void) {
    nsig = 0;
    sig_flags = 0;
    sig_index = 0;
    sig_generation = 0;
}

static zn_identity_t ident(unsigned index, uint32_t iface) {
    zn_identity_t id = {.vm_epoch = ident_vm_epoch, .generation = 3, .interface_epoch = iface,
                        .sequence = sequence++, .index = (uint16_t)index, .slot = 2,
                        .reserved = 0};
    return id;
}

static unsigned udp_pcb_count(void) {
    unsigned n = 0;
    for (struct udp_pcb *p = udp_pcbs; p != NULL; p = p->next)
        n++;
    return n;
}

static uint8_t use_of(struct netif *n, uint32_t group) {
    ip4_addr_t a;
    ip4_addr_set_u32(&a, group);
    struct igmp_group *g = igmp_lookfor_group(n, &a);
    return g != NULL ? g->use : 0;
}

static bool timeout_has_arg(void *arg) {
    for (struct sys_timeo *t = *sys_timeouts_get_next_timeout(); t != NULL; t = t->next)
        if (t->arg == arg)
            return true;
    return false;
}

#define DEFAULT_HOST "zeniba-test"

static void start(const char *name) {
    static bool ready;
    current = name;
    clear_sig();
    if (!ready) {
        lwip_init();
        mdns_resp_init();
        ip4_addr_t a, m, g;
        IP4_ADDR(&m, 255, 255, 255, 0);
        IP4_ADDR(&g, 0, 0, 0, 0);
        IP4_ADDR(&a, 10, 0, 0, 1);
        netif_add(&nif, &a, &m, &g, NULL, igmp_init_netif, ip4_input);
        IP4_ADDR(&a, 10, 1, 0, 1);
        netif_add(&plainif, &a, &m, &g, NULL, plain_init_netif, ip4_input);
        IP4_ADDR(&a, 0, 0, 0, 0);
        netif_add(&noipif, &a, &m, &g, NULL, plain_init_netif, ip4_input);
        netif_set_default(&nif);
        netif_set_up(&plainif);
        netif_set_link_up(&plainif);
        NIF = netif_get_index(&nif);
        PLAIN = netif_get_index(&plainif);
        NOIP = netif_get_index(&noipif);
        ready = true;
    }
    netif_set_up(&nif);
    netif_set_link_up(&nif);
    advance(20);
    wire_clear();
    base_heap = live_heap;
    base_pool = live_pool;
    base_igmp = live_igmp;
    mdns_resp_add_netif(&nif, DEFAULT_HOST);
    advance(4000);
    zn_mdns_browse_init(&mb, record, NULL);
    wire_clear();
    clear_sig();
}

static bool balanced(void) {
    if (live_heap != base_heap || live_pool != base_pool || live_igmp != base_igmp ||
        live_pbuf_pool != 0) {
        printf("     live heap %d (start %d), pool %d (start %d), igmp %d (start %d), "
               "pbuf pool %d\n",
               live_heap, base_heap, live_pool, base_pool, live_igmp, base_igmp,
               live_pbuf_pool);
        return false;
    }
    return true;
}

static bool browse_empty(void) {
    for (uint8_t i = 0; i < ZN_MDNS_BROWSE_MAX; i++) {
        if (mb.browses[i].used || mb.browses[i].ptr_req != -1)
            return false;
    }
    return true;
}

static bool done(void) {
    if (!browse_empty() || mb.timer_armed || timeout_has_arg(&mb) || active_searches() != 0) {
        printf("     module still holds state (timer %u, timeout %d, searches %u)\n",
               mb.timer_armed, timeout_has_arg(&mb), active_searches());
        return false;
    }
    sys_untimeout(mdns_multicast_timeout_reset_ipv4, &nif);
    sys_untimeout(mdns_multicast_probe_timeout_reset_ipv4, &nif);
    sys_untimeout(mdns_multicast_timeout_25ttl_reset_ipv4, &nif);
    sys_untimeout(mdns_send_multicast_msg_delayed_ipv4, &nif);
    sys_untimeout(mdns_send_unicast_msg_delayed_ipv4, &nif);
    if (mdns_resp_netif_active(&nif))
        mdns_resp_remove_netif(&nif);
    advance(2000);
    wire_clear();
    if (!balanced())
        return false;
    printf("ok   %s\n", current);
    return true;
}

static zn_status_t begin(const zn_identity_t *id, uint32_t epoch, const char *type) {
    return zn_mdns_browse_start(&mb, id, epoch, NIF, type);
}

/* ---- cases --------------------------------------------------------------- */

static void case_silent(void) {
    start("nothing is browsed until a caller asks");
    CHECK(mb.stats.started == 0);
    CHECK(udp_pcb_count() == 1);
    CHECK(use_of(&nif, MDNS_GROUP) == 1);
    CHECK(!mb.timer_armed && !timeout_has_arg(&mb));
    advance(3000);
    capture();
    CHECK(cap_len == 0);
    CHECK(done());
}

static const char *const BAD_TYPE[] = {"", "http", "_", "_-a", "_a-", "_Http", "_a.b", "_a b",
    "_0123456789abcde"};

static void case_validation(void) {
    start("types, arguments and stale identities are refused");
    zn_identity_t a = ident(1, 7), r = ident(2, 7);
    r.reserved = 1;
    CHECK(zn_mdns_browse_init(NULL, record, NULL) == ZN_STATUS_INVALID);
    zn_mdns_browse_t tmp;
    CHECK(zn_mdns_browse_init(&tmp, NULL, NULL) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_browse_start(NULL, &a, 7, NIF, "_http") == ZN_STATUS_INVALID);
    CHECK(zn_mdns_browse_start(&mb, NULL, 7, NIF, "_http") == ZN_STATUS_INVALID);
    CHECK(zn_mdns_browse_start(&mb, &r, 7, NIF, "_http") == ZN_STATUS_INVALID);
    CHECK(zn_mdns_browse_start(&mb, &a, 7, NIF, NULL) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_browse_start(&mb, &a, 7, 0, "_http") == ZN_STATUS_INVALID);
    CHECK(zn_mdns_browse_start(&mb, &a, 7, 99, "_http") == ZN_STATUS_INVALID);
    CHECK(zn_mdns_browse_start(&mb, &a, 7, NOIP, "_http") == ZN_STATUS_INVALID);
    for (unsigned i = 0; i < sizeof BAD_TYPE / sizeof *BAD_TYPE; i++)
        CHECK(begin(&a, 7, BAD_TYPE[i]) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_browse_start(&mb, &a, 8, NIF, "_http") == ZN_STATUS_STALE);
    CHECK(!mb.timer_armed && browse_empty());
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    CHECK(mb.timer_armed && timeout_has_arg(&mb));
    CHECK(active_searches() == 1);
    CHECK(zn_mdns_browse_cancel(&mb, NULL) == ZN_STATUS_INVALID);
    zn_identity_t other = ident(3, 7);
    CHECK(zn_mdns_browse_cancel(&mb, &other) == ZN_STATUS_STALE);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(active_searches() == 0);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_STALE);
    zn_identity_t stale = ident(4, 6);
    CHECK(zn_mdns_browse_start(&mb, &stale, 7, NIF, "_http") == ZN_STATUS_STALE);
    CHECK(begin(&a, 7, "_abcdefghijklmn") == ZN_STATUS_OK);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_one_packet(void) {
    start("a browse collects PTR, SRV, TXT and A from one packet");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    capture();
    CHECK(has_question("_http._tcp.local", 12));
    uint16_t pn = ptr_rdata(rd, "demo", "_http");
    uint16_t sn = srv_rdata(rd2, 8080, "badge");
    static const uint8_t txt[] = {6, 'p', 'a', 't', 'h', '=', '/', 3, 'v', '=', '1'};
    static const uint8_t addr[4] = {10, 0, 0, 1};
    struct rec recs[4] = {
        {"_http._tcp.local", 12, 120, rd, pn},
        {"demo._http._tcp.local", 33, 120, rd2, sn},
        {"demo._http._tcp.local", 16, 120, txt, sizeof txt},
        {"badge.local", 1, 120, addr, 4},
    };
    clear_sig();
    deliver_records(recs, 4);
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && snap.sequence > 0 && snap.overflow == 0);
    CHECK(strcmp(snap.entries[0].instance, "demo") == 0);
    CHECK(strcmp(snap.entries[0].host, "badge") == 0);
    CHECK(snap.entries[0].port == 8080);
    CHECK(snap.entries[0].has_srv && snap.entries[0].has_txt && snap.entries[0].has_a);
    CHECK(snap.entries[0].txt_len == sizeof txt &&
          memcmp(snap.entries[0].txt, txt, sizeof txt) == 0);
    CHECK(snap.entries[0].address == HOST);
    CHECK((sig_flags & ZN_MDNS_BROWSE_SIGNAL_ADDED) != 0);
    CHECK((sig_flags & ZN_MDNS_BROWSE_SIGNAL_CHANGED) != 0);
    CHECK(sig_index == 1);
    zn_mdns_browse_info_t info;
    CHECK(zn_mdns_browse_info(&mb, &a, &info) == ZN_STATUS_OK);
    CHECK(info.count == 1 && info.sequence == snap.sequence && info.state == 1);
    zn_mdns_browse_result_t one;
    CHECK(zn_mdns_browse_get(&mb, &a, 0, &one) == ZN_STATUS_OK);
    CHECK(strcmp(one.instance, "demo") == 0 && one.port == 8080 && one.address == HOST);
    CHECK(zn_mdns_browse_get(&mb, &a, 1, &one) == ZN_STATUS_INVALID);
    capture();
    CHECK(has_question("demo._http._tcp.local", 255));
    CHECK(has_question("badge.local", 1));
    CHECK(udp_pcb_count() == 1 && use_of(&nif, MDNS_GROUP) == 1);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_split_duplicates(void) {
    start("repeated answers update in place and only changed data bumps the sequence");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    uint16_t pn = ptr_rdata(rd, "demo", "_http");
    uint16_t sn = srv_rdata(rd2, 8080, "badge");
    static const uint8_t txt[] = {6, 'p', 'a', 't', 'h', '=', '/', 3, 'v', '=', '1'};
    static const uint8_t addr[4] = {10, 0, 0, 1};
    struct rec r = {"_http._tcp.local", 12, 120, rd, pn};
    clear_sig();
    deliver_records(&r, 1);
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && !snap.entries[0].has_srv && !snap.entries[0].has_txt &&
          !snap.entries[0].has_a);
    uint32_t seq0 = snap.sequence;
    deliver_records(&r, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.sequence == seq0 && snap.count == 1 && mb.stats.added == 1);
    clear_sig();
    struct rec s = {"demo._http._tcp.local", 33, 120, rd2, sn};
    deliver_records(&s, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.entries[0].has_srv && snap.entries[0].port == 8080 &&
          strcmp(snap.entries[0].host, "badge") == 0);
    uint32_t seq1 = snap.sequence;
    CHECK(seq1 > seq0);
    deliver_records(&s, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.sequence == seq1 && snap.count == 1);
    struct rec t = {"demo._http._tcp.local", 16, 120, txt, sizeof txt};
    deliver_records(&t, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.entries[0].has_txt && snap.entries[0].txt_len == sizeof txt);
    uint32_t seq2 = snap.sequence;
    deliver_records(&t, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.sequence == seq2 && snap.count == 1);
    struct rec ar = {"badge.local", 1, 120, addr, 4};
    deliver_records(&ar, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.entries[0].has_a && snap.entries[0].address == HOST);
    uint32_t seq3 = snap.sequence;
    deliver_records(&ar, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.sequence == seq3 && snap.count == 1);
    /* Changed TXT, port and address each update the one entry. */
    static const uint8_t txt2[] = {3, 'v', '=', '2'};
    struct rec t2 = {"demo._http._tcp.local", 16, 120, txt2, sizeof txt2};
    clear_sig();
    deliver_records(&t2, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.sequence > seq3 && snap.entries[0].txt_len == sizeof txt2);
    CHECK((sig_flags & ZN_MDNS_BROWSE_SIGNAL_CHANGED) != 0);
    uint32_t seq4 = snap.sequence;
    uint8_t rd_srv[64];
    uint16_t sn2 = srv_rdata(rd_srv, 9090, "badge");
    struct rec s2 = {"demo._http._tcp.local", 33, 120, rd_srv, sn2};
    deliver_records(&s2, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.sequence > seq4 && snap.entries[0].port == 9090 && snap.count == 1);
    uint32_t seq5 = snap.sequence;
    static const uint8_t addr2[4] = {10, 0, 0, 7};
    struct rec ar2 = {"badge.local", 1, 120, addr2, 4};
    deliver_records(&ar2, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.sequence > seq5 && snap.entries[0].address == A(10, 0, 0, 7));
    CHECK(snap.count == 1 && mb.stats.added == 1);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_txt_boundary(void) {
    start("a 63-byte TXT item is accepted and 64 is rejected");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    uint16_t pn = ptr_rdata(rd, "demo", "_http");
    struct rec p = {"_http._tcp.local", 12, 120, rd, pn};
    deliver_records(&p, 1);
    uint8_t item63[64], item64[65];
    item63[0] = 63;
    memcpy(item63 + 1, "123456789=", 10);
    memset(item63 + 11, 'v', 53);
    item64[0] = 64;
    memcpy(item64 + 1, "123456789=", 10);
    memset(item64 + 11, 'v', 54);
    struct rec t63 = {"demo._http._tcp.local", 16, 120, item63, sizeof item63};
    deliver_records(&t63, 1);
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.entries[0].has_txt && snap.entries[0].txt_len == sizeof item63 &&
          memcmp(snap.entries[0].txt, item63, sizeof item63) == 0);
    uint32_t seq = snap.sequence;
    struct rec t64 = {"demo._http._tcp.local", 16, 120, item64, sizeof item64};
    clear_sig();
    deliver_records(&t64, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.sequence == seq && snap.entries[0].txt_len == sizeof item63);
    CHECK(mb.stats.malformed >= 1);
    uint8_t big[153];
    uint16_t pos = 0;
    for (unsigned i = 0; i < 3; i++) {
        big[pos++] = 50;
        big[pos++] = (uint8_t)('a' + i);
        big[pos++] = '=';
        memset(big + pos, 'x', 48);
        pos = (uint16_t)(pos + 48);
    }
    struct rec tbig = {"demo._http._tcp.local", 16, 120, big, sizeof big};
    deliver_records(&tbig, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.entries[0].txt_len == sizeof item63 &&
          memcmp(snap.entries[0].txt, item63, sizeof item63) == 0);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_expiry(void) {
    start("TTL expiry and goodbye remove entries");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    uint16_t pn = ptr_rdata(rd, "demo", "_http");
    uint16_t sn = srv_rdata(rd2, 8080, "badge");
    static const uint8_t txt[] = {3, 'v', '=', '1'};
    static const uint8_t addr[4] = {10, 0, 0, 1};
    struct rec recs[4] = {
        {"_http._tcp.local", 12, 2, rd, pn},
        {"demo._http._tcp.local", 33, 2, rd2, sn},
        {"demo._http._tcp.local", 16, 2, txt, sizeof txt},
        {"badge.local", 1, 2, addr, 4},
    };
    clear_sig();
    deliver_records(recs, 4);
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && snap.entries[0].has_srv && snap.entries[0].has_txt &&
          snap.entries[0].has_a);
    advance(1100);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1);
    clear_sig();
    advance(1100);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 0);
    CHECK((sig_flags & ZN_MDNS_BROWSE_SIGNAL_REMOVED) != 0);
    CHECK(mb.stats.removed == 1);
    /* Per-record expiry clears the record; PTR lives until its own TTL. */
    struct rec long_recs[4] = {
        {"_http._tcp.local", 12, 10, rd, pn},
        {"demo._http._tcp.local", 33, 1, rd2, sn},
        {"demo._http._tcp.local", 16, 1, txt, sizeof txt},
        {"badge.local", 1, 1, addr, 4},
    };
    deliver_records(long_recs, 4);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && snap.entries[0].has_srv && snap.entries[0].has_a);
    advance(1100);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && !snap.entries[0].has_srv && !snap.entries[0].has_txt &&
          !snap.entries[0].has_a && snap.entries[0].host[0] == '\0');
    /* TTL 0 goodbye of PTR removes the entry at once. */
    struct rec goodbye = {"_http._tcp.local", 12, 0, rd, pn};
    clear_sig();
    deliver_records(&goodbye, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 0 && (sig_flags & ZN_MDNS_BROWSE_SIGNAL_REMOVED) != 0);
    /* TTL 0 goodbye of SRV clears SRV and A and keeps the PTR entry. */
    deliver_records(long_recs, 4);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.entries[0].has_srv && snap.entries[0].has_a);
    struct rec srv_goodbye = {"demo._http._tcp.local", 33, 0, rd2, sn};
    deliver_records(&srv_goodbye, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && !snap.entries[0].has_srv && !snap.entries[0].has_a);
    /* TTL 0 goodbye of A clears only A. */
    struct rec keep_recs[3] = {
        {"_http._tcp.local", 12, 10, rd, pn},
        {"demo._http._tcp.local", 33, 10, rd2, sn},
        {"badge.local", 1, 10, addr, 4},
    };
    deliver_records(keep_recs, 3);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.entries[0].has_srv && snap.entries[0].has_a);
    struct rec a_goodbye = {"badge.local", 1, 0, addr, 4};
    deliver_records(&a_goodbye, 1);
    CHECK(!mb.browses[0].entries[0].has_a);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && snap.entries[0].has_srv && !snap.entries[0].has_a &&
          strcmp(snap.entries[0].host, "badge") == 0);
    /* A and TXT expire on their own while PTR and SRV stay. */
    struct rec independent[4] = {
        {"_http._tcp.local", 12, 10, rd, pn},
        {"demo._http._tcp.local", 33, 10, rd2, sn},
        {"demo._http._tcp.local", 16, 1, txt, sizeof txt},
        {"badge.local", 1, 1, addr, 4},
    };
    deliver_records(independent, 4);
    advance(1100);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && snap.entries[0].has_srv && !snap.entries[0].has_txt &&
          !snap.entries[0].has_a && snap.entries[0].port == 8080);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_table_full(void) {
    start("a full instance table refuses new instances without overwriting");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    uint8_t rda[1024];
    struct rec nine[ZN_MDNS_BROWSE_ENTRIES + 1u];
    char names[ZN_MDNS_BROWSE_ENTRIES + 1u][16];
    for (unsigned i = 0; i < ZN_MDNS_BROWSE_ENTRIES + 1u; i++) {
        snprintf(names[i], sizeof names[i], "inst%u", i);
        uint16_t pn = ptr_rdata(rda + i * 64, names[i], "_http");
        nine[i] = (struct rec){"_http._tcp.local", 12, 120, rda + i * 64, pn};
    }
    clear_sig();
    deliver_records(nine, ZN_MDNS_BROWSE_ENTRIES + 1u);
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == ZN_MDNS_BROWSE_ENTRIES);
    CHECK(snap.overflow == 1 && mb.stats.overflow == 1);
    CHECK((sig_flags & ZN_MDNS_BROWSE_SIGNAL_OVERFLOW) != 0);
    for (unsigned i = 0; i < ZN_MDNS_BROWSE_ENTRIES; i++)
        CHECK(strcmp(snap.entries[i].instance, names[i]) == 0);
    uint32_t seq = snap.sequence;
    deliver_records(nine, ZN_MDNS_BROWSE_ENTRIES);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.sequence == seq && snap.count == ZN_MDNS_BROWSE_ENTRIES &&
          snap.overflow == 1);
    /* A goodbye frees a slot and the next PTR fills it. */
    struct rec gb = {"_http._tcp.local", 12, 0, rda + 3 * 64, nine[3].rdlen};
    deliver_records(&gb, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == ZN_MDNS_BROWSE_ENTRIES - 1);
    struct rec last = nine[ZN_MDNS_BROWSE_ENTRIES];
    deliver_records(&last, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == ZN_MDNS_BROWSE_ENTRIES && snap.overflow == 1);
    int found = 0;
    for (unsigned i = 0; i < snap.count; i++)
        if (strcmp(snap.entries[i].instance, names[ZN_MDNS_BROWSE_ENTRIES]) == 0)
            found = 1;
    CHECK(found);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_malformed(void) {
    start("malformed and oversized records are ignored");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    uint16_t pn = ptr_rdata(rd, "demo", "_http");
    uint16_t sn = srv_rdata(rd2, 8080, "badge");
    static const uint8_t txt[] = {3, 'v', '=', '1'};
    static const uint8_t addr[4] = {10, 0, 0, 1};
    struct rec good[4] = {
        {"_http._tcp.local", 12, 120, rd, pn},
        {"demo._http._tcp.local", 33, 120, rd2, sn},
        {"demo._http._tcp.local", 16, 120, txt, sizeof txt},
        {"badge.local", 1, 120, addr, 4},
    };
    deliver_records(good, 4);
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    uint32_t seq = snap.sequence;
    uint32_t bad0 = mb.stats.malformed;
    uint8_t badrd[128];
    uint16_t bn = bad_domain_rdata(badrd, "_http._tcp.local");
    struct rec bad_ptr = {"_http._tcp.local", 12, 120, badrd, bn};
    deliver_records(&bad_ptr, 1);
    char dotted[128];
    snprintf(dotted, sizeof dotted, "x._wrong._tcp.local");
    bn = bad_domain_rdata(badrd, dotted);
    struct rec wrong_ptr = {"_http._tcp.local", 12, 120, badrd, bn};
    deliver_records(&wrong_ptr, 1);
    uint16_t sz = srv_rdata(badrd, 0, "badge");
    struct rec srv0 = {"demo._http._tcp.local", 33, 120, badrd, sz};
    deliver_records(&srv0, 1);
    bn = bad_domain_rdata(badrd, "demo._http._tcp.local");
    struct rec srv_trunc = {"demo._http._tcp.local", 33, 120, badrd, 3};
    deliver_records(&srv_trunc, 1);
    uint16_t bad_sn = srv_rdata(badrd, 8080, "-bad");
    struct rec srv_badhost = {"demo._http._tcp.local", 33, 120, badrd, bad_sn};
    deliver_records(&srv_badhost, 1);
    uint8_t item64[65];
    item64[0] = 64;
    memset(item64 + 1, 'a', 64);
    struct rec txt_big = {"demo._http._tcp.local", 16, 120, item64, sizeof item64};
    deliver_records(&txt_big, 1);
    static const uint8_t five[] = {2, 'a', '1', 2, 'b', '1', 2, 'c', '1',
                                   2, 'd', '1', 2, 'e', '1'};
    struct rec txt_five = {"demo._http._tcp.local", 16, 120, five, sizeof five};
    deliver_records(&txt_five, 1);
    static const uint8_t bad_addr[4] = {99, 0, 0, 1};
    struct rec a_trunc = {"badge.local", 1, 120, bad_addr, 3};
    deliver_records(&a_trunc, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.sequence == seq && snap.count == 1);
    CHECK(snap.entries[0].has_srv && snap.entries[0].port == 8080 &&
          strcmp(snap.entries[0].host, "badge") == 0);
    CHECK(snap.entries[0].has_txt && snap.entries[0].txt_len == sizeof txt);
    CHECK(snap.entries[0].has_a && snap.entries[0].address == HOST);
    CHECK(mb.stats.malformed > bad0);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_cancel_timer(void) {
    start("cancel stops searches and leaves no timer");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    uint16_t pn = ptr_rdata(rd, "demo", "_http");
    uint16_t sn = srv_rdata(rd2, 8080, "badge");
    static const uint8_t txt[] = {3, 'v', '=', '1'};
    static const uint8_t addr[4] = {10, 0, 0, 1};
    struct rec recs[4] = {
        {"_http._tcp.local", 12, 120, rd, pn},
        {"demo._http._tcp.local", 33, 120, rd2, sn},
        {"demo._http._tcp.local", 16, 120, txt, sizeof txt},
        {"badge.local", 1, 120, addr, 4},
    };
    deliver_records(recs, 4);
    CHECK(mb.timer_armed && timeout_has_arg(&mb));
    CHECK(active_searches() == 3);
    uint32_t added_seq = 0;
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    added_seq = snap.sequence;
    clear_sig();
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(!mb.timer_armed && !timeout_has_arg(&mb));
    CHECK(active_searches() == 0);
    CHECK((sig_flags & ZN_MDNS_BROWSE_SIGNAL_CANCELLED) != 0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_STALE);
    zn_mdns_browse_info_t info;
    CHECK(zn_mdns_browse_info(&mb, &a, &info) == ZN_STATUS_STALE);
    zn_mdns_browse_result_t res;
    CHECK(zn_mdns_browse_get(&mb, &a, 0, &res) == ZN_STATUS_STALE);
    unsigned n0 = nsig;
    uint32_t mal0 = mb.stats.malformed;
    uint32_t added0 = mb.stats.added;
    /* Advance past every timer and inject answers again: nothing wakes up. */
    advance(5000);
    deliver_records(recs, 4);
    advance(2000);
    CHECK(nsig == n0 && mb.stats.malformed == mal0 && mb.stats.added == added0);
    CHECK(!mb.timer_armed && !timeout_has_arg(&mb) && active_searches() == 0);
    capture();
    CHECK(cap_len == 0);
    /* The same owner can register again after cancel. */
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
    (void)added_seq;
}

static void case_epoch_address(void) {
    start("interface epoch and address changes invalidate every result");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    uint16_t pn = ptr_rdata(rd, "demo", "_http");
    uint16_t sn = srv_rdata(rd2, 8080, "badge");
    struct rec recs[2] = {
        {"_http._tcp.local", 12, 120, rd, pn},
        {"demo._http._tcp.local", 33, 120, rd2, sn},
    };
    deliver_records(recs, 2);
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK && snap.count == 1);
    clear_sig();
    CHECK(zn_mdns_browse_interface(&mb, 8) == 1);
    CHECK((sig_flags & ZN_MDNS_BROWSE_SIGNAL_INVALIDATED) != 0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_STALE);
    CHECK(!mb.timer_armed && !timeout_has_arg(&mb));
    CHECK(zn_mdns_browse_interface(&mb, 8) == 0);
    a.interface_epoch = 8;
    /* A browse of the new epoch works, and the same epoch does not remove it. */
    CHECK(begin(&a, 8, "_http") == ZN_STATUS_OK);
    CHECK(zn_mdns_browse_interface(&mb, 8) == 0);
    deliver_records(recs, 2);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK && snap.count == 1);
    /* Change the netif address: each entry point and the timer invalidate. */
    ip4_addr_t na;
    ip4_addr_set_u32(&na, HOST);
    ip4_addr_set_u32(&na, OTHER_HOST);
    netif_set_ipaddr(&nif, &na);
    clear_sig();
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_STALE);
    CHECK((sig_flags & ZN_MDNS_BROWSE_SIGNAL_INVALIDATED) != 0);
    CHECK(!mb.timer_armed && !timeout_has_arg(&mb));
    CHECK(mb.stats.invalidated >= 2);
    advance(3000);
    deliver_records(recs, 2);
    ip4_addr_set_u32(&na, HOST);
    netif_set_ipaddr(&nif, &na);
    netif_set_up(&nif);
    netif_set_link_up(&nif);
    advance(20);
    wire_clear();
    CHECK(begin(&a, 8, "_http") == ZN_STATUS_OK);
    deliver_records(recs, 2);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK && snap.count == 1);
    /* The timer path also notices an address change without an API call. */
    ip4_addr_set_u32(&na, OTHER_HOST);
    netif_set_ipaddr(&nif, &na);
    advance(1100);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_STALE);
    CHECK(!mb.timer_armed && !timeout_has_arg(&mb));
    ip4_addr_set_u32(&na, HOST);
    netif_set_ipaddr(&nif, &na);
    netif_set_up(&nif);
    netif_set_link_up(&nif);
    advance(20);
    wire_clear();
    CHECK(done());
}

static void case_owner_reset(void) {
    start("owner cancel, VM reset and re-registration clean up");
    zn_identity_t a = ident(1, 7), b = ident(2, 7);
    ident_vm_epoch = 1;
    zn_identity_t old = ident(3, 7);
    ident_vm_epoch = 2;
    zn_identity_t keep = ident(4, 7);
    CHECK(begin(&old, 7, "_http") == ZN_STATUS_OK);
    CHECK(begin(&keep, 7, "_http") == ZN_STATUS_OK);
    CHECK(active_searches() == 2);
    uint16_t pn = ptr_rdata(rd, "demo", "_http");
    struct rec p = {"_http._tcp.local", 12, 120, rd, pn};
    deliver_records(&p, 1);
    CHECK(active_searches() == 4);
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &old, &snap) == ZN_STATUS_OK && snap.count == 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &keep, &snap) == ZN_STATUS_OK && snap.count == 1);
    CHECK(zn_mdns_browse_reset(&mb, 2) == 1);
    CHECK(active_searches() == 2);
    CHECK(zn_mdns_browse_snapshot(&mb, &old, &snap) == ZN_STATUS_STALE);
    CHECK(zn_mdns_browse_snapshot(&mb, &keep, &snap) == ZN_STATUS_OK && snap.count == 1);
    CHECK(zn_mdns_browse_cancel(&mb, &keep) == ZN_STATUS_OK);
    CHECK(!mb.timer_armed && !timeout_has_arg(&mb) && active_searches() == 0);
    CHECK(zn_mdns_browse_reset(&mb, 3) == 0);
    /* Re-registration after release uses the same identity fields. */
    CHECK(begin(&b, 7, "_http") == ZN_STATUS_OK);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    CHECK(zn_mdns_browse_cancel(&mb, &b) == ZN_STATUS_OK);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    ident_vm_epoch = 1;
    CHECK(done());
}

static void case_concurrent(void) {
    start("concurrent browses keep separate results and respect the limit");
    zn_identity_t a = ident(1, 7), b = ident(2, 7), c = ident(3, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_BUSY);
    CHECK(begin(&b, 7, "_http") == ZN_STATUS_OK);
    CHECK(begin(&c, 7, "_http") == ZN_STATUS_NO_SPACE);
    uint16_t pn = ptr_rdata(rd, "demo", "_http");
    uint16_t sn = srv_rdata(rd2, 8080, "badge");
    static const uint8_t txt[] = {3, 'v', '=', '1'};
    static const uint8_t addr[4] = {10, 0, 0, 1};
    struct rec recs[4] = {
        {"_http._tcp.local", 12, 120, rd, pn},
        {"demo._http._tcp.local", 33, 120, rd2, sn},
        {"demo._http._tcp.local", 16, 120, txt, sizeof txt},
        {"badge.local", 1, 120, addr, 4},
    };
    deliver_records(recs, 4);
    zn_mdns_browse_snapshot_t sa, sb;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &sa) == ZN_STATUS_OK);
    CHECK(zn_mdns_browse_snapshot(&mb, &b, &sb) == ZN_STATUS_OK);
    CHECK(sa.count == 1 && sb.count == 1);
    CHECK(strcmp(sa.entries[0].instance, "demo") == 0 &&
          strcmp(sb.entries[0].instance, "demo") == 0);
    CHECK(sa.entries[0].port == 8080 && sb.entries[0].port == 8080);
    CHECK(sa.entries[0].address == HOST && sb.entries[0].address == HOST);
    CHECK(sa.sequence == sb.sequence);
    uint32_t seqb = sb.sequence;
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &sa) == ZN_STATUS_STALE);
    CHECK(zn_mdns_browse_snapshot(&mb, &b, &sb) == ZN_STATUS_OK);
    CHECK(sb.sequence == seqb && sb.count == 1);
    CHECK(begin(&c, 7, "_http") == ZN_STATUS_OK);
    uint16_t pn2 = ptr_rdata(rd3, "other", "_http");
    struct rec p2 = {"_http._tcp.local", 12, 120, rd3, pn2};
    deliver_records(&p2, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &b, &sb) == ZN_STATUS_OK);
    CHECK(sb.count == 2);
    zn_mdns_browse_snapshot_t sc;
    CHECK(zn_mdns_browse_snapshot(&mb, &c, &sc) == ZN_STATUS_OK);
    CHECK(sc.count == 1 && strcmp(sc.entries[0].instance, "other") == 0);
    /* A browse for another type does not match the _http answers. */
    CHECK(zn_mdns_browse_cancel(&mb, &c) == ZN_STATUS_OK);
    CHECK(begin(&c, 7, "_ipp") == ZN_STATUS_OK);
    deliver_records(&p2, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &c, &sc) == ZN_STATUS_OK);
    CHECK(sc.count == 0);
    CHECK(zn_mdns_browse_cancel(&mb, &b) == ZN_STATUS_OK);
    CHECK(zn_mdns_browse_cancel(&mb, &c) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_case_insensitive(void) {
    start("DNS-SD names match without regard to case");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    uint16_t pn = ptr_rdata(rd, "Demo", "_http");
    struct rec p1 = {"_http._tcp.local", 12, 120, rd, pn};
    deliver_records(&p1, 1);
    uint16_t pn2 = ptr_rdata(rd, "demo", "_http");
    struct rec p2 = {"_http._tcp.local", 12, 120, rd, pn2};
    deliver_records(&p2, 1);
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && strcmp(snap.entries[0].instance, "Demo") == 0);
    uint32_t seq = snap.sequence;
    uint16_t sn = srv_rdata(rd2, 8080, "Badge");
    struct rec s = {"demo._http._tcp.local", 33, 120, rd2, sn};
    deliver_records(&s, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && snap.sequence > seq);
    seq = snap.sequence;
    struct rec t = {"DEMO._HTTP._TCP.LOCAL", 16, 120, GOOD_TXT, sizeof GOOD_TXT};
    deliver_records(&t, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(snap.count == 1 && snap.sequence > seq && snap.entries[0].has_txt);
    static const uint8_t addr[4] = {10, 0, 0, 1};
    struct rec ar = {"BADGE.LOCAL", 1, 120, addr, 4};
    deliver_records(&ar, 1);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(strcmp(snap.entries[0].instance, "Demo") == 0);
    CHECK(strcmp(snap.entries[0].host, "Badge") == 0);
    CHECK(snap.entries[0].port == 8080 && snap.entries[0].has_srv &&
          snap.entries[0].has_txt && snap.entries[0].has_a &&
          snap.entries[0].address == HOST);
    CHECK(mb.stats.added == 1);
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_compression_loop(void) {
    start("a compression loop in a PTR rdata name is ignored");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    seed_demo();
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, snap.sequence));
    uint32_t seq = snap.sequence, mal0 = mb.stats.malformed, lm0 = malformed_count();
    uint8_t raw[512];
    static const uint8_t looprd[2] = {0xc0, 0x28};
    uint16_t n = begin_response(raw, 1);
    n = put_rr(raw, n, "_http._tcp.local", 12, 120, 300, looprd, sizeof looprd);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 1);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    n = begin_response(raw, 1);
    n = put_rr(raw, n, "_http._tcp.local", 12, 120, 2, looprd, sizeof looprd);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 2);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_ptr_out_of_range(void) {
    start("a compression pointer outside the packet is ignored");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    seed_demo();
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, snap.sequence));
    uint32_t seq = snap.sequence, mal0 = mb.stats.malformed, lm0 = malformed_count();
    uint8_t raw[512];
    static const uint8_t bad[2] = {0xc0, 0xff};
    uint16_t n = begin_response(raw, 1);
    n = put_rr(raw, n, "_http._tcp.local", 12, 120, 2, bad, sizeof bad);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 1);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_label_too_long(void) {
    start("a DNS-SD label longer than 63 bytes is ignored");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    seed_demo();
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, snap.sequence));
    uint32_t seq = snap.sequence, mal0 = mb.stats.malformed, lm0 = malformed_count();
    uint8_t raw[512], badlabel[66];
    badlabel[0] = 64;
    memset(badlabel + 1, 'a', 64);
    badlabel[65] = 0;
    uint16_t n = begin_response(raw, 1);
    n = put_rr(raw, n, "_http._tcp.local", 12, 120, sizeof badlabel, badlabel,
               sizeof badlabel);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 1);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_name_too_long(void) {
    start("a DNS-SD name longer than 255 bytes is ignored");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    seed_demo();
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, snap.sequence));
    uint32_t seq = snap.sequence, mal0 = mb.stats.malformed, lm0 = malformed_count();
    uint8_t raw[512], bigname[257];
    uint16_t pos = 0;
    for (unsigned i = 0; i < 4; i++) {
        bigname[pos++] = 63;
        memset(bigname + pos, (uint8_t)('a' + i), 63);
        pos = (uint16_t)(pos + 63);
    }
    bigname[pos++] = 0;
    uint16_t n = begin_response(raw, 1);
    n = put_rr(raw, n, "_http._tcp.local", 12, 120, sizeof bigname, bigname,
               sizeof bigname);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 1);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_truncated_header(void) {
    start("a truncated mDNS header is ignored");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    seed_demo();
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, snap.sequence));
    uint32_t seq = snap.sequence, mal0 = mb.stats.malformed, lm0 = malformed_count();
    static const uint8_t shortpkt[8] = {0, 0, 0x84, 0, 0, 0, 0, 0};
    deliver_raw(shortpkt, sizeof shortpkt);
    CHECK(malformed_count() == lm0 + 1);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_header_counts(void) {
    start("header counts larger than the packet are ignored");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    seed_demo();
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, snap.sequence));
    uint32_t seq = snap.sequence, mal0 = mb.stats.malformed, lm0 = malformed_count();
    uint8_t raw[64];
    uint16_t n = begin_response(raw, 2);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 1);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_ptr_srv_past_end(void) {
    start("PTR and SRV records whose rd_length runs past the packet end are rejected");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    seed_demo();
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, snap.sequence));
    uint32_t seq = snap.sequence, mal0 = mb.stats.malformed, lm0 = malformed_count();
    uint8_t raw[512];
    static const uint8_t shortptr[3] = {1, 'a', 0};
    uint16_t n = begin_response(raw, 1);
    n = put_rr(raw, n, "_http._tcp.local", 12, 120, 20, shortptr, sizeof shortptr);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 1);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    static const uint8_t shortsrv[4] = {0, 0, 0x1f, 0x90};
    n = begin_response(raw, 1);
    n = put_rr(raw, n, "demo._http._tcp.local", 33, 120, 20, shortsrv, sizeof shortsrv);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 2);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_a_txt_past_end(void) {
    start("A and TXT records whose rd_length runs past the packet end are rejected");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    seed_demo();
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, snap.sequence));
    uint32_t seq = snap.sequence, mal0 = mb.stats.malformed, lm0 = malformed_count();
    uint8_t raw[512];
    /* A claims 4 rdata bytes; only 2 bytes are in the packet. */
    static const uint8_t shorta[2] = {11, 0};
    uint16_t n = begin_response(raw, 1);
    n = put_rr(raw, n, "badge.local", 1, 120, 4, shorta, sizeof shorta);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 1);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    /* TXT claims 10 rdata bytes; only 4 are in the packet. */
    n = begin_response(raw, 1);
    n = put_rr(raw, n, "demo._http._tcp.local", 16, 120, 10, GOOD_TXT, sizeof GOOD_TXT);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 2);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_srv_short_bad_name(void) {
    start("an SRV record shorter than 6 bytes with a bad name is ignored");
    zn_identity_t a = ident(1, 7);
    CHECK(begin(&a, 7, "_http") == ZN_STATUS_OK);
    seed_demo();
    zn_mdns_browse_snapshot_t snap;
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, snap.sequence));
    uint32_t seq = snap.sequence, mal0 = mb.stats.malformed, lm0 = malformed_count();
    uint8_t raw[512];
    /* rd_length 2; bytes at rd_offset + 6 point out of range. */
    uint8_t short_bad[8] = {0, 0, 0, 0, 0, 0, 0xc0, 0xff};
    uint16_t n = begin_response(raw, 1);
    n = put_rr(raw, n, "demo._http._tcp.local", 33, 120, 2, short_bad, sizeof short_bad);
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 1);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    /* rd_length 2; bytes at rd_offset + 6 are a valid trailing name. */
    uint8_t short_valid[19];
    memset(short_valid, 0, 6);
    uint16_t hn = put_name(short_valid + 6, "badge.local");
    CHECK(hn == 13);
    n = begin_response(raw, 1);
    n = put_rr(raw, n, "demo._http._tcp.local", 33, 120, 2, short_valid,
               (uint16_t)(6 + hn));
    deliver_raw(raw, n);
    CHECK(malformed_count() == lm0 + 2);
    CHECK(mb.stats.malformed == mal0);
    CHECK(zn_mdns_browse_snapshot(&mb, &a, &snap) == ZN_STATUS_OK);
    CHECK(demo_intact(&snap, seq));
    CHECK(zn_mdns_browse_cancel(&mb, &a) == ZN_STATUS_OK);
    CHECK(done());
}

struct test_case {
    const char *name;
    void (*fn)(void);
};

static const struct test_case CASES[] = {
    {"nothing is browsed until a caller asks", case_silent},
    {"types, arguments and stale identities are refused", case_validation},
    {"a browse collects PTR, SRV, TXT and A from one packet", case_one_packet},
    {"repeated answers update in place and only changed data bumps the sequence",
     case_split_duplicates},
    {"a 63-byte TXT item is accepted and 64 is rejected", case_txt_boundary},
    {"TTL expiry and goodbye remove entries", case_expiry},
    {"a full instance table refuses new instances without overwriting", case_table_full},
    {"malformed and oversized records are ignored", case_malformed},
    {"cancel stops searches and leaves no timer", case_cancel_timer},
    {"interface epoch and address changes invalidate every result", case_epoch_address},
    {"owner cancel, VM reset and re-registration clean up", case_owner_reset},
    {"concurrent browses keep separate results and respect the limit", case_concurrent},
    {"DNS-SD names match without regard to case", case_case_insensitive},
    {"a compression loop in a PTR rdata name is ignored", case_compression_loop},
    {"a compression pointer outside the packet is ignored", case_ptr_out_of_range},
    {"a DNS-SD label longer than 63 bytes is ignored", case_label_too_long},
    {"a DNS-SD name longer than 255 bytes is ignored", case_name_too_long},
    {"a truncated mDNS header is ignored", case_truncated_header},
    {"header counts larger than the packet are ignored", case_header_counts},
    {"PTR and SRV records whose rd_length runs past the packet end are rejected",
     case_ptr_srv_past_end},
    {"A and TXT records whose rd_length runs past the packet end are rejected",
     case_a_txt_past_end},
    {"an SRV record shorter than 6 bytes with a bad name is ignored", case_srv_short_bad_name},
};

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("mdns browse host tests: lwIP %s\n", LWIP_VERSION_STRING);
    unsigned ran = 0;
    for (unsigned i = 0; i < sizeof CASES / sizeof *CASES; i++) {
        if (argc < 2 || strcmp(argv[1], CASES[i].name) == 0) {
            CASES[i].fn();
            ran++;
        }
    }
    if (argc > 1 && ran == 0) {
        printf("FAIL unknown case: %s\n", argv[1]);
        return 1;
    }
    if (failures != 0) {
        printf("mdns browse host tests: %d failed\n", failures);
        return 1;
    }
    printf("mdns browse host tests: ok\n");
    return 0;
}

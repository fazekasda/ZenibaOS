/* N74: host tests for firmware/net/mdns_publish.c over the pinned raw lwIP
 * core with IGMP and the real lwIP mDNS responder.
 *
 * The fakes follow the N53 harness: a clock only the test advances; an
 * IP-layer netif whose output goes to one wire queue the test reads with its
 * own parser; mem_malloc, mem_calloc and memp_malloc wrapped at link time so
 * a case can fail chosen allocations and every case checks that heap and
 * pool blocks balance. mDNS queries and conflicting responses are built here
 * and handed to the netif as a driver would; what the responder sent is read
 * back from the wire. Nothing in this file calls the code under test to
 * decide what the wire should show.
 *
 * "The port" in these cases is what the MicroPython port does when the
 * interface comes up: mdns_resp_init once and mdns_resp_add_netif with the
 * system host name. The module under test must work on top of that and must
 * not start a second responder.
 *
 * All addresses and names are synthetic. Each case prints "ok   <name>" or
 * "FAIL <name>: <reason>"; the run ends with "mdns publish host tests: ok".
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
#include "lwip/timeouts.h"
#include "lwip/udp.h"

#include "mdns_publish.h"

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

static uint32_t alloc_calls, fail_at, alloc_refused;
static memp_t fail_type = MEMP_MAX;
static int32_t live_heap, live_pool, live_pbuf_pool, live_igmp;

/* fail_at counts allocations of fail_type only (MEMP_MAX: every one). */
static bool alloc_fails(memp_t type) {
    if (fail_type != MEMP_MAX && type != fail_type)
        return false;
    alloc_calls++;
    if (fail_at != 0 && alloc_calls == fail_at) {
        alloc_refused++;
        return true;
    }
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

/* mem_calloc calls mem_malloc inside mem.c, where the wrap does not reach;
 * the mDNS responder allocates with it. */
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

#define WIRE_SLOTS 32
#define FRAME_MAX 1600
struct frame {
    uint16_t len;
    uint8_t netif;
    uint8_t data[FRAME_MAX];
};
static struct netif nif, plainif, tmpif;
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

static uint16_t get16(const uint8_t *b) { return (uint16_t)(b[0] << 8 | b[1]); }

#define A(a, b, c, d) ((uint32_t)(a) | (uint32_t)(b) << 8 | (uint32_t)(c) << 16 | (uint32_t)(d) << 24)
static const uint32_t HOST = A(10, 0, 0, 1);
static const uint32_t PEER = A(10, 0, 0, 2);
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

static void deliver_on(struct netif *n, uint32_t src, uint16_t sport, uint32_t dst,
                       uint16_t dport, const void *payload, uint16_t plen) {
    uint16_t len = build_udp(pkt, src, sport, dst, dport, payload, plen);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, len, PBUF_POOL);
    if (p == NULL)
        return;
    p->if_idx = netif_get_index(n);
    pbuf_take(p, pkt, len);
    if (n->input(p, n) != ERR_OK)
        pbuf_free(p);
}

static void deliver(uint32_t src, uint16_t sport, uint32_t dst, uint16_t dport,
                    const void *payload, uint16_t plen) {
    deliver_on(&nif, src, sport, dst, dport, payload, plen);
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

static void wire_clear(void) { wire_head = wire_count = 0; }

/* ---- DNS helpers --------------------------------------------------------- */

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

static uint16_t dns_query(uint8_t *out, const char *dotted, uint16_t type) {
    memset(out, 0, 12);
    put16(out + 4, 1);
    uint16_t n = (uint16_t)(12 + put_name(out + 12, dotted));
    put16(out + n, type);
    put16(out + n + 2, 1);
    return (uint16_t)(n + 4);
}

/* A response with one answer, as a peer that claims the name would send. */
static uint16_t dns_answer(uint8_t *out, const char *dotted, uint16_t type, const uint8_t *rdata,
                           uint16_t rlen) {
    memset(out, 0, 12);
    put16(out + 2, 0x8400);
    put16(out + 6, 1);
    uint16_t n = (uint16_t)(12 + put_name(out + 12, dotted));
    put16(out + n, type);
    put16(out + n + 2, 0x8001);
    out[n + 7] = 120;
    put16(out + n + 8, rlen);
    memcpy(out + n + 10, rdata, rlen);
    return (uint16_t)(n + 10 + rlen);
}

static uint8_t cap[16384];
static size_t cap_len;

/* Moves the payload of every mDNS frame on the wire into cap. */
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

/* The DNS label s: its length byte and its text. */
static bool has_label(const char *s) {
    uint8_t buf[80];
    size_t n = strlen(s);
    buf[0] = (uint8_t)n;
    memcpy(buf + 1, s, n);
    return has_bytes(buf, n + 1);
}

static uint8_t qbuf[160];

/* Sends one question from the peer, lets the responder answer (it answers a
 * record at most once a second) and captures what was sent. */
static void ask(const char *dotted, uint16_t type) {
    uint16_t n = dns_query(qbuf, dotted, type);
    wire_clear();
    deliver(PEER, 5353, MDNS_GROUP, 5353, qbuf, n);
    advance(1200);
    capture();
}

static bool host_answers(const char *label) {
    char dotted[80];
    snprintf(dotted, sizeof dotted, "%s.local", label);
    ask(dotted, 1);
    static const uint8_t addr[4] = {10, 0, 0, 1};
    return has_label(label) && has_bytes(addr, 4);
}

static bool service_listed(const char *instance) {
    ask("_http._tcp.local", 12);
    return has_label(instance);
}

/* A peer sends a truncated question; lwIP holds it for a 400-500 ms timer. */
static void inject_tc_question(const char *dotted) {
    memset(qbuf, 0, 12);
    put16(qbuf + 2, 0x0200);
    put16(qbuf + 4, 1);
    uint16_t n = (uint16_t)(12 + put_name(qbuf + 12, dotted));
    put16(qbuf + n, 1);
    put16(qbuf + n + 2, 1);
    n = (uint16_t)(n + 4);
    wire_clear();
    deliver(PEER, 5353, MDNS_GROUP, 5353, qbuf, n);
}

struct pending_timer {
    struct sys_timeo *entry;
    sys_timeout_handler handler;
    void *arg;
};

/* Injects a truncated question and returns the lwIP timeout entry it armed. */
static struct pending_timer inject_pending_question(const char *dotted) {
    struct sys_timeo *before[64];
    unsigned n = 0;
    for (struct sys_timeo *t = *sys_timeouts_get_next_timeout(); t != NULL; t = t->next) {
        if (n == sizeof before / sizeof *before)
            break;
        before[n++] = t;
    }
    inject_tc_question(dotted);
    for (struct sys_timeo *t = *sys_timeouts_get_next_timeout(); t != NULL; t = t->next) {
        bool old = false;
        for (unsigned i = 0; i < n; i++)
            if (before[i] == t)
                old = true;
        if (!old)
            return (struct pending_timer){t, t->h, t->arg};
    }
    return (struct pending_timer){0};
}

/* A canceled timer is unlinked from the lwIP timeout list. */
static bool timer_gone(struct pending_timer timer) {
    if (timer.entry == NULL)
        return false;
    for (struct sys_timeo *t = *sys_timeouts_get_next_timeout(); t != NULL; t = t->next)
        if (t->h == timer.handler && t->arg == timer.arg)
            return false;
    return true;
}
/* A peer answers with a record under dotted: a conflict while we probe. */
static void inject_conflict(const char *dotted) {
    static const uint8_t addr[4] = {10, 0, 0, 9};
    uint16_t n = dns_answer(qbuf, dotted, 1, addr, 4);
    deliver(PEER, 5353, MDNS_GROUP, 5353, qbuf, n);
}

/* ---- setup -------------------------------------------------------------- */

static zn_mdns_t md;
static unsigned nsig;
static uint32_t sig_flags;
static uint16_t sig_index;
static int32_t base_heap, base_pool, base_igmp;
static uint8_t NIF, PLAIN;
static uint32_t sequence = 1;

static void record(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)generation;
    nsig++;
    sig_flags |= flags;
    sig_index = index;
}

static zn_identity_t ident(uint16_t index, uint32_t iface) {
    zn_identity_t id = {.vm_epoch = 1, .generation = 3, .interface_epoch = iface,
                        .sequence = sequence++, .index = index, .slot = 2, .reserved = 0};
    return id;
}

static zn_tcp_listen_info_t listener(uint16_t port) {
    zn_tcp_listen_info_t i;
    memset(&i, 0, sizeof i);
    i.state = ZN_TCP_LISTEN_OPEN;
    i.port = port;
    i.address = HOST;
    i.status = ZN_STATUS_OK;
    return i;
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

#define DEFAULT_HOST "zeniba-test"

/* port_adds: the port has added the netif under the default host name. */
static void start(const char *name, bool port_adds) {
    static bool ready;
    current = name;
    fail_at = 0;
    fail_type = MEMP_MAX;
    alloc_calls = 0;
    nsig = 0;
    sig_flags = 0;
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
        netif_set_default(&nif);
        netif_set_up(&plainif);
        netif_set_link_up(&plainif);
        NIF = netif_get_index(&nif);
        PLAIN = netif_get_index(&plainif);
        ready = true;
    }
    netif_set_up(&nif);
    netif_set_link_up(&nif);
    advance(20);
    wire_clear();
    base_heap = live_heap;
    base_pool = live_pool;
    base_igmp = live_igmp;
    if (port_adds) {
        mdns_resp_add_netif(&nif, DEFAULT_HOST);
        advance(4000); /* probing and announcing */
    }
    zn_mdns_init(&md, DEFAULT_HOST, record, NULL);
    wire_clear();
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

static bool md_empty(void) {
    return !md.service.used && md.service.lwip_slot == -1 && !md.host.owned && !md.host.added;
}

/* Ends a case: nothing is registered by this module, the port's netif goes
 * away and every block is back. */
static bool done(void) {
    fail_at = 0;
    fail_type = MEMP_MAX;
    if (!md_empty()) {
        printf("     module still holds state\n");
        return false;
    }
    /* The port removes its own netif. lwIP leaves its reply timers armed, the
     * longest for 30 s, and they would use the freed state, so cancel them
     * as remove_responder of the module does. */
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

static zn_status_t advertise(const zn_identity_t *id, uint32_t epoch, const char *instance,
                             const char *type, const uint8_t *txt, uint32_t txt_len) {
    zn_tcp_listen_info_t l = listener(8080);
    return zn_mdns_advertise(&md, id, epoch, NIF, &l, instance, type, txt, txt_len);
}

static const uint8_t TXT2[] = {6, 'p', 'a', 't', 'h', '=', '/', 3, 'v', '=', '1'};

/* ---- cases -------------------------------------------------------------- */

static void case_silent(void) {
    start("nothing is published until a caller asks", true);
    unsigned pcbs = udp_pcb_count();
    advance(5000);
    capture();
    CHECK(!has_label("_http") && !has_label("_tcp"));
    CHECK(md_empty() && md.stats.advertised == 0);
    CHECK(host_answers(DEFAULT_HOST));
    CHECK(!service_listed("demo"));
    CHECK(udp_pcb_count() == pcbs && use_of(&nif, MDNS_GROUP) == 1);
    CHECK(nsig == 0);
    CHECK(done());
}

static void case_advertise(void) {
    start("a service for a live listener is announced and withdrawn", true);
    unsigned pcbs = udp_pcb_count();
    zn_identity_t a = ident(1, 7);
    CHECK(advertise(&a, 7, "demo", "_http", TXT2, sizeof TXT2) == ZN_STATUS_OK);
    zn_mdns_info_t info;
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK);
    CHECK(info.service_state == ZN_MDNS_PROBING && info.host_state == ZN_MDNS_FREE);
    CHECK(info.port == 8080 && strcmp(info.instance, "demo") == 0);
    advance(4000);
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK && info.service_state == ZN_MDNS_ACTIVE);
    CHECK((sig_flags & ZN_MDNS_SIGNAL_ACTIVE) != 0 && sig_index == 1);
    ask("_http._tcp.local", 12);
    static const uint8_t srv[] = {0, 0, 0, 0, 0x1f, 0x90};
    CHECK(has_label("demo") && has_label("_http") && has_label("_tcp"));
    CHECK(has_bytes(srv, sizeof srv));
    CHECK(has_label("path=/") && has_label("v=1"));
    /* The responder, its UDP PCB and its group join are the port's own. */
    CHECK(udp_pcb_count() == pcbs && use_of(&nif, MDNS_GROUP) == 1);
    CHECK(md.stats.added_netif == 0 && !md.host.added);
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(!service_listed("demo"));
    CHECK(mdns_resp_netif_active(&nif) && host_answers(DEFAULT_HOST));
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_STALE);
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_STALE);
    CHECK(done());
}

static void case_empty_txt(void) {
    start("an empty TXT is announced and a maximal one is accepted", true);
    zn_identity_t a = ident(1, 7);
    CHECK(advertise(&a, 7, "plain", "_http", NULL, 0) == ZN_STATUS_OK);
    CHECK(service_listed("plain"));
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    uint8_t big[128];
    uint32_t n = 0;
    for (unsigned i = 0; i < 4; i++) {
        big[n++] = 31;
        big[n++] = (uint8_t)('a' + i);
        big[n++] = '=';
        memset(big + n, 'x', 29);
        n += 29;
    }
    CHECK(n == 128);
    CHECK(advertise(&a, 7, "big", "_http", big, n) == ZN_STATUS_OK);
    CHECK(service_listed("big"));
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_adds_netif(void) {
    start("a netif the port did not add is added and removed again", false);
    zn_identity_t a = ident(1, 7);
    CHECK(!mdns_resp_netif_active(&nif));
    CHECK(advertise(&a, 7, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    CHECK(mdns_resp_netif_active(&nif) && md.host.added && md.stats.added_netif == 1);
    advance(4000);
    CHECK(host_answers(DEFAULT_HOST) && service_listed("demo"));
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(!mdns_resp_netif_active(&nif) && md.stats.removed_netif == 1);
    /* The same through a host name alone. */
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "solo") == ZN_STATUS_OK);
    CHECK(mdns_resp_netif_active(&nif));
    advance(4000);
    CHECK(host_answers("solo"));
    CHECK(zn_mdns_release(&md, &a) == 1);
    CHECK(!mdns_resp_netif_active(&nif) && md.stats.removed_netif == 2);
    CHECK(use_of(&nif, MDNS_GROUP) == 0);
    CHECK(done());
}

static const char *const BAD_INSTANCE[] = {"", ".", "a.b", " a", "a ", "a\x01z", "a\x7f",
    "caf\xc3\xa9", "0123456789012345678901234567890123456789012345678901234567890"};
static const char *const BAD_TYPE[] = {"", "http", "_", "_-a", "_a-", "_Http", "_a.b", "_a b",
    "_0123456789abcde"};

static void case_txt_boundary(void) {
    start("a 63-byte TXT item is published intact and 64 is rejected", true);
    zn_identity_t a = ident(1, 7);
    uint8_t item63[64], item64[65];
    item63[0] = 63;
    memcpy(item63 + 1, "123456789=", 10);
    memset(item63 + 11, 'v', 53);
    item64[0] = 64;
    memcpy(item64 + 1, "123456789=", 10);
    memset(item64 + 11, 'v', 54);
    CHECK(advertise(&a, 7, "demo", "_http", item63, sizeof item63) == ZN_STATUS_OK);
    CHECK(service_listed("demo"));
    CHECK(has_bytes(item63, sizeof item63));
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(advertise(&a, 7, "demo", "_http", item64, sizeof item64) == ZN_STATUS_INVALID);
    CHECK(md_empty());
    CHECK(done());
}

static void case_pending_timer(void) {
    start("a pending question timer is removed on release", false);
    zn_identity_t a = ident(1, 7);
    CHECK(advertise(&a, 7, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    advance(4000);
    CHECK(service_listed("demo"));
    struct pending_timer t = inject_pending_question("demo._http._tcp.local");
    CHECK(t.entry != NULL);
    CHECK(zn_mdns_release(&md, &a) == 1);
    CHECK(timer_gone(t));
    advance(1000);
    CHECK(md_empty() && !mdns_resp_netif_active(&nif));
    CHECK(balanced());

    /* Service withdrawal leaves the host name, but drops the pending timer. */
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "badge") == ZN_STATUS_OK);
    CHECK(advertise(&a, 7, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    advance(4000);
    t = inject_pending_question("demo._http._tcp.local");
    CHECK(t.entry != NULL);
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(timer_gone(t));
    advance(1000);
    CHECK(mdns_resp_netif_active(&nif));
    CHECK(timer_gone(t));
    CHECK(zn_mdns_release(&md, &a) == 1);
    advance(1000);
    CHECK(md_empty() && !mdns_resp_netif_active(&nif));
    CHECK(balanced());

    /* An interface epoch change drops both registrations and the timer. */
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "badge") == ZN_STATUS_OK);
    CHECK(advertise(&a, 7, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    advance(4000);
    t = inject_pending_question("badge.local");
    CHECK(t.entry != NULL);
    CHECK(zn_mdns_interface(&md, 8) == 2);
    CHECK(timer_gone(t));
    advance(1000);
    CHECK(md_empty() && !mdns_resp_netif_active(&nif));
    CHECK(timer_gone(t));
    CHECK(balanced());

    /* Releasing the host name alone drops the timer too. */
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "badge") == ZN_STATUS_OK);
    advance(4000);
    t = inject_pending_question("badge.local");
    CHECK(t.entry != NULL);
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, NULL) == ZN_STATUS_OK);
    CHECK(timer_gone(t));
    advance(1000);
    CHECK(md_empty() && !mdns_resp_netif_active(&nif));
    CHECK(timer_gone(t));
    CHECK(balanced());

    /* A VM reset drops both registrations and the timer. */
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "badge") == ZN_STATUS_OK);
    CHECK(advertise(&a, 7, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    advance(4000);
    t = inject_pending_question("demo._http._tcp.local");
    CHECK(t.entry != NULL);
    CHECK(zn_mdns_reset(&md, 2) == 2);
    CHECK(timer_gone(t));
    advance(1000);
    CHECK(md_empty() && !mdns_resp_netif_active(&nif));
    CHECK(timer_gone(t));
    CHECK(balanced());
    CHECK(done());
}

static void case_validation(void) {
    start("names, types and TXT are validated and bounded", true);
    zn_identity_t a = ident(1, 7);
    for (unsigned i = 0; i < sizeof BAD_INSTANCE / sizeof *BAD_INSTANCE; i++)
        CHECK(advertise(&a, 7, BAD_INSTANCE[i], "_http", NULL, 0) == ZN_STATUS_INVALID);
    for (unsigned i = 0; i < sizeof BAD_TYPE / sizeof *BAD_TYPE; i++)
        CHECK(advertise(&a, 7, "demo", BAD_TYPE[i], NULL, 0) == ZN_STATUS_INVALID);
    static const uint8_t t_zero[] = {0};
    static const uint8_t t_over[] = {5, 'a', '=', 'b'};
    static const uint8_t t_nokey[] = {3, '=', 'x', 'y'};
    static const uint8_t t_key10[] = {11, 'k', 'k', 'k', 'k', 'k', 'k', 'k', 'k', 'k', 'k', '='};
    static const uint8_t t_dup[] = {3, 'A', '=', '1', 3, 'a', '=', '2'};
    static const uint8_t t_ctl[] = {3, 'a', 1, 'b'};
    static const uint8_t t_val[] = {4, 'a', '=', 1, 'b'};
    static const uint8_t t_five[] = {2, 'a', '1', 2, 'b', '1', 2, 'c', '1', 2, 'd', '1', 2, 'e', '1'};
    static const struct { const uint8_t *p; uint32_t n; } bad[] = {
        {t_zero, sizeof t_zero}, {t_over, sizeof t_over}, {t_nokey, sizeof t_nokey},
        {t_key10, sizeof t_key10}, {t_dup, sizeof t_dup}, {t_ctl, sizeof t_ctl},
        {t_val, sizeof t_val}, {t_five, sizeof t_five}, {NULL, 3}, {TXT2, 129},
    };
    for (unsigned i = 0; i < sizeof bad / sizeof *bad; i++)
        CHECK(advertise(&a, 7, "demo", "_http", bad[i].p, bad[i].n) == ZN_STATUS_INVALID);
    CHECK(md_empty());
    /* A key alone, a key with an empty value and a 9 character key are fine. */
    static const uint8_t t_ok[] = {3, 'a', 'b', 'c', 4, 'k', 'e', 'y', '=', 11, '1', '2', '3', '4', '5',
                                   '6', '7', '8', '9', '=', 'v'};
    CHECK(advertise(&a, 7, "demo", "_a-b9", t_ok, sizeof t_ok) == ZN_STATUS_OK);
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    char name60[61], name61[62];
    memset(name60, 'n', 60);
    name60[60] = '\0';
    memset(name61, 'n', 61);
    name61[61] = '\0';
    CHECK(advertise(&a, 7, name60, "_a", NULL, 0) == ZN_STATUS_OK);
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(advertise(&a, 7, name61, "_a", NULL, 0) == ZN_STATUS_INVALID);
    CHECK(advertise(&a, 7, "demo", "_abcdefghijklmn", NULL, 0) == ZN_STATUS_OK);
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    /* Host names. */
    static const char *const bad_host[] = {"", "-a", "a-", "a.b", "a b", "caf\xc3\xa9", "a_b"};
    for (unsigned i = 0; i < sizeof bad_host / sizeof *bad_host; i++)
        CHECK(zn_mdns_hostname(&md, &a, 7, NIF, bad_host[i]) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, name61) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, name60) == ZN_STATUS_OK);
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "A-1") == ZN_STATUS_OK);
    CHECK(zn_mdns_release(&md, &a) == 1);
    CHECK(done());
}

static void case_arguments(void) {
    start("bad arguments, stale identities and dead listeners are refused", true);
    zn_identity_t a = ident(1, 7), r = ident(2, 7);
    r.reserved = 1;
    zn_tcp_listen_info_t l = listener(8080);
    CHECK(zn_mdns_advertise(NULL, &a, 7, NIF, &l, "d", "_t", NULL, 0) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_advertise(&md, NULL, 7, NIF, &l, "d", "_t", NULL, 0) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_advertise(&md, &r, 7, NIF, &l, "d", "_t", NULL, 0) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_advertise(&md, &a, 7, NIF, NULL, "d", "_t", NULL, 0) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_advertise(&md, &a, 7, NIF, &l, NULL, "_t", NULL, 0) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_advertise(&md, &a, 7, NIF, &l, "d", NULL, NULL, 0) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_advertise(&md, &a, 7, 0, &l, "d", "_t", NULL, 0) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_advertise(&md, &a, 7, 99, &l, "d", "_t", NULL, 0) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_advertise(&md, &a, 8, NIF, &l, "d", "_t", NULL, 0) == ZN_STATUS_STALE);
    CHECK(zn_mdns_hostname(&md, &a, 8, NIF, "x") == ZN_STATUS_STALE);
    zn_tcp_listen_info_t dead = l;
    dead.state = ZN_TCP_LISTEN_ENDED;
    CHECK(zn_mdns_advertise(&md, &a, 7, NIF, &dead, "d", "_t", NULL, 0) == ZN_STATUS_STALE);
    dead.state = ZN_TCP_LISTEN_FREE;
    CHECK(zn_mdns_advertise(&md, &a, 7, NIF, &dead, "d", "_t", NULL, 0) == ZN_STATUS_STALE);
    zn_tcp_listen_info_t other = l;
    other.address = PEER;
    CHECK(zn_mdns_advertise(&md, &a, 7, NIF, &other, "d", "_t", NULL, 0) == ZN_STATUS_INVALID);
    other = l;
    other.port = 0;
    CHECK(zn_mdns_advertise(&md, &a, 7, NIF, &other, "d", "_t", NULL, 0) == ZN_STATUS_INVALID);
    /* A netif without IGMP cannot join the group: lwIP refuses and nothing stays. */
    zn_tcp_listen_info_t pl = l;
    pl.address = ip4_addr_get_u32(netif_ip4_addr(&plainif));
    CHECK(zn_mdns_advertise(&md, &a, 7, PLAIN, &pl, "d", "_t", NULL, 0) == ZN_STATUS_INVALID);
    CHECK(!mdns_resp_netif_active(&plainif) && md_empty());
    CHECK(zn_mdns_withdraw(&md, NULL) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_STALE);
    CHECK(zn_mdns_release(&md, &a) == 0 && zn_mdns_interface(&md, 8) == 0);
    CHECK(zn_mdns_reset(&md, 5) == 0);
    CHECK(zn_mdns_init(NULL, "x", record, NULL) == ZN_STATUS_INVALID);
    zn_mdns_t tmp;
    CHECK(zn_mdns_init(&tmp, "-x", record, NULL) == ZN_STATUS_INVALID);
    CHECK(zn_mdns_init(&tmp, "x", NULL, NULL) == ZN_STATUS_INVALID);
    zn_mdns_init(&md, DEFAULT_HOST, record, NULL); /* register md again */
    CHECK(nsig == 0 && done());
}

static void case_hostname(void) {
    start("a host name is held by one owner and restored on release", true);
    zn_identity_t a = ident(1, 7), b = ident(2, 7);
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "badge-7") == ZN_STATUS_OK);
    zn_mdns_info_t info;
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK && info.host_state == ZN_MDNS_PROBING);
    advance(4000);
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK && info.host_state == ZN_MDNS_ACTIVE);
    CHECK(strcmp(info.host, "badge-7") == 0 && info.service_state == ZN_MDNS_FREE);
    CHECK(host_answers("badge-7"));
    CHECK(!host_answers(DEFAULT_HOST));
    CHECK(zn_mdns_hostname(&md, &b, 7, NIF, "other") == ZN_STATUS_BUSY);
    CHECK(zn_mdns_hostname(&md, &b, 7, NIF, NULL) == ZN_STATUS_STALE);
    CHECK(zn_mdns_release(&md, &b) == 0);
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "badge-8") == ZN_STATUS_OK);
    advance(4000);
    CHECK(host_answers("badge-8") && !host_answers("badge-7"));
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, NULL) == ZN_STATUS_OK);
    advance(4000);
    CHECK(host_answers(DEFAULT_HOST) && !host_answers("badge-8"));
    CHECK(mdns_resp_netif_active(&nif) && !md.host.added);
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, NULL) == ZN_STATUS_STALE);
    CHECK(zn_mdns_hostname(&md, &b, 7, NIF, "other") == ZN_STATUS_OK);
    CHECK(zn_mdns_release(&md, &b) == 1);
    CHECK(done());
}

/* Probing is in its second round 300 ms after a rename or a registration. */
static void probe_round(void) { advance(300); }

static void case_host_collision(void) {
    start("a host name conflict renames the name and probes again", true);
    zn_identity_t a = ident(1, 7);
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "badge") == ZN_STATUS_OK);
    probe_round();
    inject_conflict("badge.local");
    zn_mdns_info_t info;
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK);
    CHECK(strcmp(info.host, "badge-2") == 0 && info.host_renames == 1);
    CHECK((sig_flags & ZN_MDNS_SIGNAL_RENAMED) != 0 && md.stats.renamed == 1);
    probe_round();
    inject_conflict("badge-2.local");
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK && strcmp(info.host, "badge-3") == 0);
    advance(4000);
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK && info.host_state == ZN_MDNS_ACTIVE);
    CHECK(host_answers("badge-3") && !host_answers("badge") && !host_answers("badge-2"));
    CHECK(zn_mdns_release(&md, &a) == 1);
    advance(4000);
    /* The unowned default name is renamed the same way. */
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, NULL) == ZN_STATUS_STALE);
    zn_mdns_name_result(&nif, MDNS_PROBING_CONFLICT, 0);
    CHECK(md.host.valid && strcmp(md.host.name, DEFAULT_HOST "-2") == 0);
    advance(4000);
    CHECK(host_answers(DEFAULT_HOST "-2") && !host_answers(DEFAULT_HOST));
    CHECK(done());
}

static void case_host_exhausted(void) {
    start("a host name that keeps conflicting fails after the renames", true);
    zn_identity_t a = ident(1, 7);
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "x") == ZN_STATUS_OK);
    char name[16] = "x.local";
    for (unsigned i = 0; i <= ZN_MDNS_RENAMES; i++) {
        probe_round();
        if (i != 0)
            snprintf(name, sizeof name, "x-%u.local", i + 1);
        inject_conflict(name);
    }
    zn_mdns_info_t info;
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK);
    CHECK(info.host_state == ZN_MDNS_FAILED && info.host_renames == ZN_MDNS_RENAMES);
    CHECK(strcmp(info.host, "x-9") == 0 && md.stats.failed == 1);
    CHECK((sig_flags & ZN_MDNS_SIGNAL_FAILED) != 0);
    advance(4000);
    CHECK(!host_answers("x-9"));
    CHECK(zn_mdns_release(&md, &a) == 1);
    advance(4000);
    CHECK(host_answers(DEFAULT_HOST));
    CHECK(done());
}

static void case_service_collision(void) {
    start("a service name conflict renames the instance and probes again", true);
    zn_identity_t a = ident(1, 7);
    CHECK(advertise(&a, 7, "demo", "_http", TXT2, sizeof TXT2) == ZN_STATUS_OK);
    probe_round();
    inject_conflict("demo._http._tcp.local");
    zn_mdns_info_t info;
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK);
    CHECK(strcmp(info.instance, "demo-2") == 0 && info.service_renames == 1);
    CHECK((sig_flags & ZN_MDNS_SIGNAL_RENAMED) != 0);
    advance(4000);
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK && info.service_state == ZN_MDNS_ACTIVE);
    ask("_http._tcp.local", 12);
    CHECK(has_label("demo-2") && has_label("path=/"));
    CHECK(!has_bytes("\x04" "demo\x05_http", 11));
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_service_exhausted(void) {
    start("a service that keeps conflicting is removed and can be registered again", true);
    zn_identity_t a = ident(1, 7);
    CHECK(advertise(&a, 7, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    char name[40] = "demo._http._tcp.local";
    for (unsigned i = 0; i <= ZN_MDNS_RENAMES; i++) {
        probe_round();
        if (i != 0)
            snprintf(name, sizeof name, "demo-%u._http._tcp.local", i + 1);
        inject_conflict(name);
    }
    zn_mdns_info_t info;
    CHECK(zn_mdns_info(&md, &a, &info) == ZN_STATUS_OK);
    CHECK(info.service_state == ZN_MDNS_FAILED && md.service.lwip_slot == -1);
    CHECK((sig_flags & ZN_MDNS_SIGNAL_FAILED) != 0 && md.stats.failed == 1);
    advance(4000);
    CHECK(!service_listed("demo"));
    CHECK(advertise(&a, 7, "demo", "_http", NULL, 0) == ZN_STATUS_BUSY);
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(advertise(&a, 7, "again", "_http", NULL, 0) == ZN_STATUS_OK);
    advance(4000);
    CHECK(service_listed("again"));
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(done());
}

static void case_late_results(void) {
    start("results for nothing this table tracks are counted and ignored", true);
    zn_identity_t a = ident(1, 7);
    CHECK(advertise(&a, 7, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    unsigned late = md.stats.late;
    zn_mdns_name_result(&nif, MDNS_PROBING_CONFLICT, 5);
    zn_mdns_name_result(&nif, MDNS_PROBING_CONFLICT, 2);
    zn_mdns_name_result(&plainif, MDNS_PROBING_SUCCESSFUL, 0);
    CHECK(md.stats.late == late + 3 && md.stats.renamed == 0);
    zn_mdns_name_result(NULL, MDNS_PROBING_CONFLICT, 0);
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    unsigned renamed = md.stats.renamed;
    zn_mdns_name_result(&nif, MDNS_PROBING_CONFLICT, 1); /* the service is gone */
    CHECK(md.stats.renamed == renamed);
    CHECK(done());
}

static void case_capacity(void) {
    start("one service per table and lwIP's own limit are reported", true);
    zn_identity_t a = ident(1, 7), b = ident(2, 7);
    CHECK(advertise(&a, 7, "one", "_http", NULL, 0) == ZN_STATUS_OK);
    CHECK(advertise(&a, 7, "dup", "_http", NULL, 0) == ZN_STATUS_BUSY);
    CHECK(advertise(&b, 7, "two", "_http", NULL, 0) == ZN_STATUS_NO_SPACE);
    CHECK(zn_mdns_release(&md, &b) == 0 && md.service.used);
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(advertise(&b, 7, "two", "_http", NULL, 0) == ZN_STATUS_OK);
    CHECK(zn_mdns_withdraw(&md, &b) == ZN_STATUS_OK);
    /* Someone else holds lwIP's only service slot. */
    CHECK(mdns_resp_add_service(&nif, "zz", "_zz", DNSSD_PROTO_TCP, 1, NULL, NULL) == 0);
    CHECK(advertise(&a, 7, "one", "_http", NULL, 0) == ZN_STATUS_NO_SPACE);
    CHECK(md_empty() && mdns_resp_del_service(&nif, 0) == ERR_OK);
    CHECK(done());
}

static void case_epochs(void) {
    start("interface epoch, VM reset and release withdraw cleanly", false);
    zn_identity_t a = ident(1, 7), b = ident(2, 7);
    b.vm_epoch = 2;
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "badge") == ZN_STATUS_OK);
    CHECK(advertise(&a, 7, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    advance(4000);
    CHECK(zn_mdns_interface(&md, 7) == 0 && md.service.used);
    CHECK(zn_mdns_interface(&md, 8) == 2);
    CHECK((sig_flags & ZN_MDNS_SIGNAL_WITHDRAWN) != 0 && sig_index == 1);
    CHECK(md_empty() && !mdns_resp_netif_active(&nif));
    /* A VM reset removes the older VM's registrations only. */
    CHECK(zn_mdns_hostname(&md, &b, 7, NIF, "badge") == ZN_STATUS_OK);
    CHECK(advertise(&b, 7, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    CHECK(zn_mdns_reset(&md, 2) == 0 && md.service.used);
    CHECK(zn_mdns_reset(&md, 3) == 2 && md_empty());
    CHECK(!mdns_resp_netif_active(&nif));
    /* Release takes both of one owner. */
    CHECK(zn_mdns_hostname(&md, &a, 7, NIF, "badge") == ZN_STATUS_OK);
    CHECK(advertise(&a, 7, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    CHECK(zn_mdns_release(&md, &a) == 2 && md_empty());
    CHECK(done());
}

static void case_netif_gone(void) {
    start("a netif that is gone at withdrawal is not called", false);
    ip4_addr_t ad, m, g;
    IP4_ADDR(&ad, 10, 2, 0, 1);
    IP4_ADDR(&m, 255, 255, 255, 0);
    IP4_ADDR(&g, 0, 0, 0, 0);
    netif_add(&tmpif, &ad, &m, &g, NULL, igmp_init_netif, ip4_input);
    netif_set_up(&tmpif);
    uint8_t ti = netif_get_index(&tmpif);
    zn_identity_t a = ident(1, 7);
    zn_tcp_listen_info_t l = listener(8080);
    l.address = ip4_addr_get_u32(netif_ip4_addr(&tmpif));
    CHECK(zn_mdns_advertise(&md, &a, 7, ti, &l, "demo", "_http", NULL, 0) == ZN_STATUS_OK);
    CHECK(mdns_resp_netif_active(&tmpif));
    mdns_resp_remove_netif(&tmpif);
    netif_remove(&tmpif);
    CHECK(zn_mdns_release(&md, &a) == 1);
    CHECK(md_empty());
    wire_clear();
    CHECK(done());
}

static void case_alloc(void) {
    start("allocation failures leave nothing registered", false);
    zn_identity_t a = ident(1, 7);
    unsigned failed = 0;
    for (uint32_t k = 1; k <= 24; k++) {
        alloc_calls = 0;
        fail_at = k;
        fail_type = MEMP_MAX;
        zn_status_t st = advertise(&a, 7, "demo", "_http", TXT2, sizeof TXT2);
        bool hit = alloc_refused != 0;
        alloc_refused = 0;
        fail_at = 0;
        if (st == ZN_STATUS_OK) {
            CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
        } else {
            CHECK(st == ZN_STATUS_NO_SPACE || st == ZN_STATUS_INVALID);
            CHECK(hit && md_empty() && !mdns_resp_netif_active(&nif));
            failed++;
        }
        st = zn_mdns_hostname(&md, &a, 7, NIF, "badge");
        if (st == ZN_STATUS_OK)
            CHECK(zn_mdns_release(&md, &a) == 1);
        else
            CHECK(md_empty());
        advance(100);
        CHECK(balanced());
    }
    CHECK(failed >= 2);
    CHECK(done());
}

static void case_signal_order(void) {
    start("registrations survive a restart of the responder's probing", true);
    zn_identity_t a = ident(1, 7);
    CHECK(advertise(&a, 7, "demo", "_http", TXT2, sizeof TXT2) == ZN_STATUS_OK);
    advance(4000);
    /* An address change restarts probing; the service is announced again. */
    mdns_resp_restart(&nif);
    advance(4000);
    CHECK(service_listed("demo"));
    CHECK(zn_mdns_withdraw(&md, &a) == ZN_STATUS_OK);
    CHECK(done());
}

/* ---- model differential -------------------------------------------------- */

#define OWNERS 4

static uint32_t rnd;
static uint32_t next_rand(void) {
    rnd = rnd * 1664525u + 1013904223u;
    return rnd >> 8;
}

static zn_identity_t oid(unsigned o, uint32_t epoch) {
    zn_identity_t id = {.vm_epoch = o >= 2 ? 2u : 1u, .generation = 3, .interface_epoch = epoch,
                        .sequence = 100, .index = (uint16_t)o, .slot = 2, .reserved = 0};
    return id;
}

static void case_random(void) {
    start("random operations match a model and leave nothing behind", false);
    unsigned runs = 0, ops = 0;
    for (uint32_t seed = 1; seed <= 16; seed++) {
        rnd = seed * 7919u;
        uint32_t epoch = 7;
        int svc = -1, host = -1; /* owner index, or -1 */
        uint32_t svc_e = 0, host_e = 0;
        for (unsigned step = 0; step < 300; step++) {
            unsigned o = next_rand() % OWNERS;
            zn_identity_t id = oid(o, epoch);
            char inst[8], hn[8];
            snprintf(inst, sizeof inst, "app%u", o);
            snprintf(hn, sizeof hn, "hn%u", o);
            zn_tcp_listen_info_t l = listener((uint16_t)(9000 + o));
            ops++;
            switch (next_rand() % 9) {
            case 0: {
                zn_status_t want = svc < 0 ? ZN_STATUS_OK
                                           : (svc == (int)o && svc_e == epoch ? ZN_STATUS_BUSY
                                                                               : ZN_STATUS_NO_SPACE);
                zn_status_t got = zn_mdns_advertise(&md, &id, epoch, NIF, &l, inst, "_http", NULL, 0);
                CHECK(got == want);
                if (got == ZN_STATUS_OK) {
                    svc = (int)o;
                    svc_e = epoch;
                }
                break;
            }
            case 1: {
                zn_status_t want = svc == (int)o && svc_e == epoch ? ZN_STATUS_OK : ZN_STATUS_STALE;
                CHECK(zn_mdns_withdraw(&md, &id) == want);
                if (want == ZN_STATUS_OK)
                    svc = -1;
                break;
            }
            case 2: {
                bool mine = host == (int)o && host_e == epoch;
                zn_status_t want = host < 0 || mine ? ZN_STATUS_OK : ZN_STATUS_BUSY;
                CHECK(zn_mdns_hostname(&md, &id, epoch, NIF, hn) == want);
                if (want == ZN_STATUS_OK) {
                    host = (int)o;
                    host_e = epoch;
                }
                break;
            }
            case 3: {
                bool mine = host == (int)o && host_e == epoch;
                CHECK(zn_mdns_hostname(&md, &id, epoch, NIF, NULL) ==
                      (mine ? ZN_STATUS_OK : ZN_STATUS_STALE));
                if (mine)
                    host = -1;
                break;
            }
            case 4: {
                unsigned want = (svc == (int)o && svc_e == epoch) + (host == (int)o && host_e == epoch);
                CHECK(zn_mdns_release(&md, &id) == want);
                if (svc == (int)o && svc_e == epoch)
                    svc = -1;
                if (host == (int)o && host_e == epoch)
                    host = -1;
                break;
            }
            case 5: {
                epoch++;
                unsigned want = (svc >= 0) + (host >= 0);
                CHECK(zn_mdns_interface(&md, epoch) == want);
                svc = host = -1;
                break;
            }
            case 6: {
                uint32_t vm = 1 + next_rand() % 2;
                unsigned want = 0;
                if (svc >= 0 && (svc >= 2 ? 2u : 1u) != vm) {
                    want++;
                    svc = -1;
                }
                if (host >= 0 && (host >= 2 ? 2u : 1u) != vm) {
                    want++;
                    host = -1;
                }
                CHECK(zn_mdns_reset(&md, vm) == want);
                break;
            }
            case 7:
                advance(50 + next_rand() % 1500);
                break;
            default: {
                zn_identity_t old = oid(o, epoch - 1);
                CHECK(zn_mdns_advertise(&md, &old, epoch, NIF, &l, inst, "_http", NULL, 0) ==
                      ZN_STATUS_STALE);
                break;
            }
            }
            CHECK(md.service.used == (svc >= 0) && md.host.owned == (host >= 0));
            if (svc >= 0)
                CHECK(md.service.owner.index == (uint16_t)svc);
            if (host >= 0)
                CHECK(md.host.owner.index == (uint16_t)host);
        }
        /* What lwIP serves matches the model. */
        advance(4000);
        for (unsigned o = 0; o < OWNERS; o++) {
            char inst[8], hn[8];
            snprintf(inst, sizeof inst, "app%u", o);
            snprintf(hn, sizeof hn, "hn%u", o);
            CHECK(service_listed(inst) == (svc == (int)o));
            CHECK(host_answers(hn) == (host == (int)o));
        }
        CHECK(host_answers(DEFAULT_HOST) == (host < 0 && mdns_resp_netif_active(&nif)));
        for (unsigned o = 0; o < OWNERS; o++) {
            zn_identity_t id = oid(o, epoch);
            zn_mdns_release(&md, &id);
        }
        CHECK(md_empty() && !mdns_resp_netif_active(&nif));
        advance(100);
        CHECK(balanced());
        runs++;
    }
    printf("note differential: %u seeds, %u operations, 0 differences\n", runs, ops);
    CHECK(done());
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("mdns publish host tests: lwIP %s\n", LWIP_VERSION_STRING);
    case_silent();
    case_advertise();
    case_empty_txt();
    case_adds_netif();
    case_txt_boundary();
    case_pending_timer();
    case_validation();
    case_arguments();
    case_hostname();
    case_host_collision();
    case_host_exhausted();
    case_service_collision();
    case_service_exhausted();
    case_late_results();
    case_capacity();
    case_epochs();
    case_netif_gone();
    case_alloc();
    case_signal_order();
    case_random();
    if (failures != 0) {
        printf("mdns publish host tests: %d failed\n", failures);
        return 1;
    }
    printf("mdns publish host tests: ok\n");
    return 0;
}

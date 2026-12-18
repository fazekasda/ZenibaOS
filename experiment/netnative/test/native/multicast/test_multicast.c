/* N53: host tests for firmware/net/multicast.c and the multicast opt-in of
 * firmware/net/udp.c over the pinned raw lwIP core with IGMP and the lwIP
 * mDNS responder.
 *
 * The fakes follow the N27 harness: a clock only the test advances;
 * IP-layer netifs whose output goes to one wire queue the test reads with
 * its own parser; mem_malloc and memp_malloc wrapped at link time so a case
 * can fail chosen allocations and every case checks that heap and pool
 * blocks, pbufs included, balance. Inbound datagrams are built here with
 * checksums computed here and handed to a netif as a driver would. Group
 * use counts are read from lwIP's own igmp_group list.
 *
 * All addresses and names are synthetic. Each case prints "ok   <name>" or
 * "FAIL <name>: <reason>"; the run ends with "multicast host tests: ok".
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lwip/apps/mdns.h"
#include "lwip/igmp.h"
#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/mem.h"
#include "lwip/memp.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/timeouts.h"
#include "lwip/udp.h"

#include "multicast.h"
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
static const uint32_t SUBNET_BCAST = A(10, 0, 0, 255);
static const uint32_t G1 = A(239, 1, 2, 3);
static const uint32_t G2 = A(239, 1, 2, 4);
static const uint32_t G3 = A(224, 0, 1, 129);
static const uint32_t G4 = A(239, 255, 0, 1);
static const uint32_t G5 = A(239, 255, 0, 2);
static const uint32_t MDNS_GROUP = A(224, 0, 0, 251);
static const uint32_t ALL_SYSTEMS = A(224, 0, 0, 1);
static const uint32_t ALL_ROUTERS = A(224, 0, 0, 2);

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

/* IGMPv2 message: type 0x16 report or 0x17 leave, with its group and the IP
 * destination. lwIP sends both with the router alert option. */
struct igmp_msg {
    uint8_t type, netif;
    uint32_t group, dst;
};

static bool parse_igmp(const struct frame *f, struct igmp_msg *m) {
    const uint8_t *d = f->data;
    unsigned ihl = (unsigned)(d[0] & 0x0f) * 4u;
    if (f->len < ihl + 8 || (d[0] >> 4) != 4 || ihl < 20 || d[9] != 2 ||
        fold(sum16(d, ihl, 0)) != 0 || fold(sum16(d + ihl, 8, 0)) != 0 || d[8] != 1)
        return false;
    m->type = d[ihl];
    m->netif = f->netif;
    memcpy(&m->group, d + ihl + 4, 4);
    memcpy(&m->dst, d + 16, 4);
    return true;
}

/* Counts IGMP reports and leaves on the wire for one group and drops every
 * frame. */
static void igmp_count(uint32_t group, unsigned *reports, unsigned *leaves) {
    struct frame f;
    struct igmp_msg m;
    *reports = *leaves = 0;
    while (wire_pop(&f)) {
        if (!parse_igmp(&f, &m) || m.group != group)
            continue;
        if (m.type == 0x16 && m.dst == group)
            (*reports)++;
        if (m.type == 0x17 && m.dst == ALL_ROUTERS)
            (*leaves)++;
    }
}

static void wire_clear(void) { wire_head = wire_count = 0; }

/* lwIP's use count of group on n, 0 when it is not joined. */
static unsigned use_of(struct netif *n, uint32_t group) {
    ip4_addr_t a;
    ip4_addr_set_u32(&a, group);
    struct igmp_group *g = igmp_lookfor_group(n, &a);
    return g != NULL ? g->use : 0;
}

/* ---- signals ------------------------------------------------------------ */

static unsigned nsig;
static void record(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
    nsig++;
}

/* ---- setup -------------------------------------------------------------- */

static zn_mcast_t mc;
static zn_udp_t table;
static int32_t base_heap, base_pool, base_igmp;
static uint32_t sequence = 1;
static uint8_t NIF, PLAIN;

static zn_identity_t ident(uint16_t index, uint32_t iface) {
    zn_identity_t id = {.vm_epoch = 1, .generation = 3, .interface_epoch = iface,
                        .sequence = sequence++, .index = index, .slot = 2, .reserved = 0};
    return id;
}

static void start(const char *name) {
    static bool ready;
    current = name;
    fail_at = 0;
    fail_type = MEMP_MAX;
    alloc_calls = 0;
    nsig = 0;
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
    zn_mcast_init(&mc);
    zn_udp_init(&table, record, NULL);
    base_heap = live_heap;
    base_pool = live_pool;
    base_igmp = live_igmp;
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

static bool mcast_empty(void) {
    for (unsigned i = 0; i < ZN_MCAST_GROUPS; i++)
        if (mc.groups[i].group != 0 || mc.groups[i].refs != 0)
            return false;
    for (unsigned i = 0; i < ZN_MCAST_MEMBERS; i++)
        if (mc.members[i].used)
            return false;
    return true;
}

static void finish(void) {
    fail_at = 0;
    fail_type = MEMP_MAX;
    wire_clear();
    printf("ok   %s\n", current);
}

static zn_udp_stats_t stats_of(const zn_identity_t *id) {
    zn_udp_stats_t s;
    memset(&s, 0xee, sizeof s);
    zn_udp_stats(&table, id, &s);
    return s;
}

/* ---- cases -------------------------------------------------------------- */

static void case_shared(void) {
    start("owners share one lwIP join per group and netif");
    zn_identity_t a = ident(1, 7), b = ident(2, 7);
    unsigned r, l;
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(use_of(&nif, G1) == 1 && mc.stats.joins == 1);
    igmp_count(G1, &r, &l);
    CHECK(r == 1 && l == 0);
    CHECK(zn_mcast_join(&mc, &b, 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(use_of(&nif, G1) == 1 && mc.stats.joins == 1);
    igmp_count(G1, &r, &l);
    CHECK(r == 0);
    CHECK(zn_mcast_member(&mc, &a, NIF, G1) && zn_mcast_member(&mc, &b, NIF, G1));
    CHECK(zn_mcast_leave(&mc, &a, NIF, G1) == ZN_STATUS_OK);
    CHECK(use_of(&nif, G1) == 1 && mc.stats.leaves == 0);
    igmp_count(G1, &r, &l);
    CHECK(l == 0);
    CHECK(!zn_mcast_member(&mc, &a, NIF, G1) && zn_mcast_member(&mc, &b, NIF, G1));
    CHECK(zn_mcast_leave(&mc, &b, NIF, G1) == ZN_STATUS_OK);
    CHECK(use_of(&nif, G1) == 0 && mc.stats.leaves == 1);
    igmp_count(G1, &r, &l);
    CHECK(l == 1);
    /* Rejoin after the last leave is a new lwIP join. */
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(mc.stats.joins == 2 && use_of(&nif, G1) == 1);
    CHECK(zn_mcast_release(&mc, &a) == 1);
    CHECK(mcast_empty() && use_of(&nif, G1) == 0);
    CHECK(balanced());
    finish();
}

static void case_errors(void) {
    start("joins refuse bad groups, netifs and duplicates");
    zn_identity_t a = ident(1, 7), bad = ident(2, 7);
    bad.reserved = 1;
    CHECK(zn_mcast_join(NULL, &a, 7, NIF, G1) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, NULL, 7, NIF, G1) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, &bad, 7, NIF, G1) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, HOST) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, SUBNET_BCAST) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, 0) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, ALL_SYSTEMS) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, A(240, 0, 0, 1)) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, &a, 7, 0, G1) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, &a, 7, 200, G1) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, &a, 7, PLAIN, G1) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_join(&mc, &a, 8, NIF, G1) == ZN_STATUS_STALE);
    CHECK(mcast_empty() && use_of(&nif, G1) == 0 && mc.stats.joins == 0);
    /* The edges of 224.0.0.0/4 are groups. */
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, A(224, 0, 0, 0)) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, A(239, 255, 255, 255)) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, A(239, 255, 255, 255)) == ZN_STATUS_BUSY);
    CHECK(zn_mcast_leave(&mc, &a, NIF, G1) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_leave(&mc, &a, PLAIN, A(224, 0, 0, 0)) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_leave(&mc, NULL, NIF, G1) == ZN_STATUS_INVALID);
    CHECK(zn_mcast_release(&mc, &a) == 2);
    CHECK(zn_mcast_leave(&mc, &a, NIF, A(224, 0, 0, 0)) == ZN_STATUS_STALE);
    CHECK(zn_mcast_init(NULL) == ZN_STATUS_INVALID);
    CHECK(mcast_empty() && balanced());
    finish();
}

static void case_capacity(void) {
    start("full tables and lwIP memory refuse with nothing left");
    zn_identity_t id[ZN_MCAST_MEMBERS + 1];
    for (unsigned i = 0; i <= ZN_MCAST_MEMBERS; i++)
        id[i] = ident((uint16_t)(10 + i), 7);
    const uint32_t g[ZN_MCAST_GROUPS + 1] = {G1, G2, G3, G4, G5};
    for (unsigned i = 0; i < ZN_MCAST_GROUPS; i++)
        CHECK(zn_mcast_join(&mc, &id[0], 7, NIF, g[i]) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &id[1], 7, NIF, g[ZN_MCAST_GROUPS]) == ZN_STATUS_NO_SPACE);
    CHECK(use_of(&nif, g[ZN_MCAST_GROUPS]) == 0);
    /* Existing groups still take members until the member table is full. */
    for (unsigned i = 1; i < ZN_MCAST_MEMBERS - ZN_MCAST_GROUPS + 1; i++)
        CHECK(zn_mcast_join(&mc, &id[i], 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &id[ZN_MCAST_MEMBERS], 7, NIF, G2) == ZN_STATUS_NO_SPACE);
    CHECK(use_of(&nif, G1) == 1 && use_of(&nif, G2) == 1);
    CHECK(mc.groups[0].refs == ZN_MCAST_MEMBERS - ZN_MCAST_GROUPS + 1);
    for (unsigned i = 0; i <= ZN_MCAST_MEMBERS; i++)
        zn_mcast_release(&mc, &id[i]);
    CHECK(mcast_empty());
    for (unsigned i = 0; i <= ZN_MCAST_GROUPS; i++)
        CHECK(use_of(&nif, g[i]) == 0);
    CHECK(balanced());
    /* lwIP has no igmp_group: NO_SPACE, nothing kept, and a retry works. */
    fail_type = MEMP_IGMP_GROUP;
    alloc_calls = 0;
    fail_at = 1;
    CHECK(zn_mcast_join(&mc, &id[0], 7, NIF, G1) == ZN_STATUS_NO_SPACE);
    CHECK(alloc_refused == 1 && mcast_empty() && use_of(&nif, G1) == 0 && balanced());
    CHECK(zn_mcast_join(&mc, &id[0], 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(zn_mcast_release(&mc, &id[0]) == 1);
    /* Every allocation of a join failing in turn: OK or NO_SPACE, nothing
     * leaked either way. lwIP still joins when only the report pbuf fails. */
    fail_type = MEMP_MAX;
    unsigned ok = 0, refused = 0;
    for (uint32_t k = 1; k <= 6; k++) {
        alloc_calls = 0;
        fail_at = k;
        zn_status_t st = zn_mcast_join(&mc, &id[0], 7, NIF, G2);
        fail_at = 0;
        CHECK(st == ZN_STATUS_OK || st == ZN_STATUS_NO_SPACE);
        if (st == ZN_STATUS_OK) {
            ok++;
            CHECK(use_of(&nif, G2) == 1);
            CHECK(zn_mcast_leave(&mc, &id[0], NIF, G2) == ZN_STATUS_OK);
        } else {
            refused++;
        }
        CHECK(mcast_empty() && use_of(&nif, G2) == 0);
        wire_clear();
        CHECK(balanced());
    }
    CHECK(refused >= 1 && ok >= 1);
    finish();
}

static void case_identity(void) {
    start("only the full identity names a membership");
    zn_identity_t a = ident(1, 7);
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, G1) == ZN_STATUS_OK);
    zn_identity_t other[7];
    for (int i = 0; i < 7; i++)
        other[i] = a;
    other[0].vm_epoch++;
    other[1].generation++;
    other[2].interface_epoch++;
    other[3].sequence++;
    other[4].index++;
    other[5].slot++;
    other[6].reserved = 1;
    for (int i = 0; i < 7; i++) {
        CHECK(zn_mcast_leave(&mc, &other[i], NIF, G1) == ZN_STATUS_STALE);
        CHECK(zn_mcast_release(&mc, &other[i]) == 0);
        CHECK(!zn_mcast_member(&mc, &other[i], NIF, G1));
    }
    CHECK(use_of(&nif, G1) == 1 && zn_mcast_member(&mc, &a, NIF, G1));
    /* A reused index with a new sequence is a separate member. */
    CHECK(zn_mcast_join(&mc, &other[3], 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(mc.groups[0].refs == 2 && use_of(&nif, G1) == 1);
    CHECK(zn_mcast_leave(&mc, &a, NIF, G1) == ZN_STATUS_OK);
    CHECK(zn_mcast_leave(&mc, &a, NIF, G1) == ZN_STATUS_STALE);
    CHECK(use_of(&nif, G1) == 1);
    CHECK(zn_mcast_release(&mc, &other[3]) == 1);
    CHECK(mcast_empty() && use_of(&nif, G1) == 0 && balanced());
    finish();
}

static void case_owner_stop(void) {
    start("owner stop and VM reset leave only that owner's groups");
    zn_identity_t a = ident(1, 7), b = ident(2, 7), old = ident(3, 7);
    old.vm_epoch = 0;
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, G2) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &b, 7, NIF, G2) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &old, 7, NIF, G3) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &old, 7, NIF, G1) == ZN_STATUS_OK);
    wire_clear();
    unsigned r, l;
    CHECK(zn_mcast_release(&mc, &a) == 2);
    CHECK(use_of(&nif, G1) == 1 && use_of(&nif, G2) == 1);
    CHECK(zn_mcast_reset(&mc, 1) == 2);
    CHECK(use_of(&nif, G1) == 0 && use_of(&nif, G3) == 0 && use_of(&nif, G2) == 1);
    igmp_count(G3, &r, &l);
    CHECK(l == 1);
    CHECK(zn_mcast_reset(&mc, 1) == 0);
    CHECK(zn_mcast_member(&mc, &b, NIF, G2));
    CHECK(zn_mcast_reset(&mc, 2) == 1);
    CHECK(mcast_empty() && use_of(&nif, G2) == 0 && balanced());
    finish();
}

static void case_interface(void) {
    start("an address change leaves the old epoch's groups");
    zn_identity_t a = ident(1, 7), b = ident(2, 7);
    CHECK(zn_mcast_join(&mc, &a, 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &b, 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &b, 7, NIF, G2) == ZN_STATUS_OK);
    /* The station path reports a changed address: epoch 8. */
    ip4_addr_t na;
    IP4_ADDR(&na, 10, 0, 0, 9);
    netif_set_ipaddr(&nif, &na);
    zn_identity_t c = ident(1, 8);
    CHECK(zn_mcast_join(&mc, &c, 8, NIF, G1) == ZN_STATUS_OK);
    CHECK(use_of(&nif, G1) == 2); /* one record per epoch */
    wire_clear();
    CHECK(zn_mcast_interface(&mc, 8) == 2);
    unsigned r, l;
    igmp_count(G2, &r, &l);
    CHECK(l == 1);
    CHECK(use_of(&nif, G1) == 1 && use_of(&nif, G2) == 0);
    CHECK(zn_mcast_interface(&mc, 8) == 0);
    CHECK(zn_mcast_leave(&mc, &a, NIF, G1) == ZN_STATUS_STALE);
    CHECK(zn_mcast_release(&mc, &b) == 0);
    CHECK(zn_mcast_join(&mc, &a, 8, NIF, G1) == ZN_STATUS_STALE);
    CHECK(zn_mcast_member(&mc, &c, NIF, G1));
    CHECK(zn_mcast_leave(&mc, &c, NIF, G1) == ZN_STATUS_OK);
    CHECK(mcast_empty() && use_of(&nif, G1) == 0);
    IP4_ADDR(&na, 10, 0, 0, 1);
    netif_set_ipaddr(&nif, &na);
    CHECK(balanced());
    finish();
}

static void case_netif_gone(void) {
    start("a removed netif is not called at leave");
    ip4_addr_t a, m, g;
    IP4_ADDR(&a, 10, 2, 0, 1);
    IP4_ADDR(&m, 255, 255, 255, 0);
    IP4_ADDR(&g, 0, 0, 0, 0);
    CHECK(netif_add(&tmpif, &a, &m, &g, NULL, igmp_init_netif, ip4_input) != NULL);
    netif_set_up(&tmpif);
    uint8_t idx = netif_get_index(&tmpif);
    zn_identity_t x = ident(1, 7), y = ident(2, 7);
    CHECK(zn_mcast_join(&mc, &x, 7, idx, G1) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &y, 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(use_of(&tmpif, G1) == 1 && use_of(&nif, G1) == 1);
    netif_remove(&tmpif); /* igmp_stop frees its groups */
    CHECK(zn_mcast_interface(&mc, 8) == 2);
    CHECK(mc.stats.leave_skipped == 1 && mc.stats.leaves == 1 && mc.stats.leave_failed == 0);
    CHECK(mcast_empty() && use_of(&nif, G1) == 0);
    /* Same through owner release. */
    CHECK(netif_add(&tmpif, &a, &m, &g, NULL, igmp_init_netif, ip4_input) != NULL);
    idx = netif_get_index(&tmpif);
    zn_identity_t z = ident(3, 9);
    CHECK(zn_mcast_join(&mc, &z, 9, idx, G2) == ZN_STATUS_OK);
    netif_remove(&tmpif);
    CHECK(zn_mcast_release(&mc, &z) == 1);
    CHECK(mc.stats.leave_skipped == 2 && mcast_empty());
    CHECK(zn_mcast_join(&mc, &z, 9, idx, G2) == ZN_STATUS_INVALID);
    wire_clear();
    CHECK(balanced());
    finish();
}

static void case_lwip_refuses_leave(void) {
    start("a leave lwIP refuses is counted and the record freed");
    zn_identity_t x = ident(1, 7);
    CHECK(zn_mcast_join(&mc, &x, 7, NIF, G1) == ZN_STATUS_OK);
    /* Someone else's extra leave takes lwIP's group away first. */
    ip4_addr_t ga;
    ip4_addr_set_u32(&ga, G1);
    CHECK(igmp_leavegroup_netif(&nif, &ga) == ERR_OK);
    CHECK(zn_mcast_leave(&mc, &x, NIF, G1) == ZN_STATUS_OK);
    CHECK(mc.stats.leave_failed == 1 && mc.stats.leaves == 0 && mcast_empty());
    wire_clear();
    CHECK(balanced());
    finish();
}

static void case_receive(void) {
    start("an opted-in N27 endpoint receives a joined group");
    zn_identity_t e = ident(1, 7), p = ident(2, 7);
    CHECK(zn_udp_open(&table, &e, 7, 6000, 0) == ZN_STATUS_OK);
    CHECK(zn_udp_open(&table, &p, 7, 6001, 0) == ZN_STATUS_OK);
    CHECK(zn_udp_multicast(&table, &e, 1, 0) == ZN_STATUS_OK);
    /* Not joined: lwIP drops it at the IP layer. */
    deliver(PEER, 7000, G1, 6000, "a", 1);
    CHECK(zn_udp_pending(&table, &e) == 0 && stats_of(&e).dropped_dest == 0);
    CHECK(zn_mcast_join(&mc, &e, 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &p, 7, NIF, G1) == ZN_STATUS_OK);
    deliver(PEER, 7000, G1, 6000, "bc", 2);
    deliver(PEER, 7000, G1, 6001, "d", 1);
    CHECK(zn_udp_pending(&table, &e) == 1);
    CHECK(zn_udp_pending(&table, &p) == 0 && stats_of(&p).dropped_dest == 1);
    uint8_t buf[8];
    zn_udp_meta_t m;
    CHECK(zn_udp_recv(&table, &e, buf, sizeof buf, &m) == ZN_STATUS_OK);
    CHECK(m.address == PEER && m.port == 7000 && m.length == 2 && memcmp(buf, "bc", 2) == 0);
    /* lwIP drops a multicast source before UDP (ip4_input). */
    deliver(A(224, 0, 0, 9), 7000, G1, 6000, "s", 1);
    CHECK(zn_udp_pending(&table, &e) == 0 && stats_of(&e).received == 1);
    /* Unicast and broadcast rules stay as in N27. */
    deliver(PEER, 7000, HOST, 6000, "u", 1);
    deliver(PEER, 7000, SUBNET_BCAST, 6000, "b", 1);
    CHECK(zn_udp_pending(&table, &e) == 1 && stats_of(&e).dropped_dest == 1);
    CHECK(zn_udp_recv(&table, &e, buf, sizeof buf, &m) == ZN_STATUS_OK && buf[0] == 'u');
    /* Owner stop: the endpoint closes and releases. The other member keeps
     * lwIP's group. */
    CHECK(zn_mcast_release(&mc, &e) == 1);
    CHECK(zn_udp_close(&table, &e) == ZN_STATUS_OK);
    CHECK(use_of(&nif, G1) == 1);
    CHECK(zn_udp_multicast(&table, &p, 4, NIF) == ZN_STATUS_OK);
    deliver(PEER, 7000, G1, 6001, "q", 1);
    CHECK(zn_udp_pending(&table, &p) == 1);
    CHECK(zn_mcast_release(&mc, &p) == 1);
    deliver(PEER, 7000, G1, 6001, "r", 1);
    CHECK(zn_udp_pending(&table, &p) == 1);
    CHECK(zn_udp_close(&table, &p) == ZN_STATUS_OK);
    CHECK(mcast_empty() && use_of(&nif, G1) == 0);
    wire_clear();
    CHECK(balanced());
    finish();
}

static void case_ttl(void) {
    start("multicast sends use the endpoint TTL and netif");
    zn_identity_t e = ident(1, 7), plain = ident(2, 7);
    CHECK(zn_udp_open(&table, &e, 7, 6000, 0) == ZN_STATUS_OK);
    CHECK(zn_udp_open(&table, &plain, 7, 6001, ZN_UDP_BROADCAST) == ZN_STATUS_OK);
    CHECK(zn_udp_send(&table, &e, G1, 5000, "x", 1) == ZN_STATUS_INVALID);
    CHECK(zn_udp_multicast(&table, &e, 256, 0) == ZN_STATUS_INVALID);
    CHECK(zn_udp_multicast(&table, &e, 1, 256) == ZN_STATUS_INVALID);
    CHECK(zn_udp_multicast(&table, &e, 1, 200) == ZN_STATUS_INVALID);
    CHECK(wire_count == 0);
    static const uint32_t ttls[] = {0, 1, 2, 254, 255};
    struct frame f;
    struct sent s;
    for (unsigned k = 0; k < 5; k++) {
        CHECK(zn_udp_multicast(&table, &e, ttls[k], 0) == ZN_STATUS_OK);
        CHECK(zn_udp_send(&table, &e, G1, 5000, "x", 1) == ZN_STATUS_OK);
        CHECK(wire_pop(&f) && parse_udp(&f, &s));
        CHECK(s.dst == G1 && s.dport == 5000 && s.sport == 6000 && s.ttl == ttls[k]);
        CHECK(s.netif == NIF && s.src == HOST);
    }
    /* Unicast and broadcast keep the PCB TTL (lwIP UDP_TTL). */
    CHECK(zn_udp_send(&table, &e, PEER, 5000, "u", 1) == ZN_STATUS_OK);
    CHECK(wire_pop(&f) && parse_udp(&f, &s) && s.dst == PEER && s.ttl == UDP_TTL);
    CHECK(zn_udp_send(&table, &plain, SUBNET_BCAST, 5000, "b", 1) == ZN_STATUS_OK);
    CHECK(wire_pop(&f) && parse_udp(&f, &s) && s.dst == SUBNET_BCAST && s.ttl == UDP_TTL);
    /* Without the opt-in multicast stays refused; broadcast without its own
     * opt-in stays refused after the multicast opt-in. */
    CHECK(zn_udp_send(&table, &plain, G1, 5000, "x", 1) == ZN_STATUS_INVALID);
    CHECK(zn_udp_send(&table, &e, SUBNET_BCAST, 5000, "x", 1) == ZN_STATUS_INVALID);
    CHECK(zn_udp_connect(&table, &e, G1, 5000) == ZN_STATUS_INVALID);
    /* The outgoing netif picks the interface. */
    CHECK(zn_udp_multicast(&table, &e, 3, PLAIN) == ZN_STATUS_OK);
    CHECK(zn_udp_send(&table, &e, G2, 5000, "p", 1) == ZN_STATUS_OK);
    CHECK(wire_pop(&f) && parse_udp(&f, &s) && s.netif == PLAIN && s.ttl == 3);
    CHECK(s.src == A(10, 1, 0, 1));
    CHECK(wire_count == 0);
    zn_identity_t stale = e;
    stale.sequence++;
    CHECK(zn_udp_multicast(&table, &stale, 1, 0) == ZN_STATUS_STALE);
    zn_udp_interface(&table, 8);
    CHECK(zn_udp_multicast(&table, &e, 1, 0) == ZN_STATUS_CANCELLED);
    CHECK(zn_udp_close(&table, &e) == ZN_STATUS_OK);
    CHECK(zn_udp_close(&table, &plain) == ZN_STATUS_OK);
    CHECK(balanced());
    finish();
}

/* A synthetic mDNS question for <name>.local A, sent to 224.0.0.251:5353. */
static uint16_t mdns_query(uint8_t *out, const char *name) {
    memset(out, 0, 12);
    put16(out + 4, 1);
    uint16_t n = 12;
    size_t len = strlen(name);
    out[n++] = (uint8_t)len;
    memcpy(out + n, name, len);
    n = (uint16_t)(n + len);
    memcpy(out + n, "\x05local\x00\x00\x01\x00\x01", 11);
    return (uint16_t)(n + 11);
}

/* 1 when the wire holds an mDNS answer from HOST to the group carrying
 * want (an address) in its payload. Drops every frame. */
static bool mdns_answered(uint32_t want) {
    struct frame f;
    struct sent s;
    bool seen = false;
    while (wire_pop(&f)) {
        if (!parse_udp(&f, &s) || s.sport != 5353 || s.dport != 5353 || s.dst != MDNS_GROUP ||
            s.plen < 12 || !(s.payload[2] & 0x80) || get16(s.payload + 6) == 0)
            continue;
        for (unsigned i = 12; i + 4 <= s.plen; i++)
            if (memcmp(s.payload + i, &want, 4) == 0)
                seen = true;
    }
    return seen;
}

static void case_mdns(void) {
    start("guest groups live beside the lwIP mDNS responder");
    CHECK(mdns_resp_add_netif(&nif, "zeniba-test") == ERR_OK);
    advance(4000); /* probing and announcing */
    wire_clear();
    CHECK(use_of(&nif, MDNS_GROUP) == 1);
    static uint8_t q[64];
    uint16_t ql = mdns_query(q, "zeniba-test");
    deliver(PEER, 5353, MDNS_GROUP, 5353, q, ql);
    advance(1200); /* mDNS answers a record at most once a second */
    CHECK(mdns_answered(HOST));
    /* The responder holds 5353. */
    zn_identity_t e = ident(1, 7);
    CHECK(zn_udp_open(&table, &e, 7, 5353, 0) == ZN_STATUS_BUSY);
    CHECK(zn_udp_open(&table, &e, 7, 6000, 0) == ZN_STATUS_OK);
    CHECK(zn_udp_multicast(&table, &e, 1, NIF) == ZN_STATUS_OK);
    /* A guest join of the mDNS group adds one lwIP use, and its leave
     * removes only that one: no IGMP leave and mDNS keeps answering. */
    CHECK(zn_mcast_join(&mc, &e, 7, NIF, MDNS_GROUP) == ZN_STATUS_OK);
    CHECK(zn_mcast_join(&mc, &e, 7, NIF, G1) == ZN_STATUS_OK);
    CHECK(use_of(&nif, MDNS_GROUP) == 2 && mc.stats.joins == 2);
    deliver(PEER, 7000, G1, 6000, "g", 1);
    deliver(PEER, 5353, MDNS_GROUP, 5353, q, ql);
    advance(1200); /* mDNS answers a record at most once a second */
    CHECK(zn_udp_pending(&table, &e) == 1);
    CHECK(mdns_answered(HOST));
    CHECK(zn_mcast_leave(&mc, &e, NIF, MDNS_GROUP) == ZN_STATUS_OK);
    unsigned r, l;
    igmp_count(MDNS_GROUP, &r, &l);
    CHECK(l == 0 && use_of(&nif, MDNS_GROUP) == 1);
    deliver(PEER, 5353, MDNS_GROUP, 5353, q, ql);
    advance(1200); /* mDNS answers a record at most once a second */
    CHECK(mdns_answered(HOST));
    /* The guest group keeps working, and an address change takes it away
     * while the responder stays joined. */
    deliver(PEER, 7000, G1, 6000, "h", 1);
    CHECK(zn_udp_pending(&table, &e) == 2);
    CHECK(zn_mcast_interface(&mc, 8) == 1);
    CHECK(zn_udp_interface(&table, 8) == 1);
    CHECK(use_of(&nif, G1) == 0 && use_of(&nif, MDNS_GROUP) == 1);
    CHECK(zn_udp_close(&table, &e) == ZN_STATUS_OK);
    deliver(PEER, 5353, MDNS_GROUP, 5353, q, ql);
    advance(1200); /* mDNS answers a record at most once a second */
    CHECK(mdns_answered(HOST));
    CHECK(mdns_resp_remove_netif(&nif) == ERR_OK);
    CHECK(use_of(&nif, MDNS_GROUP) == 0);
    advance(100);
    wire_clear();
    CHECK(mcast_empty() && balanced());
    finish();
}

/* ---- model differential -------------------------------------------------- */

#define OWNERS 6
#define GROUPS 3
static const uint32_t pool_groups[GROUPS] = {G1, G2, G3};

struct model_member {
    bool used;
    uint8_t netif;
    uint32_t group, epoch;
    unsigned owner;
};

static void case_random(void) {
    start("differential against a membership model");
    unsigned ops = 0, seeds = 0;
    ip4_addr_t a, m, g;
    IP4_ADDR(&a, 10, 3, 0, 1);
    IP4_ADDR(&m, 255, 255, 255, 0);
    IP4_ADDR(&g, 0, 0, 0, 0);
    CHECK(netif_add(&tmpif, &a, &m, &g, NULL, igmp_init_netif, ip4_input) != NULL);
    netif_set_up(&tmpif);
    const uint8_t netifs[2] = {NIF, netif_get_index(&tmpif)};
    struct netif *nifs[2] = {&nif, &tmpif};
    base_pool = live_pool;
    base_igmp = live_igmp;
    base_heap = live_heap;
    for (uint32_t seed = 1; seed <= 16; seed++) {
        rand_state = seed * 2654435761u;
        zn_mcast_init(&mc);
        uint32_t epoch = 7, vm = 1;
        zn_identity_t own[OWNERS];
        for (unsigned i = 0; i < OWNERS; i++) {
            own[i] = ident((uint16_t)i, epoch);
            own[i].vm_epoch = vm;
        }
        struct model_member mm[64];
        memset(mm, 0, sizeof mm);
        for (unsigned step = 0; step < 2000; step++, ops++) {
            unsigned r = harness_rand() % 100, o = harness_rand() % OWNERS;
            unsigned ni = harness_rand() % 2, gi = harness_rand() % GROUPS;
            uint32_t grp = pool_groups[gi];
            /* Model counts. */
            unsigned members = 0, owner_has = 0, records = 0;
            bool dup = false, rec_exists = false;
            for (unsigned i = 0; i < 64; i++) {
                if (!mm[i].used)
                    continue;
                members++;
                bool same_owner = mm[i].owner == o;
                if (same_owner)
                    owner_has++;
                if (same_owner && mm[i].netif == netifs[ni] && mm[i].group == grp)
                    dup = true;
                if (mm[i].netif == netifs[ni] && mm[i].group == grp &&
                    mm[i].epoch == own[o].interface_epoch)
                    rec_exists = true;
            }
            /* Distinct records across the model. */
            for (unsigned i = 0; i < 64; i++) {
                if (!mm[i].used)
                    continue;
                bool first = true;
                for (unsigned j = 0; j < i; j++)
                    if (mm[j].used && mm[j].netif == mm[i].netif && mm[j].group == mm[i].group &&
                        mm[j].epoch == mm[i].epoch)
                        first = false;
                if (first)
                    records++;
            }
            if (r < 45) {
                zn_status_t want;
                if (own[o].interface_epoch != epoch)
                    want = ZN_STATUS_STALE;
                else if (dup)
                    want = ZN_STATUS_BUSY;
                else if (members == ZN_MCAST_MEMBERS)
                    want = ZN_STATUS_NO_SPACE;
                else if (!rec_exists && records == ZN_MCAST_GROUPS)
                    want = ZN_STATUS_NO_SPACE;
                else
                    want = ZN_STATUS_OK;
                zn_status_t got = zn_mcast_join(&mc, &own[o], epoch, netifs[ni], grp);
                CHECK(got == want);
                if (got == ZN_STATUS_OK)
                    for (unsigned i = 0; i < 64; i++)
                        if (!mm[i].used) {
                            mm[i] = (struct model_member){true, netifs[ni], grp,
                                                          own[o].interface_epoch, o};
                            break;
                        }
            } else if (r < 75) {
                zn_status_t want = owner_has == 0 ? ZN_STATUS_STALE
                                   : dup          ? ZN_STATUS_OK
                                                  : ZN_STATUS_INVALID;
                CHECK(zn_mcast_leave(&mc, &own[o], netifs[ni], grp) == want);
                if (want == ZN_STATUS_OK)
                    for (unsigned i = 0; i < 64; i++)
                        if (mm[i].used && mm[i].owner == o && mm[i].netif == netifs[ni] &&
                            mm[i].group == grp) {
                            mm[i].used = false;
                            break;
                        }
            } else if (r < 85) {
                CHECK(zn_mcast_release(&mc, &own[o]) == owner_has);
                for (unsigned i = 0; i < 64; i++)
                    if (mm[i].used && mm[i].owner == o)
                        mm[i].used = false;
                own[o] = ident((uint16_t)o, epoch);
                own[o].vm_epoch = vm;
            } else if (r < 93) {
                /* Address change: new epoch, then the owner gets a new
                 * identity when it next asks. */
                epoch++;
                unsigned want = 0;
                for (unsigned i = 0; i < 64; i++) {
                    if (!mm[i].used || mm[i].epoch == epoch)
                        continue;
                    bool first = true;
                    for (unsigned j = 0; j < i; j++)
                        if (mm[j].used && mm[j].epoch != epoch && mm[j].netif == mm[i].netif &&
                            mm[j].group == mm[i].group && mm[j].epoch == mm[i].epoch)
                            first = false;
                    if (first)
                        want++;
                }
                CHECK(zn_mcast_interface(&mc, epoch) == want);
                for (unsigned i = 0; i < 64; i++)
                    if (mm[i].epoch != epoch)
                        mm[i].used = false;
                if (harness_rand() % 2) {
                    own[o] = ident((uint16_t)o, epoch);
                    own[o].vm_epoch = vm;
                }
            } else {
                vm++;
                unsigned want = 0;
                for (unsigned i = 0; i < 64; i++)
                    if (mm[i].used && own[mm[i].owner].vm_epoch != vm)
                        want++;
                CHECK(zn_mcast_reset(&mc, vm) == want);
                for (unsigned i = 0; i < 64; i++)
                    mm[i].used = false;
                for (unsigned i = 0; i < OWNERS; i++) {
                    own[i] = ident((uint16_t)i, epoch);
                    own[i].vm_epoch = vm;
                }
            }
            /* lwIP's use count is the number of distinct model records. */
            for (unsigned n = 0; n < 2; n++)
                for (unsigned k = 0; k < GROUPS; k++) {
                    unsigned want = 0;
                    for (unsigned i = 0; i < 64; i++) {
                        if (!mm[i].used || mm[i].netif != netifs[n] ||
                            mm[i].group != pool_groups[k])
                            continue;
                        bool first = true;
                        for (unsigned j = 0; j < i; j++)
                            if (mm[j].used && mm[j].netif == mm[i].netif &&
                                mm[j].group == mm[i].group && mm[j].epoch == mm[i].epoch)
                                first = false;
                        if (first)
                            want++;
                    }
                    CHECK(use_of(nifs[n], pool_groups[k]) == want);
                }
            wire_clear();
        }
        zn_mcast_reset(&mc, vm + 1);
        CHECK(mcast_empty() && mc.stats.leave_failed == 0 && mc.stats.leave_skipped == 0);
        CHECK(balanced());
        seeds++;
    }
    netif_remove(&tmpif);
    printf("note differential: %u seeds, %u operations, 0 differences\n", seeds, ops);
    finish();
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("multicast host tests: lwIP %s\n", LWIP_VERSION_STRING);
    case_shared();
    case_errors();
    case_capacity();
    case_identity();
    case_owner_stop();
    case_interface();
    case_netif_gone();
    case_lwip_refuses_leave();
    case_receive();
    case_ttl();
    case_mdns();
    case_random();
    if (failures != 0) {
        printf("multicast host tests: %d failed\n", failures);
        return 1;
    }
    printf("multicast host tests: ok\n");
    return 0;
}

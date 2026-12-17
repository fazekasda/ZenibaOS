/* N30: host tests for firmware/net/tcp_connect.c over the pinned raw lwIP
 * core.
 *
 * The fakes follow the N07 harness (experiment/netnative/test/lwip): a clock
 * only the test advances, starting below the u32 wrap; an IP-layer netif
 * whose output goes to a fixed wire queue that the test loops back into the
 * same stack; and mem_malloc and memp_malloc wrapped at link time so a case
 * can fail chosen allocations and every case checks for leaks. The peer is
 * a listener on the same stack.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "tcp connect host tests: ok".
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

#define WIRE_SLOTS 64
#define FRAME_MAX 1600
struct frame {
    uint16_t len;
    uint8_t data[FRAME_MAX];
};
static struct netif nif;
static struct frame wire[WIRE_SLOTS];
static unsigned wire_head, wire_count;
static bool drop_tx;

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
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
        now_ms++;
        sys_check_timeouts();
        if (loop_wire)
            pump();
    }
}

/* ---- the peer: a listener on the same stack ---------------------------- */

#define HOST_ADDR PP_HTONL(LWIP_MAKEU32(10, 0, 0, 1))
#define PORT_OPEN 80
#define PORT_CLOSED 81
#define PEERS 8

static struct tcp_pcb *listener;
static struct tcp_pcb *peers[PEERS];
static enum { PEER_HOLD, PEER_FIN, PEER_DATA_FIN } peer_mode;

static void peer_err(void *arg, err_t err) {
    (void)err;
    peers[(uintptr_t)arg] = NULL;
}

static err_t peer_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)err;
    if (p == NULL) {
        tcp_arg(pcb, NULL);
        tcp_err(pcb, NULL);
        tcp_recv(pcb, NULL);
        peers[(uintptr_t)arg] = NULL;
        if (tcp_close(pcb) != ERR_OK) {
            tcp_abort(pcb);
            return ERR_ABRT;
        }
        return ERR_OK;
    }
    tcp_recved(pcb, p->tot_len);
    pbuf_free(p);
    return ERR_OK;
}

static err_t peer_accept(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    if (err != ERR_OK || pcb == NULL)
        return ERR_VAL;
    for (uintptr_t i = 0; i < PEERS; i++) {
        if (peers[i] == NULL) {
            peers[i] = pcb;
            tcp_arg(pcb, (void *)i);
            tcp_err(pcb, peer_err);
            tcp_recv(pcb, peer_recv);
            if (peer_mode == PEER_DATA_FIN)
                tcp_write(pcb, "hello", 5, TCP_WRITE_FLAG_COPY);
            if (peer_mode != PEER_HOLD) {
                tcp_arg(pcb, NULL);
                tcp_err(pcb, NULL);
                tcp_recv(pcb, NULL);
                peers[i] = NULL;
                tcp_close(pcb);
            }
            return ERR_OK;
        }
    }
    tcp_abort(pcb);
    return ERR_ABRT;
}

static void peers_close(void) {
    for (int i = 0; i < PEERS; i++) {
        if (peers[i] != NULL) {
            struct tcp_pcb *p = peers[i];
            peers[i] = NULL;
            tcp_arg(p, NULL);
            tcp_err(p, NULL);
            tcp_recv(p, NULL);
            tcp_abort(p);
        }
    }
}

/* ---- signals ------------------------------------------------------------ */

#define SIGNALS 256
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

static zn_tcp_connect_t table;
static int32_t base_heap, base_pool, base_tcp;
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
    drop_tx = false;
    fail_at = 0;
    fail_len = 1;
    nsig = 0;
    peer_mode = PEER_HOLD;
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
    netif_set_link_up(&nif);
    zn_tcp_connect_init(&table, record, NULL);
    base_heap = live_heap;
    base_pool = live_pool;
    base_tcp = live_tcp;
}

static void drain(void) {
    fail_at = 0;
    drop_tx = false;
    peers_close();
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

static bool table_empty(void) {
    for (unsigned i = 0; i < ZN_TCP_CONNECT_INDICES; i++)
        if (table.entries[i].result.state != ZN_TCP_CONNECT_FREE || table.entries[i].pcb != NULL)
            return false;
    return true;
}

static void finish(void) {
    printf("ok   %s\n", current);
}

static zn_tcp_connect_result_t result_of(const zn_identity_t *id) {
    zn_tcp_connect_result_t r;
    memset(&r, 0xee, sizeof r);
    if (zn_tcp_connect_result(&table, id, &r) != ZN_STATUS_OK)
        r.state = 0xff;
    return r;
}

/* ---- cases -------------------------------------------------------------- */

static void case_connect(void) {
    start("connect completes, signals once and hands over the PCB");
    zn_identity_t id = ident(4, 7);
    CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    zn_tcp_connect_result_t r = result_of(&id);
    CHECK(r.state == ZN_TCP_CONNECT_CONNECTING && r.status == ZN_STATUS_OK);
    struct tcp_pcb *pcb = NULL;
    CHECK(zn_tcp_connect_take(&table, &id, &pcb) == ZN_STATUS_WOULD_BLOCK && pcb == NULL);
    CHECK(nsig == 0);
    pump();
    r = result_of(&id);
    CHECK(r.state == ZN_TCP_CONNECT_CONNECTED && r.status == ZN_STATUS_OK && r.lwip_err == ERR_OK);
    CHECK(nsig == 1 && signals_for(4, id.sequence, ZN_TCP_SIGNAL_DONE) == 1);
    CHECK(table.connected == 1 && table.started == 1);
    /* Deadline passes after the connect: nothing changes. */
    CHECK(zn_tcp_connect_poll(&table, now_ms + 6000) == 0 && nsig == 1);
    zn_identity_t other = id;
    other.sequence++;
    CHECK(zn_tcp_connect_take(&table, &other, &pcb) == ZN_STATUS_STALE);
    other = id;
    other.vm_epoch++;
    CHECK(zn_tcp_connect_result(&table, &other, &r) == ZN_STATUS_STALE);
    CHECK(zn_tcp_connect_take(&table, &id, &pcb) == ZN_STATUS_OK && pcb != NULL);
    CHECK(pcb->state == ESTABLISHED && pcb->callback_arg == NULL && pcb->errf == NULL);
    CHECK(table_empty());
    CHECK(zn_tcp_connect_take(&table, &id, &pcb) == ZN_STATUS_STALE);
    CHECK(tcp_close(pcb) == ERR_OK);
    drain();
    CHECK(nsig == 1);
    CHECK(no_leak());
    finish();
}

static void case_refused(void) {
    start("refused connect ends with the reset and frees the PCB");
    zn_identity_t id = ident(0, 7);
    CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, PORT_CLOSED, now_ms, 5000) == ZN_STATUS_OK);
    pump();
    zn_tcp_connect_result_t r = result_of(&id);
    CHECK(r.state == ZN_TCP_CONNECT_FAILED && r.status == ZN_STATUS_CLOSED);
    CHECK(r.reason == ZN_TCP_REASON_LWIP && r.lwip_err == ERR_RST);
    CHECK(table.entries[0].pcb == NULL && table.entries[0].token == 0);
    CHECK(nsig == 1 && signals_for(0, id.sequence, ZN_TCP_SIGNAL_DONE) == 1);
    CHECK(live_tcp == base_tcp);
    struct tcp_pcb *pcb = NULL;
    CHECK(zn_tcp_connect_take(&table, &id, &pcb) == ZN_STATUS_CLOSED && pcb == NULL);
    CHECK(zn_tcp_connect_cancel(&table, &id) == ZN_STATUS_CLOSED);
    zn_identity_t again = ident(0, 7);
    CHECK(zn_tcp_connect_start(&table, &again, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_BUSY);
    CHECK(zn_tcp_connect_poll(&table, now_ms + 10000) == 0 && nsig == 1);
    CHECK(zn_tcp_connect_release(&table, &id) == ZN_STATUS_OK && table_empty());
    CHECK(zn_tcp_connect_release(&table, &id) == ZN_STATUS_STALE);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_immediate(void) {
    start("immediate errors return at once and leave nothing allocated");
    zn_identity_t id = ident(1, 7);
    CHECK(zn_tcp_connect_start(&table, &id, 7, 0, PORT_OPEN, now_ms, 5000) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, 0, now_ms, 5000) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, PORT_OPEN, now_ms, 0) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, PORT_OPEN, now_ms, 0x80000000u) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_connect_start(&table, &id, 8, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_STALE);
    zn_identity_t bad = id;
    bad.reserved = 1;
    CHECK(zn_tcp_connect_start(&table, &bad, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_INVALID);
    bad = id;
    bad.index = ZN_TCP_CONNECT_INDICES;
    CHECK(zn_tcp_connect_start(&table, &bad, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_connect_start(&table, NULL, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_INVALID);
    CHECK(live_pool == base_pool && table_empty());

    /* No route: the netif is down. lwIP refuses inside tcp_connect. */
    netif_set_down(&nif);
    CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_IO);
    netif_set_up(&nif);
    CHECK(table_empty() && live_tcp == base_tcp && live_heap == base_heap && wire_count == 0);

    /* No PCB. */
    fail_at = alloc_calls + 1;
    fail_len = 1000;
    CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_NO_SPACE);
    fail_at = 0;
    CHECK(table_empty() && live_tcp == base_tcp && nsig == 0);

    /* Each allocation of a start fails once in turn: the start either
     * succeeds or returns NO_SPACE with nothing kept. */
    unsigned refused = 0, ok = 0;
    for (uint32_t k = 1; k <= 6; k++) {
        zn_identity_t s = ident(1, 7);
        fail_at = alloc_calls + k;
        fail_len = 1;
        zn_status_t st = zn_tcp_connect_start(&table, &s, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000);
        fail_at = 0;
        if (st == ZN_STATUS_NO_SPACE) {
            refused++;
            CHECK(table_empty() && live_tcp == base_tcp && live_heap == base_heap);
        } else {
            CHECK(st == ZN_STATUS_OK);
            ok++;
            CHECK(zn_tcp_connect_release(&table, &s) == ZN_STATUS_OK);
        }
        wire_head = wire_count = 0;
    }
    /* The PCB and the SYN segment are refused at least. */
    CHECK(refused >= 2 && ok >= 1);
    CHECK(nsig == 0);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_timeout(void) {
    start("the deadline ends a connect on the exact millisecond across the wrap");
    /* The caller's clock, separate from lwIP's: the deadline lies past
     * the wrap. lwIP's clock keeps running forward with it. */
    uint32_t t0 = 0xfffffa00u;
    drop_tx = true;
    zn_identity_t id = ident(9, 7);
    CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, PORT_OPEN, t0, 3000) == ZN_STATUS_OK);
    advance(2999, true);
    CHECK(zn_tcp_connect_poll(&table, t0 + 100u) == 0); /* before the wrap */
    CHECK(zn_tcp_connect_poll(&table, t0 + 2999u) == 0);
    CHECK(result_of(&id).state == ZN_TCP_CONNECT_CONNECTING && nsig == 0);
    advance(1, true);
    CHECK(t0 + 3000u < t0);
    CHECK(zn_tcp_connect_poll(&table, t0 + 3000u) == 1);
    zn_tcp_connect_result_t r = result_of(&id);
    CHECK(r.state == ZN_TCP_CONNECT_FAILED && r.status == ZN_STATUS_IO);
    CHECK(r.reason == ZN_TCP_REASON_TIMEOUT && r.lwip_err == ERR_OK);
    CHECK(nsig == 1 && signals_for(9, id.sequence, ZN_TCP_SIGNAL_DONE) == 1);
    CHECK(live_tcp == base_tcp && table.entries[9].pcb == NULL);
    CHECK(zn_tcp_connect_poll(&table, t0 + 100000u) == 0 && nsig == 1);
    CHECK(zn_tcp_connect_release(&table, &id) == ZN_STATUS_OK);
    drain();
    CHECK(nsig == 1 && no_leak());
    finish();
}

static void case_lwip_gives_up(void) {
    start("lwIP's own SYN limit ends a connect with ERR_ABRT");
    drop_tx = true;
    zn_identity_t id = ident(2, 7);
    CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, PORT_OPEN, now_ms,
                               ZN_TCP_CONNECT_TIMEOUT_MAX) == ZN_STATUS_OK);
    uint32_t waited = 0;
    while (result_of(&id).state == ZN_TCP_CONNECT_CONNECTING && waited < 120000) {
        advance(250, true);
        waited += 250;
        CHECK(zn_tcp_connect_poll(&table, now_ms) == 0);
    }
    zn_tcp_connect_result_t r = result_of(&id);
    CHECK(r.state == ZN_TCP_CONNECT_FAILED && r.lwip_err == ERR_ABRT && r.status == ZN_STATUS_IO);
    CHECK(r.reason == ZN_TCP_REASON_LWIP);
    printf("note lwIP gave up after %u ms\n", waited);
    CHECK(nsig == 1 && live_tcp == base_tcp);
    CHECK(zn_tcp_connect_release(&table, &id) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_interface(void) {
    start("an interface epoch change ends old connects and connections once");
    zn_identity_t up = ident(5, 7);
    CHECK(zn_tcp_connect_start(&table, &up, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    pump();
    CHECK(result_of(&up).state == ZN_TCP_CONNECT_CONNECTED);
    drop_tx = true;
    zn_identity_t pending = ident(6, 7);
    CHECK(zn_tcp_connect_start(&table, &pending, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    zn_identity_t fresh = ident(7, 8);
    CHECK(zn_tcp_connect_start(&table, &fresh, 8, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    unsigned before = nsig;
    CHECK(zn_tcp_connect_interface(&table, 8) == 2);
    CHECK(nsig == before + 2);
    CHECK(signals_for(5, up.sequence, ZN_TCP_SIGNAL_LOST) == 1);
    CHECK(signals_for(6, pending.sequence, ZN_TCP_SIGNAL_DONE) == 1);
    zn_tcp_connect_result_t r = result_of(&up);
    CHECK(r.state == ZN_TCP_CONNECT_FAILED && r.status == ZN_STATUS_CANCELLED &&
          r.reason == ZN_TCP_REASON_INTERFACE);
    r = result_of(&pending);
    CHECK(r.state == ZN_TCP_CONNECT_FAILED && r.reason == ZN_TCP_REASON_INTERFACE);
    CHECK(result_of(&fresh).state == ZN_TCP_CONNECT_CONNECTING);
    CHECK(zn_tcp_connect_interface(&table, 8) == 0 && nsig == before + 2);
    /* A start for the old epoch is refused. */
    zn_identity_t old = ident(8, 7);
    CHECK(zn_tcp_connect_start(&table, &old, 8, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_STALE);
    drop_tx = false;
    advance(4000, true);
    CHECK(result_of(&fresh).state == ZN_TCP_CONNECT_CONNECTED);
    CHECK(zn_tcp_connect_release(&table, &up) == ZN_STATUS_OK);
    CHECK(zn_tcp_connect_release(&table, &pending) == ZN_STATUS_OK);
    CHECK(zn_tcp_connect_release(&table, &fresh) == ZN_STATUS_OK);
    CHECK(table_empty());
    drain();
    CHECK(no_leak());
    finish();
}

static void case_reset(void) {
    start("a VM epoch change ends live entries and frees finished ones");
    zn_identity_t a = ident(10, 7), b = ident(11, 7), c = ident(12, 7);
    c.vm_epoch = 2;
    CHECK(zn_tcp_connect_start(&table, &a, 7, HOST_ADDR, PORT_CLOSED, now_ms, 5000) == ZN_STATUS_OK);
    pump(); /* a fails with a reset */
    CHECK(result_of(&a).state == ZN_TCP_CONNECT_FAILED);
    drop_tx = true;
    CHECK(zn_tcp_connect_start(&table, &b, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    CHECK(zn_tcp_connect_start(&table, &c, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    unsigned before = nsig;
    CHECK(zn_tcp_connect_reset(&table, 2) == 1);
    CHECK(nsig == before + 1 && signals_for(11, b.sequence, ZN_TCP_SIGNAL_DONE) == 1);
    CHECK(zn_tcp_connect_result(&table, &a, &(zn_tcp_connect_result_t){0}) == ZN_STATUS_STALE);
    CHECK(zn_tcp_connect_result(&table, &b, &(zn_tcp_connect_result_t){0}) == ZN_STATUS_STALE);
    CHECK(result_of(&c).state == ZN_TCP_CONNECT_CONNECTING);
    CHECK(zn_tcp_connect_reset(&table, 3) == 1);
    CHECK(table_empty() && live_tcp == base_tcp);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_late(void) {
    start("late callbacks after cancel and reuse touch nothing");
    /* A synthetic late callback: the token of a cancelled entry. */
    zn_identity_t a = ident(3, 7);
    drop_tx = true;
    CHECK(zn_tcp_connect_start(&table, &a, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    struct tcp_pcb *pa = table.entries[3].pcb;
    void *arg_a = pa->callback_arg;
    tcp_connected_fn connected = pa->connected;
    tcp_err_fn errf = pa->errf;
    CHECK((uintptr_t)arg_a == table.entries[3].token && arg_a != (void *)pa);
    CHECK(zn_tcp_connect_cancel(&table, &a) == ZN_STATUS_OK);
    CHECK(zn_tcp_connect_cancel(&table, &a) == ZN_STATUS_CLOSED);
    CHECK(result_of(&a).reason == ZN_TCP_REASON_CANCELLED);
    CHECK(zn_tcp_connect_release(&table, &a) == ZN_STATUS_OK);
    zn_identity_t b = ident(3, 7);
    CHECK(zn_tcp_connect_start(&table, &b, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    struct tcp_pcb *pb = table.entries[3].pcb;
    CHECK(table.entries[3].token != (uint32_t)(uintptr_t)arg_a);
    unsigned before = nsig;
    struct tcp_pcb *stray = tcp_new_ip_type(IPADDR_TYPE_V4);
    CHECK(stray != NULL);
    CHECK(connected(arg_a, stray, ERR_OK) == ERR_ABRT); /* aborts stray */
    errf(arg_a, ERR_RST);
    CHECK(table.late == 2 && nsig == before);
    CHECK(result_of(&b).state == ZN_TCP_CONNECT_CONNECTING && table.entries[3].pcb == pb);
    /* The live token with someone else's PCB is late too. */
    stray = tcp_new_ip_type(IPADDR_TYPE_V4);
    CHECK(connected(pb->callback_arg, stray, ERR_OK) == ERR_ABRT);
    CHECK(table.late == 3 && result_of(&b).state == ZN_TCP_CONNECT_CONNECTING);
    CHECK(zn_tcp_connect_release(&table, &b) == ZN_STATUS_OK);

    /* A real late answer: the SYN-ACK for a cancelled connect arrives after
     * the index was reused. */
    drop_tx = false;
    wire_head = wire_count = 0;
    zn_identity_t c = ident(3, 7);
    CHECK(zn_tcp_connect_start(&table, &c, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    CHECK(wire_count == 1); /* the SYN */
    struct frame syn = wire[wire_head];
    wire_head = wire_count = 0;
    CHECK(zn_tcp_connect_cancel(&table, &c) == ZN_STATUS_OK);
    CHECK(zn_tcp_connect_release(&table, &c) == ZN_STATUS_OK);
    wire_head = wire_count = 0; /* the RST of the abort is lost */
    zn_identity_t d = ident(3, 7);
    CHECK(zn_tcp_connect_start(&table, &d, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    struct frame dsyn = wire[wire_head];
    wire_head = wire_count = 0;
    /* The old SYN reaches the peer first; its SYN-ACK goes to a port with
     * no PCB and draws a reset. Then the new SYN. */
    wire[0] = syn;
    wire[1] = dsyn;
    wire_count = 2;
    before = nsig;
    advance(2000, true);
    CHECK(result_of(&d).state == ZN_TCP_CONNECT_CONNECTED);
    CHECK(nsig == before + 1 && signals_for(3, d.sequence, ZN_TCP_SIGNAL_DONE) == 1);
    CHECK(signals_for(3, c.sequence, ZN_TCP_SIGNAL_DONE) == 1); /* from its cancel */
    CHECK(zn_tcp_connect_release(&table, &d) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_identity(void) {
    start("guest-facing records carry no PCB");
    /* The result a guest-side binding reads is plain values. */
    CHECK(sizeof(zn_tcp_connect_result_t) == 8);
    zn_identity_t id = ident(31, 7);
    CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    struct tcp_pcb *pcb = table.entries[31].pcb;
    uint32_t token = table.entries[31].token;
    CHECK((uintptr_t)pcb->callback_arg == token && (token & 0xffu) == 31);
    zn_tcp_connect_result_t r = result_of(&id);
    uintptr_t addr = (uintptr_t)pcb;
    const uint8_t *bytes = (const uint8_t *)&r;
    for (size_t i = 0; i + sizeof(uint32_t) <= sizeof r; i++) {
        uint32_t w;
        memcpy(&w, bytes + i, sizeof w);
        CHECK(w != (uint32_t)addr);
    }
    CHECK(zn_tcp_connect_release(&table, &id) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_reuse(void) {
    start("one index reused 200 times keeps signals, tokens and memory balanced");
    uint32_t last_token = 0;
    for (unsigned i = 0; i < 200; i++) {
        zn_identity_t id = ident(14, 7);
        unsigned before = nsig;
        CHECK(zn_tcp_connect_start(&table, &id, 7, HOST_ADDR, (i % 3) ? PORT_OPEN : PORT_CLOSED,
                                   now_ms, 5000) == ZN_STATUS_OK);
        CHECK(table.entries[14].token != last_token);
        last_token = table.entries[14].token;
        switch (i % 4) {
        case 0: /* complete, then release (graceful close) */
            pump();
            break;
        case 1: /* cancel before the SYN-ACK */
            CHECK(zn_tcp_connect_cancel(&table, &id) == ZN_STATUS_OK);
            break;
        case 2: /* complete and take */
            pump();
            break;
        default: /* release while connecting */
            break;
        }
        zn_tcp_connect_result_t r = result_of(&id);
        if (i % 4 == 2 && r.state == ZN_TCP_CONNECT_CONNECTED) {
            struct tcp_pcb *pcb;
            CHECK(zn_tcp_connect_take(&table, &id, &pcb) == ZN_STATUS_OK);
            tcp_abort(pcb);
        } else {
            CHECK(zn_tcp_connect_release(&table, &id) == ZN_STATUS_OK);
        }
        unsigned expect = (i % 4 == 3) ? 0 : 1;
        CHECK(nsig - before == expect);
        CHECK(table_empty());
        advance(5, true);
        peers_close();
    }
    drain();
    CHECK(no_leak());
    finish();
}

static void case_pressure(void) {
    start("a full PCB pool refuses a start and an eviction ends one entry");
    drop_tx = true;
    zn_identity_t ids[MEMP_NUM_TCP_PCB];
    for (unsigned i = 0; i < MEMP_NUM_TCP_PCB; i++) {
        ids[i] = ident((uint16_t)(16 + i), 7);
        CHECK(zn_tcp_connect_start(&table, &ids[i], 7, HOST_ADDR, PORT_OPEN, now_ms, 60000) ==
              ZN_STATUS_OK);
        advance(1, true);
    }
    zn_identity_t extra = ident(30, 7);
    CHECK(zn_tcp_connect_start(&table, &extra, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) ==
          ZN_STATUS_NO_SPACE);
    CHECK(result_of(&extra).state == 0xff && nsig == 0);
    /* A higher-priority allocation evicts the oldest connect. */
    struct tcp_pcb *hi = tcp_alloc(TCP_PRIO_MAX);
    CHECK(hi != NULL);
    CHECK(nsig == 1 && signals_for(16, ids[0].sequence, ZN_TCP_SIGNAL_DONE) == 1);
    zn_tcp_connect_result_t r = result_of(&ids[0]);
    CHECK(r.state == ZN_TCP_CONNECT_FAILED && r.lwip_err == ERR_ABRT && table.entries[16].pcb == NULL);
    for (unsigned i = 1; i < MEMP_NUM_TCP_PCB; i++)
        CHECK(result_of(&ids[i]).state == ZN_TCP_CONNECT_CONNECTING);
    tcp_free(hi);
    for (unsigned i = 0; i < MEMP_NUM_TCP_PCB; i++)
        CHECK(zn_tcp_connect_release(&table, &ids[i]) == ZN_STATUS_OK);
    CHECK(table_empty());
    drain();
    CHECK(no_leak());
    finish();
}

static void case_before_take(void) {
    start("data and FIN before take stay with lwIP for the taker");
    peer_mode = PEER_FIN;
    zn_identity_t a = ident(20, 7);
    CHECK(zn_tcp_connect_start(&table, &a, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    advance(10, true);
    zn_tcp_connect_result_t r = result_of(&a);
    CHECK(r.state == ZN_TCP_CONNECT_CONNECTED && r.peer_fin == 1);
    CHECK(zn_tcp_connect_release(&table, &a) == ZN_STATUS_OK);

    peer_mode = PEER_DATA_FIN;
    zn_identity_t b = ident(21, 7);
    CHECK(zn_tcp_connect_start(&table, &b, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    advance(10, true);
    r = result_of(&b);
    CHECK(r.state == ZN_TCP_CONNECT_CONNECTED && r.peer_fin == 0);
    struct tcp_pcb *pcb;
    CHECK(zn_tcp_connect_take(&table, &b, &pcb) == ZN_STATUS_OK);
    CHECK(pcb->refused_data != NULL && pcb->refused_data->tot_len == 5);
    CHECK((pcb->refused_data->flags & PBUF_FLAG_TCP_FIN) != 0);
    tcp_abort(pcb);

    /* A connected entry whose peer resets before take reports LOST. */
    peer_mode = PEER_HOLD;
    zn_identity_t c = ident(22, 7);
    CHECK(zn_tcp_connect_start(&table, &c, 7, HOST_ADDR, PORT_OPEN, now_ms, 5000) == ZN_STATUS_OK);
    advance(10, true);
    CHECK(result_of(&c).state == ZN_TCP_CONNECT_CONNECTED);
    peers_close(); /* aborts the accepted side, which sends a reset */
    advance(10, true);
    r = result_of(&c);
    CHECK(r.state == ZN_TCP_CONNECT_FAILED && r.lwip_err == ERR_RST && r.status == ZN_STATUS_CLOSED);
    CHECK(signals_for(22, c.sequence, ZN_TCP_SIGNAL_LOST) == 1);
    CHECK(zn_tcp_connect_release(&table, &c) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

/* Random operations on four indices. After every step: a live entry owns a
 * PCB whose argument is its token, a finished one owns none, each start
 * signals DONE at most once, and lwIP holds no PCB the table and peers do
 * not account for. */
static void case_random(void) {
    start("random operations keep ownership and signal invariants");
    uint32_t seed = 12345;
    zn_identity_t ids[4];
    bool used[4] = {false};
    uint32_t iface = 7;
    for (unsigned step = 0; step < 4000; step++) {
        seed = seed * 1664525u + 1013904223u;
        unsigned k = (seed >> 8) % 4, op = (seed >> 16) % 9;
        drop_tx = ((seed >> 24) % 5) == 0;
        switch (op) {
        case 0:
        case 1:
            if (!used[k]) {
                ids[k] = ident((uint16_t)k, iface);
                uint16_t port = (seed >> 28) & 1 ? PORT_OPEN : PORT_CLOSED;
                zn_status_t st = zn_tcp_connect_start(&table, &ids[k], iface, HOST_ADDR, port,
                                                      now_ms, 1 + (seed >> 20) % 4000);
                CHECK(st == ZN_STATUS_OK || st == ZN_STATUS_NO_SPACE);
                used[k] = st == ZN_STATUS_OK;
            }
            break;
        case 2:
            if (used[k])
                zn_tcp_connect_cancel(&table, &ids[k]);
            break;
        case 3:
            if (used[k]) {
                CHECK(zn_tcp_connect_release(&table, &ids[k]) == ZN_STATUS_OK);
                used[k] = false;
            }
            break;
        case 4:
            if (used[k]) {
                struct tcp_pcb *pcb;
                if (zn_tcp_connect_take(&table, &ids[k], &pcb) == ZN_STATUS_OK) {
                    tcp_abort(pcb);
                    used[k] = false;
                }
            }
            break;
        case 5:
            zn_tcp_connect_poll(&table, now_ms);
            break;
        case 6:
            if ((seed & 0xff) < 16) {
                iface++;
                zn_tcp_connect_interface(&table, iface);
            }
            break;
        default:
            advance(1 + (seed >> 4) % 300, true);
            break;
        }
        if ((seed & 0x3ff) == 7)
            peers_close();
        unsigned livecount = 0;
        for (unsigned i = 0; i < 4; i++) {
            const zn_tcp_connect_entry_t *e = &table.entries[i];
            bool is_live = e->result.state == ZN_TCP_CONNECT_CONNECTING ||
                           e->result.state == ZN_TCP_CONNECT_CONNECTED;
            CHECK(used[i] || e->result.state == ZN_TCP_CONNECT_FREE);
            if (is_live) {
                livecount++;
                CHECK(e->pcb != NULL && (uintptr_t)e->pcb->callback_arg == e->token);
            } else {
                CHECK(e->pcb == NULL && e->token == 0);
            }
            if (used[i])
                CHECK(signals_for((uint16_t)i, ids[i].sequence, ZN_TCP_SIGNAL_DONE) <= 1);
        }
        (void)livecount;
        if (nsig >= SIGNALS - 8)
            nsig = 0;
    }
    for (unsigned i = 0; i < 4; i++)
        if (used[i])
            CHECK(zn_tcp_connect_release(&table, &ids[i]) == ZN_STATUS_OK);
    CHECK(table_empty());
    drain();
    CHECK(no_leak());
    finish();
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("tcp connect host tests: lwIP %s\n", LWIP_VERSION_STRING);
    case_connect();
    case_refused();
    case_immediate();
    case_timeout();
    case_lwip_gives_up();
    case_interface();
    case_reset();
    case_late();
    case_identity();
    case_reuse();
    case_pressure();
    case_before_take();
    case_random();
    if (failures != 0) {
        printf("tcp connect host tests: %d failed\n", failures);
        return 1;
    }
    printf("tcp connect host tests: ok\n");
    return 0;
}

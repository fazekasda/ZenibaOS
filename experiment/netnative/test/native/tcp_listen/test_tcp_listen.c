/* N54: host tests for firmware/net/tcp_listen.c over the pinned raw lwIP
 * core, with tcp_rx.c (N31) taking the accepted streams, tcp_close.c (N33)
 * closing them and tcp_connect.c (N30) linked for tcp_rx.c.
 *
 * The fakes follow the N33 harness: a clock only the test advances,
 * starting below the u32 wrap; an IP-layer netif whose output goes to a
 * wire queue that the test loops back into the same stack, frame by frame
 * when a case needs a handshake half done; and mem_malloc and memp_malloc
 * wrapped at link time so a case can fail chosen allocations and every case
 * checks for leaks. The clients are raw lwIP PCBs on the same stack that
 * connect to the listener under test and record what they receive.
 *
 * Release once and no use after release. The memp wrappers keep the set of
 * live TCP PCBs: freeing one that is not live counts as a double release.
 * Under AddressSanitizer a freed PCB is poisoned (all but lwIP's free-list
 * link) until lwIP hands it out again.
 *
 * Synthetic data only. Each case prints "ok   <name>" or
 * "FAIL <name>: <reason>"; the run ends with "tcp listen host tests: ok".
 */
#include <stdbool.h>
#include <stddef.h>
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
#include "lwip/priv/tcp_priv.h"
#include "lwip/tcp.h"
#include "lwip/timeouts.h"

#include "tcp_close.h"
#include "tcp_connect.h"
#include "tcp_listen.h"
#include "tcp_rx.h"

#if defined(__SANITIZE_ADDRESS__)
#include <sanitizer/asan_interface.h>
#define POISON(p, n) ASAN_POISON_MEMORY_REGION(p, n)
#define UNPOISON(p, n) ASAN_UNPOISON_MEMORY_REGION(p, n)
#else
#define POISON(p, n) ((void)(p), (void)(n))
#define UNPOISON(p, n) ((void)(p), (void)(n))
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

static uint32_t alloc_calls, fail_at, fail_len = 1;
static memp_t fail_type = MEMP_MAX; /* MEMP_MAX: any allocation */
static int32_t live_heap, live_pool, live_tcp, live_listen;

static bool alloc_fails(int type) {
    if (fail_type != MEMP_MAX && type != (int)fail_type)
        return false;
    alloc_calls++;
    return fail_at != 0 && alloc_calls >= fail_at && alloc_calls - fail_at < fail_len;
}

void *__wrap_mem_malloc(mem_size_t size) {
    if (alloc_fails(-1))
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

#define LIVE_PCBS 40
static void *live_pcbs[LIVE_PCBS];
static uint32_t double_release;

static void pcb_track(void *p, bool add) {
    for (unsigned i = 0; i < LIVE_PCBS; i++) {
        if (add ? live_pcbs[i] == NULL : live_pcbs[i] == p) {
            live_pcbs[i] = add ? p : NULL;
            return;
        }
    }
    if (!add)
        double_release++;
}

#define LINK sizeof(void *)

void *__wrap_memp_malloc(memp_t type) {
    if (type != MEMP_SYS_TIMEOUT && alloc_fails((int)type))
        return NULL;
    void *p = __real_memp_malloc(type);
    if (p != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool++;
    if (p != NULL && type == MEMP_TCP_PCB) {
        UNPOISON((char *)p + LINK, sizeof(struct tcp_pcb) - LINK);
        live_tcp++;
        pcb_track(p, true);
    }
    if (p != NULL && type == MEMP_TCP_PCB_LISTEN)
        live_listen++;
    return p;
}

void __wrap_memp_free(memp_t type, void *mem) {
    if (mem != NULL && type != MEMP_SYS_TIMEOUT)
        live_pool--;
    if (mem != NULL && type == MEMP_TCP_PCB) {
        live_tcp--;
        pcb_track(mem, false);
    }
    if (mem != NULL && type == MEMP_TCP_PCB_LISTEN)
        live_listen--;
    __real_memp_free(type, mem);
    if (mem != NULL && type == MEMP_TCP_PCB)
        POISON((char *)mem + LINK, sizeof(struct tcp_pcb) - LINK);
}

#define WIRE_SLOTS 128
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

/* Delivers the oldest frame on the wire. */
static bool pump_one(void) {
    if (wire_count == 0)
        return false;
    struct frame *f = &wire[wire_head];
    wire_head = (wire_head + 1) % WIRE_SLOTS;
    wire_count--;
    struct pbuf *p = pbuf_alloc(PBUF_RAW, f->len, PBUF_POOL);
    if (p == NULL)
        return true;
    pbuf_take(p, f->data, f->len);
    if (nif.input(p, &nif) != ERR_OK)
        pbuf_free(p);
    return true;
}

static void pump(void) {
    unsigned guard = 0;
    while (pump_one() && guard++ < 10000) {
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

/* ---- clients: raw PCBs on the same stack -------------------------------- */

#define HOST_ADDR PP_HTONL(LWIP_MAKEU32(10, 0, 0, 1))
#define CLIENTS 8

static struct {
    struct tcp_pcb *pcb;
    bool connected, fin;
    int8_t err; /* err callback code, 0 if none */
    uint32_t got;
    uint8_t data[2048];
} cli[CLIENTS];

static uint8_t pattern(uint32_t pos) { return (uint8_t)(pos * 7u + (pos >> 8) * 13u + 1u); }

static void cli_forget(struct tcp_pcb *pcb) {
    tcp_arg(pcb, NULL);
    tcp_err(pcb, NULL);
    tcp_recv(pcb, NULL);
}

static void cli_err(void *arg, err_t err) {
    int i = (int)(uintptr_t)arg;
    cli[i].pcb = NULL;
    cli[i].err = (int8_t)err;
}

static err_t cli_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)err;
    int i = (int)(uintptr_t)arg;
    if (p == NULL) {
        cli[i].fin = true;
        return ERR_OK;
    }
    for (struct pbuf *q = p; q != NULL; q = q->next)
        for (uint16_t k = 0; k < q->len; k++) {
            if (cli[i].got < sizeof cli[i].data)
                cli[i].data[cli[i].got] = ((uint8_t *)q->payload)[k];
            cli[i].got++;
        }
    tcp_recved(pcb, p->tot_len);
    pbuf_free(p);
    return ERR_OK;
}

static err_t cli_connected(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)pcb;
    (void)err;
    cli[(int)(uintptr_t)arg].connected = true;
    return ERR_OK;
}

/* Starts a connect from client i to port; the wire is not pumped. */
static bool cli_start(int i, uint16_t port) {
    memset(&cli[i], 0, sizeof cli[i]);
    struct tcp_pcb *pcb = tcp_new_ip_type(IPADDR_TYPE_V4);
    if (pcb == NULL)
        return false;
    cli[i].pcb = pcb;
    tcp_arg(pcb, (void *)(uintptr_t)i);
    tcp_err(pcb, cli_err);
    tcp_recv(pcb, cli_recv);
    tcp_nagle_disable(pcb);
    ip_addr_t dst;
    ip_addr_set_ip4_u32_val(dst, HOST_ADDR);
    return tcp_connect(pcb, &dst, port, cli_connected) == ERR_OK;
}

static bool cli_connect(int i, uint16_t port) {
    if (!cli_start(i, port))
        return false;
    pump();
    return cli[i].connected;
}

static void cli_send(int i, uint32_t from, uint32_t n) {
    uint8_t buf[1024];
    for (uint32_t k = 0; k < n && k < sizeof buf; k++)
        buf[k] = pattern(from + k);
    tcp_write(cli[i].pcb, buf, (u16_t)n, TCP_WRITE_FLAG_COPY);
    tcp_output(cli[i].pcb);
}

static void cli_close(int i) {
    struct tcp_pcb *p = cli[i].pcb;
    cli[i].pcb = NULL;
    cli_forget(p);
    if (tcp_close(p) != ERR_OK)
        tcp_abort(p);
}

static void cli_abort(int i) {
    struct tcp_pcb *p = cli[i].pcb;
    cli[i].pcb = NULL;
    cli_forget(p);
    tcp_abort(p);
}

static void clients_close(void) {
    for (int i = 0; i < CLIENTS; i++)
        if (cli[i].pcb != NULL)
            cli_abort(i);
}

/* ---- setup -------------------------------------------------------------- */

#define SIGNALS 64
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

static unsigned signals(uint16_t index, uint32_t flags) {
    unsigned n = 0;
    for (unsigned i = 0; i < nsig && i < SIGNALS; i++)
        if (sig[i].index == index && (sig[i].flags & flags) != 0)
            n++;
    return n;
}

static void ignore(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
}

static zn_tcp_connect_t table;
static zn_tcp_rx_t rx;
static zn_tcp_close_t cl;
static zn_tcp_listen_t ls;
static int32_t base_heap, base_pool, base_tcp, base_listen;
static uint32_t sequence = 1;

static zn_identity_t ident(uint16_t index, uint32_t iface) {
    zn_identity_t id = {.vm_epoch = 1, .generation = 3, .interface_epoch = iface,
                        .sequence = sequence++, .index = index, .slot = 2, .reserved = 0};
    return id;
}

static void drain(void) {
    fail_at = 0;
    fail_type = MEMP_MAX;
    drop_tx = false;
    clients_close();
    advance(2 * TCP_MSL + 5000, true);
}

static void cleanup_after_failure(void) {
    bool dirty = false;
    for (unsigned i = 0; i < ZN_TCP_LISTEN_INDICES; i++) {
        if (ls.entries[i].info.state != ZN_TCP_LISTEN_FREE) {
            zn_tcp_listen_close(&ls, &ls.entries[i].identity);
            dirty = true;
        }
        if (rx.entries[i].info.state != ZN_TCP_RX_FREE) {
            zn_tcp_rx_release(&rx, &rx.entries[i].identity);
            dirty = true;
        }
    }
    if (cl.waiting != 0) {
        zn_tcp_close_reset(&cl, 0xffffffffu);
        dirty = true;
    }
    for (int i = 0; i < CLIENTS; i++)
        if (cli[i].pcb != NULL)
            dirty = true;
    if (dirty)
        drain();
}

static void start(const char *name) {
    static bool ready;
    cleanup_after_failure();
    current = name;
    printf("case %s\n", name);
    wire_head = wire_count = 0;
    drop_tx = false;
    fail_at = 0;
    fail_len = 1;
    fail_type = MEMP_MAX;
    alloc_calls = 0;
    nsig = 0;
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
        ready = true;
    }
    zn_tcp_connect_init(&table, ignore, NULL);
    zn_tcp_rx_init(&rx, ignore, NULL, 1024, 12);
    zn_tcp_close_init(&cl);
    zn_tcp_listen_init(&ls, record, NULL);
    base_heap = live_heap;
    base_pool = live_pool;
    base_tcp = live_tcp;
    base_listen = live_listen;
}

static bool no_leak(void) {
    if (live_heap != base_heap || live_pool != base_pool || live_tcp != base_tcp ||
        live_listen != base_listen || double_release != 0) {
        printf("     live heap %d (start %d), pool %d (start %d), tcp %d (start %d), "
               "listen %d (start %d), double release %u\n",
               live_heap, base_heap, live_pool, base_pool, live_tcp, base_tcp, live_listen,
               base_listen, double_release);
        return false;
    }
    return true;
}

static void finish(void) { printf("ok   %s\n", current); }

static struct tcp_pcb_listen *lpcb_of(uint16_t index) {
    return (struct tcp_pcb_listen *)ls.entries[index].pcb;
}

/* Half-open PCBs of a listening PCB. */
static unsigned half_open(const struct tcp_pcb_listen *l) {
    unsigned n = 0;
    for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next)
        if (p->state == SYN_RCVD && p->listener == l)
            n++;
    return n;
}

/* Every listener: lwIP's pending count is half-open plus queued, within
 * the backlog. */
static bool backlog_consistent(void) {
    for (unsigned i = 0; i < ZN_TCP_LISTEN_INDICES; i++) {
        const zn_tcp_listen_entry_t *e = &ls.entries[i];
        if (e->info.state != ZN_TCP_LISTEN_OPEN)
            continue;
        const struct tcp_pcb_listen *l = lpcb_of((uint16_t)i);
        unsigned h = half_open(l);
        if (l->accepts_pending != h + e->info.queued || l->accepts_pending > e->info.backlog ||
            l->backlog != e->info.backlog) {
            printf("     listener %u: pending %u, half-open %u, queued %u, backlog %u/%u\n", i,
                   l->accepts_pending, h, e->info.queued, l->backlog, e->info.backlog);
            return false;
        }
        for (unsigned k = 0; k < ZN_TCP_LISTEN_BACKLOG_MAX; k++) {
            bool used = k < e->info.queued;
            if (used != (e->queue[k].pcb != NULL) || used != (e->queue[k].token != 0))
                return false;
        }
    }
    return true;
}

/* Reads everything queued on a stream. */
static size_t stream_read(const zn_identity_t *id, uint8_t *buf, size_t cap, zn_status_t *last) {
    size_t total = 0, n = 0;
    zn_status_t st;
    do {
        st = zn_tcp_rx_read(&rx, id, buf + total, cap - total, &n);
        total += n;
    } while (st == ZN_STATUS_OK && n > 0 && total < cap);
    *last = st;
    return total;
}

#define PORT 8080

/* ---- cases -------------------------------------------------------------- */

static void case_args(void) {
    start("arguments, stale identities and repeated close");
    CHECK(zn_tcp_listen_init(NULL, record, NULL) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_listen_init(&ls, NULL, NULL) == ZN_STATUS_INVALID);
    zn_tcp_listen_init(&ls, record, NULL);
    zn_identity_t id = ident(3, 7);
    zn_identity_t bad = id;
    bad.reserved = 1;
    CHECK(zn_tcp_listen_open(&ls, &bad, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_INVALID);
    bad = id;
    bad.index = ZN_TCP_LISTEN_INDICES;
    CHECK(zn_tcp_listen_open(&ls, &bad, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_listen_open(&ls, NULL, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, 0, PORT, 2) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, 0, 2) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 0) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, ZN_TCP_LISTEN_BACKLOG_MAX + 1) ==
          ZN_STATUS_INVALID);
    CHECK(zn_tcp_listen_open(&ls, &id, 8, HOST_ADDR, PORT, 2) == ZN_STATUS_STALE);
    CHECK(live_tcp == base_tcp && live_listen == base_listen);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, ZN_TCP_LISTEN_BACKLOG_MAX) ==
          ZN_STATUS_OK);
    CHECK(live_listen == base_listen + 1 && live_tcp == base_tcp);
    zn_identity_t again = ident(3, 7);
    CHECK(zn_tcp_listen_open(&ls, &again, 7, HOST_ADDR, PORT + 1, 2) == ZN_STATUS_BUSY);
    zn_tcp_listen_info_t info;
    CHECK(zn_tcp_listen_info(&ls, &id, &info) == ZN_STATUS_OK);
    CHECK(info.state == ZN_TCP_LISTEN_OPEN && info.port == PORT && info.address == HOST_ADDR &&
          info.backlog == ZN_TCP_LISTEN_BACKLOG_MAX && info.queued == 0 &&
          info.status == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_info(&ls, &again, &info) == ZN_STATUS_STALE);
    CHECK(zn_tcp_listen_info(&ls, &id, NULL) == ZN_STATUS_STALE);
    zn_identity_t stream = ident(5, 7);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &stream) == ZN_STATUS_WOULD_BLOCK);
    CHECK(zn_tcp_listen_accept(&ls, &again, &rx, &stream) == ZN_STATUS_STALE);
    CHECK(zn_tcp_listen_accept(&ls, &id, NULL, &stream) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, NULL) == ZN_STATUS_INVALID);
    zn_identity_t other = ident(5, 8);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &other) == ZN_STATUS_STALE);
    other = ident(5, 7);
    other.vm_epoch = 2;
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &other) == ZN_STATUS_STALE);
    CHECK(zn_tcp_listen_close(&ls, &again) == ZN_STATUS_STALE);
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_STALE);
    CHECK(zn_tcp_listen_info(&ls, &id, &info) == ZN_STATUS_STALE);
    CHECK(ls.entries[3].info.state == ZN_TCP_LISTEN_FREE && ls.entries[3].pcb == NULL);
    CHECK(ls.opened == 1 && ls.refused == 0);
    CHECK(no_leak());
    finish();
}

static void case_accept(void) {
    start("accept hands a stream to N31 and N33 closes it");
    zn_identity_t id = ident(1, 7);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    CHECK(cli_connect(0, PORT));
    CHECK(ls.entries[1].info.queued == 1 && ls.queued == 1);
    CHECK(signals(1, ZN_TCP_LISTEN_SIGNAL_ACCEPTABLE) == 1);
    CHECK(sig[0].generation == id.sequence);
    CHECK(backlog_consistent());
    struct tcp_pcb *pcb = ls.entries[1].queue[0].pcb;
    void *queued_recv = (void *)pcb->recv;
    void *queued_poll = (void *)pcb->poll;
    CHECK(pcb->callback_arg == (void *)(uintptr_t)ls.entries[1].queue[0].token);
    CHECK(pcb->recv != NULL && pcb->errf != NULL && pcb->sent == NULL && pcb->poll != NULL);
    CHECK(pcb->so_options & SOF_REUSEADDR);
    zn_identity_t s = ident(9, 7);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s) == ZN_STATUS_OK);
    /* The stream handlers replaced ours in the same call. */
    CHECK(zn_tcp_rx_pcb(&rx, &s) == pcb);
    CHECK(pcb->callback_arg == (void *)(uintptr_t)rx.entries[9].token);
    CHECK((void *)pcb->recv != queued_recv && pcb->sent != NULL);
    CHECK(pcb->poll != NULL && (void *)pcb->poll != queued_poll);
    CHECK((pcb->flags & TF_BACKLOGPEND) == 0);
    CHECK(ls.entries[1].info.queued == 0 && ls.accepted == 1 && backlog_consistent());
    CHECK(lpcb_of(1)->accepts_pending == 0);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s) == ZN_STATUS_WOULD_BLOCK);
    /* Data both ways. */
    cli_send(0, 0, 300);
    advance(5, true);
    uint8_t buf[512];
    zn_status_t st;
    size_t n = stream_read(&s, buf, sizeof buf, &st);
    CHECK(n == 300 && st == ZN_STATUS_WOULD_BLOCK);
    for (size_t k = 0; k < n; k++)
        CHECK(buf[k] == pattern((uint32_t)k));
    CHECK(tcp_write(pcb, "pong", 4, TCP_WRITE_FLAG_COPY) == ERR_OK);
    tcp_output(pcb);
    advance(5, true);
    CHECK(cli[0].got == 4 && memcmp(cli[0].data, "pong", 4) == 0);
    /* The one close table closes accepted streams like connected ones. */
    CHECK(zn_tcp_close_stream(&cl, &rx, &s, now_ms, 1000) == ZN_STATUS_OK);
    CHECK(cl.closed == 1 && rx.entries[9].info.state == ZN_TCP_RX_FREE);
    advance(20, true);
    CHECK(cli[0].fin && cli[0].err == 0);
    /* The listener keeps listening. */
    CHECK(cli_connect(1, PORT) && ls.entries[1].info.queued == 1);
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_OK);
    advance(5, true);
    CHECK(cli[1].err == ERR_RST && ls.aborted == 1);
    CHECK(live_listen == base_listen);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_backlog(void) {
    start("backlog counts half-open and queued connections");
    zn_identity_t id = ident(2, 7);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    for (int i = 0; i < 4; i++)
        CHECK(cli_start(i, PORT));
    pump();
    CHECK(cli[0].connected && cli[1].connected && !cli[2].connected && !cli[3].connected);
    CHECK(cli[2].pcb->state == SYN_SENT && cli[3].pcb->state == SYN_SENT);
    CHECK(ls.entries[2].info.queued == 2 && backlog_consistent());
    CHECK(lpcb_of(2)->accepts_pending == 2);
    CHECK(signals(2, ZN_TCP_LISTEN_SIGNAL_ACCEPTABLE) == 1);
    /* Nothing more while full, even after the clients retransmit. */
    advance(4000, true);
    CHECK(!cli[2].connected && ls.entries[2].info.queued == 2 && ls.overflow == 0);
    zn_identity_t s0 = ident(10, 7);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s0) == ZN_STATUS_OK);
    CHECK(lpcb_of(2)->accepts_pending == 1 && backlog_consistent());
    /* One place free: exactly one more connection gets in. Stop there, before
     * the queued one has waited too long. */
    for (int k = 0; k < 55 && !cli[2].connected && !cli[3].connected; k++)
        advance(100, true);
    CHECK((cli[2].connected ? 1 : 0) + (cli[3].connected ? 1 : 0) == 1);
    CHECK(ls.entries[2].info.queued == 2 && backlog_consistent());
    /* Accept order is arrival order. */
    zn_identity_t s1 = ident(11, 7);
    struct tcp_pcb *first = ls.entries[2].queue[0].pcb;
    CHECK(first->remote_port == cli[1].pcb->local_port);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s1) == ZN_STATUS_OK);
    CHECK(zn_tcp_rx_pcb(&rx, &s1) == first);
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_OK);
    CHECK(ls.aborted >= 1);
    drain();
    CHECK(zn_tcp_close_abort(&cl, &rx, &s0) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_abort(&cl, &rx, &s1) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_before_adopt(void) {
    start("data and FIN before accept reach the reader");
    zn_identity_t id = ident(4, 7);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 4) == ZN_STATUS_OK);
    /* Data, then FIN, before accept: lwIP holds both as refused data. */
    CHECK(cli_connect(0, PORT));
    cli_send(0, 0, 200);
    advance(2, true);
    cli_close(0);
    advance(5, true);
    struct tcp_pcb *p0 = ls.entries[4].queue[0].pcb;
    CHECK(p0->refused_data != NULL && ls.entries[4].queue[0].fin == 0);
    /* FIN only: recorded by the queued recv handler. */
    CHECK(cli_connect(1, PORT));
    cli_close(1);
    advance(5, true);
    CHECK(ls.entries[4].info.queued == 2 && ls.entries[4].queue[1].fin == 1);
    CHECK(ls.entries[4].queue[1].pcb->refused_data == NULL);
    zn_identity_t s0 = ident(12, 7), s1 = ident(13, 7);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s0) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s1) == ZN_STATUS_OK);
    uint8_t buf[512];
    zn_status_t st;
    size_t n = stream_read(&s0, buf, sizeof buf, &st);
    /* lwIP dropped the FIN segment behind refused data; it comes back
     * with the client's retransmit. */
    CHECK(n == 200 && st == ZN_STATUS_WOULD_BLOCK);
    for (size_t k = 0; k < n; k++)
        CHECK(buf[k] == pattern((uint32_t)k));
    advance(4000, true);
    size_t z = 1;
    CHECK(zn_tcp_rx_read(&rx, &s0, buf, sizeof buf, &z) == ZN_STATUS_OK && z == 0);
    CHECK(zn_tcp_rx_read(&rx, &s1, buf, sizeof buf, &z) == ZN_STATUS_OK && z == 0);
    zn_tcp_rx_info_t ri;
    CHECK(zn_tcp_rx_info(&rx, &s1, &ri) == ZN_STATUS_OK && ri.fin == 1);
    CHECK(zn_tcp_close_stream(&cl, &rx, &s0, now_ms, 1000) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_stream(&cl, &rx, &s1, now_ms, 1000) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_lost(void) {
    start("a reset while queued removes one connection and keeps the rest");
    zn_identity_t id = ident(5, 7);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 4) == ZN_STATUS_OK);
    for (int i = 0; i < 3; i++)
        CHECK(cli_connect(i, PORT));
    CHECK(ls.entries[5].info.queued == 3);
    uint32_t old1 = ls.entries[5].queue[1].token, old2 = ls.entries[5].queue[2].token;
    struct tcp_pcb *p2 = ls.entries[5].queue[2].pcb;
    void (*errf)(void *, err_t) = p2->errf;
    cli_abort(0); /* RST to the first queued connection */
    pump();
    CHECK(ls.lost == 1 && ls.entries[5].info.queued == 2 && backlog_consistent());
    /* The others moved forward with new tokens. */
    CHECK(ls.entries[5].queue[1].pcb == p2 && ls.entries[5].queue[1].token != old2);
    CHECK(p2->callback_arg == (void *)(uintptr_t)ls.entries[5].queue[1].token);
    CHECK(ls.entries[5].queue[2].pcb == NULL && ls.entries[5].queue[2].token == 0);
    /* An err with a moved-from token is late and changes nothing. */
    errf((void *)(uintptr_t)old1, ERR_RST);
    errf((void *)(uintptr_t)old2, ERR_RST);
    CHECK(ls.late == 2 && ls.lost == 1 && ls.entries[5].info.queued == 2);
    zn_identity_t s1 = ident(14, 7), s2 = ident(15, 7);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s1) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s2) == ZN_STATUS_OK);
    CHECK(zn_tcp_rx_pcb(&rx, &s2) == p2);
    cli_send(2, 0, 10);
    advance(5, true);
    zn_tcp_rx_info_t ri;
    CHECK(zn_tcp_rx_info(&rx, &s2, &ri) == ZN_STATUS_OK && ri.queued == 10);
    CHECK(zn_tcp_close_abort(&cl, &rx, &s1) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_abort(&cl, &rx, &s2) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_half_open(void) {
    start("closing a listener aborts half-open handshakes and frees the port");
    zn_identity_t id = ident(6, 7);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 3) == ZN_STATUS_OK);
    CHECK(cli_connect(0, PORT)); /* one queued */
    /* Two more get as far as SYN-ACK; their final ACK is lost. */
    CHECK(cli_start(1, PORT) && cli_start(2, PORT));
    CHECK(pump_one() && pump_one()); /* both SYNs reach the listener */
    CHECK(wire_count == 2);          /* two SYN-ACKs */
    wire_head = wire_count = 0;
    struct tcp_pcb_listen *l = lpcb_of(6);
    CHECK(half_open(l) == 2 && l->accepts_pending == 3 && backlog_consistent());
    int32_t tcp_before = live_tcp;
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_OK);
    /* One queued and two half-open PCBs gone at once, each with a RST. */
    CHECK(ls.aborted == 3 && live_tcp == tcp_before - 3 && live_listen == base_listen);
    CHECK(wire_count == 3);
    for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next)
        CHECK(p->state != SYN_RCVD);
    /* The port is free at once for a new listener. */
    zn_identity_t id2 = ident(6, 7);
    CHECK(zn_tcp_listen_open(&ls, &id2, 7, HOST_ADDR, PORT, 3) == ZN_STATUS_OK);
    pump();
    CHECK(cli[0].err == ERR_RST);
    /* Clients still in SYN_SENT are reset or retry into the new listener;
     * nothing reaches it from the old one. */
    advance(8000, true);
    CHECK(ls.entries[6].info.queued <= 2 && backlog_consistent());
    CHECK(zn_tcp_listen_close(&ls, &id2) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_collision(void) {
    start("collisions are refused without affecting established users");
    zn_identity_t a = ident(7, 7);
    CHECK(zn_tcp_listen_open(&ls, &a, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    CHECK(cli_connect(0, PORT));
    zn_identity_t s = ident(16, 7);
    CHECK(zn_tcp_listen_accept(&ls, &a, &rx, &s) == ZN_STATUS_OK);
    /* Same port, same address. */
    zn_identity_t b = ident(8, 7);
    int32_t tcp_before = live_tcp, listen_before = live_listen;
    CHECK(zn_tcp_listen_open(&ls, &b, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_BUSY);
    /* A listener someone else made on the any address. */
    struct tcp_pcb *foreign = tcp_new_ip_type(IPADDR_TYPE_V4);
    CHECK(foreign != NULL);
    ip_set_option(foreign, SOF_REUSEADDR); /* lwIP alone would accept it */
    CHECK(tcp_bind(foreign, IP4_ADDR_ANY, PORT + 1) == ERR_OK);
    foreign = tcp_listen_with_backlog(foreign, 1);
    CHECK(foreign != NULL);
    listen_before = live_listen;
    CHECK(zn_tcp_listen_open(&ls, &b, 7, HOST_ADDR, PORT + 1, 2) == ZN_STATUS_BUSY);
    /* A client connection's local port (no SO_REUSEADDR): lwIP's bind check. */
    uint16_t cport = cli[0].pcb->local_port;
    CHECK(zn_tcp_listen_open(&ls, &b, 7, HOST_ADDR, cport, 2) == ZN_STATUS_BUSY);
    CHECK(ls.refused == 3 && live_tcp == tcp_before && live_listen == listen_before);
    CHECK(ls.entries[8].info.state == ZN_TCP_LISTEN_FREE);
    /* Everything established still works. */
    CHECK(ls.entries[7].info.state == ZN_TCP_LISTEN_OPEN && backlog_consistent());
    cli_send(0, 0, 50);
    advance(5, true);
    zn_tcp_rx_info_t ri;
    CHECK(zn_tcp_rx_info(&rx, &s, &ri) == ZN_STATUS_OK && ri.queued == 50 &&
          ri.state == ZN_TCP_RX_OPEN);
    CHECK(cli[0].err == 0);
    CHECK(cli_connect(1, PORT) && ls.entries[7].info.queued == 1);
    /* Another port is fine. */
    CHECK(zn_tcp_listen_open(&ls, &b, 7, HOST_ADDR, PORT + 2, 2) == ZN_STATUS_OK);
    tcp_close(foreign);
    CHECK(zn_tcp_listen_close(&ls, &a) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_close(&ls, &b) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_abort(&cl, &rx, &s) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_reuse(void) {
    start("a port is reused while accepted streams live and in TIME_WAIT");
    zn_identity_t a = ident(9, 7);
    CHECK(zn_tcp_listen_open(&ls, &a, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    CHECK(cli_connect(0, PORT));
    zn_identity_t s = ident(17, 7);
    CHECK(zn_tcp_listen_accept(&ls, &a, &rx, &s) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_close(&ls, &a) == ZN_STATUS_OK);
    /* The accepted stream outlives its listener. */
    CHECK(zn_tcp_rx_pcb(&rx, &s) != NULL && zn_tcp_rx_pcb(&rx, &s)->listener == NULL);
    zn_identity_t b = ident(9, 7);
    CHECK(zn_tcp_listen_open(&ls, &b, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    cli_send(0, 0, 20);
    advance(5, true);
    zn_tcp_rx_info_t ri;
    CHECK(zn_tcp_rx_info(&rx, &s, &ri) == ZN_STATUS_OK && ri.queued == 20);
    uint8_t buf[32];
    size_t n;
    CHECK(zn_tcp_rx_read(&rx, &s, buf, sizeof buf, &n) == ZN_STATUS_OK && n == 20);
    /* Our side closes first, so its PCB ends in TIME_WAIT. */
    CHECK(zn_tcp_close_stream(&cl, &rx, &s, now_ms, 1000) == ZN_STATUS_OK);
    advance(5, true);
    cli_close(0);
    advance(5, true);
    bool tw = false;
    for (struct tcp_pcb *p = tcp_tw_pcbs; p != NULL; p = p->next)
        tw = tw || p->local_port == PORT;
    CHECK(tw);
    CHECK(zn_tcp_listen_close(&ls, &b) == ZN_STATUS_OK);
    zn_identity_t c = ident(9, 7);
    CHECK(zn_tcp_listen_open(&ls, &c, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    CHECK(cli_connect(1, PORT) && ls.entries[9].info.queued == 1);
    CHECK(zn_tcp_listen_close(&ls, &c) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_epochs(void) {
    start("interface and VM epochs end listeners, not accepted streams");
    zn_identity_t a = ident(10, 7), b = ident(11, 8);
    CHECK(zn_tcp_listen_open(&ls, &a, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_open(&ls, &b, 8, HOST_ADDR, PORT + 1, 2) == ZN_STATUS_OK);
    CHECK(cli_connect(0, PORT) && cli_connect(1, PORT));
    zn_identity_t s = ident(18, 7);
    CHECK(zn_tcp_listen_accept(&ls, &a, &rx, &s) == ZN_STATUS_OK);
    CHECK(ls.entries[10].info.queued == 1);
    nsig = 0;
    CHECK(zn_tcp_listen_interface(&ls, 8) == 1);
    CHECK(signals(10, ZN_TCP_LISTEN_SIGNAL_ENDED) == 1 && signals(11, ~0u) == 0);
    zn_tcp_listen_info_t info;
    CHECK(zn_tcp_listen_info(&ls, &a, &info) == ZN_STATUS_OK);
    CHECK(info.state == ZN_TCP_LISTEN_ENDED && info.status == ZN_STATUS_CANCELLED &&
          info.reason == ZN_TCP_LISTEN_REASON_INTERFACE && info.queued == 0);
    zn_identity_t s2 = ident(19, 7);
    CHECK(zn_tcp_listen_accept(&ls, &a, &rx, &s2) == ZN_STATUS_CANCELLED);
    CHECK(ls.entries[10].pcb == NULL && ls.entries[10].token == 0);
    CHECK(zn_tcp_listen_interface(&ls, 8) == 0);
    advance(5, true);
    CHECK(cli[1].err == ERR_RST);
    /* The accepted stream is N31's: the listener's epoch does not end it. */
    CHECK(zn_tcp_rx_pcb(&rx, &s) != NULL && cli[0].err == 0);
    /* The ended entry holds its index until closed. */
    zn_identity_t a2 = ident(10, 8);
    CHECK(zn_tcp_listen_open(&ls, &a2, 8, HOST_ADDR, PORT, 2) == ZN_STATUS_BUSY);
    CHECK(zn_tcp_listen_close(&ls, &a) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_open(&ls, &a2, 8, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    /* VM reset frees every entry of another VM epoch, open or ended. */
    zn_identity_t c = ident(12, 8);
    c.vm_epoch = 2;
    CHECK(zn_tcp_listen_open(&ls, &c, 8, HOST_ADDR, PORT + 2, 2) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_interface(&ls, 9) == 3);
    zn_identity_t d = ident(13, 9);
    d.vm_epoch = 2;
    CHECK(zn_tcp_listen_open(&ls, &d, 9, HOST_ADDR, PORT + 3, 2) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_reset(&ls, 2) == 0);
    CHECK(ls.entries[10].info.state == ZN_TCP_LISTEN_FREE &&
          ls.entries[11].info.state == ZN_TCP_LISTEN_FREE);
    CHECK(ls.entries[12].info.state == ZN_TCP_LISTEN_ENDED &&
          ls.entries[13].info.state == ZN_TCP_LISTEN_OPEN);
    CHECK(zn_tcp_listen_reset(&ls, 3) == 1);
    CHECK(ls.entries[13].info.state == ZN_TCP_LISTEN_FREE && live_listen == base_listen);
    CHECK(zn_tcp_close_abort(&cl, &rx, &s) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_stale(void) {
    start("late accept, recv and err callbacks touch nothing");
    zn_identity_t id = ident(14, 7);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    struct tcp_pcb_listen *l = lpcb_of(14);
    tcp_accept_fn accept = l->accept;
    void *ltoken = l->callback_arg;
    CHECK(ltoken == (void *)(uintptr_t)ls.entries[14].token);
    CHECK(cli_connect(0, PORT));
    struct tcp_pcb *q = ls.entries[14].queue[0].pcb;
    tcp_recv_fn recv = q->recv;
    void *qtoken = q->callback_arg;
    zn_identity_t s = ident(20, 7);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s) == ZN_STATUS_OK);
    /* A queued token after accept: a late recv frees data and aborts only
     * the PCB it was given. */
    struct tcp_pcb *spare = tcp_new_ip_type(IPADDR_TYPE_V4);
    CHECK(spare != NULL);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, 10, PBUF_RAM);
    CHECK(recv(qtoken, spare, p, ERR_OK) == ERR_ABRT);
    CHECK(ls.late == 1 && zn_tcp_rx_pcb(&rx, &s) == q);
    /* A listener token after close: a late accept aborts its PCB. */
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_OK);
    spare = tcp_new_ip_type(IPADDR_TYPE_V4);
    CHECK(accept(ltoken, spare, ERR_OK) == ERR_ABRT && ls.late == 2);
    /* The index reused: the old token still does not match. */
    zn_identity_t id2 = ident(14, 7);
    CHECK(zn_tcp_listen_open(&ls, &id2, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    CHECK(lpcb_of(14)->callback_arg != ltoken);
    spare = tcp_new_ip_type(IPADDR_TYPE_V4);
    CHECK(accept(ltoken, spare, ERR_OK) == ERR_ABRT && ls.late == 3);
    CHECK(ls.entries[14].info.queued == 0 && backlog_consistent());
    /* lwIP without a PCB for a SYN reports ERR_MEM with NULL. */
    CHECK(accept(lpcb_of(14)->callback_arg, NULL, ERR_MEM) == ERR_OK && ls.no_pcb == 1);
    /* A queued token naming a slot past the queue is late. */
    void *beyond = (void *)(uintptr_t)(ls.counter << 8 | 0x80u | 14u << 2 | 3u);
    spare = tcp_new_ip_type(IPADDR_TYPE_V4);
    CHECK(recv(beyond, spare, NULL, ERR_OK) == ERR_ABRT && ls.late == 4);
    CHECK(zn_tcp_listen_close(&ls, &id2) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_abort(&cl, &rx, &s) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_handoff_refused(void) {
    start("a refused handoff leaves the connection queued");
    zn_identity_t id = ident(15, 7);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    CHECK(cli_connect(0, PORT));
    CHECK(cli_connect(1, PORT));
    /* The rx index is busy with the first stream. */
    struct tcp_pcb *first = ls.entries[15].queue[0].pcb;
    zn_identity_t s = ident(21, 7);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s) == ZN_STATUS_OK);
    CHECK(zn_tcp_rx_pcb(&rx, &s) == first);
    struct tcp_pcb *q = ls.entries[15].queue[0].pcb;
    uint32_t token = ls.entries[15].queue[0].token;
    zn_identity_t busy = ident(21, 7);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &busy) == ZN_STATUS_BUSY);
    zn_identity_t bad = ident(22, 7);
    bad.reserved = 1;
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &bad) == ZN_STATUS_INVALID);
    CHECK(ls.entries[15].info.queued == 1 && ls.entries[15].queue[0].pcb == q);
    CHECK(q->callback_arg == (void *)(uintptr_t)token && (q->flags & TF_BACKLOGPEND));
    CHECK(backlog_consistent());
    /* N31's adopt_pcb itself. */
    CHECK(zn_tcp_rx_adopt_pcb(NULL, &busy, q, 0) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_adopt_pcb(&rx, &busy, NULL, 0) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_adopt_pcb(&rx, &bad, q, 0) == ZN_STATUS_INVALID);
    CHECK(zn_tcp_rx_adopt_pcb(&rx, &busy, q, 0) == ZN_STATUS_BUSY);
    CHECK(q->callback_arg == (void *)(uintptr_t)token);
    zn_identity_t ok = ident(22, 7);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &ok) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_abort(&cl, &rx, &s) == ZN_STATUS_OK);
    CHECK(zn_tcp_close_abort(&cl, &rx, &ok) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_expiry(void) {
    start("a connection that waits too long is aborted and gives its place back");
    zn_identity_t id = ident(18, 7);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    uint32_t aborted = ls.aborted;
    /* A silent one, and 5 s later one with data that nobody reads. */
    CHECK(cli_connect(0, PORT));
    advance(5000, true);
    CHECK(cli_connect(1, PORT));
    cli_send(1, 0, 100);
    advance(10000, true);
    CHECK(cli_start(2, PORT)); /* late: its TCP gives up after about 20 s */
    pump();
    CHECK(!cli[2].connected && ls.entries[18].info.queued == 2);
    advance(4000, true); /* 19 s and 14 s */
    CHECK(ls.entries[18].info.queued == 2 && cli[0].err == 0);
    advance(1100, true); /* the first is past its 20 s */
    CHECK(cli[0].err == ERR_RST && cli[1].err == 0);
    CHECK(ls.aborted == aborted + 1 && backlog_consistent());
    advance(5000, true); /* and so is the second, which moved forward */
    CHECK(cli[1].err == ERR_RST && ls.aborted == aborted + 2 && backlog_consistent());
    /* Its place is free: the third one gets in with a later SYN. An accepted
     * stream has no such limit. */
    for (int k = 0; k < 200 && !cli[2].connected; k++)
        advance(100, true);
    CHECK(cli[2].connected && ls.entries[18].info.queued == 1);
    zn_identity_t s = ident(19, 7);
    CHECK(zn_tcp_listen_accept(&ls, &id, &rx, &s) == ZN_STATUS_OK);
    advance(30000, true);
    zn_tcp_rx_info_t ri;
    CHECK(cli[2].err == 0 && zn_tcp_rx_info(&rx, &s, &ri) == ZN_STATUS_OK);
    CHECK(zn_tcp_rx_pcb(&rx, &s) != NULL && ls.aborted == aborted + 2);
    /* A client that closed while it waited. */
    CHECK(cli_connect(3, PORT));
    cli_close(3);
    advance(5, true);
    CHECK(ls.entries[18].info.queued == 1);
    advance(20100, true);
    CHECK(ls.entries[18].info.queued == 0 && ls.aborted == aborted + 3 && backlog_consistent());
    CHECK(zn_tcp_close_abort(&cl, &rx, &s) == ZN_STATUS_OK);
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

static void case_alloc(void) {
    start("allocation failures leave nothing behind");
    zn_identity_t id = ident(16, 7);
    /* No PCB for the listener. */
    fail_type = MEMP_TCP_PCB;
    fail_at = 1;
    fail_len = 8; /* tcp_alloc retries after killing other PCBs */
    alloc_calls = 0;
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_NO_SPACE);
    /* No listening PCB. */
    fail_type = MEMP_TCP_PCB_LISTEN;
    fail_at = 1;
    alloc_calls = 0;
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_NO_SPACE);
    fail_at = 0;
    fail_type = MEMP_MAX;
    CHECK(live_tcp == base_tcp && live_listen == base_listen);
    CHECK(ls.entries[16].info.state == ZN_TCP_LISTEN_FREE);
    CHECK(zn_tcp_listen_open(&ls, &id, 7, HOST_ADDR, PORT, 2) == ZN_STATUS_OK);
    /* No PCB for an incoming SYN: lwIP reports it, the client retries. */
    CHECK(cli_start(0, PORT));
    fail_type = MEMP_TCP_PCB;
    fail_at = 1;
    alloc_calls = 0;
    pump();
    fail_at = 0;
    fail_type = MEMP_MAX;
    CHECK(ls.no_pcb == 1 && !cli[0].connected && backlog_consistent());
    advance(4000, true);
    CHECK(cli[0].connected && ls.entries[16].info.queued == 1);
    CHECK(zn_tcp_listen_close(&ls, &id) == ZN_STATUS_OK);
    drain();
    CHECK(no_leak());
    finish();
}

/* Random operations on two listeners against a simple model: queued and
 * accepted counts, backlog consistency and no leak at the end. */
static void case_random(void) {
    start("random connects, resets, accepts and closes keep the counts");
    unsigned seeds = 8, steps = 600, mismatches = 0;
    unsigned long accepted_total = 0;
    for (unsigned seed = 1; seed <= seeds; seed++) {
        rand_state = seed * 2654435761u;
        zn_identity_t lid[2];
        bool open[2] = {false, false};
        zn_identity_t sid[ZN_TCP_RX_INDICES];
        bool used[ZN_TCP_RX_INDICES] = {false};
        for (unsigned step = 0; step < steps; step++) {
            unsigned r = harness_rand() % 100;
            unsigned w = harness_rand() % 2;
            if (r < 10) {
                if (!open[w]) {
                    lid[w] = ident((uint16_t)(20 + w), 7);
                    zn_status_t st = zn_tcp_listen_open(&ls, &lid[w], 7, HOST_ADDR,
                                                        (uint16_t)(PORT + w),
                                                        (uint8_t)(1 + harness_rand() % 4));
                    open[w] = st == ZN_STATUS_OK;
                    if (st != ZN_STATUS_OK && st != ZN_STATUS_NO_SPACE)
                        mismatches++;
                }
            } else if (r < 15) {
                if (open[w]) {
                    if (zn_tcp_listen_close(&ls, &lid[w]) != ZN_STATUS_OK)
                        mismatches++;
                    open[w] = false;
                }
            } else if (r < 45) {
                int c = (int)(harness_rand() % CLIENTS);
                if (cli[c].pcb == NULL)
                    (void)cli_start(c, (uint16_t)(PORT + w));
            } else if (r < 55) {
                int c = (int)(harness_rand() % CLIENTS);
                if (cli[c].pcb != NULL) {
                    if (harness_rand() % 2)
                        cli_abort(c);
                    else
                        cli_close(c);
                }
            } else if (r < 80) {
                if (open[w]) {
                    unsigned k = harness_rand() % 8;
                    if (!used[k]) {
                        sid[k] = ident((uint16_t)k, 7);
                        uint8_t before = ls.entries[20 + w].info.queued;
                        zn_status_t st = zn_tcp_listen_accept(&ls, &lid[w], &rx, &sid[k]);
                        if (st == ZN_STATUS_OK) {
                            used[k] = true;
                            accepted_total++;
                            if (ls.entries[20 + w].info.queued != before - 1)
                                mismatches++;
                        } else if (st != ZN_STATUS_WOULD_BLOCK || before != 0) {
                            mismatches++;
                        }
                    }
                }
            } else if (r < 90) {
                unsigned k = harness_rand() % 8;
                if (used[k]) {
                    zn_status_t st = harness_rand() % 2
                                         ? zn_tcp_close_stream(&cl, &rx, &sid[k], now_ms, 1000)
                                         : zn_tcp_close_abort(&cl, &rx, &sid[k]);
                    if (st != ZN_STATUS_OK)
                        mismatches++;
                    used[k] = false;
                }
            } else {
                advance(1 + harness_rand() % 600, true);
            }
            pump();
            if (!backlog_consistent())
                mismatches++;
            for (unsigned x = 0; x < 2; x++)
                if (open[x] != (ls.entries[20 + x].info.state == ZN_TCP_LISTEN_OPEN))
                    mismatches++;
        }
        for (unsigned x = 0; x < 2; x++)
            if (open[x])
                zn_tcp_listen_close(&ls, &lid[x]);
        for (unsigned k = 0; k < 8; k++)
            if (used[k])
                zn_tcp_close_abort(&cl, &rx, &sid[k]);
        drain();
        zn_tcp_close_poll(&cl, now_ms);
        if (!no_leak())
            mismatches++;
    }
    printf("note random: %u seeds, %u steps, %lu accepted, %u mismatches\n", seeds, steps,
           accepted_total, mismatches);
    CHECK(mismatches == 0 && accepted_total > 0);
    finish();
}

int main(void) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    case_args();
    case_accept();
    case_backlog();
    case_before_adopt();
    case_lost();
    case_half_open();
    case_collision();
    case_reuse();
    case_epochs();
    case_stale();
    case_handoff_refused();
    case_expiry();
    case_alloc();
    case_random();
    if (failures != 0) {
        printf("%d failures\n", failures);
        return 1;
    }
    printf("tcp listen host tests: ok\n");
    return 0;
}

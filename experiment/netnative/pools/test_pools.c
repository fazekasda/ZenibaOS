/* N55: lwIP pool experiments over the real N31 to N54 stream files and two
 * actual N40 verified transfers.
 *
 * One run covers one lwIP configuration (stock or proposed, see
 * include/<name>/lwipopts.h), sanitized or plain. The N40 transfer harness
 * (transfer_cases.c, test_transfer.c with only its main renamed) supplies the
 * verified TLS servers, the transfers and the fake port. This file adds:
 *
 *   - synthetic raw TCP peers. They are written at packet level, so a peer
 *     owns no lwIP PCB, pbuf or heap block and every pool figure below is
 *     the device's. A peer connects, sends and retransmits like a TCP
 *     sender, acknowledges or stays silent, advertises any window, closes,
 *     and resets. The device answers through the N54 listener, the N31
 *     receive table, the N32 send and the N33 close;
 *   - lwIP's own counters for the heap, each pool, and (with a counters-only
 *     patch of a copy of tcp.c) each way tcp_alloc can kill a connection;
 *   - scenarios that print "ok   <name>" or "FAIL <name>: <reason>" and
 *     "note ..." lines with the peaks. The run ends with
 *     "pools host tests: ok".
 *
 * The test pools carry the harness servers' two PCBs and two listeners on
 * top of the device's (include/pools_common.h). Where no transfer runs, two
 * idle PCBs stand in for the servers, so the device limit is the same in
 * every scenario. The servers also queue data in the shared heap, so heap
 * peaks in scenarios with transfers are upper bounds for the device.
 *
 * Synthetic data only.
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lwip/stats.h"
#include "lwip/timeouts.h"
#include "tcp_listen.h"
#include "tcp_rx.h"

#ifndef POOLS_NAME
#error "POOLS_NAME names the configuration"
#endif

static void pools_route(void);

/* The receive limits a scenario wants replace those the N36 and N40 starts
 * pass (1024 and 12, then TCP_WND and 2 * (TCP_WND / TCP_MSS) + 8). */
static uint32_t lim_stream, lim_pool;
static zn_status_t pools_rx_init(zn_tcp_rx_t *r, void (*signal)(void *, uint16_t, uint32_t, uint32_t),
                                 void *ctx, uint32_t smax, uint32_t pmax) {
    return zn_tcp_rx_init(r, signal, ctx, lim_stream != 0 ? lim_stream : smax,
                          lim_pool != 0 ? lim_pool : pmax);
}
#define zn_tcp_rx_init pools_rx_init
/* Every tick of the N36 harness runs the peers after lwIP's timers. */
#define sys_check_timeouts() do { sys_check_timeouts(); pools_route(); } while (0)
#include "transfer_cases.c"
#undef sys_check_timeouts
#undef zn_tcp_rx_init

/* The counters the build adds to a copy of tcp.c. POOLS_BLIND hides them from
 * the cases, the planted fault that proves a case reads them. */
extern unsigned zp_kill_prio, zp_kill_timewait, zp_kill_state[2];
#ifdef POOLS_BLIND
#define KP() 0u
#else
#define KP() zp_kill_prio
#endif

#define PORT_A 9000 /* durable peers */
#define PORT_B 8080 /* transient page connections */
#define PEER_BYTE0 10
#define NPEER 32
#define PEER_MSS 800
#define DUR_BASE 16
#define NDUR 16

#define F_FIN 0x01
#define F_SYN 0x02
#define F_RST 0x04
#define F_PSH 0x08
#define F_ACK 0x10

/* ---- synthetic raw TCP peers -------------------------------------------- */

enum { PS_FREE, PS_SYN, PS_EST, PS_RST };

typedef struct {
    int st;
    uint16_t lport, dport;
    uint32_t iss, snd_una, snd_nxt, rcv_nxt, dwnd, fin_seq;
    uint16_t adv;      /* window advertised to the device */
    bool ack_data;     /* acknowledge what the device sends; else stay silent */
    bool want_fin, fin_sent, dev_fin, close_on_fin;
    uint32_t tx_total, tx_pos; /* payload to send, payload sent for the first time */
    uint32_t rto, last_prog, probe_at, syn_ms, syn_rto, est_ms, done_ms;
    uint32_t rx_bytes, rx_bad, retx, syn_tries, probes, zero_wnd;
} wpeer_t;

static wpeer_t wp[NPEER];
static uint32_t peer_drops; /* frames the device had no pool pbuf for */
static uint32_t port_ctr;

static uint8_t pat(unsigned who, uint32_t off) { return (uint8_t)(off * 131u + who * 29u + (off >> 8)); }

static uint32_t be32(const uint8_t *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}
static void put16(uint8_t *p, unsigned v) {
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}
static void put32(uint8_t *p, uint32_t v) {
    put16(p, v >> 16);
    put16(p + 2, v & 0xffff);
}

static void inject(const uint8_t *b, unsigned len) {
    struct pbuf *q = pbuf_alloc(PBUF_RAW, (u16_t)len, PBUF_POOL);
    if (q == NULL) {
        peer_drops++;
        return;
    }
    pbuf_take(q, b, (u16_t)len);
    if (nif.input(q, &nif) != ERR_OK)
        pbuf_free(q);
}

static void emit(unsigned i, uint8_t flags, uint32_t seq, uint32_t poff, unsigned len) {
    wpeer_t *p = &wp[i];
    uint8_t b[1600];
    unsigned tl = 20 + ((flags & F_SYN) != 0 ? 4 : 0);
    unsigned total = 20 + tl + len;
    memset(b, 0, 40);
    b[0] = 0x45;
    put16(b + 2, total);
    b[6] = 0x40;
    b[8] = 64;
    b[9] = 6;
    b[12] = 10, b[15] = 2; /* 10.0.0.2 */
    b[16] = 10, b[19] = 1; /* 10.0.0.1 */
    uint8_t *t = b + 20;
    put16(t, p->lport);
    put16(t + 2, p->dport);
    put32(t + 4, seq);
    put32(t + 8, (flags & F_ACK) != 0 ? p->rcv_nxt : 0);
    t[12] = (uint8_t)((tl / 4) << 4);
    t[13] = flags;
    put16(t + 14, p->adv);
    if ((flags & F_SYN) != 0) {
        t[20] = 2, t[21] = 4;
        put16(t + 22, PEER_MSS);
    }
    for (unsigned n = 0; n < len; n++)
        b[20 + tl + n] = pat(i, poff + n);
    inject(b, total);
}

static void wp_connect(unsigned i, uint16_t dport) {
    wpeer_t *p = &wp[i];
    memset(p, 0, sizeof *p);
    p->st = PS_SYN;
    p->lport = (uint16_t)(41000 + (port_ctr++ % 20000));
    p->dport = dport;
    p->iss = 1000u * (i + 1) + (uint32_t)now_ms;
    p->snd_una = p->snd_nxt = p->iss;
    p->adv = 8192;
    p->ack_data = true;
    p->syn_ms = now_ms;
    p->syn_rto = 1000;
    p->syn_tries = 1;
    emit(i, F_SYN, p->iss, 0, 0);
    p->snd_nxt = p->iss + 1;
}

static void wp_free(unsigned i) { memset(&wp[i], 0, sizeof wp[i]); }

static void wp_input(const uint8_t *b, unsigned len) {
    unsigned ihl = (b[0] & 15u) * 4u;
    if (len < ihl + 20 || b[9] != 6)
        return;
    unsigned total = (unsigned)b[2] << 8 | b[3];
    const uint8_t *t = b + ihl;
    unsigned sport = (unsigned)t[0] << 8 | t[1], dport = (unsigned)t[2] << 8 | t[3];
    uint32_t seq = be32(t + 4), ack = be32(t + 8);
    unsigned doff = (t[12] >> 4) * 4u;
    uint8_t flags = t[13];
    unsigned wnd = (unsigned)t[14] << 8 | t[15];
    unsigned plen = total > ihl + doff ? total - ihl - doff : 0;
    unsigned i;
    for (i = 0; i < NPEER; i++)
        if (wp[i].st != PS_FREE && wp[i].lport == dport && wp[i].dport == sport)
            break;
    if (i == NPEER)
        return;
    wpeer_t *p = &wp[i];
    if ((flags & F_RST) != 0) {
        p->st = PS_RST;
        p->done_ms = now_ms;
        return;
    }
    if (p->st == PS_SYN) {
        if ((flags & (F_SYN | F_ACK)) == (F_SYN | F_ACK) && ack == p->iss + 1) {
            p->rcv_nxt = seq + 1;
            p->snd_una = p->snd_nxt = ack;
            p->dwnd = wnd;
            p->st = PS_EST;
            p->est_ms = now_ms;
            p->rto = 1000;
            p->last_prog = now_ms;
            emit(i, F_ACK, p->snd_nxt, 0, 0);
        }
        return;
    }
    if (p->st != PS_EST)
        return;
    if ((flags & F_ACK) != 0) {
        if ((int32_t)(ack - p->snd_una) > 0 && (int32_t)(ack - p->snd_nxt) <= 0) {
            p->snd_una = ack;
            p->rto = 1000;
            p->last_prog = now_ms;
        }
        p->dwnd = wnd;
        if (wnd == 0)
            p->zero_wnd++;
    }
    if (plen > 0 || (flags & F_FIN) != 0) {
        if (!p->ack_data)
            return;
        if (seq == p->rcv_nxt && !(p->adv == 0 && plen > 0)) {
            for (unsigned n = 0; n < plen; n++)
                if (t[doff + n] != pat(i, p->rx_bytes + n))
                    p->rx_bad++;
            p->rcv_nxt += plen;
            p->rx_bytes += plen;
            if ((flags & F_FIN) != 0) {
                p->rcv_nxt++;
                p->dev_fin = true;
                if (p->close_on_fin)
                    p->want_fin = true;
            }
        }
        emit(i, F_ACK, p->snd_nxt, 0, 0);
    }
}

static void wp_tick(unsigned i) {
    wpeer_t *p = &wp[i];
    if (p->st == PS_SYN) {
        if (now_ms - p->syn_ms >= p->syn_rto) {
            emit(i, F_SYN, p->iss, 0, 0);
            p->syn_ms = now_ms;
            p->syn_rto = p->syn_rto < 8000 ? p->syn_rto * 2 : p->syn_rto;
            p->syn_tries++;
        }
        return;
    }
    if (p->st != PS_EST)
        return;
    uint32_t in_flight = p->snd_nxt - p->snd_una;
    while (p->tx_pos < p->tx_total) {
        if (in_flight >= p->dwnd)
            break;
        uint32_t seg = p->tx_total - p->tx_pos;
        if (seg > PEER_MSS)
            seg = PEER_MSS;
        if (seg > p->dwnd - in_flight)
            seg = p->dwnd - in_flight;
        if (in_flight == 0)
            p->last_prog = now_ms;
        emit(i, F_ACK | F_PSH, p->snd_nxt, p->tx_pos, seg);
        p->tx_pos += seg;
        p->snd_nxt += seg;
        in_flight += seg;
    }
    if (p->tx_pos < p->tx_total && p->dwnd == 0 && in_flight == 0 && now_ms >= p->probe_at) {
        emit(i, F_ACK | F_PSH, p->snd_nxt, p->tx_pos, 1);
        p->tx_pos++;
        p->snd_nxt++;
        p->probes++;
        p->probe_at = now_ms + 1500;
        p->last_prog = now_ms;
        in_flight = 1;
    }
    if (p->want_fin && !p->fin_sent && p->tx_pos == p->tx_total && in_flight == 0) {
        p->fin_seq = p->snd_nxt;
        emit(i, F_ACK | F_FIN, p->snd_nxt, 0, 0);
        p->snd_nxt++;
        p->fin_sent = true;
        p->last_prog = now_ms;
        in_flight = 1;
    }
    if (in_flight > 0 && now_ms - p->last_prog >= p->rto) {
        if (p->fin_sent && p->snd_una == p->fin_seq) {
            emit(i, F_ACK | F_FIN, p->fin_seq, 0, 0);
        } else {
            uint32_t out = p->snd_nxt - p->snd_una - (p->fin_sent ? 1u : 0u);
            if (out > PEER_MSS)
                out = PEER_MSS;
            emit(i, F_ACK | F_PSH, p->snd_una, p->snd_una - p->iss - 1, out);
        }
        p->retx++;
        p->rto = p->rto < 16000 ? p->rto * 2 : p->rto;
        p->last_prog = now_ms;
    }
}

static bool peer_acked_all(unsigned i) {
    const wpeer_t *p = &wp[i];
    return p->st == PS_EST && p->tx_pos == p->tx_total && p->snd_una == p->snd_nxt;
}

static bool dst_is_peer(const uint8_t *b, unsigned len) {
    return len >= 20 && b[16] == 10 && b[17] == 0 && b[18] == 0 && b[19] == 2;
}

/* ---- the census and the peaks ------------------------------------------- */

typedef struct {
    uint32_t est, syn, closing, tw, dev; /* highest of each, device PCBs only */
    uint32_t refused_pbufs;
} peaks_t;
static peaks_t pk;

static bool harness_pcb(const struct tcp_pcb *p) {
    return p->local_port == PORT_HTTPS || p->local_port == PORT_TLS;
}

static void census(void) {
    uint32_t est = 0, syn = 0, closing = 0, tw = 0;
    for (const struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
        if (harness_pcb(p))
            continue;
        if (p->state == SYN_RCVD || p->state == SYN_SENT)
            syn++;
        else if (p->state == ESTABLISHED || p->state == CLOSE_WAIT)
            est++;
        else
            closing++;
    }
    for (const struct tcp_pcb *p = tcp_tw_pcbs; p != NULL; p = p->next)
        tw++;
    uint32_t dev = est + syn + closing + tw;
    if (est > pk.est) pk.est = est;
    if (syn > pk.syn) pk.syn = syn;
    if (closing > pk.closing) pk.closing = closing;
    if (tw > pk.tw) pk.tw = tw;
    if (dev > pk.dev) pk.dev = dev;
}

static void stats_reset(void) {
    for (int i = 0; i < MEMP_MAX; i++) {
        lwip_stats.memp[i]->max = lwip_stats.memp[i]->used;
        lwip_stats.memp[i]->err = 0;
    }
    lwip_stats.mem.max = lwip_stats.mem.used;
    lwip_stats.mem.err = 0;
    memset(&pk, 0, sizeof pk);
    peer_drops = 0;
    zp_kill_prio = zp_kill_timewait = 0;
    zp_kill_state[0] = zp_kill_state[1] = 0;
}

#define MP(t) (lwip_stats.memp[t])

/* Hands the frames addressed to a peer to the peer. A peer's reply goes
 * straight into the device, which can answer at once, so repeat until none
 * is left; the N40 pump would otherwise loop them back into the stack and drop
 * them there. */
static void route_frames(void) {
    for (unsigned guard = 0; guard < 256; guard++) {
        bool any = false;
        unsigned n = wire_count;
        for (unsigned k = 0; k < n; k++) {
            struct frame f = wire[wire_head];
            wire_head = (wire_head + 1) % WIRE_SLOTS;
            wire_count--;
            if (dst_is_peer(f.data, f.len)) {
                wp_input(f.data, f.len);
                any = true;
            } else {
                wire[(wire_head + wire_count) % WIRE_SLOTS] = f;
                wire_count++;
            }
        }
        if (!any)
            break;
    }
}

static void pools_route(void) {
    route_frames();
    for (unsigned i = 0; i < NPEER; i++)
        wp_tick(i);
    route_frames();
    census();
}

/* ---- device side: listeners, durable streams, owners -------------------- */

static zn_tcp_listen_t ls;
static zn_identity_t lid[2];
static bool lopen[2];

typedef struct {
    bool used, closed, lost;
    zn_identity_t id;
    int peer;
    uint8_t buf[1024];
    unsigned have, off;
    uint32_t rate;       /* bytes read per tick; 0 stalls the reader */
    bool echo;           /* write back what was read */
    uint32_t gen_total, gen_pos; /* bytes of pattern to send on their own */
    uint32_t cap;        /* accepted-and-unacked bytes allowed; 0 for the send buffer */
    uint32_t close_after; /* close once this many bytes were read; 0 never */
    uint64_t got, wrote;
    uint32_t blocked;    /* writes that returned WOULD_BLOCK or an error */
    zn_tcp_tx_t tx;
} dur_t;

static dur_t dur[NDUR];

static uint32_t pools_sent(void *ctx, uint16_t index, struct tcp_pcb *pcb, uint16_t len) {
    if (index >= DUR_BASE)
        return zn_tcp_tx_sent(&dur[index - DUR_BASE].tx, pcb, len);
    return tx_sent(ctx, index, pcb, len);
}
static uint32_t pools_poll(void *ctx, uint16_t index, struct tcp_pcb *pcb) {
    if (index >= DUR_BASE)
        return zn_tcp_tx_poll(&dur[index - DUR_BASE].tx, pcb);
    return tx_poll(ctx, index, pcb);
}

static zn_identity_t ident(uint16_t index) {
    return (zn_identity_t){.vm_epoch = 1, .generation = 3, .interface_epoch = 7,
                           .sequence = sequence++, .index = index, .slot = 2, .reserved = 0};
}

static bool open_listener(unsigned which, uint16_t port, uint8_t backlog) {
    lid[which] = ident((uint16_t)(8 + which));
    lopen[which] = zn_tcp_listen_open(&ls, &lid[which], 7, HOST_ADDR, port, backlog) == ZN_STATUS_OK;
    return lopen[which];
}

/* Moves the oldest queued connection of a listener to a durable slot. */
static zn_status_t take(unsigned which, unsigned slot, int peer) {
    dur_t *d = &dur[slot];
    zn_identity_t sid = ident((uint16_t)(DUR_BASE + slot));
    zn_status_t st = zn_tcp_listen_accept(&ls, &lid[which], &rx, &sid);
    if (st != ZN_STATUS_OK)
        return st;
    memset(d, 0, sizeof *d);
    d->used = true;
    d->id = sid;
    d->peer = peer;
    d->rate = 1024;
    zn_tcp_tx_init(&d->tx);
    return ZN_STATUS_OK;
}

static void dur_step(dur_t *d) {
    if (!d->used || d->closed)
        return;
    fake_lock(NULL);
    zn_tcp_rx_info_t ri;
    if (__real_zn_tcp_rx_info(&rx, &d->id, &ri) == ZN_STATUS_OK && ri.state == ZN_TCP_RX_LOST)
        d->lost = true;
    if (d->rate != 0 && d->have == d->off) {
        size_t n = 0;
        size_t want = d->rate < sizeof d->buf ? d->rate : sizeof d->buf;
        if (zn_tcp_rx_read(&rx, &d->id, d->buf, want, &n) == ZN_STATUS_OK && n > 0) {
            d->have = (unsigned)n;
            d->off = 0;
            d->got += n;
        }
    }
    bool room = d->cap == 0 || d->tx.in_flight < d->cap;
    if (d->echo && d->off < d->have && room) {
        uint32_t w = 0;
        zn_status_t st = zn_tcp_tx_write(&d->tx, zn_tcp_rx_pcb(&rx, &d->id), d->buf + d->off,
                                         d->have - d->off, &w);
        if (st == ZN_STATUS_OK && w > 0) {
            d->off += w;
            d->wrote += w;
        } else {
            d->blocked++;
        }
    } else if (!d->echo) {
        d->off = d->have;
    }
    if (d->gen_pos < d->gen_total && room) {
        uint8_t g[512];
        uint32_t n = d->gen_total - d->gen_pos;
        if (n > sizeof g)
            n = sizeof g;
        if (d->cap != 0 && d->cap - d->tx.in_flight < n)
            n = d->cap - d->tx.in_flight;
        for (uint32_t k = 0; k < n; k++)
            g[k] = pat((unsigned)d->peer, d->gen_pos + k);
        uint32_t w = 0;
        zn_status_t st = zn_tcp_tx_write(&d->tx, zn_tcp_rx_pcb(&rx, &d->id), g, n, &w);
        if (st == ZN_STATUS_OK && w > 0) {
            d->gen_pos += w;
            d->wrote += w;
        } else {
            d->blocked++;
        }
    }
    fake_unlock(NULL);
    if (d->close_after != 0 && d->got >= d->close_after && d->gen_pos >= d->gen_total &&
        d->off == d->have) {
        zn_tcp_close_stream(&cl, &rx, &d->id, now_ms, 1000);
        d->closed = true;
    }
}

static void durs_step(void) {
    for (unsigned k = 0; k < NDUR; k++)
        dur_step(&dur[k]);
}

/* One millisecond: the durable owners, then the N40 step (which runs the
 * transfers, the servers, the close table and lwIP's tick). */
static struct owner *g_o;
static unsigned g_n;

static void pstep(struct owner *o, unsigned slots) {
    durs_step();
    if (slots > 0) {
        step_all(o, slots);
    } else {
        zn_tcp_close_poll(&cl, now_ms);
        tick();
    }
}

static void idle_ms(unsigned n) {
    for (unsigned k = 0; k < n; k++)
        pstep(g_o, g_n);
}

/* ---- scenario scaffolding ----------------------------------------------- */

static struct tcp_pcb *ballast[POOLS_HARNESS_PCBS];
static unsigned parked;
static char scen[160];

static bool world_live;
static void world_end(void);

/* servers: how many of the harness servers the scenario uses; the PCBs of the others are parked so the device limit is exact. */
static void world_start(const char *name, uint32_t smax, uint32_t pmax, unsigned servers) {
    if (world_live)
        world_end();
    snprintf(scen, sizeof scen, "[%s] %s", POOLS_NAME, name);
    lim_stream = smax;
    lim_pool = pmax;
    t_start(scen, LEAF_GOOD);
    nif.chksum_flags = NETIF_CHECKSUM_DISABLE_ALL;
    base_heap = live_heap;
    base_pool = live_pool;
    base_tcp = live_tcp;
    world_live = true;
    zn_tcp_rx_hooks_t hooks = {pools_sent, pools_poll, NULL};
    zn_tcp_rx_hooks(&rx, &hooks);
    zn_tcp_listen_init(&ls, ignore, NULL);
    memset(wp, 0, sizeof wp);
    memset(dur, 0, sizeof dur);
    lopen[0] = lopen[1] = false;
    parked = POOLS_HARNESS_PCBS - servers;
    for (unsigned i = 0; i < parked; i++)
        ballast[i] = tcp_new();
    stats_reset();
}

static bool leak_free(void) {
    if (live_heap != base_heap || live_pool != base_pool || live_tcp != base_tcp) {
        printf("     live heap %d (start %d), pool %d (start %d), tcp %d (start %d)\n", live_heap,
               base_heap, live_pool, base_pool, live_tcp, base_tcp);
        return false;
    }
    return true;
}

static void world_end(void) {
    world_live = false;
    for (unsigned k = 0; k < NDUR; k++)
        if (dur[k].used && !dur[k].closed)
            zn_tcp_close_abort(&cl, &rx, &dur[k].id);
    for (unsigned w = 0; w < 2; w++)
        if (lopen[w])
            zn_tcp_listen_close(&ls, &lid[w]);
    memset(wp, 0, sizeof wp);
    for (unsigned i = 0; i < parked; i++)
        if (ballast[i] != NULL)
            tcp_close(ballast[i]);
    memset(ballast, 0, sizeof ballast);
    parked = 0;
    lim_stream = lim_pool = 0;
    t_drain();
}

static void report(const char *tag) {
    printf("note %s %s: PCBs %u/%d (est %u syn %u closing %u tw %u) pool pbufs %u/%d "
           "segs %u/%d heap %u/%d(host layout) errs pcb %u pool %u seg %u heap %u "
           "kills prio %u state %u/%u tw %u rx held %u/%u refused %u peer-drops %u\n",
           POOLS_NAME, tag, pk.dev, POOLS_DEV_TCP_PCB, pk.est, pk.syn, pk.closing, pk.tw,
           (unsigned)MP(MEMP_PBUF_POOL)->max, POOLS_DEV_PBUF_POOL, (unsigned)MP(MEMP_TCP_SEG)->max,
           POOLS_DEV_TCP_SEG, (unsigned)lwip_stats.mem.max, POOLS_DEV_MEM_SIZE,
           (unsigned)MP(MEMP_TCP_PCB)->err, (unsigned)MP(MEMP_PBUF_POOL)->err,
           (unsigned)MP(MEMP_TCP_SEG)->err, (unsigned)lwip_stats.mem.err, KP(),
           zp_kill_state[0], zp_kill_state[1], zp_kill_timewait, rx.peak_pbufs, rx.pool_pbufs_max,
           rx.refused, peer_drops);
}

/* Runs until pred holds or the budget of ms ends. */
#define WAIT(cond, ms, o, n)                                                  \
    do {                                                                      \
        for (unsigned w_ = 0; w_ < (ms) && !(cond); w_++)                     \
            pstep((o), (n));                                                  \
    } while (0)

/* ---- cases -------------------------------------------------------------- */

#define NOW_TW() (tcp_tw_pcbs != NULL)

/* Peer i connects to a listener (0: PORT_A, 1: PORT_B) and the owner takes the
 * connection into durable slot slot. False when it was not taken in ms. */
static bool join(unsigned i, unsigned which, unsigned slot, unsigned ms) {
    wp_connect(i, which == 0 ? PORT_A : PORT_B);
    for (unsigned t = 0; t < ms; t++) {
        pstep(g_o, g_n);
        if (wp[i].st == PS_EST && take(which, slot, (int)i) == ZN_STATUS_OK)
            return true;
    }
    return false;
}

static unsigned queued_on(unsigned which) { return ls.entries[lid[which].index].info.queued; }

static bool echoed(unsigned i) { return wp[i].rx_bytes == wp[i].tx_total && wp[i].rx_bad == 0; }

/* Both transfers on the N40 bodies, slowly read so they stay open. */
static void open_pair(struct owner *o, uint32_t rate) {
    body_len_for[0] = 30000;
    body_len_for[1] = 24000;
    pace = 128;
    body_seed_for[0] = 21;
    body_seed_for[1] = 22;
    chunked_for[1] = 1;
    o[0] = (struct owner){FNV0, 0, rate};
    o[1] = (struct owner){FNV0, 0, rate};
}

static bool pair_ok(const struct owner *o) {
    for (unsigned k = 0; k < 2; k++) {
        zt_state_t st;
        if (!zt_state(k, &st) || st.code != 0)
            return false;
        unsigned server = SERVERS;
        for (unsigned i = 0; i < SERVERS; i++)
            if (hs[i].peer_port == cs[k].port)
                server = i;
        if (server == SERVERS || st.detail != body_len_for[server] ||
            o[k].digest != body_digest_for[server] || count_gets(&hs[server]) != 1)
            return false;
    }
    return true;
}

/* The N40 pair alone: two verified paced transfers. */
static void sc_pair(void) {
    world_start("two verified transfers", 0, 0, 2);
    body_len_for[0] = 20000;
    body_len_for[1] = 12345;
    pace = 128;
    body_seed_for[0] = 11;
    body_seed_for[1] = 12;
    chunked_for[1] = 1;
    struct owner o[2] = {{FNV0, 0, 300}, {FNV0, 0, 1000}};
    g_o = o;
    g_n = 2;
    int32_t rings[2] = {1024, 512};
    for (unsigned k = 0; k < 2; k++)
        CHECK(open_slot(k, "https://TLS.test:8443/paced/n", rings[k], 1) == 0);
    for (int guard = 0; guard < 300000 && !all_ended(2); guard++)
        pstep(o, 2);
    CHECK(all_ended(2));
    CHECK(pair_ok(o));
    report("two verified transfers");
    CHECK(pk.dev <= POOLS_DEV_TCP_PCB);
    CHECK(KP() == 0 && zp_kill_state[0] == 0 && zp_kill_state[1] == 0);
    CHECK(MP(MEMP_TCP_PCB)->err == 0 && MP(MEMP_PBUF_POOL)->err == 0 && lwip_stats.mem.err == 0);
    g_o = NULL;
    g_n = 0;
    world_end();
    CHECK(leak_free());
    finish();
}

/* The design's model: 4 durable peers, 2 legacy transfers, 1 transient page
 * connection, 2 pending and 1 closing. The 2 transfers connect last, after
 * every other peer holds its PCB, as when SYNs arrive before the legacy
 * request. Fits the proposed pools exactly; stock cannot hold it. */
static void model_variant(uint32_t cap, bool xfers) {
    const bool fits = POOLS_FIT;
    char nm[128];
    if (cap == 0 && xfers)
        snprintf(nm, sizeof nm, "full model: 4 durable, 2 transfers, page, 2 pending, 1 closing");
    else
        snprintf(nm, sizeof nm, "full model%s with %u B unacknowledged per durable peer",
                 xfers ? "" : " without the transfers", (unsigned)cap);
    world_start(nm, 0, 0, xfers ? 2 : 0);
    struct owner o[2];
    open_pair(o, 25);
    g_o = o;
    g_n = 0;
    CHECK(open_listener(0, PORT_A, 1) && open_listener(1, PORT_B, 1));
    unsigned joined = 0;
    for (unsigned k = 0; k < 4; k++) {
        if (join(k, 0, k, 2500)) {
            joined++;
            dur[k].echo = true;
            dur[k].cap = cap;
            wp[k].tx_total = 3000;
        }
    }
    bool page1 = join(4, 1, 4, 2500);
    if (page1) { /* served and closed by the device first: TIME_WAIT */
        dur[4].close_after = 200;
        dur[4].gen_total = 600;
        wp[4].tx_total = 200;
        wp[4].close_on_fin = true;
        WAIT(NOW_TW(), 3000, g_o, g_n);
    }
    bool page2 = join(5, 1, 5, 2500); /* the transient connection that stays */
    if (page2) {
        dur[5].echo = true;
        dur[5].cap = cap;
        wp[5].tx_total = 200;
    }
    wp_connect(6, PORT_A); /* pending: queued, never taken in this run */
    wp_connect(7, PORT_B);
    idle_ms(1500);
    unsigned pending = queued_on(0) + queued_on(1);
    uint32_t setup_peak = lwip_stats.mem.max, setup_err = lwip_stats.mem.err;
    lwip_stats.mem.max = lwip_stats.mem.used; /* the data phase alone from here */
    for (unsigned k = 0; xfers && k < 2; k++)
        CHECK(open_slot(k, "https://TLS.test:8443/paced/n", k == 0 ? 1024 : 512, 1) == 0);
    g_n = xfers ? 2 : 0;
    for (int ms = 0; ms < (xfers ? 30000 : 4000) && !(xfers && all_ended(2)); ms++) {
        if (ms == 0 || ms == 600)
            for (unsigned k = 0; k < 4; k++)
                if (dur[k].used)
                    wp[k].tx_total += 2048;
        pstep(o, 2);
    }
    idle_ms(3000);
    unsigned echoed_n = 0;
    for (unsigned k = 0; k < 4; k++)
        if (dur[k].used && echoed(k) && !dur[k].lost)
            echoed_n++;
    bool xfer = !xfers || (all_ended(2) && pair_ok(o));
    printf("note %s model outcome: durable %u/4 (%u echoed whole), page %d+%d, pending %u/2, "
           "transfers ok %d\n",
           POOLS_NAME, joined, echoed_n, page1, page2, pending, xfer);
    report(nm);
    printf("note %s %s: heap of %d (host layout): setup peak %u, %u allocation failures; \n"
           "     data phase peak %u, %u allocation failures (harness servers included)\n",
           POOLS_NAME, nm, POOLS_DEV_MEM_SIZE, (unsigned)setup_peak, (unsigned)setup_err,
           (unsigned)lwip_stats.mem.max, (unsigned)lwip_stats.mem.err);
    bool all_up = joined == 4 && page1 && page2 && pending == 2;
    if (fits) {
        CHECK(all_up && echoed_n == 4 && xfer);
        CHECK(pk.dev == (xfers ? 10u : 8u));
        CHECK(MP(MEMP_TCP_PCB)->err == 0 && MP(MEMP_PBUF_POOL)->err == 0);
        CHECK(MP(MEMP_TCP_SEG)->err == 0);
        /* A 16 kB heap, or no transfers on 8000, never fails an allocation. On 8000
         * the two transfers on top of the model do, after setup. */
        if (POOLS_DEV_MEM_SIZE >= 16000 || !xfers)
            CHECK(lwip_stats.mem.err == 0);
        else
            CHECK(setup_err == 0 && lwip_stats.mem.err > 0);
        CHECK(pk.dev <= POOLS_DEV_TCP_PCB);
    } else {
        CHECK(!(all_up && echoed_n == 4 && xfer));
        CHECK(MP(MEMP_TCP_PCB)->err > 0 || zp_kill_timewait > 0);
    }
    CHECK(KP() == 0 && zp_kill_state[0] == 0 && zp_kill_state[1] == 0);
    g_o = NULL;
    g_n = 0;
    world_end();
    CHECK(leak_free());
    finish();
}

static void sc_model(void) { model_variant(0, true); }
static void sc_model_1k(void) { model_variant(1024, true); }
static void sc_model_512(void) { model_variant(512, true); }
static void sc_model_bare(void) { model_variant(0, false); }
static void sc_model_bare_512(void) { model_variant(512, false); }

/* The pool full of live peers: a new SYN kills the TIME_WAIT connection and
 * nothing else; further SYNs find no PCB and are dropped for the peer to
 * retry. No established stream is killed, none loses a byte. */
static void sc_full(void) {
    world_start("no active eviction when the pool is full", 0, 0, 0);
    g_o = NULL;
    g_n = 0;
    CHECK(open_listener(0, PORT_A, 1) && open_listener(1, PORT_B, 1));
    for (unsigned k = 0; k < 2; k++) {
        CHECK(join(k, 0, k, 2500));
        dur[k].echo = true;
        wp[k].tx_total = 600;
    }
    CHECK(join(2, 1, 2, 2500)); /* closed by the device first: TIME_WAIT */
    dur[2].close_after = 100;
    dur[2].gen_total = 300;
    wp[2].tx_total = 100;
    wp[2].close_on_fin = true;
    WAIT(NOW_TW(), 3000, g_o, g_n);
    CHECK(NOW_TW());
    unsigned held = 0, first_fail = 0;
    for (unsigned a = 0; a < POOLS_DEV_TCP_PCB; a++) {
        unsigned slot = 3 + a;
        if (join(3 + a, 1, slot, 2500)) {
            held++;
            dur[slot].echo = true;
            wp[3 + a].tx_total = 400;
        } else if (first_fail == 0) {
            first_fail = a + 1;
        }
    }
    idle_ms(4000);
    unsigned intact = 0, live = 0;
    for (unsigned k = 0; k < NDUR; k++) {
        if (!dur[k].used || dur[k].closed)
            continue;
        live++;
        if (echoed((unsigned)dur[k].peer) && !dur[k].lost)
            intact++;
    }
    printf("note %s pool full: %u held after the TIME_WAIT slot went, first refusal at attempt %u, "
           "%u/%u streams whole\n", POOLS_NAME, held, first_fail, intact, live);
    report("pool full");
    CHECK(pk.dev == POOLS_DEV_TCP_PCB);
    CHECK(held == (unsigned)POOLS_DEV_TCP_PCB - 2);
    CHECK(zp_kill_timewait == 1);
    CHECK(MP(MEMP_TCP_PCB)->err > 0);
    CHECK(KP() == 0 && zp_kill_state[0] == 0 && zp_kill_state[1] == 0);
    CHECK(live == 2 + held && intact == live);
    world_end();
    CHECK(leak_free());
    finish();
}

/* Legacy capacity when SYNs arrive before accept: the held connections take
 * every PCB but those left for legacy. One free PCB lets a transfer connect,
 * none refuses it. This is what N56 must reserve. */
static void legacy_variant(unsigned free_pcbs) {
    char nm[96];
    snprintf(nm, sizeof nm, "legacy connect with %u free PCB%s of %d", free_pcbs,
             free_pcbs == 1 ? "" : "s", POOLS_DEV_TCP_PCB);
    world_start(nm, 0, 0, free_pcbs ? 1 : 0);
    struct owner o[1] = {{FNV0, 0, 512}};
    g_o = o;
    g_n = 0;
    CHECK(open_listener(1, PORT_B, 1));
    unsigned want = (unsigned)POOLS_DEV_TCP_PCB - free_pcbs, held = 0;
    for (unsigned a = 0; a < want; a++) {
        if (join(a, 1, a, 2500)) {
            held++;
            dur[a].echo = true;
        }
    }
    CHECK(held == want);
    body_len_for[0] = 3000;
    pace = 700;
    CHECK(open_slot(0, "https://tls.test:8443/paced/n", 1024, 1) == 0);
    g_n = 1;
    for (int guard = 0; guard < 30000 && !all_ended(1); guard++)
        pstep(o, 1);
    zt_state_t st;
    CHECK(zt_state(0, &st));
    printf("note %s %s: transfer code %d, server accepted %u, held %u\n", POOLS_NAME, nm, st.code,
           accepted, held);
    report(nm);
    if (free_pcbs >= 1) {
        CHECK(st.code == 0 && st.detail == 3000 && o[0].digest == body_digest_for[0]);
        CHECK(count_gets(&hs[0]) == 1);
    } else {
        CHECK(st.code != 0 && accepted == 0);
        CHECK(MP(MEMP_TCP_PCB)->err > 0);
    }
    CHECK(KP() == 0 && zp_kill_state[0] == 0 && zp_kill_state[1] == 0);
    g_o = NULL;
    g_n = 0;
    world_end();
    CHECK(leak_free());
    finish();
}
static void sc_legacy_one(void) { legacy_variant(1); }
static void sc_legacy_none(void) { legacy_variant(0); }

/* Pending traffic: many SYNs at two listeners with a backlog of one each.
 * lwIP holds one PCB per backlog place, so the aggregate pending admission
 * is the sum of the backlogs and the rest of the SYNs wait on the peer. */
static void sc_pending(void) {
    world_start("pending SYNs hold one PCB per backlog place", 0, 0, 0);
    g_o = NULL;
    g_n = 0;
    CHECK(open_listener(0, PORT_A, 1) && open_listener(1, PORT_B, 1));
    for (unsigned i = 0; i < 8; i++) {
        wp_connect(i, PORT_A);
        wp_connect(8 + i, PORT_B);
    }
    idle_ms(3000);
    unsigned up = 0, syn = 0;
    for (unsigned i = 0; i < 16; i++) {
        up += wp[i].st == PS_EST;
        syn += wp[i].st == PS_SYN;
    }
    CHECK(queued_on(0) == 1 && queued_on(1) == 1);
    CHECK(up == 2 && syn == 14);
    CHECK(pk.dev == 2);
    /* Taking one admits the next retry, one PCB at a time. */
    unsigned a_taken = 0;
    for (unsigned t = 0; t < 12000 && a_taken < 3; t++) {
        pstep(g_o, g_n);
        for (unsigned i = 0; i < 8; i++) {
            if (wp[i].st == PS_EST && !dur[i].used && take(0, i, (int)i) == ZN_STATUS_OK)
                a_taken++;
        }
    }
    CHECK(a_taken >= 2);
    CHECK(pk.dev <= 2 + a_taken + 1);
    report("pending SYNs");
    CHECK(KP() == 0 && zp_kill_state[0] == 0 && zp_kill_state[1] == 0 && zp_kill_timewait == 0);
    world_end();
    CHECK(leak_free());
    finish();
}

/* 100 connect and close cycles at a page listener, the device closing first,
 * beside three durable peers. TIME_WAIT connections pile up, fill the pool and
 * are recycled oldest first. The durable streams never notice. */
static void sc_cycles(void) {
    world_start("100 page connect and close cycles", 0, 0, 0);
    g_o = NULL;
    g_n = 0;
    CHECK(open_listener(0, PORT_A, 1) && open_listener(1, PORT_B, 1));
    for (unsigned k = 0; k < 3; k++) {
        CHECK(join(k, 0, k, 2500));
        dur[k].echo = true;
        wp[k].tx_total = 2000;
    }
    unsigned done = 0;
    for (unsigned c = 0; c < 100; c++) {
        if (!join(10, 1, 10, 2500))
            break;
        dur[10].close_after = 100;
        dur[10].gen_total = 300;
        wp[10].tx_total = 100;
        wp[10].close_on_fin = true;
        WAIT(wp[10].fin_sent && wp[10].snd_una == wp[10].snd_nxt && dur[10].closed, 2000, g_o, g_n);
        if (!dur[10].closed)
            break;
        done++;
        if (c % 20 == 19)
            for (unsigned k = 0; k < 3; k++)
                wp[k].tx_total += 700;
        idle_ms(5);
    }
    idle_ms(2000);
    unsigned whole = 0;
    for (unsigned k = 0; k < 3; k++)
        whole += echoed(k) && !dur[k].lost;
    printf("note %s cycles: %u completed, TIME_WAIT kills %u, durable streams whole %u/3\n",
           POOLS_NAME, done, zp_kill_timewait, whole);
    report("100 cycles");
    CHECK(done == 100 && whole == 3);
    CHECK(pk.dev <= POOLS_DEV_TCP_PCB);
    CHECK(zp_kill_timewait >= 100 - ((unsigned)POOLS_DEV_TCP_PCB - 3));
    CHECK(MP(MEMP_TCP_PCB)->err == 0);
    CHECK(KP() == 0 && zp_kill_state[0] == 0 && zp_kill_state[1] == 0);
    world_end();
    CHECK(leak_free());
    finish();
}

/* The detector's own proof. One stream holds a lower lwIP priority, as a
 * socket of another module could; when the pool is full a new SYN kills it,
 * and the counters and the stream's own state say so. Without this case a
 * counter that never moves would pass every other case. */
static void sc_control(void) {
    world_start("control: a lower priority stream is killed and counted", 0, 0, 0);
    g_o = NULL;
    g_n = 0;
    CHECK(open_listener(1, PORT_B, 1));
    for (unsigned a = 0; a < (unsigned)POOLS_DEV_TCP_PCB; a++) {
        CHECK(join(a, 1, a, 2500));
        dur[a].echo = true;
    }
    fake_lock(NULL);
    struct tcp_pcb *victim = zn_tcp_rx_pcb(&rx, &dur[0].id);
    CHECK(victim != NULL);
    tcp_setprio(victim, TCP_PRIO_MIN);
    fake_unlock(NULL);
    CHECK(MP(MEMP_TCP_PCB)->used >= (unsigned)POOLS_DEV_TCP_PCB);
    wp_connect(20, PORT_B);
    idle_ms(1500);
    CHECK(KP() == 1);
    CHECK(wp[20].st == PS_EST);
    idle_ms(100);
    CHECK(dur[0].lost);
    for (unsigned a = 1; a < (unsigned)POOLS_DEV_TCP_PCB; a++)
        CHECK(!dur[a].lost);
    report("control");
    world_end();
    CHECK(leak_free());
    finish();
}

/* The N40 stalled reader (ring 256, idle 2000 ms) under two receive limits:
 * the 1024 byte / 12 pbuf limit of N36 and the one window per stream of N40. */
static void stall_transfer(const char *label, uint32_t smax, uint32_t pmax, bool expect_ok) {
    char nm[128];
    snprintf(nm, sizeof nm, "stalled transfer reader, idle 2000 ms, rx limit %s", label);
    world_start(nm, smax, pmax, 1);
    body_len_for[0] = 30000;
    pace = 4096;
    struct owner o[1] = {{FNV0, 0, 0}};
    g_o = o;
    g_n = 1;
    CHECK(zt_open(0, 1, (const uint8_t *)"https://tls.test:8443/paced/n", 29, 256, 600000, 2000, 1,
                  now_ms) == 0);
    zt_state_t st;
    for (int guard = 0; guard < 20000; guard++) {
        pstep(o, 1);
        if (zt_state(0, &st) && st.available == 256)
            break;
    }
    CHECK(st.phase == PHASE_BODY && st.available == 256);
    for (int i = 0; i < 5000; i++)
        pstep(o, 1);
    CHECK(zt_state(0, &st) && st.phase == PHASE_BODY && st.code == -1);
    uint32_t refused_stalled = rx.refused;
    unsigned nrtx = hs[0].pcb != NULL ? hs[0].pcb->nrtx : 0;
    unsigned held_bytes = rx.pool_bytes;
    uint32_t resumed = now_ms;
    o[0].rate = 200;
    for (int guard = 0; guard < 200000 && !all_ended(1); guard++)
        pstep(o, 1);
    bool ok = zt_state(0, &st) && st.code == 0 && st.detail == 30000 && o[0].digest == body_digest_for[0];
    printf("note %s stalled transfer, rx limit %s: refused %u while stalled, server nrtx %u, "
           "held %u bytes, after the reader resumed: code %d in %u ms, rx held peak %u pbufs "
           "%u bytes\n",
           POOLS_NAME, label, (unsigned)refused_stalled, nrtx, held_bytes, st.code,
           (unsigned)(now_ms - resumed), rx.peak_pbufs, rx.peak_bytes);
    report(nm);
    if (expect_ok) {
        CHECK(ok && refused_stalled == 0 && rx.refused == 0);
    } else {
        CHECK(refused_stalled > 0);
        CHECK(!ok || nrtx > 0);
    }
    g_o = NULL;
    g_n = 0;
    world_end();
    CHECK(leak_free());
    finish();
}
static void sc_stall_wnd(void) {
    stall_transfer("TCP_WND / 2*(TCP_WND/MSS)+8 pbufs", TCP_WND, 2 * (TCP_WND / TCP_MSS) + 8, true);
}
static void sc_stall_small(void) { stall_transfer("1024 bytes / 12 pbufs", 1024, 12, false); }

/* Four durable peers whose owners never read, then one healthy peer: how many
 * pool pbufs the stalled streams hold and whether the healthy peer is served. */
static void stall_peers(const char *label, uint32_t smax, uint32_t pmax, bool expect_served) {
    char nm[128];
    snprintf(nm, sizeof nm, "four stalled readers and a healthy peer, rx limit %s", label);
    world_start(nm, smax, pmax, 0);
    g_o = NULL;
    g_n = 0;
    CHECK(open_listener(0, PORT_A, 1) && open_listener(1, PORT_B, 1));
    for (unsigned k = 0; k < 4; k++)
        CHECK(join(k, 0, k, 2500));
    for (unsigned k = 0; k < 4; k++) { /* connected first, then the readers stop */
        dur[k].rate = 0;
        wp[k].tx_total = 8192;
    }
    idle_ms(3000);
    unsigned sent = 0, held = 0;
    for (unsigned k = 0; k < 4; k++) {
        sent += wp[k].snd_una - wp[k].iss - 1;
        zn_tcp_rx_info_t ri;
        if (__real_zn_tcp_rx_info(&rx, &dur[k].id, &ri) == ZN_STATUS_OK)
            held += ri.queued;
    }
    unsigned pbufs_held = rx.pool_pbufs;
    uint32_t t0 = now_ms;
    bool est = join(4, 1, 4, 3000);
    int latency = -1;
    if (est) {
        dur[4].echo = true;
        wp[4].tx_total = 1024;
        WAIT(echoed(4), 6000, g_o, g_n);
        if (echoed(4))
            latency = (int)(now_ms - t0);
    }
    printf("note %s %s: stalled streams hold %u bytes in %u pbufs (peak %u pbufs, %u bytes, "
           "refused %u), peers got %u of 32768 acknowledged, healthy peer %s%d ms, retransmits %u, "
           "pool pbuf errors %u\n",
           POOLS_NAME, label, held, pbufs_held, rx.peak_pbufs, rx.peak_bytes,
           (unsigned)rx.refused, sent, est ? "echoed in " : "not served ", latency, wp[4].retx,
           (unsigned)MP(MEMP_PBUF_POOL)->err);
    report(nm);
    CHECK(expect_served == (est && latency >= 0));
    CHECK(KP() == 0 && zp_kill_state[0] == 0 && zp_kill_state[1] == 0);
    world_end();
    CHECK(leak_free());
    finish();
}
static void sc_stall_peers_wnd(void) {
    stall_peers("TCP_WND / 2*(TCP_WND/MSS)+8 pbufs", TCP_WND, 2 * (TCP_WND / TCP_MSS) + 8,
                POOLS_FIT);
}
static void sc_stall_peers_small(void) { stall_peers("1024 bytes / 12 pbufs", 1024, 12, true); }

/* Four durable peers whose far ends take nothing: the device writes up to
 * cap unacknowledged bytes per peer into the shared heap, then a fifth, healthy
 * peer connects and sends. Its ACKs and echo need heap blocks. */
static void heap_variant(uint32_t cap, const char *what, bool expect_served) {
    char nm[128];
    snprintf(nm, sizeof nm, "ACK allocation under a full heap: %s per peer", what);
    world_start(nm, 0, 0, 0);
    g_o = NULL;
    g_n = 0;
    CHECK(open_listener(0, PORT_A, 1) && open_listener(1, PORT_B, 1));
    for (unsigned k = 0; k < 4; k++)
        CHECK(join(k, 0, k, 2500));
    for (unsigned k = 0; k < 4; k++) {
        wp[k].ack_data = false;
        dur[k].gen_total = 20000;
        dur[k].cap = cap;
    }
    idle_ms(3000);
    unsigned queued = 0;
    for (unsigned k = 0; k < 4; k++)
        queued += dur[k].tx.in_flight;
    uint32_t heap_before = lwip_stats.mem.used;
    uint32_t t0 = now_ms;
    bool est = join(4, 1, 4, 3000);
    int latency = -1;
    if (est) {
        dur[4].echo = true;
        wp[4].tx_total = 1024;
        WAIT(echoed(4), 6000, g_o, g_n);
        if (echoed(4))
            latency = (int)(now_ms - t0);
    }
    printf("note %s %s: %u bytes unacknowledged in 4 streams, heap in use %u/%d (host layout), "
           "healthy peer %s%d ms, retransmits %u, SYN tries %u, heap alloc failures %u\n",
           POOLS_NAME, nm, queued, heap_before, POOLS_DEV_MEM_SIZE,
           est ? "echoed in " : "not connected ", latency, wp[4].retx, wp[4].syn_tries,
           (unsigned)lwip_stats.mem.err);
    report(nm);
    if (expect_served) {
        CHECK(est && latency >= 0 && latency < 1500);
        CHECK(lwip_stats.mem.err == 0);
    } else {
        CHECK(!est || latency < 0 || lwip_stats.mem.err > 0);
        CHECK(lwip_stats.mem.err > 0);
    }
    CHECK(KP() == 0 && zp_kill_state[0] == 0 && zp_kill_state[1] == 0);
    world_end();
    CHECK(leak_free());
    finish();
}
static void sc_heap_full(void) { heap_variant(0, "the whole send buffer", false); }
static void sc_heap_2k(void) { heap_variant(2048, "2 KiB", POOLS_DEV_MEM_SIZE >= 16000); }
static void sc_heap_1k(void) { heap_variant(1024, "1 KiB", true); }
static void sc_heap_512(void) { heap_variant(512, "512 B", true); }

int main(int argc, char **argv) {
    if (argc < 2 || argc > 3) {
        printf("usage: %s <fixture directory> [scenario tags]\n", argv[0]);
        return 2;
    }
    fixdir = argv[1];
    load("ca.der", &fx_ca);
    load("ca.pem", &fx_ca_pem);
    load("other-ca.der", &fx_other_ca);
    for (int i = 0; i < 4; i++) {
        char n[32];
        snprintf(n, sizeof n, "%s.der", leaf_names[i]);
        load(n, &fx_crt[i]);
        snprintf(n, sizeof n, "%s.key", leaf_names[i]);
        load(n, &fx_key[i]);
    }
    printf("lwIP pools [%s]: PCB %d, listening %d, segments %d, pool pbufs %d, heap %d, "
           "MSS %d, window %d, send buffer %d\n",
           POOLS_NAME, POOLS_DEV_TCP_PCB, POOLS_DEV_TCP_LISTEN, POOLS_DEV_TCP_SEG,
           POOLS_DEV_PBUF_POOL, POOLS_DEV_MEM_SIZE, TCP_MSS, TCP_WND, TCP_SND_BUF);
    const char *only = argc > 2 ? argv[2] : NULL;
#define RUN(tag, fn) do { if (only == NULL || strstr(only, tag) != NULL) fn(); } while (0)
    RUN("pair", sc_pair);
    RUN("model", sc_model);
    RUN("model", sc_model_1k);
    RUN("model", sc_model_512);
    RUN("model", sc_model_bare);
    RUN("model", sc_model_bare_512);
    RUN("full", sc_full);
    RUN("legacy", sc_legacy_one);
    RUN("legacy", sc_legacy_none);
    RUN("pending", sc_pending);
    RUN("cycles", sc_cycles);
    RUN("control", sc_control);
    RUN("stall", sc_stall_wnd);
    RUN("stall", sc_stall_small);
    RUN("stall", sc_stall_peers_wnd);
    RUN("stall", sc_stall_peers_small);
    RUN("heap", sc_heap_full);
    RUN("heap", sc_heap_2k);
    RUN("heap", sc_heap_1k);
    RUN("heap", sc_heap_512);
    world_end();
    if (failures != 0) {
        printf("%d failures\n", failures);
        return 1;
    }
    printf("pools host tests: ok\n");
    return 0;
}

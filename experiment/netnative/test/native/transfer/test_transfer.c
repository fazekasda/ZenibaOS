/* N40: integration tests of firmware/src/net/transfer.rs over the real
 * transport. The Rust Transfer and poll run unchanged in a test static
 * library (transfer_bridge.rs). Its Net calls land here and go to the N36
 * verified TLS client (tls_client.c), the N35 transport (tls_bio.c) and the
 * N30 to N33 stream files on the pinned raw lwIP core, against HTTPS servers
 * on a listener of the same stack with certificates that gen.sh makes at
 * test time.
 *
 * The lwIP fakes, the counted port lock, the wrapped transport and record
 * cipher calls, the Mbed TLS platform hooks, the fixtures and the server
 * configuration are the N36 harness, included unchanged: its main() is
 * renamed and never runs. The lookup is a stand-in that answers the
 * listener's address after one poll; the native resolver has its own rows.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>"; the run ends
 * with "transfer integration tests: ok".
 */
#define main n36_main
#include "test_tls_client.c"
#undef main

/* ---- the Rust side (transfer_bridge.rs) --------------------------------- */

typedef struct {
    int32_t kind, count, want, hold, hold_want, eof, fault, code;
    uint32_t detail;
} zb_io_t;

typedef struct {
    int32_t phase, code;
    uint64_t detail;
    uint32_t available;
    uint64_t received, delivered;
    uint32_t readable_events, end_events, end_arg;
} zt_state_t;

void zt_reset(void);
int32_t zt_open(uint32_t slot, uint16_t id, const uint8_t *url, uint32_t url_len, int32_t buffer,
                int32_t deadline_ms, int32_t idle_ms, int32_t check_clock, uint32_t now);
void zt_poll(int32_t link, uint32_t now);
int32_t zt_read(uint32_t slot, uint8_t *out, uint32_t len);
void zt_close(uint32_t slot);
int32_t zt_state(uint32_t slot, zt_state_t *out);

#define LINK_UP 2
#define PHASE_BODY 6
#define PHASE_DRAIN 7
#define PHASE_END 8
#define READ_STEP 512
#define PORT_HTTPS 8443

/* ---- the HTTPS servers -------------------------------------------------- */

#define SERVERS 2
#define BODY_MAX 40000
#define REQ_MAX 1024
#define SRV_INFLIGHT (2 * TCP_MSS)

typedef struct {
    struct tcp_pcb *pcb;
    bool active, ready, broken, fin;
    mbedtls_ssl_context ssl;
    uint8_t in[SRV_IN];
    size_t in_len;
    uint8_t req[REQ_MAX];
    size_t req_len;
    uint32_t raw_in;
    /* The response and how far it went. */
    uint8_t resp[BODY_MAX + 4096];
    size_t resp_len, resp_off, pending; /* pending: a WANT_WRITE write to repeat */
    bool responded;
    uint16_t peer_port; /* the client's local port */
    int last_ret;
} hsrv_t;

static hsrv_t hs[SERVERS];
static unsigned accepted;
static size_t pace = 700;  /* plaintext bytes a server step writes at most */
static int chunked_for[SERVERS];
static size_t body_len_for[SERVERS];
static uint32_t body_seed_for[SERVERS];
static uint64_t body_digest_for[SERVERS];

static uint64_t fnv(uint64_t h, const uint8_t *d, size_t n) {
    for (size_t i = 0; i < n; i++)
        h = (h ^ d[i]) * 0x00000100000001b3ull;
    return h;
}
#define FNV0 0xcbf29ce484222325ull

static void make_body(uint8_t *out, size_t n, uint32_t seed) {
    uint32_t x = seed;
    for (size_t i = 0; i < n; i++) {
        x = x * 1103515245u + 12345u;
        out[i] = (uint8_t)(x >> 16);
    }
}

/* The response for connection k, in the order the server accepted them. */
static void make_response(hsrv_t *s, unsigned k) {
    static uint8_t body[BODY_MAX];
    size_t n = body_len_for[k];
    make_body(body, n, body_seed_for[k]);
    body_digest_for[k] = fnv(FNV0, body, n);
    size_t o = 0;
    if (!chunked_for[k]) {
        o = (size_t)snprintf((char *)s->resp, 128,
                             "HTTP/1.1 200 OK\r\nContent-Length: %zu\r\n\r\n", n);
        memcpy(s->resp + o, body, n);
        o += n;
    } else {
        o = (size_t)snprintf((char *)s->resp, 128,
                             "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n");
        size_t i = 0, size = 1;
        while (i < n) {
            size_t c = n - i < size ? n - i : size;
            o += (size_t)snprintf((char *)s->resp + o, 16, "%zx\r\n", c);
            memcpy(s->resp + o, body + i, c);
            o += c;
            memcpy(s->resp + o, "\r\n", 2);
            o += 2;
            i += c;
            size = size * 3 + 7;
        }
        memcpy(s->resp + o, "0\r\n\r\n", 5);
        o += 5;
    }
    s->resp_len = o;
}

static hsrv_t *hs_of(void *arg) { return (hsrv_t *)arg; }

static void hs_err(void *arg, err_t err) {
    (void)err;
    hs_of(arg)->pcb = NULL;
}

static err_t hs_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)pcb;
    (void)err;
    hsrv_t *s = hs_of(arg);
    if (p == NULL) {
        s->fin = true;
        return ERR_OK;
    }
    if (s->in_len + p->tot_len > SRV_IN)
        return ERR_MEM;
    pbuf_copy_partial(p, s->in + s->in_len, p->tot_len, 0);
    s->in_len += p->tot_len;
    s->raw_in += p->tot_len;
    pbuf_free(p);
    return ERR_OK;
}

static int hs_send(void *ctx, const unsigned char *buf, size_t len) {
    hsrv_t *s = ctx;
    if (s->pcb == NULL)
        return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    /* The servers share the badge-sized lwIP heap (MEM_SIZE 8000) with the
     * clients. Keep each one to SRV_INFLIGHT queued bytes so the clients can
     * still allocate their ACKs; a real peer queues on its own host. */
    size_t queued = TCP_SND_BUF - tcp_sndbuf(s->pcb);
    size_t n = queued >= SRV_INFLIGHT ? 0 : SRV_INFLIGHT - queued;
    if (n > tcp_sndbuf(s->pcb))
        n = tcp_sndbuf(s->pcb);
    if (n > len)
        n = len;
    if (n == 0 || tcp_write(s->pcb, buf, (u16_t)n, TCP_WRITE_FLAG_COPY) != ERR_OK)
        return MBEDTLS_ERR_SSL_WANT_WRITE;
    tcp_output(s->pcb);
    return (int)n;
}

static int hs_recv_bio(void *ctx, unsigned char *buf, size_t len) {
    hsrv_t *s = ctx;
    size_t n = s->in_len < len ? s->in_len : len;
    if (n == 0)
        return s->fin ? 0 : MBEDTLS_ERR_SSL_WANT_READ;
    memcpy(buf, s->in, n);
    memmove(s->in, s->in + n, s->in_len - n);
    s->in_len -= n;
    if (s->pcb != NULL)
        tcp_recved(s->pcb, (u16_t)n);
    return (int)n;
}

static err_t hs_accept(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    if (err != ERR_OK || pcb == NULL || accepted >= SERVERS) {
        if (pcb != NULL)
            tcp_abort(pcb);
        return ERR_ABRT;
    }
    hsrv_t *s = &hs[accepted];
    memset(s, 0, sizeof *s);
    make_response(s, accepted);
    accepted++;
    s->active = true;
    s->pcb = pcb;
    s->peer_port = pcb->remote_port;
    tcp_arg(pcb, s);
    tcp_err(pcb, hs_err);
    tcp_recv(pcb, hs_recv);
    tcp_nagle_disable(pcb);
    int old = side;
    side = SIDE_SERVER;
    mbedtls_ssl_init(&s->ssl);
    if (mbedtls_ssl_setup(&s->ssl, &sconf) != 0)
        s->broken = true;
    side = old;
    mbedtls_ssl_set_bio(&s->ssl, s, hs_send, hs_recv_bio, NULL);
    return ERR_OK;
}

static unsigned count_gets(const hsrv_t *s) {
    unsigned n = 0;
    for (size_t i = 0; i + 4 <= s->req_len; i++)
        if (memcmp(s->req + i, "GET ", 4) == 0)
            n++;
    return n;
}

static void hs_step(hsrv_t *s) {
    if (!s->active || s->broken)
        return;
    int old = side;
    side = SIDE_SERVER;
    if (!s->ready) {
        int r = mbedtls_ssl_handshake(&s->ssl);
        if (r == 0)
            s->ready = true;
        else if (r != MBEDTLS_ERR_SSL_WANT_READ && r != MBEDTLS_ERR_SSL_WANT_WRITE) {
            s->broken = true;
            s->last_ret = r;
        }
    }
    if (s->ready) {
        unsigned char buf[512];
        int r = mbedtls_ssl_read(&s->ssl, buf, sizeof buf);
        if (r > 0 && s->req_len + (size_t)r <= REQ_MAX) {
            memcpy(s->req + s->req_len, buf, (size_t)r);
            s->req_len += (size_t)r;
        }
        if (!s->responded && s->req_len >= 4 &&
            memcmp(s->req + s->req_len - 4, "\r\n\r\n", 4) == 0)
            s->responded = true;
        if (s->responded && s->resp_off < s->resp_len) {
            size_t n = s->pending;
            if (n == 0) {
                n = s->resp_len - s->resp_off;
                if (n > pace)
                    n = pace;
            }
            int w = mbedtls_ssl_write(&s->ssl, s->resp + s->resp_off, n);
            if (w > 0) {
                s->resp_off += (size_t)w;
                s->pending = 0;
            } else if (w == MBEDTLS_ERR_SSL_WANT_WRITE || w == MBEDTLS_ERR_SSL_WANT_READ) {
                s->pending = n; /* same arguments next time */
            } else {
                s->broken = true;
                s->last_ret = w;
            }
        }
    }
    side = old;
}

static void hs_end_all(void) {
    for (unsigned k = 0; k < SERVERS; k++) {
        hsrv_t *s = &hs[k];
        if (s->pcb != NULL) {
            struct tcp_pcb *p = s->pcb;
            s->pcb = NULL;
            tcp_arg(p, NULL);
            tcp_err(p, NULL);
            tcp_recv(p, NULL);
            tcp_abort(p);
        }
        if (s->active) {
            int old = side;
            side = SIDE_SERVER;
            mbedtls_ssl_free(&s->ssl);
            side = old;
        }
        s->active = false;
    }
    accepted = 0;
}

/* ---- Net for the Rust transfer (zb_*) ----------------------------------- */

typedef struct {
    zn_identity_t id;
    zn_tls_client_t c;
    bool dns, connecting, adopted, tls;
    uint32_t dns_polls;
    uint32_t closes;
    uint16_t port; /* local port, to find the server */
} cslot_t;

static cslot_t cs[SERVERS];
static uint32_t net_dns_starts, net_dns_cancels;

int32_t zb_utc_year(void) { return clock_s >= CLOCK_SET ? 2026 : 2021; }

int32_t zb_dns_start(uint32_t slot) {
    cs[slot].dns = true;
    cs[slot].dns_polls = 0;
    net_dns_starts++;
    return 0;
}

int32_t zb_dns_poll(uint32_t slot, uint32_t *addr) {
    if (cs[slot].dns_polls++ == 0)
        return 0;
    cs[slot].dns = false;
    *addr = HOST_ADDR;
    return 1;
}

void zb_dns_cancel(uint32_t slot) {
    cs[slot].dns = false;
    net_dns_cancels++;
}

int32_t zb_connect(uint32_t slot, uint32_t addr, uint16_t port) {
    cslot_t *c = &cs[slot];
    c->id = (zn_identity_t){.vm_epoch = 1, .generation = 3, .interface_epoch = 7,
                            .sequence = sequence++, .index = (uint16_t)(slot + 1), .slot = 2,
                            .reserved = 0};
    zn_status_t st = zn_tcp_connect_start(&table, &c->id, 7, addr, port, now_ms, 5000);
    if (st != ZN_STATUS_OK)
        return st;
    c->connecting = true;
    return 0;
}

int32_t zb_connect_poll(uint32_t slot) {
    cslot_t *c = &cs[slot];
    zn_tcp_connect_result_t r;
    if (zn_tcp_connect_result(&table, &c->id, &r) != ZN_STATUS_OK)
        return -1;
    if (r.state == ZN_TCP_CONNECT_CONNECTING)
        return 0;
    if (r.state != ZN_TCP_CONNECT_CONNECTED)
        return r.status != 0 ? r.status : -1;
    zn_status_t st = zn_tcp_rx_adopt(&rx, &table, &c->id);
    if (st != ZN_STATUS_OK)
        return st;
    c->connecting = false;
    c->adopted = true;
    struct tcp_pcb *pcb = __real_zn_tcp_rx_pcb(&rx, &c->id);
    c->port = pcb != NULL ? pcb->local_port : 0;
    return 1;
}

static void fault_of(const zn_tls_client_t *c, zn_status_t st, zb_io_t *io) {
    io->kind = 4;
    if (c->state == ZN_TLS_CLIENT_FAILED && c->code != ZN_TLS_OK) {
        io->fault = 2;
        io->code = c->code;
        io->detail = (uint32_t)(c->tls_err < 0 ? -c->tls_err : c->tls_err);
    } else if (st == ZN_STATUS_NO_SPACE) {
        io->fault = 1;
    } else {
        io->fault = 0;
        io->detail = (uint32_t)(-st);
    }
}

int32_t zb_tls_start(uint32_t slot, const uint8_t *host, uint32_t len, int32_t check, int32_t year,
                     zb_io_t *io) {
    cslot_t *c = &cs[slot];
    char name[256];
    if (len >= sizeof name)
        len = sizeof name - 1;
    memcpy(name, host, len);
    name[len] = 0;
    zn_tls_client_params_t p = {
        .anchor = &anchor, .host = name, .check_clock = check, .utc_year = year,
        .f_rng = mbedtls_ctr_drbg_random, .p_rng = &drbg,
        .rx = &rx, .tx = &tx, .id = &c->id, .lock = &port_lock};
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_client_start(&c->c, &p);
    side = SIDE_SERVER;
    c->tls = true;
    if (st == ZN_STATUS_OK)
        return 0;
    fault_of(&c->c, st, io);
    return -1;
}

static void result_of(const zn_tls_client_t *c, zn_status_t st, size_t n, bool reading,
                      zb_io_t *io) {
    if (st == ZN_STATUS_OK) {
        if (reading && n == 0) {
            io->kind = 1;
            io->eof = zn_tls_client_eof(c);
        } else {
            io->kind = 0;
            io->count = (int32_t)n;
        }
    } else if (st == ZN_STATUS_WOULD_BLOCK) {
        io->kind = 2;
        io->want = c->bio.want;
    } else if (st == ZN_STATUS_BUSY) {
        io->kind = 3;
        io->hold = c->bio.hold;
        io->hold_want = c->bio.hold_want;
    } else {
        fault_of(c, st, io);
    }
}

static uint32_t net_handshakes, net_busy;
void zb_handshake(uint32_t slot, zb_io_t *io) {
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_client_handshake(&cs[slot].c);
    side = SIDE_SERVER;
    net_handshakes++;
    result_of(&cs[slot].c, st, 0, false, io);
}

void zb_write(uint32_t slot, const uint8_t *d, uint32_t len, zb_io_t *io) {
    size_t w = 0;
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_client_write(&cs[slot].c, d, len, &w);
    side = SIDE_SERVER;
    if (st == ZN_STATUS_BUSY)
        net_busy++;
    result_of(&cs[slot].c, st, w, false, io);
}

/* Largest single read the transfer asked for, per slot. */
static uint32_t max_read_len[SERVERS];
void zb_read(uint32_t slot, uint8_t *out, uint32_t len, zb_io_t *io) {
    size_t n = 0;
    if (len > max_read_len[slot])
        max_read_len[slot] = len;
    side = SIDE_CLIENT;
    zn_status_t st = zn_tls_client_read(&cs[slot].c, out, len, &n);
    side = SIDE_SERVER;
    if (st == ZN_STATUS_BUSY)
        net_busy++;
    result_of(&cs[slot].c, st, n, true, io);
}

void zb_close(uint32_t slot) {
    cslot_t *c = &cs[slot];
    c->closes++;
    if (c->tls) {
        side = SIDE_CLIENT;
        zn_tls_client_free(&c->c);
        side = SIDE_SERVER;
        c->tls = false;
    }
    if (c->adopted) {
        zn_tcp_close_stream(&cl, &rx, &c->id, now_ms, 1000);
        c->adopted = false;
    } else if (c->connecting) {
        zn_tcp_connect_release(&table, &c->id);
        c->connecting = false;
    }
}

/* ---- case scaffolding --------------------------------------------------- */

static struct tcp_pcb *https_listener;

static void t_drain(void) {
    zt_reset();
    for (unsigned k = 0; k < SERVERS; k++) {
        if (cs[k].tls)
            zb_close(k);
    }
    drain(); /* the N36 cleanup: tables, client and its server, lwIP timers */
    hs_end_all();
    for (uint32_t i = 0; i < 2 * TCP_MSL + 5000; i++)
        tick();
}

static void t_start(const char *name, int leaf) {
    start(name, leaf); /* the N36 start: lwIP, tables, server config, anchor */
    /* Two streams. Each may hold a whole receive window, so a full ring
     * closes the TCP window (credit returns only on read) instead of making
     * N31 refuse segments. Refusal makes lwIP drop them and the peer back off
     * its retransmission timer for longer than the idle deadline. */
    zn_tcp_rx_init(&rx, record_signal, NULL, TCP_WND, 2 * (TCP_WND / TCP_MSS) + 8);
    zn_tcp_rx_hooks_t hooks = {tx_sent, tx_poll, NULL};
    zn_tcp_rx_hooks(&rx, &hooks);
    if (https_listener == NULL) {
        struct tcp_pcb *l = tcp_new_ip_type(IPADDR_TYPE_V4);
        tcp_bind(l, IP4_ADDR_ANY, PORT_HTTPS);
        https_listener = tcp_listen_with_backlog(l, 4);
        tcp_accept(https_listener, hs_accept);
    }
    memset(cs, 0, sizeof cs);
    memset(max_read_len, 0, sizeof max_read_len);
    net_dns_starts = net_dns_cancels = net_handshakes = net_busy = 0;
    accepted = 0;
    pace = 700;
    for (unsigned k = 0; k < SERVERS; k++) {
        chunked_for[k] = 0;
        body_len_for[k] = 1000;
        body_seed_for[k] = 1 + k;
    }
    zt_reset();
}

struct owner {
    uint64_t digest;
    uint64_t got;
    uint32_t rate; /* bytes per tick, 0 for none */
};

/* Largest growth of received body bytes in one pass, per slot. */
static uint64_t max_step[SERVERS], last_received[SERVERS];
/* Passes in which every open slot was in the body phase at once. */
static uint32_t overlap;

static void step_all(struct owner *o, unsigned slots) {
    zt_poll(LINK_UP, now_ms);
    unsigned in_body = 0;
    for (unsigned k = 0; k < slots; k++) {
        zt_state_t st;
        if (!zt_state(k, &st))
            continue;
        if (st.received >= last_received[k] && st.received - last_received[k] > max_step[k])
            max_step[k] = st.received - last_received[k];
        last_received[k] = st.received;
        if (st.phase == PHASE_BODY)
            in_body++;
        if (o[k].rate > 0 && st.phase != PHASE_END) {
            uint8_t buf[8192];
            int32_t n = zt_read(k, buf, o[k].rate);
            if (n > 0) {
                o[k].digest = fnv(o[k].digest, buf, (size_t)n);
                o[k].got += (uint64_t)n;
            }
        }
    }
    if (slots > 1 && in_body == slots)
        overlap++;
    for (unsigned k = 0; k < SERVERS; k++)
        hs_step(&hs[k]);
    zn_tcp_close_poll(&cl, now_ms);
    tick();
}

static bool all_ended(unsigned slots) {
    for (unsigned k = 0; k < slots; k++) {
        zt_state_t st;
        if (zt_state(k, &st) && st.phase != PHASE_END)
            return false;
    }
    return true;
}

static int32_t open_slot(unsigned k, const char *url, int32_t ring, int32_t check) {
    return zt_open(k, (uint16_t)(k + 1), (const uint8_t *)url, (uint32_t)strlen(url), ring,
                   600000, 600000, check, now_ms);
}

static const char expect_req[] =
    "GET /paced/n HTTP/1.1\r\nHost: tls.test\r\nUser-Agent: ZenibaOS-P07\r\n"
    "Accept-Encoding: identity\r\nConnection: close\r\n\r\n";

/* ---- cases -------------------------------------------------------------- */

/* Where the bytes are, printed when a case stalls. */
static void diag(unsigned slots) {
    printf("     lwip live heap %d pool %d tcp %d wire %u\n", live_heap, live_pool, live_tcp,
           wire_count);
    for (unsigned k = 0; k < slots; k++) {
        zt_state_t d;
        zn_tcp_rx_info_t ri;
        memset(&d, 0, sizeof d);
        memset(&ri, 0, sizeof ri);
        zt_state(k, &d);
        zn_tcp_rx_info(&rx, &cs[k].id, &ri);
        printf("     slot %u phase %d received %llu available %u rx queued %u fin %u "
               "want %u hold %u pool %u/%u refused %u\n",
               k, d.phase, (unsigned long long)d.received, d.available, ri.queued, ri.fin,
               cs[k].c.bio.want, cs[k].c.bio.hold, rx.pool_pbufs, rx.pool_pbufs_max, rx.refused);
        struct tcp_pcb *p = __real_zn_tcp_rx_pcb(&rx, &cs[k].id);
        if (p != NULL)
            printf("     client %u refused %d rcv_wnd %u rcv_nxt %u\n", k, p->refused_data != NULL,
                   p->rcv_wnd, p->rcv_nxt);
    }
    for (unsigned k = 0; k < SERVERS; k++) {
        struct tcp_pcb *q = hs[k].pcb;
        if (q == NULL)
            continue;
        printf("     server %u sent %zu/%zu pending %zu lastack %u snd_nxt %u nrtx %u snd_wnd %u "
               "sndbuf %u broken %d ret %d\n",
               k, hs[k].resp_off, hs[k].resp_len, hs[k].pending, q->lastack, q->snd_nxt, q->nrtx,
               q->snd_wnd, tcp_sndbuf(q), hs[k].broken, hs[k].last_ret);
    }
}

static void run_paced(const char *name, unsigned slots) {
    t_start(name, LEAF_GOOD);
    body_len_for[0] = 20000;
    body_len_for[1] = 12345;
    pace = 128; /* both bodies take many passes, so they overlap */
    body_seed_for[0] = 11;
    body_seed_for[1] = 12;
    chunked_for[1] = 1;
    struct owner o[2] = {{FNV0, 0, 300}, {FNV0, 0, 1000}};
    int32_t rings[2] = {1024, 512};
    memset(max_step, 0, sizeof max_step);
    memset(last_received, 0, sizeof last_received);
    overlap = 0;
    for (unsigned k = 0; k < slots; k++)
        CHECK(open_slot(k, "https://TLS.test:8443/paced/n", rings[k], 1) == 0);
    for (int guard = 0; guard < 300000 && !all_ended(slots); guard++)
        step_all(o, slots);
    if (!all_ended(slots))
        diag(slots);
    CHECK(accepted == slots);
    for (unsigned k = 0; k < slots; k++) {
        zt_state_t st;
        CHECK(zt_state(k, &st));
        /* Connections are accepted in the order of their handshakes. */
        unsigned server = SERVERS;
        for (unsigned i = 0; i < SERVERS; i++)
            if (hs[i].peer_port == cs[k].port)
                server = i;
        CHECK(server < SERVERS);
        if (st.code != 0)
            printf("     slot %u code %d detail %llu\n", k, st.code, (unsigned long long)st.detail);
        CHECK(st.code == 0);
        CHECK(st.detail == body_len_for[server]);
        CHECK(o[k].got == body_len_for[server]);
        CHECK(o[k].digest == body_digest_for[server]);
        CHECK(st.end_events == 1 && st.readable_events > 1);
        CHECK(st.end_arg == (uint32_t)(k + 1));
        CHECK(count_gets(&hs[server]) == 1);
        CHECK(hs[server].req_len == sizeof expect_req - 1);
        CHECK(memcmp(hs[server].req, expect_req, sizeof expect_req - 1) == 0);
        CHECK(hs[server].resp_off == hs[server].resp_len);
        CHECK(max_step[k] <= READ_STEP);
        CHECK(max_read_len[k] <= READ_STEP);
        CHECK(cs[k].closes == 1);
    }
    CHECK(strcmp(sni_seen, "tls.test") == 0);
    CHECK(slots == 1 || overlap > 50);
    CHECK(live_tls[SIDE_CLIENT] == 0);
    CHECK(lock_rules());
    printf("note %s: %u transfers, %u handshake calls, %u busy, %u passes with all in body\n",
           name, slots, net_handshakes, net_busy, overlap);
    finish();
}

static void case_one(void) { run_paced("one verified paced transfer", 1); }
static void case_two(void) { run_paced("two concurrent verified paced transfers", 2); }

/* A refused certificate: the right code, one END, not one HTTP byte. */
static void refused(const char *name, int leaf, const char *url, int32_t code) {
    t_start(name, leaf);
    struct owner o[1] = {{FNV0, 0, 512}};
    CHECK(open_slot(0, url, 1024, 1) == 0);
    for (int guard = 0; guard < 20000 && !all_ended(1); guard++)
        step_all(o, 1);
    for (int i = 0; i < 200; i++)
        step_all(o, 1);
    zt_state_t st;
    CHECK(zt_state(0, &st));
    if (st.code != code)
        printf("     code %d want %d\n", st.code, code);
    CHECK(st.code == code);
    CHECK(st.end_events == 1 && st.readable_events == 0);
    CHECK(client_ssl_writes == 0);
    CHECK(hs[0].req_len == 0 && count_gets(&hs[0]) == 0);
    CHECK(!hs[0].responded);
    CHECK(cs[0].closes == 1);
    CHECK(live_tls[SIDE_CLIENT] == 0);
    CHECK(lock_rules());
    finish();
}

static void tcase_expired(void) {
    refused("expired certificate sends no request", LEAF_EXPIRED,
            "https://tls.test:8443/paced/n", 7);
}
static void tcase_wrong_ca(void) {
    refused("certificate from another CA sends no request", LEAF_WRONGCA,
            "https://tls.test:8443/paced/n", 5);
}
static void tcase_wrong_name(void) {
    refused("certificate for another name sends no request", LEAF_GOOD,
            "https://other.test:8443/paced/n", 6);
}

/* check_clock: an unset clock ends before any lookup or connect. Without
 * it the dates are still verified. */
static void tcase_clock(void) {
    t_start("unset clock: clock when checked, cert-time otherwise", LEAF_GOOD);
    clock_s = CLOCK_UNSET;
    struct owner o[2] = {{FNV0, 0, 512}, {FNV0, 0, 512}};
    CHECK(open_slot(0, "https://tls.test:8443/paced/n", 1024, 1) == 0);
    for (int i = 0; i < 50; i++)
        step_all(o, 1);
    zt_state_t st;
    CHECK(zt_state(0, &st) && st.code == 1 && st.detail == 2021);
    CHECK(net_dns_starts == 0 && accepted == 0);
    CHECK(open_slot(1, "https://tls.test:8443/paced/n", 1024, 0) == 0);
    for (int guard = 0; guard < 20000 && !all_ended(2); guard++)
        step_all(o, 2);
    CHECK(zt_state(1, &st) && st.code == 7);
    CHECK(client_ssl_writes == 0 && hs[0].req_len == 0);
    CHECK(live_tls[SIDE_CLIENT] == 0);
    finish();
}

/* Backpressure over the real stack: with the ring full the transfer stops
 * reading, the TCP window closes and the server cannot send the rest. The
 * idle deadline does not fire meanwhile. Reading resumes the flow. */
static void case_backpressure(void) {
    t_start("full ring stops the reads and the peer", LEAF_GOOD);
    body_len_for[0] = 30000;
    pace = 4096;
    struct owner o[1] = {{FNV0, 0, 0}};
    CHECK(zt_open(0, 1, (const uint8_t *)"https://tls.test:8443/paced/n", 29, 256, 600000, 2000,
                  1, now_ms) == 0);
    zt_state_t st;
    for (int guard = 0; guard < 20000; guard++) {
        step_all(o, 1);
        if (zt_state(0, &st) && st.available == 256)
            break;
    }
    CHECK(st.phase == PHASE_BODY && st.available == 256);
    for (int i = 0; i < 2000; i++)
        step_all(o, 1);
    size_t sent_then = hs[0].resp_off;
    uint64_t received_then = st.received;
    for (int i = 0; i < 3000; i++)
        step_all(o, 1);
    CHECK(zt_state(0, &st));
    CHECK(st.phase == PHASE_BODY && st.code == -1); /* idle 2000 ms paused */
    CHECK(st.received == received_then && st.received == 256);
    CHECK(hs[0].resp_off == sent_then);
    CHECK(sent_then < hs[0].resp_len);
    printf("note backpressure: server stalled at %zu of %zu bytes, ring 256\n", sent_then,
           hs[0].resp_len);
    o[0].rate = 200;
    for (int guard = 0; guard < 200000 && !all_ended(1); guard++) {
        step_all(o, 1);
    }
    if (!zt_state(0, &st) || st.code != 0)
        diag(1);
    CHECK(zt_state(0, &st) && st.code == 0 && st.detail == 30000);
    CHECK(o[0].digest == body_digest_for[0] && o[0].got == 30000);
    CHECK(count_gets(&hs[0]) == 1);
    CHECK(max_read_len[0] <= 256);
    finish();
}

/* Drain: the stream closes when the last byte is in the ring; OK only after
 * the owner read it. */
static void case_drain(void) {
    t_start("drain closes the stream and waits for the owner", LEAF_GOOD);
    body_len_for[0] = 200;
    struct owner o[1] = {{FNV0, 0, 0}};
    CHECK(open_slot(0, "https://tls.test:8443/paced/n", 256, 1) == 0);
    zt_state_t st;
    for (int guard = 0; guard < 20000; guard++) {
        step_all(o, 1);
        if (zt_state(0, &st) && st.phase == PHASE_DRAIN)
            break;
    }
    CHECK(st.phase == PHASE_DRAIN && cs[0].closes == 1 && live_tls[SIDE_CLIENT] == 0);
    for (int i = 0; i < 500; i++)
        step_all(o, 1);
    CHECK(zt_state(0, &st) && st.phase == PHASE_DRAIN && st.end_events == 0);
    o[0].rate = 64;
    for (int guard = 0; guard < 1000 && !all_ended(1); guard++)
        step_all(o, 1);
    CHECK(zt_state(0, &st) && st.code == 0 && st.detail == 200);
    CHECK(o[0].digest == body_digest_for[0]);
    finish();
}

/* Cancel mid-body: silent, the TLS client freed and the stream closed once. */
static void case_cancel(void) {
    t_start("silent cancel mid-body releases once", LEAF_GOOD);
    body_len_for[0] = 30000;
    struct owner o[1] = {{FNV0, 0, 100}};
    CHECK(open_slot(0, "https://tls.test:8443/paced/n", 256, 1) == 0);
    zt_state_t st;
    for (int guard = 0; guard < 20000; guard++) {
        step_all(o, 1);
        if (zt_state(0, &st) && st.received > 1000)
            break;
    }
    CHECK(st.phase == PHASE_BODY);
    zt_close(0);
    step_all(o, 1);
    CHECK(!zt_state(0, &st)); /* slot emptied */
    for (int i = 0; i < 200; i++)
        step_all(o, 1);
    CHECK(cs[0].closes == 1 && live_tls[SIDE_CLIENT] == 0);
    CHECK(count_gets(&hs[0]) == 1);
    finish();
}

int main(int argc, char **argv) {
    if (argc != 2) {
        printf("usage: %s <fixture directory>\n", argv[0]);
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
    if (0)
        n36_main(argc, argv); /* the N36 cases run in their own check */
    case_one();
    t_drain();
    case_two();
    t_drain();
    tcase_expired();
    t_drain();
    tcase_wrong_ca();
    t_drain();
    tcase_wrong_name();
    t_drain();
    tcase_clock();
    t_drain();
    case_backpressure();
    t_drain();
    case_drain();
    t_drain();
    case_cancel();
    t_drain();
    if (failures != 0) {
        printf("%d failures\n", failures);
        return 1;
    }
    printf("transfer integration tests: ok\n");
    return 0;
}

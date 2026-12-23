// SPDX-License-Identifier: Apache-2.0
//
// `_nhttest`: raw lwIP clients for the CTF11 HTTP transport test, and the
// seams of znet_http_lwip.c. The clients run on the stack of `_nsvctest`,
// whose fake wire carries the segments of both ends. Everything they do holds
// the port lock, so a lock violation counted by `_nsvctest` is the
// transport's.

#include <string.h>

#include "py/obj.h"
#include "py/runtime.h"

#include "lwip/inet_chksum.h"
#include "lwip/mem.h"
#include "lwip/memp.h"
#include "lwip/priv/tcp_priv.h"
#include "lwip/tcp.h"

#include "cyw43.h"
#include "znet_http_lwip.h"
#include "znet_http_server.h"
#include "seams.h"

#define PEERS 12u
#define IN_MAX 70000u
#define FILL_MAX 24u

typedef struct {
    struct tcp_pcb *pcb;
    bool connected, fin, hold, deaf;
    err_t err;
    uint32_t in_len, owed;
    int mss, window; // what the wire makes of its announcements, 0 as they are
    int behind;      // and how many bytes its acknowledgments lack
    int late_mss;    // an MSS option for its next segment without SYN, 0 for none
    int longest;     // most bytes in one segment to it
    uint8_t in[IN_MAX];
} peer_t;

static peer_t peers[PEERS];
static struct tcp_pcb *filler[FILL_MAX];

// ---- the seams --------------------------------------------------------------

static int core;
MP_REGISTER_ROOT_POINTER(mp_obj_t nhttest_on_wait);

int nht_core(void) {
    return core;
}

MP_REGISTER_ROOT_POINTER(mp_obj_t nhttest_on_collect);

// The test's callable plays core 0 for a moment. It may raise, which leaves
// the wait as a reset of core 1 does.
static void play_core0(mp_obj_t f) {
    int was = core;
    core = 0;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_call_function_0(f);
        nlr_pop();
        core = was;
    } else {
        core = was;
        nlr_jump(nlr.ret_val);
    }
}

void nht_relax(void) {
    if (MP_STATE_VM(nhttest_on_wait) == MP_OBJ_NULL) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("core 1 waits for nobody"));
    }
    play_core0(MP_STATE_VM(nhttest_on_wait));
}

void nht_collect(void) {
    if (MP_STATE_VM(nhttest_on_collect) != MP_OBJ_NULL) {
        play_core0(MP_STATE_VM(nhttest_on_collect));
    }
}

// Runs f once core 1 saw an answer and before it takes it; None for nothing.
static mp_obj_t t_on_collect(mp_obj_t f) {
    MP_STATE_VM(nhttest_on_collect) = f == mp_const_none ? MP_OBJ_NULL : f;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_on_collect_obj, t_on_collect);

static mp_obj_t t_core(mp_obj_t n, mp_obj_t f) {
    core = (int)mp_obj_get_int(n);
    MP_STATE_VM(nhttest_on_wait) = f == mp_const_none ? MP_OBJ_NULL : f;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_core_obj, t_core);

// The smallest segment the transport accepts. 536 as in the image; the test
// lowers it to reach the deadline behind it.
static uint32_t segment_min = 536;

uint32_t nht_floor(void) {
    return segment_min;
}

static mp_obj_t t_floor(mp_obj_t n) {
    segment_min = (uint32_t)mp_obj_get_int(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_floor_obj, t_floor);

// ---- clients ----------------------------------------------------------------

static peer_t *peer(mp_obj_t i_in) {
    mp_int_t i = mp_obj_get_int(i_in);
    if (i < 0 || i >= (mp_int_t)PEERS) {
        mp_raise_ValueError(MP_ERROR_TEXT("peer"));
    }
    return &peers[i];
}

static err_t on_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)err;
    peer_t *c = arg;
    if (p == NULL) {
        c->fin = true;
        return ERR_OK;
    }
    if (c->in_len + p->tot_len > IN_MAX) {
        return ERR_MEM;
    }
    pbuf_copy_partial(p, c->in + c->in_len, p->tot_len, 0);
    c->in_len += p->tot_len;
    if (c->hold) {
        c->owed += p->tot_len; // the window stays shut
    } else {
        tcp_recved(pcb, p->tot_len);
    }
    pbuf_free(p);
    return ERR_OK;
}

static void on_err(void *arg, err_t err) {
    peer_t *c = arg;
    if (c != NULL) { // NULL after a fault of the transport took the PCB over
        c->pcb = NULL;
        c->err = err;
    }
}

static err_t on_connected(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)pcb;
    (void)err;
    ((peer_t *)arg)->connected = true;
    return ERR_OK;
}

static void drop(peer_t *c, bool abort) {
    if (c->pcb != NULL) {
        tcp_arg(c->pcb, NULL);
        tcp_recv(c->pcb, NULL);
        tcp_err(c->pcb, NULL);
        if (abort || tcp_close(c->pcb) != ERR_OK) {
            tcp_abort(c->pcb);
        }
        c->pcb = NULL;
    }
}

// ---- the wire between the clients and the server ----------------------------

static netif_output_fn wire_output;

static void checksum(struct pbuf *p, struct tcp_hdr *h, const ip4_addr_t *src, const ip4_addr_t *dst) {
    h->chksum = 0;
    pbuf_remove_header(p, IP_HLEN);
    h->chksum = ip_chksum_pseudo(p, IP_PROTO_TCP, p->tot_len, (const ip_addr_t *)src, (const ip_addr_t *)dst);
    pbuf_add_header(p, IP_HLEN);
}

// Makes a client announce another MSS (-1 for none) or a smaller window.
static void reshape(struct pbuf *p, struct tcp_hdr *h, const peer_t *c) {
    struct ip_hdr *ip = p->payload;
    if (c->window != 0 && lwip_ntohs(h->wnd) > c->window) {
        h->wnd = lwip_htons((u16_t)c->window);
    }
    h->ackno = lwip_htonl(lwip_ntohl(h->ackno) - (u32_t)c->behind);
    uint8_t *opt = (uint8_t *)(h + 1);
    if (c->mss != 0 && (TCPH_FLAGS(h) & TCP_SYN) != 0 && opt[0] == 2 && opt[1] == 4) {
        if (c->mss < 0) {
            memset(opt, 1, 4);
        } else {
            opt[2] = (uint8_t)(c->mss >> 8);
            opt[3] = (uint8_t)c->mss;
        }
    }
    ip4_addr_t src, dst;
    ip4_addr_copy(src, ip->src);
    ip4_addr_copy(dst, ip->dest);
    checksum(p, h, &src, &dst);
}

// Sends a client's segment with an MSS option, which only a SYN may have.
static err_t with_mss(struct netif *nif, const struct pbuf *p, const ip4_addr_t *to, int mss) {
    struct pbuf *q = pbuf_alloc(PBUF_RAW, (u16_t)(p->tot_len + 4u), PBUF_RAM);
    if (q == NULL) {
        return ERR_MEM;
    }
    uint8_t *f = q->payload;
    u16_t head = (u16_t)(IP_HLEN + TCPH_HDRLEN_BYTES((struct tcp_hdr *)((uint8_t *)p->payload + IP_HLEN)));
    pbuf_copy_partial(p, f, head, 0);
    pbuf_copy_partial(p, f + head + 4, (u16_t)(p->tot_len - head), head);
    f[head] = 2;
    f[head + 1] = 4;
    f[head + 2] = (uint8_t)(mss >> 8);
    f[head + 3] = (uint8_t)mss;
    struct ip_hdr *ip = q->payload;
    struct tcp_hdr *h = (struct tcp_hdr *)(ip + 1);
    TCPH_HDRLEN_SET(h, (head - IP_HLEN + 4) / 4);
    IPH_LEN_SET(ip, lwip_htons(q->tot_len));
    IPH_CHKSUM_SET(ip, 0);
    IPH_CHKSUM_SET(ip, inet_chksum(ip, IP_HLEN));
    ip4_addr_t src, dst;
    ip4_addr_copy(src, ip->src);
    ip4_addr_copy(dst, ip->dest);
    checksum(q, h, &src, &dst);
    err_t err = wire_output(nif, q, to);
    pbuf_free(q);
    return err;
}

// Loses every segment to and from a deaf client.
static err_t output_filter(struct netif *nif, struct pbuf *p, const ip4_addr_t *dst) {
    if (p->len >= IP_HLEN + TCP_HLEN && IPH_PROTO((struct ip_hdr *)p->payload) == IP_PROTO_TCP) {
        struct tcp_hdr *h = (struct tcp_hdr *)((uint8_t *)p->payload + IP_HLEN);
        u16_t from = lwip_ntohs(h->src), to = lwip_ntohs(h->dest);
        for (uint32_t i = 0; i < PEERS; ++i) {
            struct tcp_pcb *pcb = peers[i].pcb;
            if (pcb == NULL || (pcb->local_port != from && pcb->local_port != to)) {
                continue;
            }
            if (peers[i].deaf) {
                return ERR_OK;
            }
            if (pcb->local_port == to) {
                int len = (int)p->tot_len - IP_HLEN - TCPH_HDRLEN_BYTES(h);
                peers[i].longest = LWIP_MAX(peers[i].longest, len);
            }
            if (pcb->local_port == from && (peers[i].mss | peers[i].window | peers[i].behind) != 0) {
                reshape(p, h, &peers[i]);
            }
            if (pcb->local_port == from && peers[i].late_mss != 0 && (TCPH_FLAGS(h) & TCP_SYN) == 0) {
                int mss = peers[i].late_mss;
                peers[i].late_mss = 0;
                return with_mss(nif, p, dst, mss);
            }
        }
    }
    return wire_output(nif, p, dst);
}

static struct netif *filtered(void) {
    struct netif *nif = &cyw43_state.netif[CYW43_ITF_STA];
    if (nif->output != output_filter) {
        wire_output = nif->output;
        nif->output = output_filter;
    }
    return nif;
}

// What the next clients announce: their MSS and their largest window.
static int next_mss, next_window;

static mp_obj_t t_shape(mp_obj_t mss, mp_obj_t window) {
    next_mss = (int)mp_obj_get_int(mss);
    next_window = (int)mp_obj_get_int(window);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_shape_obj, t_shape);

// A client on a slow link: its acknowledgments always lack the last n bytes.
static mp_obj_t t_behind(mp_obj_t i, mp_obj_t n) {
    peer(i)->behind = (int)mp_obj_get_int(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_behind_obj, t_behind);

// The client's next segment has an MSS option.
static mp_obj_t t_late_mss(mp_obj_t i, mp_obj_t mss) {
    peer(i)->late_mss = (int)mp_obj_get_int(mss);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_late_mss_obj, t_late_mss);

static void inject(const ip4_addr_t *from, u16_t sport, u16_t dport, u16_t flags, u32_t seq, u32_t ack, int mss);

// Somebody else on the network sends an MSS option in the client's name. The
// sequence number does not fit, and lwIP drops the segment.
static mp_obj_t t_forge(mp_obj_t i, mp_obj_t mss) {
    peer_t *c = peer(i);
    CYW43_THREAD_ENTER
    if (c->pcb != NULL) {
        inject(netif_ip4_addr(filtered()), c->pcb->local_port, c->pcb->remote_port, TCP_ACK,
            c->pcb->snd_nxt + 100000u, c->pcb->rcv_nxt + 100000u, (int)mp_obj_get_int(mss));
    }
    CYW43_THREAD_EXIT
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_forge_obj, t_forge);

// From now on the client announces at most n bytes of window; 0 for no limit.
static mp_obj_t t_narrow(mp_obj_t i, mp_obj_t n) {
    peer(i)->window = (int)mp_obj_get_int(n);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_narrow_obj, t_narrow);

// Another service of the badge, which listens on a port outside the test's
// range; 0 ends it. Returns how many connections it has, half-open or not.
static mp_obj_t t_other(mp_obj_t port_in) {
    static struct tcp_pcb *other;
    static u16_t port;
    u16_t want = (u16_t)mp_obj_get_int(port_in);
    uint32_t n = 0;
    CYW43_THREAD_ENTER
    if (other == NULL && want != 0) {
        struct tcp_pcb *pcb = tcp_new_ip_type(IPADDR_TYPE_V4);
        if (pcb != NULL && tcp_bind(pcb, IP4_ADDR_ANY, want) == ERR_OK) {
            other = tcp_listen(pcb);
            port = want;
        }
    }
    struct tcp_pcb *p = tcp_active_pcbs;
    while (p != NULL) {
        struct tcp_pcb *next = p->next;
        if (other != NULL && p->local_port == port) {
            ++n;
            if (want == 0) {
                tcp_abort(p);
                next = tcp_active_pcbs;
            }
        }
        p = next;
    }
    if (other != NULL && want == 0) {
        (void)tcp_close(other);
        other = NULL;
    }
    CYW43_THREAD_EXIT
    return MP_OBJ_NEW_SMALL_INT(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_other_obj, t_other);

// One segment without data that no TCP client on this stack made.
static void inject(const ip4_addr_t *from, u16_t sport, u16_t dport, u16_t flags, u32_t seq, u32_t ack, int mss) {
    struct netif *nif = filtered();
    u16_t opts = mss != 0 ? 4 : 0;
    struct pbuf *p = pbuf_alloc(PBUF_RAW, (u16_t)(IP_HLEN + TCP_HLEN + opts), PBUF_RAM);
    if (p == NULL) {
        return;
    }
    memset(p->payload, 0, p->len);
    struct ip_hdr *ip = p->payload;
    struct tcp_hdr *h = (struct tcp_hdr *)(ip + 1);
    ip4_addr_t src = *from, dst = *netif_ip4_addr(nif);
    IPH_VHL_SET(ip, 4, IP_HLEN / 4);
    IPH_LEN_SET(ip, lwip_htons(p->tot_len));
    IPH_TTL_SET(ip, 64);
    IPH_PROTO_SET(ip, IP_PROTO_TCP);
    ip4_addr_copy(ip->src, src);
    ip4_addr_copy(ip->dest, dst);
    IPH_CHKSUM_SET(ip, inet_chksum(ip, IP_HLEN));
    h->src = lwip_htons(sport);
    h->dest = lwip_htons(dport);
    h->seqno = lwip_htonl(seq);
    h->ackno = lwip_htonl(ack);
    TCPH_HDRLEN_FLAGS_SET(h, (TCP_HLEN + opts) / 4, flags);
    h->wnd = lwip_htons(6400);
    if (mss != 0) {
        uint8_t *opt = (uint8_t *)(h + 1);
        opt[0] = 2;
        opt[1] = 4;
        opt[2] = (uint8_t)(mss >> 8);
        opt[3] = (uint8_t)mss;
    }
    checksum(p, h, &src, &dst);
    wire_output(nif, p, &dst);
    pbuf_free(p);
}

// raw(source port, port, flags, sequence, acknowledgment): one segment from
// 10.0.0.77, a host that never answers.
static mp_obj_t t_raw(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    ip4_addr_t src;
    IP4_ADDR(&src, 10, 0, 0, 77);
    CYW43_THREAD_ENTER
    inject(&src, (u16_t)mp_obj_get_int(args[0]), (u16_t)mp_obj_get_int(args[1]), (u16_t)mp_obj_get_int(args[2]),
        (u32_t)mp_obj_get_int(args[3]), (u32_t)mp_obj_get_int(args[4]), 0);
    CYW43_THREAD_EXIT
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(t_raw_obj, 5, 5, t_raw);

// connect(peer, port, hold): the netif's own address, so the wire returns it.
static mp_obj_t t_connect(mp_obj_t i, mp_obj_t port, mp_obj_t hold) {
    peer_t *c = peer(i);
    CYW43_THREAD_ENTER
    drop(c, true);
    memset(c, 0, sizeof *c);
    c->hold = mp_obj_is_true(hold);
    c->mss = next_mss;
    c->window = next_window;
    (void)filtered();
    err_t err = ERR_MEM;
    c->pcb = tcp_new_ip_type(IPADDR_TYPE_V4);
    if (c->pcb != NULL) {
        tcp_arg(c->pcb, c);
        tcp_recv(c->pcb, on_recv);
        tcp_err(c->pcb, on_err);
        err = tcp_connect(c->pcb, netif_ip_addr4(&cyw43_state.netif[CYW43_ITF_STA]),
            (u16_t)mp_obj_get_int(port), on_connected);
        if (err != ERR_OK) {
            drop(c, true);
        }
    }
    CYW43_THREAD_EXIT
    return MP_OBJ_NEW_SMALL_INT(err);
}
static MP_DEFINE_CONST_FUN_OBJ_3(t_connect_obj, t_connect);

static mp_obj_t t_send(mp_obj_t i, mp_obj_t data) {
    peer_t *c = peer(i);
    mp_buffer_info_t b;
    mp_get_buffer_raise(data, &b, MP_BUFFER_READ);
    CYW43_THREAD_ENTER
    err_t err = c->pcb == NULL ? ERR_CONN : tcp_write(c->pcb, b.buf, (u16_t)b.len, TCP_WRITE_FLAG_COPY);
    if (err == ERR_OK) {
        tcp_output(c->pcb);
    }
    CYW43_THREAD_EXIT
    return MP_OBJ_NEW_SMALL_INT(err);
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_send_obj, t_send);

// Opens the window of a held client again.
static mp_obj_t t_release(mp_obj_t i) {
    peer_t *c = peer(i);
    CYW43_THREAD_ENTER
    c->hold = false;
    while (c->pcb != NULL && c->owed > 0) {
        u16_t n = c->owed > 0xffffu ? 0xffffu : (u16_t)c->owed;
        tcp_recved(c->pcb, n);
        c->owed -= n;
    }
    CYW43_THREAD_EXIT
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_release_obj, t_release);

// Reads n bytes of what a held client has and tells the server at once, which
// lwIP does not do for a small step. What the peer sends next fills it again.
static mp_obj_t t_trickle(mp_obj_t i, mp_obj_t n_in) {
    peer_t *c = peer(i);
    u16_t n = (u16_t)mp_obj_get_int(n_in);
    CYW43_THREAD_ENTER
    if (c->pcb != NULL && c->owed >= n) {
        c->owed -= n;
        tcp_recved(c->pcb, n);
        c->pcb->rcv_ann_wnd = c->pcb->rcv_wnd;
        tcp_ack_now(c->pcb);
        tcp_output(c->pcb);
    }
    CYW43_THREAD_EXIT
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_trickle_obj, t_trickle);

static mp_obj_t deaf(mp_obj_t i, bool on) {
    CYW43_THREAD_ENTER
    (void)filtered();
    peer(i)->deaf = on;
    CYW43_THREAD_EXIT
    return mp_const_none;
}

static mp_obj_t t_longest(mp_obj_t i) {
    return MP_OBJ_NEW_SMALL_INT(peer(i)->longest);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_longest_obj, t_longest);

static mp_obj_t t_deaf(mp_obj_t i) {
    return deaf(i, true);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_deaf_obj, t_deaf);

// The deaf client is back.
static mp_obj_t t_hear(mp_obj_t i) {
    return deaf(i, false);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_hear_obj, t_hear);

// end(peer, how): 0 close, 1 abort, 2 close the sending side only.
static mp_obj_t t_end(mp_obj_t i, mp_obj_t how) {
    peer_t *c = peer(i);
    int h = (int)mp_obj_get_int(how);
    CYW43_THREAD_ENTER
    if (h == 2) {
        if (c->pcb != NULL) {
            (void)tcp_shutdown(c->pcb, 0, 1);
        }
    } else {
        drop(c, h == 1);
    }
    CYW43_THREAD_EXIT
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_end_obj, t_end);

static mp_obj_t t_received(mp_obj_t i) {
    peer_t *c = peer(i);
    return mp_obj_new_bytes(c->in, c->in_len);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_received_obj, t_received);

// (connected, the server closed its side, the lwIP error that ended it or 0)
static mp_obj_t t_state(mp_obj_t i) {
    peer_t *c = peer(i);
    mp_obj_t items[3] = {mp_obj_new_bool(c->connected), mp_obj_new_bool(c->fin), MP_OBJ_NEW_SMALL_INT(c->err)};
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_state_obj, t_state);

// Takes PCBs until only `spare` are left, or gives all back with -1.
static mp_obj_t t_spare_pcbs(mp_obj_t spare_in) {
    mp_int_t spare = mp_obj_get_int(spare_in);
    uint32_t n = 0;
    CYW43_THREAD_ENTER
    for (uint32_t i = 0; i < FILL_MAX; ++i) {
        if (filler[i] != NULL) {
            memp_free(MEMP_TCP_PCB, filler[i]);
            filler[i] = NULL;
        }
    }
    if (spare >= 0) {
        // memp directly: tcp_new() would evict a live connection.
        while (n < FILL_MAX && (filler[n] = memp_malloc(MEMP_TCP_PCB)) != NULL) {
            memset(filler[n], 0, sizeof *filler[n]);
            ++n;
        }
        for (mp_int_t k = 0; k < spare && n > 0; ++k) {
            memp_free(MEMP_TCP_PCB, filler[--n]);
            filler[n] = NULL;
        }
    }
    CYW43_THREAD_EXIT
    return MP_OBJ_NEW_SMALL_INT(n);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_spare_pcbs_obj, t_spare_pcbs);

static uint32_t count(struct tcp_pcb *p) {
    uint32_t n = 0;
    for (; p != NULL; p = p->next) {
        ++n;
    }
    return n;
}

// (listening PCBs, active PCBs, PCBs in TIME_WAIT)
static mp_obj_t t_pcbs(void) {
    CYW43_THREAD_ENTER
    uint32_t l = 0, a = count(tcp_active_pcbs), w = count(tcp_tw_pcbs);
    for (struct tcp_pcb_listen *p = tcp_listen_pcbs.listen_pcbs; p != NULL; p = p->next) {
        ++l;
    }
    CYW43_THREAD_EXIT
    mp_obj_t items[3] = {MP_OBJ_NEW_SMALL_INT(l), MP_OBJ_NEW_SMALL_INT(a), MP_OBJ_NEW_SMALL_INT(w)};
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_pcbs_obj, t_pcbs);

// The active PCBs of the server's side, by state: (all, FIN_WAIT_1, FIN_WAIT_2,
// LAST_ACK). The test listens on ports 8080 to 8089.
static mp_obj_t t_server_pcbs(void) {
    uint32_t n[4] = {0};
    CYW43_THREAD_ENTER
    for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
        if (p->local_port >= 8080 && p->local_port < 8090) {
            n[0]++;
            n[1] += p->state == FIN_WAIT_1;
            n[2] += p->state == FIN_WAIT_2;
            n[3] += p->state == LAST_ACK;
        }
    }
    CYW43_THREAD_EXIT
    mp_obj_t items[4];
    for (uint32_t i = 0; i < 4; ++i) {
        items[i] = MP_OBJ_NEW_SMALL_INT(n[i]);
    }
    return mp_obj_new_tuple(4, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_server_pcbs_obj, t_server_pcbs);

// The bytes of lwIP's heap that 128-byte blocks can still have.
static mp_obj_t t_heap_left(void) {
    static void *blocks[1024];
    uint32_t n = 0;
    CYW43_THREAD_ENTER
    while (n < 1024 && (blocks[n] = mem_malloc(128)) != NULL) {
        ++n;
    }
    for (uint32_t i = 0; i < n; ++i) {
        mem_free(blocks[i]);
    }
    CYW43_THREAD_EXIT
    return MP_OBJ_NEW_SMALL_INT(n * 128u);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_heap_left_obj, t_heap_left);

// Fills lwIP's heap but for 16 holes of 256 bytes, which small frames fit and a
// full send does not, or gives all back.
static mp_obj_t t_hog(mp_obj_t on) {
    static void *blocks[1024];
    CYW43_THREAD_ENTER
    for (uint32_t i = 0; i < 1024; ++i) {
        if (mp_obj_is_true(on)) {
            blocks[i] = mem_malloc(256);
        } else if (blocks[i] != NULL) {
            mem_free(blocks[i]);
            blocks[i] = NULL;
        }
    }
    for (uint32_t i = 0; i < 32 && blocks[i] != NULL; i += 2) {
        mem_free(blocks[i]);
        blocks[i] = NULL;
    }
    CYW43_THREAD_EXIT
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_hog_obj, t_hog);

// (most bytes, most pbufs) that one connection of the server queues.
static mp_obj_t t_queued(void) {
    uint32_t bytes = 0, pbufs = 0;
    CYW43_THREAD_ENTER
    for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
        if (p->local_port >= 8080 && p->local_port < 8090) {
            bytes = LWIP_MAX(bytes, (uint32_t)TCP_SND_BUF - tcp_sndbuf(p));
            pbufs = LWIP_MAX(pbufs, tcp_sndqueuelen(p));
        }
    }
    CYW43_THREAD_EXIT
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(bytes), MP_OBJ_NEW_SMALL_INT(pbufs)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_queued_obj, t_queued);

static mp_obj_t t_transport(void) {
    znhl_stats_t s = znhl_stats();
    mp_obj_t items[13] = {
        mp_obj_new_int_from_uint(s.opened), mp_obj_new_int_from_uint(s.refused),
        mp_obj_new_int_from_uint(s.remote), mp_obj_new_int_from_uint(s.withdrawn),
        mp_obj_new_int_from_uint(s.expired), mp_obj_new_int_from_uint(s.ended),
        mp_obj_new_int_from_uint(s.accepted), mp_obj_new_int_from_uint(s.full),
        mp_obj_new_int_from_uint(s.stalled), mp_obj_new_int_from_uint(s.cut),
        mp_obj_new_int_from_uint(s.small), mp_obj_new_int_from_uint(s.half_open),
        mp_obj_new_int_from_uint(s.remss),
    };
    return mp_obj_new_tuple(13, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_transport_obj, t_transport);

// (servers opened, peers opened, peers closed, refused connections, bad
// transport results) of the binding.
static mp_obj_t t_binding(void) {
    znht_stats_t s = znht_stats();
    mp_obj_t items[5] = {
        mp_obj_new_int_from_uint(s.servers_open), mp_obj_new_int_from_uint(s.peers_open),
        mp_obj_new_int_from_uint(s.peers_closed), mp_obj_new_int_from_uint(s.refused),
        mp_obj_new_int_from_uint(s.bad_result),
    };
    return mp_obj_new_tuple(5, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_binding_obj, t_binding);

static const mp_rom_map_elem_t globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__nhttest)},
    {MP_ROM_QSTR(MP_QSTR_core), MP_ROM_PTR(&t_core_obj)},
    {MP_ROM_QSTR(MP_QSTR_on_collect), MP_ROM_PTR(&t_on_collect_obj)},
    {MP_ROM_QSTR(MP_QSTR_floor), MP_ROM_PTR(&t_floor_obj)},
    {MP_ROM_QSTR(MP_QSTR_shape), MP_ROM_PTR(&t_shape_obj)},
    {MP_ROM_QSTR(MP_QSTR_behind), MP_ROM_PTR(&t_behind_obj)},
    {MP_ROM_QSTR(MP_QSTR_late_mss), MP_ROM_PTR(&t_late_mss_obj)},
    {MP_ROM_QSTR(MP_QSTR_forge), MP_ROM_PTR(&t_forge_obj)},
    {MP_ROM_QSTR(MP_QSTR_narrow), MP_ROM_PTR(&t_narrow_obj)},
    {MP_ROM_QSTR(MP_QSTR_other), MP_ROM_PTR(&t_other_obj)},
    {MP_ROM_QSTR(MP_QSTR_hear), MP_ROM_PTR(&t_hear_obj)},
    {MP_ROM_QSTR(MP_QSTR_raw), MP_ROM_PTR(&t_raw_obj)},
    {MP_ROM_QSTR(MP_QSTR_hog), MP_ROM_PTR(&t_hog_obj)},
    {MP_ROM_QSTR(MP_QSTR_queued), MP_ROM_PTR(&t_queued_obj)},
    {MP_ROM_QSTR(MP_QSTR_trickle), MP_ROM_PTR(&t_trickle_obj)},
    {MP_ROM_QSTR(MP_QSTR_longest), MP_ROM_PTR(&t_longest_obj)},
    {MP_ROM_QSTR(MP_QSTR_deaf), MP_ROM_PTR(&t_deaf_obj)},
    {MP_ROM_QSTR(MP_QSTR_server_pcbs), MP_ROM_PTR(&t_server_pcbs_obj)},
    {MP_ROM_QSTR(MP_QSTR_heap_left), MP_ROM_PTR(&t_heap_left_obj)},
    {MP_ROM_QSTR(MP_QSTR_connect), MP_ROM_PTR(&t_connect_obj)},
    {MP_ROM_QSTR(MP_QSTR_send), MP_ROM_PTR(&t_send_obj)},
    {MP_ROM_QSTR(MP_QSTR_release), MP_ROM_PTR(&t_release_obj)},
    {MP_ROM_QSTR(MP_QSTR_end), MP_ROM_PTR(&t_end_obj)},
    {MP_ROM_QSTR(MP_QSTR_received), MP_ROM_PTR(&t_received_obj)},
    {MP_ROM_QSTR(MP_QSTR_state), MP_ROM_PTR(&t_state_obj)},
    {MP_ROM_QSTR(MP_QSTR_spare_pcbs), MP_ROM_PTR(&t_spare_pcbs_obj)},
    {MP_ROM_QSTR(MP_QSTR_pcbs), MP_ROM_PTR(&t_pcbs_obj)},
    {MP_ROM_QSTR(MP_QSTR_transport), MP_ROM_PTR(&t_transport_obj)},
    {MP_ROM_QSTR(MP_QSTR_binding), MP_ROM_PTR(&t_binding_obj)},
};
static MP_DEFINE_CONST_DICT(globals, globals_table);

const mp_obj_module_t nhttest_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&globals,
};
MP_REGISTER_MODULE(MP_QSTR__nhttest, nhttest_module);

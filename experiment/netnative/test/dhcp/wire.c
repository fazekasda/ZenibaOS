/* N50: the network around the DHCP server. See wire.h. */
#include "wire.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/ip4_addr.h"
#include "lwip/pbuf.h"
#include "lwip/timeouts.h"

struct netif wire_ap, wire_sta, wire_client[WIRE_CLIENTS];

uint64_t now_ms;
static uint32_t rand_state = 1;

u32_t sys_now(void) {
    return (u32_t)now_ms;
}

uint32_t mp_hal_ticks_ms(void) {
    return (uint32_t)now_ms;
}

uint64_t harness_ticks_ms64(void) {
    return now_ms;
}

unsigned int harness_rand(void) {
    rand_state = rand_state * 1103515245u + 12345u;
    return rand_state >> 8;
}

uint32_t get32(const uint8_t *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

void put32(uint8_t *p, uint32_t v) {
    p[0] = v >> 24;
    p[1] = v >> 16;
    p[2] = v >> 8;
    p[3] = v;
}

/* ---- queue --------------------------------------------------------------- */

#define QUEUE_MAX 64
static wire_packet_t queue[QUEUE_MAX];
static int queued;

static err_t output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)dst;
    if (queued == QUEUE_MAX) {
        fprintf(stderr, "wire: queue full\n");
        abort();
    }
    wire_packet_t *w = &queue[queued++];
    memset(w, 0, sizeof(*w));
    w->from = n;
    uint8_t hdr[28];
    if (pbuf_copy_partial(p, hdr, sizeof(hdr), 0) != sizeof(hdr) || hdr[9] != 17) {
        queued--;
        return ERR_OK;
    }
    size_t ihl = (size_t)(hdr[0] & 0x0f) * 4;
    uint8_t udp[8];
    pbuf_copy_partial(p, udp, sizeof(udp), (u16_t)ihl);
    w->src = get32(hdr + 12);
    w->dst = get32(hdr + 16);
    w->sport = (uint16_t)(udp[0] << 8 | udp[1]);
    w->dport = (uint16_t)(udp[2] << 8 | udp[3]);
    size_t total = p->tot_len - ihl - 8;
    if (total > sizeof(w->data)) {
        total = sizeof(w->data);
    }
    w->len = pbuf_copy_partial(p, w->data, (u16_t)total, (u16_t)(ihl + 8));
    return ERR_OK;
}

static err_t netif_setup(struct netif *n) {
    n->output = output;
    n->mtu = 1500;
    n->flags = NETIF_FLAG_BROADCAST;
    n->hwaddr_len = 6;
    return ERR_OK;
}

static void add(struct netif *n, uint32_t ip, uint32_t mask, uint8_t last) {
    ip4_addr_t a, m, g;
    ip4_addr_set_u32(&a, lwip_htonl(ip));
    ip4_addr_set_u32(&m, lwip_htonl(mask));
    ip4_addr_set_zero(&g);
    netif_add(n, &a, &m, &g, NULL, netif_setup, ip4_input);
    static const uint8_t base[6] = {0x02, 0x00, 0x5e, 0x10, 0x00, 0x00};
    memcpy(n->hwaddr, base, 6);
    n->hwaddr[5] = last;
    netif_set_up(n);
    netif_set_link_up(n);
}

void wire_init(void) {
    lwip_init();
    add(&wire_ap, SERVER_IP, 0xffffff00u, 1);
    add(&wire_sta, 0x0a000005u, 0xffffff00u, 2);
    for (int i = 0; i < WIRE_CLIENTS; ++i) {
        add(&wire_client[i], 0, 0, (uint8_t)(0x20 + i));
    }
}

void wire_clear(void) {
    queued = 0;
}

int wire_count(void) {
    return queued;
}

const wire_packet_t *wire_get(int i) {
    return i < queued ? &queue[i] : NULL;
}

static void deliver(struct netif *n, const uint8_t *ip_packet, size_t len) {
    struct pbuf *p = pbuf_alloc(PBUF_RAW, (u16_t)len, PBUF_RAM);
    if (p == NULL) {
        fprintf(stderr, "wire: no pbuf\n");
        abort();
    }
    memcpy(p->payload, ip_packet, len);
    n->input(p, n);
}

void wire_inject(struct netif *n, uint32_t src, uint32_t dst, const uint8_t *payload, size_t len) {
    static uint8_t pkt[1600];
    size_t total = 28 + len;
    if (total > sizeof(pkt)) {
        abort();
    }
    memset(pkt, 0, 28);
    pkt[0] = 0x45;
    pkt[2] = (uint8_t)(total >> 8);
    pkt[3] = (uint8_t)total;
    pkt[8] = 64;
    pkt[9] = 17;
    put32(pkt + 12, src);
    put32(pkt + 16, dst);
    pkt[20] = 0;
    pkt[21] = 68;
    pkt[22] = 0;
    pkt[23] = 67;
    pkt[24] = (uint8_t)((len + 8) >> 8);
    pkt[25] = (uint8_t)(len + 8);
    memcpy(pkt + 28, payload, len);
    deliver(n, pkt, total);
}

static void rebuild(const wire_packet_t *w, struct netif *to) {
    static uint8_t pkt[1600];
    size_t total = 28 + w->len;
    memset(pkt, 0, 28);
    pkt[0] = 0x45;
    pkt[2] = (uint8_t)(total >> 8);
    pkt[3] = (uint8_t)total;
    pkt[8] = 64;
    pkt[9] = 17;
    put32(pkt + 12, w->src);
    put32(pkt + 16, w->dst);
    pkt[20] = (uint8_t)(w->sport >> 8);
    pkt[21] = (uint8_t)w->sport;
    pkt[22] = (uint8_t)(w->dport >> 8);
    pkt[23] = (uint8_t)w->dport;
    pkt[24] = (uint8_t)((w->len + 8) >> 8);
    pkt[25] = (uint8_t)(w->len + 8);
    memcpy(pkt + 28, w->data, w->len);
    deliver(to, pkt, total);
}

void wire_pump(void) {
    sys_check_timeouts();
    for (int rounds = 0; queued > 0; ++rounds) {
        if (rounds > 100) {
            fprintf(stderr, "wire: no quiet point\n");
            abort();
        }
        static wire_packet_t batch[QUEUE_MAX];
        int n = queued;
        memcpy(batch, queue, sizeof(batch[0]) * (size_t)n);
        queued = 0;
        for (int i = 0; i < n; ++i) {
            const wire_packet_t *w = &batch[i];
            if (w->from == &wire_ap) {
                for (int c = 0; c < WIRE_CLIENTS; ++c) {
                    rebuild(w, &wire_client[c]);
                }
            } else if (w->from != &wire_sta) {
                rebuild(w, &wire_ap);
            }
        }
    }
}

void wire_advance(uint32_t ms) {
    while (ms > 0) {
        uint32_t step = ms < 100 ? ms : 100;
        now_ms += step;
        ms -= step;
        wire_pump();
    }
}

/* ---- messages ------------------------------------------------------------ */

void msg_new(msg_t *m, const uint8_t mac[6], uint8_t type, uint32_t xid) {
    memset(m, 0, sizeof(*m));
    m->b[0] = 1;
    m->b[1] = 1;
    m->b[2] = 6;
    put32(m->b + 4, xid);
    memcpy(m->b + 28, mac, 6);
    static const uint8_t cookie[4] = {99, 130, 83, 99};
    memcpy(m->b + 236, cookie, 4);
    m->len = 240;
    msg_opt(m, 53, 1, &type);
}

void msg_opt(msg_t *m, uint8_t code, uint8_t len, const void *data) {
    m->b[m->len++] = code;
    m->b[m->len++] = len;
    memcpy(m->b + m->len, data, len);
    m->len += len;
}

void msg_opt32(msg_t *m, uint8_t code, uint32_t v) {
    uint8_t b[4];
    put32(b, v);
    msg_opt(m, code, 4, b);
}

void msg_end(msg_t *m) {
    m->b[m->len++] = 255;
}

void msg_ciaddr(msg_t *m, uint32_t ip) {
    put32(m->b + 12, ip);
}

reply_t reply_parse(const wire_packet_t *p) {
    reply_t r;
    memset(&r, 0, sizeof(r));
    const uint8_t *b = p->data;
    if (p->len < 240 || p->sport != 67 || p->dport != 68 || b[236] != 99 || b[237] != 130
        || b[238] != 83 || b[239] != 99) {
        return r;
    }
    r.op = b[0];
    r.xid = get32(b + 4);
    r.ciaddr = get32(b + 12);
    r.yiaddr = get32(b + 16);
    r.siaddr = get32(b + 20);
    memcpy(r.chaddr, b + 28, 16);
    r.sname_file_zero = true;
    for (size_t i = 44; i < 236; ++i) {
        if (b[i] != 0) {
            r.sname_file_zero = false;
        }
    }
    size_t i = 240;
    bool end = false;
    while (i < p->len) {
        uint8_t code = b[i];
        if (code == 255) {
            end = true;
            break;
        }
        if (code == 0 || i + 1 >= p->len || i + 2 + b[i + 1] > p->len) {
            return r; /* the server writes no PAD and no truncated option */
        }
        uint8_t len = b[i + 1];
        const uint8_t *v = b + i + 2;
        r.option_count++;
        switch (code) {
            case 53: r.type = len == 1 ? v[0] : 0; break;
            case 1: r.has_mask = len == 4; r.mask = get32(v); break;
            case 3: r.has_router = len == 4; r.router = get32(v); break;
            case 6: r.has_dns = len == 4; r.dns = get32(v); break;
            case 51: r.has_lease = len == 4; r.lease = get32(v); break;
            case 54: r.has_server = len == 4; r.server = get32(v); break;
            default: break;
        }
        i += 2 + len;
    }
    r.valid = end && r.type != 0;
    return r;
}

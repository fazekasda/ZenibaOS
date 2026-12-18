/* N50: differential of the patched server against the stock netutils
 * server of the pinned MicroPython.
 *
 * Built twice, once with each dhcpserver.c, over the same wire (wire.c).
 * Seeded scripts run complete handshakes, repeated DISCOVERs from bound
 * clients, INIT-REBOOT requests for the client's own address and REQUESTs
 * for random pool addresses from clients without a lease, for up to 12
 * clients against 8 addresses, without time passing. Each step prints the
 * reply type and address. run.sh maps the patched server's NAK to "none",
 * which is what the stock server sends where its comments say "Should be
 * NACK", and requires the transcripts to be equal.
 *
 * Left out, because the two servers differ by design: offers held for
 * clients that never request, expiry (the stock 16-bit expiry), RELEASE,
 * RENEWING through ciaddr and a second address for a client that has one.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "wire.h"

#include "shared/netutils/dhcpserver.h"

int harness_printf(const char *fmt, ...) {
    (void)fmt;
    return 0;
}

int harness_puts(const char *s) {
    (void)s;
    return 0;
}

int harness_fprintf(FILE *f, const char *fmt, ...) {
    (void)f;
    (void)fmt;
    return 0;
}

static uint32_t state;

static uint32_t rnd(void) {
    state ^= state << 13;
    state ^= state >> 17;
    state ^= state << 5;
    return state;
}

#define CLIENTS 12

static reply_t send(const msg_t *m, int *count) {
    wire_clear();
    wire_inject(&wire_ap, 0, 0xffffffffu, m->b, m->len);
    *count = wire_count();
    reply_t r;
    memset(&r, 0, sizeof(r));
    if (*count > 0) {
        r = reply_parse(wire_get(0));
    }
    return r;
}

static void show(const char *what, int c, int count, const reply_t *r) {
    if (count == 0) {
        printf("%s %d none\n", what, c);
    } else {
        printf("%s %d %d %u\n", what, c, r->type, r->yiaddr & 0xff);
    }
}

int main(int argc, char **argv) {
    int seeds = argc > 1 ? atoi(argv[1]) : 200;
    int steps = argc > 2 ? atoi(argv[2]) : 200;
    wire_init();
    now_ms = 1000;
    for (int seed = 1; seed <= seeds; ++seed) {
        state = 0x9e3779b9u * (uint32_t)seed;
        static dhcp_server_t d;
        ip_addr_t ip, nm;
        ip_addr_set_ip4_u32(&ip, lwip_htonl(SERVER_IP));
        ip_addr_set_ip4_u32(&nm, lwip_htonl(0xffffff00u));
        memset(&d, 0, sizeof(d));
        dhcp_server_init(&d, &ip, &nm);
        uint32_t bound[CLIENTS + 1] = {0};
        printf("seed %d\n", seed);
        for (int s = 0; s < steps; ++s) {
            int c = 1 + (int)(rnd() % CLIENTS);
            uint8_t mac[6] = {0x02, 0x00, 0x5e, 0x66, 0x00, (uint8_t)c};
            msg_t m;
            int count;
            reply_t r;
            switch (rnd() % 4) {
                case 0: /* full handshake, or a repeated DISCOVER when bound */
                    msg_new(&m, mac, 1, rnd());
                    msg_end(&m);
                    r = send(&m, &count);
                    show("D", c, count, &r);
                    if (count == 0 || r.type != 2 || bound[c] != 0) {
                        break;
                    }
                    msg_new(&m, mac, 3, rnd());
                    msg_opt32(&m, 50, r.yiaddr);
                    msg_opt32(&m, 54, SERVER_IP);
                    msg_end(&m);
                    r = send(&m, &count);
                    show("R", c, count, &r);
                    if (count == 1 && r.type == 5) {
                        bound[c] = r.yiaddr;
                    }
                    break;
                case 1: /* INIT-REBOOT for its own address */
                    if (bound[c] == 0) {
                        break;
                    }
                    msg_new(&m, mac, 3, rnd());
                    msg_opt32(&m, 50, bound[c]);
                    msg_end(&m);
                    r = send(&m, &count);
                    show("B", c, count, &r);
                    break;
                default: { /* a random pool or near address, no lease yet */
                    if (bound[c] != 0) {
                        break;
                    }
                    uint32_t want = POOL_IP(0) - 2 + rnd() % (DHCPS_MAX_IP + 4);
                    msg_new(&m, mac, 3, rnd());
                    msg_opt32(&m, 50, want);
                    if (rnd() % 2) {
                        msg_opt32(&m, 54, SERVER_IP);
                    }
                    msg_end(&m);
                    r = send(&m, &count);
                    show("Q", c, count, &r);
                    if (count == 1 && r.type == 5) {
                        bound[c] = r.yiaddr;
                    }
                    break;
                }
            }
        }
        dhcp_server_deinit(&d);
    }
    return 0;
}

/* N50: the AP-only DHCP server (patches/n50-ap-dhcp-server.patch) on the
 * host.
 *
 * dhcpserver.c is the pinned MicroPython shared/netutils file with the N50
 * patch applied. It is compiled unchanged, except that printf, puts and
 * fprintf are renamed so the harness counts every call. It runs over the
 * unmodified pinned lwIP core with IP-layer netifs (wire.c): the AP netif
 * with the server address, a station netif and four client netifs that run
 * the lwIP DHCP client. All data is synthetic: locally administered MACs
 * 02:00:5e:..., RFC 1918 addresses.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>". The run ends
 * with "dhcp host tests: ok" when all passed. run.sh also builds mutants of
 * the patched server and requires the named case to fail each one.
 */
#define _GNU_SOURCE
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "wire.h"

#include "lwip/dhcp.h"
#include "lwip/udp.h"
#include "py/mperrno.h"
#include "shared/netutils/dhcpserver.h"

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

/* ---- output the server makes --------------------------------------------- */

static int prints;

int harness_printf(const char *fmt, ...) {
    (void)fmt;
    prints++;
    return 0;
}

int harness_puts(const char *s) {
    (void)s;
    prints++;
    return 0;
}

int harness_fprintf(FILE *f, const char *fmt, ...) {
    (void)f;
    (void)fmt;
    prints++;
    return 0;
}

/* ---- helpers ------------------------------------------------------------- */

static dhcp_server_t server;
static ip_addr_t server_ip, server_mask;
static int replies; /* packets the last exchange produced */

static void mac_of(uint8_t mac[6], int n) {
    static const uint8_t base[6] = {0x02, 0x00, 0x5e, 0x77, 0x00, 0x00};
    memcpy(mac, base, 6);
    mac[4] = (uint8_t)(n >> 8);
    mac[5] = (uint8_t)n;
}

/* As cyw43_cb_tcpip_init does: only the IPv4 part is written. With
 * LWIP_IPV6 the rest of ip_addr_t, the type byte included, holds whatever
 * the stack had; here a poison value. */
static uint8_t poison = 0xa5;

static void addr(ip_addr_t *a, uint32_t v) {
    memset(a, poison, sizeof(*a));
    ip4_addr_set_u32(ip_2_ip4(a), lwip_htonl(v));
}

static void start(void) {
    addr(&server_ip, SERVER_IP);
    addr(&server_mask, 0xffffff00u);
    memset(&server, 0xa5, sizeof(server)); /* init must not rely on zeroes */
    dhcp_server_init(&server, &server_ip, &server_mask);
}

static bool pcb_listed(const struct udp_pcb *pcb);

/* A case that failed may leave the server running. */
static void reset(const char *name) {
    if (server.udp != NULL && pcb_listed(server.udp)) {
        dhcp_server_deinit(&server);
    }
    current = name;
    printf("--   %s\n", name);
    now_ms = 1000;
    prints = 0;
    wire_clear();
}

static void pass(void) {
    printf("ok   %s\n", current);
}

static int pcb_count(void) {
    int n = 0;
    for (struct udp_pcb *p = udp_pcbs; p != NULL; p = p->next) {
        n++;
    }
    return n;
}

/* PCBs udp_new can still hand out; an unbound PCB is in no list. */
static int free_pcbs(void) {
    struct udp_pcb *held[MEMP_NUM_UDP_PCB];
    int n = 0;
    while (n < MEMP_NUM_UDP_PCB && (held[n] = udp_new()) != NULL) {
        n++;
    }
    for (int i = 0; i < n; ++i) {
        udp_remove(held[i]);
    }
    return n;
}

static bool pcb_listed(const struct udp_pcb *pcb) {
    for (struct udp_pcb *p = udp_pcbs; p != NULL; p = p->next) {
        if (p == pcb) {
            return true;
        }
    }
    return false;
}

/* Sends m into netif n (broadcast unless dst given) and parses the one
 * reply, if any. replies holds how many packets came out. */
static reply_t exchange_on(struct netif *n, msg_t *m, uint32_t dst) {
    wire_clear();
    wire_inject(n, 0, dst, m->b, m->len);
    replies = wire_count();
    reply_t r;
    memset(&r, 0, sizeof(r));
    if (replies > 0) {
        r = reply_parse(wire_get(0));
    }
    return r;
}

static reply_t exchange(msg_t *m) {
    return exchange_on(&wire_ap, m, 0xffffffffu);
}

static uint32_t xid_seq = 0x1000;

static reply_t discover(int client) {
    uint8_t mac[6];
    mac_of(mac, client);
    msg_t m;
    msg_new(&m, mac, MSG_DISCOVER, ++xid_seq);
    msg_end(&m);
    return exchange(&m);
}

static reply_t request(int client, uint32_t ip, bool server_id) {
    uint8_t mac[6];
    mac_of(mac, client);
    msg_t m;
    msg_new(&m, mac, MSG_REQUEST, ++xid_seq);
    msg_opt32(&m, 50, ip);
    if (server_id) {
        msg_opt32(&m, 54, SERVER_IP);
    }
    msg_end(&m);
    return exchange(&m);
}

/* RENEWING: unicast to the server, address in ciaddr, no option 50. */
static reply_t renew(int client, uint32_t ip) {
    uint8_t mac[6];
    mac_of(mac, client);
    msg_t m;
    msg_new(&m, mac, MSG_REQUEST, ++xid_seq);
    msg_ciaddr(&m, ip);
    msg_end(&m);
    wire_clear();
    wire_inject(&wire_ap, ip, SERVER_IP, m.b, m.len);
    replies = wire_count();
    reply_t r;
    memset(&r, 0, sizeof(r));
    if (replies > 0) {
        r = reply_parse(wire_get(0));
    }
    return r;
}

static void release(int client, uint32_t ip) {
    uint8_t mac[6];
    mac_of(mac, client);
    msg_t m;
    msg_new(&m, mac, MSG_RELEASE, ++xid_seq);
    msg_ciaddr(&m, ip);
    msg_opt32(&m, 54, SERVER_IP);
    msg_end(&m);
    wire_clear();
    wire_inject(&wire_ap, ip, SERVER_IP, m.b, m.len);
    replies = wire_count();
}

/* DISCOVER then REQUEST; returns the bound address or 0. */
static uint32_t bind(int client) {
    reply_t o = discover(client);
    if (!o.valid || o.type != MSG_OFFER) {
        return 0;
    }
    reply_t a = request(client, o.yiaddr, true);
    if (!a.valid || a.type != MSG_ACK || a.yiaddr != o.yiaddr) {
        return 0;
    }
    return a.yiaddr;
}

/* ---- cases --------------------------------------------------------------- */

static void case_bind(void) {
    reset("bind");
    int before = pcb_count();
    start();
    CHECK(dhcp_server_status(&server) == 0);
    CHECK(server.udp != NULL && pcb_listed(server.udp));
    CHECK(pcb_count() == before + 1);
    CHECK(server.udp->local_port == 67);
    CHECK(server.udp->netif_idx == netif_get_index(&wire_ap));
    CHECK(!server.send_router && !server.send_dns);
    for (int i = 0; i < DHCPS_MAX_IP; ++i) {
        CHECK(server.lease[i].state == DHCPS_LEASE_FREE);
    }
    reply_t r = discover(1);
    CHECK(replies == 1 && r.valid && r.type == MSG_OFFER);
    CHECK(wire_get(0)->from == &wire_ap);
    CHECK(wire_get(0)->dst == 0xffffffffu && wire_get(0)->src == SERVER_IP);
    dhcp_server_deinit(&server);
    CHECK(pcb_count() == before);
    pass();
}

static void case_bind_failure(void) {
    reset("bind failure");
    int before = pcb_count();
    int spare = free_pcbs();

    /* Port 67 taken: no PCB kept, status says so. */
    struct udp_pcb *blocker = udp_new();
    CHECK(blocker != NULL && udp_bind(blocker, IP4_ADDR_ANY, 67) == ERR_OK);
    start();
    CHECK(dhcp_server_status(&server) == -MP_EADDRINUSE);
    CHECK(server.udp == NULL);
    CHECK(free_pcbs() == spare - 1); /* only the blocker */
    CHECK(pcb_count() == before + 1);
    reply_t r = discover(1);
    CHECK(replies == 0 && !r.valid);
    dhcp_server_deinit(&server);
    CHECK(pcb_count() == before + 1);
    udp_remove(blocker);

    /* Retry after the port is free. */
    start();
    CHECK(dhcp_server_status(&server) == 0);
    dhcp_server_deinit(&server);
    CHECK(pcb_count() == before);

    /* No netif has the address. */
    addr(&server_ip, 0xc0a80501u);
    addr(&server_mask, 0xffffff00u);
    dhcp_server_init(&server, &server_ip, &server_mask);
    CHECK(dhcp_server_status(&server) == -MP_ENODEV && server.udp == NULL);
    CHECK(pcb_count() == before);

    /* A pool that holds the server address, crosses the subnet or reaches
     * the broadcast address. */
    static const uint32_t bad[][2] = {
        {0xc0a80414u, 0xffffff00u}, /* server .20 inside .16-.23 */
        {0xc0a80401u, 0xfffffff0u}, /* /28: pool .16-.23 leaves the subnet */
        {0xc0a80401u, 0xffffffe0u}, /* /27: .23 is inside, .31 broadcast ok */
        {0xc0a80401u, 0x00000000u}, /* no mask */
    };
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); ++i) {
        addr(&server_ip, bad[i][0]);
        addr(&server_mask, bad[i][1]);
        ip4_addr_t old = *netif_ip4_addr(&wire_ap);
        ip4_addr_t a, m, g;
        ip4_addr_set_u32(&a, lwip_htonl(bad[i][0]));
        ip4_addr_set_u32(&m, lwip_htonl(bad[i][1]));
        ip4_addr_set_zero(&g);
        netif_set_addr(&wire_ap, &a, &m, &g);
        dhcp_server_init(&server, &server_ip, &server_mask);
        int status = dhcp_server_status(&server);
        bool want_ok = i == 2;
        dhcp_server_deinit(&server);
        ip4_addr_set_u32(&m, lwip_htonl(0xffffff00u));
        netif_set_addr(&wire_ap, &old, &m, &g);
        CHECK(want_ok ? status == 0 : status == -MP_EINVAL);
        CHECK(pcb_count() == before);
    }

    /* No PCB left. */
    struct udp_pcb *held[MEMP_NUM_UDP_PCB];
    int n = 0;
    while (n < MEMP_NUM_UDP_PCB && (held[n] = udp_new()) != NULL) {
        n++;
    }
    start();
    CHECK(dhcp_server_status(&server) == -MP_ENOMEM && server.udp == NULL);
    for (int i = 0; i < n; ++i) {
        udp_remove(held[i]);
    }
    CHECK(pcb_count() == before);
    pass();
}

static void case_ap_only(void) {
    reset("ap only");
    start();
    CHECK(dhcp_server_status(&server) == 0);
    uint8_t mac[6];
    mac_of(mac, 1);
    msg_t m;
    msg_new(&m, mac, MSG_DISCOVER, 7);
    msg_end(&m);
    reply_t r = exchange_on(&wire_sta, &m, 0xffffffffu);
    CHECK(replies == 0 && !r.valid);
    /* Unicast to the server address through the station netif: lwIP would
     * forward or drop; the server must not answer either way. */
    wire_clear();
    wire_inject(&wire_sta, 0x0a000009u, SERVER_IP, m.b, m.len);
    CHECK(wire_count() == 0);
    for (int i = 0; i < DHCPS_MAX_IP; ++i) {
        CHECK(server.lease[i].state == DHCPS_LEASE_FREE);
    }
    r = exchange(&m);
    CHECK(replies == 1 && r.type == MSG_OFFER);
    dhcp_server_deinit(&server);
    pass();
}

static void case_option_selection(void) {
    reset("option selection");
    start();
    uint8_t mac[6];
    mac_of(mac, 3);
    msg_t m;
    msg_new(&m, mac, MSG_DISCOVER, 0xdeadbeefu);
    static const uint8_t prl[] = {1, 3, 6, 15, 51, 54};
    msg_opt(&m, 55, sizeof(prl), prl);
    memset(m.b + 44, 'x', 64 + 128); /* sname and file from the client */
    m.b[10] = 0x80; /* broadcast flag */
    m.b[8] = 5; /* secs */
    msg_end(&m);
    reply_t r = exchange(&m);
    CHECK(replies == 1 && r.valid && r.type == MSG_OFFER && r.op == 2);
    CHECK(r.xid == 0xdeadbeefu && memcmp(r.chaddr, mac, 6) == 0);
    CHECK(wire_get(0)->data[10] == 0x80 && wire_get(0)->data[8] == 0);
    CHECK(r.sname_file_zero && r.ciaddr == 0 && r.siaddr == 0);
    CHECK(r.yiaddr == POOL_IP(0));
    CHECK(r.has_server && r.server == SERVER_IP);
    CHECK(r.has_mask && r.mask == 0xffffff00u);
    CHECK(r.has_lease && r.lease == 86400u);
    CHECK(!r.has_router && !r.has_dns && r.option_count == 4);

    server.send_dns = true;
    r = request(3, POOL_IP(0), true);
    CHECK(r.type == MSG_ACK && r.has_dns && r.dns == SERVER_IP && !r.has_router);
    CHECK(r.option_count == 5);
    server.send_dns = false;
    server.send_router = true;
    r = renew(3, POOL_IP(0));
    CHECK(r.type == MSG_ACK && r.has_router && r.router == SERVER_IP && !r.has_dns);
    server.send_dns = true;
    r = discover(3);
    CHECK(r.type == MSG_OFFER && r.has_router && r.has_dns && r.option_count == 6);
    server.send_router = server.send_dns = false;

    /* NAK: type and server identifier only, no address. */
    r = request(4, 0xc0a80564u, false);
    CHECK(replies == 1 && r.type == MSG_NAK && r.yiaddr == 0);
    CHECK(r.has_server && !r.has_mask && !r.has_lease && r.option_count == 2);
    dhcp_server_deinit(&server);
    pass();
}

static void case_lease_reuse(void) {
    reset("lease reuse");
    now_ms = 0xffffffffu - 3000u; /* the offer hold crosses the wrap */
    start();
    uint32_t a = bind(1), b = bind(2);
    CHECK(a == POOL_IP(0) && b == POOL_IP(1));

    /* Known client: same address on DISCOVER and on INIT-REBOOT. */
    reply_t r = discover(1);
    CHECK(r.type == MSG_OFFER && r.yiaddr == a);
    CHECK(server.lease[0].state == DHCPS_LEASE_BOUND);
    r = request(1, a, false);
    CHECK(r.type == MSG_ACK && r.yiaddr == a);

    /* RENEWING through ciaddr, which the stock server ignored. */
    now_ms += 12u * 3600u * 1000u;
    r = renew(2, b);
    CHECK(replies == 1 && r.type == MSG_ACK && r.yiaddr == b);

    /* Another client asking for a live address gets a NAK. */
    r = request(3, a, false);
    CHECK(r.type == MSG_NAK);
    r = request(3, a, true);
    CHECK(r.type == MSG_NAK);
    /* Out of the pool, in the subnet: NAK. Another subnet: NAK. */
    r = request(3, 0xc0a80402u, false);
    CHECK(r.type == MSG_NAK);
    r = request(3, 0x0a000007u, false);
    CHECK(r.type == MSG_NAK);

    /* a ran out 12 h ago, b was renewed. The client of a gets it back. */
    now_ms += 13u * 3600u * 1000u;
    r = discover(1);
    CHECK(r.type == MSG_OFFER && r.yiaddr == a);
    CHECK(bind(1) == a);

    /* A new client gets a never used address before an expired one. */
    now_ms += 25u * 3600u * 1000u; /* both expired */
    r = discover(3);
    CHECK(r.type == MSG_OFFER && r.yiaddr == POOL_IP(2));
    /* It may take an expired one by asking; the old owner then gets a NAK
     * and a new address. */
    r = request(3, b, false);
    CHECK(r.type == MSG_ACK && r.yiaddr == b);
    CHECK(server.lease[2].state == DHCPS_LEASE_FREE); /* its offer dropped */
    r = request(2, b, false);
    CHECK(r.type == MSG_NAK);
    r = discover(2);
    CHECK(r.type == MSG_OFFER && r.yiaddr == POOL_IP(2));

    /* RELEASE frees and forgets. */
    release(1, a);
    CHECK(replies == 0);
    CHECK(server.lease[0].state == DHCPS_LEASE_FREE);
    static const uint8_t zero[6];
    CHECK(memcmp(server.lease[0].mac, zero, 6) == 0);
    /* RELEASE from someone else changes nothing. */
    release(4, b);
    CHECK(server.lease[1].state == DHCPS_LEASE_BOUND);

    /* An offer is held for 10 s, then free for others. */
    r = discover(5);
    uint32_t held = r.yiaddr;
    CHECK(r.type == MSG_OFFER);
    r = discover(6);
    CHECK(r.type == MSG_OFFER && r.yiaddr != held);
    r = request(6, held, true);
    CHECK(r.type == MSG_NAK);
    now_ms += DHCPS_OFFER_MS + 1;
    r = request(6, held, true);
    CHECK(r.type == MSG_ACK && r.yiaddr == held);

    /* A second DISCOVER renews the hold. */
    r = discover(8);
    uint32_t again = r.yiaddr;
    CHECK(r.type == MSG_OFFER);
    now_ms += 8000;
    r = discover(8);
    CHECK(r.type == MSG_OFFER && r.yiaddr == again);
    now_ms += 8000;
    r = request(9, again, false);
    CHECK(r.type == MSG_NAK);
    r = request(8, again, true);
    CHECK(r.type == MSG_ACK && r.yiaddr == again);

    /* A REQUEST naming another server drops this server's offer. */
    r = discover(7);
    CHECK(r.type == MSG_OFFER);
    int slot = (int)(r.yiaddr - POOL_IP(0));
    uint8_t mac[6];
    mac_of(mac, 7);
    msg_t m;
    msg_new(&m, mac, MSG_REQUEST, 99);
    msg_opt32(&m, 50, 0xc0a80564u);
    msg_opt32(&m, 54, 0xc0a80501u);
    msg_end(&m);
    r = exchange(&m);
    CHECK(replies == 0);
    CHECK(server.lease[slot].state == DHCPS_LEASE_FREE);
    dhcp_server_deinit(&server);
    pass();
}

static void case_saturation(void) {
    reset("saturation");
    start();
    for (int c = 0; c < DHCPS_MAX_IP; ++c) {
        CHECK(bind(10 + c) == POOL_IP(c));
    }
    reply_t r = discover(30);
    CHECK(replies == 0 && !r.valid);
    for (int c = 0; c < DHCPS_MAX_IP; ++c) {
        r = request(30, POOL_IP(c), false);
        CHECK(replies == 1 && r.type == MSG_NAK);
    }
    /* Existing clients keep working. */
    r = renew(13, POOL_IP(3));
    CHECK(r.type == MSG_ACK && r.yiaddr == POOL_IP(3));
    r = discover(17);
    CHECK(r.type == MSG_OFFER && r.yiaddr == POOL_IP(7));
    /* Outstanding offers count too. */
    release(14, POOL_IP(4));
    r = discover(31);
    CHECK(r.type == MSG_OFFER && r.yiaddr == POOL_IP(4));
    r = discover(30);
    CHECK(replies == 0);
    now_ms += DHCPS_OFFER_MS + 1;
    r = discover(30);
    CHECK(r.type == MSG_OFFER && r.yiaddr == POOL_IP(4));
    /* After every lease ran out, a new client gets one. */
    now_ms += DHCPS_LEASE_MS + 1;
    r = discover(32);
    CHECK(r.type == MSG_OFFER);
    dhcp_server_deinit(&server);
    pass();
}

/* The clients that the owner says are connected. */
static void reuse(int n, const int *clients) {
    uint8_t macs[8 * 6];
    for (int i = 0; i < n; ++i) {
        mac_of(macs + 6 * i, clients[i]);
    }
    dhcp_server_reuse(&server, macs, (size_t)n);
}

static void case_lease_of_a_gone_client(void) {
    reset("lease of a gone client");
    start();
    for (int c = 0; c < DHCPS_MAX_IP; ++c) {
        CHECK(!dhcp_server_waiting(&server));
        CHECK(bind(10 + c) == POOL_IP(c));
        now_ms += 1000;
    }
    /* 10 renews, so 11 has the oldest lease. */
    CHECK(renew(10, POOL_IP(0)).type == MSG_ACK);
    discover(30);
    CHECK(replies == 0 && dhcp_server_waiting(&server));
    /* No list, or one without the client that waits: nothing changes hands. */
    reuse(0, NULL);
    CHECK(!dhcp_server_waiting(&server));
    discover(30);
    CHECK(replies == 0 && dhcp_server_waiting(&server));
    reuse(2, (const int[]){12, 13});
    discover(30);
    CHECK(replies == 0);
    /* 11 is connected, so 12 has the oldest lease of those that are gone. */
    reuse(3, (const int[]){11, 30, 13});
    reply_t r = discover(30);
    CHECK(r.type == MSG_OFFER && r.yiaddr == POOL_IP(2));
    r = request(30, POOL_IP(2), true);
    CHECK(r.type == MSG_ACK && !dhcp_server_waiting(&server));
    /* The old owner comes back: a NAK, and another address once it is its turn. */
    r = request(12, POOL_IP(2), false);
    CHECK(r.type == MSG_NAK);
    discover(12);
    CHECK(replies == 0);
    reuse(4, (const int[]){11, 30, 13, 12});
    r = discover(12);
    CHECK(r.type == MSG_OFFER && r.yiaddr == POOL_IP(4));
    /* What was taken is held for as long as an offer. */
    discover(31);
    CHECK(replies == 0);
    now_ms += DHCPS_OFFER_MS + 1;
    /* One became free in the meantime, so no lease is taken. */
    reuse(1, (const int[]){31});
    r = discover(31);
    CHECK(r.type == MSG_OFFER && r.yiaddr == POOL_IP(4));
    CHECK(renew(15, POOL_IP(5)).type == MSG_ACK);
    /* Every lease belongs to a client that is connected. */
    dhcp_server_deinit(&server);
    CHECK(!dhcp_server_waiting(&server));
    start();
    for (int c = 0; c < DHCPS_MAX_IP; ++c) {
        CHECK(bind(10 + c) == POOL_IP(c));
    }
    discover(30);
    uint8_t macs[(DHCPS_MAX_IP + 1) * 6];
    for (int c = 0; c < DHCPS_MAX_IP; ++c) {
        mac_of(macs + 6 * c, 10 + c);
    }
    mac_of(macs + 6 * DHCPS_MAX_IP, 30);
    dhcp_server_reuse(&server, macs, DHCPS_MAX_IP + 1);
    discover(30);
    CHECK(replies == 0);
    for (int c = 0; c < DHCPS_MAX_IP; ++c) {
        CHECK(renew(10 + c, POOL_IP(c)).type == MSG_ACK);
    }
    /* The end wipes the client that waits, and a server that is down takes nothing. */
    dhcp_server_deinit(&server);
    uint8_t mac[6];
    mac_of(mac, 30);
    CHECK(memmem(&server, sizeof(server), mac, 6) == NULL);
    reuse(1, (const int[]){30});
    pass();
}

static void case_redaction(void) {
    reset("identifier redaction");
    start();
    uint8_t mac[6];
    mac_of(mac, 9);
    static const char host[] = "synthetic-host";
    static const uint8_t client_id[] = {1, 0x02, 0x00, 0x5e, 0x77, 0x00, 0x09};
    msg_t m;
    msg_new(&m, mac, MSG_DISCOVER, 1);
    msg_opt(&m, 12, sizeof(host) - 1, host);
    msg_opt(&m, 61, sizeof(client_id), client_id);
    msg_end(&m);
    reply_t r = exchange(&m);
    CHECK(r.type == MSG_OFFER);
    const wire_packet_t *p = wire_get(0);
    CHECK(memmem(p->data, p->len, host, sizeof(host) - 1) == NULL);
    /* The client address appears once: chaddr. */
    CHECK(memmem(p->data + 34, p->len - 34, mac, 6) == NULL);
    msg_new(&m, mac, MSG_REQUEST, 2);
    msg_opt32(&m, 50, r.yiaddr);
    msg_opt(&m, 12, sizeof(host) - 1, host);
    msg_end(&m);
    r = exchange(&m);
    CHECK(r.type == MSG_ACK);
    p = wire_get(0);
    CHECK(memmem(p->data, p->len, host, sizeof(host) - 1) == NULL);
    renew(9, r.yiaddr);
    release(9, r.yiaddr);
    bind(10);
    request(11, POOL_IP(0), false);
    CHECK(prints == 0);
    /* Nothing but the MAC is stored: no host name in the server. */
    CHECK(memmem(&server, sizeof(server), host, sizeof(host) - 1) == NULL);
    dhcp_server_deinit(&server);
    CHECK(prints == 0);
    pass();
}

static void case_deinit(void) {
    reset("deinit");
    int before = pcb_count();
    start();
    server.send_dns = server.send_router = true;
    CHECK(bind(1) && bind(2));
    struct udp_pcb *pcb = server.udp;
    dhcp_server_deinit(&server);
    CHECK(!pcb_listed(pcb) && pcb_count() == before);
    CHECK(server.udp == NULL && dhcp_server_status(&server) == -MP_ENODEV);
    CHECK(!server.send_dns && !server.send_router);
    static const uint8_t zero[sizeof(server.lease)];
    CHECK(memcmp(server.lease, zero, sizeof(zero)) == 0);
    /* A request after deinit reaches nothing. */
    reply_t r = discover(1);
    CHECK(replies == 0 && !r.valid);
    /* Twice is harmless. */
    dhcp_server_deinit(&server);
    CHECK(pcb_count() == before);
    /* A new start begins empty and binds again. */
    start();
    CHECK(dhcp_server_status(&server) == 0);
    r = discover(2);
    CHECK(r.type == MSG_OFFER && r.yiaddr == POOL_IP(0));
    CHECK(!r.has_dns && !r.has_router);
    dhcp_server_deinit(&server);
    /* A zeroed server (cyw43_t before any start) is not serving. */
    memset(&server, 0, sizeof(server));
    CHECK(dhcp_server_status(&server) == -MP_ENODEV);
    dhcp_server_deinit(&server);
    CHECK(pcb_count() == before);
    pass();
}

/* A valid DISCOVER from client 40, then one change. */
static void base_msg(msg_t *m) {
    uint8_t mac[6];
    mac_of(mac, 40);
    msg_new(m, mac, MSG_DISCOVER, 5);
    msg_end(m);
}

static void case_malformed(void) {
    reset("malformed input");
    start();
    msg_t m;
    reply_t r;

    /* Each of these is dropped without a reply or a lease. */
    for (int k = 0; k < 16; ++k) {
        base_msg(&m);
        switch (k) {
            case 0: m.len = 242; break; /* no room for the type option */
            case 1: m.len = 100; break;
            case 2: m.b[0] = 2; break; /* BOOTREPLY */
            case 3: m.b[1] = 6; break; /* not Ethernet */
            case 4: m.b[2] = 16; break; /* hlen */
            case 5: memset(m.b + 28, 0, 6); break; /* zero MAC */
            case 6: m.b[28] |= 1; break; /* group MAC */
            case 7: m.b[236] = 0; break; /* cookie */
            case 8: m.b[240] = 12; break; /* no type option */
            case 9: m.b[241] = 2; m.b[243] = 0; break; /* type of length 2 */
            case 10: m.b[242] = 0; break; /* type 0 */
            case 11: m.b[242] = MSG_INFORM; break;
            case 12: m.b[242] = MSG_DECLINE; break;
            case 13: m.b[242] = MSG_OFFER; break;
            case 14: /* an option whose length runs past the end */
                m.len = 240;
                msg_opt(&m, 12, 3, "abc");
                m.b[241] = 200;
                msg_opt(&m, 53, 1, (const uint8_t[]){MSG_DISCOVER});
                break;
            case 15: /* END before the type */
                m.len = 240;
                msg_end(&m);
                msg_opt(&m, 53, 1, (const uint8_t[]){MSG_DISCOVER});
                break;
        }
        r = exchange(&m);
        if (replies != 0) {
            printf("FAIL %s: variant %d answered\n", current, k);
            failures++;
            return;
        }
    }
    for (int i = 0; i < DHCPS_MAX_IP; ++i) {
        CHECK(server.lease[i].state == DHCPS_LEASE_FREE);
    }

    /* REQUEST forms without a usable address. */
    uint8_t mac[6];
    mac_of(mac, 41);
    msg_new(&m, mac, MSG_REQUEST, 6);
    msg_end(&m); /* no option 50, ciaddr 0 */
    r = exchange(&m);
    CHECK(replies == 0);
    msg_new(&m, mac, MSG_REQUEST, 6);
    msg_opt(&m, 50, 3, (const uint8_t[]){192, 168, 4});
    msg_end(&m);
    r = exchange(&m);
    CHECK(replies == 0);
    msg_new(&m, mac, MSG_REQUEST, 6);
    msg_opt(&m, 54, 3, (const uint8_t[]){192, 168, 4});
    msg_opt32(&m, 50, POOL_IP(0));
    msg_end(&m);
    r = exchange(&m);
    CHECK(replies == 0);

    /* Accepted forms the stock server got wrong: PAD before the type, the
     * type after other options, no END, and a message longer than the
     * buffer. */
    for (int k = 0; k < 4; ++k) {
        mac_of(mac, 50 + k);
        msg_new(&m, mac, MSG_DISCOVER, 8);
        m.len = 240;
        switch (k) {
            case 0:
                m.b[m.len++] = 0;
                m.b[m.len++] = 0;
                msg_opt(&m, 53, 1, (const uint8_t[]){MSG_DISCOVER});
                msg_end(&m);
                break;
            case 1:
                msg_opt(&m, 12, 4, "name");
                msg_opt(&m, 53, 1, (const uint8_t[]){MSG_DISCOVER});
                msg_end(&m);
                break;
            case 2:
                msg_opt(&m, 53, 1, (const uint8_t[]){MSG_DISCOVER});
                break;
            case 3:
                msg_opt(&m, 53, 1, (const uint8_t[]){MSG_DISCOVER});
                while (m.len < 590) {
                    m.b[m.len++] = 0;
                }
                break;
        }
        r = exchange(&m);
        if (replies != 1 || r.type != MSG_OFFER) {
            printf("FAIL %s: accepted form %d not answered\n", current, k);
            failures++;
            return;
        }
    }
    dhcp_server_deinit(&server);
    pass();
}

static uint32_t fuzz_state = 12345;

static uint32_t fuzz_rand(void) {
    fuzz_state ^= fuzz_state << 13;
    fuzz_state ^= fuzz_state >> 17;
    fuzz_state ^= fuzz_state << 5;
    return fuzz_state;
}

static void case_fuzz(void) {
    reset("malformed input fuzz");
    start();
    int answered = 0;
    for (int it = 0; it < 20000; ++it) {
        msg_t m;
        uint8_t mac[6];
        mac_of(mac, (int)(fuzz_rand() % 20));
        uint8_t type = (uint8_t)(1 + fuzz_rand() % 8);
        msg_new(&m, mac, type, fuzz_rand());
        if (fuzz_rand() % 2) {
            msg_opt32(&m, 50, POOL_IP(fuzz_rand() % 10));
        }
        if (fuzz_rand() % 3 == 0) {
            msg_opt32(&m, 54, fuzz_rand() % 2 ? SERVER_IP : fuzz_rand());
        }
        if (fuzz_rand() % 4) {
            msg_end(&m);
        }
        int flips = (int)(fuzz_rand() % 6);
        for (int f = 0; f < flips; ++f) {
            m.b[fuzz_rand() % (m.len + 8)] = (uint8_t)fuzz_rand();
        }
        if (fuzz_rand() % 4 == 0) {
            m.len = fuzz_rand() % (m.len + 1);
        } else if (fuzz_rand() % 8 == 0) {
            m.len += fuzz_rand() % 300;
        }
        if (fuzz_rand() % 50 == 0) {
            now_ms += fuzz_rand() % (2u * DHCPS_LEASE_MS);
        }
        reply_t r = exchange(&m);
        if (replies > 1) {
            CHECK(replies <= 1);
        }
        if (replies == 1) {
            answered++;
            CHECK(r.valid && r.op == 2);
            CHECK(r.type == MSG_OFFER || r.type == MSG_ACK || r.type == MSG_NAK);
            if (r.type == MSG_NAK) {
                CHECK(r.yiaddr == 0);
            } else {
                CHECK(r.yiaddr >= POOL_IP(0) && r.yiaddr < POOL_IP(DHCPS_MAX_IP));
            }
        }
        /* No two live leases for one client. */
        for (int i = 0; i < DHCPS_MAX_IP; ++i) {
            for (int j = i + 1; j < DHCPS_MAX_IP; ++j) {
                const dhcp_server_lease_t *a = &server.lease[i], *b = &server.lease[j];
                CHECK(!(a->state == DHCPS_LEASE_BOUND && b->state == DHCPS_LEASE_BOUND
                        && memcmp(a->mac, b->mac, 6) == 0));
            }
        }
    }
    CHECK(answered > 1000);
    CHECK(prints == 0);
    dhcp_server_deinit(&server);
    printf("     fuzz: 20000 messages, %d answered\n", answered);
    pass();
}

#define DAY_MS (24ull * 3600ull * 1000ull)

static void case_long_idle(void) {
    reset("long idle");
    start();
    /* A full pool of leases, then 30 days without a request. A 32-bit tick
     * compared by wrapping difference reads them as live after 24.8 days. */
    for (int c = 0; c < DHCPS_MAX_IP; ++c) {
        CHECK(bind(100 + c) == POOL_IP(c));
    }
    CHECK(discover(120).valid == false && replies == 0);
    now_ms += 30 * DAY_MS;
    reply_t r = discover(120);
    CHECK(replies == 1 && r.type == MSG_OFFER);
    CHECK(request(120, r.yiaddr, true).type == MSG_ACK);
    /* Fill it again, then 50 days: past 2^32 ms since boot. */
    for (int c = 1; c < DHCPS_MAX_IP; ++c) {
        CHECK(bind(130 + c) != 0);
    }
    CHECK(discover(140).valid == false && replies == 0);
    now_ms += 50 * DAY_MS;
    CHECK(now_ms > 0xffffffffull);
    r = discover(140);
    CHECK(replies == 1 && r.type == MSG_OFFER);
    /* A pool of outstanding offers, then 30 days. */
    dhcp_server_deinit(&server);
    start();
    for (int c = 0; c < DHCPS_MAX_IP; ++c) {
        CHECK(discover(150 + c).type == MSG_OFFER);
    }
    CHECK(discover(160).valid == false && replies == 0);
    now_ms += 30 * DAY_MS;
    r = discover(160);
    CHECK(replies == 1 && r.type == MSG_OFFER);
    /* Short intervals still end on time across the 32-bit boundary. */
    now_ms = 0xffffffffull - 2000;
    r = discover(161);
    uint32_t held = r.yiaddr;
    now_ms += DHCPS_OFFER_MS - 1;
    CHECK(request(162, held, true).type == MSG_NAK);
    now_ms += 2;
    CHECK(request(162, held, true).type == MSG_ACK);
    dhcp_server_deinit(&server);
    pass();
}

static void case_dual_stack(void) {
    reset("dual stack");
    /* Type bytes the driver never sets: each must still give an IPv4 server
     * that binds, answers and names itself. */
    static const uint8_t types[] = {0x00, 0x06, 0x2e, 0xa5, 0xff};
    for (size_t i = 0; i < sizeof(types); ++i) {
        poison = types[i];
        start();
        CHECK(dhcp_server_status(&server) == 0);
#if LWIP_IPV6
        CHECK(IP_IS_V4_VAL(server.ip) && IP_IS_V4_VAL(server.nm));
        CHECK(IP_IS_V4_VAL(server.udp->local_ip));
#endif
        reply_t r = discover(170 + (int)i);
        CHECK(replies == 1 && r.type == MSG_OFFER && r.yiaddr == POOL_IP(0));
        CHECK(r.server == SERVER_IP && r.mask == 0xffffff00u);
        CHECK(wire_get(0)->src == SERVER_IP && wire_get(0)->dst == 0xffffffffu);
        r = request(170 + (int)i, POOL_IP(0), true);
        CHECK(r.type == MSG_ACK && r.yiaddr == POOL_IP(0));
        dhcp_server_deinit(&server);
    }
    poison = 0xa5;
    printf("     ip stack: %s\n", LWIP_IPV6 ? "dual (LWIP_IPV6 1)" : "IPv4 only");
    pass();
}

static void case_lwip_client(void) {
    reset("lwip client");
    start();
    for (int c = 0; c < WIRE_CLIENTS; ++c) {
        CHECK(dhcp_start(&wire_client[c]) == ERR_OK);
    }
    for (int t = 0; t < 600; ++t) {
        wire_advance(100);
        bool all = true;
        for (int c = 0; c < WIRE_CLIENTS; ++c) {
            all = all && dhcp_supplied_address(&wire_client[c]);
        }
        if (all) {
            break;
        }
    }
    uint32_t got[WIRE_CLIENTS];
    for (int c = 0; c < WIRE_CLIENTS; ++c) {
        struct netif *n = &wire_client[c];
        CHECK(dhcp_supplied_address(n));
        got[c] = lwip_ntohl(ip4_addr_get_u32(netif_ip4_addr(n)));
        CHECK(got[c] >= POOL_IP(0) && got[c] < POOL_IP(DHCPS_MAX_IP));
        CHECK(lwip_ntohl(ip4_addr_get_u32(netif_ip4_netmask(n))) == 0xffffff00u);
        CHECK(ip4_addr_isany_val(*netif_ip4_gw(n))); /* no router advertised */
        for (int d = 0; d < c; ++d) {
            CHECK(got[d] != got[c]);
        }
    }
    /* Past T1 (12 h) the clients renew by unicast and keep their address. */
    for (int t = 0; t < 13 * 36; ++t) {
        wire_advance(100000);
    }
    for (int c = 0; c < WIRE_CLIENTS; ++c) {
        struct netif *n = &wire_client[c];
        CHECK(dhcp_supplied_address(n));
        CHECK(lwip_ntohl(ip4_addr_get_u32(netif_ip4_addr(n))) == got[c]);
        int slot = (int)(got[c] - POOL_IP(0));
        CHECK(server.lease[slot].state == DHCPS_LEASE_BOUND);
        CHECK(server.lease[slot].expiry > now_ms + DHCPS_LEASE_MS / 2);
    }
    /* A client that releases frees its lease. */
    int slot0 = (int)(got[0] - POOL_IP(0));
    dhcp_release_and_stop(&wire_client[0]);
    wire_pump();
    CHECK(server.lease[slot0].state == DHCPS_LEASE_FREE);
    for (int c = 1; c < WIRE_CLIENTS; ++c) {
        dhcp_release_and_stop(&wire_client[c]);
    }
    wire_pump();
    CHECK(prints == 0);
    dhcp_server_deinit(&server);
    pass();
}

int main(void) {
    /* Line buffered, so a sanitizer abort leaves the case name in the log. */
    setvbuf(stdout, NULL, _IOLBF, 0);
    wire_init();
    case_bind();
    case_bind_failure();
    case_ap_only();
    case_option_selection();
    case_lease_reuse();
    case_saturation();
    case_lease_of_a_gone_client();
    case_redaction();
    case_deinit();
    case_malformed();
    case_fuzz();
    case_lwip_client();
    case_long_idle();
    case_dual_stack();
    if (failures == 0) {
        printf("dhcp host tests: ok\n");
        return 0;
    }
    return 1;
}

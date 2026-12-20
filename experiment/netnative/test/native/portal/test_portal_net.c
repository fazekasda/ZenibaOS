/* N78: real lwIP portal DNS + DHCP advertisement check.
 *
 * Links firmware/net/portal_dns.c and udp.c with the N50 patched DHCP server
 * over the pinned lwIP core and the N50 wire fixture. The DHCP lease and
 * renewals carry the DNS option only while zn_portal_dns_advertise() returns
 * the AP address; the DNS responder answers A queries on the AP netif only,
 * not on the station netif, and refuses enable without an active AP or with
 * an old interface epoch. Synthetic data only.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "wire.h"

#include "lwip/ip4_addr.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/udp.h"
#include "py/mperrno.h"
#include "shared/netutils/dhcpserver.h"

#include "portal_dns.h"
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

static zn_udp_t utable;
static zn_portal_dns_t portal;
static dhcp_server_t server;
static ip_addr_t sip, smask;
static uint32_t iface_seq;

static void cue(void *ctx, uint16_t index, uint32_t generation, uint32_t flags) {
    (void)ctx;
    (void)index;
    (void)generation;
    (void)flags;
}
static void lock(void *ctx) { (void)ctx; }
static void unlock(void *ctx) { (void)ctx; }
static const zn_portal_dns_port_t hooks = { lock, unlock, NULL };

static zn_identity_t ident(uint16_t index, uint32_t epoch) {
    zn_identity_t id = { .vm_epoch = 1, .generation = 3, .interface_epoch = epoch,
                         .sequence = ++iface_seq, .index = index, .slot = 2, .reserved = 0 };
    return id;
}

static uint32_t ap_address(void) {
    return netif_ip4_addr(&wire_ap)->addr;
}

static void start_boxes(void) {
    ip4_addr_t a, m;
    ip4_addr_set_u32(&a, lwip_htonl(SERVER_IP));
    ip4_addr_set_u32(&m, lwip_htonl(0xffffff00u));
    ip_addr_copy_from_ip4(sip, a);
    ip_addr_copy_from_ip4(smask, m);
    memset(&server, 0xa5, sizeof(server));
    dhcp_server_init(&server, &sip, &smask);
}

/* ---- DHCP helpers ------------------------------------------------------- */

static void mac_of(uint8_t mac[6], int n) {
    static const uint8_t base[6] = {0x02, 0x00, 0x5e, 0x77, 0x00, 0x00};
    memcpy(mac, base, 6);
    mac[4] = (uint8_t)(n >> 8);
    mac[5] = (uint8_t)n;
}

static uint32_t xid_seq = 0x2000;

static reply_t exchange(msg_t *m, uint32_t src, uint32_t dst) {
    wire_clear();
    wire_inject(&wire_ap, src, dst, m->b, m->len);
    reply_t r;
    memset(&r, 0, sizeof(r));
    if (wire_count() > 0) {
        r = reply_parse(wire_get(0));
    }
    return r;
}

static reply_t discover(int client) {
    uint8_t mac[6];
    mac_of(mac, client);
    msg_t m;
    msg_new(&m, mac, MSG_DISCOVER, ++xid_seq);
    msg_end(&m);
    return exchange(&m, 0, 0xffffffffu);
}

static reply_t request(int client, uint32_t ip) {
    uint8_t mac[6];
    mac_of(mac, client);
    msg_t m;
    msg_new(&m, mac, MSG_REQUEST, ++xid_seq);
    msg_opt32(&m, 50, ip);
    msg_opt32(&m, 54, SERVER_IP);
    msg_end(&m);
    return exchange(&m, 0, 0xffffffffu);
}

static reply_t renew(int client, uint32_t ip) {
    uint8_t mac[6];
    mac_of(mac, client);
    msg_t m;
    msg_new(&m, mac, MSG_REQUEST, ++xid_seq);
    msg_ciaddr(&m, ip);
    msg_end(&m);
    wire_clear();
    wire_inject(&wire_ap, ip, SERVER_IP, m.b, m.len);
    reply_t r;
    memset(&r, 0, sizeof(r));
    if (wire_count() > 0) {
        r = reply_parse(wire_get(0));
    }
    return r;
}

/* ---- DNS helpers -------------------------------------------------------- */

static void deliver_udp(struct netif *n, uint16_t sport, const uint8_t *payload, uint16_t plen) {
    static const uint8_t src[4] = {192, 168, 4, 2};
    static const uint8_t sta_src[4] = {10, 0, 0, 6};
    static const uint8_t dst[4] = {192, 168, 4, 1};
    uint8_t pkt[1600];
    uint16_t ulen = (uint16_t)(8 + plen), tlen = (uint16_t)(20 + ulen);
    memset(pkt, 0, 28);
    pkt[0] = 0x45;
    pkt[2] = (uint8_t)(tlen >> 8);
    pkt[3] = (uint8_t)tlen;
    pkt[8] = 64;
    pkt[9] = 17;
    memcpy(pkt + 12, n == &wire_ap ? src : sta_src, 4);
    memcpy(pkt + 16, dst, 4);
    pkt[20] = (uint8_t)(sport >> 8);
    pkt[21] = (uint8_t)sport;
    pkt[22] = 0;
    pkt[23] = 53;
    pkt[24] = (uint8_t)(ulen >> 8);
    pkt[25] = (uint8_t)ulen;
    memcpy(pkt + 28, payload, plen);
    struct pbuf *p = pbuf_alloc(PBUF_RAW, tlen, PBUF_RAM);
    if (p == NULL) {
        return;
    }
    memcpy(p->payload, pkt, tlen);
    n->input(p, n);
}

static size_t query_a(uint8_t *q, uint16_t id) {
    memset(q, 0, 64);
    q[0] = (uint8_t)(id >> 8);
    q[1] = (uint8_t)id;
    q[2] = 0x01; /* RD */
    q[4] = 0;
    q[5] = 1; /* QDCOUNT */
    size_t pos = 12;
    static const char name[] = "probe.test";
    const char *p = name;
    while (*p != '\0') {
        const char *dot = strchr(p, '.');
        size_t n = dot != NULL ? (size_t)(dot - p) : strlen(p);
        q[pos++] = (uint8_t)n;
        memcpy(q + pos, p, n);
        pos += n;
        if (dot == NULL) {
            break;
        }
        p = dot + 1;
    }
    q[pos++] = 0;
    q[pos++] = 0;
    q[pos++] = 1; /* A */
    q[pos++] = 0;
    q[pos++] = 1; /* IN */
    return pos;
}

static int answer_ok(const wire_packet_t *w, size_t qlen) {
    if (w->sport != 53 || w->dport != 5353 || w->len != qlen + 16u) {
        return 0;
    }
    const uint8_t *b = w->data;
    if (b[2] != 0x85 || b[3] != 0x00 || b[5] != 1 || b[7] != 1 || b[9] != 0 || b[11] != 0) {
        return 0;
    }
    const uint8_t *a = b + qlen;
    static const uint8_t ap[4] = {192, 168, 4, 1};
    return a[0] == 0xc0 && a[1] == 0x0c && a[2] == 0 && a[3] == 1 && a[4] == 0 && a[5] == 1 &&
           a[6] == 0 && a[7] == 0 && a[8] == 0 && a[9] == ZN_PORTAL_DNS_TTL &&
           a[10] == 0 && a[11] == 4 && memcmp(a + 12, ap, 4) == 0;
}

static void case_dhcp_and_dns(void) {
    current = "portal DNS and DHCP advertisement over real lwIP";
    wire_init();
    now_ms = 1000;
    zn_udp_init(&utable, cue, NULL);
    zn_portal_dns_init(&portal, &utable, &hooks);
    start_boxes();
    CHECK(dhcp_server_status(&server) == 0);

    /* Bind client 1 while ordinary DHCP advertises no DNS option. */
    uint32_t addr = 0;
    CHECK(zn_portal_dns_advertise(&portal, &addr) == false);
    server.send_dns = zn_portal_dns_advertise(&portal, NULL);
    reply_t o = discover(1);
    CHECK(o.valid && o.type == MSG_OFFER && !o.has_dns);
    reply_t a = request(1, o.yiaddr);
    CHECK(a.valid && a.type == MSG_ACK && !a.has_dns);
    reply_t r = renew(1, a.yiaddr);
    CHECK(r.valid && r.type == MSG_ACK && !r.has_dns);

    /* Enable: the DHCP hook advertises the AP address; a renewal picks it up. */
    uint32_t epoch = 7;
    uint32_t ap = ap_address();
    zn_identity_t id = ident(3, epoch);
    CHECK(zn_portal_dns_enable(&portal, &id, epoch, ap, true) == ZN_STATUS_OK);
    addr = 0;
    CHECK(zn_portal_dns_advertise(&portal, &addr) == true && addr == ap);
    server.send_dns = zn_portal_dns_advertise(&portal, NULL);
    CHECK(server.send_dns);
    o = discover(2);
    CHECK(o.valid && o.type == MSG_OFFER && o.has_dns && o.dns == SERVER_IP);
    r = renew(1, a.yiaddr);
    CHECK(r.valid && r.type == MSG_ACK && r.has_dns && r.dns == SERVER_IP);

    /* DNS answers on the AP netif, not on the station netif. */
    uint8_t q[64];
    size_t qn = query_a(q, 0x1234);
    wire_clear();
    deliver_udp(&wire_ap, 5353, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(wire_count() == 1);
    const wire_packet_t *w = wire_get(0);
    CHECK(w->from == &wire_ap && w->sport == 53 && w->dport == 5353);
    CHECK(answer_ok(w, qn));
    CHECK(portal.stats.answered == 1 && portal.stats.datagrams == 1);

    wire_clear();
    deliver_udp(&wire_sta, 5353, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(wire_count() == 0);
    CHECK(portal.stats.datagrams == 1);

    /* Disable: renewal and new offers omit DNS and the DNS port is gone. */
    CHECK(zn_portal_dns_disable(&portal) == ZN_STATUS_OK);
    CHECK(zn_portal_dns_advertise(&portal, &addr) == false);
    server.send_dns = zn_portal_dns_advertise(&portal, NULL);
    CHECK(!server.send_dns);
    r = renew(1, a.yiaddr);
    CHECK(r.valid && r.type == MSG_ACK && !r.has_dns);
    o = discover(3);
    CHECK(o.valid && o.type == MSG_OFFER && !o.has_dns);
    wire_clear();
    deliver_udp(&wire_ap, 5353, q, (uint16_t)qn);
    zn_portal_dns_step(&portal);
    CHECK(wire_count() == 0);

    /* An inactive AP or an older interface epoch is refused without a PCB. */
    zn_identity_t stale = ident(3, epoch - 1);
    CHECK(zn_portal_dns_enable(&portal, &stale, epoch, ap, true) == ZN_STATUS_STALE);
    CHECK(zn_portal_dns_enable(&portal, &id, epoch, ap, false) == ZN_STATUS_WOULD_BLOCK);
    CHECK(!zn_portal_dns_enabled(&portal));

    dhcp_server_deinit(&server);
    printf("ok   %s\n", current);
}

int main(void) {
    case_dhcp_and_dns();
    if (failures != 0) {
        printf("FAILED %d case(s)\n", failures);
        return 1;
    }
    printf("portal net host tests: ok\n");
    return 0;
}

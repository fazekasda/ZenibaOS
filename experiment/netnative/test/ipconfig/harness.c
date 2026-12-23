/* N48: station IPv4 addressing (firmware/net/ipconfig.c) on the host.
 *
 * ipconfig.c, station.c and resolver.c are compiled unchanged against the
 * pinned cyw43.h and lwIP headers and linked with the pinned lwIP core,
 * DHCP client and DNS included, with the lwip-dns-flush patch of N23. The
 * fakes are the N22 station harness's (test/station/harness.c), copied:
 *
 *   lock     CYW43_THREAD_ENTER and EXIT count a depth. lwIP's
 *            LWIP_ASSERT_CORE_LOCKED and cyw43_tcpip_link_status count a
 *            violation when it is 0; every fake cyw43_wifi_* call counts one
 *            when it is not 0. The resolver's port lock is the same lock.
 *   driver   cyw43_wifi_set_up adds the station netif and starts DHCP as
 *            cyw43_cb_tcpip_init does. Link events run under the lock.
 *   network  an IP-layer netif whose output goes to a queue, a DHCP server
 *            that leases real addresses and counts RELEASE messages, and
 *            DNS answers built for the queries on the queue.
 *
 * A small model of station.rs advances the interface epoch when an UP
 * reading is followed by one that is not up, and hands each new epoch to
 * zn_resolver_epoch(), as the core 0 step (N15) does.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>". The run ends
 * with "ipconfig host tests: ok" when all passed. run.sh also builds mutants
 * of ipconfig.c and station.c and requires the named case to fail each one.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ipconfig.h"
#include "resolver.h"
#include "station.h"

#include "lwip/dhcp.h"
#include "lwip/dns.h"
#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/prot/dhcp.h"
#include "lwip/timeouts.h"
#include "lwip/udp.h"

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

/* ---- clock and random numbers ------------------------------------------- */

static uint32_t now_ms;
static uint32_t rand_state;

u32_t sys_now(void) {
    return now_ms;
}

unsigned int harness_rand(void) {
    rand_state = rand_state * 1103515245u + 12345u;
    return rand_state >> 8;
}

/* ---- fake port lock ------------------------------------------------------ */

static int lock_depth;
static int lock_max_depth;
static int violations;
static const char *last_violation = "";

void harness_lock_enter(void) {
    lock_depth++;
    if (lock_depth > lock_max_depth) {
        lock_max_depth = lock_depth;
    }
}

void harness_lock_exit(void) {
    if (lock_depth == 0) {
        violations++;
        last_violation = "exit without enter";
        return;
    }
    lock_depth--;
}

void harness_core_locked(void) {
    if (lock_depth == 0) {
        violations++;
        last_violation = "lwIP entered without the port lock";
    }
}

/* Every station.c call returns with the lock released and no violation. */
#define CLEAN() CHECK(lock_depth == 0 && violations == 0)

/* ---- fake CYW43 driver --------------------------------------------------- */

cyw43_t cyw43_state;

/* The driver is up while cyw43_poll is set: cyw43_ensure_up() sets it when it
 * powers the chip, and cyw43_deinit() clears it. */
static void fake_poll(void) {
}
void (*cyw43_poll)(void);

#define LOG_MAX 32
static struct {
    int link;            /* what cyw43_wifi_link_status reports */
    bool power_fail;     /* set_up cannot power the radio */
    bool powered;
    uint32_t pm;         /* the power management value the radio has */
    uint32_t pm_at_join; /* the value it had when a join started */
    int pm_ret, join_ret, leave_ret, rssi_ret, bssid_ret;
    int32_t rssi;
    uint8_t mac[6], bssid[6];
    size_t key_length;
    uint32_t auth;
    uint32_t channel;   /* as the last join passed it */
    bool has_bssid;
    uint8_t join_bssid[6];
    int calls;
    const char *log[LOG_MAX];
} drv;

static void driver_entry(const char *name) {
    if (lock_depth != 0) {
        violations++;
        last_violation = "driver called with the port lock held";
    }
    if (drv.calls < LOG_MAX) {
        drv.log[drv.calls] = name;
    }
    drv.calls++;
}

/* ---- the wire ------------------------------------------------------------ */

#define WIRE_MAX 16
#define FRAME_MAX 600
static struct {
    uint8_t data[FRAME_MAX];
    uint16_t len;
} wire[WIRE_MAX];
static int wire_n;

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    if (wire_n < WIRE_MAX && p->tot_len <= FRAME_MAX) {
        wire[wire_n].len = pbuf_copy_partial(p, wire[wire_n].data, p->tot_len, 0);
        wire_n++;
    }
    return ERR_OK;
}

static err_t fake_netif_init(struct netif *n) {
    n->output = fake_output;
    n->mtu = 1500;
    n->hwaddr_len = 6;
    memcpy(n->hwaddr, drv.mac, 6);
    n->flags = NETIF_FLAG_BROADCAST;
    return ERR_OK;
}

void cyw43_wifi_set_up(cyw43_t *self, int itf, bool up, uint32_t country) {
    (void)country;
    driver_entry("set_up");
    harness_lock_enter();
    if (up && itf == CYW43_ITF_STA) {
        if (self->itf_state == 0) {
            if (drv.power_fail) {
                harness_lock_exit();
                return;
            }
            drv.powered = true;
            cyw43_poll = fake_poll;
            drv.pm = CYW43_DEFAULT_PM;
        }
        if ((self->itf_state & (1u << itf)) == 0) {
            /* cyw43_cb_tcpip_init for the station interface. */
            struct netif *n = &self->netif[itf];
            ip4_addr_t addr, mask, gw;
            ip_addr_t dns;
            ip4_addr_set_u32(&addr, 0);
            ip4_addr_set_u32(&mask, PP_HTONL(CYW43_DEFAULT_IP_MASK));
            ip4_addr_set_u32(&gw, PP_HTONL(CYW43_DEFAULT_IP_STA_GATEWAY));
            ip_addr_set_ip4_u32(&dns, PP_HTONL(CYW43_DEFAULT_IP_DNS));
            netif_add(n, &addr, &mask, &gw, self, fake_netif_init, ip4_input);
            netif_set_default(n);
            netif_set_up(n);
            dns_setserver(0, &dns);
            dhcp_set_struct(n, &self->dhcp_client);
            dhcp_start(n);
            self->itf_state |= 1u << itf;
        }
    }
    harness_lock_exit();
}

int cyw43_wifi_pm(cyw43_t *self, uint32_t pm) {
    driver_entry("pm");
    if (self->itf_state == 0) {
        return -CYW43_EPERM;
    }
    if (drv.pm_ret != 0) {
        return drv.pm_ret;
    }
    drv.pm = pm;
    return 0;
}

int cyw43_wifi_join(cyw43_t *self, size_t ssid_len, const uint8_t *ssid, size_t key_len,
    const uint8_t *key, uint32_t auth_type, const uint8_t *bssid, uint32_t channel) {
    (void)ssid_len;
    (void)ssid;
    (void)key;
    driver_entry("join");
    if (((self->itf_state >> CYW43_ITF_STA) & 1u) == 0) {
        return -CYW43_EPERM;
    }
    if (drv.join_ret != 0) {
        return drv.join_ret;
    }
    drv.key_length = key_len;
    drv.channel = channel;
    drv.has_bssid = bssid != NULL;
    if (bssid != NULL) {
        memcpy(drv.join_bssid, bssid, 6);
    }
    drv.auth = auth_type;
    drv.pm_at_join = drv.pm;
    drv.link = CYW43_LINK_JOIN;
    return 0;
}

/* station.c's power off (K08); no case here reaches it. */
void cyw43_deinit(cyw43_t *self) {
    (void)self;
}

/* station.c's probe and bus release (K08); no case here reaches them. */
int cyw43_ioctl(cyw43_t *self, uint32_t cmd, size_t len, uint8_t *buf, uint32_t iface) {
    (void)self;
    (void)cmd;
    (void)len;
    (void)buf;
    (void)iface;
    return 0;
}

void cyw43_ll_deinit(cyw43_ll_t *self) {
    (void)self;
}

void cyw43_ll_init(cyw43_ll_t *self, void *cb_data) {
    (void)self;
    (void)cb_data;
}

void harness_pin_low(int pin) {
    (void)pin;
}

int cyw43_wifi_leave(cyw43_t *self, int itf) {
    (void)self;
    (void)itf;
    driver_entry("leave");
    drv.link = CYW43_LINK_DOWN;
    return drv.leave_ret;
}

int cyw43_wifi_get_rssi(cyw43_t *self, int32_t *rssi) {
    (void)self;
    driver_entry("rssi");
    if (drv.rssi_ret != 0) {
        return drv.rssi_ret;
    }
    *rssi = drv.rssi;
    return 0;
}

int cyw43_wifi_get_bssid(cyw43_t *self, uint8_t bssid[6]) {
    (void)self;
    driver_entry("bssid");
    if (drv.bssid_ret != 0) {
        return drv.bssid_ret;
    }
    memcpy(bssid, drv.bssid, 6);
    return 0;
}

int cyw43_wifi_get_mac(cyw43_t *self, int itf, uint8_t mac[6]) {
    (void)self;
    (void)itf;
    driver_entry("mac");
    memcpy(mac, drv.mac, 6);
    return 0;
}

/* The pinned cyw43_lwip.c function, line for line for IPv4, with the lock
 * check: it reads the netif without taking the lock. */
int cyw43_tcpip_link_status(cyw43_t *self, int itf) {
    if (lock_depth == 0) {
        violations++;
        last_violation = "link status read without the port lock";
    }
    struct netif *netif = &self->netif[itf];
    if ((netif->flags & (NETIF_FLAG_UP | NETIF_FLAG_LINK_UP)) == (NETIF_FLAG_UP | NETIF_FLAG_LINK_UP)) {
        if (ip_2_ip4(&netif->ip_addr)->addr != 0) {
            return CYW43_LINK_UP;
        }
        return CYW43_LINK_NOIP;
    }
    return drv.link;
}

/* Link events from the driver's event handler, which runs under the lock. */
static void radio_associate(void) {
    harness_lock_enter();
    netif_set_link_up(&cyw43_state.netif[CYW43_ITF_STA]);
    harness_lock_exit();
}

static void radio_drop(int link) {
    harness_lock_enter();
    netif_set_link_down(&cyw43_state.netif[CYW43_ITF_STA]);
    drv.link = link;
    harness_lock_exit();
}

/* ---- DHCP server --------------------------------------------------------- */

static struct {
    uint32_t server, mask, gateway, dns, dns2; /* host order */
    uint32_t offer;                      /* address to offer and ack */
    bool nak;                            /* NAK every REQUEST */
    int discovers, offers, acks, naks, releases;
} srv;

static void set_network(int which) {
    uint32_t base = which == 1 ? 0x0a000000u : 0xc0a85800u; /* 10.0.0.0, 192.168.88.0 */
    srv.server = base | 1u;
    srv.mask = 0xffffff00u;
    srv.gateway = base | 1u;
    srv.dns = base | 53u;
    srv.dns2 = base | 52u;
    srv.offer = base | 100u;
    srv.nak = false;
}

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static uint32_t get32(const uint8_t *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

static uint16_t ip_checksum(const uint8_t *p, int len) {
    uint32_t sum = 0;
    for (int i = 0; i < len; i += 2) {
        sum += (uint32_t)p[i] << 8 | p[i + 1];
    }
    while (sum >> 16) {
        sum = (sum & 0xffffu) + (sum >> 16);
    }
    return (uint16_t)~sum;
}

/* Builds the reply to one client message and delivers it to lwIP. */
static void reply(const uint8_t *req, int type) {
    static uint8_t f[20 + 8 + 300];
    memset(f, 0, sizeof(f));
    uint8_t *b = f + 28;
    b[0] = 2; /* BOOTREPLY */
    b[1] = 1;
    b[2] = 6;
    memcpy(b + 4, req + 4, 4);    /* xid */
    memcpy(b + 10, req + 10, 2);  /* flags */
    if (type != DHCP_NAK) {
        put32(b + 16, srv.offer); /* yiaddr */
    }
    memcpy(b + 28, req + 28, 16); /* chaddr */
    uint8_t *o = b + 236;
    put32(o, 0x63825363u);
    o += 4;
    *o++ = DHCP_OPTION_MESSAGE_TYPE;
    *o++ = 1;
    *o++ = (uint8_t)type;
    *o++ = DHCP_OPTION_SERVER_ID;
    *o++ = 4;
    put32(o, srv.server);
    o += 4;
    if (type != DHCP_NAK) {
        *o++ = DHCP_OPTION_LEASE_TIME;
        *o++ = 4;
        put32(o, 3600);
        o += 4;
        *o++ = DHCP_OPTION_SUBNET_MASK;
        *o++ = 4;
        put32(o, srv.mask);
        o += 4;
        *o++ = DHCP_OPTION_ROUTER;
        *o++ = 4;
        put32(o, srv.gateway);
        o += 4;
        *o++ = DHCP_OPTION_DNS_SERVER;
        *o++ = 8;
        put32(o, srv.dns);
        put32(o + 4, srv.dns2);
        o += 8;
    }
    *o++ = DHCP_OPTION_END;
    int len = (int)sizeof(f);
    f[0] = 0x45;
    f[2] = (uint8_t)(len >> 8);
    f[3] = (uint8_t)len;
    f[8] = 64;
    f[9] = 17;
    put32(f + 12, srv.server);
    put32(f + 16, 0xffffffffu);
    uint16_t c = ip_checksum(f, 20);
    f[10] = (uint8_t)(c >> 8);
    f[11] = (uint8_t)c;
    f[20] = 0;
    f[21] = 67;
    f[22] = 0;
    f[23] = 68;
    f[24] = (uint8_t)((len - 20) >> 8);
    f[25] = (uint8_t)(len - 20); /* UDP checksum 0: none, valid for IPv4 */

    harness_lock_enter();
    struct netif *n = &cyw43_state.netif[CYW43_ITF_STA];
    struct pbuf *p = pbuf_alloc(PBUF_RAW, (u16_t)len, PBUF_RAM);
    if (p != NULL) {
        pbuf_take(p, f, (u16_t)len);
        if (n->input(p, n) != ERR_OK) {
            pbuf_free(p);
        }
    }
    harness_lock_exit();
}


/* ---- DNS answers and the wire -------------------------------------------- */

#define DNSQ_MAX 16
static struct {
    uint8_t data[FRAME_MAX];
    uint16_t len;
} dnsq[DNSQ_MAX];
static int dnsq_n;

static uint16_t get16(const uint8_t *p) {
    return (uint16_t)(p[0] << 8 | p[1]);
}

static void put16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}

/* Answers every DHCP message on the wire and keeps DNS queries in dnsq.
 * Replies can make lwIP send the next message, so it repeats until the wire
 * stays empty. */
static void serve(void) {
    static uint8_t frames[WIRE_MAX][FRAME_MAX];
    static int lens[WIRE_MAX];
    for (int round = 0; round < 8 && wire_n > 0; round++) {
        int n = wire_n;
        for (int i = 0; i < n; i++) {
            memcpy(frames[i], wire[i].data, wire[i].len);
            lens[i] = wire[i].len;
        }
        wire_n = 0;
        for (int i = 0; i < n; i++) {
            const uint8_t *f = frames[i];
            int len = lens[i];
            if (len >= 28 + 12 && f[9] == 17 && get16(f + 22) == 53) {
                if (dnsq_n < DNSQ_MAX) {
                    memcpy(dnsq[dnsq_n].data, f, (size_t)len);
                    dnsq[dnsq_n].len = (uint16_t)len;
                    dnsq_n++;
                }
                continue;
            }
            if (len < 28 + 240 || f[9] != 17 || f[23] != 67) {
                continue;
            }
            const uint8_t *req = f + 28;
            int end = len - 28;
            int type = 0;
            for (int at = 240; at + 2 < end;) {
                uint8_t code = req[at];
                if (code == DHCP_OPTION_END) {
                    break;
                }
                if (code == DHCP_OPTION_PAD) {
                    at++;
                    continue;
                }
                if (code == DHCP_OPTION_MESSAGE_TYPE) {
                    type = req[at + 2];
                }
                at += 2 + req[at + 1];
            }
            if (type == DHCP_DISCOVER) {
                srv.discovers++;
                srv.offers++;
                reply(req, DHCP_OFFER);
            } else if (type == DHCP_REQUEST) {
                if (srv.nak) {
                    srv.naks++;
                    reply(req, DHCP_NAK);
                } else {
                    srv.acks++;
                    reply(req, DHCP_ACK);
                }
            } else if (type == DHCP_RELEASE) {
                srv.releases++;
            }
        }
    }
}

/* Destination and name of DNS query k, or false. */
static bool query(int k, uint32_t *dst, char *name, size_t cap) {
    if (k < 0 || k >= dnsq_n) {
        return false;
    }
    const uint8_t *f = dnsq[k].data;
    const uint8_t *end = f + dnsq[k].len;
    *dst = get32(f + 16);
    const uint8_t *p = f + 28 + 12;
    size_t n = 0;
    while (p < end && *p != 0) {
        unsigned l = *p++;
        if (p + l > end || n + l + 2 > cap) {
            return false;
        }
        if (n != 0) {
            name[n++] = '.';
        }
        memcpy(name + n, p, l);
        n += l;
        p += l;
    }
    name[n] = 0;
    return p + 5 <= end;
}

static bool query_is(int k, const char *name, uint32_t dst) {
    uint32_t d;
    char got[260];
    return query(k, &d, got, sizeof(got)) && d == dst && strcmp(got, name) == 0;
}

/* Answers DNS query k from src with one A record. */
static void dns_answer(int k, uint32_t src, uint32_t address) {
    if (k < 0 || k >= dnsq_n) {
        return;
    }
    const uint8_t *q = dnsq[k].data;
    const uint8_t *qd = q + 28;
    const uint8_t *s = qd + 12;
    const uint8_t *end = q + dnsq[k].len;
    const uint8_t *p = s;
    while (p < end && *p != 0) {
        p += 1 + *p;
    }
    unsigned qlen = (unsigned)(p + 5 - s);
    static uint8_t f[FRAME_MAX];
    memset(f, 0, sizeof(f));
    uint8_t *d = f + 28;
    memcpy(d, qd, 2); /* transaction ID */
    put16(d + 2, 0x8180);
    put16(d + 4, 1);
    put16(d + 6, 1);
    memcpy(d + 12, s, qlen);
    uint8_t *a = d + 12 + qlen;
    put16(a, 0xc00c);
    put16(a + 2, 1);
    put16(a + 4, 1);
    put32(a + 6, 300);
    put16(a + 10, 4);
    put32(a + 12, address);
    unsigned n = 12 + qlen + 16;
    unsigned total = 28 + n;
    f[0] = 0x45;
    put16(f + 2, (uint16_t)total);
    f[8] = 64;
    f[9] = 17;
    put32(f + 12, src);
    memcpy(f + 16, q + 12, 4); /* back to the query's source address */
    put16(f + 10, ip_checksum(f, 20));
    put16(f + 20, 53);
    memcpy(f + 22, q + 20, 2); /* to the query's source port */
    put16(f + 24, (uint16_t)(8 + n));
    harness_lock_enter();
    struct netif *nf = &cyw43_state.netif[CYW43_ITF_STA];
    struct pbuf *pb = pbuf_alloc(PBUF_RAW, (u16_t)total, PBUF_RAM);
    if (pb != NULL) {
        pbuf_take(pb, f, (u16_t)total);
        if (nf->input(pb, nf) != ERR_OK) {
            pbuf_free(pb);
        }
    }
    harness_lock_exit();
}

/* Runs lwIP's timers for ms milliseconds of fake time and serves the wire. */
static void advance(uint32_t ms) {
    for (uint32_t t = 0; t < ms; t += 250) {
        now_ms += 250;
        harness_lock_enter();
        sys_check_timeouts();
        harness_lock_exit();
        serve();
    }
}

/* ---- resolver and the epoch model ----------------------------------------- */

static zn_resolver_t R;
static uint32_t epoch;
static bool was_up;
static int signals;

static void port_lock(void *ctx) {
    (void)ctx;
    harness_lock_enter();
}

static void port_unlock(void *ctx) {
    (void)ctx;
    harness_lock_exit();
}

static void port_signal(void *ctx, const zn_identity_t *identity, uint32_t operation) {
    (void)ctx;
    (void)identity;
    (void)operation;
    signals++;
}

static zn_identity_t ident(uint16_t index) {
    zn_identity_t id = {
        .vm_epoch = 7, .generation = 3, .interface_epoch = epoch, .sequence = 1,
        .index = index, .slot = 1, .reserved = 0};
    return id;
}

static zn_status_t lookup(uint16_t index, const char *name, zn_resolver_answer_t *a) {
    zn_identity_t id = ident(index);
    return zn_resolver_start(&R, &id, 1, name, strlen(name), a);
}

static zn_status_t take(uint16_t index, zn_resolver_answer_t *a) {
    zn_identity_t id = ident(index);
    return zn_resolver_take(&R, &id, 1, a);
}

static zn_status_t take_old(uint32_t old_epoch, uint16_t index, zn_resolver_answer_t *a) {
    zn_identity_t id = ident(index);
    id.interface_epoch = old_epoch;
    return zn_resolver_take(&R, &id, 1, a);
}

static uint32_t answer_of(const zn_resolver_answer_t *a) {
    return get32(a->address);
}

/* ---- case setup ---------------------------------------------------------- */

static zn_station_t st;
static zn_link_snapshot_t snap;

static const uint8_t SSID1[] = "harness-one";
static const uint8_t KEY[] = "correct horse battery";

static zn_station_config_t config(void) {
    zn_station_config_t c;
    memset(&c, 0, sizeof(c));
    c.ssid = SSID1;
    c.ssid_length = sizeof(SSID1) - 1;
    c.key = KEY;
    c.key_length = sizeof(KEY) - 1;
    c.country = 0x5858; /* "XX" */
    return c;
}

/* Powers the radio off: the driver removes the station netif. */
static void power_off(void) {
    harness_lock_enter();
    if (cyw43_state.itf_state & (1u << CYW43_ITF_STA)) {
        struct netif *n = &cyw43_state.netif[CYW43_ITF_STA];
        dhcp_release_and_stop(n);
        netif_remove(n);
    }
    dns_flush_all();
    harness_lock_exit();
    cyw43_state.itf_state = 0;
    drv.link = CYW43_LINK_DOWN;
}

static void reset(const char *name) {
    current = name;
    power_off();
    memset(&cyw43_state, 0, sizeof(cyw43_state));
    memset(&drv, 0, sizeof(drv));
    cyw43_poll = NULL;
    static const uint8_t mac[6] = {0x28, 0xcd, 0xc1, 0x00, 0x00, 0x01};
    static const uint8_t bssid[6] = {0x02, 0x00, 0x00, 0xaa, 0xbb, 0xcc};
    memcpy(drv.mac, mac, 6);
    memcpy(drv.bssid, bssid, 6);
    drv.rssi = -55;
    wire_n = 0;
    dnsq_n = 0;
    memset(&srv, 0, sizeof(srv));
    set_network(1);
    lock_depth = 0;
    lock_max_depth = 0;
    violations = 0;
    rand_state = 1;
    zn_station_init(&st, &cyw43_state);
    memset(&snap, 0, sizeof(snap));
    epoch = 1;
    was_up = false;
    signals = 0;
    zn_resolver_port_t port = {
        .lock = port_lock, .unlock = port_unlock, .signal = port_signal, .ctx = NULL};
    zn_resolver_init(&R, &port, epoch);
}

/* One step of the station.rs model: an UP reading followed by one that is
 * not up ends the interface epoch, and the resolver hears of it. */
static zn_station_observation_t observe(void) {
    zn_station_observation_t o = zn_station_observe(&st, &snap);
    bool up = o.reading == ZN_STATION_UP;
    if (was_up && !up) {
        epoch++;
        zn_resolver_epoch(&R, epoch);
    }
    was_up = up;
    return o;
}

static void pass(void) {
    printf("ok   %s\n", current);
}

/* Joins network 1 and brings it up with the server's lease. */
static bool bring_up(void) {
    zn_station_config_t c = config();
    if (zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) != 0) {
        return false;
    }
    radio_associate();
    serve();
    return observe().reading == ZN_STATION_UP;
}

#define IP(a, b, c, d) ((uint32_t)(a) << 24 | (uint32_t)(b) << 16 | (uint32_t)(c) << 8 | (uint32_t)(d))

static zn_ipconfig_t make(uint32_t address, uint8_t prefix, uint32_t gateway, uint32_t dns) {
    zn_ipconfig_t c;
    memset(&c, 0, sizeof(c));
    c.fields = ZN_IPCONFIG_HAS_ALL;
    c.prefix = prefix;
    put32(c.address, address);
    put32(c.gateway, gateway);
    put32(c.dns, dns);
    return c;
}

/* What lwIP holds, host order. */
static struct net_view {
    uint32_t address, netmask, gateway, dns0, dns1;
    uint8_t dhcp_state; /* DHCP_STATE_*, OFF without a client */
} lwip_view(void) {
    struct net_view v;
    memset(&v, 0, sizeof(v));
    harness_lock_enter();
    struct netif *n = &cyw43_state.netif[CYW43_ITF_STA];
    if (cyw43_state.itf_state & (1u << CYW43_ITF_STA)) {
        v.address = lwip_ntohl(ip4_addr_get_u32(netif_ip4_addr(n)));
        v.netmask = lwip_ntohl(ip4_addr_get_u32(netif_ip4_netmask(n)));
        v.gateway = lwip_ntohl(ip4_addr_get_u32(netif_ip4_gw(n)));
        struct dhcp *d = netif_dhcp_data(n);
        v.dhcp_state = d != NULL ? d->state : DHCP_STATE_OFF;
    }
    v.dns0 = lwip_ntohl(ip4_addr_get_u32(ip_2_ip4(dns_getserver(0))));
    v.dns1 = lwip_ntohl(ip4_addr_get_u32(ip_2_ip4(dns_getserver(1))));
    harness_lock_exit();
    return v;
}

static int udp_pcbs_in_use(void) {
    int n = 0;
    harness_lock_enter();
    for (struct udp_pcb *p = udp_pcbs; p != NULL; p = p->next) {
        n++;
    }
    harness_lock_exit();
    return n;
}

/* ---- reference check for the differential --------------------------------- */

/* An independent statement of the rules of ipconfig.h, octet by octet, for
 * the differential. It shares no code with ipconfig.c. */
static int reference_check(const zn_ipconfig_t *c) {
    if (c->fields != 0x0f) {
        return ZN_IPCONFIG_MISSING;
    }
    if (c->prefix == 0 || c->prefix >= 31) {
        return ZN_IPCONFIG_BAD_PREFIX;
    }
    uint8_t mask[4];
    for (int i = 0; i < 4; i++) {
        int bits = c->prefix - 8 * i;
        mask[i] = bits >= 8 ? 0xff : bits <= 0 ? 0 : (uint8_t)(0xff << (8 - bits));
    }
    /* special: 0 not unicast, 1 network address, 2 broadcast address */
    #define SPECIAL(x, out)                                                   \
        do {                                                                  \
            bool all0 = true, all1 = true;                                    \
            for (int i = 0; i < 4; i++) {                                     \
                if ((x)[i] & (uint8_t)~mask[i]) all0 = false;                 \
                if (((x)[i] | mask[i]) != 0xff) all1 = false;                 \
            }                                                                 \
            out = ((x)[0] == 0 || (x)[0] == 127 || (x)[0] >= 224) ? 0         \
                : all0 ? 1 : all1 ? 2 : 3;                                    \
        } while (0)
    int a, g, d;
    SPECIAL(c->address, a);
    SPECIAL(c->gateway, g);
    SPECIAL(c->dns, d);
    #undef SPECIAL
    if (a != 3) {
        return ZN_IPCONFIG_BAD_ADDRESS;
    }
    bool g_same = true, d_same = true, g_eq = true, d_eq = true;
    for (int i = 0; i < 4; i++) {
        if ((c->gateway[i] & mask[i]) != (c->address[i] & mask[i])) g_same = false;
        if ((c->dns[i] & mask[i]) != (c->address[i] & mask[i])) d_same = false;
        if (c->gateway[i] != c->address[i]) g_eq = false;
        if (c->dns[i] != c->address[i]) d_eq = false;
    }
    if (g != 3 || !g_same || g_eq) {
        return ZN_IPCONFIG_BAD_GATEWAY;
    }
    if (d == 0 || d_eq || (d_same && d != 3)) {
        return ZN_IPCONFIG_BAD_DNS;
    }
    return ZN_IPCONFIG_OK;
}

/* ---- cases ---------------------------------------------------------------- */

static void case_check_rules(void) {
    reset("check rules");
    static const struct {
        uint32_t address;
        uint8_t prefix;
        uint32_t gateway, dns;
        int want;
    } t[] = {
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 54), ZN_IPCONFIG_OK},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_OK},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 1), ZN_IPCONFIG_OK},
        /* prefix: one below, at and one above each limit */
        {IP(10, 0, 0, 77), 0, IP(10, 0, 0, 1), IP(10, 0, 0, 54), ZN_IPCONFIG_BAD_PREFIX},
        {IP(10, 0, 0, 77), 1, IP(10, 0, 0, 1), IP(10, 0, 0, 54), ZN_IPCONFIG_OK},
        {IP(10, 0, 0, 2), 30, IP(10, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_OK},
        {IP(10, 0, 0, 2), 31, IP(10, 0, 0, 3), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_PREFIX},
        {IP(10, 0, 0, 2), 32, IP(10, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_PREFIX},
        {IP(10, 0, 0, 2), 255, IP(10, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_PREFIX},
        /* address */
        {IP(10, 0, 0, 0), 24, IP(10, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_ADDRESS},
        {IP(10, 0, 0, 255), 24, IP(10, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_ADDRESS},
        {IP(10, 0, 0, 254), 24, IP(10, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_OK},
        {IP(10, 0, 1, 0), 23, IP(10, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_OK},
        {IP(10, 0, 0, 3), 30, IP(10, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_ADDRESS},
        {IP(0, 1, 2, 3), 8, IP(0, 1, 2, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_ADDRESS},
        {IP(127, 0, 0, 2), 8, IP(127, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_ADDRESS},
        {IP(224, 0, 0, 2), 24, IP(224, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_ADDRESS},
        {IP(240, 0, 0, 2), 24, IP(240, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_ADDRESS},
        {IP(223, 255, 255, 2), 24, IP(223, 255, 255, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_OK},
        {IP(1, 0, 0, 2), 24, IP(1, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_OK},
        {IP(169, 254, 3, 4), 16, IP(169, 254, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_OK},
        /* gateway */
        {IP(10, 0, 0, 77), 24, IP(10, 0, 1, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_GATEWAY},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 77), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_GATEWAY},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 0), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_GATEWAY},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 255), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_GATEWAY},
        {IP(10, 0, 0, 77), 24, IP(0, 0, 0, 0), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_GATEWAY},
        {IP(10, 0, 0, 2), 30, IP(10, 0, 0, 1), IP(9, 9, 9, 9), ZN_IPCONFIG_OK},
        {IP(10, 0, 0, 2), 30, IP(10, 0, 0, 4), IP(9, 9, 9, 9), ZN_IPCONFIG_BAD_GATEWAY},
        /* dns */
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(0, 0, 0, 0), ZN_IPCONFIG_BAD_DNS},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 77), ZN_IPCONFIG_BAD_DNS},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 255), ZN_IPCONFIG_BAD_DNS},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 0), ZN_IPCONFIG_BAD_DNS},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(127, 0, 0, 1), ZN_IPCONFIG_BAD_DNS},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(224, 0, 0, 251), ZN_IPCONFIG_BAD_DNS},
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(255, 255, 255, 255), ZN_IPCONFIG_BAD_DNS},
        /* another subnet's broadcast is an ordinary address from here */
        {IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 1, 255), ZN_IPCONFIG_OK},
    };
    for (size_t i = 0; i < sizeof(t) / sizeof(t[0]); i++) {
        zn_ipconfig_t c = make(t[i].address, t[i].prefix, t[i].gateway, t[i].dns);
        int got = zn_ipconfig_check(&c);
        if (got != t[i].want) {
            printf("FAIL %s: row %zu gives %d, wants %d\n", current, i, got, t[i].want);
            failures++;
            return;
        }
    }
    /* Each field missing, unknown bits, and NULL. */
    zn_ipconfig_t c = make(IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 54));
    static const uint8_t bad_fields[] = {0x0e, 0x0d, 0x0b, 0x07, 0x00, 0x1f, 0x8f};
    for (size_t i = 0; i < sizeof(bad_fields); i++) {
        c.fields = bad_fields[i];
        CHECK(zn_ipconfig_check(&c) == ZN_IPCONFIG_MISSING);
        CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_INVALID);
    }
    CHECK(zn_ipconfig_check(NULL) == ZN_IPCONFIG_MISSING);
    CHECK(zn_ipconfig_static(&st, NULL) == ZN_STATUS_INVALID);
    CHECK(st.static_address == 0);
    CLEAN();
    pass();
}

static void case_differential(void) {
    reset("differential");
    unsigned long cases = 0, ok = 0, by[6] = {0};
    /* Generated configurations: random fields, then fields near the
     * subnet's edges, every prefix 0 to 32 and every fields value. */
    uint32_t r = 0x9e3779b9u;
    #define NEXT() (r ^= r << 13, r ^= r >> 17, r ^= r << 5, r)
    for (int round = 0; round < 400000; round++) {
        zn_ipconfig_t c;
        memset(&c, 0, sizeof(c));
        uint32_t k = NEXT();
        c.fields = (k & 7) == 0 ? (uint8_t)(NEXT() & 0xff) : ZN_IPCONFIG_HAS_ALL;
        c.prefix = (uint8_t)(round % 34);
        if (round % 34 == 33) {
            c.prefix = (uint8_t)NEXT();
        }
        uint32_t mask = c.prefix == 0 ? 0 : c.prefix >= 32 ? 0xffffffffu
                      : 0xffffffffu << (32 - c.prefix);
        uint32_t a = NEXT();
        uint32_t pick = NEXT();
        switch (pick % 5) {
            case 0: a = (a & mask); break;              /* network */
            case 1: a = (a & mask) | ~mask; break;      /* broadcast */
            case 2: a = (a & mask) | 1u; break;         /* first host */
            case 3: a = ((a & mask) | ~mask) - 1u; break; /* last host */
            default: break;
        }
        if ((pick >> 8) % 7 == 0) {
            static const uint8_t firsts[] = {0, 1, 126, 127, 128, 223, 224, 239, 240, 255};
            a = (a & 0x00ffffffu) | (uint32_t)firsts[(pick >> 12) % 10] << 24;
        }
        uint32_t g, d;
        uint32_t gp = NEXT();
        switch (gp % 6) {
            case 0: g = (a & mask) | (NEXT() & ~mask); break;
            case 1: g = (a & mask) | 1u; break;
            case 2: g = a; break;
            case 3: g = (a & mask) | ~mask; break;
            case 4: g = a & mask; break;
            default: g = NEXT(); break;
        }
        uint32_t dp = NEXT();
        switch (dp % 7) {
            case 0: d = (a & mask) | (NEXT() & ~mask); break;
            case 1: d = a; break;
            case 2: d = (a & mask) | ~mask; break;
            case 3: d = a & mask; break;
            case 4: d = g; break;
            case 5: d = (NEXT() & 0x00ffffffu) | (dp >> 24 & 1 ? 127u : 0u) << 24; break;
            default: d = NEXT(); break;
        }
        put32(c.address, a);
        put32(c.gateway, g);
        put32(c.dns, d);
        int want = reference_check(&c);
        int got = zn_ipconfig_check(&c);
        cases++;
        by[want]++;
        if (got != want) {
            printf("FAIL %s: %u.%u.%u.%u/%u gw %u.%u.%u.%u dns %u.%u.%u.%u fields %#x: "
                   "ipconfig.c %d, reference %d\n", current,
                   c.address[0], c.address[1], c.address[2], c.address[3], c.prefix,
                   c.gateway[0], c.gateway[1], c.gateway[2], c.gateway[3],
                   c.dns[0], c.dns[1], c.dns[2], c.dns[3], c.fields, got, want);
            failures++;
            return;
        }
        ok++;
    }
    #undef NEXT
    /* Every reason must have come up often, or the generator is too narrow. */
    for (int i = 0; i < 6; i++) {
        CHECK(by[i] > 1000);
    }
    printf("     differential: %lu configurations, %lu agree, 0 differ; ok %lu, missing %lu, "
           "prefix %lu, address %lu, gateway %lu, dns %lu\n",
           cases, ok, by[0], by[1], by[2], by[3], by[4], by[5]);
    pass();
}

static void case_dhcp_to_static(void) {
    reset("dhcp to static");
    CHECK(bring_up());
    struct net_view v = lwip_view();
    CHECK(v.address == IP(10, 0, 0, 100) && v.dns0 == IP(10, 0, 0, 53) && v.dns1 == IP(10, 0, 0, 52));
    CHECK(v.dhcp_state == DHCP_STATE_BOUND);
    CHECK(snap.dhcp == ZN_LINK_DHCP_CLIENT_BOUND);
    int calls = drv.calls;

    zn_ipconfig_t c = make(IP(10, 0, 0, 77), 23, IP(10, 0, 1, 254), IP(10, 0, 0, 54));
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_OK);
    CLEAN();
    CHECK(lock_max_depth == 1);
    CHECK(drv.calls == calls); /* no driver call: the radio stays associated */
    serve();
    CHECK(srv.releases == 1);  /* the lease went back to the server */
    v = lwip_view();
    CHECK(v.dhcp_state == DHCP_STATE_OFF);
    CHECK(v.address == IP(10, 0, 0, 77));
    CHECK(v.netmask == 0xfffffe00u);
    CHECK(v.gateway == IP(10, 0, 1, 254));
    CHECK(v.dns0 == IP(10, 0, 0, 54));
    CHECK(v.dns1 == 0); /* the lease's second server is gone */

    /* One observation that is not up ends the epoch, then up. */
    zn_station_observation_t o = observe();
    CHECK(o.reading == ZN_STATION_NO_ADDRESS && epoch == 2);
    o = observe();
    CHECK(o.reading == ZN_STATION_UP && epoch == 2);
    CLEAN();
    CHECK(snap.valid & ZN_LINK_HAS_ADDRESS);
    CHECK(get32(snap.address) == IP(10, 0, 0, 77));
    CHECK(get32(snap.netmask) == 0xfffffe00u);
    CHECK((snap.valid & ZN_LINK_HAS_GATEWAY) && get32(snap.gateway) == IP(10, 0, 1, 254));
    CHECK((snap.valid & ZN_LINK_HAS_DNS) && get32(snap.dns) == IP(10, 0, 0, 54));
    CHECK(snap.dhcp == ZN_LINK_DHCP_OFF);

    /* Lease timers would have renewed by now; nothing asks for a lease. */
    int discovers = srv.discovers, acks = srv.acks;
    advance(4000u * 1000u);
    CHECK(srv.discovers == discovers && srv.acks == acks);
    o = observe();
    CHECK(o.reading == ZN_STATION_UP && epoch == 2);
    CHECK(lwip_view().address == IP(10, 0, 0, 77));

    /* Static to another static: the same one-observation epoch change. */
    c = make(IP(10, 0, 0, 78), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 1));
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_OK);
    v = lwip_view();
    CHECK(v.address == IP(10, 0, 0, 78) && v.netmask == 0xffffff00u && v.dns0 == IP(10, 0, 0, 1));
    CHECK(observe().reading == ZN_STATION_NO_ADDRESS && epoch == 3);
    CHECK(observe().reading == ZN_STATION_UP);
    CHECK(get32(snap.address) == IP(10, 0, 0, 78));
    CLEAN();
    pass();
}

static void case_static_to_dhcp(void) {
    reset("static to dhcp");
    CHECK(bring_up());
    zn_ipconfig_t c = make(IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 54));
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_OK);
    observe();
    CHECK(observe().reading == ZN_STATION_UP);
    serve();
    int discovers = srv.discovers;

    CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_OK);
    CLEAN();
    CHECK(st.static_address == 0);
    struct net_view v = lwip_view();
    /* The static addressing is gone at once, before any lease. */
    CHECK(v.address == 0 && v.netmask == 0 && v.gateway == 0);
    CHECK(v.dns0 == 0 && v.dns1 == 0);
    CHECK(v.dhcp_state != DHCP_STATE_OFF);
    zn_station_observation_t o = observe();
    CHECK(o.reading == ZN_STATION_NO_ADDRESS && epoch == 3);
    CHECK(snap.dhcp == ZN_LINK_DHCP_CLIENT_PENDING);
    CHECK(!(snap.valid & ZN_LINK_HAS_ADDRESS));

    serve();
    CHECK(srv.discovers == discovers + 1 && srv.acks == 2);
    o = observe();
    CHECK(o.reading == ZN_STATION_UP && epoch == 3);
    CHECK(get32(snap.address) == IP(10, 0, 0, 100));
    CHECK(get32(snap.netmask) == 0xffffff00u);
    CHECK(get32(snap.gateway) == IP(10, 0, 0, 1));
    CHECK(get32(snap.dns) == IP(10, 0, 0, 53));
    CHECK(lwip_view().dns1 == IP(10, 0, 0, 52));
    CHECK(snap.dhcp == ZN_LINK_DHCP_CLIENT_BOUND);

    /* DHCP again while DHCP: nothing changes, no new epoch. */
    int calls = drv.calls;
    CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_OK);
    serve();
    CHECK(srv.discovers == discovers + 1 && srv.releases == 1);
    CHECK(drv.calls == calls);
    CHECK(observe().reading == ZN_STATION_UP && epoch == 3);
    CLEAN();
    pass();
}

/* Old DNS answers and queries must not reach lookups on the new addressing,
 * also for the same name and when the address stays the same. */
static void case_same_name_stale_dns(void) {
    reset("same name stale DNS");
    zn_resolver_answer_t a;
    CHECK(bring_up());
    CHECK(epoch == 1);

    /* a.test answered and cached by the lease's server; b.test in flight. */
    CHECK(lookup(1, "a.test", &a) == ZN_STATUS_WOULD_BLOCK);
    serve();
    CHECK(dnsq_n == 1 && query_is(0, "a.test", IP(10, 0, 0, 53)));
    dns_answer(0, IP(10, 0, 0, 53), IP(1, 1, 1, 1));
    CHECK(take(1, &a) == ZN_STATUS_OK && answer_of(&a) == IP(1, 1, 1, 1));
    CHECK(lookup(1, "a.test", &a) == ZN_STATUS_OK && answer_of(&a) == IP(1, 1, 1, 1));
    CHECK(lookup(2, "b.test", &a) == ZN_STATUS_WOULD_BLOCK);
    serve();
    CHECK(dnsq_n == 2 && query_is(1, "b.test", IP(10, 0, 0, 53)));

    /* Static with the lease's own address and another DNS server. */
    zn_ipconfig_t c = make(IP(10, 0, 0, 100), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 54));
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_OK);
    CHECK(observe().reading == ZN_STATION_NO_ADDRESS && epoch == 2);
    CHECK(take_old(1, 2, &a) == ZN_STATUS_CANCELLED);
    CHECK(observe().reading == ZN_STATION_UP);

    /* The same name asks the new server instead of using the old answer. */
    CHECK(lookup(1, "a.test", &a) == ZN_STATUS_WOULD_BLOCK);
    serve();
    CHECK(dnsq_n == 3 && query_is(2, "a.test", IP(10, 0, 0, 54)));
    /* The old server's late answer to b.test completes nothing. */
    CHECK(lookup(2, "b.test", &a) == ZN_STATUS_WOULD_BLOCK);
    serve();
    CHECK(dnsq_n == 4 && query_is(3, "b.test", IP(10, 0, 0, 54)));
    dns_answer(1, IP(10, 0, 0, 53), IP(6, 6, 6, 6));
    CHECK(take(2, &a) == ZN_STATUS_WOULD_BLOCK);
    dns_answer(2, IP(10, 0, 0, 54), IP(2, 2, 2, 2));
    dns_answer(3, IP(10, 0, 0, 54), IP(3, 3, 3, 3));
    CHECK(take(1, &a) == ZN_STATUS_OK && answer_of(&a) == IP(2, 2, 2, 2));
    CHECK(take(2, &a) == ZN_STATUS_OK && answer_of(&a) == IP(3, 3, 3, 3));
    zn_resolver_stats_t s;
    zn_resolver_stats(&R, &s);
    CHECK(s.flushes == 1);

    /* Back to DHCP: the static server's answer is not reused either. */
    CHECK(lookup(1, "a.test", &a) == ZN_STATUS_OK && answer_of(&a) == IP(2, 2, 2, 2));
    CHECK(lookup(3, "c.test", &a) == ZN_STATUS_WOULD_BLOCK);
    serve();
    CHECK(dnsq_n == 5 && query_is(4, "c.test", IP(10, 0, 0, 54)));
    CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_OK);
    CHECK(observe().reading == ZN_STATION_NO_ADDRESS && epoch == 3);
    CHECK(take_old(2, 3, &a) == ZN_STATUS_CANCELLED);
    serve();
    CHECK(observe().reading == ZN_STATION_UP && epoch == 3);
    CHECK(lookup(1, "a.test", &a) == ZN_STATUS_WOULD_BLOCK);
    serve();
    CHECK(dnsq_n == 6 && query_is(5, "a.test", IP(10, 0, 0, 53)));
    dns_answer(4, IP(10, 0, 0, 54), IP(7, 7, 7, 7));
    dns_answer(5, IP(10, 0, 0, 53), IP(4, 4, 4, 4));
    CHECK(take(1, &a) == ZN_STATUS_OK && answer_of(&a) == IP(4, 4, 4, 4));
    zn_resolver_stats(&R, &s);
    CHECK(s.flushes == 2);
    CLEAN();
    pass();
}

/* A refused configuration changes nothing: no state, netif, DHCP, DNS,
 * resolver or epoch change, and no message on the wire. */
static void case_invalid_before_disruption(void) {
    reset("invalid before disruption");
    zn_resolver_answer_t a;
    CHECK(bring_up());
    CHECK(lookup(1, "a.test", &a) == ZN_STATUS_WOULD_BLOCK);
    serve();
    dns_answer(0, IP(10, 0, 0, 53), IP(1, 1, 1, 1));
    CHECK(take(1, &a) == ZN_STATUS_OK);

    const zn_ipconfig_t bad[] = {
        make(IP(10, 0, 0, 77), 31, IP(10, 0, 0, 1), IP(10, 0, 0, 54)),
        make(IP(10, 0, 0, 255), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 54)),
        make(IP(10, 0, 0, 77), 24, IP(10, 0, 1, 1), IP(10, 0, 0, 54)),
        make(IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(0, 0, 0, 0)),
    };
    for (int round = 0; round < 2; round++) {
        zn_station_t before = st;
        struct net_view v0 = lwip_view();
        int calls = drv.calls, wires = wire_n, pcbs = udp_pcbs_in_use();
        for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
            zn_ipconfig_t c = bad[i];
            CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_INVALID);
            c.fields = (uint8_t)(ZN_IPCONFIG_HAS_ALL & ~(1u << i));
            CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_INVALID);
        }
        CLEAN();
        CHECK(memcmp(&before, &st, sizeof(st)) == 0);
        struct net_view v1 = lwip_view();
        CHECK(memcmp(&v0, &v1, sizeof(v0)) == 0);
        CHECK(drv.calls == calls && wire_n == wires && udp_pcbs_in_use() == pcbs);
        serve();
        CHECK(srv.releases == 0);
        uint32_t e = epoch;
        CHECK(observe().reading == ZN_STATION_UP && epoch == e);
        /* The cached answer is still there: no flush. */
        CHECK(lookup(1, "a.test", &a) == ZN_STATUS_OK && answer_of(&a) == IP(1, 1, 1, 1));

        /* Second round: the same from a static configuration. */
        zn_ipconfig_t good = make(IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 53));
        if (round == 0) {
            CHECK(zn_ipconfig_static(&st, &good) == ZN_STATUS_OK);
            observe();
            CHECK(observe().reading == ZN_STATION_UP);
            CHECK(lookup(1, "a.test", &a) == ZN_STATUS_WOULD_BLOCK);
            serve();
            dns_answer(dnsq_n - 1, IP(10, 0, 0, 53), IP(1, 1, 1, 1));
            CHECK(take(1, &a) == ZN_STATUS_OK);
            serve();
            CHECK(srv.releases == 1);
            srv.releases = 0;
        }
    }
    CHECK(lwip_view().address == IP(10, 0, 0, 77));
    pass();
}

/* Set before the radio starts: applied after set_up, before any DHCP. */
static void case_static_before_join(void) {
    reset("static before join");
    zn_ipconfig_t c = make(IP(192, 168, 88, 20), 24, IP(192, 168, 88, 1), IP(192, 168, 88, 1));
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_OK);
    CLEAN();
    CHECK(drv.calls == 0);
    zn_station_config_t cfg = config();
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &cfg) == 0);
    CLEAN();
    struct net_view v = lwip_view();
    CHECK(v.dhcp_state == DHCP_STATE_OFF);
    CHECK(v.address == IP(192, 168, 88, 20) && v.gateway == IP(192, 168, 88, 1));
    CHECK(v.dns0 == IP(192, 168, 88, 1));
    CHECK(observe().reading == ZN_STATION_JOINING);
    radio_associate();
    serve();
    advance(30000);
    CHECK(srv.discovers == 0 && srv.acks == 0);
    zn_station_observation_t o = observe();
    CHECK(o.reading == ZN_STATION_UP);
    CHECK(get32(snap.address) == IP(192, 168, 88, 20) && snap.dhcp == ZN_LINK_DHCP_OFF);
    CLEAN();
    pass();
}

/* Static stays for the session: leave, rejoin and a radio power cycle. */
static void case_leave_rejoin_keep_static(void) {
    reset("leave and rejoin keep static");
    CHECK(bring_up());
    zn_ipconfig_t c = make(IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 54));
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_OK);
    observe();
    CHECK(observe().reading == ZN_STATION_UP);
    serve();
    int discovers = srv.discovers;

    CHECK(zn_station_run(&st, ZN_STATION_ACTION_LEAVE, NULL) == 0);
    radio_drop(CYW43_LINK_DOWN);
    CLEAN();
    struct net_view v = lwip_view();
    CHECK(v.dhcp_state == DHCP_STATE_OFF && v.address == IP(10, 0, 0, 77));
    CHECK(observe().reading == ZN_STATION_IDLE);

    zn_station_config_t cfg = config();
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &cfg) == 0);
    radio_associate();
    serve();
    advance(10000);
    CHECK(srv.discovers == discovers);
    CHECK(observe().reading == ZN_STATION_UP);
    CHECK(get32(snap.address) == IP(10, 0, 0, 77));

    /* The driver removes the netif when the radio powers off; the next join
     * creates it with DHCP running, and the static configuration replaces it. */
    power_off();
    CHECK(observe().reading == ZN_STATION_IDLE);
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &cfg) == 0);
    v = lwip_view();
    CHECK(v.dhcp_state == DHCP_STATE_OFF && v.address == IP(10, 0, 0, 77));
    CHECK(v.dns0 == IP(10, 0, 0, 54) && v.gateway == IP(10, 0, 0, 1));
    radio_associate();
    serve();
    CHECK(srv.discovers == discovers);
    CHECK(observe().reading == ZN_STATION_UP);

    /* DHCP after a power cycle in static mode, then a leave restarts DHCP. */
    CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_OK);
    serve();
    observe();
    CHECK(observe().reading == ZN_STATION_UP && get32(snap.address) == IP(10, 0, 0, 100));
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_LEAVE, NULL) == 0);
    CHECK(lwip_view().address == 0 && lwip_view().dhcp_state != DHCP_STATE_OFF);
    CLEAN();
    pass();
}

/* The lease rule of N22 and its static counterpart: nothing but a lease in
 * DHCP mode and nothing but the static address in static mode reads UP. */
static void case_no_stale_up(void) {
    reset("no stale up");
    CHECK(bring_up());
    zn_ipconfig_t c = make(IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 54));
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_OK);
    observe();
    CHECK(observe().reading == ZN_STATION_UP);

    /* Static mode, but a DHCP client runs: not the configured addressing. */
    harness_lock_enter();
    dhcp_start(&cyw43_state.netif[CYW43_ITF_STA]);
    harness_lock_exit();
    CHECK(observe().reading == ZN_STATION_NO_ADDRESS);
    harness_lock_enter();
    dhcp_release_and_stop(&cyw43_state.netif[CYW43_ITF_STA]);
    harness_lock_exit();
    wire_n = 0;

    /* Static mode with another address on the netif. */
    ip4_addr_t other, mask, gw;
    ip4_addr_set_u32(&other, lwip_htonl(IP(10, 0, 0, 100)));
    ip4_addr_set_u32(&mask, lwip_htonl(0xffffff00u));
    ip4_addr_set_u32(&gw, lwip_htonl(IP(10, 0, 0, 1)));
    harness_lock_enter();
    netif_set_addr(&cyw43_state.netif[CYW43_ITF_STA], &other, &mask, &gw);
    harness_lock_exit();
    CHECK(observe().reading == ZN_STATION_NO_ADDRESS);

    /* DHCP mode with the old static address still on the netif (stale
     * GOT_IP): not up until the server confirms a lease. */
    srv.nak = true;
    CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_OK);
    ip4_addr_t old;
    ip4_addr_set_u32(&old, lwip_htonl(IP(10, 0, 0, 77)));
    harness_lock_enter();
    netif_set_addr(&cyw43_state.netif[CYW43_ITF_STA], &old, &mask, &gw);
    harness_lock_exit();
    for (int i = 0; i < 4; i++) {
        serve();
        CHECK(observe().reading == ZN_STATION_NO_ADDRESS);
        CHECK(!(snap.valid & ZN_LINK_HAS_ADDRESS));
        advance(2000);
    }
    srv.nak = false;
    advance(120000);
    CHECK(observe().reading == ZN_STATION_UP && get32(snap.address) == IP(10, 0, 0, 100));
    CLEAN();
    pass();
}

/* lwIP refuses dhcp_start() without a free UDP PCB. The failure is
 * reported, leaves no stale addressing, and a retry starts the client. A
 * call while a healthy client runs changes nothing. */
static struct udp_pcb *hog[MEMP_NUM_UDP_PCB + 1];

static int exhaust_pcbs(void) {
    int n = 0;
    harness_lock_enter();
    while (n < (int)(sizeof(hog) / sizeof(hog[0])) && (hog[n] = udp_new()) != NULL) {
        n++;
    }
    harness_lock_exit();
    return n;
}

static void free_pcbs(int n) {
    harness_lock_enter();
    for (int i = 0; i < n; i++) {
        udp_remove(hog[i]);
    }
    harness_lock_exit();
}

static void case_dhcp_start_fault(void) {
    reset("dhcp start fault and retry");
    CHECK(bring_up());
    /* A healthy lease is left alone even when lwIP could not restart it. */
    int hogs = exhaust_pcbs();
    CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_OK);
    CHECK(lwip_view().dhcp_state == DHCP_STATE_BOUND);
    CHECK(observe().reading == ZN_STATION_UP && epoch == 1);
    free_pcbs(hogs);

    zn_ipconfig_t c = make(IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 54));
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_OK);
    observe();
    CHECK(observe().reading == ZN_STATION_UP && epoch == 2);
    serve();
    int discovers = srv.discovers;

    /* The static change released the DHCP PCB; take every UDP PCB. */
    hogs = exhaust_pcbs();
    CHECK(hogs > 0 && hogs <= MEMP_NUM_UDP_PCB);
    for (int attempt = 0; attempt < 2; attempt++) {
        CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_NO_SPACE);
        CLEAN();
        CHECK(st.static_address == 0);
        struct net_view v = lwip_view();
        CHECK(v.address == 0 && v.netmask == 0 && v.gateway == 0);
        CHECK(v.dns0 == 0 && v.dns1 == 0);
        CHECK(v.dhcp_state == DHCP_STATE_OFF);
        serve();
        CHECK(srv.discovers == discovers);
        CHECK(observe().reading == ZN_STATION_NO_ADDRESS);
        CHECK(!(snap.valid & (ZN_LINK_HAS_ADDRESS | ZN_LINK_HAS_DNS)));
        CHECK(snap.dhcp == ZN_LINK_DHCP_OFF);
    }
    CHECK(epoch == 3);

    /* Retry once a PCB is free: the client starts and a lease follows. */
    free_pcbs(hogs);
    CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_OK);
    CLEAN();
    CHECK(lwip_view().dhcp_state != DHCP_STATE_OFF);
    serve();
    CHECK(srv.discovers == discovers + 1);
    zn_station_observation_t o = observe();
    CHECK(o.reading == ZN_STATION_UP && epoch == 3);
    CHECK(get32(snap.address) == IP(10, 0, 0, 100) && get32(snap.dns) == IP(10, 0, 0, 53));
    CHECK(snap.dhcp == ZN_LINK_DHCP_CLIENT_BOUND);

    /* And then nothing more: the lease stays. */
    CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_OK);
    serve();
    CHECK(srv.discovers == discovers + 1 && srv.releases == 1);
    CHECK(observe().reading == ZN_STATION_UP && epoch == 3);
    CLEAN();
    pass();
}

static void case_no_key_or_lock_leak(void) {
    reset("lock ownership");
    zn_ipconfig_t c = make(IP(10, 0, 0, 77), 24, IP(10, 0, 0, 1), IP(10, 0, 0, 54));
    /* Radio off: still takes the lock once and releases it. */
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_OK);
    CLEAN();
    CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_OK);
    CLEAN();
    CHECK(bring_up());
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_OK);
    CLEAN();
    CHECK(zn_ipconfig_dhcp(&st) == ZN_STATUS_OK);
    CLEAN();
    c.prefix = 0;
    CHECK(zn_ipconfig_static(&st, &c) == ZN_STATUS_INVALID);
    CLEAN();
    CHECK(lock_max_depth == 1);
    pass();
}

int main(void) {
    harness_lock_enter();
    lwip_init();
    harness_lock_exit();
    case_check_rules();
    case_differential();
    case_dhcp_to_static();
    case_static_to_dhcp();
    case_same_name_stale_dns();
    case_invalid_before_disruption();
    case_static_before_join();
    case_leave_rejoin_keep_static();
    case_no_stale_up();
    case_dhcp_start_fault();
    case_no_key_or_lock_leak();
    reset("teardown");
    if (failures == 0) {
        printf("ipconfig host tests: ok\n");
        return 0;
    }
    printf("%d case(s) failed; last lock violation: %s\n", failures, last_violation);
    return 1;
}

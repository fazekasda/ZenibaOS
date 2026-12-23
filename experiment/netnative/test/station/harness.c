/* N22: the station adapter (firmware/net/station.c) on the host.
 *
 * station.c is compiled unchanged against the pinned cyw43.h and lwIP
 * headers and linked with the unmodified pinned lwIP core, DHCP client and
 * DNS included. The harness supplies three fakes:
 *
 *   lock     CYW43_THREAD_ENTER and EXIT count a depth. lwIP's
 *            LWIP_ASSERT_CORE_LOCKED and the fake cyw43_tcpip_link_status
 *            count a violation when the depth is 0; every fake cyw43_wifi_*
 *            call counts one when it is not 0, because the real calls take
 *            the lock themselves.
 *   driver   the cyw43_wifi_* calls station.c makes. cyw43_wifi_set_up adds
 *            the station netif and starts DHCP as cyw43_cb_tcpip_init does,
 *            and resets power management to CYW43_DEFAULT_PM when it powers
 *            the radio, as the driver does. Each call is logged in order.
 *            Link events (associate, drop) run under the lock, as PendSV
 *            does, and call netif_set_link_up or _down.
 *   network  an IP-layer netif whose output goes to a queue, and a DHCP
 *            server that answers DISCOVER with OFFER and REQUEST with ACK
 *            or NAK, so lwIP binds real leases.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>". The run ends
 * with "station host tests: ok" when all passed. run.sh also builds mutants
 * of station.c and requires the named case to fail each one.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "ipconfig.h"
#include "station.h"

#include "lwip/dhcp.h"
#include "lwip/dns.h"
#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/prot/dhcp.h"
#include "lwip/timeouts.h"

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
    bool silent;         /* the chip answers nothing: each command waits 2 s */
    bool dead;           /* and a power cycle does not help */
    int lose;            /* this many commands get no answer */
    int deinits;
    bool bus_held;       /* the driver's bus_data: what a release can find */
    int claims;          /* PIO and DMA sets claimed and not released */
    bool stale;          /* a failed start left its window and counters */
    int calls;
    int rssi_calls, bssid_calls; /* radio commands, past LOG_MAX too */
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

/* A command the chip does not answer blocks as the pinned driver does: up to
 * 1 s to send and 1 s for the answer. */
static bool unanswered(void) {
    if (!drv.silent && drv.lose == 0) {
        return false;
    }
    if (drv.lose > 0) {
        drv.lose--;
    }
    now_ms += 2000;
    return true;
}

/* cyw43_spi_init() claims a PIO state machine, its program and two DMA
 * channels, whether or not the chip then answers; a second claim without a
 * release leaks the first. cyw43_spi_deinit() releases what bus_data holds. */
static void bus_release(void) {
    if (drv.bus_held) {
        drv.bus_held = false;
        drv.claims--;
    }
}

/* cyw43_ensure_up(): a bus that fails to start keeps its claims. */
static bool ensure_up(void) {
    if (cyw43_poll != NULL) {
        return true;
    }
    drv.bus_held = true;
    drv.claims++;
    if (drv.power_fail || drv.stale) {
        drv.stale = true;
        return false;
    }
    drv.powered = true;
    cyw43_poll = fake_poll;
    drv.pm = CYW43_DEFAULT_PM;
    return true;
}

void harness_pin_low(int pin) {
    if (pin == CYW43_PIN_WL_REG_ON) {
        drv.powered = false;
    }
}

void cyw43_ll_deinit(cyw43_ll_t *self) {
    (void)self;
    bus_release();
}

void cyw43_ll_init(cyw43_ll_t *self, void *cb_data) {
    (void)self;
    if (cb_data == &cyw43_state) {
        drv.stale = false;
    }
}

static const char *logged(int i) {
    return i < drv.calls && i < LOG_MAX ? drv.log[i] : "";
}

/* ---- the wire ------------------------------------------------------------ */

#define WIRE_MAX 16
#define FRAME_MAX 600
static struct {
    uint8_t data[FRAME_MAX];
    uint16_t len;
} wire[WIRE_MAX];
static int wire_n;

static err_t fake_output(struct netif *n, struct pbuf *p) {
    (void)n;
    if (wire_n < WIRE_MAX && p->tot_len <= FRAME_MAX) {
        wire[wire_n].len = pbuf_copy_partial(p, wire[wire_n].data, p->tot_len, 0);
        wire_n++;
    }
    return ERR_OK;
}

static err_t fake_ip_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)dst;
    return n->linkoutput(n, p);
}

static err_t fake_netif_init(struct netif *n) {
    n->linkoutput = fake_output;
    n->output = fake_ip_output;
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
            if (!ensure_up()) {
                harness_lock_exit();
                return;
            }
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

int cyw43_wifi_leave(cyw43_t *self, int itf) {
    (void)self;
    (void)itf;
    driver_entry("leave");
    if (unanswered()) {
        return -CYW43_ETIMEDOUT;
    }
    /* The ioctl runs cyw43_ensure_up(), which powers the chip. */
    (void)ensure_up();
    drv.link = CYW43_LINK_DOWN;
    return drv.leave_ret;
}

int cyw43_wifi_get_rssi(cyw43_t *self, int32_t *rssi) {
    (void)self;
    driver_entry("rssi");
    drv.rssi_calls++;
    if (unanswered()) {
        return -CYW43_ETIMEDOUT;
    }
    if (drv.rssi_ret != 0) {
        return drv.rssi_ret;
    }
    *rssi = drv.rssi;
    return 0;
}

/* The one ioctl station.c sends itself: the signal strength, to ask whether
 * the chip answers. It brings the chip up first, as the driver does. */
int cyw43_ioctl(cyw43_t *self, uint32_t cmd, size_t len, uint8_t *buf, uint32_t iface) {
    (void)self;
    (void)iface;
    driver_entry("ioctl");
    drv.rssi_calls++;
    if (!ensure_up()) {
        return -CYW43_EIO;
    }
    if (unanswered()) {
        return -CYW43_ETIMEDOUT;
    }
    if (cmd == 0xfe && len == sizeof(drv.rssi)) {
        memcpy(buf, &drv.rssi, len);
    }
    return 0;
}

int cyw43_wifi_get_bssid(cyw43_t *self, uint8_t bssid[6]) {
    (void)self;
    driver_entry("bssid");
    drv.bssid_calls++;
    if (unanswered()) {
        return -CYW43_ETIMEDOUT;
    }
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

/* cyw43_deinit() as the pinned driver does it: it takes the lock itself,
 * stops DHCP and removes the netif, powers the chip off and resets its state. */
void cyw43_deinit(cyw43_t *self) {
    driver_entry("deinit");
    drv.deinits++;
    if (cyw43_poll == NULL) {
        return;
    }
    harness_lock_enter();
    if (self->itf_state & (1u << CYW43_ITF_STA)) {
        struct netif *n = &self->netif[CYW43_ITF_STA];
        dhcp_release_and_stop(n);
        netif_remove(n);
    }
    self->itf_state = 0;
    cyw43_poll = NULL;
    bus_release();
    drv.powered = false;
    drv.link = CYW43_LINK_DOWN;
    drv.silent = drv.dead;
    harness_lock_exit();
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
    uint32_t server, mask, gateway, dns; /* host order */
    uint32_t offer;                      /* address to offer and ack */
    bool nak;                            /* NAK every REQUEST */
    int offers, acks, naks;
} srv;

static void set_network(int which) {
    uint32_t base = which == 1 ? 0x0a000000u : 0xc0a85800u; /* 10.0.0.0, 192.168.88.0 */
    srv.server = base | 1u;
    srv.mask = 0xffffff00u;
    srv.gateway = base | 1u;
    srv.dns = base | 53u;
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
        *o++ = 4;
        put32(o, srv.dns);
        o += 4;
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

/* Answers every DHCP message on the wire. Replies can make lwIP send the
 * next message, so it repeats until the wire stays empty. */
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
            }
        }
    }
}

static void renew(void) {
    harness_lock_enter();
    dhcp_renew(&cyw43_state.netif[CYW43_ITF_STA]);
    harness_lock_exit();
}

/* ---- case setup ---------------------------------------------------------- */

static zn_station_t st;
static zn_link_snapshot_t snap;

static const uint8_t SSID1[] = "harness-one";
static const uint8_t SSID2[] = "harness-two";
static const uint8_t KEY[] = "correct horse battery";

static zn_station_config_t config(int which) {
    zn_station_config_t c;
    memset(&c, 0, sizeof(c));
    c.ssid = which == 1 ? SSID1 : SSID2;
    c.ssid_length = sizeof(SSID1) - 1;
    c.key = KEY;
    c.key_length = sizeof(KEY) - 1;
    c.country = 0x5858; /* "XX" */
    return c;
}

static void reset(const char *name) {
    current = name;
    harness_lock_enter();
    if (cyw43_state.itf_state & (1u << CYW43_ITF_STA)) {
        struct netif *n = &cyw43_state.netif[CYW43_ITF_STA];
        dhcp_release_and_stop(n);
        netif_remove(n);
    }
    harness_lock_exit();
    memset(&cyw43_state, 0, sizeof(cyw43_state));
    memset(&drv, 0, sizeof(drv));
    cyw43_poll = NULL;
    static const uint8_t mac[6] = {0x28, 0xcd, 0xc1, 0x00, 0x00, 0x01};
    static const uint8_t bssid[6] = {0x02, 0x00, 0x00, 0xaa, 0xbb, 0xcc};
    memcpy(drv.mac, mac, 6);
    memcpy(drv.bssid, bssid, 6);
    drv.rssi = -55;
    wire_n = 0;
    memset(&srv, 0, sizeof(srv));
    set_network(1);
    lock_depth = 0;
    lock_max_depth = 0;
    violations = 0;
    rand_state = 1;
    zn_station_init(&st, &cyw43_state);
    memset(&snap, 0, sizeof(snap));
}

static zn_station_observation_t observe(void) {
    return zn_station_observe(&st, &snap);
}

static uint32_t snap_address(void) {
    return get32(snap.address);
}

static void pass(void) {
    printf("ok   %s\n", current);
}

/* Joins network `which` and brings it up with the server's lease. */
static int bring_up(int which) {
    set_network(which);
    zn_station_config_t c = config(which);
    if (zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) != 0) {
        return 0;
    }
    radio_associate();
    serve();
    return observe().reading == ZN_STATION_UP;
}

/* ---- cases ---------------------------------------------------------------- */

static void case_power_before_association(void) {
    reset("power before association");
    zn_station_config_t c = config(1);

    /* Default policy: off. set_up resets it to the driver default; the
     * adapter must apply NONE after set_up and before join. */
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    CLEAN();
    CHECK(drv.calls == 3);
    CHECK(strcmp(logged(0), "set_up") == 0);
    CHECK(strcmp(logged(1), "pm") == 0);
    CHECK(strcmp(logged(2), "join") == 0);
    CHECK(drv.pm_at_join == CYW43_NONE_PM);
    CHECK(drv.auth == CYW43_AUTH_WPA2_MIXED_PSK);
    observe();
    CLEAN();
    CHECK(snap.valid & ZN_LINK_HAS_POWER_SAVE);
    CHECK(snap.power_save == 0);

    /* Applied at once while the interface is up. */
    drv.calls = 0;
    CHECK(zn_station_set_power_save(&st, true) == 0);
    CLEAN();
    CHECK(drv.calls == 1 && strcmp(logged(0), "pm") == 0);
    CHECK(drv.pm == CYW43_AGGRESSIVE_PM);
    observe();
    CHECK(snap.power_save == 1 && (snap.valid & ZN_LINK_HAS_POWER_SAVE));

    /* Before the radio is on: no driver call, applied by the join. */
    reset("power before association");
    CHECK(zn_station_set_power_save(&st, true) == 0);
    CLEAN();
    CHECK(drv.calls == 0);
    observe();
    CHECK(snap.power_save == 1 && !(snap.valid & ZN_LINK_HAS_POWER_SAVE));
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    CLEAN();
    CHECK(drv.pm_at_join == CYW43_AGGRESSIVE_PM);

    /* A refused policy does not stop the join (V1), but is not confirmed. */
    reset("power before association");
    drv.pm_ret = -CYW43_EIO;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    CLEAN();
    CHECK(strcmp(logged(2), "join") == 0);
    CHECK(drv.pm_at_join == CYW43_DEFAULT_PM);
    observe();
    CHECK(!(snap.valid & ZN_LINK_HAS_POWER_SAVE));
    drv.pm_ret = -CYW43_EIO;
    CHECK(zn_station_set_power_save(&st, false) == -CYW43_EIO);
    CLEAN();

    /* Open network: empty key. */
    reset("power before association");
    c.key = NULL;
    c.key_length = 0;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    CHECK(drv.auth == CYW43_AUTH_OPEN && drv.key_length == 0);
    CLEAN();
    pass();
}

static void case_first_lease(void) {
    reset("first join and lease");
    zn_station_config_t c = config(1);
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    zn_station_observation_t o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_JOINING && !o.refused);
    CHECK(snap.valid & ZN_LINK_HAS_SSID);
    CHECK(snap.ssid_length == sizeof(SSID1) - 1);
    CHECK(memcmp(snap.ssid, SSID1, snap.ssid_length) == 0);
    CHECK(!(snap.valid & ZN_LINK_HAS_ADDRESS));
    CHECK(snap.dhcp == ZN_LINK_DHCP_CLIENT_PENDING);

    radio_associate();
    CHECK(wire_n == 1); /* DISCOVER */
    o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_NO_ADDRESS);

    serve();
    CHECK(srv.offers == 1 && srv.acks == 1);
    o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_UP);
    CHECK(snap_address() == srv.offer);
    CHECK(get32(snap.netmask) == srv.mask);
    CHECK(get32(snap.gateway) == srv.gateway);
    CHECK(get32(snap.dns) == srv.dns);
    CHECK(snap.rssi == -55);
    CHECK(memcmp(snap.mac, drv.mac, 6) == 0);
    CHECK(memcmp(snap.bssid, drv.bssid, 6) == 0);
    CHECK(snap.dhcp == ZN_LINK_DHCP_CLIENT_BOUND);
    CHECK(snap.valid == (ZN_LINK_HAS_MAC | ZN_LINK_HAS_SSID | ZN_LINK_HAS_BSSID |
        ZN_LINK_HAS_RSSI | ZN_LINK_HAS_ADDRESS | ZN_LINK_HAS_GATEWAY |
        ZN_LINK_HAS_DNS | ZN_LINK_HAS_POWER_SAVE));
    CHECK(snap.channel == 0);

    /* Fields that station.rs owns are left alone. */
    snap.interface_epoch = 7;
    snap.sequence = 9;
    snap.mode = ZN_LINK_MODE_STATION;
    snap.phase = ZN_LINK_PHASE_UP;
    snap.cause = ZN_LINK_CAUSE_REQUESTED;
    o = observe();
    CHECK(snap.interface_epoch == 7 && snap.sequence == 9);
    CHECK(snap.mode == ZN_LINK_MODE_STATION && snap.phase == ZN_LINK_PHASE_UP);
    CHECK(snap.cause == ZN_LINK_CAUSE_REQUESTED);
    CHECK(snap.reserved[0] == 0 && snap.reserved[1] == 0 && snap.reserved[2] == 0);
    CHECK(o.reading == ZN_STATION_UP);

    /* A NULL snapshot gives the reading only. */
    CHECK(zn_station_observe(&st, NULL).reading == ZN_STATION_UP);
    CLEAN();
    pass();
}

static void case_stale_got_ip(void) {
    reset("stale GOT_IP");
    CHECK(bring_up(1));
    uint32_t old = srv.offer;

    /* The driver drops the link and joins again by itself. lwIP keeps the
     * old address and reboots DHCP, so the driver reads LINK_UP. */
    radio_drop(CYW43_LINK_JOIN);
    zn_station_observation_t o = observe();
    CHECK(o.reading == ZN_STATION_JOINING);
    radio_associate();
    harness_lock_enter();
    int raw = cyw43_tcpip_link_status(&cyw43_state, CYW43_ITF_STA);
    uint32_t held = ip4_addr_get_u32(netif_ip4_addr(&cyw43_state.netif[CYW43_ITF_STA]));
    harness_lock_exit();
    CHECK(raw == CYW43_LINK_UP);
    CHECK(lwip_ntohl(held) == old);
    o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_NO_ADDRESS);
    CHECK(!(snap.valid & ZN_LINK_HAS_ADDRESS));
    CHECK(snap.dhcp == ZN_LINK_DHCP_CLIENT_PENDING);

    /* The server confirms: a fresh lease, up again. */
    serve();
    o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_UP && snap_address() == old);

    /* The same, but the server refuses the old address and offers a new one. */
    radio_drop(CYW43_LINK_JOIN);
    observe();
    radio_associate();
    srv.nak = true;
    srv.offer = old + 1;
    CHECK(observe().reading == ZN_STATION_NO_ADDRESS);
    serve(); /* NAK, then lwIP discovers; the server NAKs again */
    srv.nak = false;
    CHECK(observe().reading != ZN_STATION_UP);
    for (int i = 0; i < 20 && wire_n == 0; i++) {
        now_ms += 500;
        harness_lock_enter();
        sys_check_timeouts();
        harness_lock_exit();
    }
    serve();
    o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_UP && snap_address() == old + 1);
    pass();
}

static void case_down_edge(void) {
    reset("down edge");
    CHECK(bring_up(1));
    radio_drop(CYW43_LINK_DOWN);
    zn_station_observation_t o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_IDLE);
    CHECK(!(snap.valid & (ZN_LINK_HAS_ADDRESS | ZN_LINK_HAS_RSSI | ZN_LINK_HAS_BSSID |
        ZN_LINK_HAS_GATEWAY | ZN_LINK_HAS_DNS)));
    CHECK(snap_address() == 0 && snap.rssi == 0);
    CHECK(snap.valid & ZN_LINK_HAS_SSID); /* still joined: the driver retries */

    /* Each failure reading the driver can give. */
    static const struct {
        int link;
        int8_t reading;
    } map[] = {
        {CYW43_LINK_DOWN, ZN_STATION_IDLE},
        {CYW43_LINK_JOIN, ZN_STATION_JOINING},
        {CYW43_LINK_FAIL, ZN_STATION_FAILED},
        {CYW43_LINK_NONET, ZN_STATION_NOT_FOUND},
        {CYW43_LINK_BADAUTH, ZN_STATION_REJECTED},
        {7, ZN_STATION_FAILED},
        {-9, ZN_STATION_FAILED},
    };
    for (size_t i = 0; i < sizeof(map) / sizeof(map[0]); i++) {
        drv.link = map[i].link;
        CHECK(observe().reading == map[i].reading);
        CLEAN();
    }

    /* After the down edge the same address is up again, with no extra
     * not-up observation. */
    drv.link = CYW43_LINK_JOIN;
    radio_associate();
    serve();
    CHECK(observe().reading == ZN_STATION_UP);
    CHECK(observe().reading == ZN_STATION_UP);
    CLEAN();
    pass();
}

static void case_fresh_lease_after_leave(void) {
    reset("fresh lease after leave");
    CHECK(bring_up(1));
    uint32_t old = srv.offer;

    /* Leave: the driver has not reported the link down yet, but the old
     * address is gone at once. */
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_LEAVE, NULL) == 0);
    CLEAN();
    zn_station_observation_t o = observe();
    CLEAN();
    CHECK(o.reading != ZN_STATION_UP);
    CHECK(!(snap.valid & (ZN_LINK_HAS_ADDRESS | ZN_LINK_HAS_SSID)));
    harness_lock_enter();
    uint32_t held = ip4_addr_get_u32(netif_ip4_addr(&cyw43_state.netif[CYW43_ITF_STA]));
    harness_lock_exit();
    CHECK(held == 0);

    /* Join the second network before the link drops. */
    set_network(2);
    zn_station_config_t c = config(2);
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    for (int i = 0; i < 3; i++) {
        o = observe();
        CHECK(o.reading != ZN_STATION_UP);
        CHECK(!(snap.valid & ZN_LINK_HAS_ADDRESS));
    }
    radio_drop(CYW43_LINK_JOIN);
    radio_associate();
    o = observe();
    CHECK(o.reading != ZN_STATION_UP);
    serve();
    o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_UP);
    CHECK(snap_address() == srv.offer && snap_address() != old);
    CHECK(memcmp(snap.ssid, SSID2, snap.ssid_length) == 0);

    /* A rejoin leaves first, so the same applies. */
    uint32_t second = srv.offer;
    set_network(1);
    c = config(1);
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == 0);
    CLEAN();
    CHECK(observe().reading != ZN_STATION_UP);
    radio_drop(CYW43_LINK_JOIN);
    radio_associate();
    serve();
    o = observe();
    CHECK(o.reading == ZN_STATION_UP && snap_address() == srv.offer && srv.offer != second);
    CLEAN();
    pass();
}

static void case_changed_address(void) {
    reset("changed address");
    CHECK(bring_up(1));
    uint32_t old = srv.offer;

    /* A renewal with the same address stays up. */
    renew();
    serve();
    CHECK(observe().reading == ZN_STATION_UP);
    CHECK(snap_address() == old);

    /* A renewal that changes the address while the link stays up: one
     * observation is not up, then up with the new address. */
    srv.offer = old + 7;
    renew();
    serve();
    zn_station_observation_t o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_NO_ADDRESS);
    CHECK(!(snap.valid & ZN_LINK_HAS_ADDRESS));
    o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_UP && snap_address() == old + 7);
    CHECK(observe().reading == ZN_STATION_UP);
    pass();
}

/* N88: a publish reads the snapshot and consumes nothing, so the NO_ADDRESS
 * step of a changed address is still there for the next observation. */
static void case_snapshot_keeps_step(void) {
    reset("snapshot keeps the address step");
    CHECK(bring_up(1));
    uint32_t old = srv.offer;
    srv.offer = old + 7;
    renew();
    serve();
    memset(&snap, 0, sizeof snap);
    zn_station_snapshot(&st, &snap);
    CLEAN();
    CHECK(!(snap.valid & ZN_LINK_HAS_ADDRESS));
    zn_station_observation_t o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_NO_ADDRESS);
    o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_UP && snap_address() == old + 7);
    pass();
}

static void case_driver_refusal(void) {
    reset("driver refusal");
    zn_station_config_t c = config(1);

    drv.join_ret = -CYW43_EIO;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == -CYW43_EIO);
    CLEAN();
    zn_station_observation_t o = observe();
    CHECK(o.refused);
    CHECK(!(snap.valid & ZN_LINK_HAS_SSID));
    CHECK(!observe().refused); /* reported once */

    /* A refused rejoin: the leave runs, the join is refused. */
    drv.join_ret = -CYW43_EPERM;
    drv.calls = 0;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == -CYW43_EPERM);
    CLEAN();
    CHECK(strcmp(logged(0), "leave") == 0);
    CHECK(observe().refused);

    /* A positive code is still a refusal. */
    drv.join_ret = 3;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == -3);
    CHECK(observe().refused);

    /* A refusal then a join that runs: nothing is reported. */
    drv.join_ret = -CYW43_EIO;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) != 0);
    drv.join_ret = 0;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    CHECK(!observe().refused);

    /* The radio does not power up: refused, and join is never called. */
    reset("driver refusal");
    drv.power_fail = true;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == -CYW43_EPERM);
    CLEAN();
    CHECK(drv.calls == 1 && strcmp(logged(0), "set_up") == 0);
    o = observe();
    CHECK(o.refused && !(snap.valid & ZN_LINK_HAS_MAC));

    /* Invalid configurations are refused before any driver call. */
    reset("driver refusal");
    static uint8_t long_ssid[33];
    static uint8_t long_key[65];
    zn_station_config_t bad[5];
    for (int i = 0; i < 5; i++) {
        bad[i] = c;
    }
    bad[0].ssid_length = 0;
    bad[1].ssid = long_ssid;
    bad[1].ssid_length = 33;
    bad[2].key = long_key;
    bad[2].key_length = 65;
    bad[3].ssid = NULL;
    bad[4].key = NULL;
    for (int i = 0; i < 5; i++) {
        CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &bad[i]) == -CYW43_EINVAL);
        CHECK(observe().refused);
    }
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, NULL) == -CYW43_EINVAL);
    CHECK(drv.calls == 0);
    CLEAN();

    /* The boundaries are accepted: 32-byte SSID, 64-byte key. */
    zn_station_config_t edge = c;
    edge.ssid = long_ssid;
    edge.ssid_length = 32;
    edge.key = long_key;
    edge.key_length = 64;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &edge) == 0);
    o = observe();
    CHECK(!o.refused && snap.ssid_length == 32);

    /* A failed leave is not an error (V1 ignores it). */
    drv.leave_ret = -CYW43_EIO;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_LEAVE, NULL) == 0);
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_NONE, NULL) == 0);
    CHECK(zn_station_run(&st, 99, NULL) == 0);
    CLEAN();
    pass();
}

static void case_leave_with_driver_down(void) {
    reset("leave with the driver down");
    zn_station_config_t c = config(1);

    /* Nothing powered the radio yet: a leave clears the adapter's view and
     * never calls the driver, whose ioctl would power the chip first. */
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_LEAVE, NULL) == 0);
    CLEAN();
    CHECK(drv.calls == 0);
    CHECK(!drv.powered && cyw43_poll == NULL);
    zn_station_observation_t o = observe();
    CHECK(o.reading == ZN_STATION_IDLE && !o.refused);
    CHECK(!(snap.valid & ZN_LINK_HAS_SSID));

    /* Joined, then the driver went down (cyw43_deinit): the leave forgets
     * the network without powering the chip again. */
    CHECK(bring_up(1));
    harness_lock_enter();
    struct netif *n = &cyw43_state.netif[CYW43_ITF_STA];
    dhcp_release_and_stop(n);
    netif_remove(n);
    harness_lock_exit();
    cyw43_state.itf_state = 0;
    cyw43_poll = NULL;
    drv.powered = false;
    drv.link = CYW43_LINK_DOWN;
    drv.calls = 0;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_LEAVE, NULL) == 0);
    CLEAN();
    CHECK(drv.calls == 0);
    CHECK(!drv.powered && cyw43_poll == NULL);
    o = observe();
    CHECK(o.reading == ZN_STATION_IDLE);
    CHECK(!(snap.valid & ZN_LINK_HAS_SSID) && snap.ssid_length == 0);

    /* A rejoin with the driver down powers it through set_up only. */
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == 0);
    CLEAN();
    CHECK(strcmp(logged(0), "set_up") == 0);
    for (int i = 0; i < drv.calls && i < LOG_MAX; i++) {
        CHECK(strcmp(logged(i), "leave") != 0);
    }

    /* With the driver up the leave reaches it. */
    drv.calls = 0;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_LEAVE, NULL) == 0);
    CHECK(strcmp(logged(0), "leave") == 0);
    CLEAN();
    pass();
}

static void case_rssi_failure(void) {
    reset("rssi failure");
    CHECK(bring_up(1));
    drv.rssi_ret = -CYW43_EIO;
    drv.rssi = -40;
    now_ms += 1000;
    zn_station_observation_t o = observe();
    CLEAN();
    CHECK(o.reading == ZN_STATION_UP);
    CHECK(!(snap.valid & ZN_LINK_HAS_RSSI) && snap.rssi == 0);
    CHECK(snap.valid & ZN_LINK_HAS_ADDRESS);

    drv.rssi_ret = 0;
    drv.rssi = -200000; /* does not fit int16 */
    now_ms += 1000;
    observe();
    CHECK(!(snap.valid & ZN_LINK_HAS_RSSI) && snap.rssi == 0);
    drv.rssi = INT16_MIN;
    now_ms += 1000;
    observe();
    CHECK((snap.valid & ZN_LINK_HAS_RSSI) && snap.rssi == INT16_MIN);
    drv.rssi = -71;
    now_ms += 1000;
    observe();
    CHECK((snap.valid & ZN_LINK_HAS_RSSI) && snap.rssi == -71);

    drv.bssid_ret = -CYW43_EIO;
    now_ms += 10000;
    observe();
    CHECK(!(snap.valid & ZN_LINK_HAS_BSSID));
    CHECK(snap.bssid[0] == 0 && snap.bssid[5] == 0);
    CLEAN();
    pass();
}

/* One pass of the service loop, about every 5 ms. */
static zn_station_observation_t pass_later(uint32_t ms) {
    now_ms += ms;
    return observe();
}

static const uint32_t LINK_READINGS = ZN_LINK_HAS_RSSI | ZN_LINK_HAS_BSSID;

static void case_radio_command_rate(void) {
    reset("radio command rate");
    CHECK(bring_up(1));
    /* The observation that found the link up read both. */
    CHECK(drv.rssi_calls == 1 && drv.bssid_calls == 1);
    drv.rssi_calls = drv.bssid_calls = 0;
    for (int i = 0; i < 1000; i++) {
        CHECK(pass_later(5).reading == ZN_STATION_UP);
        CHECK((snap.valid & LINK_READINGS) == LINK_READINGS && snap.rssi == -55);
        CHECK(memcmp(snap.bssid, drv.bssid, 6) == 0);
    }
    /* 5 s: the signal once a second, the BSSID not yet again. */
    CHECK(drv.rssi_calls == 5 && drv.bssid_calls == 0);

    /* A failed read is not repeated on every pass either. */
    drv.rssi_ret = -CYW43_EPERM;
    drv.bssid_ret = -CYW43_EPERM;
    drv.rssi_calls = drv.bssid_calls = 0;
    for (int i = 0; i < 4000; i++) {
        pass_later(5);
    }
    CHECK(drv.rssi_calls == 20 && drv.bssid_calls <= 2 && drv.bssid_calls >= 1);
    CHECK((snap.valid & LINK_READINGS) == 0 && snap.rssi == 0);
    CHECK(snap.bssid[0] == 0 && snap.bssid[5] == 0);
    CLEAN();
    pass();
}

static void case_radio_readings_follow(void) {
    reset("radio readings follow");
    CHECK(bring_up(1));
    drv.rssi = -40;
    pass_later(995);
    CHECK(snap.rssi == -55); /* not due yet */
    pass_later(5);
    CHECK(snap.rssi == -40);

    /* A rejoin reads the new access point at once. */
    static const uint8_t second[6] = {0x02, 0x00, 0x00, 0x11, 0x22, 0x33};
    memcpy(drv.bssid, second, 6);
    zn_station_config_t c = config(1);
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == 0);
    radio_associate();
    serve();
    CHECK(pass_later(5).reading == ZN_STATION_UP);
    CHECK(memcmp(snap.bssid, second, 6) == 0);

    /* So does a join without a leave, while the link still reads up. */
    static const uint8_t other[6] = {0x02, 0x00, 0x00, 0x21, 0x43, 0x65};
    memcpy(drv.bssid, other, 6);
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    CHECK(pass_later(5).reading == ZN_STATION_UP);
    CHECK(memcmp(snap.bssid, other, 6) == 0);

    /* So does a link that the driver lost and found again. */
    static const uint8_t third[6] = {0x02, 0x00, 0x00, 0x44, 0x55, 0x66};
    memcpy(drv.bssid, third, 6);
    radio_drop(CYW43_LINK_JOIN);
    CHECK(pass_later(5).reading != ZN_STATION_UP);
    radio_associate();
    serve();
    CHECK(pass_later(5).reading == ZN_STATION_UP);
    CHECK(memcmp(snap.bssid, third, 6) == 0);

    /* Roaming keeps the link up: the driver reports no event, so the BSSID is
     * asked for again after at most 10 s. */
    static const uint8_t fourth[6] = {0x02, 0x00, 0x00, 0x77, 0x88, 0x99};
    memcpy(drv.bssid, fourth, 6);
    drv.bssid_calls = 0;
    for (int i = 0; i < 2000; i++) {
        CHECK(pass_later(5).reading == ZN_STATION_UP);
    }
    CHECK(memcmp(snap.bssid, fourth, 6) == 0 && drv.bssid_calls == 1);

    /* A leave drops the readings. With a static address the netif stays up
     * until the driver's link event, so an observation in between must not
     * carry the old network's BSSID or signal. */
    zn_ipconfig_t ip = {ZN_IPCONFIG_HAS_ALL, 24, {10, 0, 0, 9}, {10, 0, 0, 1}, {10, 0, 0, 53}};
    CHECK(zn_ipconfig_static(&st, &ip) == ZN_STATUS_OK);
    pass_later(5); /* one observation that is down for the changed address */
    CHECK(pass_later(5).reading == ZN_STATION_UP);
    CHECK(snap.valid & LINK_READINGS);
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_LEAVE, NULL) == 0);
    drv.rssi_ret = -CYW43_EIO;
    drv.bssid_ret = -CYW43_EIO;
    CHECK(pass_later(5).reading == ZN_STATION_UP);
    static const uint8_t none[6];
    CHECK(!(snap.valid & LINK_READINGS));
    CHECK(snap.rssi == 0 && memcmp(snap.bssid, none, 6) == 0);
    CLEAN();
    pass();
}

static void case_lock_ownership(void) {
    reset("lock ownership");
    zn_station_config_t c = config(1);
    /* Every entry point, on success and failure paths. */
    CHECK(zn_station_set_power_save(&st, true) == 0);
    CLEAN();
    observe();
    CLEAN();
    CHECK(bring_up(1));
    CLEAN();
    drv.rssi_ret = -1;
    drv.bssid_ret = -1;
    observe();
    CLEAN();
    CHECK(zn_station_set_power_save(&st, false) == 0);
    CLEAN();
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == 0);
    CLEAN();
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_LEAVE, NULL) == 0);
    CLEAN();
    drv.join_ret = -1;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) != 0);
    CLEAN();
    c.ssid_length = 0;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) != 0);
    CLEAN();
    CHECK(lock_max_depth == 1);
    reset("lock ownership");
    c = config(1);
    drv.power_fail = true;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) != 0);
    CLEAN();
    /* The adapter takes the lock one level deep and never nests it. */
    CHECK(lock_max_depth == 1);

    /* The fakes catch both kinds of misuse. */
    harness_lock_enter();
    cyw43_wifi_pm(&cyw43_state, CYW43_NONE_PM);
    harness_lock_exit();
    CHECK(violations == 1);
    cyw43_tcpip_link_status(&cyw43_state, CYW43_ITF_STA);
    CHECK(violations == 2);
    violations = 0;
    pass();
}

static void case_channel_and_bssid(void) {
    reset("channel and bssid");
    static const uint8_t ap[6] = {0x02, 0x11, 0x22, 0x33, 0x44, 0x55};
    zn_station_config_t c = config(1);

    /* Ordinary join: no BSSID, any channel. */
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    CHECK(!drv.has_bssid && drv.channel == CYW43_CHANNEL_NONE);

    /* BSSID with the default channel: still CYW43_CHANNEL_NONE, never 0. */
    c.bssid = ap;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    CHECK(drv.has_bssid && memcmp(drv.join_bssid, ap, 6) == 0);
    CHECK(drv.channel == CYW43_CHANNEL_NONE);

    /* BSSID with an explicit channel, by join and by rejoin. */
    c.channel = 6;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    CHECK(drv.has_bssid && drv.channel == 6);
    c.channel = 0;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == 0);
    CHECK(drv.has_bssid && drv.channel == CYW43_CHANNEL_NONE);
    c.channel = 13;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == 0);
    CHECK(drv.has_bssid && memcmp(drv.join_bssid, ap, 6) == 0 && drv.channel == 13);

    /* An explicit channel without a BSSID is passed as is. */
    c.bssid = NULL;
    c.channel = 1;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    CHECK(!drv.has_bssid && drv.channel == 1);
    CLEAN();
    pass();
}

static void case_no_key_copy(void) {
    reset("no key copy");
    CHECK(bring_up(1));
    const uint8_t *p = (const uint8_t *)&st;
    for (size_t i = 0; i + 4 <= sizeof(st); i++) {
        CHECK(memcmp(p + i, KEY, 4) != 0);
    }
    const uint8_t *s = (const uint8_t *)&snap;
    for (size_t i = 0; i + 4 <= sizeof(snap); i++) {
        CHECK(memcmp(s + i, KEY, 4) != 0);
    }
    pass();
}

/* The service loop for `ms` or until the radio is silent. Returns the time
 * it took, or 0 when the radio stayed in use. */
static uint32_t until_silent(uint32_t ms) {
    uint32_t start = now_ms;
    while (now_ms - start < ms) {
        now_ms += 5;
        observe();
        if (zn_station_silent(&st)) {
            return now_ms - start;
        }
    }
    return 0;
}

static void case_silent_found(void) {
    reset("silent radio found");
    CHECK(bring_up(1));
    drv.silent = true;
    drv.rssi_calls = drv.bssid_calls = 0;
    uint32_t took = until_silent(20000);
    CHECK(took != 0 && took <= 10000);
    CHECK(drv.rssi_calls == 3 && drv.bssid_calls == 0);
    CLEAN();
    pass();
}

static void case_answered_resets(void) {
    reset("answered commands reset");
    CHECK(bring_up(1));
    for (int i = 0; i < 10; i++) {
        drv.lose = 2;
        CHECK(until_silent(8000) == 0 && drv.lose == 0);
    }
    /* A command the driver never sent says nothing either way. */
    drv.lose = 2;
    CHECK(until_silent(5000) == 0);
    drv.rssi_ret = -CYW43_EPERM;
    CHECK(until_silent(20000) == 0);
    CLEAN();
    pass();
}

static void case_link_failures(void) {
    static const int links[] = {CYW43_LINK_BADAUTH, CYW43_LINK_NONET, CYW43_LINK_FAIL, CYW43_LINK_DOWN};
    reset("link failures do not restart");
    CHECK(bring_up(1));
    for (int i = 0; i < 4; i++) {
        radio_drop(links[i]);
        CHECK(until_silent(40000) == 0);
        zn_station_config_t c = config(1);
        CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == 0);
        CHECK(until_silent(40000) == 0);
        drv.join_ret = -CYW43_EPERM;
        CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) != 0);
        CHECK(until_silent(1000) == 0);
        drv.join_ret = 0;
    }
    CHECK(drv.deinits == 0);
    CLEAN();
    pass();
}

static void case_silent_without_link(void) {
    reset("silent radio without a link");
    zn_station_config_t c = config(1);
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == 0);
    drv.silent = true;
    CHECK(until_silent(20000) == 0); /* no command, nothing to learn */
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_LEAVE, NULL) == 0);
    uint32_t took = until_silent(20000);
    CHECK(took != 0 && took <= 8000);
    CLEAN();
    pass();
}

static void case_join_asks_first(void) {
    reset("join asks a silent radio first");
    CHECK(bring_up(1));
    drv.silent = true;
    zn_station_config_t c = config(1);
    drv.calls = 0;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == -CYW43_ETIMEDOUT);
    CHECK(strcmp(logged(0), "leave") == 0 && strcmp(logged(1), "ioctl") == 0);
    CHECK(drv.calls == 2);
    CHECK(observe().refused);
    CLEAN();
    pass();
}

static int netifs(void) {
    int n = 0;
    struct netif *i;
    NETIF_FOREACH(i) {
        n++;
    }
    return n;
}

static void case_restart(void) {
    reset("restart the radio");
    zn_station_config_t c = config(1);
    CHECK(bring_up(1));
    int before = netifs();
    for (int i = 0; i < 50; i++) {
        drv.silent = true;
        CHECK(until_silent(20000) != 0);
        /* Nothing goes to the chip that does not answer. */
        wire_n = 0;
        zn_station_mute(&st);
        zn_station_power_off(&st);
        CHECK(wire_n == 0 && !drv.powered && cyw43_poll == NULL);
        CHECK(netifs() == before - 1);
        CHECK(!zn_station_silent(&st));
        zn_station_observation_t o = observe();
        CHECK(o.reading == ZN_STATION_IDLE && !(snap.valid & ZN_LINK_HAS_SSID));
        CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == 0);
        CHECK(drv.powered && drv.pm_at_join == CYW43_NONE_PM);
        radio_associate();
        serve();
        CHECK(observe().reading == ZN_STATION_UP);
        CHECK(netifs() == before);
    }
    CHECK(drv.deinits == 50);
    CLEAN();
    pass();
}

static void case_silent_for_good(void) {
    /* Two ways to stay dead: the firmware loads and answers nothing, or the
     * bus does not start at all. */
    for (int dead_bus = 0; dead_bus < 2; dead_bus++) {
        reset("silent for good");
        CHECK(bring_up(1));
        CHECK(drv.claims == 1);
        drv.silent = drv.dead = true;
        CHECK(until_silent(20000) != 0);
        zn_station_mute(&st);
        zn_station_power_off(&st);
        CHECK(drv.claims == 0 && !drv.powered);
        drv.power_fail = dead_bus != 0;
        zn_station_config_t c = config(1);
        /* Each retry of a chip that stays dead costs one command and no join,
         * and leaves nothing claimed. */
        for (int i = 0; i < 20; i++) {
            drv.calls = 0;
            CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) != 0);
            CHECK(drv.claims == 0 && !drv.powered && cyw43_poll == NULL);
            for (int j = 0; j < drv.calls; j++) {
                CHECK(strcmp(logged(j), "join") != 0 && strcmp(logged(j), "pm") != 0);
                CHECK(strcmp(logged(j), "set_up") != 0);
            }
            (void)until_silent(8000);
            zn_station_mute(&st);
            zn_station_power_off(&st);
            CHECK(drv.claims == 0);
        }
        /* The chip comes back. */
        drv.silent = drv.dead = drv.power_fail = false;
        CHECK(zn_station_run(&st, ZN_STATION_ACTION_REJOIN, &c) == 0);
        CHECK(drv.claims == 1 && drv.powered);
        radio_associate();
        serve();
        CHECK(observe().reading == ZN_STATION_UP);
        CLEAN();
    }
    /* A radio not yet known to be silent, whose bus does not start. */
    reset("silent for good");
    zn_station_config_t c = config(1);
    drv.power_fail = true;
    CHECK(zn_station_run(&st, ZN_STATION_ACTION_JOIN, &c) == -CYW43_EPERM);
    CHECK(drv.claims == 0 && !drv.powered && st.suspect);
    CLEAN();
    pass();
}

static void case_access_point(void) {
    reset("access point");
    CHECK(bring_up(1));
    drv.silent = true;
    cyw43_state.itf_state |= 1u << CYW43_ITF_AP;
    CHECK(until_silent(30000) == 0);
    cyw43_state.itf_state &= ~(1u << CYW43_ITF_AP);
    CHECK(until_silent(20000) != 0);
    CLEAN();
    pass();
}

int main(void) {
    harness_lock_enter();
    lwip_init();
    harness_lock_exit();
    case_power_before_association();
    case_first_lease();
    case_stale_got_ip();
    case_down_edge();
    case_fresh_lease_after_leave();
    case_changed_address();
    case_snapshot_keeps_step();
    case_driver_refusal();
    case_leave_with_driver_down();
    case_rssi_failure();
    case_radio_command_rate();
    case_radio_readings_follow();
    case_lock_ownership();
    case_channel_and_bssid();
    case_no_key_copy();
    case_silent_found();
    case_answered_resets();
    case_link_failures();
    case_silent_without_link();
    case_join_asks_first();
    case_restart();
    case_silent_for_good();
    case_access_point();
    reset("teardown");
    if (failures == 0) {
        printf("station host tests: ok\n");
        return 0;
    }
    printf("%d case(s) failed; last lock violation: %s\n", failures, last_violation);
    return 1;
}

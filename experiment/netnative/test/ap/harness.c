/* N49: the access point adapter (firmware/net/ap.c) on the host.
 *
 * ap.c is compiled unchanged against the pinned cyw43.h and lwIP headers
 * and linked with the unmodified pinned lwIP core. The cyw43_wifi_ap_set_*
 * setters are the driver's own inline functions. The harness fakes the
 * out-of-line driver calls ap.c makes, following cyw43_ctrl.c, cyw43_ll.c
 * and cyw43_lwip.c of the pinned driver:
 *
 *   cyw43_wifi_set_up(AP, true)   powers the radio if no interface is up,
 *       runs ap_init (skipped while the BSS is up; skipped silently for a
 *       non-open key over 64 bytes), adds the netif at
 *       CYW43_DEFAULT_IP_AP_ADDRESS/CYW43_DEFAULT_IP_MASK, sets the
 *       interface bit and raises the BSS. Returns nothing.
 *   cyw43_wifi_set_up(AP, false)  lowers the BSS, removes the netif and
 *       clears the bit; the radio stays powered and cyw43_t keeps the key.
 *   cyw43_wifi_ap_get_max_stas, _get_stas   leave the count untouched with
 *       the radio off, set it to 0 on an ioctl error.
 *
 * The fakes record what the radio would broadcast at the moment the BSS
 * goes up. Faults: the radio does not power, the bit is not set, the netif
 * gets another address, the bit survives a stop, the limit read fails.
 *
 * Lock: CYW43_THREAD_ENTER/EXIT count a depth; lwIP's core-locked assert
 * counts a violation without it, and every fake driver call counts one
 * with it, because the real calls take the lock themselves.
 *
 * Each case prints "ok   <name>" or "FAIL <name>: <reason>". The run ends
 * with "ap host tests: ok".
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "ap.h"

#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/netif.h"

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

u32_t sys_now(void) {
    return 0;
}

unsigned int harness_rand(void) {
    return 4;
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

#define CLEAN() CHECK(lock_depth == 0 && violations == 0 && lock_max_depth <= 1)

/* ---- fake CYW43 driver --------------------------------------------------- */

cyw43_t cyw43_state;

typedef struct {
    bool set;
    uint32_t auth;
    uint8_t ssid_len, key_len, channel;
    uint8_t ssid[32], key[64];
} radio_cfg_t;

static struct {
    bool power_fail;   /* ensure_up fails: the chip does not power */
    bool netif_down;   /* the netif is added but not set up */
    bool powered;      /* the chip is powered */
    int power_attempts;
    bool wrong_address;/* the netif comes up at 192.168.4.2 */
    bool stuck;        /* set_up(false) leaves the bit and netif */
    bool max_fail;     /* maxassoc ioctl fails: count 0 */
    bool max_untouched;/* the count is left untouched */
    bool bss_up;
    int ups, downs, calls;
    radio_cfg_t radio; /* what ap_init gave the radio */
    radio_cfg_t at_up; /* what the radio had when the BSS went up */
    int maxassoc, connected;
    uint8_t macs[8][6];
    uint8_t mac[6];
} drv;

static void driver_entry(void) {
    if (lock_depth != 0) {
        violations++;
        last_violation = "driver called with the port lock held";
    }
    drv.calls++;
}

static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)p;
    (void)dst;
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

static void fake_ap_init(cyw43_t *self) {
    if (drv.bss_up) {
        return; /* "already up": the old settings stay */
    }
    if (self->ap_auth != CYW43_AUTH_OPEN && self->ap_key_len > 64) {
        return; /* -CYW43_EINVAL, dropped by set_up */
    }
    radio_cfg_t *r = &drv.radio;
    memset(r, 0, sizeof(*r));
    r->set = true;
    r->auth = self->ap_auth;
    r->ssid_len = self->ap_ssid_len;
    memcpy(r->ssid, self->ap_ssid, self->ap_ssid_len);
    r->channel = self->ap_channel;
    if (self->ap_auth != CYW43_AUTH_OPEN) {
        r->key_len = self->ap_key_len;
        memcpy(r->key, self->ap_key, self->ap_key_len);
    }
}

/* cyw43_ensure_up: powers the chip if it is off. Every power attempt is
 * counted, so a stop that wakes an idle radio shows. */
static bool fake_ensure_up(void) {
    if (drv.powered) {
        return true;
    }
    drv.power_attempts++;
    if (drv.power_fail) {
        return false;
    }
    drv.powered = true;
    return true;
}

void cyw43_wifi_set_up(cyw43_t *self, int itf, bool up, uint32_t country) {
    (void)country;
    driver_entry();
    harness_lock_enter();
    struct netif *n = &self->netif[itf];
    if (up) {
        drv.ups++;
        /* cyw43_wifi_on runs ensure_up when no interface is up. */
        if (self->itf_state == 0 && !fake_ensure_up()) {
            harness_lock_exit();
            return;
        }
        if (itf == CYW43_ITF_AP && fake_ensure_up()) {
            fake_ap_init(self);
        }
        if ((self->itf_state & (1u << itf)) == 0) {
            ip4_addr_t addr, mask, gw;
            uint32_t a = drv.wrong_address ? 0xC0A80402u : CYW43_DEFAULT_IP_AP_ADDRESS;
            ip4_addr_set_u32(&addr, PP_HTONL(a));
            ip4_addr_set_u32(&mask, PP_HTONL(CYW43_DEFAULT_IP_MASK));
            ip4_addr_set_u32(&gw, PP_HTONL(CYW43_DEFAULT_IP_AP_GATEWAY));
            netif_add(n, &addr, &mask, &gw, self, fake_netif_init, ip4_input);
            if (!drv.netif_down) {
                netif_set_up(n);
            }
            self->itf_state |= 1u << itf;
        }
        if (itf == CYW43_ITF_AP && fake_ensure_up()) {
            drv.bss_up = true;
            drv.at_up = drv.radio;
        }
    } else {
        drv.downs++;
        /* cyw43_wifi_ap_set_up(false) runs ensure_up first, even with the
         * radio off (cyw43_ctrl.c:576, 701). */
        if (itf == CYW43_ITF_AP && fake_ensure_up()) {
            drv.bss_up = false;
        }
        if ((self->itf_state & (1u << itf)) && !drv.stuck) {
            netif_remove(n);
            self->itf_state &= ~(1u << itf);
        }
    }
    harness_lock_exit();
}

void cyw43_wifi_ap_get_stas(cyw43_t *self, int *num_stas, uint8_t *macs) {
    driver_entry();
    harness_lock_enter();
    if (self->itf_state == 0 || drv.max_untouched) {
        harness_lock_exit();
        return;
    }
    if (drv.max_fail) {
        *num_stas = 0;
        harness_lock_exit();
        return;
    }
    int max = drv.maxassoc;
    if (macs == NULL) {
        *num_stas = max;
        harness_lock_exit();
        return;
    }
    if (*num_stas < max) {
        max = *num_stas;
    }
    int n = drv.connected < max ? drv.connected : max;
    memcpy(macs, drv.macs, (size_t)n * 6u);
    *num_stas = n;
    harness_lock_exit();
}

void cyw43_wifi_ap_get_max_stas(cyw43_t *self, int *max_stas) {
    cyw43_wifi_ap_get_stas(self, max_stas, NULL);
}

int cyw43_wifi_get_mac(cyw43_t *self, int itf, uint8_t mac[6]) {
    (void)self;
    (void)itf;
    memcpy(mac, drv.mac, 6);
    return 0;
}

/* ---- fixtures ------------------------------------------------------------ */

static zn_ap_t ap;
static zn_link_snapshot_t snap;

static const uint8_t SSID[] = "Tufty";
static const uint8_t SSID2[] = "Tufty-two";
static const uint8_t KEY[] = "walk-up-secret";
static const uint8_t BOOT_KEY[] = "picoW123";

static zn_ap_config_t open_config(void) {
    zn_ap_config_t c = { SSID, 5, NULL, 0, 6, 0 };
    return c;
}

static zn_ap_config_t key_config(const uint8_t *key, size_t len) {
    zn_ap_config_t c = { SSID, 5, key, len, 6, 0 };
    return c;
}

static void reset(const char *name) {
    current = name;
    harness_lock_enter();
    for (int itf = 0; itf < 2; itf++) {
        struct netif *it;
        NETIF_FOREACH(it) {
            if (it == &cyw43_state.netif[itf]) {
                netif_remove(it);
                break;
            }
        }
    }
    harness_lock_exit();
    memset(&cyw43_state, 0, sizeof(cyw43_state));
    memset(&drv, 0, sizeof(drv));
    /* The state the RP2 port leaves at boot (ports/rp2/main.c), and the
     * cyw43_init default channel. */
    cyw43_state.ap_channel = 3;
    cyw43_wifi_ap_set_auth(&cyw43_state, CYW43_AUTH_WPA2_AES_PSK);
    cyw43_wifi_ap_set_password(&cyw43_state, 8, BOOT_KEY);
    static const uint8_t mac[6] = {0x2a, 0xcd, 0xc1, 0x00, 0x00, 0x02};
    memcpy(drv.mac, mac, 6);
    drv.maxassoc = 4;
    lock_depth = 0;
    lock_max_depth = 0;
    violations = 0;
    zn_ap_init(&ap, &cyw43_state);
    memset(&snap, 0, sizeof(snap));
}

static void pass(void) {
    printf("ok   %s\n", current);
}

static bool all_zero(const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) {
        if (p[i] != 0) {
            return false;
        }
    }
    return true;
}

static bool ap_bit(void) {
    return (cyw43_state.itf_state >> CYW43_ITF_AP) & 1u;
}

static bool ap_netif_listed(void) {
    struct netif *it;
    NETIF_FOREACH(it) {
        if (it == &cyw43_state.netif[CYW43_ITF_AP]) {
            return true;
        }
    }
    return false;
}

/* ---- cases --------------------------------------------------------------- */

/* Omitting the password opens the access point, over the boot WPA2 key. */
static void case_open_by_omission(void) {
    reset("open by omission");
    zn_ap_config_t c = open_config();
    CHECK(zn_ap_check(&c) == ZN_AP_OK);
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
    CHECK(drv.ups == 1 && drv.at_up.set);
    CHECK(drv.at_up.auth == CYW43_AUTH_OPEN);
    CHECK(drv.at_up.key_len == 0);
    CHECK(drv.at_up.ssid_len == 5 && memcmp(drv.at_up.ssid, SSID, 5) == 0);
    CHECK(drv.at_up.channel == 6);
    CHECK(cyw43_state.ap_key_len == 0);
    CHECK(all_zero(cyw43_state.ap_key, sizeof(cyw43_state.ap_key)));
    CLEAN();
    pass();
}

/* A valid supplied password selects WPA2 with exactly that key. */
static void case_protected_mode(void) {
    static const uint8_t k8[] = "12345678";
    uint8_t k63[63];
    for (int i = 0; i < 63; i++) {
        k63[i] = (uint8_t)(0x20 + (i * 7) % 95);
    }
    const uint8_t *keys[] = { k8, k63, KEY };
    size_t lens[] = { 8, 63, sizeof(KEY) - 1 };
    for (int i = 0; i < 3; i++) {
        reset("protected mode");
        zn_ap_config_t c = key_config(keys[i], lens[i]);
        CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
        CHECK(drv.at_up.auth == CYW43_AUTH_WPA2_AES_PSK);
        CHECK(drv.at_up.key_len == lens[i]);
        CHECK(memcmp(drv.at_up.key, keys[i], lens[i]) == 0);
        CHECK(ap.protected_mode);
        CLEAN();
    }
    pass();
}

/* Every invalid supplied password, SSID or channel is refused before any
 * driver call and leaves the driver's state as it was: no downgrade. */
static void case_invalid_no_downgrade(void) {
    static const uint8_t k7[] = "1234567";
    uint8_t k64[64];
    memset(k64, 'a', 64); /* 64 hex digits: not accepted yet */
    static const uint8_t del[] = "abcdefg\x7f";
    static const uint8_t ctl[] = "abcdefg\x1f";
    static const uint8_t hi[] = "abcdefg\x80";
    static const uint8_t nul[] = "abcdefg\0";
    static const uint8_t empty[] = "";
    struct { const uint8_t *k; size_t n; } bad[] = {
        { empty, 0 }, { k7, 7 }, { k64, 64 }, { del, 8 }, { ctl, 8 },
        { hi, 8 }, { nul, 8 },
    };
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        reset("invalid key no downgrade");
        zn_ap_config_t c = key_config(bad[i].k, bad[i].n);
        CHECK(zn_ap_check(&c) == ZN_AP_INVALID);
        CHECK(zn_ap_start(&ap, &c) == ZN_AP_INVALID);
        CHECK(drv.calls == 0 && !drv.bss_up);
        CHECK(cyw43_state.ap_auth == CYW43_AUTH_WPA2_AES_PSK);
        CHECK(cyw43_state.ap_key_len == 8);
        CHECK(!ap.active && !zn_ap_observe(&ap, NULL));
        CLEAN();
    }
    uint8_t ssid33[33];
    memset(ssid33, 's', 33);
    zn_ap_config_t other[] = {
        { SSID, 0, NULL, 0, 6, 0 },
        { ssid33, 33, NULL, 0, 6, 0 },
        { NULL, 5, NULL, 0, 6, 0 },
        { SSID, 5, NULL, 0, 0, 0 },
        { SSID, 5, NULL, 0, 14, 0 },
        { SSID, 5, KEY, sizeof(KEY) - 1, 0, 0 },
    };
    for (size_t i = 0; i < sizeof(other) / sizeof(other[0]); i++) {
        reset("invalid key no downgrade");
        CHECK(zn_ap_start(&ap, &other[i]) == ZN_AP_INVALID);
        CHECK(drv.calls == 0);
    }
    reset("invalid key no downgrade");
    CHECK(zn_ap_check(NULL) == ZN_AP_INVALID);
    CHECK(zn_ap_start(&ap, NULL) == ZN_AP_INVALID && drv.calls == 0);
    /* Boundaries that are accepted. */
    zn_ap_config_t ok[] = {
        { ssid33, 32, NULL, 0, 1, 0 },
        { SSID, 1, NULL, 0, 13, 0 },
    };
    for (size_t i = 0; i < 2; i++) {
        CHECK(zn_ap_check(&ok[i]) == ZN_AP_OK);
    }
    pass();
}

/* The configuration reaches the radio before the BSS goes up. A second
 * start while up is refused, because ap_init would keep the old settings;
 * after a stop the new settings are what goes up. */
static void case_configure_before_activation(void) {
    reset("configure before activation");
    zn_ap_config_t a = key_config(KEY, sizeof(KEY) - 1);
    CHECK(zn_ap_start(&ap, &a) == ZN_AP_OK);
    zn_ap_config_t b = { SSID2, 9, NULL, 0, 11, 0 };
    int calls = drv.calls;
    CHECK(zn_ap_start(&ap, &b) == ZN_AP_BUSY);
    CHECK(drv.calls == calls);
    CHECK(cyw43_state.ap_auth == CYW43_AUTH_WPA2_AES_PSK);
    CHECK(drv.at_up.auth == CYW43_AUTH_WPA2_AES_PSK);
    CHECK(zn_ap_observe(&ap, &snap) && snap.ssid_length == 5);
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    CHECK(zn_ap_start(&ap, &b) == ZN_AP_OK);
    CHECK(drv.at_up.auth == CYW43_AUTH_OPEN && drv.at_up.key_len == 0);
    CHECK(drv.at_up.ssid_len == 9 && memcmp(drv.at_up.ssid, SSID2, 9) == 0);
    CHECK(drv.at_up.channel == 11);
    CLEAN();

    /* No station and access point at once. */
    reset("configure before activation");
    cyw43_state.itf_state |= 1u << CYW43_ITF_STA;
    zn_ap_config_t c = open_config();
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_BUSY && drv.calls == 0);
    CHECK(cyw43_state.ap_key_len == 8);
    cyw43_state.itf_state = 0;
    CLEAN();
    pass();
}

/* The adapter reads the interface bit and the netif after set_up, which
 * reports nothing. A failure takes the interface down and wipes the key. */
static void case_interface_bits(void) {
    zn_ap_config_t c = key_config(KEY, sizeof(KEY) - 1);

    reset("interface bits");
    drv.power_fail = true;
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_DRIVER);
    CHECK(!ap.active && !ap_bit());
    CHECK(cyw43_state.ap_key_len == 0 && all_zero(cyw43_state.ap_key, 64));
    /* Nothing came up, so the failed start makes no down call and no second
     * power attempt. */
    CHECK(drv.power_attempts == 1 && drv.downs == 0);
    CLEAN();

    reset("interface bits");
    drv.netif_down = true;
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_ADDRESS);
    CHECK(!ap.active && drv.downs == 1 && !drv.bss_up && !ap_bit());
    CHECK(!ap_netif_listed());
    CHECK(cyw43_state.ap_key_len == 0 && all_zero(cyw43_state.ap_key, 64));
    CLEAN();

    reset("interface bits");
    drv.wrong_address = true;
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_ADDRESS);
    CHECK(!ap.active && !ap_bit() && !ap_netif_listed() && !drv.bss_up);
    CHECK(cyw43_state.ap_key_len == 0);
    CLEAN();

    reset("interface bits");
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
    CHECK(ap_bit() && ap_netif_listed());
    /* The bit cleared behind the adapter's back: not ready. */
    cyw43_state.itf_state &= ~(1u << CYW43_ITF_AP);
    CHECK(!zn_ap_observe(&ap, &snap));
    CHECK(zn_ap_stations(&ap, drv.macs[0], 1) == ZN_AP_INACTIVE);
    cyw43_state.itf_state |= 1u << CYW43_ITF_AP;
    CHECK(zn_ap_observe(&ap, &snap));
    CLEAN();
    pass();
}

/* Observation: 192.168.4.1/24, SSID, channel and MAC; nothing about a
 * router, DNS, BSSID or RSSI; the fields other code owns stay. */
static void case_default_address(void) {
    reset("default address");
    zn_ap_config_t c = open_config();
    snap.mode = ZN_LINK_MODE_HOTSPOT;
    snap.phase = ZN_LINK_PHASE_STARTING;
    snap.cause = ZN_LINK_CAUSE_REQUESTED;
    snap.dhcp = ZN_LINK_DHCP_SERVER;
    snap.interface_epoch = 77;
    snap.sequence = 5;
    snap.power_save = 1;
    memset(snap.gateway, 9, 4);
    memset(snap.dns, 9, 4);
    memset(snap.bssid, 9, 6);
    snap.rssi = -3;
    CHECK(!zn_ap_observe(&ap, &snap));
    CHECK(snap.valid == 0);
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
    CHECK(zn_ap_observe(&ap, &snap));
    static const uint8_t addr[4] = {192, 168, 4, 1};
    static const uint8_t mask[4] = {255, 255, 255, 0};
    CHECK(memcmp(snap.address, addr, 4) == 0 && memcmp(snap.netmask, mask, 4) == 0);
    struct netif *n = &cyw43_state.netif[CYW43_ITF_AP];
    CHECK(ip4_addr_get_u32(netif_ip4_addr(n)) == PP_HTONL(0xC0A80401u));
    CHECK(snap.valid == (ZN_LINK_HAS_ADDRESS | ZN_LINK_HAS_SSID | ZN_LINK_HAS_CHANNEL
                         | ZN_LINK_HAS_MAC));
    CHECK(snap.ssid_length == 5 && memcmp(snap.ssid, SSID, 5) == 0);
    CHECK(snap.channel == 6);
    CHECK(memcmp(snap.mac, drv.mac, 6) == 0);
    CHECK(all_zero(snap.gateway, 4) && all_zero(snap.dns, 4) && all_zero(snap.bssid, 6));
    CHECK(snap.rssi == 0);
    CHECK(snap.mode == ZN_LINK_MODE_HOTSPOT && snap.phase == ZN_LINK_PHASE_STARTING);
    CHECK(snap.cause == ZN_LINK_CAUSE_REQUESTED && snap.dhcp == ZN_LINK_DHCP_SERVER);
    CHECK(snap.interface_epoch == 77 && snap.sequence == 5 && snap.power_save == 1);
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    CHECK(!zn_ap_observe(&ap, &snap) && snap.valid == 0);
    CHECK(all_zero(snap.address, 4) && snap.ssid_length == 0);
    CLEAN();
    pass();
}

/* The firmware's association limit and the station list. */
static void case_station_limit(void) {
    zn_ap_config_t c = open_config();
    reset("station limit");
    drv.maxassoc = 4;
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
    CHECK(zn_ap_max_stations(&ap) == 4);
    uint8_t out[8][6];
    CHECK(zn_ap_stations(&ap, out[0], 8) == 0);
    drv.connected = 3;
    for (int i = 0; i < 3; i++) {
        memset(drv.macs[i], 0x10 + i, 6);
    }
    CHECK(zn_ap_stations(&ap, out[0], 8) == 3);
    CHECK(memcmp(out, drv.macs, 18) == 0 && all_zero(out[3], 6));
    CHECK(zn_ap_stations(&ap, out[0], 2) == 2);
    CHECK(zn_ap_stations(&ap, out[0], 0) == 0);
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    CHECK(zn_ap_max_stations(&ap) == 0);
    CHECK(zn_ap_stations(&ap, out[0], 8) == ZN_AP_INACTIVE);
    CLEAN();

    reset("station limit");
    drv.maxassoc = 10;
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK && zn_ap_max_stations(&ap) == 10);
    CLEAN();

    reset("station limit");
    drv.max_fail = true;
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK && zn_ap_max_stations(&ap) == 0);
    CLEAN();

    reset("station limit");
    drv.max_untouched = true;
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK && zn_ap_max_stations(&ap) == 0);
    /* An untouched count must not read as capacity stations. */
    memset(out, 0xee, sizeof(out));
    CHECK(zn_ap_stations(&ap, out[0], 8) == 0);
    CHECK(all_zero(out[0], sizeof(out)));
    CLEAN();
    pass();
}

/* Teardown lowers the BSS, removes the netif, clears the bit and wipes the
 * driver's key. A bit that survives is reported. Stop is idempotent. */
static void case_teardown(void) {
    zn_ap_config_t c = key_config(KEY, sizeof(KEY) - 1);

    /* Idle and repeated stops never call the driver, so they never power
     * an idle radio, and still wipe the boot key. */
    reset("teardown");
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    CHECK(drv.calls == 0 && drv.power_attempts == 0 && !drv.powered);
    CHECK(cyw43_state.ap_key_len == 0 && all_zero(cyw43_state.ap_key, 64));
    CLEAN();

    /* After a failed power-up, stop does not retry it. */
    reset("teardown");
    drv.power_fail = true;
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_DRIVER);
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    CHECK(drv.power_attempts == 1 && drv.downs == 0);
    CLEAN();

    /* After a normal stop, a second stop makes no driver call. */
    reset("teardown");
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    int calls = drv.calls;
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK && drv.calls == calls && drv.downs == 1);
    CLEAN();

    /* Partially active: only the bit, or only the netif. Either one is
     * taken down, and the key is wiped. */
    reset("teardown");
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
    harness_lock_enter();
    netif_remove(&cyw43_state.netif[CYW43_ITF_AP]);
    harness_lock_exit();
    CHECK(ap_bit() && !ap_netif_listed());
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    CHECK(drv.downs == 1 && !ap_bit() && !drv.bss_up);
    CHECK(cyw43_state.ap_key_len == 0 && all_zero(cyw43_state.ap_key, 64));
    CLEAN();

    reset("teardown");
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
    cyw43_state.itf_state &= ~(1u << CYW43_ITF_AP);
    CHECK(!ap_bit() && ap_netif_listed());
    CHECK(zn_ap_stop(&ap) == ZN_AP_DRIVER); /* the fake leaves a netif without its bit */
    CHECK(drv.downs == 1 && !drv.bss_up);
    CHECK(cyw43_state.ap_key_len == 0 && all_zero(cyw43_state.ap_key, 64));
    harness_lock_enter();
    netif_remove(&cyw43_state.netif[CYW43_ITF_AP]);
    harness_lock_exit();
    CLEAN();
    reset("teardown");
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    CHECK(cyw43_state.ap_key_len == 0);
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    CHECK(!drv.bss_up && !ap_bit() && !ap_netif_listed());
    CHECK(cyw43_state.ap_key_len == 0 && all_zero(cyw43_state.ap_key, 64));
    CHECK(!ap.active && ap.ssid_length == 0 && !ap.protected_mode);
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK);
    CLEAN();

    reset("teardown");
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
    drv.stuck = true;
    CHECK(zn_ap_stop(&ap) == ZN_AP_DRIVER);
    CHECK(!ap.active && cyw43_state.ap_key_len == 0 && all_zero(cyw43_state.ap_key, 64));
    CHECK(!zn_ap_observe(&ap, NULL));
    drv.stuck = false;
    CHECK(zn_ap_stop(&ap) == ZN_AP_OK && !ap_bit());
    CLEAN();
    pass();
}

/* Every entry point returns with the lock released, never nests it and
 * never calls the driver with it held; checked by CLEAN in every case and
 * here across a full cycle with each fault. */
static void case_lock_ownership(void) {
    zn_ap_config_t c = key_config(KEY, sizeof(KEY) - 1);
    for (int fault = 0; fault < 5; fault++) {
        reset("lock ownership");
        drv.power_fail = fault == 1;
        drv.netif_down = fault == 2;
        drv.wrong_address = fault == 3;
        drv.max_untouched = fault == 4;
        (void)zn_ap_start(&ap, &c);
        CLEAN();
        (void)zn_ap_observe(&ap, &snap);
        CLEAN();
        uint8_t out[6];
        (void)zn_ap_stations(&ap, out, 1);
        CLEAN();
        (void)zn_ap_stop(&ap);
        CLEAN();
    }
    pass();
}

/* Neither the adapter state nor the snapshot holds the key. */
static void case_no_key_copy(void) {
    reset("no key copy");
    zn_ap_config_t c = key_config(KEY, sizeof(KEY) - 1);
    CHECK(zn_ap_start(&ap, &c) == ZN_AP_OK);
    (void)zn_ap_observe(&ap, &snap);
    const uint8_t *p = (const uint8_t *)&ap;
    for (size_t i = 0; i + 4 <= sizeof(ap); i++) {
        CHECK(memcmp(p + i, KEY, 4) != 0);
    }
    const uint8_t *s = (const uint8_t *)&snap;
    for (size_t i = 0; i + 4 <= sizeof(snap); i++) {
        CHECK(memcmp(s + i, KEY, 4) != 0);
    }
    pass();
}

int main(void) {
    harness_lock_enter();
    lwip_init();
    harness_lock_exit();
    case_open_by_omission();
    case_protected_mode();
    case_invalid_no_downgrade();
    case_configure_before_activation();
    case_interface_bits();
    case_default_address();
    case_station_limit();
    case_teardown();
    case_lock_ownership();
    case_no_key_copy();
    reset("end");
    if (failures == 0) {
        printf("ap host tests: ok\n");
        return 0;
    }
    printf("%d case(s) failed; last lock violation: %s\n", failures, last_violation);
    return 1;
}

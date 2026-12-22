// SPDX-License-Identifier: Apache-2.0
//
// The radio chip, the phones and the runtime of the CTF12 access point test.
// nsvctest.c includes this file in place of its own driver fakes (ZNSVC_CHIP).
//
// The pinned driver runs for real, with the patches of the CTF image: its control
// file, its lwIP file and its locks. This file is what stands below it:
//
//   power     the WL_REG_ON pin. Without power the chip forgets everything, and
//             a call to it counts as a defect.
//   chip      the cyw43_ll_* calls. Each counts, and the test makes one of them
//             fail, or all from one on. Packets and events that wait are handed up
//             inside cyw43_poll() and inside a radio command, as the driver does.
//   phones    associate, lease an address and speak TCP by themselves, outside
//             lwIP. The test sends any segment it wants in their name.
//   home      the station's network: ARP here, DHCP and DNS in nsvctest.c.
//   runtime   the instances, their package folders and phases, the reboot, and the
//             locks of the Pico SDK.
//
// A defect that no single check would see is kept in chip.defect and read at the
// end of every scenario.

#include <sys/wait.h>
#include <unistd.h>

#include "hardware/sync.h"
#include "netif/ethernet.h"
#include "pico/sync.h"
#include "pico/time.h"
#include "shared/netutils/netutils.h"

#include "../net/ap.h"
#include "ctfradiotest.h"
#include "znet_ctf_radio.h"

#define PHONES 6u
#define CONNS 20u
#define CONN_IN 32768u
#define RX_MAX 256u
#define EVENTS_MAX 32u

typedef struct {
    uint8_t itf;
    uint16_t len;
    uint8_t data[1520];
} eth_t;

typedef struct {
    bool assoc;
    uint8_t dhcp; // 0 none, 1 asked, 2 requested, 3 bound, 4 refused
    uint32_t ip;  // host order, 0 for none
    uint32_t requests, answers;
    uint32_t heard; // frames of the access point
} phone_t;

typedef struct {
    bool used, connected, fin, rst;
    bool deaf;     // acknowledges nothing
    uint8_t phone;
    uint16_t sport, dport, window;
    uint32_t seq, ack, una;
    uint32_t in_len;
    uint8_t in[CONN_IN];
} conn_t;

static struct {
    bool power;   // WL_REG_ON
    bool stuck;   // the pin does not go low
    bool loaded;  // the firmware runs
    bool ap_ready, ap_up;
    bool plain;   // the radio loses the write of the security type
    uint8_t ssid[32], key[64];
    size_t ssid_len, key_len;
    uint32_t channel, wsec, wpa_auth, maxassoc;
    uint32_t ap_ups, power_ups;
    uint32_t calls, fault_at;
    bool fault_stays;
    const char *fault, *defect;
    void *cb;
    cyw43_async_event_t events[EVENTS_MAX];
    uint32_t n_events;
    eth_t rx[RX_MAX]; // to the badge
    uint32_t rx_head, rx_n, rx_lost;
    bool handing_up;
    phone_t phones[PHONES];
    conn_t conns[CONNS];
} chip;

static const uint8_t badge_mac[6] = {0x28, 0xcd, 0xc1, 0x00, 0x00, 0x01};
static const uint8_t router_mac[6] = {0x02, 0x00, 0x00, 0xaa, 0xbb, 0xcc};
#define AP_IP 0xc0a80401u // 192.168.4.1

static void defect(const char *what) {
    if (chip.defect == NULL) {
        chip.defect = what;
    }
}

static void phone_mac(uint32_t i, uint8_t mac[6]) {
    memcpy(mac, "\x3a\x10\x20\x30\x40", 5);
    mac[5] = (uint8_t)i;
}

// ---- the runtime ---------------------------------------------------------------

static int core;
int get_core_num(void) {
    return core;
}

static struct {
    uint32_t generation;
    int32_t phase;
    char root[32];
} instance[2];
static uint8_t bound_slot;
static uint32_t bound_generation;

void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    if (bound_generation == 0) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance on this thread"));
    }
    *slot = bound_slot;
    *generation = bound_generation;
}

mp_obj_t zl_modules(uint8_t slot) {
    (void)slot;
    return mp_const_none;
}

mp_obj_t zl_root(uint8_t slot) {
    const char *r = instance[slot].root;
    return r[0] == 0 ? mp_const_none : mp_obj_new_str(r, strlen(r));
}

uint32_t zeniba_sv_occupant(uint8_t slot) {
    return instance[slot].generation;
}

int32_t zeniba_sv_phase(uint8_t slot) {
    return instance[slot].phase;
}

int32_t zeniba_sv_post_event(uint8_t slot, uint32_t generation, uint16_t kind, uint32_t arg) {
    (void)slot;
    (void)generation;
    (void)kind;
    (void)arg;
    return ZENIBA_ERR_STALE;
}

void ctr_instance(uint8_t slot, uint32_t generation, int32_t phase, const char *root) {
    instance[slot].generation = generation;
    instance[slot].phase = phase;
    snprintf(instance[slot].root, sizeof instance[slot].root, "%s", root);
}

void ctr_enter(uint8_t slot, uint32_t generation) {
    bound_slot = slot;
    bound_generation = generation;
}

void ctr_core(int n) {
    core = n;
}

int ctr_core_now(void) {
    return core;
}

static bool interrupts_off;
uint32_t save_and_disable_interrupts(void) {
    interrupts_off = true;
    return 0;
}

// The end of a scenario. A reboot with power on the radio, or with interrupts on
// before it, is a defect.
void zeniba_reboot(const char *msg, uint32_t len) {
    if (chip.power && !chip.stuck) {
        defect("the badge rebooted with the radio on");
    }
    if (!interrupts_off) {
        defect("the badge rebooted with interrupts on");
    }
    if (chip.defect != NULL) {
        printf("DEFECT %s\n", chip.defect);
    }
    printf("     %.*s\n", (int)len - 2, msg);
    fflush(stdout);
    _exit(chip.defect != NULL ? CTR_EXIT_DEFECT : CTR_EXIT_REBOOT);
}

static spin_lock_t spins[8];
static int spins_used;

int spin_lock_claim_unused(bool required) {
    (void)required;
    return spins_used < 8 ? spins_used++ : -1;
}

// No spin lock is left, so the board start of the radio fails.
void ctr_no_spin_lock(void) {
    spins_used = 8;
}

spin_lock_t *spin_lock_instance(unsigned int num) {
    return &spins[num];
}

uint32_t spin_lock_blocking(spin_lock_t *lock) {
    if (lock->held) {
        defect("a spin lock was taken twice");
    }
    lock->held = true;
    return 0;
}

void spin_unlock(spin_lock_t *lock, uint32_t saved) {
    (void)saved;
    lock->held = false;
}

void mutex_init(mutex_t *m) {
    m->ready = true;
    m->held = false;
}

void mutex_enter_blocking(mutex_t *m) {
    if (!m->ready || m->held) {
        defect("the serial lock was taken twice");
    }
    m->held = true;
}

void mutex_exit(mutex_t *m) {
    m->held = false;
}

absolute_time_t get_absolute_time(void) {
    return (uint64_t)ticks_ms * 1000u;
}

uint32_t cyw43_hal_ticks_ms(void) {
    return ticks_ms;
}

void cyw43_delay_ms(uint32_t ms) {
    if (lock_depth <= 0) {
        defect("the driver waits without its lock");
    }
    ticks_ms += ms;
    fake_wait();
}

void netutils_ethernet_trace(const mp_print_t *print, size_t len, const uint8_t *buf, unsigned int flags) {
    (void)print;
    (void)len;
    (void)buf;
    (void)flags;
}

// ---- power -----------------------------------------------------------------------

static void forget_firmware(void) {
    chip.loaded = chip.ap_ready = chip.ap_up = false;
    chip.n_events = chip.rx_n = 0;
    memset(chip.key, 0, sizeof chip.key);
    chip.key_len = 0;
    for (uint32_t i = 0; i < PHONES; ++i) {
        chip.phones[i].assoc = false;
    }
    drv.associated = false;
    drv.powered = false;
}

void cyw43_hal_pin_config(int pin, int mode, int pull, int alt) {
    (void)pin;
    (void)mode;
    (void)pull;
    (void)alt;
}

int cyw43_hal_pin_read(int pin) {
    return pin == CYW43_PIN_WL_REG_ON ? chip.power : 0;
}

void cyw43_hal_pin_low(int pin) {
    if (pin == CYW43_PIN_WL_REG_ON && !chip.stuck) {
        chip.power = false;
        forget_firmware();
    }
}

void cyw43_hal_pin_high(int pin) {
    if (pin == CYW43_PIN_WL_REG_ON) {
        chip.power = true;
    }
}

void cyw43_hal_get_mac(int idx, uint8_t mac[6]) {
    (void)idx;
    memcpy(mac, badge_mac, 6);
}

// ---- the chip --------------------------------------------------------------------

// A call that the driver makes to the chip. True if it fails.
static bool fails(const char *what) {
    chip.calls++;
    if (lock_depth <= 0) {
        defect("the chip was called without the driver's lock");
    }
    if (core != 0) {
        defect("the chip was called on core 1");
    }
    if (!chip.power) {
        defect("the chip was called without power");
        return true;
    }
    if (chip.fault_at != 0 && (chip.calls == chip.fault_at || (chip.fault_stays && chip.calls > chip.fault_at))) {
        if (chip.fault == NULL) {
            chip.fault = what;
        }
        return true;
    }
    return false;
}

static void event(uint8_t itf, uint32_t type, uint32_t status, uint16_t flags) {
    if (chip.n_events < EVENTS_MAX) {
        cyw43_async_event_t *e = &chip.events[chip.n_events++];
        memset(e, 0, sizeof *e);
        e->interface = itf;
        e->event_type = type;
        e->status = status;
        e->flags = flags;
    }
}

static void hand_up(void) {
    if (chip.handing_up) {
        return;
    }
    chip.handing_up = true;
    static cyw43_async_event_t events[EVENTS_MAX];
    uint32_t n = chip.n_events;
    memcpy(events, chip.events, n * sizeof events[0]);
    chip.n_events = 0;
    for (uint32_t i = 0; i < n; ++i) {
        cyw43_cb_process_async_event(chip.cb, &events[i]);
    }
    static eth_t f;
    while (chip.rx_n > 0) {
        f = chip.rx[chip.rx_head];
        chip.rx_head = (chip.rx_head + 1) % RX_MAX;
        chip.rx_n--;
        cyw43_cb_process_ethernet(chip.cb, f.itf, f.len, f.data);
    }
    chip.handing_up = false;
}

void cyw43_ll_init(cyw43_ll_t *self, void *cb_data) {
    (void)self;
    chip.cb = cb_data;
}

void cyw43_ll_deinit(cyw43_ll_t *self) {
    (void)self;
}

int cyw43_ll_bus_init(cyw43_ll_t *self, const uint8_t *mac) {
    (void)self;
    (void)mac;
    fake_wait();
    if (fails("firmware download")) {
        return -CYW43_EIO;
    }
    chip.loaded = true;
    chip.power_ups++;
    drv.power_ups++;
    drv.powered = true;
    drv.pm = CYW43_DEFAULT_PM;
    return 0;
}

int cyw43_ll_wifi_get_mac(cyw43_ll_t *self, uint8_t *addr) {
    (void)self;
    memcpy(addr, badge_mac, 6);
    return 0;
}

void cyw43_ll_bus_sleep(cyw43_ll_t *self, bool can_sleep) {
    (void)self;
    (void)can_sleep;
}

bool cyw43_ll_has_work(cyw43_ll_t *self) {
    (void)self;
    return chip.n_events != 0 || chip.rx_n != 0;
}

void cyw43_ll_process_packets(cyw43_ll_t *self) {
    (void)self;
    hand_up();
}

int cyw43_ll_wifi_on(cyw43_ll_t *self, uint32_t country) {
    (void)self;
    if (country != ((uint32_t)'X' | (uint32_t)'X' << 8)) {
        defect("the radio starts with another country");
    }
    return fails("wifi on") ? -CYW43_EIO : 0;
}

int cyw43_ll_wifi_pm(cyw43_ll_t *self, uint32_t pm, uint32_t ret, uint32_t bcn, uint32_t dtim, uint32_t assoc) {
    (void)self;
    if (fails("power saving")) {
        return -CYW43_EIO;
    }
    drv.pm = cyw43_pm_value((uint8_t)pm, (uint16_t)ret, (uint8_t)bcn, (uint8_t)dtim, (uint8_t)assoc);
    drv.pms++;
    return 0;
}

int cyw43_ll_wifi_get_pm(cyw43_ll_t *self, uint32_t *pm, uint32_t *ret, uint32_t *bcn, uint32_t *dtim, uint32_t *assoc) {
    (void)self;
    *pm = *ret = *bcn = *dtim = *assoc = 0;
    return 0;
}

int cyw43_ll_wifi_scan(cyw43_ll_t *self, cyw43_wifi_scan_options_t *opts) {
    (void)self;
    (void)opts;
    return fails("scan") ? -CYW43_EIO : 0;
}

int cyw43_ll_wifi_join(cyw43_ll_t *self, size_t ssid_len, const uint8_t *ssid, size_t key_len, const uint8_t *key,
    uint32_t auth_type, const uint8_t *bssid, uint32_t channel) {
    (void)self;
    (void)key;
    (void)bssid;
    if (chip.ap_up) {
        defect("a join while the access point is on the air");
    }
    fake_wait();
    // A join sends several commands, and what waits is handed up before the last.
    hand_up();
    if (fails("join")) {
        return -CYW43_EIO;
    }
    drv.joins++;
    memset(drv.ssid, 0, sizeof drv.ssid);
    memcpy(drv.ssid, ssid, ssid_len);
    drv.ssid_len = (uint8_t)ssid_len;
    drv.auth = auth_type;
    drv.key_len = key_len;
    drv.channel = channel;
    drv.associated = true;
    drv.link = CYW43_LINK_JOIN;
    event(CYW43_ITF_STA, CYW43_EV_AUTH, 0, 0);
    event(CYW43_ITF_STA, CYW43_EV_LINK, 0, 1);
    event(CYW43_ITF_STA, CYW43_EV_PSK_SUP, 6, 0);
    return 0;
}

void cyw43_ll_wifi_set_wpa_auth(cyw43_ll_t *self) {
    (void)self;
}

void cyw43_ll_wifi_rejoin(cyw43_ll_t *self) {
    (void)self;
    if (chip.ap_up) {
        defect("the station joined beside the access point");
    }
}

void ctr_responder(int itf) {
    if (itf != CYW43_ITF_STA) {
        defect("the mDNS responder on the access point");
    }
}

void ctr_event(uint32_t type, uint32_t status, uint32_t reason) {
    event(CYW43_ITF_AP, type, status, 0);
    if (chip.n_events != 0) {
        chip.events[chip.n_events - 1].reason = reason;
    }
}

int cyw43_ll_wifi_get_bssid(cyw43_ll_t *self, uint8_t *bssid) {
    (void)self;
    memcpy(bssid, drv.bssid, 6);
    return 0;
}

int cyw43_ll_wifi_update_multicast_filter(cyw43_ll_t *self, uint8_t *addr, bool add) {
    (void)self;
    (void)addr;
    (void)add;
    return 0;
}

int cyw43_ll_gpio_set(cyw43_ll_t *self, int gpio_n, bool gpio_en) {
    (void)self;
    (void)gpio_n;
    (void)gpio_en;
    return 0;
}

int cyw43_ll_gpio_get(cyw43_ll_t *self, int gpio_n, bool *gpio_en) {
    (void)self;
    (void)gpio_n;
    *gpio_en = false;
    return 0;
}

static uint32_t get_le32(const uint8_t *p) {
    return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void put_le32(uint8_t *p, uint32_t v) {
    for (int i = 0; i < 4; ++i) {
        p[i] = (uint8_t)(v >> 8 * i);
    }
}

int cyw43_ll_ioctl(cyw43_ll_t *self, uint32_t cmd, size_t len, uint8_t *buf, uint32_t iface) {
    (void)self;
    (void)iface;
    // The driver hands up what waits while it waits for the answer.
    hand_up();
    if (cmd == CYW43_IOCTL_SET_DISASSOC) {
        if (fails("leave")) {
            return -CYW43_EIO;
        }
        drv.leaves++;
        if (chip.ap_up) {
            defect("the station left beside the access point");
        }
        drv.associated = false;
        drv.link = CYW43_LINK_DOWN;
        event(CYW43_ITF_STA, CYW43_EV_DISASSOC, 0, 0);
        return 0;
    }
    if (cmd == CYW43_IOCTL_GET_RSSI) {
        if (fails("signal strength")) {
            return -CYW43_EIO;
        }
        put_le32(buf, (uint32_t)drv.rssi);
        return 0;
    }
    const char *name = (const char *)buf;
    size_t n = strnlen(name, len) + 1;
    if ((cmd != CYW43_IOCTL_GET_VAR && cmd != CYW43_IOCTL_SET_VAR) || n + 4 > len) {
        defect("a radio command that nothing here should send");
        return -CYW43_EIO;
    }
    if (get_le32(buf + n) != CYW43_ITF_AP) {
        defect("an access point setting on another interface");
    }
    static const char *const names[] = {"bsscfg:wsec", "bsscfg:wpa_auth", "bsscfg:maxassoc"};
    uint32_t *const vars[] = {&chip.wsec, &chip.wpa_auth, &chip.maxassoc};
    uint32_t *var = NULL;
    const char *what = NULL;
    for (int i = 0; i < 3; ++i) {
        if (strcmp(name, names[i]) == 0) {
            var = vars[i];
            what = names[i];
        }
    }
    if (var == NULL || !chip.ap_ready) {
        defect("an access point setting that the radio does not have");
        return -CYW43_EIO;
    }
    if (fails(what)) {
        return -CYW43_EIO;
    }
    if (cmd == CYW43_IOCTL_GET_VAR) {
        memset(buf, 0, len);
        put_le32(buf, *var);
    } else {
        *var = get_le32(buf + n + 4);
    }
    return 0;
}

#if ZENIBA_AP_UNLOCKED
int cyw43_ll_wifi_ap_init(cyw43_ll_t *self, size_t ssid_len, const uint8_t *ssid, uint32_t auth, size_t key_len,
    const uint8_t *key, uint32_t channel) {
    (void)self;
    hand_up();
    if (fails("access point settings")) {
        return -CYW43_EIO;
    }
    memcpy(chip.ssid, ssid, ssid_len);
    chip.ssid_len = ssid_len;
    memcpy(chip.key, key, key_len);
    chip.key_len = key_len;
    chip.channel = channel;
    chip.wsec = chip.plain ? 0 : auth & 0xffu;
    chip.wpa_auth = auth == CYW43_AUTH_WPA2_AES_PSK ? 0x84u : 0;
    chip.maxassoc = 10;
    chip.ap_ready = true;
    return 0;
}
#endif

int cyw43_ll_wifi_ap_set_up(cyw43_ll_t *self, bool up) {
    (void)self;
    #if !ZENIBA_AP_UNLOCKED
    if (up) {
        return -CYW43_EPERM; // as the patched driver
    }
    #endif
    hand_up();
    if (fails(up ? "access point up" : "access point down")) {
        return -CYW43_EIO;
    }
    if (up) {
        if (!chip.ap_ready || chip.wsec != 4 || chip.wpa_auth != 0x84u || chip.key_len < 8) {
            defect("an access point without protection went on the air");
        }
        if (drv.associated || (cyw43_state.itf_state & 1u << CYW43_ITF_STA) != 0) {
            defect("the access point and the station share the radio");
        }
        chip.ap_ups += !chip.ap_up;
        event(CYW43_ITF_AP, CYW43_EV_LINK, 0, 1);
    } else {
        for (uint32_t i = 0; i < PHONES; ++i) {
            chip.phones[i].assoc = false;
        }
        if (chip.ap_up) {
            event(CYW43_ITF_AP, CYW43_EV_LINK, 0, 0);
        }
    }
    chip.ap_up = up;
    return 0;
}

int cyw43_ll_wifi_ap_get_stas(cyw43_ll_t *self, int *num, uint8_t *macs) {
    (void)self;
    hand_up();
    if (fails("client list")) {
        return -CYW43_EIO;
    }
    int max = (int)chip.maxassoc;
    if (macs == NULL) {
        *num = max;
        return 0;
    }
    int n = 0;
    for (uint32_t i = 0; i < PHONES && n < max && n < *num; ++i) {
        if (chip.phones[i].assoc) {
            phone_mac(i, macs + 6 * n++);
        }
    }
    *num = n;
    return 0;
}

// The PendSV handler of the driver is due: chip_step() runs it.
void cyw43_schedule_internal_poll_dispatch(void (*func)(void)) {
    (void)func;
}

// ---- the air ---------------------------------------------------------------------

static void to_badge(uint8_t itf, const uint8_t *to, const uint8_t *from, uint16_t type, const uint8_t *p, size_t len) {
    if (!chip.loaded || chip.rx_n == RX_MAX || len + 14u > sizeof chip.rx[0].data) {
        chip.rx_lost++;
        return;
    }
    eth_t *f = &chip.rx[(chip.rx_head + chip.rx_n++) % RX_MAX];
    f->itf = itf;
    f->len = (uint16_t)(len + 14u);
    memcpy(f->data, to, 6);
    memcpy(f->data + 6, from, 6);
    put16(f->data + 12, type);
    memcpy(f->data + 14, p, len);
}

// An IP packet of the station's network (nsvctest.c).
static void chip_station_input(const uint8_t *p, uint16_t len) {
    if (drv.associated) {
        to_badge(CYW43_ITF_STA, badge_mac, router_mac, 0x0800, p, len);
    }
}

static uint16_t fragment; // the fragment field of the next packets of a phone
static void phone_ip(uint32_t i, uint8_t protocol, uint32_t from, uint32_t to, const uint8_t *p, size_t len) {
    static uint8_t f[1500];
    uint8_t mac[6];
    phone_mac(i, mac);
    if (len + 20u > sizeof f) {
        defect("a phone's packet is too long");
        return;
    }
    memset(f, 0, 20);
    f[0] = 0x45;
    put16(f + 2, (uint16_t)(20 + len));
    put16(f + 6, fragment);
    f[8] = 64;
    f[9] = protocol;
    put32(f + 12, from);
    put32(f + 16, to);
    put16(f + 10, ip_checksum(f, 20));
    memcpy(f + 20, p, len);
    static const uint8_t all[6] = {255, 255, 255, 255, 255, 255};
    if (chip.phones[i].assoc && chip.ap_up) {
        to_badge(CYW43_ITF_AP, to == 0xffffffffu ? all : badge_mac, mac, 0x0800, f, 20 + len);
    }
}

// A segment of a phone, with an MSS option if mss is not 0.
static void phone_tcp(uint32_t i, uint16_t sport, uint16_t dport, uint8_t flags, uint32_t seq, uint32_t ack,
    uint16_t window, uint16_t mss, const uint8_t *data, size_t len) {
    static uint8_t s[12 + 24 + 1460 + 1];
    uint8_t *t = s + 12;
    size_t head = mss != 0 ? 24 : 20;
    if (len > 1460) {
        defect("a phone's segment is too long");
        return;
    }
    memset(s, 0, 12 + head);
    put32(s, chip.phones[i].ip);
    put32(s + 4, AP_IP);
    s[9] = 6;
    put16(s + 10, (uint16_t)(head + len));
    put16(t, sport);
    put16(t + 2, dport);
    put32(t + 4, seq);
    put32(t + 8, ack);
    t[12] = (uint8_t)(head / 4 << 4);
    t[13] = flags;
    put16(t + 14, window);
    if (mss != 0) {
        t[20] = 2;
        t[21] = 4;
        put16(t + 22, mss);
    }
    if (len != 0) {
        memcpy(t + head, data, len);
    }
    t[head + len] = 0;
    put16(t + 16, ip_checksum(s, (int)(12 + head + len)));
    phone_ip(i, 6, chip.phones[i].ip, AP_IP, t, head + len);
}

static void conn_ack(conn_t *c) {
    if (!c->deaf) {
        phone_tcp(c->phone, c->sport, c->dport, 0x10, c->seq, c->ack, c->window, 0, NULL, 0);
    }
}

static void phone_dhcp(uint32_t i, uint8_t type, uint32_t want) {
    static uint8_t u[8 + 300];
    memset(u, 0, sizeof u);
    put16(u, 68);
    put16(u + 2, 67);
    put16(u + 4, sizeof u);
    uint8_t *b = u + 8;
    b[0] = 1;
    b[1] = 1;
    b[2] = 6;
    b[7] = (uint8_t)(i + 1); // xid
    phone_mac(i, b + 28);
    uint8_t *o = b + 236;
    put32(o, 0x63825363u);
    o += 4;
    *o++ = 53;
    *o++ = 1;
    *o++ = type;
    if (want != 0) {
        *o++ = 50;
        *o++ = 4;
        put32(o, want);
        o += 4;
        *o++ = 54;
        *o++ = 4;
        put32(o, AP_IP);
        o += 4;
    }
    *o = 255;
    chip.phones[i].requests++;
    phone_ip(i, 17, 0, 0xffffffffu, u, sizeof u);
}

static void phone_hears(uint32_t i, const uint8_t *f, size_t len) {
    phone_t *ph = &chip.phones[i];
    uint8_t mac[6];
    phone_mac(i, mac);
    if (!ph->assoc || (memcmp(f, mac, 6) != 0 && (f[0] & 1) == 0)) {
        return;
    }
    ph->heard++;
    uint16_t type = be16(f + 12);
    const uint8_t *p = f + 14;
    if (type == 0x0806 && len >= 42 && be16(p + 6) == 1) {
        if (ph->ip != 0 && be16(p + 24) == ph->ip >> 16 && be16(p + 26) == (ph->ip & 0xffffu)) {
            uint8_t a[28];
            memcpy(a, p, 8);
            put16(a + 6, 2);
            memcpy(a + 8, mac, 6);
            put32(a + 14, ph->ip);
            memcpy(a + 18, p + 8, 10);
            to_badge(CYW43_ITF_AP, badge_mac, mac, 0x0806, a, sizeof a);
        }
        return;
    }
    if (type != 0x0800 || len < 34 + 8) {
        return;
    }
    const uint8_t *t = p + 20;
    size_t total = be16(p + 2);
    if (p[9] == 17 && be16(t + 2) == 68) {
        const uint8_t *b = t + 8;
        if (memcmp(b + 28, mac, 6) != 0) {
            return;
        }
        ph->answers++;
        uint8_t kind = b[242];
        uint32_t offer = (uint32_t)be16(b + 16) << 16 | be16(b + 18);
        if (kind == 2 && ph->dhcp == 1) {
            ph->dhcp = 2;
            phone_dhcp(i, 3, offer);
        } else if (kind == 5 && ph->dhcp == 2) {
            ph->dhcp = 3;
            ph->ip = offer;
        } else if (kind == 6) {
            ph->dhcp = 4;
        }
        return;
    }
    if (p[9] != 6) {
        return;
    }
    for (uint32_t k = 0; k < CONNS; ++k) {
        conn_t *c = &chip.conns[k];
        if (!c->used || c->phone != i || c->sport != be16(t + 2) || c->dport != be16(t)) {
            continue;
        }
        uint8_t flags = t[13];
        uint32_t seq = (uint32_t)be16(t + 4) << 16 | be16(t + 6);
        uint32_t ack = (uint32_t)be16(t + 8) << 16 | be16(t + 10);
        const uint8_t *data = t + (t[12] >> 4) * 4;
        size_t n = total - 20u - (size_t)(data - t);
        if ((flags & 4) != 0) {
            c->rst = true;
            return;
        }
        if ((flags & 0x10) != 0 && (int32_t)(ack - c->una) > 0) {
            c->una = ack;
        }
        if ((flags & 2) != 0) {
            if (!c->connected) {
                c->connected = true;
                c->ack = seq + 1;
                conn_ack(c);
            }
            return;
        }
        bool news = false;
        if (c->deaf) {
            return;
        }
        if (n != 0) {
            news = true;
            if (seq == c->ack && c->in_len + n <= CONN_IN) {
                memcpy(c->in + c->in_len, data, n);
                c->in_len += (uint32_t)n;
                c->ack += (uint32_t)n;
            }
        }
        if ((flags & 1) != 0) {
            news = true;
            if (seq + n == c->ack && !c->fin) {
                c->fin = true;
                c->ack++;
            }
        }
        if (news) {
            conn_ack(c);
        }
        return;
    }
}

int cyw43_ll_send_ethernet(cyw43_ll_t *self, int itf, size_t len, const void *buf, bool is_pbuf) {
    (void)self;
    static uint8_t f[1600];
    if (!chip.power || !chip.loaded) {
        defect("a packet for a chip without power");
        return -CYW43_EIO;
    }
    if (core != 0) {
        defect("a packet was sent on core 1");
    }
    if (len > sizeof f || len < 14) {
        defect("a packet with a bad length");
        return -CYW43_EIO;
    }
    if (is_pbuf) {
        pbuf_copy_partial(buf, f, (uint16_t)len, 0);
    } else {
        memcpy(f, buf, len);
    }
    if (itf == CYW43_ITF_AP) {
        if (chip.ap_up) {
            for (uint32_t i = 0; i < PHONES; ++i) {
                phone_hears(i, f, len);
            }
        }
        return 0;
    }
    if (!drv.associated) {
        return 0;
    }
    if (be16(f + 12) == 0x0806) {
        const uint8_t *p = f + 14;
        if (be16(p + 6) == 1 && memcmp(p + 14, p + 24, 4) != 0) { // not a probe of itself
            uint8_t a[28];
            memcpy(a, p, 8);
            put16(a + 6, 2);
            memcpy(a + 8, router_mac, 6);
            memcpy(a + 14, p + 24, 4);
            memcpy(a + 18, p + 8, 10);
            to_badge(CYW43_ITF_STA, badge_mac, router_mac, 0x0806, a, sizeof a);
        }
    } else if (be16(f + 12) == 0x0800 && wire_n < WIRE_MAX) {
        wire[wire_n].len = (uint16_t)(len - 14);
        memcpy(wire[wire_n].data, f + 14, len - 14);
        wire_n++;
    } else {
        wire_dropped++;
    }
    return 0;
}

// The driver's interrupt work until nothing waits.
static void chip_step(void) {
    for (int i = 0; i < 64 && cyw43_poll != NULL && cyw43_ll_has_work(NULL); ++i) {
        znsvc_lock_enter();
        cyw43_poll();
        znsvc_lock_exit();
    }
}

static void chip_reset(void) {
    memset(&chip, 0, sizeof chip);
    cyw43_init(&cyw43_state);
}

// ---- for ctfradiotest.c -------------------------------------------------------------

void ctr_chip_fault(uint32_t in_calls, bool stays) {
    chip.fault_at = in_calls != 0 ? chip.calls + in_calls : 0;
    chip.fault_stays = stays;
    chip.fault = NULL;
}

void ctr_chip_set(bool stuck, bool plain) {
    chip.stuck = stuck;
    chip.plain = plain;
}

void ctr_defect(const char *what) {
    defect(what);
}

ctr_chip_t ctr_chip(void) {
    ctr_chip_t c = {chip.power, chip.loaded, chip.ap_up, cyw43_state.itf_state, chip.ap_ups, chip.power_ups,
        chip.calls, chip.channel, chip.maxassoc, chip.rx_lost, chip.fault, chip.defect};
    return c;
}

const uint8_t *ctr_chip_key(size_t *len) {
    *len = chip.key_len;
    return chip.key;
}

bool ctr_phone_join(uint32_t i) {
    uint32_t n = 0;
    for (uint32_t k = 0; k < PHONES; ++k) {
        n += chip.phones[k].assoc;
    }
    chip.phones[i].assoc = chip.ap_up && n < chip.maxassoc;
    chip.phones[i].ip = 0;
    chip.phones[i].dhcp = 0;
    return chip.phones[i].assoc;
}

void ctr_phone_part(uint32_t i) {
    chip.phones[i].assoc = false;
}

void ctr_phone_lease(uint32_t i) {
    chip.phones[i].dhcp = 1;
    phone_dhcp(i, 1, 0);
}

ctr_phone_t ctr_phone(uint32_t i) {
    ctr_phone_t p = {chip.phones[i].assoc, chip.phones[i].dhcp, chip.phones[i].ip, chip.phones[i].requests,
        chip.phones[i].answers, chip.phones[i].heard};
    return p;
}

void ctr_connect(uint32_t k, uint32_t phone, uint16_t port, uint16_t window) {
    static uint16_t next = 40000;
    conn_t *c = &chip.conns[k];
    memset(c, 0, sizeof *c);
    c->used = true;
    c->phone = (uint8_t)phone;
    c->sport = next++;
    c->dport = port;
    c->window = window;
    c->seq = 0x1000u * (k + 1);
    phone_tcp(phone, c->sport, port, 2, c->seq, 0, window, 1460, NULL, 0);
    c->una = c->seq;
    c->seq++;
}

void ctr_send(uint32_t k, const uint8_t *p, size_t len, uint32_t gap, uint8_t flags) {
    conn_t *c = &chip.conns[k];
    phone_tcp(c->phone, c->sport, c->dport, 0x10 | flags, c->seq + gap, c->ack, c->window, 0, p, len);
    if (gap == 0) {
        c->seq += (uint32_t)len + (flags & 1u);
    }
}

// The first parts of n packets whose last parts never come.
void ctr_fragments(uint32_t i, uint32_t n) {
    static const uint8_t part[1200];
    for (uint32_t k = 0; k < n; ++k) {
        fragment = (uint16_t)(0x2000u | k % 4 * 150u);
        phone_ip(i, 17, chip.phones[i].ip, AP_IP, part, sizeof part);
    }
    fragment = 0;
}

void ctr_conn_set(uint32_t k, bool deaf, bool used) {
    chip.conns[k].deaf = deaf;
    chip.conns[k].used = used;
}

ctr_conn_t ctr_conn(uint32_t k) {
    conn_t *c = &chip.conns[k];
    ctr_conn_t r = {c->connected, c->fin, c->rst, c->seq - c->una, c->in, c->in_len};
    return r;
}

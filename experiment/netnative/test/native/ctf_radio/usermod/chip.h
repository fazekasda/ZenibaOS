// SPDX-License-Identifier: Apache-2.0
//
// The radio chip, the phones and the runtime of the CTF12 access point test.
// nsvctest.c includes this file in place of its own driver fakes (ZNSVC_CHIP).
//
// The pinned driver runs for real, with the patches of the CTF image: its control
// file, its low-level file (cyw43_ll_host.c), its lwIP file and its locks. This file
// is what stands below it:
//
//   power     the WL_REG_ON pin. Without power the chip forgets everything, and
//             a transfer to it counts as a defect.
//   chip      the SPI registers and the frames of the bus. The firmware download is
//             left out (cyw43_ll_bus_init). A frame is a packet or a command. The
//             chip queues its answers, events and packets in one row, and the driver
//             takes them from there, so what waits is handed up inside a command as
//             on the badge. Each command counts. The test makes one of them fail,
//             or all from one on: the chip refuses it (an answer with an error, which
//             the pinned driver takes for a success) or does not answer.
//   phones    associate, lease an address and speak TCP by themselves, outside
//             lwIP. The test sends any segment it wants in their name.
//   home      the station's network: ARP here, DHCP and DNS in nsvctest.c.
//   runtime   the instances, their package folders and phases, the reboot, and the
//             locks of the Pico SDK.
//
// A defect that no single check would see is kept in chip.defect and read at the
// end of every scenario.

#include <stdarg.h>
#include <sys/wait.h>
#include <unistd.h>

#include "hardware/irq.h"
#include "hardware/structs/sio.h"
#include "hardware/structs/timer.h"
#include "hardware/sync.h"
#include "netif/ethernet.h"
#include "pico/sync.h"
#include "pico/time.h"
#include "shared/netutils/netutils.h"

#include "../net/ap.h"
#include "cyw43_internal.h"
#include "cyw43_spi.h"

#include "ctfradiotest.h"
#include "znet_ctf_radio.h"

#define PHONES CTR_PHONES
#define CONNS CTR_CONNS
#define CONN_IN 32768u
#define FRAMES 320u

typedef struct {
    uint16_t len;
    uint8_t data[1536];
} frame_t;

typedef struct {
    bool assoc;
    uint8_t dhcp; // 0 none, 1 asked, 2 requested, 3 bound, 4 refused
    uint32_t ip;  // host order, 0 for none
    uint32_t requests, answers;
    uint32_t heard; // frames of the access point
} phone_t;

#define UDP_LOG 32u
typedef struct {
    uint8_t phone;
    uint16_t from, to, len;
    uint8_t data[600];
} udp_log_t;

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
    bool up;      // the interface
    bool ap_up;
    uint8_t ssid[32], key[64];
    size_t ssid_len, key_len;
    uint32_t channel, wsec, wpa_auth, maxassoc;
    uint32_t nmode, gmode, protection, mrate, beacon, limit; // the radio profile
    uint8_t rates[20];   // what command 71 says
    uint8_t current[20]; // what is in use: command 114, cur_rateset and the air
    uint32_t quirks;     // QUIRK_*: how this chip differs
    bool slowing;        // QUIRK_SLOW: the check of the settings has begun
    struct {
        uint32_t wsec, wpa_auth;
        size_t key_len;
    } sta;
    uint32_t pm[4]; // the power saving of the station, until WLC_SET_PM
    const char *lie; // the radio accepts this setting and keeps another value
    uint32_t lie_value;
    uint32_t ap_ups, power_ups;
    uint32_t calls, fault_at;
    const char *fault_name;
    uint8_t fault_kind;
    bool dead;
    char fault[48];
    char log[2048]; // the names of the commands, one on a line
    const char *defect;
    uint8_t sequence; // of the next frame of the driver
    uint8_t credit;   // the last one that a frame told the driver
    uint8_t sleep_csr;
    frame_t frames[FRAMES]; // to the badge
    uint32_t head, n, rx_lost;
    phone_t phones[PHONES];
    conn_t conns[CONNS];
    udp_log_t udp[UDP_LOG]; // datagrams of the badge to the phones
    uint32_t udp_head, udp_n;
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

// The guard's timer and interrupt. The interrupt comes when the clock moves past the
// alarm with interrupts on, as on the badge, whatever core 0 does.
ctr_sio_t ctr_sio;
static struct {
    ctr_timer_t timer;
    irq_handler_t handler;
    bool enabled;
} guard;

ctr_timer_t *ctr_timer1(void) {
    guard.timer.timerawl = ticks_ms * 1000u;
    return &guard.timer;
}

static void guard_irq(unsigned int num) {
    if (num != TIMER1_IRQ_0) {
        defect("an interrupt that nothing here should use");
    }
    if (core != 0) {
        defect("the guard's interrupt on core 1");
    }
}

void irq_clear(unsigned int num) {
    guard_irq(num);
}

void irq_set_exclusive_handler(unsigned int num, irq_handler_t handler) {
    guard_irq(num);
    if (guard.enabled) {
        defect("the guard was armed twice");
    }
    guard.handler = handler;
}

void irq_set_priority(unsigned int num, uint8_t priority) {
    guard_irq(num);
    if (priority != PICO_HIGHEST_IRQ_PRIORITY) {
        defect("the guard's interrupt can be held up");
    }
}

void irq_set_enabled(unsigned int num, bool enabled) {
    guard_irq(num);
    guard.enabled = enabled;
}

static void guard_step(void) {
    if (guard.enabled && !interrupts_off && (guard.timer.inte & 1u) != 0
        && (int32_t)(ctr_timer1()->timerawl - guard.timer.alarm[0]) >= 0) {
        guard.handler();
        defect("the guard's interrupt came back");
    }
}

// The interrupt waits for the watchdog. The badge restarts, and its next boot reads
// the cause. After the first turn of that wait the other core, which may still run
// after a fault, drives the pin high and stops the watchdog, and the time runs on. The
// second turn has to have undone both.
void ctr_guard_spins(void) {
    static int turn;
    bool low = ctr_sio.gpio_clr == 1u << CYW43_PIN_WL_REG_ON && ctr_sio.gpio_hi_clr == 0;
    if (turn++ == 0) {
        if ((znc_fake_watchdog.ctrl & WATCHDOG_CTRL_ENABLE_BITS) == 0 || znc_fake_watchdog.load > 100000u
            || (znc_fake_psm.wdsel | PSM_WDSEL_ROSC_BITS | PSM_WDSEL_XOSC_BITS) != PSM_WDSEL_BITS) {
            defect("the guard does not restart the badge");
        }
        if (!low) {
            defect("the guard left the radio on");
        }
        ctr_sio.gpio_clr = 0;
        znc_fake_watchdog.ctrl &= ~WATCHDOG_CTRL_ENABLE_BITS;
        ticks_ms += 100;
        return;
    }
    if (!low) {
        defect("the guard left the radio on");
    }
    if ((znc_fake_watchdog.ctrl & WATCHDOG_CTRL_TRIGGER_BITS) == 0) {
        defect("the guard does not ask for the restart itself");
    }
    uint8_t caller = 0, step = 0;
    bool earlier = false;
    znc_fake_watchdog.reason = WATCHDOG_REASON_TIMER_BITS;
    znc_fake_reboot();
    znc_boot();
    if (!znc_report(&caller, &step, &earlier) || caller != ZNC_CALLER_UNATTENDED || step != ZNC_STEP_RADIO || earlier) {
        defect("the next boot does not know the cause");
    }
    if (chip.defect != NULL) {
        printf("DEFECT %s\n", chip.defect);
    }
    fflush(stdout);
    _exit(chip.defect != NULL ? CTR_EXIT_DEFECT : CTR_EXIT_GUARD);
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

uint32_t cyw43_hal_ticks_us(void) {
    return ticks_ms * 1000u;
}

static void pass(uint32_t ms) {
    ticks_ms += ms;
    guard_step();
}

// The wait between two looks for an answer.
void ctr_wait(void) {
    pass(1);
}

void cyw43_delay_ms(uint32_t ms) {
    if (lock_depth <= 0) {
        defect("the driver waits without its lock");
    }
    pass(ms);
    fake_wait();
}

void cyw43_delay_us(uint32_t us) {
    pass((us + 999u) / 1000u);
}

void netutils_ethernet_trace(const mp_print_t *print, size_t len, const uint8_t *buf, unsigned int flags) {
    (void)print;
    (void)len;
    (void)buf;
    (void)flags;
}

// ---- power -----------------------------------------------------------------------

static void forget_firmware(void) {
    chip.loaded = chip.up = chip.ap_up = false;
    chip.n = 0;
    memset(chip.key, 0, sizeof chip.key);
    chip.key_len = chip.ssid_len = 0;
    chip.channel = chip.wsec = chip.wpa_auth = 0;
    chip.maxassoc = 10;
    chip.nmode = 1;
    chip.gmode = 1;
    chip.protection = UINT32_MAX;
    chip.mrate = 2;
    chip.beacon = 100;
    chip.limit = 127;
    chip.sequence = 0;
    chip.credit = 1;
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
    if (pin == CYW43_PIN_WL_HOST_WAKE) {
        return chip.power && chip.n != 0;
    }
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

static uint32_t get_le32(const uint8_t *p) {
    return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void put_le16(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static void put_le32(uint8_t *p, uint32_t v) {
    put_le16(p, v);
    put_le16(p + 2, v >> 16);
}

// Every transfer on the bus. False if the chip has no power.
static bool on_bus(void) {
    if (lock_depth <= 0) {
        defect("the chip was called without the driver's lock");
    }
    if (core != 0) {
        defect("the chip was called on core 1");
    }
    if (!chip.power) {
        defect("the chip was called without power");
        return false;
    }
    return true;
}

// The faults that the test asks for with fault().
enum { FAULT_NONE, FAULT_REFUSED, FAULT_LOST, FAULT_DEAD, FAULT_REFUSES, FAULT_FLAGGED, FAULT_UNHEARD };

static uint8_t fault(const char *what) {
    chip.calls++;
    size_t n = strlen(chip.log);
    snprintf(chip.log + n, sizeof chip.log - n, "%s\n", what);
    if (chip.dead) {
        return FAULT_DEAD;
    }
    bool hit = chip.fault_name != NULL ? chip.fault[0] == 0 && strcmp(chip.fault_name, what) == 0 :
        chip.fault_at != 0 && (chip.calls == chip.fault_at ||
            (chip.fault_kind == FAULT_REFUSES && chip.calls > chip.fault_at));
    if (!hit) {
        return FAULT_NONE;
    }
    if (chip.fault[0] == 0) {
        snprintf(chip.fault, sizeof chip.fault, "%s", what);
    }
    chip.dead = chip.fault_kind == FAULT_DEAD;
    return chip.fault_kind;
}

// A frame for the badge, with a body of n bytes after the bus header, or NULL if
// there is no room.
static uint8_t *frame(uint8_t channel, uint8_t header, size_t n) {
    size_t len = header + n;
    if (chip.dead) {
        return NULL;
    }
    if (!chip.loaded || chip.n == FRAMES || len > sizeof chip.frames[0].data) {
        chip.rx_lost++;
        return NULL;
    }
    frame_t *f = &chip.frames[(chip.head + chip.n++) % FRAMES];
    f->len = (uint16_t)len;
    memset(f->data, 0, len);
    put_le16(f->data, (uint32_t)len);
    put_le16(f->data + 2, ~(uint32_t)len & 0xffffu);
    f->data[5] = channel;
    f->data[7] = header;
    f->data[9] = chip.credit = (uint8_t)(chip.sequence + 16u);
    return f->data + header;
}

// The driver may send a number of frames until a frame of the chip allows more. If
// it is about to run out, the chip sends one without a body. It goes first, as the
// driver drops the packets that it finds while it waits for this.
static void give_credit(void) {
    if (chip.dead || (uint8_t)(chip.credit - chip.sequence) > 4u) {
        return;
    }
    if (chip.n == FRAMES) {
        defect("the driver may send nothing more");
        return;
    }
    uint32_t head = (chip.head + FRAMES - 1u) % FRAMES;
    frame_t *f = &chip.frames[head];
    chip.head = head;
    chip.n++;
    f->len = 12;
    memset(f->data, 0, 12);
    put_le16(f->data, 12);
    put_le16(f->data + 2, 0xffffu - 12u);
    f->data[7] = 12;
    f->data[9] = chip.credit = (uint8_t)(chip.sequence + 16u);
}

static void event_of(uint8_t itf, uint32_t type, uint32_t status, uint16_t flags, uint32_t reason) {
    uint8_t *b = frame(1, 14, 8 + 24 + 48);
    if (b == NULL) {
        return;
    }
    b[3] = 1; // 4 bytes more before the packet
    uint8_t *e = b + 8;
    e[12] = 0x88;
    e[13] = 0x6c;
    e[20] = 0x10;
    e[21] = 0x18;
    e += 24;
    put16(e + 2, flags);
    put32(e + 4, type);
    put32(e + 8, status);
    put32(e + 12, reason);
    e[46] = itf;
}

static void event(uint8_t itf, uint32_t type, uint32_t status, uint16_t flags) {
    event_of(itf, type, status, flags, 0);
}

int cyw43_ll_bus_init(cyw43_ll_t *self, const uint8_t *mac) {
    (void)self;
    (void)mac;
    fake_wait();
    if (!on_bus() || fault("firmware download") != FAULT_NONE) {
        return -CYW43_EIO;
    }
    chip.loaded = true;
    chip.power_ups++;
    drv.power_ups++;
    drv.powered = true;
    drv.pm = CYW43_DEFAULT_PM;
    return 0;
}

void cyw43_spi_deinit(cyw43_int_t *self) {
    (void)self;
}

void ctr_responder(int itf) {
    if (itf != CYW43_ITF_STA) {
        defect("the mDNS responder on the access point");
    }
}

void ctr_event(uint32_t type, uint32_t status, uint32_t reason) {
    event_of(CYW43_ITF_AP, type, status, 0, reason);
}

// The registers that the driver uses once the firmware runs.

int cyw43_read_reg_u8(cyw43_int_t *self, uint32_t fn, uint32_t reg) {
    (void)self;
    // SDIO_SLEEP_CSR, the only one: the chip is awake as soon as it is asked.
    if (!on_bus() || fn != BACKPLANE_FUNCTION || reg != 0x1001fu) {
        defect("a read of a register that nothing here should read");
    }
    return chip.sleep_csr != 0 ? 3 : 0;
}

int cyw43_write_reg_u8(cyw43_int_t *self, uint32_t fn, uint32_t reg, uint32_t v) {
    (void)self;
    if (!on_bus() || fn != BACKPLANE_FUNCTION || reg != 0x1001fu) {
        defect("a write to a register that nothing here should write");
    }
    chip.sleep_csr = (uint8_t)v;
    return 0;
}

int cyw43_read_reg_u16(cyw43_int_t *self, uint32_t fn, uint32_t reg) {
    (void)self;
    return on_bus() && fn == BUS_FUNCTION && reg == SPI_INTERRUPT_REGISTER && chip.n != 0 ? F2_PACKET_AVAILABLE : 0;
}

int cyw43_write_reg_u16(cyw43_int_t *self, uint32_t fn, uint32_t reg, uint16_t v) {
    (void)self;
    (void)fn;
    (void)reg;
    (void)v;
    on_bus();
    return 0;
}

uint32_t cyw43_read_reg_u32(cyw43_int_t *self, uint32_t fn, uint32_t reg) {
    (void)self;
    if (!on_bus() || fn != BUS_FUNCTION || reg != SPI_STATUS_REGISTER || chip.n == 0) {
        return 0;
    }
    return GSPI_PACKET_AVAILABLE | (uint32_t)chip.frames[chip.head].len << 9;
}

int cyw43_write_reg_u32(cyw43_int_t *self, uint32_t fn, uint32_t reg, uint32_t v) {
    (void)self;
    (void)fn;
    (void)reg;
    (void)v;
    defect("a register that nothing here should write");
    return 0;
}

int cyw43_read_bytes(cyw43_int_t *self, uint32_t fn, uint32_t addr, size_t len, uint8_t *buf) {
    (void)self;
    (void)addr;
    if (!on_bus() || fn != WLAN_FUNCTION || chip.n == 0 || len != chip.frames[chip.head].len) {
        defect("a read that nothing here should make");
        return -CYW43_EIO;
    }
    memcpy(buf, chip.frames[chip.head].data, len);
    chip.head = (chip.head + 1) % FRAMES;
    chip.n--;
    return 0;
}

// The commands of the driver (WLC_*, the set and the get of a variable aside).
static const struct {
    uint16_t number;
    bool set;
    const char *name;
} commands[] = {
    {2, true, "up"}, {3, true, "down"}, {71, false, "rates"}, {72, true, "rates"}, {75, false, "beacon"},
    {76, true, "beacon"}, {109, false, "gmode"}, {150, false, "protection"}, {151, true, "protection"}, {20, true, "infrastructure"}, {22, true, "authentication"}, {23, false, "bssid"},
    {26, true, "join"}, {29, false, "channel"}, {30, true, "channel"}, {52, true, "leave"},
    {64, true, "antenna"}, {78, true, "dtim"}, {86, true, "pm"}, {110, true, "gmode"},
    {127, false, "rssi"}, {134, true, "wsec"}, {142, true, "band"}, {159, false, "clients"},
    {165, true, "wpa_auth"}, {268, true, "key"}, {114, false, "current"},
};

// The variables, and which of the two interfaces the command is for. Those of an
// access point (bsscfg:) name it in their first word.
static const struct {
    const char *name;
    uint8_t itf; // 2: both
} variables[] = {
    {"country", 0}, {"bus:txglom", 0}, {"apsta", 0}, {"ampdu_ba_wsize", 0}, {"ampdu_mpdu", 0},
    {"ampdu_rx_factor", 0}, {"bsscfg:event_msgs", 0}, {"pm2_sleep_ret", 0}, {"bcn_li_bcn", 0},
    {"bcn_li_dtim", 0}, {"assoc_listen", 0}, {"cur_etheraddr", 0}, {"mcast_list", 0}, {"escan", 0}, {"mfp", 2},
    {"bsscfg:sup_wpa", 0}, {"bsscfg:sup_wpa2_eapver", 0}, {"bsscfg:sup_wpa_tmo", 0}, {"bss", 0},
    {"bsscfg:ssid", 0}, {"bsscfg:wsec", 0}, {"bsscfg:wpa_auth", 0}, {"bsscfg:maxassoc", 0}, {"2g_mrate", 1},
    {"nmode", 0}, {"qtxpower", 0}, {"chanspec", 0}, {"rateset", 1}, {"cur_rateset", 1},
};

// How a chip may differ from the plain one, which does what it is told. STALE:
// command 71 keeps the old rates. IOVAR: command 72 is accepted and changes nothing,
// only the variable rateset does. DOWN: command 72 takes effect only with the MAC down,
// which puts back every other setting, and it has no variable rateset. KEEPS: 11 Mbit/s
// stays in the set. REBUILT: the rates of its own come back once the access point is
// up. NO_114 and NO_CUR: it cannot say what is in use. OTHER: it keeps the rates in
// another order with other basic ones. SLOW: each command takes 0.9 s, from the check
// of the settings on. NO_BASIC: no rate of the set stays basic.
// COUNT_17, SHORT and EMPTY change the answer to command 114: a count of 17 with good
// rates behind it, only the count and two rates, or nothing.
#define QUIRK_STALE 1u
#define QUIRK_IOVAR 2u
#define QUIRK_DOWN 4u
#define QUIRK_KEEPS 8u
#define QUIRK_REBUILT 16u
#define QUIRK_NO_114 32u
#define QUIRK_NO_CUR 64u
#define QUIRK_OTHER 128u
#define QUIRK_SLOW 256u
#define QUIRK_NO_BASIC 512u
#define QUIRK_COUNT_17 1024u
#define QUIRK_SHORT 2048u
#define QUIRK_EMPTY 4096u
#define QUIRK_NO_DHCP 8192u

static const uint8_t own_rates[20] = "\x0c\0\0\0\x82\x84\x8b\x96\x0c\x12\x18\x24\x30\x48\x60\x6c";

// The rates the radio was given by command 72 or by the variable rateset.
static void take_rates(const uint8_t *p) {
    uint8_t set[20];
    memcpy(set, p, 20);
    set[4] = (uint8_t)(chip.lie != NULL && strcmp(chip.lie, "rates") == 0 ? chip.lie_value : set[4]);
    uint32_t n = set[0];
    if (chip.quirks & QUIRK_KEEPS) {
        set[4 + n] = 0x96;
        set[0] = (uint8_t)++n;
    }
    if (chip.quirks & QUIRK_OTHER) {
        for (uint32_t i = 0; i < n / 2; ++i) {
            uint8_t r = set[4 + i];
            set[4 + i] = set[4 + n - 1 - i];
            set[4 + n - 1 - i] = r;
        }
        for (uint32_t i = 0; i < n; ++i) {
            set[4 + i] = (uint8_t)((set[4 + i] & 127) | (i == 1 ? 128 : 0));
        }
    }
    for (uint32_t i = 0; (chip.quirks & QUIRK_NO_BASIC) && i < n; ++i) {
        set[4 + i] &= 127;
    }
    memcpy(chip.current, set, 20);
    if (!(chip.quirks & QUIRK_STALE)) {
        memcpy(chip.rates, set, 20);
    }
}

// What the radio keeps of a value.
static uint32_t kept(const char *what, uint32_t v) {
    return chip.lie != NULL && strcmp(chip.lie, what) == 0 ? chip.lie_value : v;
}

static int32_t station_leaves(void) {
    drv.leaves++;
    if (chip.ap_up) {
        defect("the station left beside the access point");
    }
    drv.associated = false;
    drv.link = CYW43_LINK_DOWN;
    event(CYW43_ITF_STA, CYW43_EV_DISASSOC, 0, 0);
    return 0;
}

static int32_t station_joins(const uint8_t *p) {
    if (chip.ap_up) {
        defect("a join while the access point is on the air");
    }
    fake_wait();
    drv.joins++;
    drv.ssid_len = (uint8_t)get_le32(p);
    memset(drv.ssid, 0, sizeof drv.ssid);
    memcpy(drv.ssid, p + 4, drv.ssid_len);
    drv.auth = chip.sta.wsec == 0 ? CYW43_AUTH_OPEN :
        chip.sta.wpa_auth == 0x80u ? CYW43_AUTH_WPA2_AES_PSK : CYW43_AUTH_WPA_TKIP_PSK;
    drv.key_len = chip.sta.wsec == 0 ? 0 : chip.sta.key_len;
    drv.channel = CYW43_CHANNEL_NONE;
    drv.associated = true;
    drv.link = CYW43_LINK_JOIN;
    event(CYW43_ITF_STA, CYW43_EV_AUTH, 0, 0);
    event(CYW43_ITF_STA, CYW43_EV_LINK, 0, 1);
    event(CYW43_ITF_STA, CYW43_EV_PSK_SUP, 6, 0);
    return 0;
}

#define NOT_UP (-4) // as the firmware counts its errors
#define NOT_DOWN (-5)
#define UNSUPPORTED (-23)
#define NOT_ASSOCIATED (-30)

static int32_t ap_set_up(bool up) {
    if (up) {
        if (!chip.up || chip.ssid_len == 0) {
            return NOT_UP;
        }
        if (chip.wsec != 4 || chip.wpa_auth != 0x80u || chip.key_len < 8) {
            defect("an access point without protection went on the air");
        }
        // The rules of the venue (docs/ctf.md) and the maintainer's channels.
        bool slow = chip.nmode != 0 || chip.gmode != 2 || chip.protection != 0 || chip.mrate < 24;
        for (uint32_t i = 0; i < chip.current[0]; ++i) {
            slow = slow || (chip.current[4 + i] & 127) < 24;
        }
        if (slow || chip.current[0] == 0) {
            defect("an access point with rates below 12 Mbit/s");
        }
        if (chip.beacon < 98 || chip.limit > 24 || chip.channel > 13 || chip.channel % 4 != 1) {
            defect("an access point outside of its profile");
        }
        if (chip.maxassoc != 4) {
            defect("an access point with another client limit");
        }
        if (drv.associated || (cyw43_state.itf_state & 1u << CYW43_ITF_STA) != 0) {
            defect("the access point and the station share the radio");
        }
        chip.ap_ups += !chip.ap_up;
        if (chip.quirks & QUIRK_REBUILT) {
            memcpy(chip.current, own_rates, 20);
        }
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

// Runs a command. p has its n bytes and gets the answer. The result is the status.
static int32_t variable(bool set, const char *name, uint8_t *p, size_t n) {
    size_t skip = strlen(name) + 1;
    uint8_t *v = p + skip;
    if (strcmp(name, "country") == 0 && (get_le32(v) != ((uint32_t)'X' | (uint32_t)'X' << 8) || !set)) {
        defect("the radio starts with another country");
    }
    if (strcmp(name, "cur_etheraddr") == 0 && !set) {
        memcpy(p, badge_mac, 6);
        return 0;
    }
    static const char *const saving[] = {"pm2_sleep_ret", "bcn_li_bcn", "bcn_li_dtim", "assoc_listen"};
    for (int i = 0; i < 4; ++i) {
        if (strcmp(name, saving[i]) == 0) {
            chip.pm[i] = get_le32(v);
        }
    }
    if (strcmp(name, "rateset") == 0) {
        if ((chip.quirks & QUIRK_DOWN) || n < skip + 36) {
            return UNSUPPORTED;
        }
        take_rates(v);
        return 0;
    }
    if (strcmp(name, "cur_rateset") == 0) {
        if ((chip.quirks & QUIRK_NO_CUR) || n < 36) {
            return UNSUPPORTED;
        }
        memset(p, 0, n);
        memcpy(p, chip.current, 20);
        return 0;
    }
    static const char *const numbers[] = {"nmode", "2g_mrate", "qtxpower"};
    uint32_t *const profile[] = {&chip.nmode, &chip.mrate, &chip.limit};
    for (int i = 0; i < 3; ++i) {
        if (strcmp(name, numbers[i]) == 0 && set) {
            if (i == 0 && chip.up) {
                return NOT_DOWN;
            }
            *profile[i] = kept(name, get_le32(v));
            return 0;
        } else if (strcmp(name, numbers[i]) == 0) {
            put_le32(p, *profile[i]);
            return 0;
        }
    }
    if (strcmp(name, "chanspec") == 0 && !set) {
        put_le32(p, kept(name, 0x1000u | chip.channel));
        return 0;
    }
    bool bss = strcmp(name, "bss") == 0;
    uint32_t *const words[] = {&chip.wsec, &chip.wpa_auth, &chip.maxassoc};
    static const char *const names[] = {"bsscfg:wsec", "bsscfg:wpa_auth", "bsscfg:maxassoc"};
    uint32_t *word = NULL;
    for (int i = 0; i < 3; ++i) {
        if (strcmp(name, names[i]) == 0) {
            word = words[i];
        }
    }
    bool ssid = strcmp(name, "bsscfg:ssid") == 0;
    if (!bss && !ssid && word == NULL) {
        return set ? 0 : UNSUPPORTED;
    }
    if (n < skip + 4 + (set ? 4u : 0u) || get_le32(v) != CYW43_ITF_AP) {
        defect("an access point setting on another interface");
        return UNSUPPORTED;
    }
    if (bss) {
        if (set) {
            return ap_set_up(get_le32(v + 4) != 0);
        }
        if (!chip.ap_up) {
            return NOT_ASSOCIATED;
        }
        put_le32(p, 1);
    } else if (ssid && set) {
        chip.ssid_len = get_le32(v + 4);
        memcpy(chip.ssid, v + 8, 32);
        chip.ssid[0] = (uint8_t)kept(name, chip.ssid[0]);
    } else if (ssid) {
        if (n < 36) {
            defect("the answer with the name does not fit");
            return UNSUPPORTED;
        }
        memset(p, 0, n);
        put_le32(p, (uint32_t)chip.ssid_len);
        memcpy(p + 4, chip.ssid, 32);
    } else if (set) {
        *word = kept(name, word == &chip.wsec ? get_le32(v + 4) & 0xffu : get_le32(v + 4));
    } else {
        memset(p, 0, n);
        put_le32(p, *word);
    }
    return 0;
}

static int32_t command(uint32_t number, uint8_t itf, uint8_t *p, size_t n) {
    switch (number) {
        case 2: // the driver sends no number at its first start, then one
            chip.up = true;
            return 0;
        case 3:
            chip.up = false;
            if (chip.quirks & QUIRK_DOWN) {
                chip.ssid_len = chip.key_len = 0;
                memset(chip.key, 0, sizeof chip.key);
                chip.channel = chip.wsec = chip.wpa_auth = 0;
                chip.maxassoc = 10;
                chip.protection = UINT32_MAX;
                chip.mrate = 2;
                chip.beacon = 100;
                chip.limit = 127;
            }
            return 0;
        case 71:
            memcpy(p, chip.rates, 20);
            return 0;
        case 72:
            if ((chip.quirks & QUIRK_IOVAR) || ((chip.quirks & QUIRK_DOWN) && chip.up)) {
                return 0;
            }
            take_rates(p);
            return 0;
        case 114:
            if (chip.quirks & QUIRK_NO_114) {
                return UNSUPPORTED;
            }
            memcpy(p, chip.current, 20);
            if (chip.quirks & QUIRK_COUNT_17) {
                memset(p + 4, 0x98, n - 4);
                p[0] = 17;
            }
            return 0;
        case 75:
            put_le32(p, chip.beacon);
            return 0;
        case 76:
            chip.beacon = kept("beacon", get_le32(p));
            return 0;
        case 109:
            put_le32(p, chip.gmode);
            return 0;
        case 110:
            // The G mode puts the rates of the radio's own back, as in Linux's
            // brcms_c_set_gmode().
            chip.gmode = kept("gmode", get_le32(p));
            memcpy(chip.rates, own_rates, 20);
            memcpy(chip.current, own_rates, 20);
            return 0;
        case 150:
            put_le32(p, chip.protection);
            return 0;
        case 151:
            chip.protection = kept("protection", get_le32(p));
            return 0;
        case 23:
            memcpy(p, drv.bssid, 6);
            return 0;
        case 26:
            return station_joins(p);
        case 29:
            put_le32(p, chip.channel);
            put_le32(p + 4, chip.channel);
            return 0;
        case 30:
            chip.channel = kept("channel", get_le32(p));
            return 0;
        case 52:
            return station_leaves();
        case 86:
            drv.pm = cyw43_pm_value((uint8_t)get_le32(p), (uint16_t)chip.pm[0], (uint8_t)chip.pm[1],
                (uint8_t)chip.pm[2], (uint8_t)chip.pm[3]);
            drv.pms++;
            return 0;
        case 127:
            put_le32(p, (uint32_t)drv.rssi);
            return 0;
        case 134:
            chip.sta.wsec = get_le32(p);
            return 0;
        case 159: {
            uint32_t max = get_le32(p), k = 0;
            if (n < 4 + 6 * max) {
                defect("the answer with the clients does not fit");
                return UNSUPPORTED;
            }
            for (uint32_t i = 0; i < PHONES && k < max; ++i) {
                if (chip.phones[i].assoc) {
                    phone_mac(i, p + 4 + 6 * k++);
                }
            }
            put_le32(p, k);
            return 0;
        }
        case 165:
            chip.sta.wpa_auth = get_le32(p);
            return 0;
        case 268:
            if (itf == CYW43_ITF_AP) {
                chip.key_len = p[0];
                memcpy(chip.key, p + 4, sizeof chip.key);
            } else {
                chip.sta.key_len = p[0];
            }
            return 0;
        default:
            return 0;
    }
}

static void take_command(const uint8_t *b, size_t n) {
    uint32_t number = get_le32(b), flags = get_le32(b + 8);
    uint8_t itf = (uint8_t)(flags >> 12 & 15u);
    bool set = (flags & 2u) != 0;
    static uint8_t p[1500];
    n = get_le32(b + 4);
    memcpy(p, b + 16, n);
    bool var = number == 262 || number == 263;
    const char *name = NULL;
    if (var && strnlen((const char *)p, n) < n) {
        for (size_t i = 0; i < MP_ARRAY_SIZE(variables); ++i) {
            if (strcmp((const char *)p, variables[i].name) == 0 && set == (number == 263) &&
                (variables[i].itf == itf || variables[i].itf == 2)) {
                name = variables[i].name;
            }
        }
    }
    for (size_t i = 0; !var && i < MP_ARRAY_SIZE(commands); ++i) {
        if (commands[i].number == number && commands[i].set == set) {
            name = commands[i].name;
        }
    }
    if (name == NULL) {
        defect("a radio command that nothing here should send");
        return;
    }
    // The name for the test: a read has a question mark, and what the driver sends
    // for the access point and for the station alike has a mark for the first.
    char what[48];
    bool both = (var && strcmp(name, "mfp") == 0) ||
        number == 268 || number == 110;
    bool ap = itf == CYW43_ITF_AP;
    snprintf(what, sizeof what, "%s%s%s", both && ap ? "ap " : "", name, set ? "" : "?");
    int32_t status = 0;
    uint8_t kind = fault(what);
    chip.slowing = chip.slowing || strcmp(what, "bsscfg:wsec?") == 0;
    if ((chip.quirks & QUIRK_SLOW) && chip.slowing) {
        pass(900);
    }
    if (kind == FAULT_LOST || kind == FAULT_DEAD) {
        return;
    }
    if (kind == FAULT_REFUSED || kind == FAULT_REFUSES) {
        status = UNSUPPORTED;
    }
    // The answer comes before the events of the command, so it is made first and
    // filled in afterwards.
    static uint8_t unheard[16 + sizeof p];
    size_t m = n; // of the answer
    if (strcmp(what, "current?") == 0 && (chip.quirks & (QUIRK_SHORT | QUIRK_EMPTY))) {
        m = chip.quirks & QUIRK_SHORT ? 6 : 0;
    }
    uint8_t *a = kind == FAULT_UNHEARD ? unheard : frame(0, 12, 16 + m);
    if (a == NULL) {
        return;
    }
    if (kind == FAULT_NONE || kind == FAULT_UNHEARD) {
        status = var ? variable(set, name, p, n) : command(number, itf, p, n);
    }
    put_le32(a, number);
    put_le32(a + 4, (uint32_t)m);
    put_le32(a + 8, flags | (status != 0 || kind == FAULT_FLAGGED ? 1u : 0u));
    put_le32(a + 12, (uint32_t)status);
    memcpy(a + 16, p, m);
}

static void take_packet(uint8_t itf, const uint8_t *f, size_t len);

int cyw43_write_bytes(cyw43_int_t *self, uint32_t fn, uint32_t addr, size_t len, const uint8_t *buf) {
    (void)self;
    (void)addr;
    size_t size = buf[0] | (size_t)buf[1] << 8;
    if (!on_bus() || !chip.loaded || fn != WLAN_FUNCTION || size > len || (size ^ (buf[2] | (size_t)buf[3] << 8)) != 0xffffu ||
        size < buf[7] + 4u) {
        defect("a frame that nothing here should send");
        return -CYW43_EIO;
    }
    if (buf[4] != chip.sequence || (uint8_t)(chip.credit - chip.sequence) == 0) {
        defect("a frame out of turn");
    }
    chip.sequence++;
    if (chip.dead) {
        return 0;
    }
    const uint8_t *b = buf + buf[7];
    if ((buf[5] & 15u) == 0) {
        take_command(b, size - buf[7]);
    } else {
        take_packet(b[2], b + 4, size - buf[7] - 4u);
    }
    give_credit();
    return 0;
}

// The PendSV handler of the driver is due: chip_step() runs it.
void cyw43_schedule_internal_poll_dispatch(void (*func)(void)) {
    (void)func;
}

// ---- the air ---------------------------------------------------------------------

static void to_badge(uint8_t itf, const uint8_t *to, const uint8_t *from, uint16_t type, const uint8_t *p, size_t len) {
    uint8_t *b = frame(2, 14, 4 + 14 + len);
    if (b == NULL) {
        return;
    }
    b[2] = itf;
    memcpy(b + 4, to, 6);
    memcpy(b + 10, from, 6);
    put16(b + 16, type);
    memcpy(b + 18, p, len);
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
    if (p[9] == 17 && len >= 34 + 8 && be16(t + 4) >= 8 && be16(t + 4) - 8u <= sizeof chip.udp[0].data) {
        if (memcmp(f, mac, 6) != 0) {
            defect("a datagram of the badge was not for one phone");
        }
        if (chip.udp_n < UDP_LOG) {
            udp_log_t *u = &chip.udp[(chip.udp_head + chip.udp_n++) % UDP_LOG];
            u->phone = (uint8_t)i;
            u->from = be16(t);
            u->to = be16(t + 2);
            u->len = (uint16_t)(be16(t + 4) - 8u);
            memcpy(u->data, t + 8, u->len);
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

// A packet of the badge.
static void take_packet(uint8_t itf, const uint8_t *f, size_t len) {
    if (len < 14) {
        defect("a packet with a bad length");
        return;
    }
    if (itf == CYW43_ITF_AP) {
        if (chip.ap_up) {
            for (uint32_t i = 0; i < PHONES; ++i) {
                phone_hears(i, f, len);
            }
        }
        return;
    }
    if (!drv.associated) {
        return;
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
}

// The driver's interrupt work until nothing waits.
static void chip_step(void) {
    guard_step();
    for (int i = 0; i < 64 && cyw43_poll != NULL && chip.n != 0; ++i) {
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

void ctr_chip_fault(uint32_t in_calls, const char *name, uint8_t kind) {
    chip.fault_name = name;
    chip.fault_at = in_calls != 0 ? chip.calls + in_calls : 0;
    chip.fault_kind = kind;
    chip.fault[0] = 0;
    chip.dead = false;
}

void ctr_chip_stuck(void) {
    chip.stuck = true;
}

void ctr_chip_quirk(uint32_t quirks) {
    chip.quirks = quirks;
}

void ctr_chip_lie(const char *what, uint32_t value) {
    chip.lie = what;
    chip.lie_value = value;
}

void ctr_defect(const char *what) {
    defect(what);
}

ctr_chip_t ctr_chip(void) {
    ctr_chip_t c = {chip.power, chip.loaded, chip.ap_up, cyw43_state.itf_state, chip.ap_ups, chip.power_ups,
        chip.calls, chip.channel, chip.maxassoc, chip.rx_lost, chip.fault[0] != 0 ? chip.fault : NULL, chip.defect};
    return c;
}

const void *ctr_driver(size_t *len) {
    *len = sizeof cyw43_state;
    return &cyw43_state;
}

char *ctr_chip_log(void) {
    return chip.log;
}

// What the driver prints.
static char printed[2048];

void ctr_print(const char *format, ...) {
    size_t n = strlen(printed);
    va_list a;
    va_start(a, format);
    vsnprintf(printed + n, sizeof printed - n, format, a);
    va_end(a);
}

const char *ctr_printed(void) {
    return printed;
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

void ctr_udp(uint32_t i, uint16_t sport, uint16_t dport, uint32_t from, uint32_t to, const uint8_t *p, size_t len) {
    static uint8_t u[8 + 1400];
    if (len > sizeof u - 8) {
        defect("a phone's datagram is too long");
        return;
    }
    put16(u, sport);
    put16(u + 2, dport);
    put16(u + 4, (uint16_t)(8 + len));
    put16(u + 6, 0); // no checksum, which IPv4 allows
    memcpy(u + 8, p, len);
    phone_ip(i, 17, from != 0 ? from : chip.phones[i].ip, to != 0 ? to : AP_IP, u, 8 + len);
}

bool ctr_udp_got(uint32_t i, uint16_t *from, uint16_t *to, const uint8_t **p, size_t *len) {
    for (uint32_t k = 0; k < chip.udp_n; ++k) {
        udp_log_t *u = &chip.udp[(chip.udp_head + k) % UDP_LOG];
        if (u->phone == i && u->from != 0) {
            *from = u->from;
            *to = u->to;
            *p = u->data;
            *len = u->len;
            u->from = 0; // taken
            while (chip.udp_n != 0 && chip.udp[chip.udp_head % UDP_LOG].from == 0) {
                chip.udp_head = (chip.udp_head + 1) % UDP_LOG;
                chip.udp_n--;
            }
            return true;
        }
    }
    return false;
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

// n echo requests from as many addresses that nobody has.
void ctr_pings(uint32_t i, uint32_t n) {
    static uint8_t e[1400];
    memset(e, 0, sizeof e);
    e[0] = 8;
    put16(e + 2, ip_checksum(e, sizeof e));
    for (uint32_t k = 0; k < n; ++k) {
        phone_ip(i, 1, (AP_IP & 0xffffff00u) + 100u + k, AP_IP, e, sizeof e);
    }
}

// What an earlier reset leaves in the watchdog: 1 after USB disk mode, 2 after a start
// that a watchdog caused, 3 after one that the guard caused. Each reads as enabled
// with no time left.
void ctr_watchdog(int before) {
    znc_fake_reboot();
    znc_fake_watchdog.ctrl = WATCHDOG_CTRL_ENABLE_BITS;
    znc_fake_watchdog.load = 0;
    znc_fake_watchdog.reason = WATCHDOG_REASON_TIMER_BITS;
    uint32_t words[3] = {0, 0, before == 2 ? 0x6ab73121u : 0};
    if (before == 3) {
        znc_prepare(ZNC_CALLER_UNATTENDED, ZNC_STEP_RADIO, words);
    }
    znc_fake_watchdog.scratch[0] = words[0];
    znc_fake_watchdog.scratch[1] = words[1];
    znc_fake_watchdog.scratch[4] = words[2];
    znc_boot();
    uint8_t caller, step;
    bool earlier;
    if (znc_report(&caller, &step, &earlier) != (before == 3)) {
        defect("the boot read another cause");
    }
}

void ctr_watchdog_now(uint32_t w[4]) {
    w[0] = znc_fake_watchdog.ctrl;
    w[1] = znc_fake_watchdog.load;
    w[2] = znc_fake_watchdog.scratch[0];
    w[3] = znc_fake_watchdog.scratch[4];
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

// ---- the read on the air ------------------------------------------------------------

// Linked with --wrap (micropython.mk): once the hook has failed, the radio has no power.
int __real_zeniba_ap_after_up(cyw43_ll_t *ll);
int __wrap_zeniba_ap_after_up(cyw43_ll_t *ll);
int __wrap_zeniba_ap_after_up(cyw43_ll_t *ll) {
    int rc = __real_zeniba_ap_after_up(ll);
    if (rc != 0 && chip.power && !chip.stuck) {
        defect("the radio has power after a failed read on the air");
    }
    return rc;
}

// NO_DHCP: the access point's DHCP server does not start.
int __real_zrb_dhcp_start(void);
int __wrap_zrb_dhcp_start(void);
int __wrap_zrb_dhcp_start(void) {
    return chip.quirks & QUIRK_NO_DHCP ? -1 : __real_zrb_dhcp_start();
}

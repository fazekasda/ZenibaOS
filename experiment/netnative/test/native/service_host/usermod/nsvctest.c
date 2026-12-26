// SPDX-License-Identifier: Apache-2.0
//
// `_nsvctest`: the host board side of the production `zeniba_netsvc` service
// (N45). The production service, Settings binding, handover, facade,
// operation tables, Rust rules, network leaves, lwIP core and Mbed TLS are
// compiled unchanged. This module supplies only what the badge supplies:
//
//   network.WLAN(0)   a dummy module, so ensure_radio_driver() passes; it
//                     initialises the pinned lwIP core.
//   radio driver      the pinned cyw43.h types with a fake driver that joins
//                     immediately, brings the netif link up, and reports the
//                     netif's address as CYW43_LINK_UP, as cyw43_lwip.c does.
//   port lock         CYW43_THREAD_ENTER/EXIT as a recursive depth, like
//                     pendsv_suspend() on the badge; lwIP core entry checks
//                     it, as LWIP_ASSERT_CORE_LOCKED does on the device.
//   wire              an IP-layer netif whose output goes to a queue; a DHCP
//                     server leases 10.0.0.100/24 and a DNS responder answers
//                     tls.test with 10.0.0.2.
//   clock             deterministic ticks and a fixed 2026-01-01 UTC date,
//                     so the N36 test certificates are inside their window.
//   Mbed TLS          deterministic mbedtls_hardware_poll and the platform
//                     calloc/free/time hooks the pinned rp2 configuration
//                     names. Live blocks are counted for the shutdown check.
//   runtime ports     zi_port_*, zl_modules, supervisor stubs, zo/zno port
//                     locks and the unused LED entry points of the Rust lib.
//   driver waits      the fake power-up and join wait like cyw43_delay_ms():
//                     with the port lock held, running CYW43_EVENT_POLL_HOOK,
//                     which is the production zeniba_cyw43_event_hook(). A
//                     test can make a KeyboardInterrupt pending in a chosen
//                     wait, as a Ctrl-C from the USB console does.
//   watchdog          the cover's RP2350 registers as plain memory (fakehw/
//                     of the shutdown_cover test); the fake leave records
//                     what the cover held while the radio left.
//
// The CTF12 access point test (../../ctf_radio) defines ZNSVC_CHIP. The pinned
// driver then runs itself, above a fake of its bus and firmware calls that this
// name gives, and the fakes marked with it here are left out.
//
// The test controls and observations are `_nsvctest` functions below. No
// SSID key is returned or printed.

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "py/obj.h"
#include "py/runtime.h"
#include "py/mperrno.h"
#include "py/mphal.h"

#include "lwip/dhcp.h"
#include "lwip/dns.h"
#include "lwip/init.h"
#include "lwip/ip4.h"
#include "lwip/ip4_addr.h"
#include "lwip/netif.h"
#include "lwip/pbuf.h"
#include "lwip/priv/tcp_priv.h"
#include "lwip/prot/dhcp.h"
#include "lwip/tcp.h"
#include "lwip/timeouts.h"
#include "lwip/udp.h"

#include "mbedtls/platform_time.h"

#include "cyw43.h"
#include "pico/multicore.h"

#include "net_abi.h"
#include "modznet.h"
#include "profile_vfs.h"
#include "trust.h"
#include "zeniba_ipc_py.h"
#include "zeniba_loader.h"
#include "zeniba_net_cover.h"
#include "zeniba_net_life.h"
#include "zeniba_net_service.h"
#include "zeniba_relay.h"
#include "znc_fake_hw.h"
#include "zeniba_ops.h"
#include "zeniba_supervisor.h"

#include "zeniba_net_legacy.h"

#ifdef ZSVC_WORKFLOW
#include "mbedtls/ctr_drbg.h"
#include "mbedtls/entropy.h"
#include "mbedtls/pk.h"
#include "mbedtls/sha256.h"
#include "mbedtls/ssl.h"
#include "mbedtls/x509_crt.h"

#include "zeniba_net_handover.h"
static void workflow_peer_step(void);
#endif

// The production service exports these to the Rust transfer table and the
// tests; they are not in zeniba_net_service.h.
int32_t zns_dns_start(uint32_t slot, const uint8_t *host, uint32_t len);
int32_t zns_dns_poll(uint32_t slot, uint32_t *addr);
void zns_dns_cancel(uint32_t slot);
uint32_t znx_xfer_live_count(void);
uint32_t znx_xfer_held(void);

// ---- deterministic clock and random numbers ---------------------------------

#define DEFAULT_UTC 1767225600LL // 2026-01-01T00:00:00Z, synthetic
static int64_t fixed_utc = DEFAULT_UTC;
static uint32_t ticks_ms = 1000;
static uint32_t rand_state = 1;

unsigned int znsvc_rand(void) {
    rand_state = rand_state * 1103515245u + 12345u;
    return rand_state >> 8;
}

uint32_t znsvctest_ticks_ms(void) {
    return ticks_ms;
}

uint64_t znsvctest_time_ns(void) {
    return (uint64_t)fixed_utc * 1000000000ULL + (uint64_t)ticks_ms * 1000000ULL;
}

u32_t sys_now(void) {
    return ticks_ms;
}

time_t rp2_rtctime_seconds(time_t *timer) {
    time_t now = (time_t)(fixed_utc + ticks_ms / 1000u);
    if (timer != NULL) {
        *timer = now;
    }
    return now;
}

mbedtls_ms_time_t mbedtls_ms_time(void) {
    return (mbedtls_ms_time_t)fixed_utc * 1000 + (mbedtls_ms_time_t)ticks_ms;
}

// ---- Mbed TLS platform hooks ------------------------------------------------

static uint32_t entropy_calls;
static size_t mbed_live;
static uint32_t entropy_state = 0x5eedu;

int mbedtls_hardware_poll(void *data, unsigned char *output, size_t len, size_t *olen) {
    (void)data;
    entropy_calls++;
    for (size_t i = 0; i < len; i++) {
        entropy_state = entropy_state * 1664525u + 1013904223u;
        output[i] = (unsigned char)(entropy_state >> 24);
    }
    if (olen != NULL) {
        *olen = len;
    }
    return 0;
}

void *m_tracked_calloc(size_t nmemb, size_t size) {
    void *p = calloc(nmemb, size);
    if (p != NULL) {
        mbed_live++;
    }
    return p;
}

void m_tracked_free(void *ptr) {
    if (ptr != NULL) {
        mbed_live--;
        free(ptr);
    }
}

// ---- recursive port lock ----------------------------------------------------

static int lock_depth;
static uint32_t scan_calls; // cyw43_wifi_scan() of the fake driver
static uint32_t lock_violations;
static const char *lock_where = "";

void znsvc_lock_enter(void) {
    lock_depth++;
}

void znsvc_lock_exit(void) {
    if (lock_depth <= 0) {
        lock_violations++;
        lock_where = "exit without enter";
        return;
    }
    lock_depth--;
}

void znsvc_core_locked(void) {
    if (lock_depth <= 0) {
        lock_violations++;
        lock_where = "lwIP entered without the port lock";
    }
}

#ifndef ZNSVC_CHIP
// `_nsvctest.set_core` moves the thread; every other port stays on core 0.
static int test_core;
int get_core_num(void) {
    return test_core;
}
#endif

// ---- runtime port functions ------------------------------------------------

MP_REGISTER_ROOT_POINTER(mp_obj_t nsvctest_roots[ZO_SLOTS * ZO_PER_SLOT]);

#ifndef ZNSVC_CHIP
// The instance bound to this thread: `bind` of the workflow port, `instance`
// of the service host port.
static bool wf_bound;
static uint8_t wf_bound_slot;
static uint32_t wf_bound_generation;
#endif

uint32_t zo_port_lock(void) {
    return 0;
}

void zo_port_unlock(uint32_t state) {
    (void)state;
}

uint32_t zno_port_lock(void) {
    return 0;
}

void zno_port_unlock(uint32_t state) {
    (void)state;
}

#ifndef ZNSVC_CHIP
void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    if (!wf_bound) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance on this thread"));
    }
    *slot = wf_bound_slot;
    *generation = wf_bound_generation;
}
#endif // ZNSVC_CHIP

// What the service asks of the runtime (zeniba_loader.h, zeniba_relay.h). The
// workflow port takes the first three from zeniba_loader.c's test binding.
#ifndef ZSVC_WORKFLOW
int zl_port_current_slot(void) {
#ifdef ZNSVC_CHIP
    // The access point test keeps its app entered while it plays the shell.
    return -1;
#else
    return wf_bound ? wf_bound_slot : -1;
#endif
}

void zl_port_files_lock(void) {
}

void zl_port_files_unlock(void) {
}
#endif

// `_nsvctest.worker_ready`: false once a soft reset has retired core 1.
static bool host_worker_ready = true;

bool zr_worker_ready(void) {
    return host_worker_ready;
}

#ifdef ZSVC_WORKFLOW
// zns_tls_start() reads the trust anchor under the files lock. The port functions
// count the lock and the linker wraps count the anchor loads made with it held.
// The lock itself is zltest.c's (zltest_port.c). The badge's mutex is not
// recursive, so a lock taken while it is held is counted: there the core would
// wait for itself.
void zltest_files_lock(void);
void zltest_files_unlock(void);
zt_result_t __real_zt_load(zt_anchor_t *a);
static uint32_t files_depth, trust_loads, trust_loads_locked;
// The same for the saved-network files: a profile read, write or rename counts as
// locked when it took the lock.
static uint32_t files_taken, files_nested, profile_ios, profile_ios_locked;

void zl_port_files_lock(void) {
    files_nested += files_depth != 0;
    zltest_files_lock();
    files_depth++;
    files_taken++;
}

void zl_port_files_unlock(void) {
    files_depth--;
    zltest_files_unlock();
}

zt_result_t __wrap_zt_load(zt_anchor_t *a);
zt_result_t __wrap_zt_load(zt_anchor_t *a) {
    trust_loads++;
    trust_loads_locked += files_depth != 0;
    return __real_zt_load(a);
}

zpv_result_t __real_zpv_read(zpv_txn_t *t, zpv_name_t name, uint8_t *buf, size_t cap, size_t *len);
zpv_result_t __real_zpv_write(zpv_txn_t *t, zpv_name_t name, const uint8_t *data, size_t len);
zpv_result_t __real_zpv_rename(zpv_txn_t *t, zpv_name_t from, zpv_name_t to);

#define PROFILE_IO(call)                                        \
    uint32_t taken = files_taken;                               \
    zpv_result_t r = call;                                      \
    profile_ios++;                                              \
    profile_ios_locked += files_taken != taken && files_depth == 0; \
    return r

zpv_result_t __wrap_zpv_read(zpv_txn_t *t, zpv_name_t name, uint8_t *buf, size_t cap, size_t *len);
zpv_result_t __wrap_zpv_read(zpv_txn_t *t, zpv_name_t name, uint8_t *buf, size_t cap, size_t *len) {
    PROFILE_IO(__real_zpv_read(t, name, buf, cap, len));
}
zpv_result_t __wrap_zpv_write(zpv_txn_t *t, zpv_name_t name, const uint8_t *data, size_t len);
zpv_result_t __wrap_zpv_write(zpv_txn_t *t, zpv_name_t name, const uint8_t *data, size_t len) {
    PROFILE_IO(__real_zpv_write(t, name, data, len));
}
zpv_result_t __wrap_zpv_rename(zpv_txn_t *t, zpv_name_t from, zpv_name_t to);
zpv_result_t __wrap_zpv_rename(zpv_txn_t *t, zpv_name_t from, zpv_name_t to) {
    PROFILE_IO(__real_zpv_rename(t, from, to));
}
#endif

mp_obj_t *zi_port_roots(uint8_t slot) {
    return &MP_STATE_VM(nsvctest_roots)[slot * ZO_PER_SLOT];
}

#if !defined(ZSVC_WORKFLOW) && !defined(ZNSVC_CHIP)
mp_obj_t zl_modules(uint8_t slot) {
    (void)slot;
    return mp_const_none;
}

// No worker is launched by the service host test: a slot has an occupant only
// after `_nsvctest.instance`, and posts are refused as stale.
static uint32_t host_occupant[ZO_SLOTS];

uint32_t zeniba_sv_occupant(uint8_t slot) {
    return slot < ZO_SLOTS ? host_occupant[slot] : 0;
}

int32_t zeniba_sv_phase(uint8_t slot) {
    return slot < ZO_SLOTS ? ZENIBA_PHASE_FREE : ZENIBA_ERR_ARGUMENT;
}

int32_t zeniba_sv_post_event(uint8_t slot, uint32_t generation, uint16_t kind, uint32_t arg) {
    (void)generation;
    (void)kind;
    (void)arg;
    return slot < ZO_SLOTS ? ZENIBA_ERR_STALE : ZENIBA_ERR_ARGUMENT;
}
#endif

// The Rust staticlib carries the LED bring-up entry point in the same object
// as the scan exports; these satisfy it and are never called.
void zeniba_set_led(bool enabled) {
    (void)enabled;
}

void zeniba_wait_ms(uint32_t duration) {
    (void)duration;
}

#ifndef ZSVC_WORKFLOW
// The no_std Rust staticlib names the personality routine of its core
// unwind tables; the crate never unwinds, so an empty definition satisfies
// the linker. The workflow port compiles zsvtest.c, which provides it.
void rust_eh_personality(void) {
}
#endif

// ---- fake CYW43 driver and netif wire ---------------------------------------

#ifndef ZNSVC_CHIP
cyw43_t cyw43_state;

// The driver is up while cyw43_poll is set: cyw43_ensure_up() sets it when it
// powers the chip, and cyw43_deinit() clears it.
static void fake_poll(void) {
}
void (*cyw43_poll)(void);
#endif

#define WIRE_MAX 32
#define FRAME_MAX 1600

static struct {
    int link;
    bool powered;
    bool associated;
    uint32_t pm;
    int32_t rssi;
    uint8_t mac[6];
    uint8_t bssid[6];
    uint8_t ssid[32];
    uint8_t ssid_len;
    uint32_t auth;
    size_t key_len;
    uint32_t channel;
    uint32_t joins;
    uint32_t leaves;
    uint32_t pms;
    uint32_t power_ups; // cyw43_ensure_up() power-ups and firmware downloads
    int fail_status; // if nonzero, the next joins report this link status
    bool just_left;  // one observation reads down after a leave
} drv;

static struct {
    uint8_t data[FRAME_MAX];
    uint16_t len;
} wire[WIRE_MAX];
static int wire_n;
static uint32_t wire_dropped;

static bool lwip_ready;

#ifndef ZNSVC_CHIP
static err_t fake_output(struct netif *n, struct pbuf *p, const ip4_addr_t *dst) {
    (void)n;
    (void)dst;
    if (wire_n < WIRE_MAX && p->tot_len <= FRAME_MAX) {
        wire[wire_n].len = pbuf_copy_partial(p, wire[wire_n].data, p->tot_len, 0);
        wire_n++;
    } else {
        wire_dropped++;
    }
    return ERR_OK;
}
#endif

// The driver's waits. cyw43_delay_ms() spins with CYW43_THREAD_ENTER held by
// its caller and runs CYW43_EVENT_POLL_HOOK on every turn; three turns per
// wait are enough for the test to pick one.
#define FAKE_WAIT_TURNS 3
static struct {
    uint32_t turns;        // hook turns so far
    uint32_t interrupt_at; // make a KeyboardInterrupt pending at this turn, 0 never
    int depth_in_hook;     // the port lock depth at the last turn
} waits;

static void fake_wait(void) {
    for (int i = 0; i < FAKE_WAIT_TURNS; i++) {
        waits.turns++;
        if (waits.interrupt_at != 0 && waits.turns == waits.interrupt_at) {
            mp_sched_keyboard_interrupt();
        }
        waits.depth_in_hook = lock_depth;
        CYW43_EVENT_POLL_HOOK;
    }
}

// What the watchdog cover held when the fake radio left the network.
static struct {
    bool seen;
    bool armed;
    uint32_t ctrl;
    uint32_t load;
    uint32_t record;
    uint32_t check;
    uint32_t scratch4;
} at_leave;

#ifdef ZNSVC_CHIP
static uint16_t be16(const uint8_t *p);
static void put16(uint8_t *p, uint16_t v);
static void put32(uint8_t *p, uint32_t v);
static uint16_t ip_checksum(const uint8_t *p, int len);
#include ZNSVC_CHIP
#else
static err_t fake_netif_init(struct netif *n) {
    n->name[0] = 'w';
    n->name[1] = '0';
    n->output = fake_output;
    n->mtu = 1500;
    n->hwaddr_len = 6;
    memcpy(n->hwaddr, drv.mac, 6);
    n->flags = NETIF_FLAG_BROADCAST;
    return ERR_OK;
}

void cyw43_wifi_set_up(cyw43_t *self, int itf, bool up, uint32_t country) {
    (void)country;
    znsvc_lock_enter();
    if (up && itf == CYW43_ITF_STA) {
        if (self->itf_state == 0) {
            // Power-up and firmware download wait several hundred ms.
            fake_wait();
            drv.powered = true;
            drv.power_ups++;
            cyw43_poll = fake_poll;
            drv.pm = CYW43_DEFAULT_PM;
        }
        if ((self->itf_state & (1u << itf)) == 0) {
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
    znsvc_lock_exit();
}

int cyw43_wifi_pm(cyw43_t *self, uint32_t pm) {
    if (self->itf_state == 0) {
        return -CYW43_EPERM;
    }
    drv.pm = pm;
    drv.pms++;
    return 0;
}

int cyw43_wifi_join(cyw43_t *self, size_t ssid_len, const uint8_t *ssid, size_t key_len,
    const uint8_t *key, uint32_t auth_type, const uint8_t *bssid, uint32_t channel) {
    (void)key;
    (void)bssid;
    if (((self->itf_state >> CYW43_ITF_STA) & 1u) == 0) {
        return -CYW43_EPERM;
    }
    drv.joins++;
    // The join's ioctls and the PMK delay wait under the driver's lock.
    znsvc_lock_enter();
    fake_wait();
    znsvc_lock_exit();
    if (ssid_len <= sizeof(drv.ssid)) {
        memset(drv.ssid, 0, sizeof(drv.ssid));
        memcpy(drv.ssid, ssid, ssid_len);
        drv.ssid_len = (uint8_t)ssid_len;
    }
    drv.auth = auth_type;
    drv.key_len = key_len;
    drv.channel = channel;
    if (drv.fail_status != 0) {
        // A refused association: the driver accepted the call and reports
        // the refusal status on the next link_status() reading.
        drv.link = drv.fail_status;
        drv.associated = false;
        return 0;
    }
    drv.link = CYW43_LINK_JOIN;
    drv.associated = true;
    // Association: the driver's event handler brings the netif link up.
    znsvc_lock_enter();
    if ((self->itf_state & (1u << CYW43_ITF_STA)) != 0) {
        netif_set_link_up(&self->netif[CYW43_ITF_STA]);
    }
    znsvc_lock_exit();
    return 0;
}

// station.c's power off (K08): the netif goes and the chip loses its power.
void cyw43_deinit(cyw43_t *self) {
    znsvc_lock_enter();
    if (cyw43_poll != NULL) {
        if ((self->itf_state & (1u << CYW43_ITF_STA)) != 0) {
            struct netif *n = &self->netif[CYW43_ITF_STA];
            dhcp_stop(n);
            netif_remove(n);
        }
        self->itf_state = 0;
        cyw43_poll = NULL;
    }
    znsvc_lock_exit();
}

// station.c's probe and bus release (K08); no case here reaches them.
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
    (void)itf;
    if (cyw43_poll == NULL) {
        // The ioctl runs cyw43_ensure_up(): with the driver down it drops
        // the netifs, powers the chip and downloads its firmware first.
        znsvc_lock_enter();
        if ((self->itf_state & (1u << CYW43_ITF_STA)) != 0) {
            struct netif *n = &self->netif[CYW43_ITF_STA];
            dhcp_stop(n);
            netif_remove(n);
        }
        self->itf_state = 0;
        fake_wait();
        drv.powered = true;
        drv.power_ups++;
        cyw43_poll = fake_poll;
        znsvc_lock_exit();
    }
    at_leave.seen = true;
    at_leave.armed = znc_armed();
    at_leave.ctrl = znc_fake_watchdog.ctrl;
    at_leave.load = znc_fake_watchdog.load;
    at_leave.record = znc_fake_watchdog.scratch[0];
    at_leave.check = znc_fake_watchdog.scratch[1];
    at_leave.scratch4 = znc_fake_watchdog.scratch[4];
    drv.leaves++;
    drv.just_left = true;
    drv.link = CYW43_LINK_DOWN;
    drv.associated = false;
    znsvc_lock_enter();
    if ((self->itf_state & (1u << CYW43_ITF_STA)) != 0) {
        netif_set_link_down(&self->netif[CYW43_ITF_STA]);
    }
    znsvc_lock_exit();
    return 0;
}

int cyw43_wifi_get_rssi(cyw43_t *self, int32_t *rssi) {
    (void)self;
    *rssi = drv.rssi;
    return 0;
}

int cyw43_wifi_get_bssid(cyw43_t *self, uint8_t bssid[6]) {
    (void)self;
    memcpy(bssid, drv.bssid, 6);
    return 0;
}

int cyw43_wifi_get_mac(cyw43_t *self, int itf, uint8_t mac[6]) {
    (void)self;
    (void)itf;
    memcpy(mac, drv.mac, 6);
    return 0;
}

int cyw43_wifi_link_status(cyw43_t *self, int itf) {
    (void)self;
    (void)itf;
    return drv.link;
}

int cyw43_wifi_scan(cyw43_t *self, cyw43_wifi_scan_options_t *opts, void *env,
    int (*result_cb)(void *, const cyw43_ev_scan_result_t *)) {
    (void)opts;
    scan_calls++;
    self->wifi_scan_env = env;
    self->wifi_scan_cb = result_cb;
    self->wifi_scan_state = 1;
    return 0;
}

int cyw43_tcpip_link_status(cyw43_t *self, int itf) {
    if (lock_depth <= 0) {
        lock_violations++;
        lock_where = "link status read without the port lock";
    }
    if (drv.just_left) {
        // The driver events deliver the down state after a leave; a join
        // that follows at once still sees the link down for one observation.
        drv.just_left = false;
        return CYW43_LINK_DOWN;
    }
    struct netif *netif = &self->netif[itf];
    if ((netif->flags & (NETIF_FLAG_UP | NETIF_FLAG_LINK_UP)) ==
        (NETIF_FLAG_UP | NETIF_FLAG_LINK_UP)) {
        if (ip_2_ip4(&netif->ip_addr)->addr != 0) {
            return CYW43_LINK_UP;
        }
        return CYW43_LINK_NOIP;
    }
    return drv.link;
}
#endif // ZNSVC_CHIP

// ---- DHCP server and DNS responder on the wire ------------------------------

static struct {
    uint32_t server, mask, gateway, dns, offer, answer; // big-endian octets as host u32
    uint32_t discovers, offers, acks, naks, releases;
    uint32_t dns_queries, dns_answers;
    char last_dns[64];
    uint32_t ntp_queries, ntp_answers, ntp_utc, ntp_due;
    bool ntp_pending;
    uint8_t ntp_request[48];
    size_t ntp_request_len;
    uint8_t ntp_client[4];
    uint16_t ntp_client_port;
    uint8_t ntp_dst[4];
    uint16_t ntp_dst_port;
} srv;
// The DHCP server sees discovers but does not answer: a lease under way.
static bool dhcp_silent;

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static uint16_t be16(const uint8_t *p) {
    return (uint16_t)(p[0] << 8 | p[1]);
}

static void put16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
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

static void wire_input(const uint8_t *frame, uint16_t len) {
#ifdef ZNSVC_CHIP
    chip_station_input(frame, len);
    return;
#endif
    znsvc_lock_enter();
    struct netif *n = &cyw43_state.netif[CYW43_ITF_STA];
    struct pbuf *p = pbuf_alloc(PBUF_RAW, len, PBUF_RAM);
    if (p != NULL) {
        pbuf_take(p, frame, len);
        if (n->input(p, n) != ERR_OK) {
            pbuf_free(p);
        }
    }
    znsvc_lock_exit();
}

static void dhcp_reply(const uint8_t *req, int type) {
    static uint8_t f[20 + 8 + 300];
    memset(f, 0, sizeof(f));
    uint8_t *b = f + 28;
    b[0] = 2; // BOOTREPLY
    b[1] = 1;
    b[2] = 6;
    memcpy(b + 4, req + 4, 4);    // xid
    memcpy(b + 10, req + 10, 2);  // flags
    if (type != DHCP_NAK) {
        put32(b + 16, srv.offer); // yiaddr
    }
    memcpy(b + 28, req + 28, 16); // chaddr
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
    f[25] = (uint8_t)(len - 20); // UDP checksum 0: none, valid for IPv4
    wire_input(f, (uint16_t)len);
}

static bool dns_query_name(const uint8_t *q, int qlen, char *name, size_t cap) {
    const uint8_t *f = q + 28;
    const uint8_t *end = q + qlen;
    if (qlen < 28 + 12) {
        return false;
    }
    const uint8_t *p = f + 12;
    size_t n = 0;
    while (p < end && *p != 0) {
        unsigned l = *p++;
        if (l > 63 || p + l > end || n + l + 2 > cap) {
            return false;
        }
        if (n != 0) {
            name[n++] = '.';
        }
        memcpy(name + n, p, l);
        n += l;
        p += l;
    }
    if (p >= end) {
        return false;
    }
    name[n] = 0;
    return p + 5 <= end;
}

static void dns_reply(const uint8_t *q, int qlen) {
    static uint8_t f[FRAME_MAX];
    const uint8_t *qd = q + 28;
    const uint8_t *s = qd + 12;
    const uint8_t *end = q + qlen;
    const uint8_t *p = s;
    while (p < end && *p != 0) {
        p += 1 + *p;
    }
    if (p + 5 > end) {
        return;
    }
    unsigned qname_len = (unsigned)(p + 5 - s);
    memset(f, 0, sizeof(f));
    uint8_t *d = f + 28;
    memcpy(d, qd, 2); // transaction ID
    put16(d + 2, 0x8180);
    put16(d + 4, 1);
    put16(d + 6, 1);
    memcpy(d + 12, s, qname_len);
    uint8_t *a = d + 12 + qname_len;
    put16(a, 0xc00c);
    put16(a + 2, 1); // A
    put16(a + 4, 1); // IN
    put32(a + 6, 300);
    put16(a + 10, 4);
    put32(a + 12, srv.answer); // tls.test peer address
    unsigned dns_len = 12 + qname_len + 16;
    unsigned total = 28 + dns_len;
    f[0] = 0x45;
    put16(f + 2, (uint16_t)total);
    f[8] = 64;
    f[9] = 17;
    put32(f + 12, srv.dns);
    memcpy(f + 16, q + 12, 4); // back to the query's source address
    put16(f + 10, ip_checksum(f, 20));
    put16(f + 20, 53);
    memcpy(f + 22, q + 20, 2); // to the query's source port
    put16(f + 24, (uint16_t)(8 + dns_len));
    wire_input(f, (uint16_t)total);
    srv.dns_answers++;
}

static void ntp_reply_pending(void) {
    if (!srv.ntp_pending || (int32_t)(ticks_ms - srv.ntp_due) < 0) {
        return;
    }
    static uint8_t f[28 + 48];
    memset(f, 0, sizeof(f));
    unsigned total = 28 + 48;
    f[0] = 0x45;
    put16(f + 2, (uint16_t)total);
    f[8] = 64;
    f[9] = 17;
    put32(f + 12, srv.answer);
    memcpy(f + 16, srv.ntp_client, 4);
    put16(f + 10, ip_checksum(f, 20));
    put16(f + 20, 123);
    put16(f + 22, srv.ntp_client_port);
    put16(f + 24, 8 + 48);
    uint8_t *d = f + 28;
    d[0] = 0x24; // LI 0, VN 4, mode 4 (server)
    d[1] = 2;    // stratum 2
    if (srv.ntp_request_len >= 48) {
        memcpy(d + 24, srv.ntp_request + 40, 8); // origin: the request's cookie
    }
    put32(d + 40, srv.ntp_utc + 2208988800u); // transmit seconds
    put32(d + 44, 0x80000000u);               // transmit fraction .5 s
    srv.ntp_pending = false;
    srv.ntp_answers++;
    wire_input(f, (uint16_t)total);
}

// Answers DHCP requests, DNS queries and NTP queries on the wire. Replies can
// make lwIP send the next message, so it repeats until the wire stays empty.
static void serve(void) {
    static uint8_t frames[WIRE_MAX][FRAME_MAX];
    static int lens[WIRE_MAX];
    int rounds = 8;
#ifdef ZNSVC_CHIP
    chip_step();
#endif
#ifdef ZSVC_WORKFLOW
    rounds = 64;
#endif
    ntp_reply_pending();
    for (int round = 0; round < rounds && wire_n > 0; round++) {
        int n = wire_n;
        for (int i = 0; i < n; i++) {
            memcpy(frames[i], wire[i].data, wire[i].len);
            lens[i] = wire[i].len;
        }
        wire_n = 0;
        for (int i = 0; i < n; i++) {
            const uint8_t *f = frames[i];
            int len = lens[i];
            if (len >= 28 + 8 && f[9] == 17 && be16(f + 22) == 123) {
                size_t plen = (size_t)len - 28u;
                srv.ntp_queries++;
                srv.ntp_request_len = plen < sizeof(srv.ntp_request) ? plen : sizeof(srv.ntp_request);
                memcpy(srv.ntp_request, f + 28, srv.ntp_request_len);
                memcpy(srv.ntp_client, f + 12, 4);
                srv.ntp_client_port = be16(f + 20);
                memcpy(srv.ntp_dst, f + 16, 4);
                srv.ntp_dst_port = be16(f + 22);
                srv.ntp_pending = true;
                srv.ntp_due = ticks_ms + 35; // 40 ms RTT on the 5 ms service step
                continue;
            }
            if (len >= 28 + 12 && f[9] == 17 && be16(f + 22) == 53) {
                char name[256];
                if (dns_query_name(f, len, name, sizeof(name))) {
                    srv.dns_queries++;
                    size_t nl = strlen(name);
                    if (nl >= sizeof(srv.last_dns)) {
                        nl = sizeof(srv.last_dns) - 1;
                    }
                    memcpy(srv.last_dns, name, nl);
                    srv.last_dns[nl] = 0;
                    if (name[0] != 0) {
                        dns_reply(f, len);
                    }
                }
                continue;
            }
            if (len < 28 + 240 || f[9] != 17 || f[23] != 67) {
#ifdef ZSVC_WORKFLOW
                // The HTTPS peer shares this lwIP stack: feed the client's
                // TCP frame back into the netif, where the listener accepts it
                // and the client receives its replies the same way.
                if (len >= 20 && f[9] == 6) {
                    wire_input(f, (uint16_t)len);
                }
#endif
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
                if (!dhcp_silent) {
                    srv.offers++;
                    dhcp_reply(req, DHCP_OFFER);
                }
            } else if (type == DHCP_REQUEST) {
                srv.acks++;
                dhcp_reply(req, DHCP_ACK);
            } else if (type == DHCP_RELEASE) {
                srv.releases++;
            }
        }
    }
}

static void radio_defaults(void) {
    static const uint8_t mac[6] = {0x28, 0xcd, 0xc1, 0x00, 0x00, 0x01};
    static const uint8_t bssid[6] = {0x02, 0x00, 0x00, 0xaa, 0xbb, 0xcc};
    memset(&drv, 0, sizeof(drv));
#ifdef ZNSVC_CHIP
    chip_reset();
#else
    memset(&cyw43_state, 0, sizeof(cyw43_state));
    cyw43_poll = NULL;
#endif
    memcpy(drv.mac, mac, 6);
    memcpy(drv.bssid, bssid, 6);
    drv.rssi = -55;
    drv.link = CYW43_LINK_DOWN;
    wire_n = 0;
    wire_dropped = 0;
    memset(&srv, 0, sizeof(srv));
    srv.server = 0x0a000001u;  // 10.0.0.1
    srv.mask = 0xffffff00u;    // 255.255.255.0
    srv.gateway = 0x0a000001u; // 10.0.0.1
    srv.dns = 0x0a000035u;     // 10.0.0.53
    srv.offer = 0x0a000064u;   // 10.0.0.100
    srv.answer = 0x0a000002u;  // tls.test -> 10.0.0.2 by default
    srv.ntp_utc = 1797120000u; // 2026-12-13T00:00:00Z, matches V1 time fixture
}

static void ensure_lwip(void) {
    if (!lwip_ready) {
        lwip_init();
        lwip_ready = true;
        radio_defaults();
    }
}

// ---- the dummy network module -----------------------------------------------

static mp_obj_t nw_wlan(mp_obj_t iface) {
    if (mp_obj_get_int(iface) != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("WLAN interface"));
    }
    ensure_lwip();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(nw_wlan_obj, nw_wlan);

static const mp_rom_map_elem_t nw_globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_network)},
    {MP_ROM_QSTR(MP_QSTR_WLAN), MP_ROM_PTR(&nw_wlan_obj)},
};
static MP_DEFINE_CONST_DICT(nw_globals, nw_globals_table);

const mp_obj_module_t nsvctest_network_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&nw_globals,
};
MP_REGISTER_MODULE(MP_QSTR_network, nsvctest_network_module);

// ---- test controls and observations -----------------------------------------

static mp_obj_t t_init(void) {
    ensure_lwip();
    ticks_ms = 1000;
    fixed_utc = DEFAULT_UTC;
    rand_state = 1;
    lock_depth = 0;
    lock_violations = 0;
    lock_where = "";
    entropy_calls = 0;
    mbed_live = 0;
    entropy_state = 0x5eedu;
    radio_defaults();
    memset(&waits, 0, sizeof(waits));
    memset(&at_leave, 0, sizeof(at_leave));
    dhcp_silent = false;
    // A power-on.
    znc_fake_powman.chip_reset = POWMAN_CHIP_RESET_HAD_POR_BITS;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_init_obj, t_init);

static mp_obj_t t_vm_start(void) {
    znb_reset();
    znl_reset();
    zns_vm_start();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_vm_start_obj, t_vm_start);

static mp_obj_t t_vm_end(void) {
    zo_shutdown();
    znl_reset();
    zns_vm_end();
    znb_reset();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_vm_end_obj, t_vm_end);

// The patched zeniba_soft_reset_begin() of the image after core 1 stopped
// (experiment/netnative/patches/runtime-shutdown-cover.patch).
static mp_obj_t t_soft_reset(void) {
    znc_arm(ZNC_CALLER_SOFT_RESET);
    znc_step(ZNC_STEP_OPERATIONS);
    zo_shutdown();
    znc_step(ZNC_STEP_NET_LIFE);
    znl_reset();
    zns_vm_end();
    znc_step(ZNC_STEP_ZNET);
    znb_reset();
    znc_disarm();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_soft_reset_obj, t_soft_reset);

// Make a KeyboardInterrupt pending in the n-th driver wait turn from now
// (0 cancels), as a Ctrl-C arriving over USB during the wait does.
static mp_obj_t t_interrupt_in_wait(mp_obj_t n_in) {
    mp_int_t n = mp_obj_get_int(n_in);
    waits.interrupt_at = n > 0 ? waits.turns + (uint32_t)n : 0;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_interrupt_in_wait_obj, t_interrupt_in_wait);

// (hook turns so far, port lock depth at the last turn, port lock depth now)
static mp_obj_t t_waits(void) {
    mp_obj_t items[3] = {
        mp_obj_new_int_from_uint(waits.turns),
        MP_OBJ_NEW_SMALL_INT(waits.depth_in_hook),
        MP_OBJ_NEW_SMALL_INT(lock_depth),
    };
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_waits_obj, t_waits);

// None, or what the cover held at the last radio leave: (armed, enabled,
// load us, step, record intact, scratch 4). Reading clears it.
static mp_obj_t t_leave_cover(void) {
    if (!at_leave.seen) {
        return mp_const_none;
    }
    at_leave.seen = false;
    mp_obj_t items[6] = {
        mp_obj_new_bool(at_leave.armed),
        mp_obj_new_bool((at_leave.ctrl & WATCHDOG_CTRL_ENABLE_BITS) != 0),
        mp_obj_new_int_from_uint(at_leave.load),
        MP_OBJ_NEW_SMALL_INT(at_leave.record & 0xffu),
        mp_obj_new_bool(at_leave.record != 0 && at_leave.check == (~at_leave.record ^ 0x9e3779b9u)),
        mp_obj_new_int_from_uint(at_leave.scratch4),
    };
    return mp_obj_new_tuple(6, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_leave_cover_obj, t_leave_cover);

// The watchdog now: (armed, enabled, load us, scratch 0, scratch 1,
// scratch 4, debug pause bits).
static mp_obj_t t_wdt(void) {
    mp_obj_t items[7] = {
        mp_obj_new_bool(znc_armed()),
        mp_obj_new_bool((znc_fake_watchdog.ctrl & WATCHDOG_CTRL_ENABLE_BITS) != 0),
        mp_obj_new_int_from_uint(znc_fake_watchdog.load),
        mp_obj_new_int_from_uint(znc_fake_watchdog.scratch[0]),
        mp_obj_new_int_from_uint(znc_fake_watchdog.scratch[1]),
        mp_obj_new_int_from_uint(znc_fake_watchdog.scratch[4]),
        mp_obj_new_int_from_uint(znc_fake_watchdog.ctrl & (WATCHDOG_CTRL_PAUSE_DBG0_BITS |
            WATCHDOG_CTRL_PAUSE_DBG1_BITS | WATCHDOG_CTRL_PAUSE_JTAG_BITS)),
    };
    return mp_obj_new_tuple(7, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_wdt_obj, t_wdt);

// A guest's machine.WDT as the SDK enables it, with this much time left;
// 0 turns the watchdog off again.
static mp_obj_t t_wdt_guest(mp_obj_t us_in) {
    uint32_t us = (uint32_t)mp_obj_get_int(us_in) & WATCHDOG_CTRL_TIME_BITS;
    znc_fake_watchdog.scratch[4] = us != 0 ? 0x6ab73121u : 0;
    znc_fake_watchdog.ctrl = us != 0 ? WATCHDOG_CTRL_ENABLE_BITS | us : 0;
    znc_fake_watchdog.load = us;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_wdt_guest_obj, t_wdt_guest);

// watchdog_reboot(0, SRAM_END, us) on its way, as zd_port_reboot() starts
// it for the USB disk eject: scratch 4 is 0 and the watchdog runs.
static mp_obj_t t_wdt_reboot(mp_obj_t us_in) {
    uint32_t us = (uint32_t)mp_obj_get_int(us_in) & WATCHDOG_CTRL_TIME_BITS;
    znc_fake_watchdog.scratch[4] = 0;
    znc_fake_watchdog.ctrl = WATCHDOG_CTRL_ENABLE_BITS | us;
    znc_fake_watchdog.load = us;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_wdt_reboot_obj, t_wdt_reboot);

// Whether the watchdog as it stands resets the chip within us microseconds.
static mp_obj_t t_wdt_fires(mp_obj_t us_in) {
    return mp_obj_new_bool(znc_fake_fires_within((uint32_t)mp_obj_get_int(us_in)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_wdt_fires_obj, t_wdt_fires);

// A guest's words in watchdog scratch 0 and 1, as machine.mem_backup
// writes them.
static mp_obj_t t_guest_scratch(mp_obj_t w0_in, mp_obj_t w1_in) {
    znc_fake_watchdog.scratch[0] = (uint32_t)mp_obj_get_int_truncated(w0_in);
    znc_fake_watchdog.scratch[1] = (uint32_t)mp_obj_get_int_truncated(w1_in);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_guest_scratch_obj, t_guest_scratch);

// cyw43_deinit(): the station netif goes, the chip is powered down and the
// driver is down (cyw43_poll NULL) until the next cyw43_ensure_up().
static mp_obj_t t_radio_down(void) {
#ifdef ZNSVC_CHIP
    cyw43_deinit(&cyw43_state);
    return mp_const_none;
#endif
    znsvc_lock_enter();
    if ((cyw43_state.itf_state & (1u << CYW43_ITF_STA)) != 0) {
        struct netif *n = &cyw43_state.netif[CYW43_ITF_STA];
        dhcp_stop(n);
        netif_remove(n);
    }
    cyw43_state.itf_state = 0;
    znsvc_lock_exit();
    cyw43_poll = NULL;
    drv.powered = false;
    drv.associated = false;
    drv.link = CYW43_LINK_DOWN;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_radio_down_obj, t_radio_down);

// (driver up, chip powered, power-ups so far).
static mp_obj_t t_radio(void) {
    mp_obj_t items[3] = {mp_obj_new_bool(cyw43_poll != NULL), mp_obj_new_bool(drv.powered),
        mp_obj_new_int_from_uint(drv.power_ups)};
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_radio_obj, t_radio);

// Hold (True) or answer (False) DHCP discovers.
static mp_obj_t t_dhcp_hold(mp_obj_t on_in) {
    dhcp_silent = mp_obj_is_true(on_in);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_dhcp_hold_obj, t_dhcp_hold);

// A chip reset as the badge shows it (znc_fake_chip_reset): True is the
// watchdog's timer, which leaves the watchdog spent (ENABLE, TIME 0); False
// a RESET press; 2 a forced reset (machine.reset()). Scratch registers
// survive; the cover's RAM and the service's once-per-boot state start over
// as after a reboot. powman's chip_reset keeps the HAD_POR or HAD_RUN_LOW of
// the reset that started the boot chain across a watchdog reset.
static mp_obj_t t_hw_reset(mp_obj_t kind_in) {
    int kind = mp_obj_is_bool(kind_in) ? (kind_in == mp_const_true ? ZNC_FAKE_TIMER : ZNC_FAKE_RUN_PIN) :
        (int)mp_obj_get_int(kind_in);
    znc_fake_chip_reset(kind);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_hw_reset_obj, t_hw_reset);

// Put back the scratch registers as the cover had written them during the
// last radio leave: what a hang in that leave leaves for the next boot.
static mp_obj_t t_restore_leave_record(void) {
    znc_fake_watchdog.scratch[0] = at_leave.record;
    znc_fake_watchdog.scratch[1] = at_leave.check;
    znc_fake_watchdog.scratch[4] = at_leave.scratch4;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_restore_leave_record_obj, t_restore_leave_record);

static mp_obj_t t_advance(mp_obj_t ms_in) {
    mp_int_t ms = mp_obj_get_int(ms_in);
    if (ms < 0 || ms > 600000) {
        mp_raise_ValueError(MP_ERROR_TEXT("ms"));
    }
    while (ms > 0) {
        uint32_t step = ms > 100 ? 100u : (uint32_t)ms;
        ticks_ms += step;
        serve();
        znsvc_lock_enter();
        sys_check_timeouts();
        znsvc_lock_exit();
        serve();
#ifdef ZSVC_WORKFLOW
        workflow_peer_step();
        serve();
#endif
        ms -= step;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_advance_obj, t_advance);

static mp_obj_t int_u(uint32_t v) {
    return mp_obj_new_int_from_uint(v);
}

static mp_obj_t t_stats(void) {
    zns_stats_t s = zns_stats();
    mp_obj_t items[6] = {int_u(s.steps), int_u(s.starts), int_u(s.shutdowns),
        int_u(s.reconfigs), int_u(s.epoch_changes), int_u(s.publishes)};
    return mp_obj_new_tuple(6, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_stats_obj, t_stats);

static mp_obj_t t_running(void) {
    return mp_obj_new_bool(zns_running());
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_running_obj, t_running);

static mp_obj_t t_published(void) {
    zn_link_snapshot_t snap;
    if (!znb_last(&snap)) {
        return mp_const_none;
    }
    mp_obj_t items[17] = {
        int_u(snap.interface_epoch),
        int_u(snap.sequence),
        int_u(snap.valid),
        mp_obj_new_bytes(snap.address, 4),
        mp_obj_new_bytes(snap.netmask, 4),
        mp_obj_new_bytes(snap.gateway, 4),
        mp_obj_new_bytes(snap.dns, 4),
        mp_obj_new_bytes(snap.ssid, snap.ssid_length),
        mp_obj_new_bytes(snap.mac, 6),
        mp_obj_new_bytes(snap.bssid, 6),
        MP_OBJ_NEW_SMALL_INT(snap.rssi),
        int_u(snap.channel),
        int_u(snap.mode),
        int_u(snap.phase),
        int_u(snap.cause),
        int_u(snap.dhcp),
        int_u(snap.power_save),
    };
    return mp_obj_new_tuple(17, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_published_obj, t_published);

static mp_obj_t t_driver(void) {
    mp_obj_t items[8] = {int_u(drv.joins), int_u(drv.leaves),
        mp_obj_new_bytes(drv.ssid, drv.ssid_len), int_u(drv.auth),
        int_u((uint32_t)drv.key_len), int_u(drv.pm), mp_obj_new_bool(drv.associated),
        MP_OBJ_NEW_SMALL_INT(drv.link)};
    return mp_obj_new_tuple(8, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_driver_obj, t_driver);

// scan_radio() -> (scans the driver was asked for, interfaces that are up).
static mp_obj_t t_scan_radio(void) {
    mp_obj_t items[2] = {int_u(scan_calls), int_u((uint32_t)cyw43_state.itf_state)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_scan_radio_obj, t_scan_radio);

// scan_done(ssid): the running driver scan hears one open network and ends.
static mp_obj_t t_scan_done(mp_obj_t ssid_in) {
    size_t n;
    const char *ssid = mp_obj_str_get_data(ssid_in, &n);
    cyw43_ev_scan_result_t res;
    memset(&res, 0, sizeof res);
    if (cyw43_state.wifi_scan_state != 1 || n > sizeof res.ssid) {
        mp_raise_ValueError(MP_ERROR_TEXT("scan"));
    }
    memcpy(res.ssid, ssid, n);
    res.ssid_len = (uint8_t)n;
    res.channel = 6;
    res.rssi = -40;
    cyw43_state.wifi_scan_cb(cyw43_state.wifi_scan_env, &res);
    cyw43_state.wifi_scan_state = 2;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_scan_done_obj, t_scan_done);

static mp_obj_t t_dhcp(void) {
    mp_obj_t items[5] = {int_u(srv.discovers), int_u(srv.offers), int_u(srv.acks),
        int_u(srv.naks), int_u(srv.releases)};
    return mp_obj_new_tuple(5, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_dhcp_obj, t_dhcp);

static mp_obj_t t_dns(void) {
    mp_obj_t items[3] = {int_u(srv.dns_queries), int_u(srv.dns_answers),
        mp_obj_new_str(srv.last_dns, strlen(srv.last_dns))};
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_dns_obj, t_dns);

static int tcp_live(void) {
    int n = 0;
    for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
        n++;
    }
    for (struct tcp_pcb *p = tcp_tw_pcbs; p != NULL; p = p->next) {
        n++;
    }
    for (struct tcp_pcb *p = tcp_bound_pcbs; p != NULL; p = p->next) {
        n++;
    }
    for (struct tcp_pcb_listen *p = tcp_listen_pcbs.listen_pcbs; p != NULL; p = p->next) {
        n++;
    }
    return n;
}

static mp_obj_t t_runtime(void) {
    znsvc_lock_enter();
    int tcp = tcp_live();
    znsvc_lock_exit();
    mp_obj_t items[7] = {
        int_u(entropy_calls),
        int_u((uint32_t)mbed_live),
        MP_OBJ_NEW_SMALL_INT(tcp),
        int_u(lock_violations),
        int_u(wire_dropped),
        int_u(znx_xfer_live_count()),
        int_u(znx_xfer_held()),
    };
    return mp_obj_new_tuple(7, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_runtime_obj, t_runtime);

static mp_obj_t t_dns_start(mp_obj_t host) {
    size_t len = 0;
    const char *name = mp_obj_str_get_data(host, &len);
    int32_t rc = zns_dns_start(0, (const uint8_t *)name, (uint32_t)len);
    return MP_OBJ_NEW_SMALL_INT(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_dns_start_obj, t_dns_start);

static mp_obj_t t_dns_poll(void) {
    uint32_t addr = 0;
    int32_t rc = zns_dns_poll(0, &addr);
    if (rc == 1) {
        mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(rc), mp_obj_new_bytes((const uint8_t *)&addr, 4)};
        return mp_obj_new_tuple(2, items);
    }
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(rc), mp_const_none};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_dns_poll_obj, t_dns_poll);

static mp_obj_t t_dns_cancel(void) {
    zns_dns_cancel(0);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_dns_cancel_obj, t_dns_cancel);

static mp_obj_t t_trust_load(void) {
    static zt_anchor_t anchor;
    zt_result_t r = zt_load(&anchor);
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(r), int_u(anchor.len)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_trust_load_obj, t_trust_load);


#ifdef ZSVC_WORKFLOW
// ---- workflow bridge --------------------------------------------------------

static mp_obj_t t_set_ticks(mp_obj_t ms_in) {
    mp_int_t ms = mp_obj_get_int(ms_in);
    if (ms < 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("ms"));
    }
    ticks_ms = (uint32_t)ms;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_set_ticks_obj, t_set_ticks);

static mp_obj_t t_bind(mp_obj_t slot_in, mp_obj_t gen_in) {
    mp_int_t slot = mp_obj_get_int(slot_in);
    if (slot < 0) {
        wf_bound = false;
        wf_bound_slot = 0;
        wf_bound_generation = 0;
    } else {
        wf_bound = true;
        wf_bound_slot = (uint8_t)slot;
        wf_bound_generation = (uint32_t)mp_obj_get_int_truncated(gen_in);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_bind_obj, t_bind);

static mp_obj_t t_runtime_init(void) {
    zo_reset();
    for (uint8_t slot = 0; slot < ZO_SLOTS; ++slot) {
        for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
            zi_port_roots(slot)[i] = MP_OBJ_NULL;
        }
    }
    wf_bound = false;
    wf_bound_slot = 0;
    wf_bound_generation = 0;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_runtime_init_obj, t_runtime_init);

static mp_obj_t t_teardown(mp_obj_t slot_in) {
    uint8_t slot = (uint8_t)mp_obj_get_int(slot_in);
    if (slot >= ZO_SLOTS) {
        mp_raise_ValueError(MP_ERROR_TEXT("slot"));
    }
    (void)zo_stop_slot(slot);
    (void)znl_stop_slot(slot);
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        zi_port_roots(slot)[i] = MP_OBJ_NULL;
    }
    if (wf_bound && wf_bound_slot == slot) {
        wf_bound = false;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_teardown_obj, t_teardown);

static mp_obj_t t_owner_stopped(mp_obj_t slot_in, mp_obj_t gen_in) {
    znlg_owner_stopped((uint8_t)mp_obj_get_int(slot_in), (uint32_t)mp_obj_get_int_truncated(gen_in));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_owner_stopped_obj, t_owner_stopped);

static mp_obj_t t_post_ready(void) {
    bool posted = false;
    uint32_t now_us = ticks_ms * 1000u;
    for (uint8_t slot = 0; slot < ZO_SLOTS; ++slot) {
        uint32_t generation, handle;
        while (zo_next_ready(slot, now_us, &generation, &handle)) {
            if (zeniba_sv_post_event(slot, generation, ZENIBA_EVENT_OPERATION, handle) != ZENIBA_OK) {
                zo_unpost(handle);
                break;
            }
            posted = true;
        }
    }
    return mp_obj_new_bool(posted);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_post_ready_obj, t_post_ready);

static mp_obj_t t_is_native_op(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t handle_in) {
    uint8_t slot = (uint8_t)mp_obj_get_int(slot_in);
    uint32_t gen = (uint32_t)mp_obj_get_int_truncated(gen_in);
    uint32_t handle = (uint32_t)mp_obj_get_int_truncated(handle_in);
    return mp_obj_new_bool(zo_live(handle, slot, gen));
}
static MP_DEFINE_CONST_FUN_OBJ_3(t_is_native_op_obj, t_is_native_op);

static mp_obj_t t_deliver(mp_obj_t slot_in, mp_obj_t gen_in, mp_obj_t handle_in) {
    uint8_t slot = (uint8_t)mp_obj_get_int(slot_in);
    uint32_t gen = (uint32_t)mp_obj_get_int_truncated(gen_in);
    uint32_t handle = (uint32_t)mp_obj_get_int_truncated(handle_in);
    uint8_t kind = 0;
    if (zo_deliver(handle, slot, gen, ticks_ms * 1000u, &kind) != ZO_OK) {
        return mp_const_none;
    }
    mp_obj_t callback = zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)];
    if (callback == MP_OBJ_NULL) {
        return mp_const_none;
    }
    mp_obj_t ctx_items[2] = {MP_OBJ_NEW_SMALL_INT(slot), mp_obj_new_int_from_uint(gen)};
    mp_obj_t ctx = mp_obj_new_tuple(2, ctx_items);
    mp_obj_t args[2] = {ctx, mp_obj_new_int_from_uint(handle)};
    mp_obj_t result = mp_call_function_n_kw(callback, 2, 0, args);
    if (!zo_live(handle, slot, gen)) {
        zi_port_roots(slot)[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
    }
    return result;
}
static MP_DEFINE_CONST_FUN_OBJ_3(t_deliver_obj, t_deliver);

static mp_obj_t t_handover(void) {
    znh_stats_t s = znh_stats();
    mp_obj_t items[11] = {
        int_u(s.steps), int_u(s.opened), int_u(s.open_refused), int_u(s.open_failed),
        int_u(s.installed), int_u(s.install_failed), int_u(s.install_stale), int_u(s.posts),
        int_u(s.post_full), int_u(s.post_stale), int_u(s.dropped),
    };
    return mp_obj_new_tuple(11, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_handover_obj, t_handover);

static mp_obj_t t_legacy(void) {
    znlg_stats_t s = znlg_stats();
    mp_obj_t items[9] = {
        int_u(s.opened), int_u(s.refused), int_u(s.op_refused), int_u(s.op_released),
        int_u(s.rolled_back), int_u(s.notified), int_u(s.direct_posts), int_u(s.signals),
        int_u(s.stale),
    };
    return mp_obj_new_tuple(9, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_legacy_obj, t_legacy);

static mp_obj_t t_set_dns_ip(mp_obj_t addr_in) {
    mp_buffer_info_t b;
    mp_get_buffer_raise(addr_in, &b, MP_BUFFER_READ);
    if (b.len != 4) {
        mp_raise_ValueError(MP_ERROR_TEXT("four bytes"));
    }
    const uint8_t *p = (const uint8_t *)b.buf;
    srv.answer = ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_set_dns_ip_obj, t_set_dns_ip);

static mp_obj_t t_set_utc(mp_obj_t sec_in) {
    fixed_utc = (int64_t)mp_obj_get_int_truncated(sec_in);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_set_utc_obj, t_set_utc);

static mp_obj_t t_set_join_failure(mp_obj_t status_in) {
    drv.fail_status = (int)mp_obj_get_int(status_in);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_set_join_failure_obj, t_set_join_failure);

static mp_obj_t t_ntp_state(void) {
    mp_obj_t items[6] = {
        int_u(srv.ntp_queries), int_u(srv.ntp_answers),
        mp_obj_new_bytes(srv.ntp_request, srv.ntp_request_len),
        int_u((uint32_t)srv.ntp_request_len),
        mp_obj_new_bytes(srv.ntp_dst, 4),
        int_u((uint32_t)srv.ntp_dst_port),
    };
    return mp_obj_new_tuple(6, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_ntp_state_obj, t_ntp_state);

// ---- paced verified-TLS HTTPS peer (N40 fixture) ----------------------------

#define WF_BODY_MAX 65536
#define WF_REQ_MAX 1024
#define WF_SERVERS 4
#define WF_SRV_IN 8192
#define WF_SRV_INFLIGHT (2 * TCP_MSS)
#define WF_PORT_HTTPS 8443

typedef struct {
    struct tcp_pcb *pcb;
    bool active, ready, broken, fin, responded;
    mbedtls_ssl_context ssl;
    uint8_t in[WF_SRV_IN];
    size_t in_len;
    uint8_t req[WF_REQ_MAX];
    size_t req_len;
    uint8_t resp[WF_BODY_MAX + 4096];
    size_t resp_len, resp_off, pending;
    uint16_t peer_port;
    int last_ret;
} wf_hsrv_t;

static wf_hsrv_t wf_srv[WF_SERVERS];
static unsigned wf_accepted;
static size_t wf_pace = 128;
static bool wf_chunked;
static size_t wf_chunk = 1024;
static uint8_t wf_body[WF_BODY_MAX];
static size_t wf_body_len;
static struct tcp_pcb *wf_listener;
static mbedtls_entropy_context wf_entropy;
static mbedtls_ctr_drbg_context wf_drbg;
static mbedtls_ssl_config wf_sconf;
static mbedtls_x509_crt wf_crt;
static mbedtls_pk_context wf_key;
static bool wf_tls_live;

static bool wf_load_file(const char *path, uint8_t *buf, size_t cap, size_t *out) {
    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        return false;
    }
    size_t n = fread(buf, 1, cap, f);
    int extra = fgetc(f);
    fclose(f);
    if (n == 0 || extra != EOF) {
        return false;
    }
    *out = n;
    return true;
}

static void wf_make_response(wf_hsrv_t *s) {
    if (!wf_chunked) {
        int h = snprintf((char *)s->resp, 128,
                         "HTTP/1.1 200 OK\r\nContent-Length: %zu\r\n\r\n", wf_body_len);
        if (h <= 0 || (size_t)h + wf_body_len > sizeof(s->resp)) {
            s->broken = true;
            return;
        }
        memcpy(s->resp + h, wf_body, wf_body_len);
        s->resp_len = (size_t)h + wf_body_len;
        return;
    }
    int h = snprintf((char *)s->resp, 128,
                     "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n");
    if (h <= 0) {
        s->broken = true;
        return;
    }
    size_t out = (size_t)h;
    size_t off = 0;
    size_t chunk = wf_chunk > 0 ? wf_chunk : 1024;
    while (off < wf_body_len) {
        size_t n = wf_body_len - off;
        if (n > chunk) {
            n = chunk;
        }
        char line[32];
        int l = snprintf(line, sizeof(line), "%zx\r\n", n);
        if (l <= 0 || out + (size_t)l + n + 2 > sizeof(s->resp)) {
            s->broken = true;
            return;
        }
        memcpy(s->resp + out, line, (size_t)l);
        out += (size_t)l;
        memcpy(s->resp + out, wf_body + off, n);
        out += n;
        s->resp[out++] = '\r';
        s->resp[out++] = '\n';
        off += n;
    }
    if (out + 5 > sizeof(s->resp)) {
        s->broken = true;
        return;
    }
    memcpy(s->resp + out, "0\r\n\r\n", 5);
    out += 5;
    s->resp_len = out;
}

static unsigned wf_count_gets(const wf_hsrv_t *s) {
    unsigned n = 0;
    for (size_t i = 0; i + 4 <= s->req_len; i++) {
        if (memcmp(s->req + i, "GET ", 4) == 0) {
            n++;
        }
    }
    return n;
}

static wf_hsrv_t *wf_hs_of(void *arg) {
    return (wf_hsrv_t *)arg;
}

static void wf_hs_err(void *arg, err_t err) {
    (void)err;
    wf_hs_of(arg)->pcb = NULL;
}

static err_t wf_hs_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err) {
    (void)pcb;
    (void)err;
    wf_hsrv_t *s = wf_hs_of(arg);
    if (p == NULL) {
        s->fin = true;
        return ERR_OK;
    }
    if (s->in_len + p->tot_len > WF_SRV_IN) {
        return ERR_MEM;
    }
    pbuf_copy_partial(p, s->in + s->in_len, p->tot_len, 0);
    s->in_len += p->tot_len;
    pbuf_free(p);
    return ERR_OK;
}

static int wf_hs_send(void *ctx, const unsigned char *buf, size_t len) {
    wf_hsrv_t *s = ctx;
    if (s->pcb == NULL) {
        return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    }
    size_t queued = TCP_SND_BUF - tcp_sndbuf(s->pcb);
    size_t n = queued >= WF_SRV_INFLIGHT ? 0 : WF_SRV_INFLIGHT - queued;
    if (n > tcp_sndbuf(s->pcb)) {
        n = tcp_sndbuf(s->pcb);
    }
    if (n > len) {
        n = len;
    }
    if (n == 0 || tcp_write(s->pcb, buf, (u16_t)n, TCP_WRITE_FLAG_COPY) != ERR_OK) {
        return MBEDTLS_ERR_SSL_WANT_WRITE;
    }
    tcp_output(s->pcb);
    return (int)n;
}

static int wf_hs_recv_bio(void *ctx, unsigned char *buf, size_t len) {
    wf_hsrv_t *s = ctx;
    size_t n = s->in_len < len ? s->in_len : len;
    if (n == 0) {
        return s->fin ? 0 : MBEDTLS_ERR_SSL_WANT_READ;
    }
    memcpy(buf, s->in, n);
    memmove(s->in, s->in + n, s->in_len - n);
    s->in_len -= n;
    if (s->pcb != NULL) {
        tcp_recved(s->pcb, (u16_t)n);
    }
    return (int)n;
}

static err_t wf_hs_accept(void *arg, struct tcp_pcb *pcb, err_t err) {
    (void)arg;
    if (err != ERR_OK || pcb == NULL || wf_accepted >= WF_SERVERS) {
        if (pcb != NULL) {
            tcp_abort(pcb);
        }
        return ERR_ABRT;
    }
    wf_hsrv_t *s = &wf_srv[wf_accepted];
    memset(s, 0, sizeof(*s));
    wf_make_response(s);
    wf_accepted++;
    s->active = true;
    s->pcb = pcb;
    s->peer_port = pcb->remote_port;
    tcp_arg(pcb, s);
    tcp_err(pcb, wf_hs_err);
    tcp_recv(pcb, wf_hs_recv);
    tcp_nagle_disable(pcb);
    mbedtls_ssl_init(&s->ssl);
    if (mbedtls_ssl_setup(&s->ssl, &wf_sconf) != 0) {
        s->broken = true;
    }
    mbedtls_ssl_set_bio(&s->ssl, s, wf_hs_send, wf_hs_recv_bio, NULL);
    return ERR_OK;
}

static void wf_hs_step(wf_hsrv_t *s) {
    if (!s->active || s->broken) {
        return;
    }
    if (!s->ready) {
        int r = mbedtls_ssl_handshake(&s->ssl);
        if (r == 0) {
            s->ready = true;
        } else if (r != MBEDTLS_ERR_SSL_WANT_READ && r != MBEDTLS_ERR_SSL_WANT_WRITE) {
            s->broken = true;
            s->last_ret = r;
        }
    }
    if (s->ready) {
        unsigned char buf[512];
        int r = mbedtls_ssl_read(&s->ssl, buf, sizeof buf);
        if (r > 0 && s->req_len + (size_t)r <= WF_REQ_MAX) {
            memcpy(s->req + s->req_len, buf, (size_t)r);
            s->req_len += (size_t)r;
        }
        if (!s->responded && s->req_len >= 4 &&
            memcmp(s->req + s->req_len - 4, "\r\n\r\n", 4) == 0) {
            s->responded = true;
        }
        if (s->responded && wf_pace > 0 && s->resp_off < s->resp_len) {
            size_t n = s->pending;
            if (n == 0) {
                n = s->resp_len - s->resp_off;
                if (n > wf_pace) {
                    n = wf_pace;
                }
            }
            int w = mbedtls_ssl_write(&s->ssl, s->resp + s->resp_off, n);
            if (w > 0) {
                s->resp_off += (size_t)w;
                s->pending = 0;
            } else if (w == MBEDTLS_ERR_SSL_WANT_WRITE || w == MBEDTLS_ERR_SSL_WANT_READ) {
                s->pending = n;
            } else {
                s->broken = true;
                s->last_ret = w;
            }
        }
    }
}

static void workflow_peer_step(void) {
    znsvc_lock_enter();
    for (unsigned k = 0; k < WF_SERVERS; k++) {
        wf_hs_step(&wf_srv[k]);
    }
    znsvc_lock_exit();
}

static mp_obj_t t_peer_start(size_t n_args, const mp_obj_t *args) {
    if (n_args < 3) {
        mp_raise_TypeError(MP_ERROR_TEXT("peer_start(cert, key, body[, pace[, framing[, chunk]]])"));
    }
    if (wf_listener != NULL) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("peer already started"));
    }
    const char *cert_path = mp_obj_str_get_str(args[0]);
    const char *key_path = mp_obj_str_get_str(args[1]);
    const char *body_path = mp_obj_str_get_str(args[2]);
    mp_int_t pace = n_args > 3 ? mp_obj_get_int(args[3]) : 128;
    if (pace < 0 || pace > 4096) {
        mp_raise_ValueError(MP_ERROR_TEXT("pace"));
    }
    wf_pace = (size_t)pace;
    wf_chunked = false;
    wf_chunk = 1024;
    if (n_args > 4) {
        const char *framing = mp_obj_str_get_str(args[4]);
        if (strcmp(framing, "chunked") == 0) {
            wf_chunked = true;
        } else if (strcmp(framing, "length") != 0) {
            mp_raise_ValueError(MP_ERROR_TEXT("framing"));
        }
    }
    if (n_args > 5) {
        mp_int_t chunk = mp_obj_get_int(args[5]);
        if (chunk <= 0 || chunk > 4096) {
            mp_raise_ValueError(MP_ERROR_TEXT("chunk"));
        }
        wf_chunk = (size_t)chunk;
    }
    static uint8_t cert_buf[8192];
    static uint8_t key_buf[4096];
    size_t cert_len = 0, key_len = 0;
    if (!wf_load_file(cert_path, cert_buf, sizeof(cert_buf), &cert_len) ||
        !wf_load_file(key_path, key_buf, sizeof(key_buf), &key_len) ||
        !wf_load_file(body_path, wf_body, sizeof(wf_body), &wf_body_len)) {
        mp_raise_msg(&mp_type_OSError, MP_ERROR_TEXT("fixture file"));
    }
    mbedtls_entropy_init(&wf_entropy);
    mbedtls_ctr_drbg_init(&wf_drbg);
    mbedtls_ssl_config_init(&wf_sconf);
    mbedtls_x509_crt_init(&wf_crt);
    mbedtls_pk_init(&wf_key);
    wf_tls_live = true;
    if (mbedtls_ctr_drbg_seed(&wf_drbg, mbedtls_entropy_func, &wf_entropy,
                              (const unsigned char *)"zn-n40", 6) != 0 ||
        mbedtls_ssl_config_defaults(&wf_sconf, MBEDTLS_SSL_IS_SERVER,
                                    MBEDTLS_SSL_TRANSPORT_STREAM, MBEDTLS_SSL_PRESET_DEFAULT) != 0) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("peer TLS setup"));
    }
    mbedtls_ssl_conf_rng(&wf_sconf, mbedtls_ctr_drbg_random, &wf_drbg);
    if (mbedtls_x509_crt_parse_der(&wf_crt, cert_buf, cert_len) != 0 ||
        mbedtls_pk_parse_key(&wf_key, key_buf, key_len, NULL, 0, mbedtls_ctr_drbg_random, &wf_drbg) != 0 ||
        mbedtls_ssl_conf_own_cert(&wf_sconf, &wf_crt, &wf_key) != 0) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("peer certificate"));
    }
    znsvc_lock_enter();
    struct tcp_pcb *l = tcp_new_ip_type(IPADDR_TYPE_V4);
    bool ok = l != NULL && tcp_bind(l, IP4_ADDR_ANY, WF_PORT_HTTPS) == ERR_OK;
    if (ok) {
        wf_listener = tcp_listen_with_backlog(l, 4);
        ok = wf_listener != NULL;
        if (ok) {
            tcp_accept(wf_listener, wf_hs_accept);
        }
    } else if (l != NULL) {
        tcp_close(l);
    }
    znsvc_lock_exit();
    if (!ok) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("peer listener"));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(t_peer_start_obj, 3, 6, t_peer_start);

static mp_obj_t t_peer_state(void) {
    wf_hsrv_t *a = &wf_srv[0];
    wf_hsrv_t *b = &wf_srv[1];
    unsigned total_gets = 0;
    for (unsigned k = 0; k < WF_SERVERS; k++) {
        total_gets += wf_count_gets(&wf_srv[k]);
    }
    mp_obj_t items[14] = {
        int_u(wf_accepted), mp_obj_new_bool(a->active), mp_obj_new_bool(a->ready),
        mp_obj_new_bool(a->responded), int_u((uint32_t)a->resp_off), int_u((uint32_t)a->resp_len),
        int_u(wf_count_gets(a)), int_u((uint32_t)a->req_len), mp_obj_new_bool(a->broken),
        MP_OBJ_NEW_SMALL_INT(a->last_ret), int_u(wf_count_gets(b)), int_u((uint32_t)b->req_len),
        mp_obj_new_bool(b->active), int_u(total_gets),
    };
    return mp_obj_new_tuple(14, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_peer_state_obj, t_peer_state);

static mp_obj_t t_peer_request(void) {
    return mp_obj_new_bytes(wf_srv[0].req, wf_srv[0].req_len);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_peer_request_obj, t_peer_request);

static mp_obj_t t_peer_stop(void) {
    znsvc_lock_enter();
    for (unsigned k = 0; k < WF_SERVERS; k++) {
        wf_hsrv_t *s = &wf_srv[k];
        if (s->pcb != NULL) {
            struct tcp_pcb *p = s->pcb;
            s->pcb = NULL;
            tcp_arg(p, NULL);
            tcp_err(p, NULL);
            tcp_recv(p, NULL);
            tcp_abort(p);
        }
        if (s->active) {
            mbedtls_ssl_free(&s->ssl);
            s->active = false;
        }
    }
    if (wf_listener != NULL) {
        struct tcp_pcb *l = wf_listener;
        wf_listener = NULL;
        tcp_close(l);
    }
    memset(wf_srv, 0, sizeof(wf_srv));
    wf_accepted = 0;
    wire_n = 0;
    znsvc_lock_exit();
    if (wf_tls_live) {
        mbedtls_ssl_config_free(&wf_sconf);
        mbedtls_x509_crt_free(&wf_crt);
        mbedtls_pk_free(&wf_key);
        mbedtls_ctr_drbg_free(&wf_drbg);
        mbedtls_entropy_free(&wf_entropy);
        wf_tls_live = false;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_peer_stop_obj, t_peer_stop);

static mp_obj_t t_peer_sha256(void) {
    static const char hex[] = "0123456789abcdef";
    unsigned char d[32];
    memset(d, 0, sizeof(d));
    if (wf_body_len > 0) {
        (void)mbedtls_sha256(wf_body, wf_body_len, d, 0);
    }
    char out[65];
    for (int i = 0; i < 32; i++) {
        out[i * 2] = hex[d[i] >> 4];
        out[i * 2 + 1] = hex[d[i] & 15];
    }
    out[64] = 0;
    return mp_obj_new_str(out, 64);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_peer_sha256_obj, t_peer_sha256);

static bool peer_tcp_pcb(const struct tcp_pcb *p) {
    if (p == wf_listener) {
        return true;
    }
    for (unsigned k = 0; k < WF_SERVERS; k++) {
        if (wf_srv[k].pcb == p) {
            return true;
        }
    }
    return false;
}

static int client_tcp_open(void) {
    int n = 0;
    for (struct tcp_pcb *p = tcp_active_pcbs; p != NULL; p = p->next) {
        // A pcb whose owner called close lives on only while the FIN handshake
        // finishes (states after ESTABLISHED, or CLOSE_WAIT/CLOSING). Count
        // still-open connections only; time-wait is not an open socket.
        if (!peer_tcp_pcb(p) &&
            (p->state <= ESTABLISHED || p->state == CLOSE_WAIT)) {
            n++;
        }
    }
    for (struct tcp_pcb *p = tcp_bound_pcbs; p != NULL; p = p->next) {
        if (!peer_tcp_pcb(p)) {
            n++;
        }
    }
    for (struct tcp_pcb_listen *p = tcp_listen_pcbs.listen_pcbs; p != NULL; p = p->next) {
        if (!peer_tcp_pcb((struct tcp_pcb *)p)) {
            n++;
        }
    }
    return n;
}

// Observed resource counts at the end of a scenario: open operation handles
// on both slots, open client TCP sockets (time-wait sockets are already
// released, and the in-stack HTTPS peer's listener and accepted sockets are
// excluded), live transfers, and pending service DNS operations
// (zns_dns_poll answers 0 pending, 1 immediate answer, -1 none).
static mp_obj_t t_cleanup(void) {
    znsvc_lock_enter();
    int tcp = client_tcp_open();
    znsvc_lock_exit();
    int handles = (int)zo_count(0) + (int)zo_count(1);
    int xfer = (int)znx_xfer_live_count();
    int dns = 0;
    for (uint32_t slot = 0; slot < 2; slot++) {
        uint32_t addr = 0;
        int32_t rc = zns_dns_poll(slot, &addr);
        if (rc >= 0) {
            dns++;
        }
    }
    mp_obj_t items[4] = {
        MP_OBJ_NEW_SMALL_INT(handles),
        MP_OBJ_NEW_SMALL_INT(tcp),
        MP_OBJ_NEW_SMALL_INT(xfer),
        MP_OBJ_NEW_SMALL_INT(dns),
    };
    return mp_obj_new_tuple(4, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_cleanup_obj, t_cleanup);
#endif // ZSVC_WORKFLOW

#ifdef ZSVC_WORKFLOW
static mp_obj_t t_set_core(mp_obj_t core_in) {
    test_core = (int)mp_obj_get_int(core_in);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_set_core_obj, t_set_core);

// (anchor loads of the service, those made under the files lock)
static mp_obj_t t_trust_loads(void) {
    mp_obj_t items[2] = {int_u(trust_loads), int_u(trust_loads_locked)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_trust_loads_obj, t_trust_loads);

// (saved-network file operations, those that took the files lock and released it)
static mp_obj_t t_profile_ios(void) {
    mp_obj_t items[2] = {int_u(profile_ios), int_u(profile_ios_locked)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_profile_ios_obj, t_profile_ios);

// (how often the files lock is held now, how often it was taken while held)
static mp_obj_t t_files_lock(void) {
    mp_obj_t items[2] = {int_u(files_depth), int_u(files_nested)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_files_lock_obj, t_files_lock);
#endif

// Link faults for the scan adapter, as the driver and lwIP leave them after a
// link event. Nothing advances the clock here, so the service does not react
// until the test polls it. Modes:
//   0  link up again and DHCP started if stopped (restore)
//   1  driver link down: CYW43_LINK_JOIN, netif link down
//   2  netif link up with the old address, DHCP stopped: up but not bound
//   3  netif link up, no address, DHCP stopped
static mp_obj_t t_link_fault(mp_obj_t mode_in) {
    int mode = (int)mp_obj_get_int(mode_in);
    struct netif *n = &cyw43_state.netif[CYW43_ITF_STA];
    if (mode < 0 || mode > 3) {
        mp_raise_ValueError(MP_ERROR_TEXT("link fault mode"));
    }
    znsvc_lock_enter();
    if (mode == 0) {
        netif_set_link_up(n);
        struct dhcp *d = netif_dhcp_data(n);
        if (d == NULL || d->state == DHCP_STATE_OFF) {
            dhcp_start(n);
        }
        drv.link = CYW43_LINK_JOIN;
    } else if (mode == 1) {
        drv.link = CYW43_LINK_JOIN;
        netif_set_link_down(n);
    } else {
        ip4_addr_t a = *netif_ip4_addr(n);
        ip4_addr_t m = *netif_ip4_netmask(n);
        ip4_addr_t g = *netif_ip4_gw(n);
        struct dhcp *d = netif_dhcp_data(n);
        if (d != NULL && d->state != DHCP_STATE_OFF) {
            dhcp_stop(n);
        }
        if (mode == 2) {
            netif_set_addr(n, &a, &m, &g);
        } else {
            netif_set_addr(n, IP4_ADDR_ANY4, IP4_ADDR_ANY4, IP4_ADDR_ANY4);
        }
        netif_set_link_up(n);
        drv.link = CYW43_LINK_JOIN;
    }
    znsvc_lock_exit();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_link_fault_obj, t_link_fault);

#if !defined(ZSVC_WORKFLOW) && !defined(ZNSVC_CHIP)
// instance(slot, generation): makes that instance the occupant of its slot and
// the caller of this thread. instance(-1, 0) returns to system code.
static mp_obj_t t_instance(mp_obj_t slot_in, mp_obj_t generation_in) {
    mp_int_t slot = mp_obj_get_int(slot_in);
    wf_bound = slot >= 0 && slot < ZO_SLOTS;
    if (wf_bound) {
        wf_bound_slot = (uint8_t)slot;
        wf_bound_generation = (uint32_t)mp_obj_get_int_truncated(generation_in);
        host_occupant[slot] = wf_bound_generation;
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(t_instance_obj, t_instance);

static mp_obj_t t_worker_ready(mp_obj_t ready) {
    host_worker_ready = mp_obj_is_true(ready);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_worker_ready_obj, t_worker_ready);

// The signal the fake radio reports from now on.
static mp_obj_t t_set_rssi(mp_obj_t rssi) {
    drv.rssi = (int32_t)mp_obj_get_int(rssi);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(t_set_rssi_obj, t_set_rssi);

// The legacy facade, as the handover gives it to a worker.
static mp_obj_t t_facade(void) {
    return znlg_facade();
}
static MP_DEFINE_CONST_FUN_OBJ_0(t_facade_obj, t_facade);
#endif

static const mp_rom_map_elem_t t_globals_table[] = {
    {MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__nsvctest)},
#if !defined(ZSVC_WORKFLOW) && !defined(ZNSVC_CHIP)
    {MP_ROM_QSTR(MP_QSTR_instance), MP_ROM_PTR(&t_instance_obj)},
    {MP_ROM_QSTR(MP_QSTR_worker_ready), MP_ROM_PTR(&t_worker_ready_obj)},
    {MP_ROM_QSTR(MP_QSTR_facade), MP_ROM_PTR(&t_facade_obj)},
    {MP_ROM_QSTR(MP_QSTR_set_rssi), MP_ROM_PTR(&t_set_rssi_obj)},
#endif
    {MP_ROM_QSTR(MP_QSTR_scan_radio), MP_ROM_PTR(&t_scan_radio_obj)},
    {MP_ROM_QSTR(MP_QSTR_scan_done), MP_ROM_PTR(&t_scan_done_obj)},
    {MP_ROM_QSTR(MP_QSTR_link_fault), MP_ROM_PTR(&t_link_fault_obj)},
    {MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&t_init_obj)},
    {MP_ROM_QSTR(MP_QSTR_vm_start), MP_ROM_PTR(&t_vm_start_obj)},
    {MP_ROM_QSTR(MP_QSTR_vm_end), MP_ROM_PTR(&t_vm_end_obj)},
    {MP_ROM_QSTR(MP_QSTR_soft_reset), MP_ROM_PTR(&t_soft_reset_obj)},
    {MP_ROM_QSTR(MP_QSTR_interrupt_in_wait), MP_ROM_PTR(&t_interrupt_in_wait_obj)},
    {MP_ROM_QSTR(MP_QSTR_waits), MP_ROM_PTR(&t_waits_obj)},
    {MP_ROM_QSTR(MP_QSTR_leave_cover), MP_ROM_PTR(&t_leave_cover_obj)},
    {MP_ROM_QSTR(MP_QSTR_wdt), MP_ROM_PTR(&t_wdt_obj)},
    {MP_ROM_QSTR(MP_QSTR_wdt_guest), MP_ROM_PTR(&t_wdt_guest_obj)},
    {MP_ROM_QSTR(MP_QSTR_hw_reset), MP_ROM_PTR(&t_hw_reset_obj)},
    {MP_ROM_QSTR(MP_QSTR_wdt_reboot), MP_ROM_PTR(&t_wdt_reboot_obj)},
    {MP_ROM_QSTR(MP_QSTR_wdt_fires), MP_ROM_PTR(&t_wdt_fires_obj)},
    {MP_ROM_QSTR(MP_QSTR_guest_scratch), MP_ROM_PTR(&t_guest_scratch_obj)},
    {MP_ROM_QSTR(MP_QSTR_radio_down), MP_ROM_PTR(&t_radio_down_obj)},
    {MP_ROM_QSTR(MP_QSTR_radio), MP_ROM_PTR(&t_radio_obj)},
    {MP_ROM_QSTR(MP_QSTR_dhcp_hold), MP_ROM_PTR(&t_dhcp_hold_obj)},
    {MP_ROM_QSTR(MP_QSTR_restore_leave_record), MP_ROM_PTR(&t_restore_leave_record_obj)},
    {MP_ROM_QSTR(MP_QSTR_advance), MP_ROM_PTR(&t_advance_obj)},
    {MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&t_stats_obj)},
    {MP_ROM_QSTR(MP_QSTR_running), MP_ROM_PTR(&t_running_obj)},
    {MP_ROM_QSTR(MP_QSTR_published), MP_ROM_PTR(&t_published_obj)},
    {MP_ROM_QSTR(MP_QSTR_driver), MP_ROM_PTR(&t_driver_obj)},
    {MP_ROM_QSTR(MP_QSTR_dhcp), MP_ROM_PTR(&t_dhcp_obj)},
    {MP_ROM_QSTR(MP_QSTR_dns), MP_ROM_PTR(&t_dns_obj)},
    {MP_ROM_QSTR(MP_QSTR_runtime), MP_ROM_PTR(&t_runtime_obj)},
    {MP_ROM_QSTR(MP_QSTR_dns_start), MP_ROM_PTR(&t_dns_start_obj)},
    {MP_ROM_QSTR(MP_QSTR_dns_poll), MP_ROM_PTR(&t_dns_poll_obj)},
    {MP_ROM_QSTR(MP_QSTR_dns_cancel), MP_ROM_PTR(&t_dns_cancel_obj)},
    {MP_ROM_QSTR(MP_QSTR_trust_load), MP_ROM_PTR(&t_trust_load_obj)},
#ifdef ZSVC_WORKFLOW
    {MP_ROM_QSTR(MP_QSTR_set_ticks), MP_ROM_PTR(&t_set_ticks_obj)},
    {MP_ROM_QSTR(MP_QSTR_bind), MP_ROM_PTR(&t_bind_obj)},
    {MP_ROM_QSTR(MP_QSTR_runtime_init), MP_ROM_PTR(&t_runtime_init_obj)},
    {MP_ROM_QSTR(MP_QSTR_teardown), MP_ROM_PTR(&t_teardown_obj)},
    {MP_ROM_QSTR(MP_QSTR_owner_stopped), MP_ROM_PTR(&t_owner_stopped_obj)},
    {MP_ROM_QSTR(MP_QSTR_post_ready), MP_ROM_PTR(&t_post_ready_obj)},
    {MP_ROM_QSTR(MP_QSTR_is_native_op), MP_ROM_PTR(&t_is_native_op_obj)},
    {MP_ROM_QSTR(MP_QSTR_deliver), MP_ROM_PTR(&t_deliver_obj)},
    {MP_ROM_QSTR(MP_QSTR_handover), MP_ROM_PTR(&t_handover_obj)},
    {MP_ROM_QSTR(MP_QSTR_legacy), MP_ROM_PTR(&t_legacy_obj)},
    {MP_ROM_QSTR(MP_QSTR_set_dns_ip), MP_ROM_PTR(&t_set_dns_ip_obj)},
    {MP_ROM_QSTR(MP_QSTR_set_utc), MP_ROM_PTR(&t_set_utc_obj)},
    {MP_ROM_QSTR(MP_QSTR_set_join_failure), MP_ROM_PTR(&t_set_join_failure_obj)},
    {MP_ROM_QSTR(MP_QSTR_ntp_state), MP_ROM_PTR(&t_ntp_state_obj)},
    {MP_ROM_QSTR(MP_QSTR_peer_start), MP_ROM_PTR(&t_peer_start_obj)},
    {MP_ROM_QSTR(MP_QSTR_peer_state), MP_ROM_PTR(&t_peer_state_obj)},
    {MP_ROM_QSTR(MP_QSTR_peer_request), MP_ROM_PTR(&t_peer_request_obj)},
    {MP_ROM_QSTR(MP_QSTR_peer_stop), MP_ROM_PTR(&t_peer_stop_obj)},
    {MP_ROM_QSTR(MP_QSTR_peer_sha256), MP_ROM_PTR(&t_peer_sha256_obj)},
    {MP_ROM_QSTR(MP_QSTR_cleanup), MP_ROM_PTR(&t_cleanup_obj)},
    {MP_ROM_QSTR(MP_QSTR_set_core), MP_ROM_PTR(&t_set_core_obj)},
    {MP_ROM_QSTR(MP_QSTR_trust_loads), MP_ROM_PTR(&t_trust_loads_obj)},
    {MP_ROM_QSTR(MP_QSTR_profile_ios), MP_ROM_PTR(&t_profile_ios_obj)},
    {MP_ROM_QSTR(MP_QSTR_files_lock), MP_ROM_PTR(&t_files_lock_obj)},
#endif
};
static MP_DEFINE_CONST_DICT(t_globals, t_globals_table);

const mp_obj_module_t nsvctest_module = {
    .base = {&mp_type_module},
    .globals = (mp_obj_dict_t *)&t_globals,
};
MP_REGISTER_MODULE(MP_QSTR__nsvctest, nsvctest_module);

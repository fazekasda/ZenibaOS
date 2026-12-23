// SPDX-License-Identifier: Apache-2.0
//
// N88 host test: the runtime binding of the zrb_* seams
// (firmware/runtime/znet_radio_runtime.c). The pico-sdk, CYW43, lwIP DHCP and
// transfer, scan FFI calls are stubs that the scenarios set and count. The
// runtime source is included so the scenarios can read its state (the saved
// record's bytes after a replace or a forget).
//
// usage: runtime_test <scenario>

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../../../../../firmware/runtime/znet_radio_runtime.c"

// ---- stubs -----------------------------------------------------------------------

static struct {
    uint core;
    uint64_t now_us;
    int claims_fail;
    int cyw_enter, cyw_exit;
    int dhcp_init_err;   // 0: the init succeeds
    int dhcp_inits;      // calls to dhcp_server_init
    int dhcp_deinits;
    uint32_t xfer_live, xfer_held, scan_running;
    // Lock trace: 2*id for a take and 2*id+1 for a release; a held lock is a bug.
    // The mutex is id 3.
    int trace[32];
    int trace_len;
} F;

static spin_lock_t locks[4] = {{0}, {1}, {2}, {3}};
static int locks_claimed;

uint get_core_num(void) {
    return F.core;
}

absolute_time_t get_absolute_time(void) {
    absolute_time_t t = {F.now_us};
    return t;
}

uint32_t to_ms_since_boot(absolute_time_t t) {
    return (uint32_t)(t.us / 1000u);
}

int spin_lock_claim_unused(bool required) {
    (void)required;
    if (F.claims_fail || locks_claimed >= 4) {
        return -1;
    }
    return locks_claimed++;
}

spin_lock_t *spin_lock_instance(uint num) {
    return &locks[num];
}

static bool held[4];

uint32_t spin_lock_blocking(spin_lock_t *lock) {
    if (held[lock->id]) {
        fprintf(stderr, "FAIL lock %d taken while held (not recursive)\n", lock->id);
        exit(1);
    }
    held[lock->id] = true;
    F.trace[F.trace_len++] = 2 * lock->id;
    return 0x55u;
}

void spin_unlock(spin_lock_t *lock, uint32_t saved) {
    if (!held[lock->id] || saved != 0x55u) {
        fprintf(stderr, "FAIL lock %d released without its take\n", lock->id);
        exit(1);
    }
    held[lock->id] = false;
    F.trace[F.trace_len++] = 2 * lock->id + 1;
}

// The serial lock is a mutex: a real one leaves interrupts on, so it must never be
// taken with a spin lock held.
void mutex_init(mutex_t *m) {
    m->ready = true;
    m->held = false;
}

void mutex_enter_blocking(mutex_t *m) {
    if (!m->ready || m->held || held[0] || held[1] || held[2] || held[3]) {
        fprintf(stderr, "FAIL the mutex is taken before init, while held or inside a spin lock\n");
        exit(1);
    }
    m->held = true;
    F.trace[F.trace_len++] = 6;
}

void mutex_exit(mutex_t *m) {
    if (!m->held) {
        fprintf(stderr, "FAIL the mutex is released without its take\n");
        exit(1);
    }
    m->held = false;
    F.trace[F.trace_len++] = 7;
}

void cyw43_stub_enter(void) {
    F.cyw_enter++;
}

void cyw43_stub_exit(void) {
    F.cyw_exit++;
}

cyw43_t cyw43_state;

void dhcp_server_init(dhcp_server_t *d, ip_addr_t *ip, ip_addr_t *nm) {
    F.dhcp_inits++;
    d->ip = ip->addr;
    d->nm = nm->addr;
    d->pcbs = 0;
    d->status = 0;
    if (F.dhcp_init_err != 0) {
        d->status = F.dhcp_init_err;
        return;
    }
    d->pcbs = 1;
}

void dhcp_server_deinit(dhcp_server_t *d) {
    F.dhcp_deinits++;
    d->pcbs = 0;
    d->status = -19; // ENODEV: what a deinit leaves
}

int dhcp_server_status(const dhcp_server_t *d) {
    return d->pcbs != 0 ? 0 : d->status;
}

uint32_t znx_xfer_live_count(void) {
    return F.xfer_live;
}

uint32_t znx_xfer_held(void) {
    return F.xfer_held;
}

uint32_t znx_scan_running(void *c) {
    (void)c;
    return F.scan_running;
}

// ---- helpers ----------------------------------------------------------------------

static void check(bool ok, const char *what) {
    if (!ok) {
        fprintf(stderr, "FAIL %s\n", what);
        exit(1);
    }
}

static bool all_zero(const void *p, size_t n) {
    const uint8_t *q = p;
    for (size_t i = 0; i < n; i++) {
        if (q[i] != 0) {
            return false;
        }
    }
    return true;
}

static void start(void) {
    memset(&F, 0, sizeof F);
    memset(&R, 0, sizeof R);
    memset(held, 0, sizeof held);
    locks_claimed = 0;
    check(znr_radio_runtime_init(), "runtime initialized");
    F.trace_len = 0; // the lock trace starts with the scenario, not the boot
}

static const uint8_t ssid_a[] = "alphanet";
static const uint8_t key_a[] = "SECRET-KEY-ABCDEFGHIJKLMNOP";

// ---- scenarios --------------------------------------------------------------------

static void s_init_once(void) {
    memset(&F, 0, sizeof F);
    check(znr_radio_runtime_init(), "first init");
    check(!znr_radio_runtime_init(), "second init refused");
    check(locks_claimed == 1 && R.serial.ready, "one spin lock and the mutex");
    puts("ok   init claims its locks once");
}

static void s_init_claim_fails(void) {
    memset(&F, 0, sizeof F);
    F.claims_fail = 1;
    check(!znr_radio_runtime_init(), "init fails when no hardware lock is free");
    puts("ok   init refuses when no lock can be claimed");
}

static void s_core_clock_epoch(void) {
    start();
    check(zrb_ready(), "ready after init");
    F.core = 1;
    check(zrb_core() == 1, "zrb_core reports the calling core");
    F.core = 0;
    check(zrb_core() == 0, "zrb_core reports core 0");
    F.now_us = 2500000u;
    check(zrb_now_ms() == 2500u, "zrb_now_ms is the boot clock in ms");
    check(zrb_vm_epoch() == 1 && zrb_vm_epoch() == 2 && zrb_vm_epoch() == 3, "epochs count up");
    R.epoch = 0xFFFFFFFFu;
    check(zrb_vm_epoch() == 1, "the epoch wraps past zero to 1, never 0");
    check(zrb_cyw43() == &cyw43_state, "the CYW43 handle is the driver's state");
    check(zrb_country() == (uint32_t)'X' + ((uint32_t)'X' << 8), "the worldwide country code");
    puts("ok   core, clock, epoch, CYW43 handle and country");
}

// The serial lock is taken first and released last; the saved-selection lock
// nests inside it and is never taken across the serial lock.
static void s_lock_order(void) {
    start();
    zrb_serial_lock();
    (void)zrb_busy_probe();
    zrb_saved_t out;
    (void)zrb_saved_selection(&out);
    zrb_serial_unlock();
    // serial +, saved + -, saved + -, serial -
    const int want[] = {6, 0, 1, 0, 1, 7};
    check(F.trace_len == 6, "six lock events");
    for (int i = 0; i < 6; i++) {
        check(F.trace[i] == want[i], "lock order is serial, then saved, then serial");
    }
    puts("ok   lock order: serial outside, saved-selection inside, never reversed");
}

static void s_saved_refused(void) {
    start();
    check(znr_radio_runtime_save_selection(ssid_a, 8, key_a, 8), "a valid selection is saved");
    check(!znr_radio_runtime_save_selection(NULL, 8, key_a, 8), "NULL SSID refused");
    check(!znr_radio_runtime_save_selection(ssid_a, 0, key_a, 8), "empty SSID refused");
    check(!znr_radio_runtime_save_selection(ssid_a, 33, key_a, 8), "33-byte SSID refused");
    check(!znr_radio_runtime_save_selection(ssid_a, 8, key_a, 65), "65-byte key refused");
    check(!znr_radio_runtime_save_selection(ssid_a, 8, NULL, 8), "NULL key with a length refused");
    check(R.saved_present && R.saved_ssid_len == 8 && R.saved_key_len == 8, "record kept");
    check(memcmp(R.saved_ssid, ssid_a, 8) == 0, "record SSID kept");
    puts("ok   out-of-bound selections are refused and keep the saved record");
}

static void s_saved_bounds(void) {
    start();
    uint8_t ssid32[ZRB_SAVED_SSID_MAX];
    uint8_t key64[ZRB_SAVED_KEY_MAX];
    memset(ssid32, 'S', sizeof ssid32);
    memset(key64, 'K', sizeof key64);
    check(znr_radio_runtime_save_selection(ssid32, 32, key64, 64), "the largest selection is saved");
    zrb_saved_t out;
    memset(&out, 0xA5, sizeof out);
    check(zrb_saved_selection(&out), "the saved selection is read back");
    check(out.ssid_len == 32 && out.key_len == 64, "lengths are the saved lengths");
    check(memcmp(out.ssid, ssid32, 32) == 0 && memcmp(out.key, key64, 64) == 0, "bytes match");

    check(znr_radio_runtime_save_selection(ssid_a, 8, NULL, 0), "an open network is saved");
    memset(&out, 0xA5, sizeof out);
    check(zrb_saved_selection(&out), "the open selection is read back");
    check(out.key_len == 0 && all_zero(out.key, sizeof out.key), "an open network has no key");
    puts("ok   largest and open selections round-trip within their bounds");
}

static void s_saved_replace_wipes(void) {
    start();
    check(znr_radio_runtime_save_selection(ssid_a, 8, key_a, 27), "A is saved");
    const uint8_t ssid_b[] = "bee";
    const uint8_t key_b[] = "k12345678";
    check(znr_radio_runtime_save_selection(ssid_b, 3, key_b, 9), "B replaces A");
    check(R.saved_key_len == 9 && memcmp(R.saved_key, key_b, 9) == 0, "B's key is saved");
    check(all_zero(R.saved_key + 9, ZRB_SAVED_KEY_MAX - 9), "A's key bytes are wiped");
    check(all_zero(R.saved_ssid + 3, ZRB_SAVED_SSID_MAX - 3), "A's SSID bytes are wiped");
    puts("ok   replacing the saved selection wipes the old bytes");
}

/* N92: the name check reads the SSID only, and only when the record holds that name. */
static void s_saved_names(void) {
    start();
    check(!znr_radio_runtime_selection_names(ssid_a, 8), "no selection names nothing");
    check(znr_radio_runtime_save_selection(ssid_a, 8, key_a, 8), "A is saved");
    check(znr_radio_runtime_selection_names(ssid_a, 8), "the saved name is named");
    check(!znr_radio_runtime_selection_names(ssid_a, 7), "a shorter name is not the record's");
    check(!znr_radio_runtime_selection_names(ssid_a, 9), "a longer name is not the record's");
    check(!znr_radio_runtime_selection_names(NULL, 8), "a NULL name names nothing");
    check(!znr_radio_runtime_selection_names(ssid_a, 0), "an empty name names nothing");
    uint8_t other[8];
    memcpy(other, ssid_a, sizeof other);
    other[7] ^= 0x01;
    check(!znr_radio_runtime_selection_names(other, 8), "a different name of the same length");
    check(R.saved_present && memcmp(R.saved_key, key_a, 8) == 0, "the key is kept by a name check");
    znr_radio_runtime_forget_selection();
    check(!znr_radio_runtime_selection_names(ssid_a, 8), "a forgotten name names nothing");
    puts("ok   the name check matches the saved SSID only and reads no key");
}

static void s_saved_forget_wipes(void) {
    start();
    check(znr_radio_runtime_save_selection(ssid_a, 8, key_a, 27), "A is saved");
    znr_radio_runtime_forget_selection();
    check(!R.saved_present && R.saved_ssid_len == 0 && R.saved_key_len == 0, "record removed");
    check(all_zero(R.saved_key, sizeof R.saved_key) && all_zero(R.saved_ssid, sizeof R.saved_ssid),
        "forget wipes the key and SSID");
    zrb_saved_t out;
    memset(&out, 0xA5, sizeof out);
    check(!zrb_saved_selection(&out), "no selection after forget");
    check(all_zero(&out, sizeof out), "a refused read leaves no bytes in the caller's buffer");
    znr_radio_runtime_forget_selection(); // a second forget is safe
    puts("ok   forget wipes the record; a read after it copies nothing");
}

static uint32_t settings_none(void) {
    return 0;
}

static uint32_t settings_all(void) {
    return 0xFFu;
}

static void s_busy_probe(void) {
    start();
    check(zrb_busy_probe() == (ZNX_RADIO_PROBE_TRIAL | ZNX_RADIO_PROBE_WRITING),
        "without a Settings binding the probe fails closed");
    znr_radio_runtime_bind_settings(settings_none);
    check(zrb_busy_probe() == 0, "an idle Settings binding adds no bits");
    znr_radio_runtime_bind_settings(settings_all);
    check(zrb_busy_probe() == (ZNX_RADIO_PROBE_TRIAL | ZNX_RADIO_PROBE_WRITING),
        "only the Settings bits are taken from the binding");
    znr_radio_runtime_bind_settings(settings_none);
    F.xfer_held = 1;
    check(zrb_busy_probe() == ZNX_RADIO_PROBE_TRAFFIC, "a held transfer slot is traffic");
    F.xfer_held = 0;
    F.xfer_live = 2;
    check(zrb_busy_probe() == ZNX_RADIO_PROBE_TRAFFIC, "a live transfer is traffic");
    F.xfer_live = 0;
    F.scan_running = 1;
    check(zrb_busy_probe() == ZNX_RADIO_PROBE_SCAN_BUSY, "a running scan is busy");
    F.scan_running = 0;
    check(znr_radio_runtime_save_selection(ssid_a, 8, key_a, 8), "a selection is saved");
    check(zrb_busy_probe() == ZNX_RADIO_PROBE_SAVED, "a saved selection is reported");
    znr_radio_runtime_forget_selection();
    check(zrb_busy_probe() == 0, "forgotten, the probe is clear again");
    puts("ok   busy probe bits follow the real state and fail closed without Settings");
}

static void s_dhcp_success(void) {
    start();
    check(zrb_dhcp_start() == 0, "the AP DHCP server starts");
    check(R.dhcp.ip == 0xC0A80401u && R.dhcp.nm == 0xFFFFFF00u, "AP address 192.168.4.1/24");
    check(F.dhcp_deinits == 0, "a started server is not deinitialised");
    check(F.cyw_enter == 1 && F.cyw_exit == 1, "the start holds the thread lock once");
    zrb_dhcp_stop();
    check(F.dhcp_deinits == 1 && R.dhcp.pcbs == 0, "stop removes the server");
    puts("ok   AP DHCP server starts on 192.168.4.1/24 and stops cleanly");
}

// A failed start leaves no state: the wrapper deinitialises, and reports the
// init's status, not the deinit's.
static void s_dhcp_failure_atomic(void) {
    start();
    F.dhcp_init_err = -12; // ENOMEM from the port
    check(zrb_dhcp_start() == -12, "the init status is returned");
    check(F.dhcp_deinits == 1, "a failed start is cleaned up here");
    check(R.dhcp.pcbs == 0 && dhcp_server_status(&R.dhcp) != 0, "no server state is left");
    check(F.cyw_enter == 1 && F.cyw_exit == 1, "the thread lock is released on the failure");
    puts("ok   a failed AP DHCP start leaves no state and reports its own status");
}

// A second start while the server is up does not init it again: the first
// server's UDP PCB on port 67 would be orphaned otherwise.
static void s_dhcp_start_idempotent(void) {
    start();
    check(zrb_dhcp_start() == 0, "first start");
    check(zrb_dhcp_start() == 0, "second start while up returns success");
    check(F.dhcp_inits == 1, "the server is initialised once");
    check(F.dhcp_deinits == 0 && R.dhcp.pcbs == 1, "the first server is still the one bound");
    zrb_dhcp_stop();
    check(zrb_dhcp_start() == 0 && F.dhcp_inits == 2, "a start after stop initialises again");
    zrb_dhcp_stop();
    zrb_dhcp_stop(); // a second stop is safe
    check(F.dhcp_deinits == 3 && R.dhcp.pcbs == 0, "each stop deinitialises what is up");
    puts("ok   a second AP DHCP start does not orphan the first server's port 67 PCB");
}

// Before init nothing is locked, nothing is stored, and every blocking state is
// reported. The process takes no lock and no record.
static void s_preinit_guards(void) {
    memset(&F, 0, sizeof F);
    check(!R.init, "fresh process is not initialised");
    check(!zrb_ready(), "not ready before init");
    check(!znr_radio_runtime_save_selection(ssid_a, 8, key_a, 8), "save before init refused");
    check(!R.saved_present, "a refused save stores nothing");
    znr_radio_runtime_forget_selection(); // safe with no lock
    check(!R.saved_present && R.saved_ssid_len == 0, "forget before init leaves no record");
    zrb_saved_t out;
    memset(&out, 0xA5, sizeof out);
    check(!zrb_saved_selection(&out) && all_zero(&out, sizeof out), "no selection before init");
    check(zrb_busy_probe() == (ZNX_RADIO_PROBE_TRAFFIC | ZNX_RADIO_PROBE_SCAN_BUSY |
        ZNX_RADIO_PROBE_TRIAL | ZNX_RADIO_PROBE_WRITING), "pre-init probe reports every blocking bit");
    check(F.trace_len == 0 && locks_claimed == 0, "no lock is taken before init");
    puts("ok   before init, save refuses, forget and reads are safe, the probe fails closed");
}

// The serial lock is paired by its own record. Before init a lock/unlock pair
// touches no lock at all; an unpaired unlock releases nothing; after init the
// lock is taken and released once, in order.
static void s_serial_pairing(void) {
    memset(&F, 0, sizeof F);
    zrb_serial_lock();
    zrb_serial_unlock();
    check(F.trace_len == 0 && locks_claimed == 0, "a pre-init lock pair touches no lock");
    zrb_serial_unlock();
    check(F.trace_len == 0, "an unpaired pre-init unlock releases nothing");
    start();
    zrb_serial_unlock();
    check(F.trace_len == 0, "an unpaired unlock after init releases nothing");
    zrb_serial_lock();
    check(F.trace_len == 1 && F.trace[0] == 6, "the lock takes the serial lock");
    zrb_serial_unlock();
    check(F.trace_len == 2 && F.trace[1] == 7, "the unlock releases it once");
    puts("ok   the serial lock pairs its unlock: nothing is touched before init");
}

typedef void (*scenario_t)(void);
static const struct {
    const char *name;
    scenario_t run;
} scenarios[] = {
    {"serial_pairing", s_serial_pairing},
    {"init_once", s_init_once},
    {"init_claim_fails", s_init_claim_fails},
    {"core_clock_epoch", s_core_clock_epoch},
    {"lock_order", s_lock_order},
    {"saved_refused", s_saved_refused},
    {"saved_bounds", s_saved_bounds},
    {"saved_replace_wipes", s_saved_replace_wipes},
    {"saved_names", s_saved_names},
    {"saved_forget_wipes", s_saved_forget_wipes},
    {"busy_probe", s_busy_probe},
    {"dhcp_success", s_dhcp_success},
    {"dhcp_failure_atomic", s_dhcp_failure_atomic},
    {"dhcp_start_idempotent", s_dhcp_start_idempotent},
    {"preinit_guards", s_preinit_guards},
};

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "usage: runtime_test <scenario>\n");
        return 2;
    }
    for (size_t i = 0; i < sizeof scenarios / sizeof scenarios[0]; i++) {
        if (strcmp(argv[1], scenarios[i].name) == 0) {
            scenarios[i].run();
            return 0;
        }
    }
    fprintf(stderr, "unknown scenario %s\n", argv[1]);
    return 2;
}

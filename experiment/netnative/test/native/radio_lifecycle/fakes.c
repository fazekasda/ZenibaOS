// SPDX-License-Identifier: Apache-2.0
//
// Fakes of the N89 host test. The pico-sdk, CYW43 and lwIP stubs of the N88 test
// (radio_runtime/stub) supply the types; this file supplies the calls.

#include <pthread.h>
#include <stdarg.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>

#include "cyw43.h"
#include "dhcpserver.h"
#include "lwip/ip_addr.h"
#include "pico/multicore.h"
#include "pico/sync.h"
#include "pico/time.h"

#include "fakes.h"
#include "radio_rules.h"
#include "zeniba_wifi_native.h"
#include "znet_radio.h"
#include "znet_radio_board.h"
#include "znet_radio_service.h"
#include "znet_saved_join.h"

int fk_claims_fail;
int fk_board_rc;
uint32_t fk_trial;
int fk_writing;
int fk_board_up_on_fail;
int fk_quiet_pending;
int fk_never_quiet;
int fk_steps;
uint64_t fk_step_ms = 10;
static int service_up;
static int port_depth; // port lock takes not yet released

static _Thread_local unsigned tl_core;
static uint64_t now_ms;
static char log[FK_LOG_MAX][FK_LOG_LEN];
static int log_n;
static const znr_service_t *bound;


static void event(const char *fmt, ...) {
    if (log_n >= FK_LOG_MAX) {
        return;
    }
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(log[log_n], FK_LOG_LEN, fmt, ap);
    va_end(ap);
    log_n++;
}

void fk_set_core(unsigned core) {
    tl_core = core;
}

void fk_now(uint64_t ms) {
    now_ms = ms;
}

void fk_reset(void) {
    bound = NULL;
    tl_core = 0;
    now_ms = 0;
    log_n = 0;
    fk_claims_fail = 0;
    fk_board_rc = 0;
    fk_trial = 0;
    fk_writing = 0;
    fk_board_up_on_fail = 0;
    fk_quiet_pending = 0;
    fk_never_quiet = 0;
    fk_steps = 0;
    fk_step_ms = 10;
    fk_port_locks = 0;
    fk_port_unlocks = 0;
    port_depth = 0;
    fk_forgets = 0;
    fk_forgets_unlocked = 0;
    fk_drops = 0;
    fk_drops_unlocked = 0;
    service_up = 0;
}

void fk_clear_log(void) {
    log_n = 0;
}

int fk_log_count(void) {
    return log_n;
}

const char *fk_log_at(int i) {
    return log[i];
}

int fk_log_has(const char *e) {
    for (int i = 0; i < log_n; i++) {
        if (strcmp(log[i], e) == 0) {
            return 1;
        }
    }
    return 0;
}

// ---- pico-sdk ---------------------------------------------------------------------

uint get_core_num(void) {
    return tl_core;
}

absolute_time_t get_absolute_time(void) {
    absolute_time_t t = {now_ms * 1000u};
    return t;
}

uint32_t to_ms_since_boot(absolute_time_t t) {
    return (uint32_t)(t.us / 1000u);
}

// The runtime's locks: claimed once each, never taken twice.
static spin_lock_t locks[4] = {{0}, {1}, {2}, {3}};
static int locks_claimed;
static int held[4];

int spin_lock_claim_unused(bool required) {
    (void)required;
    if (fk_claims_fail || locks_claimed >= 4) {
        return -1;
    }
    return locks_claimed++;
}

spin_lock_t *spin_lock_instance(uint num) {
    return &locks[num];
}

uint32_t spin_lock_blocking(spin_lock_t *lock) {
    if (held[lock->id]) {
        fprintf(stderr, "FAIL lock %d taken while held\n", lock->id);
        _Exit(1);
    }
    held[lock->id] = 1;
    return 0x55u;
}

void spin_unlock(spin_lock_t *lock, uint32_t saved) {
    if (!held[lock->id] || saved != 0x55u) {
        fprintf(stderr, "FAIL lock %d released without its take\n", lock->id);
        _Exit(1);
    }
    held[lock->id] = 0;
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
        _Exit(1);
    }
    m->held = true;
}

void mutex_exit(mutex_t *m) {
    if (!m->held) {
        fprintf(stderr, "FAIL the mutex is released without its take\n");
        _Exit(1);
    }
    m->held = false;
}

// ---- CYW43 and DHCP (the runtime links them; the lifecycle never reaches them) --

cyw43_t cyw43_state;
void cyw43_stub_enter(void) {}
void cyw43_stub_exit(void) {}

void dhcp_server_init(dhcp_server_t *d, ip_addr_t *ip, ip_addr_t *nm) {
    (void)ip;
    (void)nm;
    d->status = 0;
    d->pcbs = 1;
}

void dhcp_server_deinit(dhcp_server_t *d) {
    d->pcbs = 0;
}

int dhcp_server_status(const dhcp_server_t *d) {
    return d->pcbs != 0 ? 0 : d->status;
}

uint32_t znx_xfer_live_count(void) {
    return 0;
}

uint32_t znx_xfer_held(void) {
    return 0;
}

uint32_t znx_scan_running(void *c) {
    (void)c;
    return 0;
}

// ---- Settings ----------------------------------------------------------------------

int znx_wifi_trial(zwn_trial_t *out) {
    (void)out;
    return (int)fk_trial;
}

int zpv_writing(void) {
    return fk_writing;
}

// ---- the board and the service table --------------------------------------------

// Records whether the runtime was initialised when the board started.
int znr_radio_board_start(void) {
    event(zrb_ready() ? "board_start:ready" : "board_start:unready");
    // A successful start initialises the service. A failing start initialises it
    // only when the scenario says the failure came after the service init.
    if (fk_board_rc == 0 || fk_board_up_on_fail) {
        service_up = 1;
    }
    return fk_board_rc;
}


// The binding a guest reaches: the table, or NULL after a refusal or a quiesce.
void znr_bind(const znr_service_t *svc, void *ctx) {
    (void)ctx;
    bound = svc;
    event(svc != NULL ? "bind:table" : "bind:null");
}

static int f_claim(void *ctx, uint8_t slot, uint32_t generation, int takeover, znr_grant_t *out,
    int *fresh) {
    (void)ctx;
    (void)takeover;
    event("claim");
    out->slot = slot;
    out->takeover = 0;
    out->generation = generation;
    out->sequence = 7;
    *fresh = 1;
    return ZNR_OK;
}

static int f_release(void *ctx, const znr_grant_t *grant) {
    (void)ctx;
    (void)grant;
    event("release");
    return ZNR_OK;
}

static int f_switch(void *ctx, const znr_grant_t *grant, const znr_target_t *target) {
    (void)ctx;
    (void)grant;
    (void)target;
    event("switch");
    return ZNR_OK;
}

static int f_configure(void *ctx, const znr_grant_t *grant, const znr_config_t *config) {
    (void)ctx;
    (void)grant;
    (void)config;
    event("configure");
    return ZNR_OK;
}

static int f_clients(void *ctx, const znr_grant_t *grant, uint8_t macs[][6], uint32_t cap) {
    (void)ctx;
    (void)grant;
    (void)macs;
    (void)cap;
    return 0;
}

static void f_caps(void *ctx, znr_caps_t *out) {
    (void)ctx;
    memset(out, 0, sizeof *out);
}

static int f_holder(void *ctx, znr_grant_t *out) {
    (void)ctx;
    (void)out;
    return 0;
}

static void f_owner_stopped(void *ctx, uint8_t slot, uint32_t generation) {
    (void)ctx;
    event("owner:%u:%u", (unsigned)slot, (unsigned)generation);
}

static void f_force_stop(void *ctx, uint8_t cause) {
    (void)ctx;
    event("force:%u", (unsigned)cause);
}

static void f_reset(void *ctx) {
    (void)ctx;
    event("reset");
}

static const znr_service_t service = {
    .claim = f_claim,
    .release = f_release,
    .switch_to = f_switch,
    .configure = f_configure,
    .clients = f_clients,
    .capabilities = f_caps,
    .holder = f_holder,
    .owner_stopped = f_owner_stopped,
    .force_stop = f_force_stop,
    .reset = f_reset,
};

const znr_service_t *znr_radio_service_table(void) {
    return service_up ? &service : NULL;
}

// Quiet is shown when no action is pending: the scenario sets how many steps the
// service needs (an asynchronous completion), or that it never gets there.
bool znr_radio_service_quiet(void) {
    return service_up && fk_quiet_pending == 0 && !fk_never_quiet;
}

// One core 0 service step: the clock advances, and one pending action completes.
void znr_radio_service_step(void) {
    fk_steps++;
    now_ms += fk_step_ms;
    if (fk_quiet_pending > 0) {
        fk_quiet_pending--;
    }
}


const znr_service_t *fk_bound_table(void) {
    return bound;
}

// The port lock the lifecycle takes around its pending-copy wipe (N92 follow-up). The
// host test has no Settings calls, so the lock is a counted no-op: a scenario can see
// that the wipe ran under it, and the test checks after every scenario that each take
// was released (N93 follow-up). The lock is recursive on hardware, so the fake keeps a
// depth: a forget or drop sees whether it runs with the lock held (N93 review).
int fk_port_locks;
int fk_port_unlocks;
void zwn_port_lock(void) {
    fk_port_locks++;
    port_depth++;
}
void zwn_port_unlock(void) {
    fk_port_unlocks++;
    port_depth--;
}

// The record forget and the copy drop the lifecycle calls, wrapped at link time
// (-Wl,--wrap in run.sh): each call is counted, and so is each call made with the port
// lock not held. The real function then runs. Calls inside znet_saved_join.c itself
// (its start and settle drop the copy) need not pass through the wrapper.
int fk_forgets;
int fk_forgets_unlocked;
int fk_drops;
int fk_drops_unlocked;
void __real_znr_radio_runtime_forget_selection(void);
void __wrap_znr_radio_runtime_forget_selection(void) {
    fk_forgets++;
    if (port_depth <= 0) {
        fk_forgets_unlocked++;
    }
    __real_znr_radio_runtime_forget_selection();
}
void __real_znr_saved_join_drop(znr_saved_join_t *p);
void __wrap_znr_saved_join_drop(znr_saved_join_t *p) {
    fk_drops++;
    if (port_depth <= 0) {
        fk_drops_unlocked++;
    }
    __real_znr_saved_join_drop(p);
}

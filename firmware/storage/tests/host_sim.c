// SPDX-License-Identifier: Apache-2.0
//
// Simulated port for the flash service host tests (task S02). host_sim.h
// describes the model. Everything shared between the simulated cores is
// atomic; the DMA table has its own mutex.

#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include <stdbool.h>
#include <stdint.h>

// The DMA rule reads the simulated registers one at a time, as the badge
// reads dma_hw, so the channels can move between two reads.
uint32_t sim_dma_reg_ctrl(uint32_t ch);
uint32_t sim_dma_reg_read_addr(uint32_t ch);
uint32_t sim_dma_reg_write_addr(uint32_t ch);
#define ZF_DMA_CTRL(n) sim_dma_reg_ctrl(n)
#define ZF_DMA_READ_ADDR(n) sim_dma_reg_read_addr(n)
#define ZF_DMA_WRITE_ADDR(n) sim_dma_reg_write_addr(n)
uint32_t sim_dma_reg_trans_count(uint32_t ch);
uint32_t sim_dma_reg_reload(uint32_t ch);
#define ZF_DMA_TRANS_COUNT(n) sim_dma_reg_trans_count(n)
#define ZF_DMA_TCR_RELOAD(n) sim_dma_reg_reload(n)
bool sim_dma_guarded(void);
#define ZF_DMA_GUARDED() sim_dma_guarded()

#include "host_sim.h"
#include "zeniba_flash.h"
#include "zeniba_flash_port.h"

sim_config_t sim_cfg;
sim_counters_t sim_count;
uint8_t *sim_flash;

enum { RUN = 0, LOCKED_OUT = 1, PARKED_GC = 2 };

typedef struct {
    _Atomic bool running;
    _Atomic bool masked;
    _Atomic bool handler;
    _Atomic bool stack_psram;
    _Atomic bool on_sram_stack;
    _Atomic bool in_service;
    _Atomic int state;
    _Atomic uint32_t lockout_req;
    _Atomic uint32_t lockout_ack;
    _Atomic uint32_t park_req;
    _Atomic uint32_t park_ack;
} core_t;

static core_t cores[2];
static _Thread_local int me = -1;
static _Atomic int xip_off;
static _Atomic uint32_t lockout_id;
static _Atomic uint32_t park_epoch;
static _Atomic int svc_owner = -1;
static _Atomic int gc_lock;
static _Atomic int inject_masked_hazard;
static _Atomic int handoff_watch = -1, handoff_from = -1;
static _Atomic uint32_t churn_mask;
static _Atomic bool dma_guard = true;   // ACCESSCTRL_DMA.DMA clear, as the badge's constructor leaves it
static _Atomic uint32_t lockout_attempts;

typedef struct {
    _Atomic uint32_t m0_timing, m1_timing, m1_rfmt, m1_rcmd, m1_wfmt, m1_wcmd;
} sim_qmi_t;
static sim_qmi_t qmi;

typedef struct {
    zf_dma_channel_t reg;
    uint32_t dur_us;
    uint32_t end_us;
} sim_dma_t;
static sim_dma_t dma[ZF_DMA_CHANNELS];
static uint32_t dma_starts[ZF_DMA_CHANNELS];
static pthread_mutex_t dma_mu = PTHREAD_MUTEX_INITIALIZER;

static inline void relax(void) {
    sched_yield();
}

uint32_t sim_now_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)((uint64_t)ts.tv_sec * 1000000u + (uint64_t)ts.tv_nsec / 1000u);
}

void sim_sleep_us(uint32_t us) {
    struct timespec ts = { us / 1000000u, (long)(us % 1000000u) * 1000L };
    nanosleep(&ts, NULL);
}

static void qmi_configured(void) {
    qmi.m0_timing = SIM_M0_TIMING;
    qmi.m1_timing = SIM_M1_TIMING;
    qmi.m1_rfmt = 0x000492a8u;
    qmi.m1_rcmd = 0x0000f0ebu;
    qmi.m1_wfmt = 0x000012aau;
    qmi.m1_wcmd = 0x00000038u;
}

static bool qmi_ok(void) {
    return qmi.m0_timing == SIM_M0_TIMING && qmi.m1_timing == SIM_M1_TIMING && qmi.m1_rfmt == 0x000492a8u
           && qmi.m1_rcmd == 0x0000f0ebu && qmi.m1_wfmt == 0x000012aau && qmi.m1_wcmd == 0x00000038u;
}

void sim_reset(void) {
    if (sim_flash == NULL) {
        sim_flash = malloc(ZF_FLASH_BYTES);
    }
    memset(sim_flash, 0xff, ZF_FLASH_BYTES);
    memset(&sim_cfg, 0, sizeof(sim_cfg));
    sim_cfg.erase_us = 200;
    sim_cfg.program_us = 20;
    sim_cfg.stuck_offset = -1;
    memset(&sim_count, 0, sizeof(sim_count));
    for (int i = 0; i < 2; i++) {
        cores[i].running = i == 0;
        cores[i].masked = false;
        cores[i].handler = false;
        cores[i].stack_psram = i == 1;  // the P04 worker stack is in the PSRAM heap
        cores[i].on_sram_stack = false;
        cores[i].in_service = false;
        cores[i].state = RUN;
        cores[i].lockout_req = 0;
        cores[i].lockout_ack = 0;
        cores[i].park_req = 0;
        cores[i].park_ack = 0;
    }
    xip_off = 0;
    svc_owner = -1;
    gc_lock = 0;
    inject_masked_hazard = 0;
    handoff_watch = -1;
    handoff_from = -1;
    churn_mask = 0;
    dma_guard = true;
    qmi_configured();
    pthread_mutex_lock(&dma_mu);
    memset(dma, 0, sizeof(dma));
    pthread_mutex_unlock(&dma_mu);
    zf_init();
}

void sim_bind_core(int core) {
    me = core;
}

int sim_core(void) {
    return me;
}

void sim_set_running(int core, bool running) {
    cores[core].running = running;
}

void sim_set_stack_in_psram(int core, bool psram) {
    cores[core].stack_psram = psram;
}

void sim_set_masked(bool masked) {
    cores[me].masked = masked;
}

void sim_set_handler(bool in_handler) {
    cores[me].handler = in_handler;
}

bool sim_core_takes_irq(int core) {
    core_t *c = &cores[core];
    return c->running && !c->masked && !c->handler && c->state == RUN;
}

bool sim_in_service(int core) {
    return cores[core].in_service;
}

void sim_poll(void) {
    core_t *c = &cores[me];
    if (c->masked || c->handler) {
        return;
    }
    // The SIO FIFO interrupt outranks the collector's lowest-priority doorbell.
    uint32_t req = c->lockout_req;
    if (req != 0) {
        c->state = LOCKED_OUT;
        c->lockout_ack = req;
        sim_count.lockouts_answered++;
        // The patched SDK handler spins in RAM with interrupts masked and
        // touches nothing else.
        while (c->lockout_req == req) {
            relax();
        }
        c->state = RUN;
    }
    uint32_t ep = c->park_req;
    if (ep != 0) {
        if (c->in_service) {
            sim_count.gc_parked_writer++;
        }
        c->state = PARKED_GC;
        c->park_ack = ep;
        while (c->park_req == ep) {
            relax();
        }
        c->park_ack = 0;
        c->state = RUN;
    }
}

void sim_psram_touch(void) {
    if (xip_off) {
        sim_count.psram_faults++;
    } else if (!qmi_ok()) {
        sim_count.timing_faults++;
    }
}

bool sim_gc_collect(uint32_t park_timeout_us, uint32_t touches) {
    while (atomic_exchange(&gc_lock, 1)) {
        sim_poll();
        relax();
    }
    core_t *c = &cores[me];
    core_t *p = &cores[1 - me];
    c->masked = true;
    bool parked = false, ok = true;
    if (p->running) {
        uint32_t ep = ++park_epoch;
        p->park_req = ep;
        uint32_t t0 = sim_now_us();
        while (p->park_ack != ep) {
            if (sim_now_us() - t0 >= park_timeout_us) {
                ok = false;
                break;
            }
            relax();
        }
        parked = ok;
        if (!ok) {
            p->park_req = 0;
        }
    }
    if (ok) {
        for (uint32_t i = 0; i < touches; i++) {
            sim_psram_touch();
        }
        sim_count.gc_collections++;
    } else {
        sim_count.gc_timeouts++;
    }
    if (parked) {
        p->park_req = 0;
    }
    c->masked = false;
    gc_lock = 0;
    sim_poll();
    return ok;
}

// ---- DMA ----

// The simulation's own judgement of one address the channel is touching now.
static bool sim_protected(uint32_t addr) {
    return zf_dma_protected((zf_span_t){ addr, addr });
}

void sim_dma_config(uint32_t ch, uint32_t read_addr, uint32_t write_addr, uint32_t dur_us, int chain_to, bool enabled) {
    pthread_mutex_lock(&dma_mu);
    uint32_t chain = chain_to < 0 ? ch : (uint32_t)chain_to;
    dma[ch].reg.ctrl = (enabled ? ZF_DMA_CTRL_EN : 0) | (chain << ZF_DMA_CTRL_CHAIN_LSB);
    dma[ch].reg.read_addr = read_addr;
    dma[ch].reg.write_addr = write_addr;
    dma[ch].dur_us = dur_us;
    pthread_mutex_unlock(&dma_mu);
}

// A CPU write to CTRL_TRIG with EN set.
static void trigger_locked(uint32_t ch, uint32_t now) {
    dma_starts[ch]++;
    dma[ch].reg.ctrl |= ZF_DMA_CTRL_BUSY | ZF_DMA_CTRL_EN;
    dma[ch].end_us = now + dma[ch].dur_us;
}

// A chain or other hardware trigger: ignored by a disabled channel.
static void hw_trigger_locked(uint32_t ch, uint32_t now) {
    if (dma[ch].reg.ctrl & ZF_DMA_CTRL_EN) {
        trigger_locked(ch, now);
    }
}

// The channel finishes now and starts the one it chains to.
static void finish_locked(uint32_t i, uint32_t now) {
    dma[i].reg.ctrl &= ~ZF_DMA_CTRL_BUSY;
    uint32_t next = (dma[i].reg.ctrl & ZF_DMA_CTRL_CHAIN_MASK) >> ZF_DMA_CTRL_CHAIN_LSB;
    if (next != i) {
        hw_trigger_locked(next, now);
    }
}

void sim_dma_trigger(uint32_t ch) {
    pthread_mutex_lock(&dma_mu);
    trigger_locked(ch, sim_now_us());
    pthread_mutex_unlock(&dma_mu);
}

bool sim_dma_busy(uint32_t ch) {
    pthread_mutex_lock(&dma_mu);
    bool b = (dma[ch].reg.ctrl & ZF_DMA_CTRL_BUSY) != 0;
    pthread_mutex_unlock(&dma_mu);
    return b;
}

void sim_dma_abort_all(void) {
    pthread_mutex_lock(&dma_mu);
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        dma[i].reg.ctrl &= ~ZF_DMA_CTRL_BUSY;
    }
    pthread_mutex_unlock(&dma_mu);
}

void sim_dma_update(void) {
    uint32_t now = sim_now_us();
    pthread_mutex_lock(&dma_mu);
    for (bool changed = true; changed;) {
        changed = false;
        for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
            if ((dma[i].reg.ctrl & ZF_DMA_CTRL_BUSY) && (int32_t)(now - dma[i].end_us) >= 0) {
                finish_locked(i, dma[i].end_us);
                changed = true;
            }
        }
    }
    if (xip_off) {
        for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
            if ((dma[i].reg.ctrl & ZF_DMA_CTRL_BUSY)
                && (sim_protected(dma[i].reg.read_addr) || sim_protected(dma[i].reg.write_addr))) {
                sim_count.psram_faults++;
            }
        }
    }
    pthread_mutex_unlock(&dma_mu);
}

bool sim_dma_guarded(void) {
    return dma_guard;
}

void sim_dma_set_guarded(bool guarded) {
    dma_guard = guarded;
}

bool zf_port_dma_guarded(void) {
    return dma_guard;
}

void sim_inject_masked_dma_hazard(void) {
    inject_masked_hazard = 1;
}

void sim_dma_churn(uint32_t mask) {
    churn_mask = mask;
}

void sim_dma_handoff(int watch, int from) {
    handoff_from = from;
    handoff_watch = watch;
}

void sim_dma_hw_trigger(uint32_t ch) {
    pthread_mutex_lock(&dma_mu);
    hw_trigger_locked(ch, sim_now_us());
    pthread_mutex_unlock(&dma_mu);
}

uint32_t sim_dma_ctrl(uint32_t ch) {
    pthread_mutex_lock(&dma_mu);
    uint32_t v = dma[ch].reg.ctrl;
    pthread_mutex_unlock(&dma_mu);
    return v;
}

uint32_t sim_dma_reg_ctrl(uint32_t ch) {
    sim_dma_update();
    pthread_mutex_lock(&dma_mu);
    uint32_t v = dma[ch].reg.ctrl;
    // A channel that restarts all the time: its busy bit differs on every read.
    if (churn_mask & (1u << ch)) {
        dma[ch].reg.ctrl ^= ZF_DMA_CTRL_BUSY;
        dma[ch].end_us = sim_now_us() + dma[ch].dur_us;
    }
    // One-shot: right after this read, `from` finishes and starts its chain
    // target, which may be the channel just read.
    if ((int)ch == handoff_watch) {
        int from = handoff_from;
        handoff_watch = -1;
        if (from >= 0 && (dma[from].reg.ctrl & ZF_DMA_CTRL_BUSY)) {
            finish_locked((uint32_t)from, sim_now_us());
        }
    }
    pthread_mutex_unlock(&dma_mu);
    return v;
}

uint32_t sim_dma_starts(uint32_t ch) {
    pthread_mutex_lock(&dma_mu);
    uint32_t n = dma_starts[ch];
    pthread_mutex_unlock(&dma_mu);
    return n;
}

void sim_dma_set_bits(uint32_t ch, uint32_t bits) {
    pthread_mutex_lock(&dma_mu);
    dma[ch].reg.ctrl |= bits;
    pthread_mutex_unlock(&dma_mu);
}

uint32_t sim_dma_reg_read_addr(uint32_t ch) {
    pthread_mutex_lock(&dma_mu);
    uint32_t v = dma[ch].reg.read_addr;
    pthread_mutex_unlock(&dma_mu);
    return v;
}

uint32_t sim_dma_reg_trans_count(uint32_t ch) {
    pthread_mutex_lock(&dma_mu);
    uint32_t v = dma[ch].reg.trans_count;
    pthread_mutex_unlock(&dma_mu);
    return v;
}

uint32_t sim_dma_reg_reload(uint32_t ch) {
    pthread_mutex_lock(&dma_mu);
    uint32_t v = dma[ch].reg.reload;
    pthread_mutex_unlock(&dma_mu);
    return v;
}

void sim_dma_shape(uint32_t ch, uint32_t ctrl_bits, uint32_t trans_count, uint32_t reload) {
    pthread_mutex_lock(&dma_mu);
    dma[ch].reg.ctrl |= ctrl_bits;
    dma[ch].reg.trans_count = trans_count;
    dma[ch].reg.reload = reload;
    pthread_mutex_unlock(&dma_mu);
}

uint32_t sim_dma_reg_write_addr(uint32_t ch) {
    pthread_mutex_lock(&dma_mu);
    uint32_t v = dma[ch].reg.write_addr;
    pthread_mutex_unlock(&dma_mu);
    return v;
}

// The simulation's own view, read atomically: channels really running on
// flash or PSRAM.
static uint32_t hazards_now(void) {
    uint32_t mask = 0;
    pthread_mutex_lock(&dma_mu);
    for (uint32_t i = 0; i < ZF_DMA_CHANNELS; i++) {
        if ((dma[i].reg.ctrl & ZF_DMA_CTRL_BUSY) && (dma[i].reg.ctrl & ZF_DMA_CTRL_EN)
            && (sim_protected(dma[i].reg.read_addr) || sim_protected(dma[i].reg.write_addr))) {
            mask |= 1u << i;
        }
    }
    pthread_mutex_unlock(&dma_mu);
    return mask;
}

// ---- the port ----

uint32_t zf_now_us(void) {
    return sim_now_us();
}

bool zf_port_thread_context(void) {
    return !cores[me].masked && !cores[me].handler;
}

bool zf_port_lock(uint32_t timeout_us) {
    uint32_t t0 = sim_now_us();
    for (;;) {
        int expected = -1;
        if (atomic_compare_exchange_strong(&svc_owner, &expected, me)) {
            cores[me].in_service = true;
            return true;
        }
        if (expected == me) {
            return false;
        }
        if (sim_now_us() - t0 >= timeout_us) {
            return false;
        }
        sim_poll();
        relax();
    }
}

void zf_port_unlock(void) {
    cores[me].in_service = false;
    svc_owner = -1;
}

// The statistics lock: masks the simulated core, then spins. While a core
// holds it, it answers no lockout or park request (it never polls).
static atomic_flag stats_flag = ATOMIC_FLAG_INIT;
_Atomic uint32_t sim_stats_lock_waits;
_Atomic uint32_t sim_stats_lock_taken;
static void (*_Atomic stats_hook)(void);

void sim_stats_hook(void (*fn)(void)) {
    stats_hook = fn;
}

uint32_t zf_port_stats_lock(void) {
    uint32_t was = 0;
    if (me >= 0) {
        was = cores[me].masked;
        cores[me].masked = true;
    }
    while (atomic_flag_test_and_set_explicit(&stats_flag, memory_order_acquire)) {
        sim_stats_lock_waits++;
        relax();
    }
    sim_stats_lock_taken++;
    // One-shot test hook, run while this core holds the lock.
    void (*fn)(void) = atomic_exchange(&stats_hook, NULL);
    if (fn != NULL) {
        fn();
    }
    return was;
}

void zf_port_stats_unlock(uint32_t state) {
    atomic_flag_clear_explicit(&stats_flag, memory_order_release);
    if (me >= 0) {
        cores[me].masked = state != 0;
    }
}

int zf_port_dma_check(uint32_t *offender) {
    if (cores[me].masked && atomic_exchange(&inject_masked_hazard, 0)) {
        *offender = 0;
        return ZF_DMA_BUSY;
    }
    int verdict = (int)zf_dma_check(offender);
    if (!cores[me].masked) {
        sim_poll();
    }
    return verdict;
}

int zf_port_park_peer(uint32_t timeout_us) {
    core_t *p = &cores[1 - me];
    // Counted with or without a peer, so single-threaded tests can use it.
    if (sim_cfg.refuse_every && ++lockout_attempts % sim_cfg.refuse_every == 0) {
        return -1;
    }
    if (!p->running) {
        return 0;
    }
    uint32_t t0 = sim_now_us();
    if (sim_cfg.allow_lockouts > 0) {
        sim_cfg.allow_lockouts--;
    } else if (sim_cfg.refuse_lockouts > 0) {
        sim_cfg.refuse_lockouts--;
        while (sim_now_us() - t0 < timeout_us) {
            sim_poll();
            relax();
        }
        return -1;
    }
    uint32_t id = ++lockout_id;
    p->lockout_req = id;
    while (p->lockout_ack != id) {
        sim_poll();
        if (sim_now_us() - t0 >= timeout_us) {
            p->lockout_req = 0;
            return -1;
        }
        relax();
    }
    return 1;
}

void zf_port_release_peer(void) {
    cores[1 - me].lockout_req = 0;
}

uint32_t zf_port_mask(void) {
    bool was = cores[me].masked;
    cores[me].masked = true;
    return was;
}

void zf_port_unmask(uint32_t state) {
    cores[me].masked = state != 0;
}

void zf_port_run_on_sram_stack(void (*fn)(void)) {
    cores[me].on_sram_stack = true;
    fn();
    cores[me].on_sram_stack = false;
}

uint32_t zf_port_stack_peak(void) {
    return 0;
}

void zf_port_qmi_save(zf_qmi_t *out) {
    out->m0_timing = qmi.m0_timing;
    out->m1_timing = qmi.m1_timing;
    out->m1_rfmt = qmi.m1_rfmt;
    out->m1_rcmd = qmi.m1_rcmd;
    out->m1_wfmt = qmi.m1_wfmt;
    out->m1_wcmd = qmi.m1_wcmd;
}

bool zf_port_qmi_restore(const zf_qmi_t *saved) {
    qmi.m0_timing = saved->m0_timing;
    bool repaired = false;
#define FIX(f) if (qmi.f != saved->f) { qmi.f = saved->f; repaired = true; }
    FIX(m1_timing) FIX(m1_rfmt) FIX(m1_rcmd) FIX(m1_wfmt) FIX(m1_wcmd)
#undef FIX
    return repaired;
}

// What must hold whenever the flash leaves XIP mode.
static void check_held(void) {
    core_t *c = &cores[me];
    core_t *p = &cores[1 - me];
    if (!c->masked || (p->running && p->state != LOCKED_OUT) || hazards_now() != 0) {
        sim_count.order_faults++;
    }
    if (c->stack_psram && !c->on_sram_stack) {
        sim_count.stack_faults++;
    }
}

static void enter_op(void) {
    check_held();
    xip_off = 1;
    qmi.m0_timing = SIM_M0_RESET;
    qmi.m1_timing = SIM_M1_RESET;
    sim_count.ops++;
}

static void leave_op(uint32_t us) {
    // DMA keeps running during the operation; the engine thread and this
    // update both check it against xip_off.
    uint32_t t0 = sim_now_us();
    while (sim_now_us() - t0 < us) {
        sim_dma_update();
        sim_sleep_us(us > 50 ? 25 : 5);
    }
    sim_dma_update();
    check_held();
    // The ROM returns to XIP mode through boot2 with default flash timing;
    // the SDK's CS1 callback reinitialises the PSRAM window unless told not to.
    if (!sim_cfg.clobber_m1) {
        qmi.m1_timing = SIM_M1_TIMING;
    }
    xip_off = 0;
}

void zf_port_hw_erase(uint32_t flash_offset, uint32_t len) {
    enter_op();
    memset(sim_flash + flash_offset, 0xff, len);
    leave_op(sim_cfg.erase_us);
}

void zf_port_hw_program(uint32_t flash_offset, const uint8_t *src, uint32_t len) {
    enter_op();
    for (uint32_t i = 0; i < len; i++) {
        sim_flash[flash_offset + i] &= src[i];
    }
    if (sim_cfg.stuck_offset >= 0 && (uint32_t)sim_cfg.stuck_offset >= flash_offset
        && (uint32_t)sim_cfg.stuck_offset < flash_offset + len) {
        sim_flash[sim_cfg.stuck_offset] |= 1u;
    }
    leave_op(sim_cfg.program_us);
}

const uint8_t *zf_port_flash_ptr(uint32_t flash_offset) {
    return sim_flash + flash_offset;
}

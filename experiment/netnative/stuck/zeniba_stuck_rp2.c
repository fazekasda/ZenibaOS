// SPDX-License-Identifier: Apache-2.0
#include "zeniba_stuck_rp2.h"

#include "zeniba_stuck.h"

#ifdef ZENIBA_PANIC_FAKE_HW
#include "znc_fake_hw.h"
#else
#include "hardware/gpio.h"
#include "hardware/structs/powman.h"
#include "hardware/structs/watchdog.h"
#include "hardware/sync.h"
#include "hardware/timer.h"
#include "hardware/watchdog.h"
#include "pico/platform.h"
#include "pico/time.h"
#include "py/mphal.h"
#include "py/runtime.h"
#endif

// Scratch 5..7 survive watchdog_reboot(pc=0), as K11's panic record uses
// them. The tag differs from K11's, so neither is read as the other.
#define STUCK_TAG 0x4b160001u

static bool rebooted, captured;

void zsr_boot(void) {
    if (captured) {
        return;
    }
    captured = true;
    uint32_t tag = watchdog_hw->scratch[5];
    if (tag != STUCK_TAG || watchdog_hw->scratch[7] != ~(tag ^ watchdog_hw->scratch[6])) {
        return;
    }
    watchdog_hw->scratch[5] = 0;
    watchdog_hw->scratch[6] = 0;
    watchdog_hw->scratch[7] = 0;
    if ((watchdog_hw->reason & WATCHDOG_REASON_FORCE_BITS) == 0 || watchdog_hw->scratch[4] != 0) {
        return;
    }
    rebooted = true;
    // Not the wearer's second RESET tap.
    hw_clear_bits(&powman_hw->chip_reset, POWMAN_PASSWORD_BITS | POWMAN_CHIP_RESET_DOUBLE_TAP_BITS);
}

bool zsr_rebooted(void) {
    return rebooted;
}

static _Noreturn void zsr_reboot(void) {
    save_and_disable_interrupts();
    watchdog_disable();
    watchdog_hw->scratch[5] = 0;
    watchdog_hw->scratch[6] = 0;
    watchdog_hw->scratch[7] = ~STUCK_TAG;
    watchdog_hw->scratch[5] = STUCK_TAG;
    __dsb();
    watchdog_reboot(0, 0, 0);
    for (;;) {
        tight_loop_contents();
    }
}

#ifndef ZENIBA_PANIC_FAKE_HW

static void __attribute__((constructor(103))) stuck_boot_constructor(void) {
    zsr_boot();
}

// HOME (BW_SWITCH_HOME), active low; the input service set up its pull-up.
#define HOME_PIN 22

static zhs_hold_t hold;
static zhs_span_t span;
static volatile uint32_t running; // the outermost span's number, 0 for none
static volatile bool interrupted;
static repeating_timer_t timer;

static bool sample(repeating_timer_t *t) {
    (void)t;
    switch (zhs_hold(&hold, !gpio_get(HOME_PIN), running, time_us_32())) {
        case ZHS_INTERRUPT:
            interrupted = true;
            mp_sched_keyboard_interrupt();
            break;
        case ZHS_ABORT:
            // Taken at the next pending check with the scheduler unlocked.
            mp_sched_vm_abort();
            break;
        case ZHS_REBOOT:
            zsr_reboot();
        default:
            break;
    }
    return true;
}

void zsr_start(void) {
    static bool started;
    if (!started) {
        started = add_repeating_timer_ms(-ZHS_SAMPLE_MS, sample, NULL, &timer);
    }
}

void zsr_enter(void) {
    uint32_t irq = save_and_disable_interrupts();
    bool outer = span.depth == 0;
    uint32_t seq = zhs_enter(&span);
    if (outer) {
        interrupted = false;
        running = seq;
    }
    restore_interrupts(irq);
}

bool zsr_leave(void) {
    uint32_t irq = save_and_disable_interrupts();
    bool was = false;
    if (zhs_leave(&span)) {
        running = 0;
        was = interrupted;
        interrupted = false;
    }
    if (was) {
        // Neither may reach the shell, which runs next.
        MP_STATE_VM(vm_abort) = false;
        if (MP_STATE_THREAD(mp_pending_exception) == MP_OBJ_FROM_PTR(&MP_STATE_VM(mp_kbd_exception))) {
            MP_STATE_THREAD(mp_pending_exception) = MP_OBJ_NULL;
        }
    }
    restore_interrupts(irq);
    return was;
}

// The hooks of k16-scheduled-span.patch in py/scheduler.c.
void zeniba_sched_begin(void);
void zeniba_sched_end(void);
void zeniba_sched_begin(void) {
    zsr_enter();
}
void zeniba_sched_end(void) {
    (void)zsr_leave();
}

void zsr_reset(void) {
    span.depth = 0;
    running = 0;
    interrupted = false;
    MP_STATE_VM(vm_abort) = false;
    // mp_init() keeps the heap lock of micropython.heap_lock(), which an abort
    // would carry into the next VM.
    MP_STATE_THREAD(gc_lock_depth) = 0;
}

#endif

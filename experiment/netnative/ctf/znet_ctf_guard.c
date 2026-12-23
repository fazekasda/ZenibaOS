// SPDX-License-Identifier: Apache-2.0
//
// The guard of the access point. See znet_ctf_guard.h.

#include <stdbool.h>
#include <stdint.h>

#include "znet_ctf_guard.h"

#include "cyw43.h"
#include "hardware/irq.h"
#include "hardware/structs/psm.h"
#include "hardware/structs/sio.h"
#include "hardware/structs/timer.h"
#include "hardware/structs/watchdog.h"
#include "pico/platform.h"

#include "zeniba_net_cover.h"
#include "zeniba_stack_guard.h"

#define ALARM 0u
#define ALARM_BIT (1u << ALARM)
#define RESET_US 20000u // from the end of the radio's power to the reset

#ifndef ZNRC_GUARD_SPIN // the host test's seam, once for each turn of the last loop
#define ZNRC_GUARD_SPIN() ((void)0)
#endif

// Read by the fault handler below, by their names. The stack is for the way from there.
volatile uint8_t znrc_guard_armed __attribute__((used));
uint64_t znrc_fault_stack[16] __attribute__((used));

static struct {
    volatile uint32_t *pins_low; // the register that drives the power pin low
    uint32_t pin;                // its bit there
    uint32_t record[3];          // for scratch 0, 1 and 4, see znc_prepare()
} G;

// The interrupt, and the way on from a hard fault. What it needs was written down by
// znrc_guard_arm(), because the pin is a value of the board's code in flash. It does
// not come back.
static void __attribute__((used)) __not_in_flash_func(guard_expired)(void) {
    *G.pins_low = G.pin;
    // As znc_arm() (zeniba_net_cover.c), whatever a watchdog did before.
    hw_clear_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_ENABLE_BITS | WATCHDOG_CTRL_PAUSE_DBG0_BITS |
        WATCHDOG_CTRL_PAUSE_DBG1_BITS | WATCHDOG_CTRL_PAUSE_JTAG_BITS);
    watchdog_hw->scratch[0] = G.record[0];
    watchdog_hw->scratch[1] = G.record[1];
    watchdog_hw->scratch[4] = G.record[2];
    hw_set_bits(&psm_hw->wdsel, PSM_WDSEL_BITS & ~(PSM_WDSEL_ROSC_BITS | PSM_WDSEL_XOSC_BITS));
    watchdog_hw->load = RESET_US;
    hw_set_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_ENABLE_BITS);
    // After a fault the other core may still run. It cannot keep the radio on, since
    // the pin is driven low again and again. It cannot stop the restart either, by
    // stopping or setting back the watchdog: after twice the time the restart is asked
    // for outright.
    uint32_t since = timer1_hw->timerawl;
    for (;;) {
        ZNRC_GUARD_SPIN();
        *G.pins_low = G.pin;
        if (timer1_hw->timerawl - since >= 2u * RESET_US) {
            hw_set_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_TRIGGER_BITS);
        }
    }
}

// A stack overflow on core 0 (zeniba_stack_guard.h) resets the chip from the guard's
// handler. With the access point on, that is done here instead.
void __attribute__((noinline)) __not_in_flash_func(zsg_before_reset)(void) {
    if (znrc_guard_armed) {
        guard_expired();
    }
}

#ifdef __ARM_ARCH_8M_MAIN__
// Every other hard fault of both cores, which share the vector table in SRAM. The
// stack guard's handler is the vector (zeniba_stack_guard.c) and comes here, in place of
// its breakpoint. The hard fault runs at priority -1, above the guard's interrupt, so a
// fault would otherwise leave the access point on for good. No other fault handler is
// enabled, so bus, memory and usage faults end up here too. With the guard armed the
// handler does what the interrupt does. Without, it stays a bkpt.
//
// The stack pointer may be what was wrong, so nothing uses the stack before it points
// somewhere good. The stack limit goes first, so that setting the pointer is allowed.
void __attribute__((naked, used, section(".time_critical.znrc_fault"))) zsg_other_fault(void) {
    __asm volatile (
        "ldr r0, =znrc_guard_armed\n"
        "ldrb r0, [r0]\n"
        "cbnz r0, 1f\n"
        "bkpt #0\n"
        "1:\n"
        "movs r0, #0\n"
        "msr msplim, r0\n"
        "ldr r0, =znrc_fault_stack + 128\n"
        "msr msp, r0\n"
        "b.w guard_expired\n"
        ".ltorg\n");
}
#endif

void znrc_guard_arm(void) {
    unsigned int pin = CYW43_PIN_WL_REG_ON;
    G.pins_low = pin < 32u ? &sio_hw->gpio_clr : &sio_hw->gpio_hi_clr;
    G.pin = 1u << (pin & 31u);
    znc_prepare(ZNC_CALLER_UNATTENDED, ZNC_STEP_RADIO, G.record);
    __atomic_store_n(&znrc_guard_armed, 1, __ATOMIC_RELEASE); // after what it reads
    znrc_guard_renew();
    timer1_hw->intr = ALARM_BIT;
    irq_clear(TIMER1_IRQ_0);
    irq_set_exclusive_handler(TIMER1_IRQ_0, guard_expired);
    irq_set_priority(TIMER1_IRQ_0, PICO_HIGHEST_IRQ_PRIORITY);
    hw_set_bits(&timer1_hw->inte, ALARM_BIT);
    irq_set_enabled(TIMER1_IRQ_0, true);
}

void znrc_guard_renew(void) {
    if (znrc_guard_armed) {
        timer1_hw->alarm[ALARM] = timer1_hw->timerawl + ZNRC_GUARD_MS * 1000u;
    }
}

void znrc_guard_end(void) {
    if (!znrc_guard_armed) {
        return;
    }
    znrc_guard_armed = 0;
    irq_set_enabled(TIMER1_IRQ_0, false);
    hw_clear_bits(&timer1_hw->inte, ALARM_BIT);
    timer1_hw->armed = ALARM_BIT; // a one disarms
}

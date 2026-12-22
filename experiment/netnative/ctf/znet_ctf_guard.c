// SPDX-License-Identifier: Apache-2.0
//
// The guard of the access point. See znet_ctf_guard.h.

#include <stdbool.h>
#include <stdint.h>

#include "znet_ctf_guard.h"

#if ZENIBA_AP_UNLOCKED

#include "cyw43.h"
#include "hardware/irq.h"
#include "hardware/structs/psm.h"
#include "hardware/structs/sio.h"
#include "hardware/structs/timer.h"
#include "hardware/structs/watchdog.h"
#include "pico/platform.h"

#include "zeniba_net_cover.h"

#define ALARM 0u
#define ALARM_BIT (1u << ALARM)
#define RESET_US 20000u // from the end of the radio's power to the reset

#ifndef ZNRC_GUARD_SPIN // the host test's seam
#define ZNRC_GUARD_SPIN() for (;;) { }
#endif

static struct {
    bool armed;
    volatile uint32_t *pins_low; // the register that drives the power pin low
    uint32_t pin;                // its bit there
    uint32_t record[3];          // for scratch 0, 1 and 4, see znc_prepare()
} G;

// The interrupt. What it needs was written down by znrc_guard_arm(), because the pin
// is a value of the board's code in flash.
static void __not_in_flash_func(guard_expired)(void) {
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
    // Nothing of the driver runs on this core any more, so the pin stays low.
    ZNRC_GUARD_SPIN();
}

void znrc_guard_arm(void) {
    unsigned int pin = CYW43_PIN_WL_REG_ON;
    G.pins_low = pin < 32u ? &sio_hw->gpio_clr : &sio_hw->gpio_hi_clr;
    G.pin = 1u << (pin & 31u);
    znc_prepare(ZNC_CALLER_UNATTENDED, ZNC_STEP_RADIO, G.record);
    G.armed = true;
    znrc_guard_renew();
    timer1_hw->intr = ALARM_BIT;
    irq_clear(TIMER1_IRQ_0);
    irq_set_exclusive_handler(TIMER1_IRQ_0, guard_expired);
    irq_set_priority(TIMER1_IRQ_0, PICO_HIGHEST_IRQ_PRIORITY);
    hw_set_bits(&timer1_hw->inte, ALARM_BIT);
    irq_set_enabled(TIMER1_IRQ_0, true);
}

void znrc_guard_renew(void) {
    if (G.armed) {
        timer1_hw->alarm[ALARM] = timer1_hw->timerawl + ZNRC_GUARD_MS * 1000u;
    }
}

void znrc_guard_end(void) {
    if (!G.armed) {
        return;
    }
    G.armed = false;
    irq_set_enabled(TIMER1_IRQ_0, false);
    hw_clear_bits(&timer1_hw->inte, ALARM_BIT);
    timer1_hw->armed = ALARM_BIT; // a one disarms
}

#else // an image without an access point has nothing to guard

void znrc_guard_arm(void) {
}

void znrc_guard_renew(void) {
}

void znrc_guard_end(void) {
}

#endif

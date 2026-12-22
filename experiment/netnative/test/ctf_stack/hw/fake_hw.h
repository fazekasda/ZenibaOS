// SPDX-License-Identifier: Apache-2.0
//
// The registers that zeniba_stack_guard.c touches, as memory of the emulated
// Cortex-M33. The bit values are the pinned pico-sdk's (src/rp2350/
// hardware_regs/include/hardware/regs/watchdog.h, psm.h, powman.h). A write of
// the watchdog's TRIGGER bit ends the run: fake_reset() stands for the reset.

#ifndef FAKE_HW_H
#define FAKE_HW_H

#include <stdint.h>

#define WATCHDOG_CTRL_TRIGGER_BITS 0x80000000u
#define WATCHDOG_CTRL_ENABLE_BITS 0x40000000u
#define WATCHDOG_REASON_FORCE_BITS 0x00000002u
#define WATCHDOG_REASON_TIMER_BITS 0x00000001u
#define PSM_WDSEL_BITS 0x01ffffffu
#define PSM_WDSEL_XOSC_BITS 0x00000008u
#define PSM_WDSEL_ROSC_BITS 0x00000004u
#define POWMAN_PASSWORD_BITS 0x5afe0000u
#define POWMAN_CHIP_RESET_DOUBLE_TAP_BITS 0x00000001u

typedef struct {
    uint32_t ctrl, load, reason, scratch[8];
} fake_watchdog_t;

typedef struct {
    uint32_t wdsel;
} fake_psm_t;

typedef struct {
    uint32_t chip_reset;
} fake_powman_t;

extern volatile fake_watchdog_t fake_watchdog;
extern volatile fake_psm_t fake_psm;
extern volatile fake_powman_t fake_powman;

void __attribute__((noreturn)) fake_reset(void);

#define watchdog_hw (&fake_watchdog)
#define psm_hw (&fake_psm)
#define powman_hw (&fake_powman)

static inline void hw_set_bits(volatile uint32_t *addr, uint32_t mask) {
    *addr |= mask;
    if (addr == &fake_watchdog.ctrl && (mask & WATCHDOG_CTRL_TRIGGER_BITS) != 0) {
        fake_reset();
    }
}

static inline void hw_clear_bits(volatile uint32_t *addr, uint32_t mask) {
    // A power manager write carries its password in the top half.
    *addr &= ~(addr == &fake_powman.chip_reset ? mask & 0xffffu : mask);
}

#endif // FAKE_HW_H

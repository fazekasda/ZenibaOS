// SPDX-License-Identifier: Apache-2.0
//
// Host registers for firmware/runtime/zeniba_net_cover.c: the RP2350
// watchdog, PSM and power manager words it touches, as plain memory. The bit
// values are the pinned pico-sdk's (src/rp2350/hardware_regs/include/
// hardware/regs/watchdog.h, psm.h, powman.h and platform_defs.h). The load
// register is write-only on the chip; here it keeps the last value written
// and stands for the count from that write on. ctrl's TIME field is whatever
// the test or znc_fake_chip_reset() puts there.

#ifndef ZNC_FAKE_HW_H
#define ZNC_FAKE_HW_H

#include <stdint.h>

// zeniba_net_cover.c leaves out its boot constructor on the host.
#define ZNC_FAKE_HW 1

#define WATCHDOG_CTRL_TRIGGER_BITS 0x80000000u
#define WATCHDOG_CTRL_ENABLE_BITS 0x40000000u
#define WATCHDOG_CTRL_PAUSE_DBG1_BITS 0x04000000u
#define WATCHDOG_CTRL_PAUSE_DBG0_BITS 0x02000000u
#define WATCHDOG_CTRL_PAUSE_JTAG_BITS 0x01000000u
#define WATCHDOG_CTRL_TIME_BITS 0x00ffffffu
#define WATCHDOG_REASON_FORCE_BITS 0x00000002u
#define WATCHDOG_REASON_TIMER_BITS 0x00000001u
#define PSM_WDSEL_BITS 0x01ffffffu
#define PSM_WDSEL_XOSC_BITS 0x00000008u
#define PSM_WDSEL_ROSC_BITS 0x00000004u
#define POWMAN_PASSWORD_BITS 0x5afe0000u
#define POWMAN_CHIP_RESET_HAD_RUN_LOW_BITS 0x00040000u
#define POWMAN_CHIP_RESET_HAD_BOR_BITS 0x00020000u
#define POWMAN_CHIP_RESET_HAD_POR_BITS 0x00010000u
#define POWMAN_CHIP_RESET_DOUBLE_TAP_BITS 0x00000001u

typedef struct {
    uint32_t ctrl, load, reason, scratch[8];
} znc_fake_watchdog_t;

typedef struct {
    uint32_t wdsel;
} znc_fake_psm_t;

typedef struct {
    uint32_t chip_reset;
} znc_fake_powman_t;

extern znc_fake_watchdog_t znc_fake_watchdog;
extern znc_fake_psm_t znc_fake_psm;
extern znc_fake_powman_t znc_fake_powman;
extern uint32_t znc_fake_now_us;

// zeniba_net_cover.c, host builds only: what a chip reset does to its RAM.
void znc_fake_reboot(void);

// A chip reset as measured on the badge, registers then RAM (znc_fake_reboot).
// Scratch registers survive all but the power-on.
//   POWER_ON  CTRL 0x07000000, REASON 0, everything else 0, HAD_POR
//   RUN_PIN   CTRL 0x07000000, REASON 0, HAD_RUN_LOW (a RESET press)
//   FORCE     CTRL 0, REASON FORCE (machine.reset(), a TRIGGER write)
//   TIMER     CTRL ENABLE with TIME 0 and no pause bits, REASON TIMER: the
//             spent watchdog of a delayed watchdog_reboot(), a guest's
//             expired machine.WDT or the cover's own reset
// FORCE and TIMER go through the PSM only and leave chip_reset alone.
#define ZNC_FAKE_POWER_ON 0
#define ZNC_FAKE_RUN_PIN 1
#define ZNC_FAKE_FORCE 2
#define ZNC_FAKE_TIMER 3
void znc_fake_chip_reset(int kind);

// Whether the watchdog resets the chip within us microseconds of the last
// load write. LOAD 0 with ENABLE does not fire, as on the badge.
int znc_fake_fires_within(uint32_t us);

#define watchdog_hw (&znc_fake_watchdog)
#define psm_hw (&znc_fake_psm)
#define powman_hw (&znc_fake_powman)

// The atomic set and clear aliases of the chip. A power manager write
// carries the password in its top half, which the chip consumes.
static inline void hw_set_bits(volatile uint32_t *addr, uint32_t mask) {
    if (addr == &znc_fake_powman.chip_reset) {
        mask &= 0xffffu;
    }
    *addr |= mask;
}

static inline void hw_clear_bits(volatile uint32_t *addr, uint32_t mask) {
    if (addr == &znc_fake_powman.chip_reset) {
        mask &= 0xffffu;
    }
    *addr &= ~mask;
}

static inline void hw_write_masked(volatile uint32_t *addr, uint32_t values, uint32_t mask) {
    *addr = (*addr & ~mask) | (values & mask);
}

static inline uint32_t time_us_32(void) {
    return znc_fake_now_us;
}

#endif // ZNC_FAKE_HW_H

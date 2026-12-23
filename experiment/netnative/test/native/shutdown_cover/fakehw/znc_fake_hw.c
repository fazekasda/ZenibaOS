// SPDX-License-Identifier: Apache-2.0
//
// The host registers of znc_fake_hw.h.

#include <string.h>

#include "znc_fake_hw.h"

znc_fake_watchdog_t znc_fake_watchdog;
znc_fake_psm_t znc_fake_psm;
znc_fake_powman_t znc_fake_powman;
uint32_t znc_fake_now_us;

void znc_fake_chip_reset(int kind) {
    znc_fake_watchdog_t *w = &znc_fake_watchdog;
    w->load = 0;
    switch (kind) {
        case ZNC_FAKE_POWER_ON:
            memset(w, 0, sizeof *w);
            w->ctrl = WATCHDOG_CTRL_PAUSE_DBG1_BITS | WATCHDOG_CTRL_PAUSE_DBG0_BITS | WATCHDOG_CTRL_PAUSE_JTAG_BITS;
            znc_fake_psm.wdsel = 0;
            znc_fake_powman.chip_reset = POWMAN_CHIP_RESET_HAD_POR_BITS;
            break;
        case ZNC_FAKE_RUN_PIN:
            w->ctrl = WATCHDOG_CTRL_PAUSE_DBG1_BITS | WATCHDOG_CTRL_PAUSE_DBG0_BITS | WATCHDOG_CTRL_PAUSE_JTAG_BITS;
            w->reason = 0;
            znc_fake_psm.wdsel = 0;
            znc_fake_powman.chip_reset = POWMAN_CHIP_RESET_HAD_RUN_LOW_BITS;
            break;
        case ZNC_FAKE_FORCE:
            w->ctrl = 0;
            w->reason = WATCHDOG_REASON_FORCE_BITS;
            break;
        default:
            w->ctrl = WATCHDOG_CTRL_ENABLE_BITS;
            w->reason = WATCHDOG_REASON_TIMER_BITS;
            break;
    }
    znc_fake_reboot();
}

int znc_fake_fires_within(uint32_t us) {
    return (znc_fake_watchdog.ctrl & WATCHDOG_CTRL_ENABLE_BITS) != 0 && znc_fake_watchdog.load != 0 &&
           znc_fake_watchdog.load <= us;
}

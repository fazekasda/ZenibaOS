// SPDX-License-Identifier: Apache-2.0
#include <assert.h>
#include <stdbool.h>
#include <setjmp.h>
#include <string.h>

#include "znc_fake_hw.h"

znc_fake_watchdog_t znc_fake_watchdog;
znc_fake_powman_t znc_fake_powman;
static jmp_buf reset;
static uint32_t core_id;
static bool interrupts_disabled;

static void save_and_disable_interrupts(void) {
    interrupts_disabled = true;
}

static void watchdog_disable(void) {
    assert(interrupts_disabled);
    watchdog_hw->ctrl &= ~WATCHDOG_CTRL_ENABLE_BITS;
}

static uint32_t get_core_num(void) {
    return core_id;
}

static void __dsb(void) {
}

static void watchdog_reboot(uint32_t pc, uint32_t sp, uint32_t delay_ms) {
    assert(pc == 0 && sp == 0 && delay_ms == 0);
    assert((watchdog_hw->ctrl & WATCHDOG_CTRL_ENABLE_BITS) == 0);
    watchdog_hw->scratch[4] = 0;
    watchdog_hw->reason = WATCHDOG_REASON_FORCE_BITS;
    longjmp(reset, 1);
}

static void tight_loop_contents(void) {
    assert(0);
}

#define ZENIBA_PANIC_FAKE_HW
#include "zeniba_panic.c"

static void inject(void) {
    interrupts_disabled = false;
    watchdog_hw->ctrl = WATCHDOG_CTRL_ENABLE_BITS;
    if (setjmp(reset) == 0) {
        zeniba_panic_reboot(0x81234567u, 4321);
    }
    memset(&boot, 0, sizeof(boot)); // ordinary RAM starts over
}

int main(void) {
    zeniba_panic_record_t report;
    watchdog_hw->scratch[0] = 0x5a3c0001u; // existing shutdown cover
    watchdog_hw->scratch[1] = 0x1234u;
    watchdog_hw->scratch[5] = 0x9876u; // guest backup
    zeniba_panic_boot();
    assert(!zeniba_panic_report(&report));
    assert(watchdog_hw->scratch[5] == 0x9876u);

    for (core_id = 0; core_id < 2; ++core_id) {
        inject();
        powman_hw->chip_reset = POWMAN_CHIP_RESET_DOUBLE_TAP_BITS;
        zeniba_panic_boot();
        assert(zeniba_panic_report(&report));
        assert(report.core == core_id && report.file_id == 0x81234567u && report.line == 4321);
        assert(watchdog_hw->scratch[0] == 0x5a3c0001u && watchdog_hw->scratch[1] == 0x1234u);
        assert(watchdog_hw->scratch[5] == 0 && watchdog_hw->scratch[6] == 0
            && watchdog_hw->scratch[7] == 0);
        assert((powman_hw->chip_reset & POWMAN_CHIP_RESET_DOUBLE_TAP_BITS) == 0);
        zeniba_panic_boot(); // repeat in the same boot
        assert(zeniba_panic_report(&report));
        memset(&boot, 0, sizeof(boot));
        zeniba_panic_boot(); // subsequent ordinary watchdog reset
        assert(!zeniba_panic_report(&report));
    }

    core_id = 0;
    inject();
    watchdog_hw->reason = WATCHDOG_REASON_TIMER_BITS;
    zeniba_panic_boot();
    assert(!zeniba_panic_report(&report));
    assert(watchdog_hw->scratch[5] == 0);

    inject();
    watchdog_hw->scratch[6] ^= 1u;
    zeniba_panic_boot();
    assert(!zeniba_panic_report(&report));
    return 0;
}

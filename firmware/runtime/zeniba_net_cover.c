// SPDX-License-Identifier: Apache-2.0
//
// The watchdog cover of the native network shutdown. See zeniba_net_cover.h.
//
// The cover programs the watchdog registers itself instead of calling
// watchdog_enable(): that function would overwrite the SDK's static reload
// value, and a guest's machine.WDT feeds with that value through
// watchdog_update(). Otherwise it does what _watchdog_enable() does in the
// pinned SDK (hardware_watchdog/watchdog.c): disable, select every PSM stage
// except the oscillators for the reset, clear the debug pauses, load, enable.

#include <stddef.h>
#include <string.h>

#include "hardware/structs/powman.h"
#include "hardware/structs/psm.h"
#include "hardware/structs/watchdog.h"
#include "hardware/timer.h"

#include "zeniba_net_cover.h"

// watchdog.c: watchdog_enable() stores this in scratch 4, watchdog_reboot()
// stores 0 or the boot ROM's vector magic there.
#define ZNC_SDK_NON_REBOOT_MAGIC 0x6ab73121u
// The record in scratch 0: magic, flags, caller, step. Scratch 1 holds its
// check word. Scratch 2 to 7 belong to the boot ROM and the SDK. A guest may
// use scratch 0 and 1 through machine.mem_backup: the cover saves both words
// and puts them back.
#define ZNC_RECORD_MAGIC 0x5a3c0000u
#define ZNC_RECORD_MAGIC_MASK 0xffff0000u
#define ZNC_RECORD_CHECK 0x9e3779b9u
#define ZNC_FLAG_EARLIER 0x1000u

#define ZNC_PAUSE_BITS (WATCHDOG_CTRL_PAUSE_DBG0_BITS | WATCHDOG_CTRL_PAUSE_DBG1_BITS | \
    WATCHDOG_CTRL_PAUSE_JTAG_BITS)

static struct {
    uint32_t depth;
    uint32_t record;
    // What the cover replaced, put back by the outer disarm.
    uint32_t ctrl;
    uint32_t remaining_us;
    uint32_t scratch0, scratch1, scratch4;
    uint32_t armed_at_us;
} cover;

static struct {
    bool read;
    bool hang;
    uint8_t caller, step;
    bool earlier;
} boot;

static void write_record(uint32_t record) {
    watchdog_hw->scratch[0] = record;
    watchdog_hw->scratch[1] = ~record ^ ZNC_RECORD_CHECK;
}

static bool is_record(uint32_t record, uint32_t check) {
    return (record & ZNC_RECORD_MAGIC_MASK) == ZNC_RECORD_MAGIC
        && check == (~record ^ ZNC_RECORD_CHECK);
}

void znc_arm(uint8_t caller) {
    if (cover.depth++ != 0) {
        return;
    }
    uint32_t ctrl = watchdog_hw->ctrl;
    uint32_t load = ZNC_COVER_MS * 1000u;
    uint32_t flags = 0;
    // A watchdog timer reset leaves ENABLE set with TIME 0, measured on the
    // badge after a machine.WDT expiry, a delayed watchdog_reboot() and the
    // cover's own reboot. That watchdog is spent: LOAD 0 with ENABLE does
    // not fire, so nothing runs and there is nothing to keep or put back.
    // Only a counter that still has time left is another watchdog. The
    // constructor does not clear the spent bit at boot: V1 boots with it
    // too, and machine.lightsleep() reads it, so the boot state stays V1's.
    if ((ctrl & WATCHDOG_CTRL_TIME_BITS) == 0) {
        ctrl &= ~WATCHDOG_CTRL_ENABLE_BITS;
    }
    cover.ctrl = ctrl;
    cover.remaining_us = ctrl & WATCHDOG_CTRL_TIME_BITS;
    cover.scratch0 = watchdog_hw->scratch[0];
    cover.scratch1 = watchdog_hw->scratch[1];
    cover.scratch4 = watchdog_hw->scratch[4];
    cover.armed_at_us = time_us_32();
    if ((ctrl & WATCHDOG_CTRL_ENABLE_BITS) != 0 && cover.remaining_us < load) {
        // Another watchdog fires first: keep its deadline.
        load = cover.remaining_us;
        flags = ZNC_FLAG_EARLIER;
    }
    hw_clear_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_ENABLE_BITS);
    cover.record = ZNC_RECORD_MAGIC | flags | ((uint32_t)caller << 8) | ZNC_STEP_ARMED;
    write_record(cover.record);
    // As watchdog_enable() does. It also replaces a vector magic a ROM reboot
    // may have left, so the cover's reset boots the image from flash.
    watchdog_hw->scratch[4] = ZNC_SDK_NON_REBOOT_MAGIC;
    hw_set_bits(&psm_hw->wdsel, PSM_WDSEL_BITS & ~(PSM_WDSEL_ROSC_BITS | PSM_WDSEL_XOSC_BITS));
    hw_clear_bits(&watchdog_hw->ctrl, ZNC_PAUSE_BITS);
    watchdog_hw->load = load;
    hw_set_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_ENABLE_BITS);
}

void znc_step(uint8_t step) {
    if (cover.depth == 0) {
        return;
    }
    cover.record = (cover.record & ~0xffu) | step;
    write_record(cover.record);
}

void znc_disarm(void) {
    if (cover.depth == 0 || --cover.depth != 0) {
        return;
    }
    hw_clear_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_ENABLE_BITS);
    watchdog_hw->scratch[0] = cover.scratch0;
    watchdog_hw->scratch[1] = cover.scratch1;
    watchdog_hw->scratch[4] = cover.scratch4;
    hw_write_masked(&watchdog_hw->ctrl, cover.ctrl, ZNC_PAUSE_BITS);
    if ((cover.ctrl & WATCHDOG_CTRL_ENABLE_BITS) != 0) {
        // The other watchdog continues with the time it had left. It had
        // time left at the arm (a spent one is not restored), so the 1 us
        // fallback is reached only when its own deadline has passed while
        // the cover held it, which the loaded deadline should have turned
        // into a reset already: it then fires at once, as it would have.
        uint32_t spent = time_us_32() - cover.armed_at_us;
        uint32_t left = cover.remaining_us > spent ? cover.remaining_us - spent : 1u;
        watchdog_hw->load = left;
        hw_set_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_ENABLE_BITS);
    }
    cover.record = 0;
}

bool znc_armed(void) {
    return cover.depth != 0;
}

void znc_boot(void) {
    if (boot.read) {
        return;
    }
    boot.read = true;
    uint32_t record = watchdog_hw->scratch[0];
    uint32_t check = watchdog_hw->scratch[1];
    uint8_t caller = (uint8_t)((record >> 8) & 0xfu);
    uint8_t step = (uint8_t)(record & 0xffu);
    if (!is_record(record, check)) {
        // Not ours: a guest's words, or nothing. Leave them.
        return;
    }
    // powman's chip_reset is not read. The cover's reset goes through the PSM
    // only (psm_hw->wdsel) and leaves powman alone, so chip_reset can still
    // show the power-on or RUN pin reset that started the boot chain. A
    // hardware reset clears REASON instead (regs/watchdog.h).
    bool hang = (watchdog_hw->reason & WATCHDOG_REASON_TIMER_BITS) != 0
        && watchdog_hw->scratch[4] == ZNC_SDK_NON_REBOOT_MAGIC
        && (record & 0xe000u) == 0
        && caller >= ZNC_CALLER_SOFT_RESET && caller <= ZNC_CALLER_VM_END
        && step >= ZNC_STEP_ARMED && step < ZNC_STEPS;
    watchdog_hw->scratch[0] = 0;
    watchdog_hw->scratch[1] = 0;
    if (hang) {
        boot.hang = true;
        boot.caller = caller;
        boot.step = step;
        boot.earlier = (record & ZNC_FLAG_EARLIER) != 0;
        // The board's powman_startup() takes a watchdog reset with the
        // double-tap flag set (RESET pressed less than a second before) as
        // a request for USB disk mode.
        hw_clear_bits(&powman_hw->chip_reset, POWMAN_PASSWORD_BITS | POWMAN_CHIP_RESET_DOUBLE_TAP_BITS);
    }
}

#ifndef ZNC_FAKE_HW
// Before powman_startup(), a constructor of the default priority: GCC sorts
// numbered .init_array sections first, and the pico-sdk linker script keeps
// that order (SORT(.init_array.*) before .init_array).
static void __attribute__((constructor(101))) znc_boot_constructor(void) {
    znc_boot();
}
#endif

bool znc_report(uint8_t *caller, uint8_t *step, bool *earlier) {
    if (!boot.hang) {
        return false;
    }
    *caller = boot.caller;
    *step = boot.step;
    *earlier = boot.earlier;
    return true;
}

const char *znc_caller_name(uint8_t caller) {
    static const char *const names[] = {"?", "soft reset", "shutdown", "vm end"};
    return caller <= ZNC_CALLER_VM_END ? names[caller] : names[0];
}

const char *znc_step_name(uint8_t step) {
    static const char *const names[ZNC_STEPS] = {
        "?", "armed", "operations", "net life", "settings", "legacy", "transfers", "time",
        "scan", "leave", "observe", "sockets", "handover", "wipe", "settings reset", "volume",
        "znet", "test stall",
    };
    return step < ZNC_STEPS ? names[step] : names[0];
}

#ifdef ZNC_FAKE_HW
// Host tests only: a chip reset starts this module's RAM over.
void znc_fake_reboot(void) {
    memset(&cover, 0, sizeof(cover));
    memset(&boot, 0, sizeof(boot));
}
#endif

#ifdef ZNC_TEST_STUCK_SHUTDOWN
void znc_test_stuck_shutdown(void) {
    znc_step(ZNC_STEP_TEST_STALL);
    for (;;) {
        __asm volatile ("" ::: "memory");
    }
}
#endif

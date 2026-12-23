// SPDX-License-Identifier: Apache-2.0
#include "zeniba_panic.h"

#ifdef ZENIBA_PANIC_FAKE_HW
#include "znc_fake_hw.h"
#else
#include "hardware/structs/powman.h"
#include "hardware/structs/watchdog.h"
#include "hardware/sync.h"
#include "hardware/watchdog.h"
#include "pico/platform.h"
#endif

// The RP2 port documents that scratch 5..7 survive watchdog_reboot(pc=0).
// The ROM uses them only for a watchdog boot vector (scratch 4 holds its
// magic). The panic uses the normal flash boot path and leaves the shutdown
// cover's scratch 0 and 1 available. The tag is the final commit word.
#define PANIC_TAG 0x7d280000u
#define PANIC_TAG_MASK 0xfffe0000u
#define PANIC_TAG_SLOT 5
#define PANIC_FILE_SLOT 6
#define PANIC_CHECK_SLOT 7

static struct {
    bool read;
    bool valid;
    zeniba_panic_record_t record;
} boot;

_Noreturn void zeniba_panic_reboot(uint32_t file_id, uint16_t line) {
    save_and_disable_interrupts();
    watchdog_disable();
    uint32_t tag = PANIC_TAG | (get_core_num() << 16) | line;
    watchdog_hw->scratch[PANIC_TAG_SLOT] = 0;
    watchdog_hw->scratch[PANIC_FILE_SLOT] = file_id;
    watchdog_hw->scratch[PANIC_CHECK_SLOT] = ~(tag ^ file_id);
    watchdog_hw->scratch[PANIC_TAG_SLOT] = tag;
    __dsb();
    watchdog_reboot(0, 0, 0);
    for (;;) {
        tight_loop_contents();
    }
}

void zeniba_panic_boot(void) {
    if (boot.read) {
        return;
    }
    boot.read = true;
    uint32_t tag = watchdog_hw->scratch[PANIC_TAG_SLOT];
    uint32_t file_id = watchdog_hw->scratch[PANIC_FILE_SLOT];
    if ((tag & PANIC_TAG_MASK) != PANIC_TAG
        || watchdog_hw->scratch[PANIC_CHECK_SLOT] != ~(tag ^ file_id)) {
        return;
    }
    watchdog_hw->scratch[PANIC_TAG_SLOT] = 0;
    watchdog_hw->scratch[PANIC_FILE_SLOT] = 0;
    watchdog_hw->scratch[PANIC_CHECK_SLOT] = 0;
    // watchdog_reboot(0, 0, 0) uses FORCE and the normal flash boot vector.
    // The timer-based shutdown cover and machine.WDT use TIMER instead.
    if ((watchdog_hw->reason & WATCHDOG_REASON_FORCE_BITS) == 0
        || watchdog_hw->scratch[4] != 0) {
        return;
    }
    boot.record = (zeniba_panic_record_t) {
        .file_id = file_id,
        .line = (uint16_t)tag,
        .core = (tag >> 16) & 1u,
    };
    boot.valid = true;

    // As with the shutdown-cover reset, a panic must not masquerade as
    // the wearer's second RESET tap and send the board into USB disk mode.
    hw_clear_bits(&powman_hw->chip_reset,
        POWMAN_PASSWORD_BITS | POWMAN_CHIP_RESET_DOUBLE_TAP_BITS);
}

#ifndef ZENIBA_PANIC_FAKE_HW
static void __attribute__((constructor(102))) panic_boot_constructor(void) {
    zeniba_panic_boot();
}
#endif

bool zeniba_panic_report(zeniba_panic_record_t *record) {
    if (!boot.valid) {
        return false;
    }
    *record = boot.record;
    return true;
}

// SPDX-License-Identifier: Apache-2.0
//
// The guard below core 0's stack. See zeniba_stack_guard.h.
//
// The handler and its C half run from SRAM on a stack of their own. The reset
// is the SDK's watchdog_reboot(0, 0, 0) written out, because that function is
// in flash.

#include <stddef.h>

#include "hardware/structs/powman.h"
#include "hardware/structs/psm.h"
#include "hardware/structs/watchdog.h"

#include "zeniba_stack_guard.h"

#ifndef ZSG_CPUID
// SIO_BASE + SIO_CPUID_OFFSET: 0 on core 0.
#define ZSG_CPUID 0xd0000000
#endif
// SCB CFSR, and how far its STKOF bit (20) is from bit 31.
#define ZSG_CFSR 0xe000ed28
#define ZSG_STKOF_SHIFT 11

#define ZSG_RAM __attribute__((noinline, section(".time_critical.zsg")))
#define ZSG_STR2(x) #x
#define ZSG_STR(x) ZSG_STR2(x)

// The record: magic and check in scratch 2, the address in scratch 3. A
// return address on the stack is odd (Thumb), a saved program counter even.
#define ZSG_MAGIC 0x5a3d0000u
#define ZSG_CHECK 0x79b9u

extern uint32_t __StackTop[], __StackBottom[];
extern uint8_t __flash_binary_start[], __etext[];

// The stack of the C half, and of what zsg_before_reset() does.
#define ZSG_STACK_BYTES 256
static uint32_t __attribute__((used, aligned(8))) zsg_stack[ZSG_STACK_BYTES / 4];

static struct {
    bool read;
    bool overflow;
    uint32_t address;
} boot;

static inline __attribute__((always_inline)) uint32_t record_of(uint32_t address) {
    return ZSG_MAGIC | (((address >> 16) ^ address ^ ZSG_CHECK) & 0xffffu);
}

static inline __attribute__((always_inline)) bool is_code(uint32_t address) {
    return address >= (uint32_t)(uintptr_t)__flash_binary_start
        && address < (uint32_t)(uintptr_t)__etext;
}

// sp is the stack pointer after the exception entry. If the frame of eight
// words did not fit, the core wrote nothing and set sp to the limit.
static uint32_t ZSG_RAM fault_address(const uint32_t *sp, const uint32_t *limit) {
    if (sp > limit && sp + 8 <= __StackTop) {
        return sp[6] & ~1u;
    }
    for (const uint32_t *p = sp; p < __StackTop; ++p) {
        if ((*p & 1u) != 0 && is_code(*p)) {
            return *p;
        }
    }
    return 0;
}

void __attribute__((weak, naked, section(".time_critical.zsg"))) zsg_other_fault(void) {
    __asm volatile (
        "1: bkpt #0\n"
        "b 1b\n");
}

void __attribute__((weak, noinline, section(".time_critical.zsg"))) zsg_before_reset(void) {
}

static void __attribute__((noreturn, used)) ZSG_RAM zsg_fault(const uint32_t *sp, const uint32_t *limit) {
    uint32_t address = fault_address(sp, limit);
    watchdog_hw->scratch[2] = record_of(address);
    watchdog_hw->scratch[3] = address;
    // An image with something on the air ends it here, and resets itself.
    zsg_before_reset();
    hw_clear_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_ENABLE_BITS);
    // No address to boot from: the boot ROM starts the image in flash.
    watchdog_hw->scratch[4] = 0;
    hw_set_bits(&psm_hw->wdsel, PSM_WDSEL_BITS & ~(PSM_WDSEL_ROSC_BITS | PSM_WDSEL_XOSC_BITS));
    hw_set_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_TRIGGER_BITS);
    for (;;) {
        __asm volatile ("" ::: "memory");
    }
}

// The SDK's vector table names it. No push before the limit is off: the stack
// pointer may be at the limit.
void __attribute__((naked, used, section(".time_critical.zsg"))) isr_hardfault(void) {
    __asm volatile (
        "ldr r2, =" ZSG_STR(ZSG_CFSR) "\n"
        "ldr r2, [r2]\n"
        "lsls r2, r2, #" ZSG_STR(ZSG_STKOF_SHIFT) "\n"
        "bpl 1f\n"
        "ldr r2, =" ZSG_STR(ZSG_CPUID) "\n"
        "ldr r2, [r2]\n"
        "cbnz r2, 1f\n"
        "mrs r0, msp\n"
        "mrs r1, msplim\n"
        "msr msplim, r2\n"
        "ldr r2, =zsg_stack + " ZSG_STR(ZSG_STACK_BYTES) "\n"
        "msr msp, r2\n"
        "isb\n"
        "b.w %c0\n"
        "1: b.w zsg_other_fault\n"
        ".ltorg\n"
        :: "i" (zsg_fault));
}

void zsg_boot(void) {
    if (boot.read) {
        return;
    }
    boot.read = true;
    uint32_t record = watchdog_hw->scratch[2];
    uint32_t address = watchdog_hw->scratch[3];
    if ((record & 0xffff0000u) == ZSG_MAGIC && record == record_of(address)) {
        watchdog_hw->scratch[2] = 0;
        watchdog_hw->scratch[3] = 0;
        // A power-on, brown-out, RUN pin or debugger reset clears REASON. The
        // guard's own reset is a forced one; the radio guard's way out ends
        // with the timer.
        if ((watchdog_hw->reason & (WATCHDOG_REASON_FORCE_BITS | WATCHDOG_REASON_TIMER_BITS)) != 0) {
            boot.overflow = true;
            boot.address = address;
            // As znc_boot(): with the double-tap flag still set (RESET pressed
            // less than a second before) powman_startup() takes a watchdog
            // reset for a request for USB disk mode.
            hw_clear_bits(&powman_hw->chip_reset, POWMAN_PASSWORD_BITS | POWMAN_CHIP_RESET_DOUBLE_TAP_BITS);
        }
    }
    __asm volatile ("msr msplim, %0" :: "r" (__StackBottom));
}

// Before powman_startup(), as zeniba_net_cover.c explains.
static void __attribute__((constructor(102))) zsg_boot_constructor(void) {
    zsg_boot();
}

bool zsg_report(uint32_t *address, bool *exact) {
    if (!boot.overflow) {
        return false;
    }
    *address = boot.address & ~1u;
    *exact = boot.address != 0 && (boot.address & 1u) == 0;
    return true;
}

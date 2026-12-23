// SPDX-License-Identifier: Apache-2.0
//
// stack/zeniba_stack_guard.c on an emulated Cortex-M33 with real stack limits.
// run.sh builds one image per CASE and runs it in QEMU. Each case overflows
// core 0's stack in its own way; the watchdog's trigger ends it in
// fake_reset(). after_reset() checks the record, the reset and the memory below the
// stack, then plays the next boot. The exit goes through semihosting. The
// breakpoint of CORE1 and OTHER locks the core up, as on the badge without a
// debugger, and QEMU stops there.

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "fake_hw.h"
#include "zeniba_stack_guard.h"

#define PUSH 1      // small pushes until one does not fit
#define FRAME 2     // one large frame, with room left for the registers
#define MASKED 3    // small pushes with interrupts masked
#define ENTRY 4     // an interrupt whose registers do not fit
#define HANDLER 5   // small pushes inside an interrupt handler
#define FLOATS 6    // small pushes with live floating-point registers
#define CORE1 7     // the same on the other core: the SDK's breakpoint
#define OTHER 8     // another fault: the SDK's breakpoint
#define HEADROOM 9  // a deep but legal stack: no fault
#define ENDS 10     // an image with something on the air ends it before the reset
#define ROUTE 11    // another fault goes on into the image's handler

volatile fake_watchdog_t fake_watchdog;
volatile fake_psm_t fake_psm;
volatile fake_powman_t fake_powman;
volatile uint32_t fake_cpuid;

extern uint32_t __bss_start[], __bss_end[], __StackTop[], __StackBottom[], canary[];
extern void isr_hardfault(void);
// guard.c: what a chip reset does to the module's RAM.
extern void guard_forget(void);

#define CANARY 0xc0dec0deu
#define SCB_ICSR (*(volatile uint32_t *)0xe000ed04)
#define SCB_CPACR (*(volatile uint32_t *)0xe000ed88)

static int semihost(int op, const void *arg) {
    register int r0 __asm("r0") = op;
    register const void *r1 __asm("r1") = arg;
    __asm volatile ("bkpt 0xab" : "+r" (r0) : "r" (r1) : "memory");
    return r0;
}

static void __attribute__((noreturn)) finish(const char *text, bool ok) {
    semihost(4, text);
    uint32_t arg[2] = {0x20026, ok ? 0 : 1};
    semihost(0x20, arg);
    for (;;) {
    }
}

static void check(bool ok, const char *text) {
    if (!ok) {
        semihost(4, "FAIL ");
        finish(text, false);
    }
}

static bool canary_whole(void) {
    for (int i = 0; i < 256; i++) {
        if (canary[i] != CANARY) {
            return false;
        }
    }
    return true;
}

void __attribute__((noinline, used)) recurse(uint32_t depth);
void __attribute__((noinline, used)) recurse_end(void);

// Pushes eight bytes at a time.
__asm(
    ".thumb\n.syntax unified\n.type recurse, %function\n"
    "recurse:\n push {r4, lr}\n bl recurse\n pop {r4, pc}\n"
    ".type recurse_end, %function\n"
    "recurse_end:\n bx lr\n");

#if CASE == ENDS
static volatile uint32_t ended;

// What the CTF image's radio guard defines: the record is there, the reset not yet.
void zsg_before_reset(void) {
    ended = fake_watchdog.scratch[3] != 0 && fake_watchdog.ctrl != WATCHDOG_CTRL_TRIGGER_BITS;
}
#endif

#if CASE == ROUTE
void __attribute__((noreturn, used)) routed(void) {
    check(fake_watchdog.scratch[2] == 0, "no record of another fault\n");
    finish("ok\n", true);
}

void __attribute__((naked)) zsg_other_fault(void) {
    __asm volatile ("b routed\n");
}
#endif

static void __attribute__((noinline)) large_frame(void) {
    __asm volatile ("sub sp, sp, #8192\n str r0, [sp]\n add sp, sp, #8192\n" ::: "memory");
}

static void leave_words(uint32_t words) {
    // The stack pointer at the limit plus `words`, then an interrupt.
    __asm volatile (
        "mrs r0, msplim\n"
        "add r0, r0, %0, lsl #2\n"
        "mov sp, r0\n"
        "ldr r1, =0xe000ed04\n"
        "ldr r2, =0x10000000\n" // PENDSVSET
        "str r2, [r1]\n"
        "dsb\nisb\n"
        "1: b 1b\n" :: "r" (words) : "r0", "r1", "r2", "memory");
}

static void pendsv(void) {
    if (CASE == HANDLER) {
        recurse(0);
    }
    finish("FAIL the interrupt handler ran\n", false);
}

// The checks need more stack than the handler has.
void __attribute__((naked, noreturn)) fake_reset(void) {
    __asm volatile ("ldr r0, =__StackTop\nmsr msp, r0\nb after_reset\n.ltorg\n");
}

void __attribute__((noreturn, used)) after_reset(void) {
    uint32_t limit;
    __asm volatile ("mrs %0, msplim" : "=r" (limit));
    check(CASE <= FLOATS || CASE == ENDS, "a reset for a fault of another kind\n");
#if CASE == ENDS
    check(ended == 1, "what is on the air ends before the reset\n");
#endif
    check(limit == 0, "the handler runs without the limit\n");
    check(canary_whole(), "memory below the stack changed\n");
    check(fake_watchdog.ctrl == WATCHDOG_CTRL_TRIGGER_BITS, "the guest's watchdog is off and the reset triggered\n");
    check(fake_psm.wdsel == 0x01fffff3u, "the reset takes everything but the oscillators\n");
    check(fake_watchdog.scratch[4] == 0, "the boot ROM starts the image in flash\n");
    uint32_t address = fake_watchdog.scratch[3];
    uint32_t from = (uint32_t)recurse & ~1u, to = (uint32_t)recurse_end & ~1u;
    if (CASE == FRAME) {
        uint32_t at = (uint32_t)large_frame & ~1u;
        check(address >= at && address < at + 16 && (address & 1u) == 0, "the address of the instruction\n");
    } else if (CASE != ENTRY) {
        check(address >= from && address < to, "an address in the recursion\n");
    }

    // The next boot: a watchdog reset clears the module's RAM.
    fake_watchdog.reason = WATCHDOG_REASON_FORCE_BITS;
    fake_watchdog.ctrl = 0;
    fake_powman.chip_reset = 0x00010001u;
    uint32_t words[2] = {fake_watchdog.scratch[2], fake_watchdog.scratch[3]};
    uint32_t got;
    bool exact;
    // A damaged record, then one without the watchdog's reason, then a good one.
    guard_forget();
    fake_watchdog.scratch[3] ^= 4u;
    zsg_boot();
    check(!zsg_report(&got, &exact) && fake_watchdog.scratch[2] == words[0], "a word that is not ours stays\n");
    guard_forget();
    fake_watchdog.scratch[3] = words[1];
    fake_watchdog.reason = 0;
    zsg_boot();
    check(!zsg_report(&got, &exact) && fake_watchdog.scratch[2] == 0, "a record from before a power-on counts for nothing\n");
    check(fake_powman.chip_reset == 0x00010001u, "and leaves the double-tap flag\n");
    guard_forget();
    fake_watchdog.reason = WATCHDOG_REASON_FORCE_BITS;
    fake_watchdog.scratch[2] = words[0];
    fake_watchdog.scratch[3] = words[1];
    zsg_boot();
    check(zsg_report(&got, &exact) && got == (address & ~1u), "the next boot reports the address\n");
    check(exact == (CASE == FRAME), "and whether it is the instruction\n");
    check(fake_powman.chip_reset == 0x00010000u, "and clears the double-tap flag\n");
    check(fake_watchdog.scratch[2] == 0 && fake_watchdog.scratch[3] == 0, "and clears the record\n");
    check(fake_watchdog.scratch[0] == 0 && fake_watchdog.scratch[1] == 0, "scratch 0 and 1 are not the guard's\n");
    __asm volatile ("mrs %0, msplim" : "=r" (limit));
    check(limit == (uint32_t)__StackBottom, "and sets the limit again\n");
    zsg_boot();
    check(zsg_report(&got, &exact), "a second call changes nothing\n");
    finish("ok\n", true);
}

static void __attribute__((noreturn)) run(void) {
    for (uint32_t *p = __bss_start; p < __bss_end; ++p) {
        *p = 0;
    }
    for (int i = 0; i < 256; i++) {
        canary[i] = CANARY;
    }
    uint32_t sp;
    __asm volatile ("mov %0, sp" : "=r" (sp));
    for (uint32_t *p = __StackBottom; (uint32_t)p < sp - 256; ++p) {
        *p = 0;
    }
    SCB_CPACR |= 0xf00000u;
    __asm volatile ("dsb\nisb\n");
    fake_watchdog.ctrl = WATCHDOG_CTRL_ENABLE_BITS;
    zsg_boot();
    uint32_t limit;
    __asm volatile ("mrs %0, msplim" : "=r" (limit));
    check(limit == (uint32_t)__StackBottom, "the constructor sets the limit\n");
    if (CASE == FLOATS) {
        __asm volatile ("vmov.f32 s0, #1.0\n" ::: "s0");
    }
    if (CASE == CORE1) {
        fake_cpuid = 1;
    }
    if (CASE == CORE1 || CASE == OTHER) {
        fake_watchdog.ctrl = 0;
    }
    switch (CASE) {
        case MASKED:
            __asm volatile ("cpsid i\n");
            // fall through
        case PUSH:
        case ENDS:
        case FLOATS:
        case CORE1:
            recurse(0);
            break;
        case FRAME:
            large_frame();
            break;
        case ENTRY:
            leave_words(4);
            break;
        case HANDLER:
            SCB_ICSR = 1u << 28;
            __asm volatile ("dsb\nisb\n");
            break;
        case OTHER:
        case ROUTE:
            __asm volatile ("udf #0\n");
            break;
        case HEADROOM: {
            // A frame that ends exactly at the limit.
            __asm volatile (
                "mov r1, sp\nmrs r0, msplim\nmov sp, r0\nstr r1, [sp]\nmov sp, r1\n" ::: "r0", "r1", "memory");
            check(canary_whole() && fake_watchdog.scratch[2] == 0, "a full stack is not an overflow\n");
            finish("ok\n", true);
        }
    }
    finish("FAIL the overflow went through\n", false);
}

__attribute__((section(".vectors"), used)) static void *const vectors[16] = {
    [0] = __StackTop,
    [1] = (void *)run,
    [3] = (void *)isr_hardfault,
    [14] = (void *)pendsv,
};

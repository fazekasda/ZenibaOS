// SPDX-License-Identifier: Apache-2.0
//
// The guard below core 0's stack (the native networking images, task K03).
//
// Armv8-M compares every push and every new stack pointer with MSPLIM. A
// constructor sets it to __StackBottom, the end of core 0's stack. An access
// below it does not happen: the core raises UFSR.STKOF, which escalates to
// HardFault. isr_hardfault then writes a record to watchdog scratch 2 and 3
// and resets the chip through the watchdog. Without the guard the stack grew
// into the memory below it without a sign.
//
// This is the only hard fault handler of these images, in SRAM, for both
// cores. Every other hard fault, and any on core 1, goes on to
// zsg_other_fault(), which stops at a breakpoint as the SDK's handler does.
// Core 1 has no limit here: its stack is in PSRAM and the port launches it.
// The flash service switches to its own stack in SRAM and clears MSPLIM for
// that time (zeniba_flash_rp2.c), so that stack is not guarded.
//
// The record is one address: the instruction that ran out of stack if the
// core could still save its registers, else the first return address found
// above the stack pointer, which names a caller. zsg_boot() reads it once per
// hardware boot and clears it. Scratch 2 and 3 are also words of a guest's
// machine.mem_backup, and what a guest kept there is lost with this reset.
// Scratch 0 and 1 belong to zeniba_net_cover.h, whose record the CTF image's
// radio guard writes on the same way out, and scratch 4 to 7 to the boot ROM.
//
// Core 0 only. Nothing here blocks or allocates.

#ifndef ZENIBA_STACK_GUARD_H
#define ZENIBA_STACK_GUARD_H

#include <stdbool.h>
#include <stdint.h>

// Reads the record of the last reset and sets MSPLIM. A constructor calls it;
// calling it again changes nothing.
void zsg_boot(void);

// The overflow that ended the last run: false when there was none. address is
// 0 when none was found. exact is true for the instruction itself.
bool zsg_report(uint32_t *address, bool *exact);

// Weak here, and replaced by an image that has something to end first. Both run
// in the fault handler, so their code and data are in SRAM.
//
// Every hard fault that is not a stack overflow on core 0. It must not use the
// stack before it has set MSPLIM and MSP, since either may be what was wrong.
// The default is a breakpoint.
void zsg_other_fault(void);
// A stack overflow, after the record and before the reset, on a small stack of
// the guard's own with MSPLIM off. It may not return. The default does nothing.
void zsg_before_reset(void);

#endif // ZENIBA_STACK_GUARD_H

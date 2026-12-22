// SPDX-License-Identifier: Apache-2.0
//
// The guard below core 0's stack (tufty2350-ctf only, CTF21).
//
// Armv8-M compares every push and every new stack pointer with MSPLIM. The
// constructor sets it to __StackBottom, the end of core 0's stack. An access
// below it does not happen: the core raises UFSR.STKOF, which escalates to
// HardFault. isr_hardfault then writes a record to watchdog scratch 0 and 1
// and resets the chip through the watchdog. Before, the stack grew into the
// memory below it without a sign.
//
// Any other HardFault, and any on core 1, stops at the SDK's breakpoint as
// before. Core 1 has no limit here: its stack is in PSRAM and the port
// launches it.
//
// The record is one address: the instruction that ran out of stack if the
// core could still save its registers, else the first return address found
// above the stack pointer, which names a caller. zsg_boot() reads it once per
// hardware boot and clears it. Scratch 0 and 1 are also the words of
// zeniba_net_cover.h and of a guest's machine.mem_backup. The magic differs
// from the cover's, and what a guest kept there is lost with this reset.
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

#endif // ZENIBA_STACK_GUARD_H

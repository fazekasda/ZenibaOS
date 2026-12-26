// SPDX-License-Identifier: Apache-2.0
//
// _fsgtest.irq() plays machine.disable_irq() for the thread that calls it.
#pragma once
#include <stdint.h>
uint32_t save_and_disable_interrupts(void);
void restore_interrupts(uint32_t state);

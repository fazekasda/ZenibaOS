// SPDX-License-Identifier: Apache-2.0
//
// Stands in for the header pioasm generates from the display's PIO program.
#pragma once

#include "hardware/pio.h"

static const pio_program_t st7789_parallel_program = {0};
static inline pio_sm_config st7789_parallel_program_get_default_config(unsigned offset) {
    (void)offset;
    return (pio_sm_config){0};
}

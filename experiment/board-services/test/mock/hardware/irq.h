// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>

#define IO_IRQ_BANK0 21u

// Shared-handler order priorities, same values as the Pico SDK. Higher
// priority runs first; equal priorities run in undefined order.
#define PICO_SHARED_IRQ_HANDLER_DEFAULT_ORDER_PRIORITY 0x80
#define PICO_SHARED_IRQ_HANDLER_HIGHEST_ORDER_PRIORITY 0xff
#define PICO_SHARED_IRQ_HANDLER_LOWEST_ORDER_PRIORITY 0x00

void irq_set_enabled(unsigned num, bool enabled);

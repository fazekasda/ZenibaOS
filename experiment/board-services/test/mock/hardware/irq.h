// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <stdbool.h>
#include <stdint.h>

#define IO_IRQ_BANK0 21u

// Shared-handler order priorities, same values as the Pico SDK. Higher
// priority runs first. Its documentation leaves the order of equal priorities
// undefined; the pinned irq_add_shared_handler() puts the newest first.
#define PICO_SHARED_IRQ_HANDLER_DEFAULT_ORDER_PRIORITY 0x80
#define PICO_SHARED_IRQ_HANDLER_HIGHEST_ORDER_PRIORITY 0xff
#define PICO_SHARED_IRQ_HANDLER_LOWEST_ORDER_PRIORITY 0x00

void irq_set_enabled(unsigned num, bool enabled);
void irq_add_shared_handler(unsigned num, void (*handler)(void), uint8_t order_priority);

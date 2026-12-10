// SPDX-License-Identifier: Apache-2.0
//
// Host mock of the Pico SDK GPIO calls src/input.c and src/display.c use.
// test/input_tests.c implements them against simulated pin levels and edge
// latch registers, test/display_tests.c against the TE pin.
#pragma once

#include "hardware/irq.h"

#include <stdbool.h>
#include <stdint.h>

typedef unsigned int uint;
typedef void (*irq_handler_t)(void);

#define GPIO_IN false
#define GPIO_OUT true
#define GPIO_FUNC_PWM 4
#define GPIO_IRQ_EDGE_FALL 0x4u
#define GPIO_IRQ_EDGE_RISE 0x8u

void gpio_init(uint pin);
void gpio_set_dir(uint pin, bool out);
void gpio_pull_up(uint pin);
void gpio_put(uint pin, bool high);
void gpio_set_function(uint pin, int function);
bool gpio_get(uint pin);
uint32_t gpio_get_all(void);
uint32_t gpio_get_irq_event_mask(uint pin);
void gpio_acknowledge_irq(uint pin, uint32_t events);
void gpio_set_irq_enabled(uint pin, uint32_t events, bool enabled);
void gpio_add_raw_irq_handler_masked(uint32_t mask, irq_handler_t handler);
void gpio_add_raw_irq_handler_with_order_priority_masked(uint32_t gpio_mask, irq_handler_t handler,
                                                         uint8_t order_priority);

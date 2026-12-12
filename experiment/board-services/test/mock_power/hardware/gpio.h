// SPDX-License-Identifier: Apache-2.0
//
// Host mock of the Pico SDK GPIO calls src/power.c uses, implemented in
// test/power_tests.c against per-pin function, direction and output state.
#pragma once

#include <stdbool.h>

#define GPIO_IN false
#define GPIO_OUT true
#define GPIO_FUNC_PWM 4
#define GPIO_FUNC_SIO 5
#define GPIO_FUNC_NULL 0x1f

void gpio_init(unsigned pin);
void gpio_set_dir(unsigned pin, bool out);
void gpio_put(unsigned pin, bool high);
bool gpio_get(unsigned pin);
void gpio_disable_pulls(unsigned pin);
void gpio_set_function(unsigned pin, int function);
int gpio_get_function(unsigned pin);

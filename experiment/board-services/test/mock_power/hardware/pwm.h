// SPDX-License-Identifier: Apache-2.0
//
// Host mock of the Pico SDK PWM calls src/power.c uses: an enable bit per
// slice and a compare level per channel, with the RP2350 GPIO mapping for
// GPIO0 to 31.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#define PWM_MOCK_SLICES 12u

typedef struct {
    int unused;
} pwm_config;

extern bool pwm_mock_enabled[PWM_MOCK_SLICES];
extern uint16_t pwm_mock_level[PWM_MOCK_SLICES][2];
extern unsigned pwm_mock_inits;

static inline unsigned pwm_gpio_to_slice_num(unsigned gpio) { return (gpio >> 1) & 7u; }
static inline pwm_config pwm_get_default_config(void) { return (pwm_config){0}; }
static inline void pwm_set_enabled(unsigned slice, bool enabled) { pwm_mock_enabled[slice] = enabled; }
static inline void pwm_init(unsigned slice, pwm_config *c, bool start) {
    (void)c;
    pwm_mock_level[slice][0] = pwm_mock_level[slice][1] = 0;
    pwm_mock_enabled[slice] = start;
    pwm_mock_inits++;
}
static inline void pwm_set_gpio_level(unsigned gpio, uint16_t level) {
    pwm_mock_level[pwm_gpio_to_slice_num(gpio)][gpio & 1u] = level;
}

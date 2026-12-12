// SPDX-License-Identifier: Apache-2.0
//
// Host mock of the Pico SDK ADC calls src/power.c uses. test/power_tests.c
// implements adc_init() and adc_read() against simulated channel values; the
// CS and FCS fields keep the RP2350 bit layout.
#pragma once

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    volatile uint32_t cs;
    volatile uint32_t fcs;
} adc_mock_hw_t;
extern adc_mock_hw_t adc_mock_hw;
#define adc_hw (&adc_mock_hw)

#define ADC_CS_EN_BITS 0x00000001u
#define ADC_CS_START_MANY_BITS 0x00000008u
#define ADC_CS_ERR_BITS 0x00000200u
#define ADC_CS_AINSEL_LSB 12u
#define ADC_CS_AINSEL_BITS 0x0000f000u
#define ADC_CS_RROBIN_BITS 0x01ff0000u
#define ADC_FCS_EN_BITS 0x00000001u

void adc_init(void);
void adc_gpio_init(unsigned gpio);
uint16_t adc_read(void);
static inline void adc_select_input(unsigned input) {
    adc_mock_hw.cs = (adc_mock_hw.cs & ~ADC_CS_AINSEL_BITS) | (input << ADC_CS_AINSEL_LSB);
}
static inline unsigned adc_get_selected_input(void) {
    return (adc_mock_hw.cs & ADC_CS_AINSEL_BITS) >> ADC_CS_AINSEL_LSB;
}

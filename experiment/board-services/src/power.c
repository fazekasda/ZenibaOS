// SPDX-License-Identifier: Apache-2.0
//
// Power sensing and rear lights on Tufty 2350 (zb_power.h).
//
// The ADC is one block with one multiplexer. MicroPython's machine.ADC
// selects its channel and converts without a lock, from whichever core
// calls it, and it enables the block on first use. This service does the
// same: it enables the ADC only if nobody has, refuses to touch it while it
// is free running, round robin or feeding its FIFO, and checks after every
// conversion that the multiplexer still holds its channel, so a machine.ADC
// call on core 1 in between makes the reading fail with ZB_SENSE_BUSY
// instead of returning another channel's value. It puts the previous channel
// back afterwards. Each select and conversion (about 2 us at the 48 MHz ADC
// clock) runs with core 0's interrupts masked.
//
// The rear lights are GPIO0-3 on PWM slices 0 and 1. No other pin the
// images use maps to those slices: the backlight (GPIO26) is slice 5, the
// display pins are SIO or PIO, and CYW43 uses PIO.
#include "zb_power.h"

#include <string.h>

#include "hardware/adc.h"
#include "hardware/gpio.h"
#include "hardware/pwm.h"
#include "hardware/sync.h"

static uint8_t lights[ZB_LIGHTS];
static bool lights_pwm;

static zb_sense_status_t adc_mean(unsigned pin, unsigned channel, uint16_t *mean) {
    if (!(adc_hw->cs & ADC_CS_EN_BITS)) {
        adc_init();
    }
    if ((adc_hw->cs & (ADC_CS_START_MANY_BITS | ADC_CS_RROBIN_BITS)) || (adc_hw->fcs & ADC_FCS_EN_BITS)) {
        return ZB_SENSE_BUSY;
    }
    adc_gpio_init(pin);
    const unsigned prev = adc_get_selected_input();
    zb_sense_status_t st = ZB_SENSE_OK;
    uint32_t sum = 0;
    for (unsigned i = 0; i < ZB_ADC_DISCARD + ZB_ADC_SAMPLES; i++) {
        uint32_t irq = save_and_disable_interrupts();
        adc_select_input(channel);
        uint16_t v = adc_read();
        uint32_t cs = adc_hw->cs;
        restore_interrupts(irq);
        if (((cs & ADC_CS_AINSEL_BITS) >> ADC_CS_AINSEL_LSB) != channel) {
            st = ZB_SENSE_BUSY;
            break;
        }
        if (cs & ADC_CS_ERR_BITS) {
            st = ZB_SENSE_ERROR;
            break;
        }
        if (i >= ZB_ADC_DISCARD) {
            sum += v & 0xfffu;
        }
    }
    adc_select_input(prev);
    if (st == ZB_SENSE_OK) {
        *mean = (uint16_t)((sum + ZB_ADC_SAMPLES / 2u) / ZB_ADC_SAMPLES);
    }
    return st;
}

bool zb_power_usb(void) {
    if (gpio_get_function(ZB_PIN_VBUS_DETECT) != GPIO_FUNC_SIO) {
        // The vendor powman constructor's configuration.
        gpio_init(ZB_PIN_VBUS_DETECT);
        gpio_set_dir(ZB_PIN_VBUS_DETECT, GPIO_IN);
        gpio_disable_pulls(ZB_PIN_VBUS_DETECT);
    }
    return gpio_get(ZB_PIN_VBUS_DETECT);
}

zb_sense_status_t zb_power_light(uint16_t *out) {
    uint16_t raw = 0;
    zb_sense_status_t st = adc_mean(ZB_PIN_LIGHT_SENSE, ZB_ADC_CH_LIGHT, &raw);
    if (st == ZB_SENSE_OK) {
        *out = zb_adc_u16(raw);
    }
    return st;
}

zb_sense_status_t zb_power_battery(zb_battery_t *out) {
    uint16_t vbat = 0, ref = 0;
    zb_sense_status_t st = adc_mean(ZB_PIN_VBAT_SENSE, ZB_ADC_CH_VBAT, &vbat);
    if (st == ZB_SENSE_OK) {
        st = adc_mean(ZB_PIN_SENSE_1V1, ZB_ADC_CH_1V1, &ref);
    }
    if (st != ZB_SENSE_OK) {
        return st;
    }
    out->vbat_raw = vbat;
    out->ref_raw = ref;
    if (!zb_ref_plausible(ref)) {
        out->millivolts = 0;
        out->percent = 0;
        return ZB_SENSE_ERROR;
    }
    out->millivolts = zb_battery_mv(vbat, ref);
    out->percent = zb_battery_percent(out->millivolts);
    return ZB_SENSE_OK;
}

// Off: the pins back to SIO outputs driven low, as the vendor powman
// constructor leaves them, before the slices stop, so no frozen PWM output
// can stay high.
static void lights_off(void) {
    for (unsigned i = 0; i < ZB_LIGHTS; i++) {
        unsigned pin = ZB_PIN_LIGHT0 + i;
        gpio_init(pin);
        gpio_put(pin, false);
        gpio_set_dir(pin, GPIO_OUT);
    }
    pwm_set_enabled(pwm_gpio_to_slice_num(ZB_PIN_LIGHT0), false);
    pwm_set_enabled(pwm_gpio_to_slice_num(ZB_PIN_LIGHT0 + 2u), false);
    lights_pwm = false;
    memset(lights, 0, sizeof lights);
}

void zb_lights_set(const uint8_t level[ZB_LIGHTS]) {
    bool any = false;
    for (unsigned i = 0; i < ZB_LIGHTS; i++) {
        any = any || level[i] != 0;
    }
    if (!any) {
        lights_off();
        return;
    }
    if (!lights_pwm) {
        // Divider 1, wrap 65535: about 3.8 kHz at 250 MHz. Compare levels
        // start at 0 and the pins switch to PWM only once the slices run.
        for (unsigned s = 0; s < 2u; s++) {
            pwm_config cfg = pwm_get_default_config();
            pwm_init(pwm_gpio_to_slice_num(ZB_PIN_LIGHT0 + 2u * s), &cfg, true);
        }
    }
    for (unsigned i = 0; i < ZB_LIGHTS; i++) {
        pwm_set_gpio_level(ZB_PIN_LIGHT0 + i, zb_lights_duty(level[i]));
        lights[i] = level[i];
    }
    if (!lights_pwm) {
        for (unsigned i = 0; i < ZB_LIGHTS; i++) {
            gpio_set_function(ZB_PIN_LIGHT0 + i, GPIO_FUNC_PWM);
        }
        lights_pwm = true;
    }
}

void zb_lights_get(uint8_t level[ZB_LIGHTS]) {
    memcpy(level, lights, sizeof lights);
}

void zb_lights_reset(void) {
    bool pwm = lights_pwm;
    for (unsigned i = 0; i < ZB_LIGHTS; i++) {
        pwm = pwm || gpio_get_function(ZB_PIN_LIGHT0 + i) == GPIO_FUNC_PWM;
    }
    if (pwm) {
        lights_off();
    }
}

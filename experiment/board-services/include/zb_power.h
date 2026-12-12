// SPDX-License-Identifier: Apache-2.0
//
// Power sensing and rear lights on Tufty 2350 (task SET04): USB presence,
// battery voltage with an approximate charge percentage, the raw ambient
// light reading and the four rear white LEDs.
//
// Pins, from the vendor board header and pins.csv (tufty2350 v3.1.1):
//
//   GPIO12  VBUS_DETECT  high while USB supplies power, no pull
//   GPIO40  VBAT_SENSE   ADC channel 0, the cell through a 1:2 divider
//   GPIO42  SENSE_1V1    ADC channel 2, a 1.1 V reference
//   GPIO43  LIGHT_SENSE  ADC channel 3, phototransistor
//   GPIO0-3 CL0-CL3      rear white LEDs; PWM slice 0 A/B and slice 1 A/B
//
// Every call belongs to core 0, like the other board services. Nothing here
// runs at boot: the vendor powman constructor leaves CL0-CL3 as SIO outputs
// driven low and VBUS_DETECT as an input, and this service touches a pin
// only when it is called.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#define ZB_PIN_VBUS_DETECT 12u
#define ZB_PIN_VBAT_SENSE 40u
#define ZB_PIN_SENSE_1V1 42u
#define ZB_PIN_LIGHT_SENSE 43u
#define ZB_ADC_CH_VBAT 0u
#define ZB_ADC_CH_1V1 2u
#define ZB_ADC_CH_LIGHT 3u
#define ZB_LIGHTS 4u
#define ZB_PIN_LIGHT0 0u

// Conversions per reading. After switching the multiplexer the first
// conversion is discarded: VBAT_SENSE is a divider with a high source
// impedance and the sample capacitor still holds the previous channel.
#define ZB_ADC_DISCARD 1u
#define ZB_ADC_SAMPLES 8u
// SENSE_1V1 at 1.1 V reads 1365 of 4095 from a 3.3 V supply. Outside this
// window the reference, or the supply it corrects for, is not plausible.
#define ZB_REF_RAW_MIN 1000u // supply about 4.5 V
#define ZB_REF_RAW_MAX 1800u // supply about 2.5 V

typedef enum {
    ZB_SENSE_OK = 0,
    // The ADC is free running, round robin or feeding its FIFO, or another
    // core changed the channel during a conversion. Nothing was changed;
    // try again later.
    ZB_SENSE_BUSY = 1,
    // The ADC flagged a conversion error, or SENSE_1V1 read outside
    // ZB_REF_RAW_MIN..MAX, so the battery voltage cannot be computed.
    ZB_SENSE_ERROR = 2,
} zb_sense_status_t;

typedef struct {
    uint16_t millivolts; // stock formula: 2 x 1.1 V x VBAT_SENSE / SENSE_1V1
    uint8_t percent;     // stock logistic curve, an approximation, see below
    uint16_t vbat_raw;   // mean 12-bit conversions
    uint16_t ref_raw;
} zb_battery_t;

// ---- device-independent (src/power_calc.c, host tested) ----

// Millivolts at the cell from equal-length sums of VBAT_SENSE and SENSE_1V1
// conversions: 2 (divider) x 1100 mV x vbat / ref, rounded. 0 if ref is 0.
uint16_t zb_battery_mv(uint32_t vbat_sum, uint32_t ref_sum);
// The vendor badge.battery_level() curve, round(123 - 123 / (1 + (v /
// 3.2)^80)^0.165) clamped to 0..100, from a 10 mV table with linear
// interpolation, within 1 of the formula everywhere. It reads 0 at or below
// 3.05 V and 100 from 3.64 V up, and it knows nothing of load, temperature,
// age or charging: an approximation for a gauge, not a fuel gauge.
uint8_t zb_battery_percent(uint16_t millivolts);
bool zb_ref_plausible(uint16_t ref_raw);
// A 12-bit conversion in the 16-bit scale machine.ADC.read_u16() and the
// vendor badge.light_level() return: raw << 4 | raw >> 8.
uint16_t zb_adc_u16(uint16_t raw12);
// PWM compare level (wrap 65535) for a brightness 0..255: level^2 scaled,
// 0 -> 0, 255 -> 65535. Gamma 2, close to the vendor's 2.2.
uint16_t zb_lights_duty(uint8_t level);

// ---- device (src/power.c) ----

// VBUS_DETECT level. Puts the pin back to the vendor configuration (SIO
// input, no pull) first if something gave it another function.
bool zb_power_usb(void);
// Mean of ZB_ADC_SAMPLES conversions of LIGHT_SENSE in the read_u16() scale
// (0..65535). Direction and lux calibration are unverified.
zb_sense_status_t zb_power_light(uint16_t *out);
zb_sense_status_t zb_power_battery(zb_battery_t *out);

// Rear lights, CL0..CL3, brightness 0..255 each. Off is the boot state:
// SIO outputs driven low and both PWM slices stopped. Any non-zero level
// gives all four pins to PWM slices 0 and 1 at about 3.8 kHz; setting all
// four to 0 returns them to the off state.
void zb_lights_set(const uint8_t level[ZB_LIGHTS]);
void zb_lights_get(uint8_t level[ZB_LIGHTS]);
// For init() after a MicroPython soft reset, which stops every PWM slice
// and so freezes each light at whatever its output was. Turns the lights
// off if this service, or anything else, left a light pin on PWM; leaves
// the pins alone otherwise, so a cold boot sees no change.
void zb_lights_reset(void);

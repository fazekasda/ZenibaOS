// SPDX-License-Identifier: Apache-2.0
//
// Device-independent arithmetic for the power service (zb_power.h).
#include "zb_power.h"

// round(123 - 123 / (1 + (v / 3.2)^80)^0.165) clamped to 0..100, the vendor
// badge.battery_level() curve (tufty2350 v3.1.1 modules/common/badgeware/
// badge.py), at 3050, 3060, ..., 3630 mV. test/host_tests.c recomputes the
// formula and checks every millivolt from 2500 to 4500.
#define CURVE_MV0 3050u
#define CURVE_STEP 10u
static const uint8_t curve[] = {
    0,  1,  1,  1,  1,  2,  2,  2,  3,  4,  5,  6,  8,  9,  11, 13, 16, 18, 21, 24,
    27, 30, 33, 36, 39, 42, 45, 48, 51, 53, 56, 59, 61, 63, 66, 68, 70, 72, 74, 76,
    77, 79, 81, 82, 84, 85, 87, 88, 89, 91, 92, 93, 94, 95, 96, 97, 98, 99, 100,
};
#define CURVE_N (sizeof curve / sizeof curve[0])

uint16_t zb_battery_mv(uint32_t vbat_sum, uint32_t ref_sum) {
    if (ref_sum == 0) {
        return 0;
    }
    uint64_t mv = ((uint64_t)vbat_sum * 2200u + ref_sum / 2u) / ref_sum;
    return mv > 0xffffu ? 0xffffu : (uint16_t)mv;
}

uint8_t zb_battery_percent(uint16_t millivolts) {
    if (millivolts <= CURVE_MV0) {
        return 0;
    }
    uint32_t off = millivolts - CURVE_MV0;
    uint32_t i = off / CURVE_STEP, f = off % CURVE_STEP;
    if (i >= CURVE_N - 1u) {
        return curve[CURVE_N - 1u];
    }
    return (uint8_t)((curve[i] * (CURVE_STEP - f) + curve[i + 1u] * f + CURVE_STEP / 2u) / CURVE_STEP);
}

bool zb_ref_plausible(uint16_t ref_raw) {
    return ref_raw >= ZB_REF_RAW_MIN && ref_raw <= ZB_REF_RAW_MAX;
}

uint16_t zb_adc_u16(uint16_t raw12) {
    raw12 &= 0xfffu;
    return (uint16_t)(raw12 << 4 | raw12 >> 8);
}

uint16_t zb_lights_duty(uint8_t level) {
    return (uint16_t)(((uint32_t)level * level * 65535u + 65025u / 2u) / 65025u);
}

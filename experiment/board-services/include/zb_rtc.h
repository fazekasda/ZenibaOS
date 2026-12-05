// SPDX-License-Identifier: Apache-2.0
//
// Tufty 2350 RTC service: PCF85063A at 0x51 on I2C0 (GPIO4/5), behind the
// switched peripheral rail on GPIO41. Wraps the vendor pimoroni-pico driver.
//
// Threading: blocking I2C. Call from one core at a time.
#pragma once

#include <stdint.h>

#include "zb_time.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint32_t reads;
    uint32_t errors;
    uint32_t last_read_us;
    uint32_t max_read_us;
    uint32_t i2c_baud_hz;   // actual baud rate after init
} zb_rtc_stats_t;

// Raises POWER_EN, waits for the rail, starts I2C0 at 400 kHz and probes the
// device. Returns the probe result: OK, UNSET, INVALID or IO_ERROR.
zb_rtc_status_t zb_rtc_init(void);
zb_rtc_status_t zb_rtc_read(zb_time_t *out);
// Writes the time and clears the oscillator-stop flag. Rejects invalid times.
zb_rtc_status_t zb_rtc_set(const zb_time_t *t);
void zb_rtc_get_stats(zb_rtc_stats_t *out);

#ifdef __cplusplus
}
#endif

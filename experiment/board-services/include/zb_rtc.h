// SPDX-License-Identifier: Apache-2.0
//
// Tufty 2350 RTC service: PCF85063A at 0x51 on I2C0 (GPIO4/5), behind the
// switched peripheral rail on GPIO41. Uses the vendor pimoroni-pico bus and
// driver objects for setup and zb_rtc_io for timeout-bounded transfers.
//
// Threading: the calls block for the I2C transfer, at most 5 ms per transfer.
// Call from one core at a time.
#pragma once

#include <stdint.h>

#include "zb_rtc_io.h"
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
    uint32_t sets;          // zb_rtc_set calls past the init check
    uint32_t set_errors;    // sets that did not return OK
} zb_rtc_stats_t;

// Raises POWER_EN, waits for the rail, starts I2C0 at 400 kHz and probes the
// device. Returns the probe result: OK, UNSET, INVALID or IO_ERROR.
zb_rtc_status_t zb_rtc_init(void);
zb_rtc_status_t zb_rtc_read(zb_time_t *out);
// Writes the time and clears the oscillator-stop flag in one bounded 8-byte
// I2C write, then reads it back, and sets the always-on timer to the same
// time once the chip write verifies. OK only if the whole write went
// through, the read-back is OK and matches, and the timer took the time.
// Rejects invalid times. See zb_rtc_io.h.
zb_rtc_status_t zb_rtc_set(const zb_time_t *t);
// Applies zb_rtc_sync_aon to the badge's PCF85063A and always-on timer.
// ZB_CLOCK_UNSET before zb_rtc_init.
zb_clock_sync_t zb_rtc_sync_clock(void);
void zb_rtc_get_stats(zb_rtc_stats_t *out);

#ifdef __cplusplus
}
#endif

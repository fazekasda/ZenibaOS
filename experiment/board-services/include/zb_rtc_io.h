// SPDX-License-Identifier: Apache-2.0
//
// Device-independent PCF85063A transactions over an abstract I2C bus. The
// device build passes the Pico SDK's timeout-bounded calls. Host tests pass a
// fake bus that fails or shortens transfers.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "zb_time.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    void *ctx;
    // Both return the number of bytes transferred, or a negative error code,
    // as i2c_write_timeout_us and i2c_read_timeout_us do. nostop keeps the bus
    // for a repeated start.
    int (*write)(void *ctx, const uint8_t *src, size_t len, bool nostop);
    int (*read)(void *ctx, uint8_t *dst, size_t len);
} zb_rtc_bus_t;

// A set is confirmed when the read-back time is no earlier than the written
// time and at most this many seconds later.
#define ZB_RTC_VERIFY_SLACK_S 2u

// The RP2350 always-on timer that time.time(), machine.RTC and mbedTLS read,
// as whole seconds since 1970-01-01 00:00:00 UTC. The device build wraps
// pico/aon_timer.h; host tests pass a fake.
typedef struct {
    void *ctx;
    bool (*get)(void *ctx, uint32_t *unix_s);  // false: not running or unreadable
    bool (*set)(void *ctx, uint32_t unix_s);   // sets, and starts a stopped timer; false: refused
} zb_aon_t;

#define ZB_UNIX_2000_S 946684800u       // 1970-01-01 to 2000-01-01, the zb_time_to_seconds epoch
#define ZB_CLOCK_MIN_YEAR 2025u         // zeniba_net.MIN_UTC_YEAR: an earlier clock fails TLS with ERR_CLOCK
#define ZB_CLOCK_MIN_UNIX_S 1735689600u // 2025-01-01 00:00:00 UTC

typedef enum {
    ZB_CLOCK_KEPT = 0,    // the timer already reads 2025 or later
    ZB_CLOCK_COPIED = 1,  // the timer read earlier and was set from the PCF85063A
    ZB_CLOCK_UNSET = 2,   // the timer read earlier and the chip could not supply a valid time
} zb_clock_sync_t;

// "kept", "copied-from-pcf85063a" or "unset", the words P08's sync_clock() returns.
const char *zb_clock_sync_name(zb_clock_sync_t s);

// Reads the seven time registers in one transaction and decodes them. Returns
// IO_ERROR unless every byte of both transfers went through.
zb_rtc_status_t zb_rtc_bus_read(const zb_rtc_bus_t *bus, zb_time_t *out);

// Writes the register address and the seven time registers in one 8-byte
// transaction, with the oscillator-stop flag clear. Any error or short write
// returns IO_ERROR without reading back. Otherwise it reads the time back and
// returns that read's status; a read-back that is OK but does not match the
// written time within ZB_RTC_VERIFY_SLACK_S also returns IO_ERROR.
// Invalid times return INVALID before anything is sent.
zb_rtc_status_t zb_rtc_bus_set(const zb_rtc_bus_t *bus, const zb_time_t *t);

// zb_rtc_bus_set(), then, only if that returns OK, sets the always-on timer
// to the same time. Returns zb_rtc_bus_set's status, or IO_ERROR when the
// chip verified but the timer refused the set. The timer is untouched when
// the chip write fails or the time is invalid.
zb_rtc_status_t zb_rtc_bus_set_clocks(const zb_rtc_bus_t *bus, const zb_aon_t *aon,
                                      const zb_time_t *t);

// P08's sync_clock() rule. A timer at ZB_CLOCK_MIN_UNIX_S or later: KEPT,
// without any bus transfer. Otherwise (earlier, or get() fails) read the
// chip: status OK and year >= ZB_CLOCK_MIN_YEAR sets the timer to it and
// returns COPIED (UNSET if the timer refuses); any other result returns
// UNSET and leaves the timer alone. Never writes the chip.
zb_clock_sync_t zb_rtc_sync_aon(const zb_rtc_bus_t *bus, const zb_aon_t *aon);

#ifdef __cplusplus
}
#endif

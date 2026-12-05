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

#ifdef __cplusplus
}
#endif

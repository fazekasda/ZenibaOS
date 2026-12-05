// SPDX-License-Identifier: Apache-2.0
//
// Device-independent PCF85063A time handling: register decoding with
// validation, encoding, and the text form used by the bench console.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint16_t year;     // 2000..2099
    uint8_t month;     // 1..12
    uint8_t day;       // 1..days in month
    uint8_t weekday;   // 0 = Sunday, as the vendor driver stores it
    uint8_t hour;      // 0..23, 24-hour mode
    uint8_t minute;
    uint8_t second;
} zb_time_t;

typedef enum {
    ZB_RTC_OK = 0,
    // The oscillator-stop flag is set: the clock lost power or was never set.
    // The decoded value is returned but must not be trusted, for example by TLS.
    ZB_RTC_UNSET = 1,
    // A register holds a non-BCD value or an impossible date.
    ZB_RTC_INVALID = 2,
    // The device did not acknowledge or the transfer failed.
    ZB_RTC_IO_ERROR = 3,
    ZB_RTC_NOT_INITIALIZED = 4,
} zb_rtc_status_t;

// Number of time registers starting at SECONDS (0x04) through YEARS (0x0A).
#define ZB_RTC_TIME_REGS 7u
#define ZB_RTC_REG_SECONDS 0x04u

zb_rtc_status_t zb_rtc_decode(const uint8_t regs[ZB_RTC_TIME_REGS], zb_time_t *out);
// Produces register values with the oscillator-stop flag clear.
void zb_rtc_encode(const zb_time_t *t, uint8_t regs[ZB_RTC_TIME_REGS]);

bool zb_time_valid(const zb_time_t *t);
// Seconds since 2000-01-01 00:00:00. t must be valid.
uint32_t zb_time_to_seconds(const zb_time_t *t);
uint8_t zb_weekday(uint16_t year, uint8_t month, uint8_t day);

// "YYYY-MM-DD HH:MM:SS". Fills the weekday. Returns false on any error.
bool zb_time_parse(const char *s, zb_time_t *out);
// Writes "YYYY-MM-DD HH:MM:SS" (19 characters plus NUL). Returns false if len < 20.
bool zb_time_format(const zb_time_t *t, char *buf, size_t len);

const char *zb_rtc_status_name(zb_rtc_status_t status);

#ifdef __cplusplus
}
#endif

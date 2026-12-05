// SPDX-License-Identifier: Apache-2.0
#include "zb_time.h"

static bool bcd_ok(uint8_t v) {
    return (v & 0x0fu) <= 9u && (v >> 4) <= 9u;
}

static uint8_t bcd_decode(uint8_t v) {
    return (uint8_t)((v >> 4) * 10u + (v & 0x0fu));
}

static uint8_t bcd_encode(unsigned v) {
    return (uint8_t)(((v / 10u) << 4) | (v % 10u));
}

static bool leap(uint16_t y) {
    return (y % 4u == 0 && y % 100u != 0) || y % 400u == 0;
}

static uint8_t days_in_month(uint16_t y, uint8_t m) {
    static const uint8_t days[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    return (uint8_t)(m == 2 && leap(y) ? 29 : days[m - 1]);
}

bool zb_time_valid(const zb_time_t *t) {
    return t->year >= 2000 && t->year <= 2099 && t->month >= 1 && t->month <= 12 &&
           t->day >= 1 && t->day <= days_in_month(t->year, t->month) && t->weekday <= 6 &&
           t->hour <= 23 && t->minute <= 59 && t->second <= 59;
}

uint8_t zb_weekday(uint16_t year, uint8_t month, uint8_t day) {
    // Sakamoto's method, 0 = Sunday.
    static const uint8_t offset[12] = {0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4};
    unsigned y = year;
    if (month < 3) {
        y -= 1;
    }
    return (uint8_t)((y + y / 4 - y / 100 + y / 400 + offset[month - 1] + day) % 7u);
}

zb_rtc_status_t zb_rtc_decode(const uint8_t regs[ZB_RTC_TIME_REGS], zb_time_t *out) {
    // Bit 7 of SECONDS is the oscillator-stop flag. Unused high bits of the
    // other registers read as 0 per the PCF85063A datasheet; mask them as the
    // vendor driver does rather than rejecting them.
    uint8_t sec = regs[0] & 0x7fu;
    uint8_t min = regs[1] & 0x7fu;
    uint8_t hour = regs[2] & 0x3fu;
    uint8_t day = regs[3] & 0x3fu;
    uint8_t wday = regs[4] & 0x07u;
    uint8_t mon = regs[5] & 0x1fu;
    uint8_t year = regs[6];
    if (!bcd_ok(sec) || !bcd_ok(min) || !bcd_ok(hour) || !bcd_ok(day) || !bcd_ok(mon) ||
        !bcd_ok(year)) {
        return ZB_RTC_INVALID;
    }
    zb_time_t t = {
        .year = (uint16_t)(2000u + bcd_decode(year)),
        .month = bcd_decode(mon),
        .day = bcd_decode(day),
        .weekday = wday,
        .hour = bcd_decode(hour),
        .minute = bcd_decode(min),
        .second = bcd_decode(sec),
    };
    if (!zb_time_valid(&t)) {
        return ZB_RTC_INVALID;
    }
    *out = t;
    return (regs[0] & 0x80u) ? ZB_RTC_UNSET : ZB_RTC_OK;
}

void zb_rtc_encode(const zb_time_t *t, uint8_t regs[ZB_RTC_TIME_REGS]) {
    regs[0] = bcd_encode(t->second);  // oscillator-stop flag cleared
    regs[1] = bcd_encode(t->minute);
    regs[2] = bcd_encode(t->hour);
    regs[3] = bcd_encode(t->day);
    regs[4] = (uint8_t)(t->weekday & 0x07u);
    regs[5] = bcd_encode(t->month);
    regs[6] = bcd_encode((unsigned)(t->year - 2000u));
}

uint32_t zb_time_to_seconds(const zb_time_t *t) {
    uint32_t days = 0;
    for (uint16_t y = 2000; y < t->year; y++) {
        days += leap(y) ? 366u : 365u;
    }
    for (uint8_t m = 1; m < t->month; m++) {
        days += days_in_month(t->year, m);
    }
    days += (uint32_t)t->day - 1u;
    return ((days * 24u + t->hour) * 60u + t->minute) * 60u + t->second;
}

static bool digits(const char *s, unsigned n, unsigned *out) {
    unsigned v = 0;
    for (unsigned i = 0; i < n; i++) {
        if (s[i] < '0' || s[i] > '9') {
            return false;
        }
        v = v * 10u + (unsigned)(s[i] - '0');
    }
    *out = v;
    return true;
}

bool zb_time_parse(const char *s, zb_time_t *out) {
    unsigned y, mo, d, h, mi, se;
    if (!digits(s, 4, &y) || s[4] != '-' || !digits(s + 5, 2, &mo) || s[7] != '-' ||
        !digits(s + 8, 2, &d) || (s[10] != ' ' && s[10] != 'T') || !digits(s + 11, 2, &h) ||
        s[13] != ':' || !digits(s + 14, 2, &mi) || s[16] != ':' || !digits(s + 17, 2, &se)) {
        return false;
    }
    if (s[19] != '\0' && s[19] != '\r' && s[19] != '\n') {
        return false;
    }
    if (mo < 1 || mo > 12) {
        return false;
    }
    zb_time_t t = {
        .year = (uint16_t)y,
        .month = (uint8_t)mo,
        .day = (uint8_t)d,
        .weekday = 0,
        .hour = (uint8_t)h,
        .minute = (uint8_t)mi,
        .second = (uint8_t)se,
    };
    if (t.year < 2000 || t.year > 2099 || d < 1 || d > days_in_month(t.year, t.month)) {
        return false;
    }
    t.weekday = zb_weekday(t.year, t.month, t.day);
    if (!zb_time_valid(&t)) {
        return false;
    }
    *out = t;
    return true;
}

static char *put2(char *p, unsigned v) {
    p[0] = (char)('0' + (v / 10u) % 10u);
    p[1] = (char)('0' + v % 10u);
    return p + 2;
}

bool zb_time_format(const zb_time_t *t, char *buf, size_t len) {
    if (len < 20) {
        return false;
    }
    char *p = buf;
    p = put2(p, t->year / 100u);
    p = put2(p, t->year % 100u);
    *p++ = '-';
    p = put2(p, t->month);
    *p++ = '-';
    p = put2(p, t->day);
    *p++ = ' ';
    p = put2(p, t->hour);
    *p++ = ':';
    p = put2(p, t->minute);
    *p++ = ':';
    p = put2(p, t->second);
    *p = '\0';
    return true;
}

const char *zb_rtc_status_name(zb_rtc_status_t status) {
    switch (status) {
    case ZB_RTC_OK:
        return "ok";
    case ZB_RTC_UNSET:
        return "unset";
    case ZB_RTC_INVALID:
        return "invalid";
    case ZB_RTC_IO_ERROR:
        return "io-error";
    case ZB_RTC_NOT_INITIALIZED:
        return "not-initialized";
    }
    return "unknown";
}

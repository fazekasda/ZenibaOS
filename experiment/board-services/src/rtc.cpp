// SPDX-License-Identifier: Apache-2.0
//
// RTC service. Reuses the vendor pimoroni::I2C bus wrapper and
// pimoroni::PCF85063A driver from the pinned pimoroni-pico sources (MIT) for
// bus and device setup. Register transfers go through zb_rtc_io with the
// SDK's timeout-bounded calls on the vendor bus object instead of the vendor
// get_datetime and set_datetime: both use the blocking calls, which wait
// forever if SCL is held low, and drop the I2C result, so a failed write
// looks like a successful one. get_datetime also masks the oscillator-stop
// flag.
#include "zb_rtc.h"

#include <new>

#include "common/pimoroni_i2c.hpp"
#include "hardware/gpio.h"
#include "hardware/i2c.h"
#include "hardware/timer.h"
#include "pcf85063a.hpp"
#include "pico/aon_timer.h"
#include "pico/time.h"
#include "zb_rtc_io.h"

namespace {

// Values from the vendor board header and powman module (tufty2350 v3.1.1).
constexpr uint PIN_SDA = 4;
constexpr uint PIN_SCL = 5;
constexpr uint PIN_POWER_EN = 41;
constexpr uint8_t RTC_ADDRESS = 0x51;
constexpr uint32_t I2C_BAUD = 400 * 1000;
constexpr uint32_t RAIL_SETTLE_MS = 10;
// A 9-byte transaction at 400 kHz takes about 230 us.
constexpr uint32_t I2C_TIMEOUT_US = 5000;

alignas(pimoroni::I2C) unsigned char i2c_storage[sizeof(pimoroni::I2C)];
alignas(pimoroni::PCF85063A) unsigned char rtc_storage[sizeof(pimoroni::PCF85063A)];
pimoroni::I2C *bus;
pimoroni::PCF85063A *rtc;
zb_rtc_stats_t stats;

int bus_write(void *ctx, const uint8_t *src, size_t len, bool nostop) {
    return i2c_write_timeout_us(static_cast<i2c_inst_t *>(ctx), RTC_ADDRESS, src, len, nostop,
                                I2C_TIMEOUT_US);
}

int bus_read(void *ctx, uint8_t *dst, size_t len) {
    return i2c_read_timeout_us(static_cast<i2c_inst_t *>(ctx), RTC_ADDRESS, dst, len, false,
                               I2C_TIMEOUT_US);
}

zb_rtc_bus_t sdk_bus() {
    return zb_rtc_bus_t{bus->get_i2c(), bus_write, bus_read};
}

bool aon_get(void *ctx, uint32_t *unix_s) {
    (void)ctx;
    if (!aon_timer_is_running()) {
        return false;
    }
    struct timespec ts;
    if (!aon_timer_get_time(&ts)) {
        return false;
    }
    *unix_s = (uint32_t)ts.tv_sec;
    return true;
}

bool aon_set(void *ctx, uint32_t unix_s) {
    (void)ctx;
    struct timespec ts = {};
    ts.tv_sec = (time_t)unix_s;
    // On RP2350 aon_timer_set_time stops and starts the POWMAN timer itself;
    // a stopped timer needs aon_timer_start.
    return aon_timer_is_running() ? aon_timer_set_time(&ts) : aon_timer_start(&ts);
}

zb_aon_t sdk_aon() {
    return zb_aon_t{nullptr, aon_get, aon_set};
}

}  // namespace

extern "C" zb_rtc_status_t zb_rtc_init(void) {
    if (!rtc) {
        // POWER_EN feeds the panel and the I2C devices.
        gpio_init(PIN_POWER_EN);
        gpio_set_dir(PIN_POWER_EN, GPIO_OUT);
        gpio_put(PIN_POWER_EN, 1);
        sleep_ms(RAIL_SETTLE_MS);
        bus = new (i2c_storage) pimoroni::I2C(PIN_SDA, PIN_SCL, I2C_BAUD);
        rtc = new (rtc_storage) pimoroni::PCF85063A(bus);
        rtc->init();
        // The wrapper discards the achieved rate. Setting it again returns it.
        stats.i2c_baud_hz = i2c_set_baudrate(bus->get_i2c(), I2C_BAUD);
    }
    zb_time_t t;
    return zb_rtc_read(&t);
}

extern "C" zb_rtc_status_t zb_rtc_read(zb_time_t *out) {
    if (!rtc) {
        return ZB_RTC_NOT_INITIALIZED;
    }
    zb_rtc_bus_t b = sdk_bus();
    uint32_t t0 = time_us_32();
    zb_rtc_status_t status = zb_rtc_bus_read(&b, out);
    uint32_t dt = time_us_32() - t0;
    stats.reads++;
    stats.last_read_us = dt;
    if (dt > stats.max_read_us) {
        stats.max_read_us = dt;
    }
    if (status == ZB_RTC_IO_ERROR || status == ZB_RTC_INVALID) {
        stats.errors++;
    }
    return status;
}

extern "C" zb_rtc_status_t zb_rtc_set(const zb_time_t *t) {
    if (!rtc) {
        return ZB_RTC_NOT_INITIALIZED;
    }
    zb_rtc_bus_t b = sdk_bus();
    zb_aon_t aon = sdk_aon();
    zb_rtc_status_t status = zb_rtc_bus_set_clocks(&b, &aon, t);
    stats.sets++;
    if (status != ZB_RTC_OK) {
        stats.set_errors++;
    }
    return status;
}

extern "C" zb_clock_sync_t zb_rtc_sync_clock(void) {
    if (!rtc) {
        return ZB_CLOCK_UNSET;
    }
    zb_rtc_bus_t b = sdk_bus();
    zb_aon_t aon = sdk_aon();
    return zb_rtc_sync_aon(&b, &aon);
}

extern "C" void zb_rtc_get_stats(zb_rtc_stats_t *out) {
    *out = stats;
}

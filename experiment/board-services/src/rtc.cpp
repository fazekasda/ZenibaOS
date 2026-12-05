// SPDX-License-Identifier: Apache-2.0
//
// RTC service. Reuses the vendor pimoroni::I2C bus wrapper and
// pimoroni::PCF85063A driver from the pinned pimoroni-pico sources (MIT).
// Reads go through the bus wrapper's error-reporting calls instead of
// PCF85063A::get_datetime, which drops I2C errors and masks the
// oscillator-stop flag. Writes use PCF85063A::set_datetime, which clears it.
#include "zb_rtc.h"

#include <new>

#include "common/pimoroni_i2c.hpp"
#include "hardware/gpio.h"
#include "hardware/i2c.h"
#include "hardware/timer.h"
#include "pcf85063a.hpp"
#include "pico/time.h"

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

zb_rtc_status_t read_registers(uint8_t regs[ZB_RTC_TIME_REGS]) {
    uint8_t reg = ZB_RTC_REG_SECONDS;
    // The SDK timeout variants bound a stuck bus; the vendor wrapper uses the
    // blocking ones, which wait forever if SCL is held low.
    i2c_inst_t *inst = bus->get_i2c();
    int rc = i2c_write_timeout_us(inst, RTC_ADDRESS, &reg, 1, true, I2C_TIMEOUT_US);
    if (rc != 1) {
        return ZB_RTC_IO_ERROR;
    }
    rc = i2c_read_timeout_us(inst, RTC_ADDRESS, regs, ZB_RTC_TIME_REGS, false, I2C_TIMEOUT_US);
    return rc == (int)ZB_RTC_TIME_REGS ? ZB_RTC_OK : ZB_RTC_IO_ERROR;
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
    uint8_t regs[ZB_RTC_TIME_REGS];
    uint32_t t0 = time_us_32();
    zb_rtc_status_t status = read_registers(regs);
    uint32_t dt = time_us_32() - t0;
    stats.reads++;
    stats.last_read_us = dt;
    if (dt > stats.max_read_us) {
        stats.max_read_us = dt;
    }
    if (status == ZB_RTC_OK) {
        status = zb_rtc_decode(regs, out);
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
    if (!zb_time_valid(t)) {
        return ZB_RTC_INVALID;
    }
    datetime_t dt = {};
    dt.year = (int16_t)t->year;
    dt.month = (int8_t)t->month;
    dt.day = (int8_t)t->day;
    dt.dotw = (int8_t)t->weekday;
    dt.hour = (int8_t)t->hour;
    dt.min = (int8_t)t->minute;
    dt.sec = (int8_t)t->second;
    rtc->set_datetime(&dt);
    // set_datetime drops I2C errors. Read back so a failed write surfaces as
    // IO_ERROR, or as UNSET if the oscillator-stop flag did not clear.
    zb_time_t check;
    return zb_rtc_read(&check);
}

extern "C" void zb_rtc_get_stats(zb_rtc_stats_t *out) {
    *out = stats;
}

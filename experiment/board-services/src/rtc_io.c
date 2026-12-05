// SPDX-License-Identifier: Apache-2.0
#include "zb_rtc_io.h"

zb_rtc_status_t zb_rtc_bus_read(const zb_rtc_bus_t *bus, zb_time_t *out) {
    const uint8_t reg = ZB_RTC_REG_SECONDS;
    if (bus->write(bus->ctx, &reg, 1, true) != 1) {
        return ZB_RTC_IO_ERROR;
    }
    uint8_t regs[ZB_RTC_TIME_REGS];
    if (bus->read(bus->ctx, regs, ZB_RTC_TIME_REGS) != (int)ZB_RTC_TIME_REGS) {
        return ZB_RTC_IO_ERROR;
    }
    return zb_rtc_decode(regs, out);
}

zb_rtc_status_t zb_rtc_bus_set(const zb_rtc_bus_t *bus, const zb_time_t *t) {
    if (!zb_time_valid(t)) {
        return ZB_RTC_INVALID;
    }
    uint8_t frame[1u + ZB_RTC_TIME_REGS];
    frame[0] = ZB_RTC_REG_SECONDS;
    zb_rtc_encode(t, frame + 1);
    if (bus->write(bus->ctx, frame, sizeof frame, false) != (int)sizeof frame) {
        // Do not read back: the old time may still be valid and would hide
        // the failed write.
        return ZB_RTC_IO_ERROR;
    }
    zb_time_t check;
    zb_rtc_status_t status = zb_rtc_bus_read(bus, &check);
    if (status != ZB_RTC_OK) {
        return status;
    }
    uint32_t want = zb_time_to_seconds(t);
    uint32_t got = zb_time_to_seconds(&check);
    if (got < want || got - want > ZB_RTC_VERIFY_SLACK_S) {
        return ZB_RTC_IO_ERROR;
    }
    return ZB_RTC_OK;
}

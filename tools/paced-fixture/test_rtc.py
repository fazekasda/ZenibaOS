# SPDX-License-Identifier: Apache-2.0
"""Host checks for the Tufty clock snippets printed by `fixture.py rtc`.

The snippets are MicroPython. These tests run them under CPython against a
simulated badge whose `machine.RTC`, I2C and PCF85063A follow the pinned
sources: pimoroni/micropython 41d1e00 (`ports/rp2/machine_rtc.c`) and
pimoroni-pico f5ad524 (`drivers/pcf85063a`, `micropython/modules/pcf85063a`).
They do not replace a run on a retail badge.
"""

from __future__ import annotations

import builtins
import calendar
import contextlib
import io
import time
import types
import unittest

import fixture


def utc(stamp: str) -> time.struct_time:
    return time.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")


def bcd(value: int) -> int:
    return (value >> 4) * 10 + (value & 0x0F)


class FakeBadge:
    """Stand-ins for the MicroPython `machine` and `time` modules.

    `aon` is the RP2350 AON timer in Unix seconds. `regs` is the PCF85063A
    register file. Reset defaults match a badge after power loss: the AON
    timer at 2021-01-01 (main.c) and the PCF85063A with its oscillator-stop
    flag set.
    """

    def __init__(self, aon=None, pcf=None, control_1=0x00, tick_after_write=0,
                 drop_pcf_writes=False, aon_ignores_set=False):  # fmt: skip
        self.aon = calendar.timegm(utc("2021-01-01T00:00:00Z")) if aon is None else aon
        self.regs = bytearray(0x12)
        self.regs[0x00] = control_1
        self.regs[0x04:0x0B] = bytes([0x80, 0x00, 0x00, 0x01, 0x05, 0x01, 0x21]) if pcf is None else pcf
        self.tick_after_write = tick_after_write
        self.drop_pcf_writes = drop_pcf_writes
        self.aon_ignores_set = aon_ignores_set
        self.pins = {}

    # PCF85063A time keeping, as raw registers.
    def pcf_time(self) -> int:
        r = self.regs[0x04:0x0B]
        return calendar.timegm((2000 + bcd(r[6]), bcd(r[5] & 0x1F), bcd(r[3] & 0x3F), bcd(r[2] & 0x3F),
                                bcd(r[1] & 0x7F), bcd(r[0] & 0x7F), 0, 0, 0))  # fmt: skip

    def tick(self, seconds: int) -> None:
        self.aon += seconds
        os_flag = self.regs[0x04] & 0x80
        self.regs[0x04:0x0B] = fixture.rtc_registers(time.gmtime(self.pcf_time() + seconds))
        self.regs[0x04] |= os_flag

    def modules(self) -> dict:
        badge = self

        class Pin:
            OUT = 1

            def __init__(self, number, mode=None, value=None):
                badge.pins[number] = value

        class I2C:
            def __init__(self, bus, sda=None, scl=None, freq=None):
                if badge.pins.get(41) != 1:
                    raise OSError("POWER_EN low: RTC not powered")

            def readfrom_mem(self, address, register, count):
                assert address == 0x51
                return bytes(badge.regs[register:register + count])

            def writeto_mem(self, address, register, data):
                assert address == 0x51
                if not badge.drop_pcf_writes:
                    badge.regs[register:register + len(data)] = data
                if badge.tick_after_write:
                    badge.tick(badge.tick_after_write)

        class RTC:
            # machine_rtc.c: 8-tuple, weekday Monday = 0 on read, ignored on write.
            def datetime(self, value=None):
                if value is None:
                    t = time.gmtime(badge.aon)
                    return (t.tm_year, t.tm_mon, t.tm_mday, t.tm_wday, t.tm_hour, t.tm_min, t.tm_sec, 0)
                if len(value) != 8:
                    raise ValueError("requested length 8")
                y, mo, d, _weekday, h, mi, s, _sub = value
                if not badge.aon_ignores_set:
                    badge.aon = calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0))
                return None

        machine = types.ModuleType("machine")
        machine.Pin, machine.I2C, machine.RTC = Pin, I2C, RTC
        mp_time = types.ModuleType("time")
        mp_time.sleep_ms = lambda ms: None
        return {"machine": machine, "time": mp_time}

    def run(self, source: str) -> str:
        fakes = self.modules()
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            return fakes[name] if name in fakes else real_import(name, *args, **kwargs)

        env_builtins = dict(vars(builtins))
        env_builtins["__import__"] = fake_import
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            exec(compile(source, "snippet", "exec"), {"__builtins__": env_builtins})
        return out.getvalue()


class RtcConventionTest(unittest.TestCase):
    def test_registers_are_bcd_utc(self):
        # Saturday is weekday 6 on the PCF85063A (Sunday = 0).
        self.assertEqual(fixture.rtc_registers(utc("2026-12-05T13:07:09Z")),
                         bytes([0x09, 0x07, 0x13, 0x05, 0x06, 0x12, 0x26]))  # fmt: skip
        self.assertEqual(fixture.rtc_registers(utc("2030-01-06T23:59:59Z")),
                         bytes([0x59, 0x59, 0x23, 0x06, 0x00, 0x01, 0x30]))  # fmt: skip
        with self.assertRaises(ValueError):
            fixture.rtc_registers(utc("2100-01-01T00:00:00Z"))

    def test_machine_rtc_tuple_order_and_weekday(self):
        # machine.RTC: (year, month, day, weekday Monday = 0, hour, minute, second, subsecond).
        self.assertEqual(fixture.machine_rtc_tuple(utc("2026-12-05T13:07:09Z")), (2026, 12, 5, 5, 13, 7, 9, 0))
        self.assertEqual(fixture.machine_rtc_tuple(utc("2030-01-06T23:59:59Z")), (2030, 1, 6, 6, 23, 59, 59, 0))
        with self.assertRaises(ValueError):
            fixture.machine_rtc_tuple(utc("1999-12-31T23:59:59Z"))

    def test_weekday_matches_pimoroni_driver(self):
        # pcf85063a.cpp converts the register with (dotw + 6) % 7 on read and
        # (weekday + 1) % 7 on write, so stock code sees Monday = 0.
        start = calendar.timegm(utc("2026-12-01T12:00:00Z"))
        for day in range(14):
            when = time.gmtime(start + day * 86400)
            register = fixture.rtc_registers(when)[4]
            self.assertEqual((register + 6) % 7, when.tm_wday)
            self.assertEqual((when.tm_wday + 1) % 7, register)

    def test_snippet_calendar_helpers_match_python(self):
        helpers = {}
        source = fixture._RTC_PRELUDE.split("def _days", 1)[1]
        exec("def _days" + source.split("def _clocks", 1)[0], helpers)
        reference = calendar.timegm(utc("2000-01-01T00:00:00Z")) - helpers["_secs"]((2000, 1, 1, 0, 0, 0))
        for stamp in range(calendar.timegm(utc("2000-01-01T00:00:00Z")),
                           calendar.timegm(utc("2099-12-31T00:00:00Z")), 86400 * 37 + 3601):  # fmt: skip
            t = time.gmtime(stamp)
            fields = (t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec)
            self.assertEqual(helpers["_secs"](fields) + reference, stamp)
            self.assertEqual(helpers["_wday"](fields), t.tm_wday)


class RtcSnippetTest(unittest.TestCase):
    TARGET = "2026-12-05T13:07:09Z"

    def test_sets_and_verifies_both_clocks(self):
        badge = FakeBadge()
        out = badge.run(fixture.rtc_snippet(utc(self.TARGET)))
        self.assertEqual(out, f"RTC_OK machine.RTC={self.TARGET} PCF85063A={self.TARGET}\n")
        self.assertEqual(badge.aon, calendar.timegm(utc(self.TARGET)))
        self.assertEqual(bytes(badge.regs[0x04:0x0B]), fixture.rtc_registers(utc(self.TARGET)))
        self.assertEqual(badge.regs[0x04] & 0x80, 0, "oscillator-stop flag must be cleared")
        self.assertEqual(badge.pins[41], 1)

    def test_tolerates_rollover_between_write_and_readback(self):
        badge = FakeBadge(tick_after_write=1)
        out = badge.run(fixture.rtc_snippet(utc("2026-12-31T23:59:59Z")))
        self.assertTrue(out.startswith("RTC_OK machine.RTC=2027-01-01T00:00:00Z PCF85063A=2027-01-01T00:00:00Z"), out)
        # Friday 2027-01-01 is register weekday 5.
        self.assertEqual(badge.regs[0x08], 5)

    def test_lost_pcf_write_fails(self):
        badge = FakeBadge(drop_pcf_writes=True)
        with self.assertRaisesRegex(RuntimeError, r"RTC_FAIL .*oscillator-stop.*PCF85063A reads 2021-01-01"):
            badge.run(fixture.rtc_snippet(utc(self.TARGET)))

    def test_unset_internal_clock_fails(self):
        badge = FakeBadge(aon_ignores_set=True)
        with self.assertRaisesRegex(RuntimeError, r"RTC_FAIL machine.RTC reads 2021-01-01.*clocks disagree"):
            badge.run(fixture.rtc_snippet(utc(self.TARGET)))

    def test_wrong_pcf_weekday_fails(self):
        badge = FakeBadge()
        real_run = badge.modules

        def modules_with_bad_weekday():
            mods = real_run()
            write = mods["machine"].I2C.writeto_mem

            def writeto_mem(self, address, register, data):
                data = bytearray(data)
                data[4] = (data[4] + 1) % 7  # Monday = 0 written as if Sunday = 0
                write(self, address, register, bytes(data))

            mods["machine"].I2C.writeto_mem = writeto_mem
            return mods

        badge.modules = modules_with_bad_weekday
        with self.assertRaisesRegex(RuntimeError, r"RTC_FAIL PCF85063A weekday 0, expected 6"):
            badge.run(fixture.rtc_snippet(utc(self.TARGET)))

    def test_stopped_or_12_hour_chip_is_left_alone(self):
        for control in (0x20, 0x02):
            with self.subTest(control_1=control):
                badge = FakeBadge(control_1=control)
                before = (badge.aon, bytes(badge.regs))
                with self.assertRaisesRegex(RuntimeError, "RTC_FAIL PCF85063A control_1"):
                    badge.run(fixture.rtc_snippet(utc(self.TARGET)))
                self.assertEqual((badge.aon, bytes(badge.regs)), before)

    def test_cli_prints_set_and_check_snippets(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(fixture.main(["rtc", "--at", self.TARGET]), 0)
        self.assertEqual(out.getvalue(), fixture.rtc_snippet(utc(self.TARGET)))
        self.assertIn("RTC().datetime((2026, 12, 5, 5, 13, 7, 9, 0))", out.getvalue())
        self.assertIn("i2c.writeto_mem(0x51, 0x04, bytes([0x09, 0x07, 0x13, 0x05, 0x06, 0x12, 0x26]))", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(fixture.main(["rtc", "--check"]), 0)
        self.assertEqual(out.getvalue(), fixture.rtc_check_snippet())


class RtcStateTest(unittest.TestCase):
    NOW = calendar.timegm(utc("2026-12-05T13:07:09Z"))

    def state(self, badge: FakeBadge, host_time: float) -> dict:
        before = (badge.aon, bytes(badge.regs))
        line = badge.run(fixture.rtc_check_snippet())
        self.assertEqual((badge.aon, bytes(badge.regs)), before, "check snippet must not write")
        self.assertTrue(line.startswith("RTC_STATE {"), line)
        return fixture.parse_rtc_state(line, host_time)

    def test_synced_clocks_are_trusted(self):
        badge = FakeBadge(aon=self.NOW, pcf=fixture.rtc_registers(time.gmtime(self.NOW - 2)))
        state = self.state(badge, self.NOW + 0.4)
        self.assertEqual(state["machine_rtc"], "2026-12-05T13:07:09Z")
        self.assertEqual(state["pcf85063a"], "2026-12-05T13:07:07Z")
        self.assertEqual(state["skew_s"], 2)
        self.assertEqual(state["machine_rtc_offset_s"], -0.4)
        self.assertEqual(state["pcf85063a_offset_s"], -2.4)
        self.assertTrue(state["trusted"])

    def test_hard_reset_without_sync_is_not_trusted(self):
        # After a hard reset the AON timer restarts at 2021-01-01 until stock
        # boot code copies the PCF85063A into it.
        badge = FakeBadge(pcf=fixture.rtc_registers(time.gmtime(self.NOW)))
        state = self.state(badge, self.NOW)
        self.assertEqual(state["machine_rtc"], "2021-01-01T00:00:00Z")
        self.assertFalse(state["trusted"])

    def test_oscillator_stop_or_stopped_chip_is_not_trusted(self):
        regs = bytearray(fixture.rtc_registers(time.gmtime(self.NOW)))
        regs[0] |= 0x80
        state = self.state(FakeBadge(aon=self.NOW, pcf=bytes(regs)), self.NOW)
        self.assertEqual(state["os_flag"], 1)
        self.assertFalse(state["trusted"])
        state = self.state(FakeBadge(aon=self.NOW, pcf=fixture.rtc_registers(time.gmtime(self.NOW)), control_1=0x20),
                           self.NOW)  # fmt: skip
        self.assertTrue(state["stopped"])
        self.assertFalse(state["trusted"])

    def test_cli_exit_code(self):
        now = int(time.time())
        good = FakeBadge(aon=now, pcf=fixture.rtc_registers(time.gmtime(now))).run(fixture.rtc_check_snippet())
        bad = FakeBadge().run(fixture.rtc_check_snippet())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fixture.main(["rtc-state", good]), 0)
            self.assertEqual(fixture.main(["rtc-state", bad]), 1)
        with self.assertRaises(ValueError):
            fixture.parse_rtc_state("no state here")


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: Apache-2.0
"""The on-badge snippets compile, and their parsers accept only complete
runs that show what they claim."""

import calendar
import contextlib
import io
import sys
import threading
import time
import types
import unittest
from unittest import mock

import badgecode as bc

IPC = (2, 1, 20, 19, 18, 18, 0, 1, 1, 0, 0, 0, 0, 4, 6, 40)
IPC_BEFORE = IPC[:8] + (0,) + IPC[9:]  # no request refused yet


def ipc_line(tag, out, queued, phase, ipc=IPC):
    return "IPCBENCH %s out=%d queued=%d phase=%d ipc=%r free=8000000 alloc=70000" % (tag, out, queued, phase, ipc)


def ipc_run():
    """The console of a good S01 run."""
    return [
        "OK",
        "ZenibaOS: foreground ipcfg launched as instance 1",
        "IPCFG end rid=1 status=0 value={'n': 1} out=3 t=100",
        ipc_line("answering", 4, 0, 2, IPC_BEFORE),
        "IPCBENCH stopping gen=1 out=4",
        "IPCFG end rid=5 status=-5 value=None out=3 t=200",
        "IPCFG end rid=6 status=-5 value=None out=2 t=200",
        "IPCFG refused status=-1 out=0",
        ipc_line("stopped", 0, 0, 2),
        "IPCBENCH relaunched ok=1 gen=2",
        "IPCFG end rid=9 status=0 value={'n': 1} out=3 t=300",
        ipc_line("restarted", 4, 0, 2),
        "IPCBENCH press HOME",
        ipc_line("held", 4, 0, 3),
        ipc_line("waited", 4, 4, 3),
        "IPCBENCH resume ok=1",
        "IPCFG end rid=20 status=0 value={} out=3 t=400",
        "IPCFG end rid=21 status=0 value={} out=2 t=400",
        "IPCFG end rid=22 status=0 value={} out=1 t=400",
        "IPCFG end rid=23 status=0 value={} out=0 t=400",
        ipc_line("resumed", 4, 0, 2),
        "IPCBENCH done",
    ]


class CompileTest(unittest.TestCase):
    def test_every_snippet_compiles(self):
        for name, code in (("irqtest", bc.irqtest_code()), ("clocks", bc.CLOCKS), ("padtap", bc.PADTAP), ("s02", bc.s02_code()), ("ipc", bc.IPCBENCH),
                           ("held", bc.held_code(3)), ("hometime", bc.hometime_code(5)),
                           ("downtime", bc.downtime_code(7))):
            compile(code, name, "exec")
            self.assertNotIn("%%", code, name)
            self.assertNotRegex(code, r"\bf['\"]", name)


class FakeBadgePins:
    """The modules irqtest_code() imports, with a tap scripted in time."""

    def __init__(self, down_us, up_us, latched):
        self.now = 0
        self.down, self.up, self.latched = down_us, up_us, latched
        self.delivered = False
        fake = self

        class Mem:
            def __getitem__(self, addr):
                assert addr == 0xd0000004
                pressed = fake.down <= fake.now < fake.up
                return 0 if pressed else 1 << 7

        def ticks_us():
            fake.now += 1000
            return fake.now

        self.time = types.SimpleNamespace(
            ticks_us=ticks_us, ticks_ms=lambda: ticks_us() // 1000, ticks_diff=lambda a, b: a - b,
            sleep_ms=lambda n: None)
        self.machine = types.SimpleNamespace(mem32=Mem())
        self.board = types.SimpleNamespace(
            WIDTH=160, HEIGHT=120, poll=self.poll, stats=self.stats, fill=lambda *a: None, text=lambda *a: None,
            present=lambda: 0)

    def poll(self):
        if self.now > self.up and self.latched and not self.delivered:
            self.delivered = True
            return (0x10, 0x10, 0, self.down, self.now, 0, 0)
        return None

    def stats(self):
        return {"presses": 3 + self.delivered, "resyncs": 1, "lost_taps": 0}


def run_irqtest(pins, wait_s=2):
    out = io.StringIO()
    mods = {"_zeniba_board": pins.board, "time": pins.time, "machine": pins.machine}
    with mock.patch.dict(sys.modules, mods), contextlib.redirect_stdout(out):
        exec(compile(bc.irqtest_code(wait_s), "irqtest", "exec"), {})
    return out.getvalue().splitlines()


class IrqTest(unittest.TestCase):
    def test_a_latched_tap_passes(self):
        got = bc.parse_irqtest(run_irqtest(FakeBadgePins(200000, 280000, True)))
        self.assertTrue(got["ok"], got)
        self.assertEqual((got["presses"], got["lost"]), (1, 0))
        self.assertAlmostEqual(got["tap_ms"], 80, delta=3)

    def test_a_tap_the_interrupt_missed_fails(self):
        got = bc.parse_irqtest(run_irqtest(FakeBadgePins(200000, 280000, False)))
        self.assertEqual((got["ok"], got["presses"], got["events"]), (False, 0, []))

    def test_no_tap_fails(self):
        got = bc.parse_irqtest(run_irqtest(FakeBadgePins(10 ** 9, 10 ** 9 + 1, True)))
        self.assertEqual((got["ok"], got["tap_ms"]), (False, None))

    def test_a_cut_run_is_an_error(self):
        lines = run_irqtest(FakeBadgePins(200000, 280000, True))
        with self.assertRaises(ValueError):
            bc.parse_irqtest(lines[:-1])


class S02Test(unittest.TestCase):
    def test_the_first_bytes_arrive_before_the_bench_goes_on(self):
        seen = []

        class Transfer:
            ended = False
            received = 0

        class Net:
            polls = 0

            def open(self, path):
                self.last = Transfer()
                return self.last

            def poll(self):
                self.polls += 1
                if self.polls == 5:
                    self.last.received = 512

        class Alloc:
            stop = done = False
            loops = 0

            def run(self):
                self.loops = 1

        def main(net, net_config, alloc, thread, core1_start_ms, long_bytes, pump_ms):
            self.assertEqual((core1_start_ms, long_bytes), (0, 999))
            thread.start_new_thread(alloc.run, ())
            seen.append(net.open("/manifest?size=1").received)
            seen.append(alloc.loops)
            seen.append(net.open("/paced/x").received)
            seen.append(alloc.loops)
            seen.append((net.polls, net_config))

        s02 = types.SimpleNamespace(load_net=lambda: (Net(), {"size": 7}), main=main, Alloc=Alloc)
        clock = types.SimpleNamespace(sleep_ms=lambda n: time.sleep(n / 1000))
        core1 = types.SimpleNamespace(
            start_new_thread=lambda fn, args: threading.Thread(target=fn, args=args, daemon=True).start())
        with mock.patch.dict(sys.modules, {"zeniba_s02": s02, "time": clock, "_thread": core1}), contextlib.redirect_stdout(io.StringIO()):
            exec(compile(bc.s02_code(5, 30, 999), "s02", "exec"), {})
        self.assertEqual(seen, [0, 0, 512, 1, (5, {"size": 5, "interval_ms": 30})])


class PadTapTest(unittest.TestCase):
    GOOD = "PADTAP inits=2 inte=12 backlight=1 taps=10 seen=10 presses=10 lost=0"

    def test_verdict(self):
        self.assertTrue(bc.parse_padtap([self.GOOD])["ok"])
        for bad in (self.GOOD.replace("inte=12", "inte=0"), self.GOOD.replace("seen=10", "seen=9"),
                    self.GOOD.replace("lost=0", "lost=1"), self.GOOD.replace("backlight=1", "backlight=0")):
            self.assertFalse(bc.parse_padtap([bad])["ok"], bad)
        with self.assertRaises(ValueError):
            bc.parse_padtap(["Traceback"])


class ClocksTest(unittest.TestCase):
    HOST = calendar.timegm((2026, 12, 11, 8, 0, 0, 0, 0, 0))

    def test_both_clocks(self):
        got = bc.parse_clocks(["CLOCKS sync=copied-from-pcf85063a status=0", "CLOCKS aon=(2026, 12, 11, 8, 0, 2)",
                               "CLOCKS rtc=(2026, 12, 11, 8, 0, 1)"], self.HOST)
        self.assertEqual((got["sync"], got["status"], got["aon_minus_rtc_s"], got["rtc_offset_s"]),
                         ("copied-from-pcf85063a", 0, 1, 1.0))
        self.assertEqual(got["aon"], "2026-12-11 08:00:02")

    def test_a_timer_at_2021_shows(self):
        got = bc.parse_clocks(["CLOCKS sync=unset status=0", "CLOCKS aon=(2021, 1, 1, 0, 3, 0)",
                               "CLOCKS rtc=(2026, 12, 11, 8, 0, 0)"], self.HOST)
        self.assertLess(got["aon_minus_rtc_s"], -1000000)

    def test_incomplete(self):
        with self.assertRaises(ValueError):
            bc.parse_clocks(["CLOCKS sync=kept status=0"], self.HOST)


class IpcTest(unittest.TestCase):
    def failed(self, lines):
        got = bc.parse_ipcbench(lines)
        self.assertFalse(got["ok"])
        return [k for k, ok in got["checks"].items() if not ok]

    def test_a_good_run(self):
        got = bc.parse_ipcbench(ipc_run())
        self.assertTrue(got["ok"], got["checks"])
        self.assertEqual(got["after_stop"], [-5, -5, -1])
        self.assertEqual(got["stages"]["resumed"]["ipc"]["records_max"], 6)

    def test_an_unfinished_run_is_an_error(self):
        for lines in (ipc_run()[:-1], [x for x in ipc_run() if " held " not in x]):
            with self.assertRaises(ValueError):
                bc.parse_ipcbench(lines)

    def test_no_peer_gone(self):
        self.assertEqual(self.failed([x for x in ipc_run() if "status=-5" not in x]),
                         ["PEER_GONE for each parked request"])

    def test_uncounted_refusals(self):
        lines = [ipc_line("restarted", 4, 0, 2, IPC_BEFORE) if "IPCBENCH restarted" in x else x for x in ipc_run()]
        self.assertEqual(self.failed(lines), ["each MISSING counted once (HF9)"])

    def test_an_answer_after_the_stop(self):
        lines = ipc_run()
        lines.insert(lines.index("IPCBENCH stopping gen=1 out=4") + 1, "IPCFG end rid=4 status=0 value={} out=3 t=1")
        self.assertIn("PEER_GONE for each parked request", self.failed(lines))

    def test_an_ending_while_held(self):
        lines = ipc_run()
        lines.insert(lines.index(ipc_line("waited", 4, 4, 3)), "IPCFG end rid=20 status=0 value={} out=3 t=390")
        self.assertEqual(self.failed(lines), ["no ending while held"])

    def test_fewer_than_four_endings_after_the_resume(self):
        self.assertEqual(self.failed([x for x in ipc_run() if "rid=23" not in x]), ["four endings after the resume"])

    def test_too_many_records(self):
        many = IPC[:14] + (9,) + IPC[15:]
        lines = [ipc_line("resumed", 4, 0, 2, many) if "IPCBENCH resumed" in x else x for x in ipc_run()]
        self.assertEqual(self.failed(lines), ["records_max at most 8"])


class HeldTest(unittest.TestCase):
    LINES = ["HELD i=-1 ms=20000 phase=2 queued=0 free=8000 alloc=900",
             "HELD i=0 ms=5 phase=3 queued=0 free=7900 alloc=1000",
             "HELD i=1 ms=60010 phase=3 queued=1 free=7890 alloc=1010",
             "HELD i=2 ms=120005 phase=3 queued=1 free=7880 alloc=1020",
             "HELD resume ok=1",
             "HELD i=3 ms=125000 phase=2 queued=0 free=7900 alloc=1000", "HELD done"]

    def test_growth(self):
        got = bc.parse_held(self.LINES)
        self.assertEqual((got["minutes"], got["alloc_growth"], got["growth_per_min"], got["queued_max"],
                          got["resumed"]), (2.0, 20, 10, 1, True))

    def test_unbounded_growth(self):
        self.assertTrue(bc.parse_held(self.LINES)["bounded"])

        def held(allocs):
            return (["HELD i=%d ms=%d phase=3 queued=0 free=0 alloc=%d" % (i, i * 60000 + 5, a)
                     for i, a in enumerate(allocs)]
                    + ["HELD i=%d ms=1 phase=2 queued=0 free=0 alloc=1000" % len(allocs), "HELD done"])

        big = 1001 + bc.HELD_GROWTH_MAX
        for allocs, bounded in (([1000] * 8, True), ([1000, 1000, 1000, big, big, big], False),
                                ([1000 * i for i in range(1, 30)], False),
                                # One sample inside a fetch, at either end.
                                ([1000] * 7 + [big], True), ([big] + [1000] * 7, True),
                                ([big, 1000, 1000, big, big, big], False)):
            self.assertEqual(bc.parse_held(held(allocs))["bounded"], bounded, allocs)

    def test_not_held_or_cut(self):
        for lines in (self.LINES[:-1], [x.replace("phase=3", "phase=2") for x in self.LINES]):
            with self.assertRaises(ValueError):
                bc.parse_held(lines)


class HomeTimeTest(unittest.TestCase):
    def test_spread(self):
        lines = ["HOMETIME i=%d mode=launcher drawn_us=%d sent_us=%d" % (i, 30000 + i * 1000, 40000 + i * 1000)
                 for i in range(5)] + ["HOMETIME done"]
        got = bc.parse_hometime(lines)
        self.assertEqual(got["drawn"], {"min_ms": 30.0, "median_ms": 32.0, "max_ms": 34.0})
        self.assertEqual(got["presses"], 5)
        with self.assertRaises(ValueError):
            bc.parse_hometime(lines[:-1])
        with self.assertRaises(ValueError):
            bc.parse_hometime([x.replace("launcher", "app") for x in lines])


class DownTimeTest(unittest.TestCase):
    def run_lines(self, moved=None, presses=20, lost=0):
        rows = ["DOWNTIME i=%d moved=%d drawn_us=%d sent_us=%d" % (i, (moved or {}).get(i, 1), 10000 + i * 1000,
                                                                  18000 + i * 1000) for i in range(20)]
        return rows + ["DOWNTIME end presses=%d lost_taps=%d resyncs=0" % (presses, lost), "DOWNTIME done"]

    def test_a_good_run(self):
        got = bc.parse_downtime(self.run_lines())
        self.assertTrue(got["ok"])
        self.assertEqual(got["drawn"], {"min_ms": 10.0, "median_ms": 20.0, "p95_ms": 29.0, "max_ms": 29.0})

    def test_a_lost_press(self):
        for lines in (self.run_lines(moved={7: 0}), self.run_lines(moved={7: 2}), self.run_lines(presses=19),
                      self.run_lines(lost=1)):
            self.assertFalse(bc.parse_downtime(lines)["ok"])

    def test_a_press_without_a_time_is_not_good(self):
        lines = [x.replace("drawn_us=17000", "drawn_us=-1") for x in self.run_lines()]
        self.assertFalse(bc.parse_downtime(lines)["ok"])

    def test_a_lost_press_stays_out_of_the_times(self):
        lines = self.run_lines(moved={0: 0})
        self.assertEqual(bc.parse_downtime(lines)["drawn"]["min_ms"], 11.0)

    def test_an_unfinished_run_is_an_error(self):
        with self.assertRaises(ValueError):
            bc.parse_downtime(self.run_lines()[:-1])


if __name__ == "__main__":
    unittest.main()

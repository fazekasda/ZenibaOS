# SPDX-License-Identifier: Apache-2.0
"""The on-badge snippets compile, and their parsers accept only complete
runs that show what they claim."""

import calendar
import contextlib
import io
import re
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
                           ("downtime", bc.downtime_code(7)), ("rejoin", bc.rejoin_code(60))):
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
             "HELD i=3 ms=180005 phase=3 queued=0 free=7870 alloc=1030",
             "HELD i=4 ms=240005 phase=3 queued=1 free=7860 alloc=1040",
             "HELD i=5 ms=300005 phase=3 queued=0 free=7850 alloc=1050",
             "HELD i=6 ms=360005 phase=3 queued=1 free=7840 alloc=1060",
             "HELD resume ok=1",
             "HELD i=7 ms=365000 phase=2 queued=0 free=7900 alloc=1000", "HELD done"]

    @staticmethod
    def held(allocs):
        return (["HELD i=%d ms=%d phase=3 queued=0 free=0 alloc=%d" % (i, i * 60000 + 5, a)
                 for i, a in enumerate(allocs)]
                + ["HELD i=%d ms=1 phase=2 queued=0 free=0 alloc=1000" % len(allocs), "HELD done"])

    def test_growth(self):
        got = bc.parse_held(self.LINES)
        # The medians of 1000, 1010, 1020 and of 1040, 1050, 1060.
        self.assertEqual((got["minutes"], got["samples"], got["alloc_first_median"], got["alloc_last_median"],
                          got["alloc_growth"], got["growth_per_min"], got["queued_max"], got["resumed"]),
                         (6.0, 7, 1010, 1050, 40, 7, 1, True))
        self.assertEqual((got["alloc_first"], got["alloc_last"]), (1000, 1060))

    def test_unbounded_growth(self):
        self.assertTrue(bc.parse_held(self.LINES)["bounded"])
        big = 1001 + bc.HELD_GROWTH_MAX
        for allocs, bounded in (([1000] * 8, True), ([1000, 1000, 1000, big, big, big], False),
                                ([1000 * i for i in range(1, 30)], False),
                                # One sample inside a fetch, at either end.
                                ([1000] * 7 + [big], True), ([big] + [1000] * 7, True),
                                ([big, 1000, 1000, big, big, big], False)):
            self.assertEqual(bc.parse_held(self.held(allocs))["bounded"], bounded, allocs)

    def test_a_sample_inside_a_fetch_shows_in_the_raw_values(self):
        big = 1001 + bc.HELD_GROWTH_MAX
        got = bc.parse_held(self.held([big] + [1000] * 7))
        self.assertEqual((got["alloc_growth"], got["alloc_first"], got["alloc_last"], got["bounded"]),
                         (0, big, 1000, True))

    def test_fewer_than_six_held_samples(self):
        with self.assertRaisesRegex(ValueError, "5 held samples"):
            bc.parse_held(self.held([1000] * 5))
        self.assertEqual(bc.parse_held(self.held([1000] * 6))["samples"], 6)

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


class FakeShellBadge:
    """The modules rejoin_code() imports. The clock moves 10 ms per read;
    the link drops at 5 s and comes back at 12 s, and the worker starts a
    request at 15 s that ends OK at 16 s. The service retries a join at
    8 s and 11 s. With `svc` False the shell has no network service."""

    def __init__(self, svc=True):
        self.now = 0
        fake = self

        def ticks_ms():
            fake.now += 10
            return fake.now

        self.time = types.SimpleNamespace(ticks_ms=ticks_ms, ticks_add=lambda a, b: a + b,
                                          ticks_diff=lambda a, b: a - b)
        self.worker = types.SimpleNamespace(LATEST={"seq": 1, "status": 0}, STARTS=[0])

        class Shell:
            net_note = "up"

            def boot(self):
                self.svc = types.SimpleNamespace(stats={"joins": 1, "retries": 0}) if svc else None

            def step(self):
                t = fake.now
                if self.svc is not None:
                    retries = (t >= 8000) + (t >= 11000)
                    self.svc.stats.update(joins=1 + retries, retries=retries)
                self.net_note = "lost" if 5000 <= t < 12000 else "up"
                if t >= 15000 and len(fake.worker.STARTS) == 1:
                    fake.worker.STARTS.append(t)
                if t >= 16000 and fake.worker.LATEST["seq"] == 1:
                    fake.worker.LATEST = {"seq": 2, "status": 0}

        class WLAN:
            def __init__(self, iface):
                pass

            def status(self):
                return 3 if fake.now < 5000 or fake.now >= 11000 else -2

        self.modules = {
            "time": self.time, "gc": types.SimpleNamespace(),
            "zeniba_shell": types.SimpleNamespace(Shell=Shell),
            "_zeniba": types.SimpleNamespace(modules=lambda slot: {"worker": self.worker} if slot == 1 else None),
            "network": types.SimpleNamespace(WLAN=WLAN, STA_IF=0),
        }


def run_rejoin(total_s, svc=True):
    out = io.StringIO()
    fake = FakeShellBadge(svc)
    with mock.patch.dict(sys.modules, fake.modules), contextlib.redirect_stdout(out):
        exec(compile(bc.rejoin_code(total_s), "rejoin", "exec"), {})
    return out.getvalue().splitlines()


class RejoinTest(unittest.TestCase):
    T0 = 1000.0  # host time of the badge's ms=0
    OFF, ON = T0 + 30, T0 + 90

    @classmethod
    def row(cls, ms, note, starts, seq, status, wlan=3, joins=1, retries=0):
        # Each line reaches the host 20 ms after the badge printed it.
        return (cls.T0 + ms / 1000 + 0.02,
                "REJOIN ms=%d wlan=%d starts=%d seq=%r status=%r joins=%r retries=%r note=%r"
                % (ms, wlan, starts, seq, status, joins, retries, note))

    def good(self):
        return [
            (self.T0 - 0.5, "REJOIN start"),
            self.row(0, "up", 1, 1, 0),  # a good request before the outage
            self.row(40000, "lost", 1, 1, 0, wlan=-1),
            self.row(50000, "lost", 2, 1, 0, wlan=-1),  # a request while the hotspot is off
            self.row(55000, "lost", 2, 2, 5, wlan=-1),
            self.row(100000, "joining", 2, 2, 5, wlan=1, joins=2, retries=1),
            self.row(120000, "up", 2, 2, 5, joins=2, retries=1),
            self.row(125000, "up", 3, 2, 5, joins=2, retries=1),
            self.row(140000, "up", 3, 3, 0, joins=2, retries=1),
            (self.T0 + 300, "REJOIN done"),
        ]

    def judge(self, lines):
        return bc.judge_rejoin(lines, self.OFF, self.ON)

    def test_a_good_run(self):
        got = self.judge(self.good())
        self.assertTrue(got["ok"], got)
        self.assertEqual((got["off_s"], got["up_after_on_s"], got["fetch_after_on_s"]), (60.0, 30.0, 50.0))
        self.assertEqual(got["notes"], ["lost", "joining", "up"])
        self.assertEqual(got["wlan"], [-1, 1, 3])
        self.assertEqual((got["starts"], got["last_status"], got["failed"]), (3, 0, []))
        self.assertEqual((got["joins"], got["retries"]), (2, 1))

    def test_joins_and_retries_do_not_change_the_verdict(self):
        for joins, retries in ((None, None), (9, 8)):
            lines = [(t, re.sub(r"joins=\S+ retries=\S+", "joins=%r retries=%r" % (joins, retries), x))
                     for t, x in self.good()]
            got = self.judge(lines)
            self.assertTrue(got["ok"], got)
            self.assertEqual((got["joins"], got["retries"]), (joins, retries))

    def test_the_link_never_up(self):
        lines = [(t, x.replace("note='up'", "note='failed'")) if t > self.ON else (t, x) for t, x in self.good()]
        got = self.judge(lines)
        self.assertFalse(got["ok"])
        self.assertIsNone(got["up_after_on_s"])
        self.assertIn("link up within 100 s", got["failed"])

    def test_the_link_up_too_late(self):
        lines = self.good()[:6] + [
            self.row(200000, "up", 2, 2, 5),  # 110 s after the hotspot came back
            self.row(205000, "up", 3, 2, 5),
            self.row(220000, "up", 3, 3, 0),
            (self.T0 + 300, "REJOIN done"),
        ]
        got = self.judge(lines)
        self.assertEqual((got["up_after_on_s"], got["fetch_after_on_s"]), (110.0, 130.0))
        self.assertEqual(got["failed"], ["link up within 100 s"])

    def test_the_link_up_but_no_good_request_after_it(self):
        got = self.judge([x for x in self.good() if "seq=3" not in x[1]])
        self.assertFalse(got["ok"])
        self.assertEqual((got["up_after_on_s"], got["fetch_after_on_s"]), (30.0, None))
        self.assertEqual(got["failed"], ["a request started after that ended OK within 150 s"])

    def test_a_request_started_before_the_link_was_up_does_not_count(self):
        lines = self.good()[:5] + [
            self.row(100000, "joining", 3, 2, 5, wlan=1),  # started before the link was up
            self.row(120000, "up", 3, 2, 5),
            self.row(130000, "up", 3, 3, 0),
            (self.T0 + 300, "REJOIN done"),
        ]
        got = self.judge(lines)
        self.assertFalse(got["ok"])
        self.assertIsNone(got["fetch_after_on_s"])

    def test_the_good_request_before_the_outage_does_not_count(self):
        got = self.judge([x for x in self.good() if "starts=3" not in x[1]])
        self.assertEqual(got["failed"], ["a request started after that ended OK within 150 s"])

    def test_a_link_that_never_dropped_proves_nothing(self):
        got = self.judge([(t, x.replace("note='lost'", "note='up'").replace("note='joining'", "note='up'"))
                          for t, x in self.good()])
        self.assertIn("the link left up while the hotspot was off", got["failed"])

    def test_a_traceback_fails(self):
        lines = self.good()
        lines.insert(-1, (self.T0 + 200, "Traceback (most recent call last):"))
        got = self.judge(lines)
        self.assertFalse(got["ok"])
        self.assertEqual(got["failed"], ["no traceback"])
        got = self.judge(self.good()[:3] + [(self.T0 + 50, "Traceback (most recent call last):")])
        self.assertFalse(got["ok"])

    def test_a_cut_run_is_an_error(self):
        with self.assertRaises(ValueError):
            self.judge(self.good()[:-1])

    def test_a_boot_with_the_hotspot_off(self):
        # Sub-run C: the hotspot went off before the soft reset, so the
        # link was never up before it came back.
        lines = [(self.T0 - 0.5, "REJOIN start"), self.row(0, "joining", 0, None, None, wlan=1),
                 self.row(30000, "failed", 0, None, None, wlan=-2),
                 self.row(120000, "up", 0, None, None), self.row(121000, "up", 1, None, None),
                 self.row(140000, "up", 1, 1, 0), (self.T0 + 300, "REJOIN done")]
        got = bc.judge_rejoin(lines, self.T0 - 5, self.T0 + 80)
        self.assertTrue(got["ok"], got)
        self.assertEqual((got["up_after_on_s"], got["fetch_after_on_s"], got["notes"]),
                         (40.0, 60.0, ["joining", "failed", "up"]))

    def test_the_snippet_prints_changes_and_a_heartbeat(self):
        lines = run_rejoin(30)
        self.assertEqual((lines[1], lines[-1]), ("REJOIN start", "REJOIN done"))
        rows = [x for x in lines if x.startswith("REJOIN ms=")]
        # Changes at 5 s (radio, then link), 8 s (a retry), 11 s (radio and a
        # retry), 12 s, 15 s, 16 s, and a heartbeat every 10 s where nothing
        # changed.
        self.assertLess(len(rows), 15, rows)
        self.assertRegex(rows[0], r"^REJOIN ms=\d+ wlan=3 starts=1 seq=1 status=0 joins=1 retries=0 note='up'$")
        self.assertTrue(any("note='lost'" in x for x in rows))
        got = bc.judge_rejoin([(1000 + int(x.split()[1][3:]) / 1000, x) if x.startswith("REJOIN ms=")
                               else (1000.0, x) for x in lines], 1003.0, 1011.0)
        self.assertTrue(got["ok"], got)
        self.assertEqual((got["notes"], got["starts"]), (["lost", "up"], 2))
        self.assertEqual((got["joins"], got["retries"]), (3, 2))
        # Each retry adds at most one row, so the bound above still holds.
        self.assertEqual(bc._changes(int(x.split("retries=")[1].split()[0]) for x in rows), [0, 1, 2])

    def test_the_snippet_without_a_network_service(self):
        rows = [x for x in run_rejoin(5, svc=False) if x.startswith("REJOIN ms=")]
        self.assertRegex(rows[0], r" joins=None retries=None note='up'$")


if __name__ == "__main__":
    unittest.main()

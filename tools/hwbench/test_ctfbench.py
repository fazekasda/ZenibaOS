# SPDX-License-Identifier: Apache-2.0
"""ctfbench's sequence and judgement with a fake badge, a fake laptop and the
loopback server of test_ctfplay."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "apps" / "ctf"))

import ctfbadge  # noqa: E402
import ctfbench  # noqa: E402
import ctfplay  # noqa: E402
import evidence  # noqa: E402
import rounds  # noqa: E402
import test_ctfplay  # noqa: E402

KEY = "keykeykey234"


class Settings:
    ssid, channel, season = "ParcelDesk-7", 9, "hamburg-1"

    def points(self, id):
        return test_ctfplay.POINTS[id]


class World:
    """One clock, one access point. Faults are names in `broken`."""

    def __init__(self, *broken):
        self.now, self.up, self.broken = 0.0, False, set(broken)
        self.scores = {}

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Link:
    def __init__(self, world):
        self.world = world

    def mark(self, label):
        return 0

    def expect(self, pattern, timeout, since):
        return pattern

    def run(self, code):
        return "SCORES %s\n" % json.dumps({} if "lost" in self.world.broken else self.world.scores)


class Driver:
    way = "fake"

    def __init__(self, world):
        self.world, self.link = world, Link(world)

    def act(self, name, up):
        if name not in self.world.broken:
            self.world.up = up
        self.world.now += 1
        return self.world.now - 1

    def boot(self):
        pass

    def fresh(self):
        pass

    def restart(self):
        self.world.up = "autostart" in self.world.broken

    def start(self):
        self.world.up = True

    def key(self):
        return KEY

    def ended(self):
        return {"sessions": True, "listeners": True, "radio": "radio-unsure" not in self.world.broken}

    def home(self):
        if "home" in self.world.broken:
            self.world.up = False

    def other_app(self):
        return "Clock"

    def wake(self):
        pass

    def wait_boot(self, since):
        pass

    def booted(self, since):
        pass

    def stop(self):
        return self.act("stop", False)

    def processes_stop(self):
        return self.act("processes", False)

    def sleep(self):
        return self.act("sleep", False)

    def soft_reset(self):
        return self.act("soft-reset", False)

    def reset(self):
        return self.act("reset", False)

    def stall(self):
        at = self.act("stall", False)
        self.world.now += 0 if "stall" in self.world.broken else 20
        return at

    def disk(self):
        if "disk-row" in self.world.broken:
            raise ctfbadge.BadgeError("no such row")
        return self.act("disk", False)


class Laptop:
    def __init__(self, world):
        self.world, self.left = world, 0

    def seen(self, ssid, channel):
        self.world.now += 0.3
        return None if "scan" in self.world.broken else self.world.up

    def scan(self, ssid, channel):
        return []

    def join(self, ssid, key):
        return key == KEY

    def connection(self):
        return {"address": "192.168.4.16", "prefix": 24, "gateway": "", "dns": [],
                "options": {"dhcp_lease_time": "86400"}}

    def route(self, add, check=True):
        pass

    def route_goes_to_badge(self):
        return True

    def leave(self):
        self.left += 1

    def stop_capture(self):
        pass


def bench(world, badge=None):
    def dial(address, source=None, timeout=10.0):
        if address[0] == ctfplay.HOST and badge:
            return badge.connect()
        raise TimeoutError

    results = ctfbench.Results(out=lambda line: None)
    b = ctfbench.Bench(Driver(world), Laptop(world), results, Settings(), test_ctfplay.PAGES, rounds, dial=dial,
                       eject=lambda: None, clock=world.clock, sleep=world.sleep)
    return b, results


def verdicts(results):
    return {k: v["verdict"] for k, v in results.cases.items()}


class SessionTest(unittest.TestCase):
    def test_start_join_play_and_refusals(self):
        badge = test_ctfplay.FakeBadge()
        self.addCleanup(badge.close)
        b, results = bench(World(), badge)
        with mock.patch.object(ctfbench.Bench, "dns_answers", lambda self, address: False):
            b.session()
        got = verdicts(results)
        # The fake scan has no entry to judge the air by.
        self.assertEqual(got.pop("air.scan"), "fail")
        self.assertEqual({k: v for k, v in got.items() if v != "pass"},
                         {"air.beacon-rate": "skip", "air.capture": "skip"})
        self.assertIn("join.no-internet", got)
        self.assertIn("refuse.host-origin", got)
        self.assertEqual(sorted(b.awards.values()), [7, 7])
        self.assertEqual(b.laptop.left, 1)

        with tempfile.TemporaryDirectory() as tmp:
            session = evidence.Session.create(os.path.join(tmp, "s"), info={"board": {"usb_serial": "ABC"}})
            results.write(session)
            text = "".join(p.read_text() for p in session.path.rglob("*") if p.is_file())
            self.assertNotIn(KEY, text)
            for token in results.secrets:
                self.assertNotIn(token, text)
            rows = json.loads((session.path / "results.json").read_text())["cases"]
            self.assertEqual([r["id"] for r in rows], [c for c, _ in ctfbench.CASES])
            self.assertEqual(next(r for r in rows if r["id"] == "end.stop")["verdict"], "skip")


class EndTest(unittest.TestCase):
    def ends(self, *broken):
        world = World(*broken)
        world.scores = {"bench-a": 7, "bench-b": 7}
        b, results = bench(world)
        b.awards = dict(world.scores)
        b.ends()
        return verdicts(results), results

    def test_every_end_that_works(self):
        got, results = self.ends()
        self.assertEqual(got.pop("end.fault"), "skip")
        self.assertEqual(set(got.values()), {"pass"}, results.cases)
        self.assertEqual(len(got), 8)

    def test_a_hotspot_that_stays_fails(self):
        for fault, case in (("stop", "end.stop"), ("processes", "end.processes"), ("sleep", "end.sleep"),
                            ("soft-reset", "end.soft-reset"), ("reset", "end.reset"), ("stall", "end.stall"),
                            ("disk", "end.disk"), ("home", "end.home"), ("radio-unsure", "end.stop")):
            self.assertEqual(self.ends(fault)[0][case], "fail", fault)

    def test_coming_back_by_itself_or_losing_scores_fails(self):
        for fault in ("autostart", "lost"):
            self.assertEqual(self.ends(fault)[0]["end.sleep"], "fail", fault)

    def test_no_scan_is_never_a_pass(self):
        self.assertEqual(set(self.ends("scan")[0].values()), {"skip"})

    def test_no_confirmed_scores_is_not_a_pass(self):
        b, results = bench(World())
        b.ends()
        self.assertEqual(verdicts(results)["end.stop"], "skip")

    def test_one_broken_end_does_not_hide_the_others(self):
        got, _ = self.ends("disk-row")
        self.assertEqual((got["end.disk"], got["end.stall"], got["end.fault"]), ("fail", "pass", "skip"))


class ResultsTest(unittest.TestCase):
    def test_cases_that_never_ran_are_not_checked(self):
        lines = []
        results = ctfbench.Results(out=lines.append)
        results.secrets.append(KEY)
        results.add("join.key", "pass", "with " + KEY, {"key": KEY})
        self.assertNotIn(KEY, lines[0])
        rows = results.finish()
        self.assertFalse(results.failed())
        self.assertEqual([r["id"] for r in rows], [c for c, _ in ctfbench.CASES])
        self.assertEqual({r["verdict"] for r in rows if r["id"] != "join.key"}, {"skip"})


class CommandTest(unittest.TestCase):
    def main(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = ctfbench.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def test_dry_run_is_the_default(self):
        info = {"main": True, "connected": True, "connection": "Home", "other_default": []}
        with mock.patch("ctflaptop.Laptop.inspect", return_value=info), \
                mock.patch("ctfbadge.Link", side_effect=AssertionError("no port in a dry run")):
            out = []
            args = mock.Mock(go=False, iface="wlan9", monitor=None, hands=False)
            self.assertEqual(ctfbench.cmd_run(args, out.append), 0)
        text = "\n".join(out)
        self.assertIn("offline until the run ends", text)
        self.assertIn("end.stall", text)

    def test_refusals_exit_2(self):
        run = ("run", "--serial", "ABC", "--iface", "wlan9", "--go")
        code, text = self.main(*run)
        self.assertEqual(code, 2, text)
        with tempfile.TemporaryDirectory() as bench_dir:
            os.chmod(bench_dir, 0o700)
            env = {"BENCH": bench_dir, "HWBENCH_SESSION": os.path.join(bench_dir, "s")}
            Path(bench_dir, "ctf-network.json").write_text("{}")
            code, text = self.main(*run, env=env)
            self.assertIn("restore", text)
            self.assertEqual(code, 2)

    def test_no_backup_no_run(self):
        driver = mock.Mock()
        driver.link.run.return_value = 'BKF ["/a", "0"]\nBKF-END\n'
        with tempfile.TemporaryDirectory() as bench_dir:
            with self.assertRaises(ctfbench.Refused):
                ctfbench.check_badge(driver, bench_dir, "ABC")

    def test_wrong_image(self):
        driver = mock.Mock()
        driver.link.run.return_value = 'ID ["bw-1.29.0-gc-zenibaos-v1", "Tufty"]\n'
        with self.assertRaises(ctfbench.Refused):
            ctfbench.identity(driver, ctfbench.VERSION_TAG)

    def test_the_lost_connection_is_named(self):
        info = {"main": True, "connected": True, "connection": "Home", "other_default": ["eth0"]}
        self.assertIn("eth0 stays", ctfbench.lost_text(info, "wlan9"))
        info["connected"] = False
        self.assertIn("carries no connection", ctfbench.lost_text(info, "wlan9"))


if __name__ == "__main__":
    unittest.main()

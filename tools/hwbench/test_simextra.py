# SPDX-License-Identifier: Apache-2.0
"""Host tests of simextra.py. No badge and no drive."""
import io
import itertools
import json
import os
import random
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock

import simbackup
import simextra
import simsides

BOOT = "ZenibaOS: boot selection foreground='loadtest' worker='loadtest' (saved)"
SPAWN = "ZenibaOS: worker Load test spawned as instance 1"
FRONT = "ZenibaOS: foreground Load test launched as instance 1"
SCAN = "ZenibaOS: launcher: 2 packages (scanned)"
LOADED = "LOADTEST worker loaded, reads 1600"
FAILED = "ZenibaOS: worker Load test failed to start: OSError at line 30"
STOPPED = "ZenibaOS: worker Load test stopped"
FRONT_STOPPED = "ZenibaOS: foreground Load test stopped by the shell"
ERASE = ("This erases every file on the private volume (boot selections, OS state). Type ERASE PRIVATE to continue;"
         " anything else cancels.")
ERASE_APPS = ERASE.replace("private", "public")
OPEN, CLOSE = ("ev", "open x"), ("ev", "close eof")
RUN = (OPEN, BOOT, SPAWN, FRONT, SCAN, LOADED)
FORMAT = (OPEN, SCAN, SPAWN, LOADED, FRONT, SCAN, FRONT_STOPPED, STOPPED, ERASE, SCAN)
SERIAL = "0011223344556677"
GOOD, BAD, NOTHING = simextra.GOOD, simextra.FAILED, simextra.INCONCLUSIVE


def log(*items):
    """The records of a log, 0.1 s apart. A number is a pause in seconds, and a
    line that ends with ~ never got its end."""
    out, m = [], 0.0
    for x in items:
        if isinstance(x, (int, float)):
            m += x
            continue
        m += 0.1
        d, s = ("rx", x) if isinstance(x, str) else x
        out.append({"d": d, "s": s.rstrip("~"), "t": 1.8e9 + m, "m": m})
        if d == "rx":
            out[-1]["p"] = s.endswith("~")
    return out


def without(items, *gone):
    return tuple(x for x in items if x not in gone)


class LogTest(unittest.TestCase):
    def verdicts(self, *items):
        return [x[1] for x in simextra.judge(log(*items))]

    def one(self, items, verdict, text=""):
        found = simextra.judge(log(*items))
        self.assertEqual([x[1] for x in found], [verdict], (items, found))
        self.assertIn(text, found[0][2])

    def test_a_good_run_and_a_good_format(self):
        self.one(RUN, GOOD, "in that time: 1")
        self.one(RUN[:5] + (SCAN, SCAN, LOADED, SCAN, CLOSE), GOOD, "in that time: 3")
        self.one(FORMAT, GOOD, "Whether the format finished is not in the log")

    def test_every_line_is_needed(self):
        for x in RUN[1:]:
            self.assertNotIn(GOOD, self.verdicts(*without(RUN, x)), x)
        for x in (SPAWN, LOADED, SCAN, STOPPED, ERASE):
            self.assertNotIn(GOOD, self.verdicts(*without(FORMAT, x)), x)

    def test_every_order_of_a_run(self):
        """Good only where the launcher comes after the app and before the load
        has ended."""
        for order in itertools.permutations(RUN[1:]):
            good = order.index(SPAWN) < order.index(FRONT) < order.index(SCAN) < order.index(LOADED)
            # A second boot begins at BOOT, so it must be the first line.
            self.assertEqual(GOOD in self.verdicts(OPEN, *order), good and order[0] == BOOT, order)

    def test_every_order_of_a_format(self):
        lines = (SPAWN, LOADED, SCAN, STOPPED, ERASE)
        for order in itertools.permutations(lines):
            self.assertEqual(GOOD in self.verdicts(OPEN, *order), order == lines, order)

    def test_two_logs_joined_without_a_close(self):
        """A multiplexer that is ended with Ctrl-C writes no close."""
        for items in (RUN, FORMAT):
            for cut in range(3, len(items) - (items is FORMAT)):
                self.assertNotIn(GOOD, self.verdicts(*items[:cut], OPEN, *items[cut:]), cut)
                self.assertNotIn(GOOD, self.verdicts(*items[:cut], CLOSE, OPEN, *items[cut:]), cut)
        self.assertEqual(self.verdicts(*RUN[:5], *RUN), [NOTHING, GOOD])

    def test_a_soft_reset_or_a_second_boot_parts_the_log(self):
        for line in (BOOT, "MPY: soft reboot"):
            for items in (RUN, FORMAT):
                for cut in range(3, len(items) - (items is FORMAT)):
                    self.assertNotIn(GOOD, self.verdicts(*items[:cut], line, *items[cut:]), (line, cut))

    def test_a_new_boot_shows_also_behind_a_cut_line(self):
        self.assertNotIn(GOOD, self.verdicts(*RUN[:4], "LOADTEST wor~", BOOT, SCAN, LOADED))
        self.assertNotIn(GOOD, self.verdicts(*RUN[:4], "ZenibaOS: laun~", "MPY: soft reboot", SCAN, LOADED))

    def test_joined_lines_can_hide_something(self):
        self.one(RUN[:4] + ("LOAD~", STOPPED, SCAN, LOADED), NOTHING, "joined")
        self.one(FORMAT[:3] + ("LOAD~", STOPPED) + FORMAT[3:], NOTHING, "joined")

    def test_a_cut_line_is_no_evidence(self):
        for end in ((), (CLOSE,), (OPEN, SCAN)):
            self.one(RUN[:5] + ("LOADTEST worker loaded~",) + end, NOTHING, "the log was cut")
            self.one(RUN[:5] + (LOADED + "~",) + end, NOTHING)
            self.assertEqual(self.verdicts(*FORMAT[:8], ERASE + "~", *end), [])
        self.one(RUN[:5] + ("LOADTEST worker loaded",), NOTHING, "not whole")
        self.one(RUN[:5] + (">>> " + LOADED,), NOTHING, "not whole")
        self.assertEqual(self.verdicts(*FORMAT[:8], ERASE[:60], SCAN), [])

    def test_a_record_that_is_cut_in_the_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as f:
            text = "".join(json.dumps(x) + "\n" for x in log(*RUN))
            for size, last in ((len(text), "1 GOOD, 0 FAILED, 0 INCONCLUSIVE"),
                               (len(text) - 1, "0 GOOD, 0 FAILED, 1 INCONCLUSIVE")):
                f.seek(0)
                f.truncate()
                f.write(text[:size])
                f.flush()
                self.assertEqual(simextra.report(simextra.logparse.read_log(f.name))[-1], last)

    def test_a_run_without_home(self):
        for items in (without(RUN, SCAN), without(RUN, SCAN) + (SCAN,)):
            self.one(items, NOTHING, "Right for run 1")

    def test_a_scan_that_read_nothing_does_not_count(self):
        for scan in ("ZenibaOS: launcher: 0 packages (scanned)", "ZenibaOS: launcher: 2 packages (truncated)",
                     SCAN + ", and then an error"):
            self.one([scan if x == SCAN else x for x in RUN], NOTHING)

    def test_a_worker_that_does_not_load(self):
        self.one(RUN[:5] + (FAILED,), BAD, "NOT LOADED: " + FAILED)
        self.one(RUN[:5] + (FAILED, SPAWN, SCAN, LOADED), BAD)

    def test_a_worker_that_was_stopped_or_started_by_hand(self):
        self.one(RUN[:5] + (STOPPED, SPAWN, SCAN, LOADED), NOTHING, "stopped or started again")
        self.one(RUN[:5] + (SPAWN, SCAN, LOADED), NOTHING, "stopped or started again")
        self.assertEqual(self.verdicts(OPEN, SCAN, SPAWN, FRONT, SCAN, LOADED), [])

    def test_no_end(self):
        """After 30 s the app has said NOT LOADED, so that is a failure. Before,
        only the person knows why the port closed."""
        self.one(RUN[:5] + (31, CLOSE), BAD, "Do not repeat")
        self.one(RUN[:5] + (31, CLOSE) + (OPEN, SCAN), BAD)
        self.one(RUN[:5] + (12, CLOSE), NOTHING, "If not, X2 has failed")
        self.one(RUN[:5], NOTHING, "the log was cut")

    def test_a_cut_log_is_never_a_failure(self):
        """Also after 30 s: the end of the load can be in the part that is lost."""
        for end in ((("ev", "mark x"),), (("tx", "x"),), ("LOADTEST wor~",), ("LOADTEST wor~", CLOSE), (OPEN, SCAN),
                    ("ZenibaOS: something else",)):
            self.one(RUN[:5] + (31,) + end, NOTHING, "The screen decides")
        self.one(RUN[:5] + ("abc" + FAILED, 31, CLOSE), NOTHING, "not whole")

    def test_what_may_stand_between_the_launcher_and_the_format(self):
        hook = "ZenibaOS: step hook of zeniba_power_page took 23 ms"
        self.one(FORMAT[:6] + ("", hook, FRONT_STOPPED, "", STOPPED, 2.1, "", hook, ERASE), GOOD)
        self.one(FORMAT[:6] + (STOPPED, 60, ERASE), GOOD)
        self.one(FORMAT[:6] + ("ZenibaOS: step hook of zeniba_power_page raised ValueError()", STOPPED, ERASE), NOTHING,
                 "something else")

    def test_a_worker_whose_start_is_not_explained(self):
        self.one((OPEN, SPAWN, FRONT, SCAN, LOADED), NOTHING, "how the worker was started")

    def test_whole_sessions_with_harmless_lines(self):
        """Logs whose verdicts are known, because they are made from them: none
        may come out better or worse."""
        noise = ("", "ZenibaOS: Wi-Fi stays off (absent)", "ZenibaOS: time: zeniba_time handed to foreground 1 (post 0)",
                 "ZenibaOS: step hook of zeniba_power_page took 23 ms",
                 "ZenibaOS: procman: Home gen=1 queued=0 free=680256 alloc=7578816")
        run, form = RUN[1:], FORMAT[1:]
        kinds = (
            (run, [GOOD], False), (without(run, SCAN), [NOTHING], False), (run[:4] + (FAILED,), [BAD], False),
            (run[:4] + (31,), [BAD], True), (run[:4] + (5,), [NOTHING], True), (run[:3] + (31,), [BAD], True),
            (form, [GOOD], False), (without(form, STOPPED), [BAD], False), (form[:7] + (SCAN, ERASE), [NOTHING], False),
            ((SCAN, "ZenibaOS: worker Scan test spawned as instance 1"), [], False))
        for seed in range(int(os.environ.get("SIMEXTRA_LOGS", "300"))):
            rng, items, wanted = random.Random(seed), [], []
            for _ in range(rng.randint(1, 8)):
                lines, verdict, needs_close = rng.choice(kinds)
                items.append(OPEN)
                window = False  # between the last launcher and the format
                for n, x in enumerate(lines):
                    window = ERASE in lines[n:] and SCAN not in lines[n:lines.index(ERASE)]
                    while rng.random() < 0.3:
                        items.append(rng.choice((noise[0], noise[3]) if window else noise))
                    if rng.random() < 0.2:
                        items.append(rng.choice((("ev", "mark x"), 0.5)))
                    if isinstance(x, str) and rng.random() < 0.2:
                        at = rng.randrange(1, len(x))
                        items += [x[:at].rstrip() + "~", x[len(x[:at].rstrip()):]]  # one line in two records
                    else:
                        items.append(x)
                if needs_close or rng.random() < 0.7:
                    items.append(CLOSE)
                wanted += verdict
            self.assertEqual(self.verdicts(*items), wanted, (seed, items))

    def test_a_format_without_a_stop_before_it(self):
        self.one(FORMAT[:6] + (ERASE, STOPPED, SCAN), BAD, "NOT stopped before it")
        self.one(FORMAT[:6] + (ERASE, SCAN), BAD)
        self.one(FORMAT[:6] + ("ZenibaOS: worker Other stopped", ERASE), NOTHING)

    def test_a_stop_by_something_else_does_not_count(self):
        for items, text in (
                # In Processes, and back over the launcher.
                (FORMAT[:6] + (STOPPED, SCAN, ERASE), "had ended before"),
                # The other format, which failed or was refused.
                (FORMAT[:6] + (STOPPED, ERASE_APPS, ERASE), "something else"),
                (FORMAT[:6] + ("ZenibaOS: apps did not stop within 3000 ms (foreground 0, worker 1)", STOPPED, ERASE),
                 "something else"),
                (FORMAT[:6] + ("ZenibaOS: slot 1 instance 1 did not stop within 3000 ms", STOPPED, ERASE),
                 "something else"),
                (FORMAT[:6] + (FAILED, SCAN, STOPPED, ERASE), "had ended before")):
            self.one(items, NOTHING, text)
        # A second format in the same boot has no worker to stop.
        self.assertEqual(self.verdicts(*FORMAT, ERASE), [GOOD, NOTHING])
        self.assertEqual(self.verdicts(*FORMAT, STOPPED, ERASE), [GOOD, NOTHING])

    def test_a_worker_that_had_not_loaded_or_another_one(self):
        self.one((OPEN, SCAN, SPAWN, SCAN, STOPPED, ERASE), NOTHING, "no worker of Load test")
        self.one((OPEN, SCAN, SPAWN, LOADED, SPAWN, SCAN, STOPPED, ERASE), NOTHING, "no worker of Load test")
        other = "ZenibaOS: worker Other spawned as instance 2"
        self.one((OPEN, SCAN, SPAWN, LOADED, other, SCAN, STOPPED, ERASE), NOTHING, "no worker of Load test")
        self.one((OPEN, SCAN, SPAWN, other, LOADED, SCAN, STOPPED, ERASE), NOTHING, "no worker of Load test")
        self.one((OPEN, SCAN, SPAWN, LOADED, STOPPED, ERASE), NOTHING, "no launcher between")

    def test_a_crash_shows(self):
        for line in ("Traceback (most recent call last):", "ZenibaOS: the watchdog rebooted the badge"):
            self.assertEqual(self.verdicts(*RUN, line), [GOOD, BAD])

    def test_the_report_has_the_date_of_each_verdict(self):
        old, new = log(*FORMAT, CLOSE), log(*FORMAT[:6], ERASE)
        for x in new:
            x["t"] += 10 * 86400
        got = simextra.report(old + new)
        days = [time.strftime("%Y-%m-%d ", time.localtime(1.8e9 + n * 86400)) for n in (0, 10)]
        self.assertTrue(got[0].startswith(days[0]) and "GOOD" in got[0], got)
        self.assertTrue(got[1].startswith(days[1]) and "FAILED" in got[1], got)
        self.assertEqual(got[2], "1 GOOD, 1 FAILED, 0 INCONCLUSIVE")


class DriveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.done, self.said = tmp.name, [], []
        os.mkdir(os.path.join(self.root, "apps"))
        with open(os.path.join(self.root, "wifi.json"), "w") as f:
            f.write("old")
        self.serial = SERIAL
        d = simsides.devices
        for target, name, value in (
                (d, "lsblk", lambda: [{"path": "/dev/sdx", "fstype": "vfat", "size": 1, "tran": "usb",
                                       "serial": self.serial}]),
                (d, "mount", lambda path: self.done.append("mount") or self.root),
                (d, "unmount", lambda path: self.done.append("unmount")),
                (d, "eject", lambda path: self.done.append("eject")),
                (d, "wait_for", lambda fn, timeout: fn()),
                (simbackup, "check", lambda folder, serial: self.done.append("check"))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_without_go_nothing_changes(self):
        simextra.apps(SERIAL, "b", False, self.said.append)
        self.assertEqual(self.done, ["check", "mount", "unmount"])
        self.assertEqual(sorted(os.listdir(self.root)), ["apps", "wifi.json"])
        self.assertIn("/dev/sdx is the drive of the badge %s. It holds: apps, wifi.json" % SERIAL, self.said)

    def test_with_go_only_the_test_apps_are_there(self):
        simextra.apps(SERIAL, "b", True, self.said.append)
        self.assertEqual(self.done, ["check", "mount", "unmount", "eject"])
        self.assertEqual(os.listdir(self.root), ["apps"])
        self.assertEqual(sorted(os.listdir(self.root + "/apps")), sorted(simextra.APPS))
        self.assertTrue(os.path.exists(self.root + "/apps/loadtest/worker.py"))

    def test_a_bad_backup_or_another_badge_stops_it(self):
        with mock.patch.object(simbackup, "check", side_effect=simbackup.BackupError("bad")):
            with redirect_stderr(io.StringIO()):
                self.assertEqual(simextra.main(["apps", "--serial", SERIAL, "--backup", "b", "--go"]), 1)
        self.serial = "8899aabbccddeeff"
        with self.assertRaises(simsides.SideError):
            simextra.apps(SERIAL, "b", True, self.said.append)
        self.assertNotIn("mount", self.done)
        self.assertEqual(sorted(os.listdir(self.root)), ["apps", "wifi.json"])


if __name__ == "__main__":
    unittest.main()

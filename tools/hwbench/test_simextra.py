# SPDX-License-Identifier: Apache-2.0
"""Host tests of simextra.py. No badge and no drive."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

import simbackup
import simextra
import simsides

BOOT = "ZenibaOS: boot selection foreground='loadtest' worker='loadtest' (saved)"
SPAWN = "ZenibaOS: worker Load test spawned as instance 1"
SCAN = "ZenibaOS: launcher: 3 packages (scanned)"
LOADED = "LOADTEST worker loaded, reads 1600"
FAILED = "ZenibaOS: worker Load test failed to start: OSError at line 30"
STOPPED = "ZenibaOS: worker Load test stopped"
ERASE = "This erases every file on the private volume (boot selections). Type X to continue; anything else cancels."
SERIAL = "0011223344556677"


def log(*boots):
    """The records of a log. The port closes after each boot but the last."""
    out = []
    for n, lines in enumerate(boots):
        if n:
            out.append({"d": "ev", "s": "close eof"})
        out.append({"d": "ev", "s": "open x"})
        out += [{"d": "rx", "s": x, "t": 0.0, "m": 0.0} for x in lines]
    return out


class LogTest(unittest.TestCase):
    def runs(self, *boots):
        return [x for x in map(simextra.load_run, simextra.boots(log(*boots))) if x]

    def test_only_a_scan_during_the_load_counts(self):
        for lines, text, counts in (
                ((BOOT, SPAWN, SCAN, LOADED), "loaded. ", True),
                ((BOOT, SPAWN, SCAN, SCAN, LOADED, SCAN), "in that time: 2", True),
                ((SPAWN, SCAN, LOADED), "loaded. ", True),
                ((BOOT, SPAWN, LOADED, SCAN), "no run with HOME", False),
                ((BOOT, SPAWN, LOADED), "no run with HOME", False),
                ((BOOT, SPAWN, SCAN, FAILED), "NOT LOADED: ", False),
                ((BOOT, SPAWN, SCAN), "NO END", False)):
            (found, good), = self.runs(lines)
            self.assertIn(text, found, lines)
            self.assertEqual(good, counts, lines)

    def test_a_worker_that_was_started_by_hand_is_no_run(self):
        self.assertEqual(self.runs((SCAN, SPAWN, SCAN, LOADED), ("nothing",)), [])

    def test_a_reset_ends_a_run(self):
        """The end of the next boot is not taken for the end of this one."""
        got = self.runs((BOOT, SPAWN, SCAN), (BOOT, SPAWN, SCAN, LOADED))
        self.assertEqual([x[1] for x in got], [False, True])

    def test_the_worker_must_stop_before_the_erase(self):
        for lines, good in (((SCAN, SPAWN, SCAN, STOPPED, ERASE, SCAN), True),
                            ((SCAN, SPAWN, SCAN, ERASE, STOPPED, SCAN), False),
                            ((SCAN, SPAWN, SCAN, ERASE, SCAN), False),
                            ((SCAN, SPAWN, STOPPED, SPAWN, ERASE), False),
                            ((SCAN, SPAWN, STOPPED.replace("Load", "Other"), ERASE), False),
                            ((SCAN, ERASE, SCAN), False)):
            (_, verdict), = simextra.formats([*lines])
            self.assertEqual(verdict, good, lines)

    def test_the_report(self):
        got = simextra.judge(log((BOOT, SPAWN, SCAN, LOADED), (BOOT, SPAWN, LOADED),
                                 (SCAN, SPAWN, LOADED, ERASE, STOPPED)))
        self.assertEqual(len(got), 4)
        self.assertIn("NOT STOPPED BEFORE", got[2])
        self.assertEqual(got[3], "2 starts of Load test, 1 of them loaded with HOME in the right time")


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

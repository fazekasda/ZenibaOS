# SPDX-License-Identifier: Apache-2.0
"""bench.sh, the file steps of the P08 bench procedure, against a stand-in
for mpremote over a local directory (fake_mpremote.py). The badge's own
provisioning must come back byte for byte, only what the bench installed
and the run directories its captures name may go, every failure stops with
the private directory kept, and no step prints a secret."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH_SH = HERE.parent / "bench.sh"
FAKE = HERE / "fake_mpremote.py"

OWNER_KEY = b'{"ssid": "owner-net", "key": "owner-secret-1234"}'
OWNER_CA = b"\x30\x82owner-ca"
BENCH_KEY = b'{"ssid": "bench-net", "key": "bench-secret-5678", "host": "zeniba-fixture.test"}'
BENCH_CA = b"\x30\x82bench-ca"
SECRETS = ("owner-secret-1234", "bench-secret-5678", "owner-net", "bench-net")


class Bench(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.badge = base / "badge"
        self.badge.mkdir()
        self.bench = Path(tempfile.mkdtemp(dir=base))
        (self.bench / "zeniba-net.json").write_bytes(BENCH_KEY)
        (self.bench / "zeniba-ca.der").write_bytes(BENCH_CA)
        self.captures = base / "captures"
        self.captures.mkdir()
        self.state = base / "fake-state"
        self.state.mkdir()
        (self.badge / "main.py").write_text("user code\n")
        (self.badge / "p05").mkdir()
        (self.badge / "p05" / "note.txt").write_text("keep\n")
        (self.badge / "p08-aaaaaaaa").mkdir()
        (self.badge / "p08-aaaaaaaa" / "old.py").write_text("an earlier session's leftover\n")
        self.output = []

    def owner_provisioning(self):
        (self.badge / "zeniba-net.json").write_bytes(OWNER_KEY)
        (self.badge / "zeniba-ca.der").write_bytes(OWNER_CA)

    def capture(self, name, *lines):
        path = self.captures / name
        path.write_text("\n".join(lines) + "\n")
        return str(path)

    def bench_sh(self, *args, fault="", dev="/dev/fake"):
        env = dict(os.environ, BENCH=str(self.bench), DEV=dev, FAKE_BADGE=str(self.badge),
                   FAKE_FAULT=fault, FAKE_STATE=str(self.state), MPREMOTE="%s %s" % (sys.executable, FAKE),
                   FAKE_MOUNTS=getattr(self, "mounts", ""))
        if dev is None:
            del env["DEV"]
        p = subprocess.run(["bash", str(BENCH_SH)] + list(args), env=env, capture_output=True, text=True)
        self.output.append(p.stdout + p.stderr)
        for secret in SECRETS:
            self.assertNotIn(secret, p.stdout + p.stderr, args)
        return p

    def ok(self, *args):
        p = self.bench_sh(*args)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def stops(self, *args, fault="", dev="/dev/fake"):
        p = self.bench_sh(*args, fault=fault, dev=dev)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("bench: STOP:", p.stderr)
        self.assertTrue(self.bench.is_dir())
        return p.stderr

    def root(self):
        return sorted(os.listdir(self.badge))

    def test_owner_provisioning_comes_back_byte_for_byte(self):
        self.owner_provisioning()
        before = self.root()
        self.ok("record")
        self.assertEqual((self.bench / "original-zeniba-net.json").read_bytes(), OWNER_KEY)
        self.assertTrue((self.bench / "littlefs" / "p05" / "note.txt").is_file())
        self.ok("install")
        self.assertEqual((self.badge / "zeniba-net.json").read_bytes(), BENCH_KEY)
        # A cut-off run left its directory; the capture names it.
        (self.badge / "p08-11111111").mkdir()
        (self.badge / "p08-11111111" / "main.py").write_text("x")
        run = self.capture("p08-run1.log", "P08       4 ms SETUP wrote 16 package files under /p08-11111111",
                           "P08       5 ms SETUP wrote 16 package files under /p08-aaaaaaaa")
        out = self.ok("restore", run)
        self.assertIn("/p08-11111111 deleted", out)
        self.assertEqual(self.root(), before)
        self.assertEqual((self.badge / "zeniba-net.json").read_bytes(), OWNER_KEY)
        self.assertEqual((self.badge / "zeniba-ca.der").read_bytes(), OWNER_CA)
        # The earlier session's directory stays, though a capture names it.
        self.assertTrue((self.badge / "p08-aaaaaaaa" / "old.py").is_file())
        self.ok("finish")
        self.assertFalse(self.bench.exists())

    def test_fresh_badge_loses_only_the_bench_files(self):
        before = self.root()
        self.ok("record")
        self.ok("install")
        self.ok("restore", self.capture("p08-run1.log", "no SETUP line"))
        self.assertEqual(self.root(), before)
        self.ok("finish")

    def test_mount_points_are_not_the_littlefs_root(self):
        """Stock 3.1.1 lists its ROMFS at /rom and its FAT at /system in the
        root. The record leaves them out, so neither is copied over serial
        nor compared at restore, and the restore still verifies."""
        (self.badge / "rom").mkdir()
        (self.badge / "rom" / "font.af").write_text("romfs\n")
        (self.badge / "system").mkdir()
        (self.badge / "system" / "apps").mkdir()
        self.mounts = "rom,system"
        self.ok("record")
        listed = (self.bench / "root-before.txt").read_text().split()
        self.assertNotIn("rom", listed)
        self.assertNotIn("system", listed)
        self.assertFalse((self.bench / "littlefs" / "rom").exists())
        self.ok("install")
        self.ok("restore", self.capture("p08-run1.log", "no SETUP line"))
        self.ok("finish")

    def test_unnamed_directory_is_left_and_stops_the_restore(self):
        self.ok("record")
        self.ok("install")
        (self.badge / "p08-22222222").mkdir()
        err = self.stops("restore", self.capture("p08-run1.log", "nothing"))
        self.assertIn("the root differs from the record", err)
        self.assertTrue((self.badge / "p08-22222222").is_dir())
        self.assertIn("no verified restore", self.stops("finish"))

    def snapshot(self):
        """Every file on the badge with its bytes."""
        out = {}
        for dirpath, _dirs, files in os.walk(self.badge):
            for f in files:
                path = Path(dirpath) / f
                out[str(path.relative_to(self.badge))] = path.read_bytes()
        return out

    def test_failed_backup_stops_before_any_change(self):
        self.owner_provisioning()
        before = self.snapshot()
        self.assertIn("backup of /zeniba-net.json failed", self.stops("record", fault="fail:cp-from:/zeniba-net.json"))
        self.assertEqual(self.snapshot(), before)
        self.assertIn("backup of /p05 failed", self.stops("record", fault="fail:cp-from:/p05"))
        self.assertEqual(self.snapshot(), before)

    def test_failed_main_py_backup_is_no_record(self):
        """A record that stopped at /main.py published the root listing but
        not every backup. Nothing may build on it: install and restore
        refuse, and record runs again from scratch."""
        self.owner_provisioning()
        before = self.snapshot()
        self.assertIn("backup of /main.py failed", self.stops("record", fault="fail:cp-from:/main.py"))
        self.assertFalse((self.bench / "record-complete").exists())
        self.assertIn("no complete record", self.stops("install"))
        self.assertIn("no complete record", self.stops("restore"))
        self.assertIn("no verified restore", self.stops("finish"))
        self.assertEqual(self.snapshot(), before)
        self.ok("record")
        self.assertEqual((self.bench / "littlefs" / "main.py").read_text(), "user code\n")
        self.assertEqual((self.bench / "original-zeniba-net.json").read_bytes(), OWNER_KEY)
        self.assertIn("already recorded", self.stops("record"))
        self.ok("install")
        self.ok("restore", self.capture("r.log", "x"))
        self.assertEqual(self.snapshot(), before)
        self.ok("finish")

    def test_backup_copies_must_agree(self):
        self.assertIn("the two copies of /p05 differ", self.stops("record", fault="corrupt-first:cp-from:/p05"))
        self.assertFalse((self.bench / "record-complete").exists())
        self.assertIn("no complete record", self.stops("install"))
        self.ok("record")
        self.assertFalse((self.bench / "littlefs" / "p05" / "stray").exists())

    def test_failed_second_restore_keeps_the_backups(self):
        """A verified restore, then another restore that fails part way:
        finish must not take the first success for the badge's state."""
        self.owner_provisioning()
        before = self.snapshot()
        self.ok("record")
        self.ok("install")
        run = self.capture("p08-run1.log", "x")
        self.ok("restore", run)
        for fault, why in (("fail:cp-to:/zeniba-net.json", "putting back /zeniba-net.json failed"),
                           ("corrupt:cp-to:/zeniba-ca.der", "not the original byte for byte"),
                           ("fail:cp-from:/zeniba-ca.der", "not the original byte for byte")):
            self.assertIn(why, self.stops("restore", run, fault=fault))
            self.assertFalse((self.bench / "restored").exists(), fault)
            self.assertIn("no verified restore", self.stops("finish"))
            self.assertEqual((self.bench / "original-zeniba-net.json").read_bytes(), OWNER_KEY)
            self.assertEqual((self.bench / "original-zeniba-ca.der").read_bytes(), OWNER_CA)
        self.ok("restore", run)
        self.assertEqual(self.snapshot(), before)
        self.ok("finish")
        self.assertFalse(self.bench.exists())

    def test_failed_restore_of_a_run_directory_is_no_success(self):
        self.ok("record")
        self.ok("install")
        run = self.capture("p08-run1.log", "P08       4 ms SETUP wrote 16 package files under /p08-33333333")
        self.ok("restore", run)
        self.ok("install")
        (self.badge / "p08-33333333").mkdir()
        self.assertIn("deleting /p08-33333333 failed", self.stops("restore", run, fault="fail:rm:/p08-33333333"))
        self.assertIn("no verified restore", self.stops("finish"))
        self.ok("restore", run)
        self.ok("finish")

    def test_partial_install_is_restored_without_a_capture(self):
        """install stopped on its second file, before any run: the
        documented recovery is restore with no capture."""
        for owner in (False, True):
            with self.subTest(owner=owner):
                self.setUp()
                if owner:
                    self.owner_provisioning()
                before = self.snapshot()
                self.ok("record")
                for fault in ("fail:cp-to:/zeniba-ca.der", "corrupt:cp-to:/zeniba-ca.der" if owner else
                              "fail:cp-to:/zeniba-net.json"):
                    err = self.stops("install", fault=fault)
                    self.assertIn("run restore", err)
                    self.assertIn("no verified restore", self.stops("finish"))
                    self.ok("restore")
                    self.assertEqual(self.snapshot(), before)
                self.ok("finish")
                self.assertFalse(self.bench.exists())

    def test_partly_written_bench_file_is_left_for_the_operator(self):
        """A corrupted upload on a badge that had no such file is neither
        the owner's nor the bench's: restore leaves it and stops."""
        self.ok("record")
        self.stops("install", fault="corrupt:cp-to:/zeniba-ca.der")
        self.assertIn("not the file the bench installed", self.stops("restore"))
        self.assertTrue((self.badge / "zeniba-ca.der").exists())
        self.assertIn("no verified restore", self.stops("finish"))

    def test_install_needs_a_record_and_a_good_read_back(self):
        self.assertIn("run record first", self.stops("install"))
        self.ok("record")
        self.assertIn("did not read back the same", self.stops("install", fault="corrupt:cp-to:/zeniba-net.json"))

    def test_failed_restore_keeps_the_backup(self):
        self.owner_provisioning()
        self.ok("record")
        self.ok("install")
        run = self.capture("p08-run1.log", "x")
        self.assertIn("putting back /zeniba-net.json failed",
                      self.stops("restore", run, fault="fail:cp-to:/zeniba-net.json"))
        self.assertIn("no verified restore", self.stops("finish"))
        self.assertIn("not the original byte for byte",
                      self.stops("restore", run, fault="corrupt:cp-to:/zeniba-net.json"))
        self.assertIn("no verified restore", self.stops("finish"))
        self.assertEqual((self.bench / "original-zeniba-net.json").read_bytes(), OWNER_KEY)
        # A clean restore afterwards succeeds.
        self.ok("restore", run)
        self.assertEqual((self.badge / "zeniba-net.json").read_bytes(), OWNER_KEY)
        self.ok("finish")

    def test_foreign_file_is_not_deleted(self):
        self.ok("record")
        self.ok("install")
        (self.badge / "zeniba-ca.der").write_bytes(b"someone else's")
        self.assertIn("not the file the bench installed", self.stops("restore", self.capture("r.log", "x")))
        self.assertEqual((self.badge / "zeniba-ca.der").read_bytes(), b"someone else's")

    def test_finish_refuses_after_a_new_install(self):
        self.ok("record")
        self.ok("install")
        self.ok("restore", self.capture("r.log", "x"))
        self.ok("install")
        self.assertIn("no verified restore", self.stops("finish"))

    def test_failed_restore_preflight_is_no_success(self):
        """record, install, a verified restore, then a restore naming a
        capture that does not exist: the second restore stops before it
        touches the badge, but finish must not take the first success for
        it. cd397df ran this sequence as 0, 0, 0, 1, 0 and deleted the
        backups."""
        self.owner_provisioning()
        before = self.snapshot()
        run = self.capture("p08-run1.log", "P08       4 ms SETUP wrote 16 package files under /p08-44444444")
        codes = []
        for args in (("record",), ("install",), ("restore", run), ("restore", str(self.captures / "missing.log")),
                     ("finish",)):
            codes.append(self.bench_sh(*args).returncode)
        self.assertEqual(codes, [0, 0, 0, 1, 1])
        self.assertIn("not found", self.output[3])
        self.assertIn("no verified restore", self.output[4])
        self.assertFalse((self.bench / "restored").exists())
        self.assertEqual((self.bench / "original-zeniba-net.json").read_bytes(), OWNER_KEY)
        self.assertEqual((self.bench / "original-zeniba-ca.der").read_bytes(), OWNER_CA)
        self.assertTrue((self.bench / "littlefs" / "main.py").is_file())
        # Recovery: a restore with the right capture, then finish.
        (self.badge / "p08-44444444").mkdir()
        self.assertIn("/p08-44444444 deleted", self.ok("restore", run))
        self.assertEqual(self.snapshot(), before)
        self.ok("finish")
        self.assertFalse(self.bench.exists())

    def test_every_stopped_install_or_restore_voids_the_last_success(self):
        """Each check install and restore make before touching the badge,
        failing after a verified restore: finish refuses until a restore
        succeeds again."""
        self.owner_provisioning()
        before = self.snapshot()
        self.ok("record")
        self.ok("install")
        run = self.capture("r.log", "x")
        self.ok("restore", run)

        def bench_file_missing():
            (self.bench / "zeniba-ca.der").rename(self.bench / "ca.held")
            return lambda: (self.bench / "ca.held").rename(self.bench / "zeniba-ca.der")

        def bench_open():
            os.chmod(self.bench, 0o755)
            return lambda: os.chmod(self.bench, 0o700)

        def original_missing():
            (self.bench / "original-zeniba-net.json").rename(self.bench / "net.held")
            return lambda: (self.bench / "net.held").rename(self.bench / "original-zeniba-net.json")

        cases = (
            (("install",), bench_file_missing, "is missing"),
            (("install",), original_missing, "no original copy exists"),
            (("install",), bench_open, "mode 700"),
            (("restore", str(self.captures / "missing.log")), lambda: (lambda: None), "not found"),
            (("restore", run), bench_open, "mode 700"),
        )
        for args, breaks, why in cases:
            with self.subTest(args=args, why=why):
                mend = breaks()
                self.assertIn(why, self.stops(*args))
                mend()
                self.assertFalse((self.bench / "restored").exists())
                self.assertIn("no verified restore", self.stops("finish"))
                self.ok("restore", run)
                self.assertEqual(self.snapshot(), before)
        self.ok("finish")
        self.assertFalse(self.bench.exists())

    def test_install_or_restore_without_dev_voids_the_last_success(self):
        """After a verified restore, install or restore with DEV unset or
        empty stops before it reaches the badge, and finish must refuse.
        6412b67 checked DEV before voiding the marker, so finish deleted
        the backups."""
        self.owner_provisioning()
        before = self.snapshot()
        self.ok("record")
        self.ok("install")
        run = self.capture("r.log", "x")
        self.ok("restore", run)
        for args in (("install",), ("restore", run)):
            for dev in (None, ""):
                with self.subTest(args=args, dev=dev):
                    self.assertIn("set DEV", self.stops(*args, dev=dev))
                    self.assertFalse((self.bench / "restored").exists())
                    self.assertIn("no verified restore", self.stops("finish"))
                    self.assertEqual((self.bench / "original-zeniba-net.json").read_bytes(), OWNER_KEY)
                    self.assertEqual((self.bench / "original-zeniba-ca.der").read_bytes(), OWNER_CA)
                    self.assertTrue((self.bench / "littlefs" / "main.py").is_file())
                    self.assertEqual(self.snapshot(), before)
                    self.ok("restore", run)
        self.ok("finish")
        self.assertFalse(self.bench.exists())

    def test_missing_capture_and_open_directory(self):
        self.ok("record")
        self.assertIn("not found", self.stops("restore", str(self.captures / "missing.log")))
        os.chmod(self.bench, 0o755)
        self.assertIn("mode 700", self.stops("install"))
        os.chmod(self.bench, 0o700)


if __name__ == "__main__":
    unittest.main()

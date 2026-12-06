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

    def bench_sh(self, *args, fault=""):
        env = dict(os.environ, BENCH=str(self.bench), DEV="/dev/fake", FAKE_BADGE=str(self.badge),
                   FAKE_FAULT=fault, MPREMOTE="%s %s" % (sys.executable, FAKE))
        p = subprocess.run(["bash", str(BENCH_SH)] + list(args), env=env, capture_output=True, text=True)
        self.output.append(p.stdout + p.stderr)
        for secret in SECRETS:
            self.assertNotIn(secret, p.stdout + p.stderr, args)
        return p

    def ok(self, *args):
        p = self.bench_sh(*args)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def stops(self, *args, fault=""):
        p = self.bench_sh(*args, fault=fault)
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

    def test_unnamed_directory_is_left_and_stops_the_restore(self):
        self.ok("record")
        self.ok("install")
        (self.badge / "p08-22222222").mkdir()
        err = self.stops("restore", self.capture("p08-run1.log", "nothing"))
        self.assertIn("the root differs from the record", err)
        self.assertTrue((self.badge / "p08-22222222").is_dir())
        self.assertIn("no verified restore", self.stops("finish"))

    def test_failed_backup_stops_before_any_change(self):
        self.owner_provisioning()
        before = {n: (self.badge / n).read_bytes() for n in ("zeniba-net.json", "zeniba-ca.der")}
        self.assertIn("backup of /zeniba-net.json failed", self.stops("record", fault="fail:cp-from:/zeniba-net.json"))
        self.assertEqual({n: (self.badge / n).read_bytes() for n in before}, before)
        self.assertIn("backup of /p05 failed", self.stops_fresh("record", fault="fail:cp-from:/p05"))

    def stops_fresh(self, *args, fault=""):
        """stops() after forgetting an earlier record."""
        for p in self.bench.iterdir():
            if p.name.startswith(("root-", "original-", "littlefs", "readback")):
                if p.is_dir():
                    shutil.rmtree(p)
                else:
                    p.unlink()
        return self.stops(*args, fault=fault)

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

    def test_missing_capture_and_open_directory(self):
        self.ok("record")
        self.assertIn("not found", self.stops("restore", str(self.captures / "missing.log")))
        os.chmod(self.bench, 0o755)
        self.assertIn("mode 700", self.stops("install"))
        os.chmod(self.bench, 0o700)


if __name__ == "__main__":
    unittest.main()

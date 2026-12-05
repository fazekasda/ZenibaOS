# SPDX-License-Identifier: Apache-2.0
"""Regression tests for how `fixture.py certs` treats the state directory.

Every output is staged in a private directory and published by renaming or
hard-linking over its name. Preflight covers every output, including
dangling symlinks, before anything changes.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fixture

HOSTS = ["zeniba-fixture.test"]


def snapshot(directory: Path) -> dict:
    """Every entry with its type, inode and content (or link target)."""
    result = {}
    if not directory.exists():
        return result
    if not directory.is_dir():
        return {".": ("file", os.lstat(directory).st_ino, directory.read_bytes())}
    for entry in sorted(directory.iterdir()):
        st = os.lstat(entry)
        if stat.S_ISLNK(st.st_mode):
            result[entry.name] = ("link", os.readlink(entry))
        elif stat.S_ISDIR(st.st_mode):
            result[entry.name] = ("dir", st.st_ino, snapshot(entry))
        elif not stat.S_ISREG(st.st_mode):
            result[entry.name] = ("special", st.st_ino, stat.S_IFMT(st.st_mode))
        else:
            result[entry.name] = ("file", st.st_ino, stat.S_IMODE(st.st_mode), entry.read_bytes())
    return result


class CertOutputTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.outside = self.root / "outside"
        self.outside.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def generate(self, force=False):
        return fixture.generate_certs(self.state, HOSTS, [], days=1, force=force)

    def assertRefused(self, pattern, force=False):
        before = snapshot(self.state), snapshot(self.outside)
        with self.assertRaisesRegex(SystemExit, pattern):
            self.generate(force=force)
        self.assertEqual((snapshot(self.state), snapshot(self.outside)), before, "refusal must not change anything")

    def assertComplete(self, info):
        names = sorted(p.name for p in self.state.iterdir())
        self.assertEqual(names, sorted(fixture.CERT_OUTPUTS), "only the outputs, no staging leftovers")
        for name in fixture.CERT_OUTPUTS:
            st = os.lstat(self.state / name)
            self.assertTrue(stat.S_ISREG(st.st_mode), name)
            self.assertEqual(st.st_nlink, 1, name)
        for name in fixture.CERT_KEYS:
            self.assertEqual(stat.S_IMODE(os.stat(self.state / name).st_mode), 0o600, name)
        self.assertEqual(stat.S_IMODE(os.stat(self.state).st_mode), 0o700)
        recorded = json.loads((self.state / "certs.json").read_text())
        self.assertEqual(recorded, info)
        self.assertEqual(recorded["ca_sha256"], fixture.cert_fingerprint(self.state / "ca.crt"))
        self.assertEqual(recorded["trust_anchor_der"], str(self.state / "ca.der"))
        for variant in fixture.VARIANTS:
            fixture.server_context(self.state, variant)

    def test_fresh_directory(self):
        self.assertComplete(self.generate())

    def test_existing_set_refused_without_force(self):
        self.generate()
        self.assertRefused(r"already holds certificate outputs: ca\.key \(file\).*Pass --force")

    def test_any_single_output_refuses(self):
        # Previously only ca.crt was checked; a lone certs.json or key was overwritten.
        for name in fixture.CERT_OUTPUTS:
            with self.subTest(name=name):
                self.state.mkdir(mode=0o700, exist_ok=True)
                (self.state / name).write_text("keep me\n")
                self.assertRefused(rf"{name} \(file\)")
                (self.state / name).unlink()

    def test_dangling_symlink_refused_without_force(self):
        for name in ("good.key", "certs.json"):
            with self.subTest(name=name):
                self.state.mkdir(mode=0o700, exist_ok=True)
                target = self.outside / f"planted-{name}"
                (self.state / name).symlink_to(target)
                self.assertRefused(rf"{name} \(dangling symlink\)")
                self.assertFalse(os.path.lexists(target), "symlink target must not be created")
                (self.state / name).unlink()

    def test_force_replaces_symlinks_without_touching_targets(self):
        self.state.mkdir(mode=0o700)
        victim = self.outside / "victim"
        victim.write_text("do not overwrite\n")
        (self.state / "ca.key").symlink_to(victim)
        (self.state / "certs.json").symlink_to(victim)
        dangling = self.outside / "dangling-target"
        (self.state / "good.key").symlink_to(dangling)
        info = self.generate(force=True)
        self.assertComplete(info)
        self.assertEqual(victim.read_text(), "do not overwrite\n")
        self.assertFalse(os.path.lexists(dangling))

    def test_force_replaces_by_rename_not_in_place(self):
        self.generate()
        old_key = (self.state / "good.key").read_bytes()
        old_json = (self.state / "certs.json").read_bytes()
        os.link(self.state / "good.key", self.outside / "good.key.hardlink")
        os.link(self.state / "certs.json", self.outside / "certs.json.hardlink")
        info = self.generate(force=True)
        self.assertComplete(info)
        # A truncate-and-write would have changed the hard-linked copies too.
        self.assertEqual((self.outside / "good.key.hardlink").read_bytes(), old_key)
        self.assertEqual((self.outside / "certs.json.hardlink").read_bytes(), old_json)
        self.assertNotEqual((self.state / "good.key").read_bytes(), old_key)

    def test_directory_or_special_file_refuses_even_with_force(self):
        self.generate()
        (self.state / "certs.json").unlink()
        (self.state / "certs.json").mkdir()
        self.assertRefused(r"refusing to replace certs\.json \(directory\)", force=True)
        os.rmdir(self.state / "certs.json")
        os.mkfifo(self.state / "certs.json")
        self.assertRefused(r"refusing to replace certs\.json \(special file\)", force=True)

    def test_state_dir_that_is_a_file_refused(self):
        self.state.write_text("not a directory\n")
        self.assertRefused("exists and is not a directory", force=True)

    def test_generation_failure_leaves_existing_set(self):
        self.generate()
        before = snapshot(self.state)
        real_leaf = fixture._new_leaf

        def failing_leaf(name, *args, **kwargs):
            if name == "untrusted":
                raise SystemExit("openssl x509 failed: simulated")
            return real_leaf(name, *args, **kwargs)

        with mock.patch.object(fixture, "_new_leaf", failing_leaf), self.assertRaisesRegex(SystemExit, "simulated"):
            self.generate(force=True)
        self.assertEqual(snapshot(self.state), before)

    def test_output_appearing_during_generation_is_refused(self):
        real_stage = fixture._stage_certs

        def stage_then_intrude(work, state_dir, *args):
            info = real_stage(work, state_dir, *args)
            (state_dir / "good.crt").write_text("intruder\n")
            return info

        with mock.patch.object(fixture, "_stage_certs", stage_then_intrude), \
                self.assertRaisesRegex(SystemExit, r"good\.crt \(file\)"):  # fmt: skip
            self.generate()
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), ["good.crt"])
        self.assertEqual((self.state / "good.crt").read_text(), "intruder\n")

    def test_output_appearing_during_publish_rolls_back(self):
        real_link = os.link

        def racing_link(src, dst, **kwargs):
            if Path(dst).name == "good.crt":
                Path(dst).symlink_to(self.outside / "race-target")
            return real_link(src, dst, **kwargs)

        with mock.patch.object(fixture.os, "link", racing_link), \
                self.assertRaisesRegex(SystemExit, "could not publish certificates"):  # fmt: skip
            self.generate()
        # Entries published before the race are removed; the racer's link stays untouched.
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), ["good.crt"])
        self.assertEqual(os.readlink(self.state / "good.crt"), str(self.outside / "race-target"))
        self.assertFalse(os.path.lexists(self.outside / "race-target"))

    def test_cli_refuses_second_run_and_force_replaces(self):
        args = ["certs", "--state-dir", str(self.state)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fixture.main(args), 0)
            fingerprint = fixture.cert_fingerprint(self.state / "ca.crt")
            with self.assertRaisesRegex(SystemExit, "Pass --force"):
                fixture.main(args)
            self.assertEqual(fixture.main([*args, "--force"]), 0)
        self.assertNotEqual(fixture.cert_fingerprint(self.state / "ca.crt"), fingerprint)
        self.assertEqual(json.loads((self.state / "certs.json").read_text())["ca_sha256"],
                         fixture.cert_fingerprint(self.state / "ca.crt"))  # fmt: skip


if __name__ == "__main__":
    unittest.main()

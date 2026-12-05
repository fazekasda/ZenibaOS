# SPDX-License-Identifier: Apache-2.0
"""Regression tests for how `fixture.py certs` publishes into the state directory.

Each run builds a complete generation under generations/<id>/ and switches
the `current` symlink to it in one rename. The top-level names are fixed
symlinks through `current`. These tests check that refusals change nothing,
that an interrupted or failed run never leaves a mix of two sets, that
competing writers end with one coherent set, that the published set
serves TLS, and that `certs` never deletes or replaces anything it did not
create in the same run.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import io
import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import fixture

HERE = Path(__file__).resolve().parent
HOST = "zeniba-fixture.test"
HOSTS = [HOST]
# Which CA signs each certificate, and which key belongs to it.
SIGNED_BY = {"ca.crt": "ca.crt", "good.crt": "ca.crt", "wrong-host.crt": "ca.crt", "untrusted.crt": "rogue-ca.crt"}
KEY_OF = {"ca.crt": "ca.key", "good.crt": "good.key", "wrong-host.crt": "wrong-host.key",
          "untrusted.crt": "untrusted.key"}  # fmt: skip


class Crash(BaseException):
    """Stands in for a kill: not an OSError, so ordinary error handling does not catch it."""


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


def openssl_verify(ca: Path, cert: Path) -> bool:
    result = subprocess.run(["openssl", "verify", "-CAfile", str(ca), str(cert)], capture_output=True, text=True)
    return result.returncode == 0


def readable_set(directory: Path) -> dict[str, bytes]:
    """Contents of every output that opens through `directory`, following symlinks."""
    found = {}
    for name in fixture.CERT_OUTPUTS:
        with contextlib.suppress(FileNotFoundError):
            found[name] = (directory / name).read_bytes()
    return found


def coherence_errors(directory: Path) -> list[str]:
    """Every pair of readable outputs that does not belong together."""
    errors = []
    present = {name for name in fixture.CERT_OUTPUTS if (directory / name).exists()}
    for cert, ca in SIGNED_BY.items():
        if {cert, ca} <= present and not openssl_verify(directory / ca, directory / cert):
            errors.append(f"{cert} not signed by {ca}")
        key = KEY_OF[cert]
        if {cert, key} <= present:
            try:
                ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(directory / cert, directory / key)
            except ssl.SSLError:
                errors.append(f"{key} does not match {cert}")
    if {"ca.crt", "ca.der"} <= present:
        der = ssl.PEM_cert_to_DER_cert((directory / "ca.crt").read_text())
        if der != (directory / "ca.der").read_bytes():
            errors.append("ca.der differs from ca.crt")
    if {"ca.crt", "certs.json"} <= present:
        recorded = json.loads((directory / "certs.json").read_text())
        if recorded["ca_sha256"] != fixture.cert_fingerprint(directory / "ca.crt"):
            errors.append("certs.json ca_sha256 does not match ca.crt")
    return errors


def flat_legacy_set(root: Path) -> Path:
    """A state directory as an older version of this tool left it: plain files, no `current`."""
    scratch = root / "legacy-build"
    fixture.generate_certs(scratch, HOSTS, ["127.0.0.1"], days=1, force=False)
    legacy = root / "legacy"
    legacy.mkdir(mode=0o700)
    for name in fixture.CERT_OUTPUTS:
        shutil.copy2(scratch / name, legacy / name)
    shutil.rmtree(scratch)
    return legacy


def run_certs_cli(state: Path, *extra) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    args = ["certs", "--state-dir", str(state), "--ip", "127.0.0.1", "--days", "1", *extra]
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fixture.main(args)
    return code, out.getvalue(), err.getvalue()


class StateDirTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.outside = self.root / "outside"
        self.outside.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def generate(self, force=False, state=None):
        return fixture.generate_certs(state or self.state, HOSTS, ["127.0.0.1"], days=1, force=force)

    def assertRefused(self, pattern, force=False):
        before = snapshot(self.state), snapshot(self.outside)
        with self.assertRaisesRegex(SystemExit, pattern):
            self.generate(force=force)
        self.assertEqual((snapshot(self.state), snapshot(self.outside)), before, "refusal must not change anything")

    def assertCoherent(self, directory=None):
        directory = directory or self.state
        self.assertEqual(coherence_errors(directory), [], f"mixed set in {directory}")
        if os.path.lexists(directory / fixture.CURRENT):
            pinned = fixture.resolve_generation(directory)
            self.assertEqual(coherence_errors(pinned), [], f"mixed set in {pinned}")

    def assertComplete(self, info):
        gen = fixture.resolve_generation(self.state)
        self.assertEqual(gen.name, info["generation"])
        self.assertEqual(os.readlink(self.state / fixture.CURRENT), f"generations/{info['generation']}")
        names = sorted(p.name for p in self.state.iterdir())
        expected = sorted([*fixture.CERT_OUTPUTS, fixture.CURRENT, fixture.GENERATIONS, fixture.LOCK])
        self.assertEqual(names, expected, "only the published names, no staging leftovers")
        for name in fixture.CERT_OUTPUTS:
            self.assertEqual(os.readlink(self.state / name), f"current/{name}", name)
            st = os.lstat(gen / name)
            self.assertTrue(stat.S_ISREG(st.st_mode), name)
            self.assertEqual(st.st_nlink, 1, name)
        self.assertEqual(sorted(p.name for p in gen.iterdir()), sorted(fixture.CERT_OUTPUTS))
        for name in fixture.CERT_KEYS:
            self.assertEqual(stat.S_IMODE(os.stat(gen / name).st_mode), 0o600, name)
        for directory in (self.state, self.state / fixture.GENERATIONS, gen):
            self.assertEqual(stat.S_IMODE(os.stat(directory).st_mode), 0o700, directory)
        staging = [p.name for p in (self.state / fixture.GENERATIONS).iterdir() if p.name.startswith(".")]
        self.assertEqual(staging, [], "no staging directories left behind")
        recorded = json.loads((self.state / "certs.json").read_text())
        self.assertEqual(recorded, info)
        self.assertEqual(recorded["ca_sha256"], fixture.cert_fingerprint(self.state / "ca.crt"))
        self.assertEqual(recorded["trust_anchor_der"], str(self.state / "ca.der"))
        self.assertCoherent()
        for variant in fixture.VARIANTS:
            fixture.server_context(self.state, variant)

    def assertServesTls(self, state=None):
        """The published `good` certificate verifies against the published CA over a real handshake."""
        state = state or self.state
        log = fixture.EventLog(stream=io.StringIO())
        server = fixture.make_server(state, "good", "127.0.0.1", 0, log)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            fetcher = fixture.Fetcher(state / "ca.crt", HOST, server.server_address[1], connect="127.0.0.1")
            params = {"size": 4096, "seed": "certs", "chunk": 1024, "first_pause_ms": 0, "interval_ms": 0}
            result = fetcher.fetch(f"tls-{time.monotonic_ns()}", params)
            self.assertEqual(result["sha256"], fixture.manifest(4096, "certs")["sha256"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)
        return server.generation


class CertOutputTest(StateDirTest):
    def test_fresh_directory(self):
        info = self.generate()
        self.assertComplete(info)
        self.assertEqual(self.assertServesTls(), info["generation"])

    def test_existing_set_refused_without_force(self):
        self.generate()
        self.assertRefused(r"already holds certificate outputs: ca\.key \(symlink\).*current \(symlink\).*Pass --force")

    def test_any_single_output_refuses(self):
        # Previously only ca.crt was checked; a lone certs.json or key was overwritten.
        for name in (*fixture.CERT_OUTPUTS, fixture.CURRENT):
            with self.subTest(name=name):
                self.state.mkdir(mode=0o700, exist_ok=True)
                (self.state / name).write_text("keep me\n")
                self.assertRefused(rf"{name} \(file\)")
                (self.state / name).unlink()

    def test_dangling_symlink_refused_without_force(self):
        for name in ("good.key", "certs.json", fixture.CURRENT):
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
        victim_dir = self.outside / "victim-dir"
        victim_dir.mkdir()
        (self.state / "ca.key").symlink_to(victim)
        (self.state / "certs.json").symlink_to(victim)
        (self.state / fixture.CURRENT).symlink_to(victim_dir)
        dangling = self.outside / "dangling-target"
        (self.state / "good.key").symlink_to(dangling)
        info = self.generate(force=True)
        self.assertComplete(info)
        self.assertEqual(victim.read_text(), "do not overwrite\n")
        self.assertEqual(list(victim_dir.iterdir()), [])
        self.assertFalse(os.path.lexists(dangling))

    def test_force_never_rewrites_published_files(self):
        first = self.generate()
        old_gen = fixture.resolve_generation(self.state)
        old = snapshot(old_gen)
        os.link(self.state / "good.key", self.outside / "good.key.hardlink")
        old_key = (self.outside / "good.key.hardlink").read_bytes()
        info = self.generate(force=True)
        self.assertComplete(info)
        self.assertNotEqual(info["generation"], first["generation"])
        # The replaced generation is kept, unchanged, for readers that pinned it.
        self.assertEqual(snapshot(old_gen), old)
        self.assertEqual((self.outside / "good.key.hardlink").read_bytes(), old_key)
        self.assertNotEqual((self.state / "good.key").read_bytes(), old_key)

    def test_force_keeps_every_earlier_generation(self):
        ids = [self.generate()["generation"]]
        for _ in range(3):
            ids.append(self.generate(force=True)["generation"])
        kept = sorted(p.name for p in (self.state / fixture.GENERATIONS).iterdir())
        self.assertEqual(kept, sorted(ids))
        for gen_id in ids:
            self.assertCoherent(self.state / fixture.GENERATIONS / gen_id)

    def test_flat_legacy_set_refused_without_force_and_migrated_with_it(self):
        legacy = flat_legacy_set(self.root)
        self.state = legacy
        self.assertCoherent()
        self.assertRefused(r"already holds certificate outputs: ca\.key \(file\)")
        # The server still reads an old flat layout in place.
        self.assertIsNone(self.assertServesTls())
        old_ca = (legacy / "ca.crt").read_bytes()
        info = self.generate(force=True)
        self.assertComplete(info)
        self.assertNotEqual((legacy / "ca.crt").read_bytes(), old_ca)
        self.assertEqual(self.assertServesTls(), info["generation"])

    def test_directory_or_special_file_refuses_even_with_force(self):
        self.generate()
        for name in ("certs.json", fixture.CURRENT):
            with self.subTest(name=name):
                target = os.readlink(self.state / name)
                (self.state / name).unlink()
                (self.state / name).mkdir()
                self.assertRefused(rf"refusing to replace {name} \(directory\)", force=True)
                os.rmdir(self.state / name)
                os.mkfifo(self.state / name)
                self.assertRefused(rf"refusing to replace {name} \(special file\)", force=True)
                (self.state / name).unlink()
                (self.state / name).symlink_to(target)

    def test_generations_that_is_not_a_directory_refuses(self):
        self.generate()
        real = self.state / fixture.GENERATIONS
        real.rename(self.state / "moved")
        for make in (lambda p: p.write_text("x"), lambda p: p.symlink_to(self.outside)):
            with self.subTest(make=make):
                make(real)
                self.assertRefused(r"refusing to use .*generations", force=True)
                real.unlink()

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
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), [fixture.LOCK, fixture.GENERATIONS, "good.crt"])
        self.assertEqual(list((self.state / fixture.GENERATIONS).iterdir()), [])
        self.assertEqual((self.state / "good.crt").read_text(), "intruder\n")

    def test_output_appearing_during_publish_rolls_back(self):
        real_symlink = os.symlink

        def racing_symlink(src, dst, *args, **kwargs):
            if Path(dst).name == "good.crt":
                real_symlink(self.outside / "race-target", dst)
            return real_symlink(src, dst, *args, **kwargs)

        with mock.patch.object(fixture.os, "symlink", racing_symlink), \
                self.assertRaisesRegex(SystemExit, "could not publish certificates"):  # fmt: skip
            self.generate()
        # Links published before the race are removed; the racer's link stays untouched.
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), [fixture.LOCK, fixture.GENERATIONS, "good.crt"])
        self.assertEqual(list((self.state / fixture.GENERATIONS).iterdir()), [])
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


class InterruptedPublishTest(StateDirTest):
    """Stop `certs --force` at each rename it makes and check what readers see.

    The reviewer's failure stopped a flat-file publish at good.crt and left
    the CA and certs.json from one set beside the server key and certificate
    from another. Here every rename is a possible stopping point.
    """

    def interrupt_each_step(self, prepare, exc_type):
        step = 0
        while True:
            step += 1
            with self.subTest(step=step):
                self._tmp.cleanup()
                self.state.mkdir(parents=True)
                self.outside.mkdir()
                prepare()
                old = readable_set(self.state)
                gens = self.state / fixture.GENERATIONS
                old_generations = {p.name for p in gens.iterdir()} if gens.is_dir() else set()
                calls = 0
                real_replace, real_rename = os.replace, fixture._rename_noreplace

                def stop_at_step(real):
                    def wrapped(src, dst, *args, **kwargs):
                        nonlocal calls
                        calls += 1
                        if calls == step:
                            raise exc_type(f"simulated stop at {Path(dst).name}")
                        return real(src, dst, *args, **kwargs)

                    return wrapped

                with mock.patch.object(fixture.os, "replace", stop_at_step(real_replace)), \
                        mock.patch.object(fixture, "_rename_noreplace", stop_at_step(real_rename)):  # fmt: skip
                    try:
                        info = self.generate(force=True)
                    except (exc_type, SystemExit):
                        info = None
                self.assertCoherent()
                seen = readable_set(self.state)
                if info is None:
                    # Every file a reader can open still comes from the old set.
                    self.assertEqual({n: old[n] for n in seen}, seen)
                    # A failed run removes its own staging or generation directory.
                    self.assertEqual(
                        [p.name for p in (self.state / fixture.GENERATIONS).iterdir()
                         if p.name not in old_generations],
                        [], "the failed run left its own directory behind",
                    )  # fmt: skip
                    # The next run repairs the directory.
                    info = self.generate(force=True)
                self.assertComplete(info)
                if calls < step:
                    return step

    def test_interrupted_force_over_published_set(self):
        steps = self.interrupt_each_step(lambda: self.generate(), Crash)
        self.assertEqual(steps, 3, "rename of the staged generation and of `current`, then success")

    def test_failed_force_over_published_set(self):
        self.interrupt_each_step(lambda: self.generate(), OSError)

    def test_interrupted_migration_from_flat_legacy_set(self):
        def legacy():
            built = flat_legacy_set(self.root)
            for name in fixture.CERT_OUTPUTS:
                os.replace(built / name, self.state / name)
            built.rmdir()

        steps = self.interrupt_each_step(legacy, Crash)
        self.assertEqual(steps, len(fixture.CERT_OUTPUTS) + 3)

    def test_failed_migration_from_flat_legacy_set(self):
        def legacy():
            built = flat_legacy_set(self.root)
            for name in fixture.CERT_OUTPUTS:
                os.replace(built / name, self.state / name)
            built.rmdir()

        self.interrupt_each_step(legacy, OSError)

    def test_reader_pinned_to_replaced_generation_stays_coherent(self):
        self.generate()
        pinned = fixture.resolve_generation(self.state)
        before = snapshot(pinned)
        self.generate(force=True)
        self.assertNotEqual(fixture.resolve_generation(self.state), pinned)
        self.assertEqual(snapshot(pinned), before)
        self.assertCoherent(pinned)
        self.assertFalse(openssl_verify(self.state / "ca.crt", pinned / "good.crt"), "the new CA replaced the old")


class RetentionTest(StateDirTest):
    """`certs` deletes nothing it did not create in the same run.

    Earlier generations, staging directories of killed runs, temporary links
    and anything a person put under the state directory all stay as they are.
    """

    def plant(self, entries: dict[str, dict[str, bytes]]) -> None:
        gens = self.state / fixture.GENERATIONS
        for name, files in entries.items():
            (gens / name).mkdir(parents=True, exist_ok=True)
            for rel, data in files.items():
                (gens / name / rel).parent.mkdir(parents=True, exist_ok=True)
                (gens / name / rel).write_bytes(data)

    def test_unrelated_and_leftover_entries_survive(self):
        self.generate()
        gens = self.state / fixture.GENERATIONS
        self.plant({
            # Generation-shaped, holding only a name this tool also writes.
            "20200101T000000Z-0000ca00": {"ca.crt": b"someone else's CA\n"},
            "20200101T000000Z-00000000": {"ca.crt": b"x", "notes.txt": b"mine\n"},
            "20200101T000000Z-11111111": {"sub/deep.txt": b"mine\n"},
            ".staging-not-a-fixture": {"user-data": b"precious\n"},
            # A staging directory of a killed run, with what openssl had written so far.
            ".staging-k1ll_3d0": {"ca.key": b"partial\n", "good.csr": b"partial\n"},
            "my-backups": {"ca.key": b"old key\n"},
        })  # fmt: skip
        linked = gens / "20200101T000000Z-22222222"
        linked.mkdir()
        (linked / "ca.key").symlink_to(self.outside / "victim")
        (self.outside / "victim").write_text("keep\n")
        (gens / "20200101T000000Z-33333333").write_text("a file, not a directory\n")
        for name, target in ((".good.crt.0123abcd.tmp", "current/good.crt"),
                             (".current.0123abcd.tmp", "generations/20260101T000000Z-0123abcd"),
                             (".notes.0123abcd.tmp", str(self.outside / "victim"))):  # fmt: skip
            (self.state / name).symlink_to(target)
        before = snapshot(self.state), snapshot(self.outside)
        ids = [self.generate(force=True)["generation"] for _ in range(3)]
        after = snapshot(self.state), snapshot(self.outside)
        new = {name for name in after[0]["generations"][2] if name in ids}
        self.assertEqual(new, set(ids))
        for name in ids:
            del after[0]["generations"][2][name]
        # Only `current` and the published links changed at the top level.
        for state in (before[0], after[0]):
            state.pop(fixture.CURRENT, None)
            state.pop(fixture.LOCK, None)
        self.assertEqual(after, before, "certs must not touch entries it did not create in this run")
        self.assertCoherent()
        self.assertServesTls()

    def test_unreadable_remnants_do_not_change_the_outcome(self):
        code = run_certs_cli(self.state)[0]
        self.assertEqual(code, 0)
        gens = self.state / fixture.GENERATIONS
        self.plant({"20200101T000000Z-0bad0bad": {"ca.crt": b"x"}, "private": {"diary.txt": b"mine\n"}})
        locked = [gens / "20200101T000000Z-0bad0bad", gens / "private"]
        (gens / "private" / "diary.txt").chmod(0)
        (self.state / ".good.crt.0bad0bad.tmp").symlink_to(gens / "private" / "diary.txt")
        for directory in locked:
            directory.chmod(0)
        try:
            if os.access(locked[0], os.R_OK):
                self.skipTest("running with privileges that ignore file modes")
            code, out, err = run_certs_cli(self.state, "--force")
        finally:
            for directory in locked:
                directory.chmod(0o700)
        self.assertEqual(code, 0, err)
        printed = json.loads(out)
        self.assertEqual(printed["status"], "active")
        self.assertEqual(err, "")
        self.assertEqual(os.readlink(self.state / ".good.crt.0bad0bad.tmp"), str(gens / "private" / "diary.txt"))
        self.assertEqual((gens / "20200101T000000Z-0bad0bad" / "ca.crt").read_bytes(), b"x")
        self.assertEqual((gens / "private" / "diary.txt").stat().st_mode & 0o777, 0)
        self.assertEqual(fixture.resolve_generation(self.state).name, printed["generation"])
        self.assertCoherent()


class GenerationCollisionTest(StateDirTest):
    """A generation ID that is already taken never costs the existing entry anything."""

    TAKEN = "20261205T000000Z-fa411e00"

    def family_photo(self, empty=False) -> Path:
        taken = self.state / fixture.GENERATIONS / self.TAKEN
        taken.mkdir(parents=True)
        if not empty:
            (taken / "family-photo.jpg").write_bytes(b"\xff\xd8 not a certificate\n")
        return taken

    def test_taken_id_is_skipped(self):
        for empty in (False, True):
            with self.subTest(empty=empty):
                self._tmp.cleanup()
                self.outside.mkdir(parents=True)
                taken = self.family_photo(empty)
                before = snapshot(taken)
                real = fixture._new_generation_id
                ids = iter([self.TAKEN])
                with mock.patch.object(fixture, "_new_generation_id", lambda: next(ids, None) or real()):
                    info = self.generate()
                self.assertNotEqual(info["generation"], self.TAKEN)
                self.assertEqual(snapshot(taken), before)
                self.assertCoherent()

    def test_every_id_taken_refuses(self):
        taken = self.family_photo()
        before = snapshot(self.state)
        with mock.patch.object(fixture, "_new_generation_id", lambda: self.TAKEN), \
                self.assertRaisesRegex(SystemExit, "unused generation ID"):  # fmt: skip
            self.generate()
        self.assertEqual(snapshot(taken), before["generations"][2][self.TAKEN][2])

    def collide_during_staging(self, empty: bool) -> None:
        self.generate()
        old = fixture.resolve_generation(self.state).name
        real_stage = fixture._stage_certs

        def stage_then_collide(work, state_dir, gen_id, *args):
            info = real_stage(work, state_dir, gen_id, *args)
            taken = state_dir / fixture.GENERATIONS / gen_id
            taken.mkdir()
            if not empty:
                (taken / "family-photo.jpg").write_bytes(b"\xff\xd8 not a certificate\n")
            return info

        before = snapshot(self.state)
        with mock.patch.object(fixture, "_stage_certs", stage_then_collide), \
                self.assertRaisesRegex(SystemExit, r"could not stage.*File exists.*`current` was not changed"):  # fmt: skip
            self.generate(force=True)
        after = snapshot(self.state)
        gens_after = after["generations"][2]
        (collided,) = set(gens_after) - set(before["generations"][2])
        self.assertEqual(gens_after.pop(collided)[2],
                         {} if empty else {"family-photo.jpg": mock.ANY})  # fmt: skip
        if not empty:
            self.assertEqual((self.state / fixture.GENERATIONS / collided / "family-photo.jpg").read_bytes(),
                             b"\xff\xd8 not a certificate\n")  # fmt: skip
        self.assertEqual(after, before, "the staging directory is gone and nothing else changed")
        self.assertEqual(fixture.resolve_generation(self.state).name, old)

    def test_collision_during_staging_keeps_the_destination(self):
        for empty in (False, True):
            with self.subTest(empty=empty):
                self._tmp.cleanup()
                self.outside.mkdir(parents=True)
                self.collide_during_staging(empty)


class _NoRenameat2Libc:
    """A C library without renameat2. Looking it up calls `on_lookup` first."""

    def __init__(self, on_lookup):
        self.on_lookup = on_lookup

    def __getattr__(self, name):
        if name == "renameat2":
            self.on_lookup()
        raise AttributeError(name)


class UnsupportedAtomicRenameTest(StateDirTest):
    """Without renameat2(RENAME_NOREPLACE), `certs` stops before publishing.

    An earlier version checked the destination and then called os.rename,
    which replaces an empty directory created in between. Another process
    claims generations/<id> with an empty directory either when the atomic
    rename turns out to be unavailable, or in that check/use window: right
    before any rename or replace of the staging directory. Such a rename
    fails the test.
    """

    def run_unsupported(self, make_libc, claim_when_unsupported: bool):
        self.generate()
        old = fixture.resolve_generation(self.state).name
        generations = self.state / fixture.GENERATIONS
        real_new_id = fixture._new_generation_id
        ids: list[str] = []
        claimed: list[Path] = []
        moved: list = []

        def new_id():
            ids.append(real_new_id())
            return ids[-1]

        def claim():
            if not claimed:
                dst = generations / ids[-1]
                dst.mkdir()
                claimed.append(dst)

        def guarded(real):
            def call(src, dst, *args, **kwargs):
                src = Path(os.fsdecode(src))
                if src.parent == generations and src.name.startswith(fixture.STAGING_PREFIX):
                    claim()  # lands after any check, just before the rename
                    moved.append((real.__name__, src, Path(os.fsdecode(dst))))
                    raise AssertionError(f"{real.__name__} of the staging directory without RENAME_NOREPLACE")
                return real(src, dst, *args, **kwargs)
            return call

        on_unsupported = claim if claim_when_unsupported else (lambda: None)
        before = snapshot(self.state)
        with mock.patch.object(fixture, "_new_generation_id", new_id), \
                mock.patch.object(fixture.ctypes, "CDLL", lambda *a, **k: make_libc(on_unsupported)), \
                mock.patch.object(fixture.os, "rename", guarded(os.rename)), \
                mock.patch.object(fixture.os, "replace", guarded(os.replace)), \
                self.assertRaisesRegex(SystemExit, r"could not stage.*atomic no-replace rename.*--state-dir.*"
                                       r"`current` was not changed"):  # fmt: skip
            self.generate(force=True)
        self.assertEqual(moved, [])
        after = snapshot(self.state)
        self.assertEqual([p.name for p in generations.iterdir() if p.name.startswith(fixture.STAGING_PREFIX)], [],
                         "the run removed its own staging directory")  # fmt: skip
        if claimed:
            (dst,) = claimed
            self.assertEqual(after["generations"][2].pop(dst.name)[::2], ("dir", {}),
                             "the claimed destination is still an empty directory")  # fmt: skip
        self.assertEqual(after, before, "nothing else changed")
        self.assertEqual(fixture.resolve_generation(self.state).name, old)

    def cases(self):
        def rejecting(err):
            def make_libc(on_unsupported):
                def renameat2(*args):
                    on_unsupported()
                    ctypes.set_errno(err)
                    return -1
                return types.SimpleNamespace(renameat2=renameat2)
            return make_libc

        yield "no renameat2", _NoRenameat2Libc
        for err in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            yield errno.errorcode[err], rejecting(err)

    def test_unsupported_atomic_rename_fails_closed(self):
        for name, make_libc in self.cases():
            for claim_when_unsupported in (True, False):
                with self.subTest(name, claim_when_unsupported=claim_when_unsupported):
                    self._tmp.cleanup()
                    self.outside.mkdir(parents=True)
                    self.run_unsupported(make_libc, claim_when_unsupported)


class ReaderLockTest(StateDirTest):
    """`serve` holds a shared lock from resolving `current` until both files are loaded."""

    def pause_reader_and_rotate(self, rotations: int):
        """Stop make_server between resolving and loading, try `rotations` runs of certs --force.

        Returns what the reader loaded, the files it pinned at resolution time,
        and whether the writer finished before the reader let go.
        """
        real_context_from = fixture._context_from
        resolved, release = threading.Event(), threading.Event()
        seen: dict = {}

        def paused_context_from(source, variant):
            seen["pinned"] = {n: (source / n).read_bytes() for n in ("good.crt", "good.key")}
            resolved.set()
            release.wait(60)
            seen["loaded"] = {n: (source / n).read_bytes() for n in ("good.crt", "good.key")}
            return real_context_from(source, variant)

        servers = []

        def reader():
            try:
                servers.append(fixture.make_server(self.state, "good", "127.0.0.1", 0,
                                                   fixture.EventLog(stream=io.StringIO())))  # fmt: skip
            except BaseException as exc:  # noqa: BLE001 - reported to the test thread
                seen["error"] = exc

        def writer():
            for _ in range(rotations):
                self.generate(force=True)

        with mock.patch.object(fixture, "_context_from", paused_context_from):
            reader_thread = threading.Thread(target=reader)
            reader_thread.start()
            self.assertTrue(resolved.wait(30))
            writer_thread = threading.Thread(target=writer)
            writer_thread.start()
            # Without the lock the writer finishes in well under this time.
            writer_thread.join(10)
            seen["writer_finished_first"] = not writer_thread.is_alive()
            release.set()
            reader_thread.join(30)
        writer_thread.join(120)
        self.assertFalse(writer_thread.is_alive())
        for server in servers:
            server.server_close()
        return seen, servers

    def test_rotations_wait_for_a_loading_reader(self):
        first = self.generate()
        seen, servers = self.pause_reader_and_rotate(rotations=2)
        self.assertNotIn("error", seen)
        self.assertFalse(seen["writer_finished_first"], "certs must wait for the reader's shared lock")
        self.assertEqual(seen["loaded"], seen["pinned"])
        self.assertEqual(servers[0].generation, first["generation"])
        # Both rotations ran afterwards. The server's generation stays on disk.
        self.assertNotEqual(fixture.resolve_generation(self.state).name, first["generation"])
        self.assertCoherent(self.state / fixture.GENERATIONS / first["generation"])
        self.assertCoherent()

    def test_legacy_migration_waits_for_a_loading_reader(self):
        self.state = flat_legacy_set(self.root)
        seen, servers = self.pause_reader_and_rotate(rotations=1)
        self.assertNotIn("error", seen)
        self.assertFalse(seen["writer_finished_first"], "migration must wait for the reader's shared lock")
        self.assertEqual(seen["loaded"], seen["pinned"])
        self.assertIsNone(servers[0].generation)
        self.assertCoherent()

    def test_running_server_does_not_block_certs(self):
        self.generate()
        server = fixture.make_server(self.state, "good", "127.0.0.1", 0, fixture.EventLog(stream=io.StringIO()))
        try:
            done = threading.Event()
            thread = threading.Thread(target=lambda: (self.generate(force=True), done.set()))
            thread.start()
            self.assertTrue(done.wait(60), "a listening server must not hold the lock")
            thread.join()
        finally:
            server.server_close()


class SyncFailureTest(StateDirTest):
    """A failure before `current` changes is an ordinary error; after it, the new set is active."""

    def run_certs(self, *extra):
        return run_certs_cli(self.state, *extra)

    def test_sync_failure_after_switch_reports_active_rotation(self):
        code, out, _ = self.run_certs()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["status"], "active")
        old = json.loads((self.state / "certs.json").read_text())
        real_fsync_dir = fixture._fsync_dir

        def failing_fsync_dir(path):
            if Path(path) == self.state:
                raise OSError(5, "simulated EIO")
            return real_fsync_dir(path)

        with mock.patch.object(fixture, "_fsync_dir", failing_fsync_dir):
            code, out, err = self.run_certs("--force")
        self.assertEqual(code, fixture.EXIT_ACTIVE_NOT_DURABLE)
        printed = json.loads(out)
        self.assertEqual(printed["status"], "active-not-durable")
        self.assertIn(f"generation {printed['generation']} is ACTIVE", err)
        self.assertIn("simulated EIO", err)
        # The new CA really is what readers get now.
        self.assertNotEqual(printed["generation"], old["generation"])
        self.assertEqual(fixture.resolve_generation(self.state).name, printed["generation"])
        self.assertEqual(fixture.cert_fingerprint(self.state / "ca.crt"), printed["ca_sha256"])
        self.assertCoherent()
        self.assertEqual(self.assertServesTls(), printed["generation"])
        # The next healthy run completes normally.
        code, out, _ = self.run_certs("--force")
        self.assertEqual(code, 0)
        self.assertComplete({k: v for k, v in json.loads(out).items() if k != "status"})

    def test_failure_before_switch_is_an_ordinary_error(self):
        self.run_certs()
        old = json.loads((self.state / "certs.json").read_text())
        real_replace = os.replace

        def failing_replace(src, dst, *args, **kwargs):
            if Path(dst).name == fixture.CURRENT:
                raise OSError(5, "simulated EIO")
            return real_replace(src, dst, *args, **kwargs)

        with mock.patch.object(fixture.os, "replace", failing_replace), \
                self.assertRaisesRegex(SystemExit, r"simulated EIO.*`current` was not changed.*not active"):  # fmt: skip
            self.run_certs("--force")
        self.assertEqual(fixture.resolve_generation(self.state).name, old["generation"])
        self.assertEqual(json.loads((self.state / "certs.json").read_text()), old)

    def test_staging_sync_failure_is_an_ordinary_error(self):
        self.run_certs()
        old = snapshot(self.state)
        real_fsync_dir = fixture._fsync_dir

        def failing_fsync_dir(path):
            if Path(path) == self.state / fixture.GENERATIONS:
                raise OSError(5, "simulated EIO")
            return real_fsync_dir(path)

        with mock.patch.object(fixture, "_fsync_dir", failing_fsync_dir), \
                self.assertRaisesRegex(SystemExit, r"could not stage.*`current` was not changed"):  # fmt: skip
            self.run_certs("--force")
        self.assertEqual(snapshot(self.state), old, "the staged generation is removed again")


class CompetingWritersTest(StateDirTest):
    def run_cli(self, *extra):
        return subprocess.Popen(
            [sys.executable, str(HERE / "fixture.py"), "certs", "--state-dir", str(self.state),
             "--ip", "127.0.0.1", "--days", "1", *extra],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip

    def test_concurrent_force_runs_end_with_one_coherent_set(self):
        self.generate()
        for round_ in range(3):
            with self.subTest(round=round_):
                procs = [self.run_cli("--force") for _ in range(3)]
                outputs = [p.communicate(timeout=120) for p in procs]
                self.assertEqual([p.returncode for p in procs], [0, 0, 0], outputs)
                printed = {json.loads(out)["generation"] for out, _ in outputs}
                self.assertEqual(len(printed), 3, "each run publishes its own generation")
                info = json.loads((self.state / "certs.json").read_text())
                self.assertIn(info["generation"], printed)
                self.assertComplete(info)
                self.assertEqual(self.assertServesTls(), info["generation"])

    def test_concurrent_first_runs_publish_exactly_one_set(self):
        procs = [self.run_cli() for _ in range(3)]
        outputs = [p.communicate(timeout=120) for p in procs]
        codes = sorted(p.returncode for p in procs)
        self.assertEqual(codes[0], 0, outputs)
        self.assertTrue(all(code != 0 for code in codes[1:]), outputs)
        self.assertTrue(any("already holds certificate outputs" in err for _, err in outputs), outputs)
        self.assertComplete(json.loads((self.state / "certs.json").read_text()))
        self.assertServesTls()

    def test_second_writer_waits_for_the_first(self):
        self.generate()
        real_stage = fixture._stage_certs
        second: dict = {}
        started = threading.Event()

        def run_second():
            started.set()
            second["info"] = self.generate(force=True)

        thread = threading.Thread(target=run_second)

        def stage_and_race(work, state_dir, *args):
            info = real_stage(work, state_dir, *args)
            if not thread.is_alive() and "info" not in second:
                thread.start()
                started.wait(5)
                time.sleep(0.5)
                self.assertTrue(thread.is_alive(), "second writer must block on the lock")
                self.assertNotIn("info", second)
            return info

        with mock.patch.object(fixture, "_stage_certs", stage_and_race):
            first = self.generate(force=True)
            thread.join(60)
        self.assertFalse(thread.is_alive())
        current = json.loads((self.state / "certs.json").read_text())
        self.assertEqual(current, second["info"], "the writer that took the lock last wins")
        self.assertNotEqual(first["generation"], current["generation"])
        self.assertComplete(current)


if __name__ == "__main__":
    unittest.main()

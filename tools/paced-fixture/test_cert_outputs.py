# SPDX-License-Identifier: Apache-2.0
"""Regression tests for how `fixture.py certs` publishes into the state directory.

Each run builds a complete generation under generations/<id>/ and switches
the `current` symlink to it in one rename. The top-level names are fixed
symlinks through `current`. These tests check that refusals change nothing,
that an interrupted or failed run never leaves a mix of two sets, that
competing writers end with one coherent set, and that the published set
serves TLS.
"""

from __future__ import annotations

import contextlib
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

    def test_force_keeps_only_current_and_previous_generation(self):
        ids = [self.generate()["generation"]]
        for _ in range(3):
            ids.append(self.generate(force=True)["generation"])
        kept = sorted(p.name for p in (self.state / fixture.GENERATIONS).iterdir())
        self.assertEqual(kept, sorted(ids[-2:]))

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
                calls = 0
                real_replace, real_rename = os.replace, os.rename

                def stop_at_step(real):
                    def wrapped(src, dst, *args, **kwargs):
                        nonlocal calls
                        calls += 1
                        if calls == step:
                            raise exc_type(f"simulated stop at {Path(dst).name}")
                        return real(src, dst, *args, **kwargs)

                    return wrapped

                with mock.patch.object(fixture.os, "replace", stop_at_step(real_replace)), \
                        mock.patch.object(fixture.os, "rename", stop_at_step(real_rename)):  # fmt: skip
                    try:
                        info = self.generate(force=True)
                    except (exc_type, SystemExit):
                        info = None
                self.assertCoherent()
                seen = readable_set(self.state)
                if info is None:
                    # Every file a reader can open still comes from the old set.
                    self.assertEqual({n: old[n] for n in seen}, seen)
                    # The next run repairs the directory and clears leftovers.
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

    def test_leftovers_from_a_killed_run_are_removed(self):
        self.generate()
        gens = self.state / fixture.GENERATIONS
        (gens / ".staging-killed").mkdir()
        (gens / ".staging-killed" / "ca.key").write_text("partial\n")
        (self.state / ".good.crt.0123abcd.tmp").symlink_to("current/good.crt")
        info = self.generate(force=True)
        self.assertComplete(info)

    def test_reader_pinned_to_replaced_generation_stays_coherent(self):
        self.generate()
        pinned = fixture.resolve_generation(self.state)
        before = snapshot(pinned)
        self.generate(force=True)
        self.assertNotEqual(fixture.resolve_generation(self.state), pinned)
        self.assertEqual(snapshot(pinned), before)
        self.assertCoherent(pinned)
        self.assertFalse(openssl_verify(self.state / "ca.crt", pinned / "good.crt"), "the new CA replaced the old")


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

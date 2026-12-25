# SPDX-License-Identifier: Apache-2.0
"""Tests for simrecord.py, simsteps.py and simsides.py, against the fake badge."""

import contextlib
import gc
import io
import json
import os
import struct
import tempfile
import types
import unittest
from unittest import mock

import fakebadge
import simrecord
import simsides
import simsteps

FLASH = bytes(range(256)) * 32


def uf2(data=FLASH, base=0x10000000):
    """With the RP2350-E10 block in front, as picotool writes it."""
    chunks = [(0x10FFFF00, b"\xef" * 256)] + [(base + i, data[i:i + 256]) for i in range(0, len(data), 256)]
    return b"".join(struct.pack("<8I", 0x0A324655, 0x9E5D5157, 0x2000, at, 256, n, len(chunks), 0xE48BFF59)
                    + chunk.ljust(476, b"\0") + struct.pack("<I", 0x0AB16F30) for n, (at, chunk) in enumerate(chunks))


class FakeImage:
    """The modules of the firmware that the recorder's code uses."""

    def __init__(self, fake):
        self.files = {b"/system/apps/clock/main.py": b"clock", b"/settings.json": b"{}"}
        self.selection = {"foreground": "clock", "worker": None, "source": "saved", "reason": ""}
        self.flash = FLASH
        self.started = True
        modules = {
            "gc": types.SimpleNamespace(mem_free=lambda: 1234, collect=gc.collect),
            "os": types.SimpleNamespace(ilistdir=self.ilistdir, uname=lambda: types.SimpleNamespace(version="v1")),
            "sys": types.SimpleNamespace(implementation=types.SimpleNamespace(_machine="Tufty")),
            "uctypes": types.SimpleNamespace(
                bytearray_at=lambda at, n: bytearray(self.flash[at - 0x10000000:at - 0x10000000 + n])),
            "zeniba_settings": types.SimpleNamespace(load=lambda: self.selection),
            "zeniba_storage": types.SimpleNamespace(),
            "zeniba_volumes": types.SimpleNamespace(report=lambda: {"private": "mounted"}),
            "_zeniba_board": types.SimpleNamespace(rtc_set=lambda text: 0),
            "_zeniba": types.SimpleNamespace(
                occupant=self.occupant, phase=lambda n: 2,
                stats=lambda: {"launches": (1, 0), "stops": (0, 0)}),
        }
        builtins = fake.namespace["__builtins__"]
        real = builtins["__import__"]
        builtins["__import__"] = lambda name, *a, **k: modules.get(name) or real(name, *a, **k)
        builtins["open"] = lambda path, mode="r": io.BytesIO(self.files[path])

    def occupant(self, n):
        if not self.started:
            raise RuntimeError("call init() first")
        return "clock" if n == 0 else None

    def ilistdir(self, folder):
        prefix = folder.rstrip(b"/") + b"/"
        seen = {}
        for path in sorted(self.files):
            if path.startswith(prefix):
                name, _, rest = path[len(prefix):].partition(b"/")
                seen[name] = 0x4000 if rest else 0x8000
        return [(name, kind, 0, 0) for name, kind in seen.items()]


class FakeSide(simsides.Side):
    name = "emulator"
    boot_s = 3.0
    recovered = 0

    def quiet(self, seconds=0.2):
        super().quiet(0.2)

    def recover(self):
        self.recovered += 1

    def look(self, text, shot):
        with open(shot, "wb") as f:
            f.write(b"picture")
        return None


class RecorderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.fake = fakebadge.FakeBadge(os.path.join(self.tmp, "badge"))
        self.fake.boot_text = "launcher: 1 packages\r\nZenibaOS: Wi-Fi stays off (absent)\r\n"
        self.image = FakeImage(self.fake)
        self.fake.start()
        self.addCleanup(self.fake.stop)
        self.side = FakeSide(os.path.join(self.tmp, "work"), self.fake.link_path)
        self.side.open()
        self.addCleanup(self.side.close)
        self.path = os.path.join(self.tmp, "record.json")
        self.uf2 = os.path.join(self.tmp, "image.uf2")
        with open(self.uf2, "wb") as f:
            f.write(uf2())
        self.r = simrecord.Recorder(self.side, self.path, {"steps": {}}, say=lambda *_: None)

    def saved(self, id):
        with open(self.path) as f:
            return json.load(f)["steps"][id]

    def test_boot_and_state(self):
        with self.r.step("H5.08"):
            self.r.boot()
            self.r.look("the clock")
            self.r.probe()
        got = self.saved("H5.08")
        # Our own typing at the prompt before the restart is not a part of it.
        self.assertEqual(got["console"]["boot"][:2], ["launcher: 1 packages", "ZenibaOS: Wi-Fi stays off (absent)"])
        self.assertNotIn("rtc_set", json.dumps(got))
        self.assertEqual(got["state"]["selection"], ["clock", None, "saved", ""])
        self.assertEqual(got["state"]["slots"], ["clock", None, 2, 2])
        self.assertEqual(got["state"]["starts and stops"], [[1, 0], [0, 0]])
        self.assertEqual(got["state"]["public files"], {
            "/system/apps/": "folder", "/system/apps/clock/": "folder",
            "/system/apps/clock/main.py": simsides.sha256(b"clock")})
        self.assertEqual(got["state"]["private files"], {"/settings.json": simsides.sha256(b"{}")})
        self.assertEqual(got["screens"], [{"button": None, "shows": "the clock", "shot": "H5.08-01.png"}])

    def test_state_without_a_runtime(self):
        self.image.started = False
        with self.r.step("H4.03"):
            self.r.probe()
        self.assertIn("call init() first", self.saved("H4.03")["state"]["slots"])

    def test_lines_between_the_parts_are_kept(self):
        with self.r.step("H5.05"):
            self.r.boot()
            self.fake.emit("a late line\r\n")
            self.side.quiet()
            self.r.probe()
        self.assertEqual(self.saved("H5.05")["console"]["until the prompt"], ["a late line"])

    def test_a_badge_that_stops_is_the_result(self):
        self.fake.boot_text = "ZenibaOS: boot\r\n"
        with self.assertRaises(simsides.Stopped):
            with self.r.step("H5.08"):
                self.r.boot()
        got = self.saved("H5.08")
        self.assertIn("Stopped: no line like", got["stopped"])
        self.assertIn("ZenibaOS: boot", " ".join(got["console"]["until it stopped"]))

    def test_soft_reset_without_an_answer(self):
        with mock.patch.object(simrecord.Recorder, "SOFT_S", 0.5):
            with self.r.step("SOFT"):
                self.r.soft_reset()
        got = self.saved("SOFT")
        self.assertIn("no answer", got["facts"]["after the soft reset"])
        self.assertEqual(self.side.recovered, 1)

    def test_identity(self):
        got = simrecord.identify(self.side, self.uf2)
        self.assertEqual((got["version"], got["machine"], got["flash_sha256"]),
                         ("v1", "Tufty", simsides.sha256(FLASH)))
        self.assertEqual(got["uf2_sha256"], simsides.sha256(uf2()))

    def test_refuses_another_image(self):
        self.image.flash = FLASH[:-1] + b"\0"
        with self.assertRaisesRegex(simsides.SideError, "does not hold this UF2"):
            simrecord.identify(self.side, self.uf2)


class FileTest(unittest.TestCase):
    def test_uf2_ranges(self):
        self.assertEqual(simrecord.uf2_ranges(uf2()), [(0x10000000, FLASH)])
        for bad in (b"", b"x", b"\0" * 512):
            with self.assertRaises(simsides.SideError):
                simrecord.uf2_ranges(bad)

    def test_badge_needs_go(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(simsides, "Hardware", side_effect=AssertionError("opened")):
            self.assertEqual(simrecord.main(["badge", "--uf2", "x", "--work", tmp, "--serial", "0" * 16]), 0)
        self.assertIn("Nothing was touched", out.getvalue())

    def test_refuses_another_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "image.uf2")
            with open(path, "wb") as f:
                f.write(uf2())
            with self.assertRaisesRegex(SystemExit, "has the SHA-256"):
                simrecord.main(["emulator", "--uf2", path, "--sha256", "0" * 64, "--work", tmp, "--program", "x"])

    def test_pictures_stay_out_of_a_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            simrecord.outside_repository(os.path.join(tmp, "a", "sheet.html"))
            with open(os.path.join(tmp, ".git"), "w"):
                pass
            with self.assertRaises(SystemExit):
                simrecord.outside_repository(os.path.join(tmp, "a", "sheet.html"))


class StepsTest(unittest.TestCase):
    def test_table(self):
        self.assertEqual(len(simsteps.BY_ID), len(simsteps.STEPS))
        self.assertLessEqual(set(simsteps.WALKS), set(simsteps.BY_ID))
        for name, presses in simsteps.WALKS.items():
            self.assertLessEqual({b for b, _ in presses}, {"a", "b", "c", "up", "down", "home"}, name)

    def test_code_for_the_badge_compiles(self):
        for code in (simsteps.STATE, simsteps.SETTINGS_PARTITION, simsteps.ERASE_SETTINGS, simsteps.SPOIL_SETTINGS,
                     simsteps.SEND % 48, simsteps.RECEIVE % 48, simsteps.ENDLESS):
            compile(code, "badge", "exec")


class HardwareTest(unittest.TestCase):
    def test_refuses_the_emulator_and_patterns(self):
        for serial in (simsides.EMULATED_SERIAL, "auto", "*", ""):
            with self.assertRaises(simsides.SideError):
                simsides.Hardware("/nonexistent", serial)

    def test_person_waits_for_ready_and_repeats_the_sound(self):
        typed, said, beeps = iter(["yes", "", "READY"]), [], []
        person = simsides.Person(ask=lambda text: next(typed), say=said.append, sound=False)
        person.REPEAT = 0.0
        person.beep = lambda: beeps.append(list(said))
        self.assertTrue(person.timed("Press RESET.", lambda: len(beeps) >= 3))
        self.assertEqual(next(typed, "all used"), "all used")
        self.assertEqual(beeps[0], ["Press RESET.", ">>> NOW"])
        self.assertEqual(len(beeps), 3)

    def test_person_who_does_not_press(self):
        person = simsides.Person(ask=lambda text: "ready", say=lambda text: None, sound=False)
        self.assertFalse(person.timed("Press RESET.", lambda: False, limit=0.2))

    def test_a_person_at_the_badge(self):
        """The person's actions are played by the test, each after the "ready"
        that comes before it."""
        with tempfile.TemporaryDirectory() as tmp:
            fake = fakebadge.FakeBadge(os.path.join(tmp, "badge"))
            boot = "launcher: 1 packages\r\nZenibaOS: Wi-Fi stays off (absent)\r\n"
            actions = []

            def recovery():
                fake.boot_text = "ZenibaOS: recovery gesture (C held): saved apps not started\r\n"
                fake.reboot()

            def back():
                fake.boot_text = boot
                fake.connect()
                fake.emit(boot)

            def ask(text):
                if "done" in text:
                    fake.emit("ZenibaOS: worker Minutely stopped\r\n")
                    return "done"
                if "y/n" in text:
                    return "n"
                if "differs" in text:
                    return "no seconds"
                actions.pop(0)()
                return "ready"

            person = simsides.Person(ask=ask, say=lambda text: None, sound=False)
            side = simsides.Hardware(os.path.join(tmp, "work"), "0011223344556677", person)
            side.device = fake.link_path
            side.boot_s = 3.0
            with mock.patch.object(side, "quiet", lambda seconds=0: None):
                fake.start()
                try:
                    side.open()
                    since = side.badge.mark("test")
                    self.assertEqual(side.walk((("b", "WK free"),), None), "not the same: no seconds")
                    side.wait_line("worker Minutely stopped", since, 3.0)
                    actions += [recovery, fake.disconnect, back]
                    side.hold_c()
                    side.cut_power(1, 1)
                    self.assertEqual(actions, [])
                    self.assertTrue(side.badge.connected())
                finally:
                    side.close()
                    fake.stop()

    def test_changes_of_the_drive(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, drive = os.path.join(tmp, "app"), os.path.join(tmp, "drive")
            os.makedirs(os.path.join(source, "__pycache__"))
            os.makedirs(os.path.join(drive, "old"))
            for path in ("main.py", "__pycache__/main.pyc"):
                with open(os.path.join(source, path), "w") as f:
                    f.write("x")
            for operation in (("clear",), ("tree", source, "apps/Café"), ("file", b"y", "a/b.txt"),
                              ("file", b"z", "wifi.json"), ("remove", "wifi.json")):
                simsides.Hardware._apply(drive, operation)
            self.assertEqual([rel for rel, _ in simsides.tree(drive)], ["a/b.txt", "apps/Café/main.py"])


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: Apache-2.0
"""Tests for tools/hwbench/simbackup.py, against a fake picotool."""

import contextlib
import io
import itertools
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

import simbackup

SERIAL = "0011223344aabbcc"
PARTS = (("firmware", 0x10000000, 0x10000300), ("public", 0x10300000, 0x10300C00), ("private", 0x10F00000, 0x10F00100))


class FakePicotool:
    """A badge in its boot ROM. The serial number is compared with case."""

    def __init__(self, serial=SERIAL.upper()):
        self.serial = serial
        self.flash = {first: bytes([n + 1]) * (end - first) for n, (_, first, end) in enumerate(PARTS)}
        self.calls = []
        self.fail = lambda verb, address, count: None  # what goes wrong at a call

    def __call__(self, command, **_):
        verb, serial = command[1], command[command.index("--ser") + 1]
        address = int(command[command.index("-r" if verb == "save" else "-o") + 1], 16)
        self.calls.append((verb, address))
        if serial != self.serial:
            return subprocess.CompletedProcess(command, 249, "", "No accessible RP-series devices")
        wrong = self.fail(verb, address, self.calls.count((verb, address)))
        if wrong == "code":
            return subprocess.CompletedProcess(command, 1, "", "FAILED")
        if verb == "load":
            with open(command[command.index("-v") + 1], "rb") as f:
                data = f.read()
            self.flash[address] = data[:-1] + b"?" if wrong == "content" else data
        else:
            data = self.flash[address]
            data = {"size": data[:-1], "content": data[:-1] + b"?"}.get(wrong, data)
            if wrong != "nothing":
                with open(command[command.index("-r") + 3], "wb") as f:
                    f.write(data)
        return subprocess.CompletedProcess(command, 0, "", "")


class BackupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = os.path.join(tmp.name, "backups")
        self.badge = FakePicotool()
        patch = mock.patch.object(simbackup, "PARTS", PARTS)
        patch.start()
        self.addCleanup(patch.stop)

    def main(self, *arguments):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = simbackup.main(list(arguments), run=self.badge)
        return code, out.getvalue() + err.getvalue()

    def save(self, serial=SERIAL):
        return self.main("save", "--serial", serial, "--out", self.out, "--go")

    def folder(self):
        code, text = self.save()
        self.assertEqual(code, 0, text)
        return text.splitlines()[-1][len("Backup: "):]

    def finished(self):
        return [x for x in os.listdir(self.out) if x.startswith("backup-")]

    def test_save(self):
        folder = self.folder()
        self.assertEqual(sorted(os.listdir(folder)),
                         ["firmware.bin", "manifest.json", "private.bin", "public.bin"])
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        for name in os.listdir(folder):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(folder, name)).st_mode), 0o400)
        self.assertEqual(self.main("check", folder, "--serial", SERIAL)[0], 0)
        # Every part was read twice, and nothing was written.
        self.assertEqual(self.badge.calls, [("save", first) for _, first, _ in PARTS for _ in range(2)])

    def test_nothing_without_go(self):
        self.assertEqual(self.main("save", "--serial", SERIAL, "--out", self.out)[0], 0)
        self.assertEqual(self.main("restore", self.out, "--serial", SERIAL)[0], 0)
        self.assertEqual(self.badge.calls, [])

    def test_a_save_that_goes_wrong_is_no_backup(self):
        for wrong in ("code", "size", "nothing", "content"):
            for part in PARTS:
                self.badge.fail = lambda verb, address, count: wrong if address == part[1] and count == 2 else None
                self.badge.calls = []
                code, text = self.save()
                self.assertEqual((wrong, part[0], code, self.finished()), (wrong, part[0], 1, []), text)
        for name in os.listdir(self.out):
            self.assertNotIn("manifest.json", os.listdir(os.path.join(self.out, name)))
            self.assertEqual(self.main("check", os.path.join(self.out, name), "--serial", SERIAL)[0], 1)

    def test_a_second_backup_is_refused(self):
        folder = self.folder()
        self.badge.flash[PARTS[1][1]] = bytes(0xC00)  # what the comparison left
        calls = len(self.badge.calls)
        code, text = self.save()
        self.assertEqual((code, len(self.badge.calls)), (1, calls))
        self.assertIn(os.path.basename(folder), text)
        self.assertEqual(self.main("check", folder, "--serial", SERIAL)[0], 0)

    def test_another_badge(self):
        self.assertEqual(self.save("8899aabbccddeeff")[0], 1)
        self.assertEqual(self.finished(), [])
        folder = self.folder()
        self.badge.calls = []
        code, text = self.main("restore", folder, "--serial", "8899aabbccddeeff", "--go")
        self.assertEqual((code, self.badge.calls), (1, []))
        self.assertIn("it is of the badge", text)

    def test_a_damaged_backup_is_not_written(self):
        folder = self.folder()
        path = os.path.join(folder, "private.bin")
        os.chmod(path, 0o600)
        self.badge.calls = []
        for data in (b"\3" * 255 + b"?", b"\3" * 255, None):
            if data is None:
                os.unlink(path)
            else:
                with open(path, "wb") as f:
                    f.write(data)
            code, text = self.main("restore", folder, "--serial", SERIAL, "--go")
            self.assertEqual(code, 1)
            self.assertIn("the backup is no longer good", text)
        self.assertEqual(self.badge.calls, [])

    def test_no_mix_of_two_backups_passes(self):
        """The files of badge B in the folder of badge A, in every mix."""
        folder = self.folder()
        self.badge = FakePicotool("8899AABBCCDDEEFF")
        for first in self.badge.flash:
            self.badge.flash[first] = bytes(b + 1 for b in self.badge.flash[first])
        code, text = self.save("8899aabbccddeeff")
        self.assertEqual(code, 0, text)
        other = text.splitlines()[-1][len("Backup: "):]
        names = sorted(os.listdir(other))
        for n in range(1, len(names) + 1):
            for mix in itertools.combinations(names, n):
                with tempfile.TemporaryDirectory() as tmp:
                    for name in names:
                        shutil.copy(os.path.join(other if name in mix else folder, name), tmp)
                    code, text = self.main("check", tmp, "--serial", SERIAL)
                    self.assertEqual((mix, code), (mix, 1), text)

    def test_a_manifest_of_other_ranges(self):
        folder = self.folder()
        path = os.path.join(folder, "manifest.json")
        with open(path) as f:
            good = json.load(f)
        os.chmod(path, 0o600)
        for key in ("first", "end", "size", "name"):
            bad = json.loads(json.dumps(good))
            bad["parts"][1][key] = "x" if key == "name" else bad["parts"][1][key] + 1
            with open(path, "w") as f:
                json.dump(bad, f)
            self.assertEqual((key, self.main("check", folder, "--serial", SERIAL)[0]), (key, 1))

    def test_a_file_that_changes_during_the_restore(self):
        """The badge then holds what the file has now, and not the backup."""
        folder = self.folder()
        path = os.path.join(folder, "public.bin")

        def change(verb, address, count):
            if (verb, address) == ("load", PARTS[1][1]):
                os.chmod(path, 0o600)
                with open(path, "wb") as f:
                    f.write(bytes(0xC00))

        self.badge.fail = change
        code, text = self.main("restore", folder, "--serial", SERIAL, "--go")
        self.assertEqual(code, 1)
        self.assertIn("the backup is no longer good: public.bin does not match", text)
        self.assertIn("Keep the whole folder", text)
        self.assertNotIn("Run restore again", text)

    def test_not_inside_a_checkout(self):
        os.makedirs(os.path.join(os.path.dirname(self.out), ".git"))
        code, text = self.save()
        self.assertEqual((code, self.badge.calls, os.path.exists(self.out)), (1, [], False))
        self.assertIn("Git checkout", text)

    def test_restore(self):
        folder, before = self.folder(), dict(self.badge.flash)
        for _, first, end in PARTS:
            self.badge.flash[first] = bytes(end - first)
        code, text = self.main("restore", folder, "--serial", SERIAL, "--go")
        self.assertEqual(code, 0, text)
        self.assertIn("Now press RESET", text)
        for name, first, end in PARTS:
            self.assertEqual(self.badge.flash[first], bytes(end - first) if name == "firmware" else before[first])

    def test_a_restore_that_does_not_read_back(self):
        folder = self.folder()
        for name, first, _ in PARTS[1:]:
            for verb, wrong in (("load", "content"), ("load", "code"), ("save", "content"), ("save", "size")):
                self.badge.fail = lambda v, address, count: wrong if (v, address) == (verb, first) else None
                code, text = self.main("restore", folder, "--serial", SERIAL, "--go")
                self.assertEqual((name, verb, wrong, code), (name, verb, wrong, 1))
                self.assertNotIn("Now press RESET", text)
                self.assertNotIn("no longer good", text)


if __name__ == "__main__":
    unittest.main()

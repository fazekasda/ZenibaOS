# SPDX-License-Identifier: Apache-2.0
"""Tests of badgesim.py, with a small script in place of the emulator and no
sandbox. Needs mkfs.fat and mtools on PATH."""

import contextlib
import io
import os
import signal
import sys
import unittest
from unittest import mock

import badgesim
import mkflash
from test_mkflash import PAGE, PUBLIC, Case, uf2

# Stands in for rp2350sim: saves the picture and, when told to stop, the flash
# file, as the real one does.
FAKE = """#!%s
import os, signal, sys, time
args = sys.argv[1:]
def value(name):
    return args[args.index(name) + 1]
assert "-realtime" in args and "-stop-on-signal" in args
def stop(*_):
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # it is sent again until the end
    with open(value("-flash"), "r+b") as f:
        f.seek(-1, os.SEEK_END)
        f.write(b"\\x42")
    print("flash saved", flush=True)
    sys.exit(0)
signal.signal(signal.SIGINT, stop)
with open(value("-lcd-png"), "wb") as f:
    f.write(b"picture")
print("console: up", flush=True)
# Ctrl-C at the wrapper.
os.kill(os.getppid(), signal.SIGTERM)
time.sleep(30)
sys.exit(1)
"""


class Sim(Case):
    def setUp(self):
        super().setUp()
        self.apps = os.path.join(self.dir, "apps")
        self.write("apps/clock/main.py", b"print('one')\n")
        self.home = os.path.join(self.dir, "home")
        os.makedirs(self.home)
        patch = mock.patch.dict(os.environ, {"HOME": self.home})
        patch.start()
        self.addCleanup(patch.stop)
        self.state = os.path.join(self.dir, "state")
        self.image = self.write("image.uf2", uf2((0, 0x11)))
        self.out = io.StringIO()

    def prepare(self, image=None, apps=None, given=False, fresh=False):
        with contextlib.redirect_stdout(self.out):
            badgesim.prepare(self.state, image or self.image, apps or self.apps, given, fresh, mkflash.DEFAULT_LAYOUT)

    def flash(self):
        return self.read(os.path.join(self.state, "flash.bin"))

    def mark_volumes(self):
        """What a badge would have saved: a byte in each volume."""
        data = bytearray(self.flash())
        data[-0x3000] = 0x5A  # private
        data[PUBLIC + 100] = 0x5B
        self.write("state/flash.bin", bytes(data))
        return bytes(data)


class Options(unittest.TestCase):
    def test_defaults_and_choices(self):
        a = badgesim.parser().parse_args([])
        self.assertEqual((a.image, a.apps, a.state, a.fresh), ("v1-candidate", None, None, False))
        a = badgesim.parser().parse_args(["--image", "ctf", "--apps", "x", "--state", "y", "--fresh"])
        self.assertEqual((a.image, a.apps, a.state, a.fresh), ("ctf", "x", "y", True))

    def test_default_state(self):
        self.assertEqual(badgesim.default_state("ctf", {"HOME": "/h"}), "/h/.local/state/zenibaos-sim/ctf")
        self.assertEqual(badgesim.default_state("ctf", {"HOME": "/h", "XDG_STATE_HOME": "/s"}), "/s/zenibaos-sim/ctf")
        # A relative XDG_STATE_HOME is ignored, so never a folder of the checkout.
        self.assertEqual(badgesim.default_state("ctf", {"HOME": "/h", "XDG_STATE_HOME": "s"}),
                         "/h/.local/state/zenibaos-sim/ctf")
        self.assertEqual(badgesim.default_state("/a/my.uf2", {"HOME": "/h"}), "/h/.local/state/zenibaos-sim/uf2-my")

    def test_only_the_asked_image_is_built(self):
        with mock.patch.object(badgesim, "nix_build", return_value="/out") as build:
            self.assertEqual(badgesim.find_uf2("netnative", "/flake"), "/out/zenibaos-netnative.uf2")
        build.assert_called_once_with("/flake", "tufty2350-netnative")
        with self.assertRaisesRegex(badgesim.SimError, "not a file, and not one of"):
            badgesim.find_uf2("/no/such.uf2", "/flake")


class Folders(Sim):
    def open(self, wanted):
        folder, lock = badgesim.open_state(wanted)
        self.addCleanup(os.close, lock)
        return folder

    def test_home_and_above_are_refused(self):
        for wanted in (self.home, self.dir, "/"):
            with self.assertRaises(SystemExit) as e:
                badgesim.open_state(wanted)
            self.assertIn("home folder", str(e.exception))

    def test_a_link_to_home_is_refused(self):
        link = os.path.join(self.dir, "link")
        os.symlink(self.home, link)
        with self.assertRaises(SystemExit):
            badgesim.open_state(link)

    def test_a_folder_with_other_things_is_refused(self):
        self.write("other/thesis.txt", b"")
        with self.assertRaisesRegex(badgesim.SimError, "not a state folder"):
            badgesim.open_state(os.path.join(self.dir, "other"))

    def test_new_and_used_folders(self):
        folder = self.open(self.state)
        self.assertEqual(os.listdir(folder), [])
        self.write("state/state.json", b"{}")
        self.write("state/flash.bin", b"")
        with self.assertRaisesRegex(badgesim.SimError, "in use"):
            badgesim.open_state(self.state)

    def test_lock_ends_with_the_run(self):
        _, lock = badgesim.open_state(self.state)
        os.close(lock)
        self.open(self.state)

    def test_planted_record(self):
        os.makedirs(self.state)
        os.symlink(self.image, os.path.join(self.state, "state.json"))
        with self.assertRaisesRegex(badgesim.SimError, "plain file"):
            badgesim.open_state(self.state)
        os.remove(os.path.join(self.state, "state.json"))
        os.mkfifo(os.path.join(self.state, "state.json"))  # must not block
        with self.assertRaisesRegex(badgesim.SimError, "not a plain file"):
            badgesim.open_state(self.state)

    def test_planted_flash(self):
        os.makedirs(self.state)
        victim = self.write("victim", b"precious")
        flash = os.path.join(self.state, "flash.bin")
        os.symlink(victim, flash)
        with self.assertRaisesRegex(badgesim.SimError, "plain file"):
            self.prepare()
        self.assertEqual(self.read(victim), b"precious")
        self.prepare(fresh=True)  # removes the link, not what it names
        self.assertEqual(self.read(victim), b"precious")
        self.assertFalse(os.path.islink(flash))


class Flash(Sim):
    def setUp(self):
        super().setUp()
        os.makedirs(self.state)

    def test_new_then_kept(self):
        self.prepare()
        marked = self.mark_volumes()
        self.prepare()
        self.assertEqual(self.flash(), marked)
        self.assertIn("kept the flash file", self.out.getvalue())

    def test_another_image_keeps_the_volumes(self):
        self.prepare()
        marked = self.mark_volumes()
        newer = self.write("newer.uf2", uf2((PAGE, 0x22)))
        self.prepare(image=newer)
        data = self.flash()
        self.assertEqual(data[:2 * PAGE], b"\xff" * PAGE + b"\x22" * PAGE)
        self.assertEqual(data[PUBLIC:], marked[PUBLIC:])
        self.assertIn("kept both volumes", self.out.getvalue())

    def test_other_apps(self):
        self.prepare()
        marked = self.mark_volumes()
        self.write("other/clock/main.py", b"print('two')\n")
        other = os.path.join(self.dir, "other")
        with self.assertRaisesRegex(badgesim.SimError, "--fresh"):
            self.prepare(apps=other, given=True)
        self.assertEqual(self.flash(), marked)
        # New default apps only get a note: the state is not thrown away.
        self.prepare(apps=other)
        self.assertEqual(self.flash(), marked)
        self.assertIn("--fresh", self.out.getvalue())
        self.prepare(apps=other, given=True, fresh=True)
        self.assertNotEqual(self.flash(), marked)

    def test_a_flash_file_without_a_record_is_not_discarded(self):
        self.write("state/flash.bin", b"\x00" * mkflash.read_layout(mkflash.DEFAULT_LAYOUT)[1]["ZF_FLASH_BYTES"])
        before = self.flash()
        with self.assertRaisesRegex(badgesim.SimError, "--fresh"):
            self.prepare()
        self.assertEqual(self.flash(), before)


class Runs(Sim):
    def setUp(self):
        super().setUp()
        self.fake = self.write("fake", (FAKE % sys.executable).encode())
        os.chmod(self.fake, 0o755)

    def run_sim(self, *extra):
        out = io.TextIOWrapper(io.BytesIO(), write_through=True)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = badgesim.main(["--emulator", self.fake, "--board", "board", "--layout", mkflash.DEFAULT_LAYOUT,
                                  "--default-apps", self.apps, "--image", self.image, "--state", self.state]
                                 + list(extra))
        return code, out.buffer.getvalue().decode()

    def test_runs_until_a_signal_and_keeps_the_state(self):
        before = signal.getsignal(signal.SIGINT)
        code, text = self.run_sim()
        self.assertEqual(code, 0, text)
        self.assertIn("made a new flash file", text)
        self.assertIn("console: up", text)
        self.assertEqual(self.flash()[-1], 0x42)
        self.assertIn(b"flash saved", self.read(os.path.join(self.state, "console.log")))
        self.assertIs(signal.getsignal(signal.SIGINT), before)
        code, text = self.run_sim()
        self.assertEqual(code, 0, text)
        self.assertIn("kept the flash file", text)

    def test_planted_output_files_are_not_written_through(self):
        self.run_sim()
        victim = self.write("victim", b"precious")
        for name in ("console.log", "screen.png"):
            path = os.path.join(self.state, name)
            os.remove(path)
            os.symlink(victim, path)
        code, text = self.run_sim()
        self.assertEqual(code, 0, text)
        self.assertEqual(self.read(victim), b"precious")


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: Apache-2.0
"""Tests of badgesim.py, with a small script in place of the emulator and no
sandbox. Needs mkfs.fat and mtools on PATH."""

import argparse
import contextlib
import io
import os
import re
import signal
import socket
import subprocess
import sys
import time
import unittest
from unittest import mock

import badgesim
import mkflash
import smoke
from test_mkflash import PAGE, PUBLIC, Case, uf2

# Stands in for rp2350sim: saves the picture and, when told to stop, the flash
# file, as the real one does.
FAKE = """#!%s
import os, signal, sys, time
args = sys.argv[1:]
def value(name):
    return args[args.index(name) + 1]
assert "-realtime" in args and "-stop-on-signal" in args
mode = os.environ.get("FAKE_MODE")
def stop(*_):
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # it is sent again until the end
    with open(value("-flash"), "r+b") as f:
        f.seek(-1, os.SEEK_END)
        f.write(b"\\x42")
    # Not print: the signal can arrive inside one, which is not reentrant.
    os.write(1, b"flash saved\\n")
    sys.exit({"fail": 7, "protocol": 8}.get(mode, 0))
signal.signal(signal.SIGINT, signal.SIG_IGN if mode == "stuck" else stop)
with open(value("-lcd-png"), "wb") as f:
    f.write(b"picture")
print("console: up", flush=True)
if mode == "window":
    # Waits for the window to go, then goes on for a while.
    import socket
    panel = socket.socket(fileno=int(value("-panel-fd")))
    panel.settimeout(20)  # a host end kept open fails the test, not hangs it
    while panel.recv(100):
        pass
    print("panel closed", flush=True)
    time.sleep(2)
    print("still running", flush=True)
    os.kill(os.getppid(), signal.SIGTERM)
elif mode == "garbage":
    # What usbip.py cannot take: it closes the socket, and the emulator ends.
    import socket
    usb = socket.socket(fileno=int(value("-usb-host-fd")))
    usb.settimeout(20)
    usb.sendall(b"\\x02\\x00\\x00\\x00Z\\x01")
    while usb.recv(100):
        pass
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    with open(value("-flash"), "r+b") as f:
        f.seek(-1, os.SEEK_END)
        f.write(b"\\x42")
    sys.exit(0)
elif mode == "flood":
    # Far more than a pipe holds.
    for _ in range(4000):
        print("x" * 99)
    sys.stdout.flush()
else:
    # Ctrl-C at the wrapper.
    os.kill(os.getppid(), signal.SIGTERM)
time.sleep(30)
sys.exit(1)
"""

# Stands in for bubblewrap: tells the process number and becomes the command.
FAKE_BWRAP = """#!%s
import json, os, sys
args = sys.argv[1:]
takes = {"--ro-bind": 2, "--bind": 2, "--dev": 1, "--proc": 1, "--tmpfs": 1, "--info-fd": 1}
info = None
while args[0].startswith("--"):
    option = args.pop(0)
    values = [args.pop(0) for _ in range(takes.get(option, 0))]
    if option == "--info-fd":
        info = int(values[0])
if info is not None:
    os.write(info, json.dumps({"child-pid": os.getpid()}).encode())
    os.close(info)
os.execv(args[0], args)
"""


# Stands in for the Python that runs window.py.
FAKE_WINDOW = """#!%s
import os, sys, time
# The emulator listens for its stop signal once it has drawn a picture.
while not os.path.exists(os.environ["WINDOW_WAITS_FOR"]):
    time.sleep(0.01)
with open(os.environ["WINDOW_LOG"], "w") as f:
    f.write(repr((sys.argv[1:], os.getpid() == os.getsid(0))))
os.fstat(int(sys.argv[sys.argv.index("--fd") + 1]))
sys.exit(int(os.environ["WINDOW_CODE"]))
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

    def test_another_state_json_is_refused(self):
        for text in (b"[]", b"garbage", b'{"name": "project"}', b"{}"):
            record = self.write("project/state.json", text)
            mine = self.write("project/flash.bin", b"mine")
            with self.assertRaisesRegex(badgesim.SimError, "not a state folder.*Give an empty or new folder"):
                badgesim.open_state(os.path.join(self.dir, "project"))
            self.assertEqual((self.read(record), self.read(mine)), (text, b"mine"))

    def test_a_folder_with_only_our_leftovers_is_taken(self):
        # A kill during the very first write of state.json leaves only this.
        self.write("state/.mkflash-x1y2", b"{")
        self.open(self.state)
        self.write("other/.mkflash-x1y2", b"{")
        self.write("other/thesis.txt", b"")
        with self.assertRaisesRegex(badgesim.SimError, "not a state folder"):
            badgesim.open_state(os.path.join(self.dir, "other"))

    def test_new_and_used_folders(self):
        folder = self.open(self.state)
        self.assertEqual(os.listdir(folder), [])
        self.write("state/state.json", b'{"zenibaos-sim": 1}')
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


class Replacing(Sim):
    def setUp(self):
        super().setUp()
        os.makedirs(self.state)
        self.prepare()
        self.newer = self.write("newer.uf2", uf2((0, 0x22)))

    def record(self):
        return badgesim.read_record(self.state)

    def test_record_follows_the_image(self):
        self.prepare(image=self.newer)
        self.assertEqual(self.record()["firmware"], badgesim.sha256(self.read(self.newer)))
        self.prepare(image=self.newer)
        self.assertIn("kept the flash file", self.out.getvalue())

    def test_interrupted_image_change(self):
        write = badgesim.write_record

        def die_before_the_last(folder, record):
            if "firmware" in record:
                raise KeyboardInterrupt
            write(folder, record)

        with mock.patch.object(badgesim, "write_record", die_before_the_last), self.assertRaises(KeyboardInterrupt):
            self.prepare(image=self.newer)
        self.assertEqual(self.flash()[:PAGE], b"\x22" * PAGE)
        self.prepare()  # the old image again: it must be written, not "kept"
        self.assertEqual(self.flash()[:PAGE], b"\x11" * PAGE)

    def test_a_failing_fresh_keeps_the_badge(self):
        marked, record = self.mark_volumes(), self.record()
        with mock.patch.object(mkflash, "public_volume", side_effect=mkflash.FlashError("does not fit")):
            with self.assertRaises(mkflash.FlashError):
                self.prepare(image=self.newer, fresh=True)
        self.assertEqual((self.flash(), self.record()), (marked, record))
        self.assertEqual(sorted(os.listdir(self.state)), ["flash.bin", "state.json"])

    def interrupted(self, step, **kwargs):
        """Prepares with a KeyboardInterrupt in place of one step: the last
        record write or the rename of the new flash file."""
        write, replace = badgesim.write_record, os.replace
        flash = os.path.join(self.state, "flash.bin")

        def write_or_die(folder, record):
            if step == "record" and "apps" in record:
                raise KeyboardInterrupt
            write(folder, record)

        def replace_or_die(source, target):
            if step == "rename" and target == flash:
                raise KeyboardInterrupt
            replace(source, target)

        with mock.patch.object(badgesim, "write_record", write_or_die), mock.patch.object(os, "replace", replace_or_die):
            with self.assertRaises(KeyboardInterrupt):
                self.prepare(**kwargs)

    def test_interrupted_new_flash_file(self):
        self.write("other/clock/main.py", b"print('two')\n")
        other = os.path.join(self.dir, "other")
        flash = os.path.join(self.state, "flash.bin")
        for step in ("record", "rename"):
            self.interrupted(step, image=self.newer, apps=other, fresh=True)
            # No record beside a file that it was not written for.
            self.assertFalse(os.path.exists(flash))
            self.prepare(image=self.newer, apps=other, given=True)
            self.assertEqual(self.record()["apps"], badgesim.apps_digest(other))
            self.prepare(image=self.newer, apps=other, given=True)
            self.assertIn("kept the flash file", self.out.getvalue())

    def test_on_disk_before_the_rename(self):
        calls = []
        fsync, replace = os.fsync, os.replace
        with mock.patch.object(os, "fsync", lambda fd: calls.append("fsync") or fsync(fd)):
            with mock.patch.object(os, "replace", lambda a, b: calls.append("replace") or replace(a, b)):
                mkflash.write_atomic(os.path.join(self.state, "flash.bin"), b"data")
        self.assertEqual(calls, ["fsync", "replace"])


class Text(unittest.TestCase):
    def test_a_terminal_gets_text_only(self):
        read, write = os.openpty()
        self.addCleanup(os.close, read)
        with os.fdopen(write, "wb", buffering=0) as stream:
            terminal = badgesim.Terminal(stream)
            # An escape sequence, a bell, a C1 control and a split character.
            terminal.write(b"a\x1b]0;title\x07b\tc\xc2\x9b\xc3")
            terminal.write(b"\xa9\r\n")
            terminal.close(lambda: False)
            found = b""
            while not found.endswith(b"\n"):
                found += os.read(read, 100)
        self.assertEqual(found.replace(b"\r\r\n", b"\r\n"), "a]0;titleb\tc\u00e9\r\n".encode())

    def test_a_pipe_gets_every_byte(self):
        read, write = os.pipe()
        with os.fdopen(read, "rb") as out, os.fdopen(write, "wb", buffering=0) as stream:
            terminal = badgesim.Terminal(stream)
            terminal.write(b"a\x1b[0m\xff")
            terminal.close(lambda: False)
            stream.close()
            self.assertEqual(out.read(), b"a\x1b[0m\xff")


class Runs(Sim):
    def setUp(self):
        super().setUp()
        self.fake = self.write("fake", (FAKE % sys.executable).encode())
        os.chmod(self.fake, 0o755)

    def arguments(self, *extra):
        return ["--emulator", self.fake, "--board", "board", "--layout", mkflash.DEFAULT_LAYOUT,
                "--default-apps", self.apps, "--image", self.image, "--state", self.state] + list(extra)

    def run_sim(self, *extra):
        out = io.TextIOWrapper(io.BytesIO(), write_through=True)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = badgesim.main(self.arguments(*extra))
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

    def test_the_sandbox_and_how_it_is_started(self):
        bwrap = self.write("bwrap", (FAKE_BWRAP % sys.executable).encode())
        os.chmod(bwrap, 0o755)
        started = []
        popen = subprocess.Popen

        def record(command, *args, **kwargs):
            started.append((command, kwargs))
            return popen(command, *args, **kwargs)

        with mock.patch.object(subprocess, "Popen", record):
            code, text = self.run_sim("--bwrap", bwrap)
        self.assertEqual(code, 0, text)
        command, kwargs = started[-1]
        sandbox = smoke.sandbox(bwrap, os.path.realpath(self.state))
        self.assertEqual(command[:len(sandbox)], sandbox)
        self.assertEqual(command[len(sandbox):len(sandbox) + 2], ["--as-pid-1", "--info-fd"])
        self.assertEqual(command[len(sandbox) + 3], self.fake)
        self.assertEqual((kwargs["start_new_session"], kwargs["stdin"]), (True, subprocess.DEVNULL))

    def test_the_ports_folder_is_not_bound_into_the_sandbox(self):
        bwrap = self.write("bwrap", (FAKE_BWRAP % sys.executable).encode())
        os.chmod(bwrap, 0o755)
        started = []
        popen = subprocess.Popen

        def record(command, *args, **kwargs):
            started.append(command)
            return popen(command, *args, **kwargs)

        with mock.patch.object(subprocess, "Popen", record):
            code, text = self.run_sim("--bwrap", bwrap)
        self.assertEqual(code, 0, text)
        link = os.path.realpath(self.state) + ".usb"
        self.assertIn("USB serial: %s\n" % link, text)
        command = started[-1]
        self.assertIn("-usb-serial-fd", command)
        bound = [command[i + 1] for i, word in enumerate(command) if word in ("--bind", "--ro-bind", "--dev-bind")]
        self.assertIn(os.path.realpath(self.state), bound)
        for folder in bound:
            self.assertNotEqual(os.path.commonpath([folder, link]), folder, "the sandbox binds " + folder)

    def test_a_failed_save_is_reported(self):
        with mock.patch.dict(os.environ, {"FAKE_MODE": "fail"}):
            code, text = self.run_sim()
        self.assertEqual(code, 1, text)
        self.assertIn("could not be saved", text)
        self.assertNotIn("state saved", text)

    def test_an_emulator_that_does_not_end_is_killed(self):
        start = time.monotonic()
        with mock.patch.dict(os.environ, {"FAKE_MODE": "stuck"}), mock.patch.object(badgesim, "STOP_SECONDS", 1):
            code, text = self.run_sim()
        self.assertEqual(code, 1, text)
        self.assertIn("killing it", text)
        self.assertLess(time.monotonic() - start, 20)

    def start(self, **env):
        """The command as a process of its own, with pipes."""
        process = subprocess.Popen([sys.executable, badgesim.__file__] + self.arguments(), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, env=dict(os.environ, **env))
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_ctrl_c_while_nobody_reads(self):
        process = self.start(FAKE_MODE="flood")
        self.addCleanup(process.stdout.close)
        console = os.path.join(self.state, "console.log")
        end = time.monotonic() + 30
        while not (os.path.exists(console) and os.path.getsize(console) >= 400_000):
            self.assertLess(time.monotonic(), end, "the output stopped")
            time.sleep(0.05)
        process.send_signal(signal.SIGINT)
        self.assertEqual(process.wait(20), 0)
        self.assertEqual(self.flash()[-1], 0x42)

    def test_a_closed_stdout(self):
        process = self.start()
        process.stdout.close()
        errors = process.stderr.read()
        self.assertEqual((process.wait(30), errors), (0, b""))
        self.assertEqual(self.flash()[-1], 0x42)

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


class UsbOverIp(Sim):
    def setUp(self):
        Sim.setUp(self)
        self.fake = self.write("fake", (FAKE % sys.executable).encode())
        os.chmod(self.fake, 0o755)

    arguments = Runs.arguments
    run_sim = Runs.run_sim

    def test_the_port(self):
        parse = badgesim.parser().parse_args
        self.assertIsNone(parse([]).usbip)
        self.assertEqual(parse(["--usbip"]).usbip, 3240)
        self.assertEqual(parse(["--usbip", "0", "--fresh"]).usbip, 0)

    def test_a_usb_ip_server_in_place_of_the_pseudo_terminal(self):
        started = []
        popen = subprocess.Popen

        def record(command, *args, **kwargs):
            started.append((command, kwargs))
            return popen(command, *args, **kwargs)

        with mock.patch.object(subprocess, "Popen", record):
            code, text = self.run_sim("--usbip", "0")
        self.assertEqual(code, 0, text)
        command, kwargs = started[-1]
        self.assertIn("-usb-host-fd", command)
        self.assertNotIn("-usb-serial-fd", command)
        self.assertIn(int(command[command.index("-usb-host-fd") + 1]), kwargs["pass_fds"])
        port = int(re.search(r"USB over IP: 127\.0\.0\.1:(\d+), bus id 1-1", text).group(1))
        self.assertIn("usbip --tcp-port %d attach -r 10.0.2.2 -b 1-1" % port, text)
        self.assertNotIn("-r 127.0.0.1", text)
        self.assertIn("usbip: listening on 127.0.0.1:%d" % port, text)
        self.assertNotIn("USB serial:", text)
        self.assertFalse(os.path.lexists(os.path.realpath(self.state) + ".usb"))
        self.assertEqual(self.flash()[-1], 0x42)

    def test_a_server_that_fails_is_reported(self):
        with mock.patch.dict(os.environ, {"FAKE_MODE": "garbage"}):
            code, text = self.run_sim("--usbip", "0")
        self.assertEqual(code, 1, text)
        self.assertIn("the USB/IP server failed", text)
        self.assertIn("state saved", text)
        self.assertEqual(self.flash()[-1], 0x42)

    def test_a_broken_protocol_is_named(self):
        with mock.patch.dict(os.environ, {"FAKE_MODE": "protocol"}):
            code, text = self.run_sim("--usbip", "0")
        self.assertEqual(code, 1, text)
        self.assertIn("ended with code 8: the USB/IP server broke the protocol of the USB socket", text)

    def test_beside_the_window(self):
        window = self.write("window-python", (FAKE_WINDOW % sys.executable).encode())
        os.chmod(window, 0o755)
        env = {"DISPLAY": ":77", "FAKE_MODE": "window", "WINDOW_CODE": "10", "WINDOW_LOG": os.path.join(self.dir, "w"),
               "WINDOW_WAITS_FOR": os.path.join(self.state, "screen.png")}
        started = []
        popen = subprocess.Popen

        def record(command, *args, **kwargs):
            started.append(command)
            return popen(command, *args, **kwargs)

        with mock.patch.dict(os.environ, env), mock.patch.object(subprocess, "Popen", record):
            code, text = self.run_sim("--usbip", "0", "--window-python", window)
        self.assertEqual(code, 0, text)
        emulator, shown = [c for c in started if c[0] in (self.fake, window)]
        self.assertIn("-usb-host-fd", emulator)
        self.assertIn("-panel-fd", emulator)
        self.assertEqual(shown[0], window)
        self.assertIn("state saved", text)

    def test_a_port_that_is_taken(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            code, text = self.run_sim("--usbip", str(taken.getsockname()[1]))
        self.assertEqual(code, 1, text)
        self.assertIn("--usbip: cannot listen on 127.0.0.1:", text)


class Windows(Runs):
    def setUp(self):
        super().setUp()
        self.window = self.write("window-python", (FAKE_WINDOW % sys.executable).encode())
        os.chmod(self.window, 0o755)
        self.log = os.path.join(self.dir, "window.log")

    def run_window(self, code, *extra, display="DISPLAY", window=None, mode="window"):
        env = {"FAKE_MODE": mode, "WINDOW_CODE": str(code), "WINDOW_LOG": self.log,
               "WINDOW_WAITS_FOR": os.path.join(self.state, "screen.png")}
        env.update({"DISPLAY": "", "WAYLAND_DISPLAY": ""})
        if display:
            env[display] = ":77"
        with mock.patch.dict(os.environ, env):
            return self.run_sim("--window-python", window or self.window, *extra)

    def test_closing_the_window_saves_and_ends_the_badge(self):
        code, text = self.run_window(10)
        self.assertEqual(code, 0, text)
        self.assertIn("state saved", text)
        self.assertNotIn("still running", text)
        self.assertEqual(self.flash()[-1], 0x42)
        with open(self.log) as f:
            args, own_session = eval(f.read())
        self.assertEqual(os.path.basename(args[0]), "window.py")
        self.assertEqual(args[-2:], ["--title", "ZenibaOS sim - " + os.path.basename(self.image)])
        self.assertTrue(own_session)

    def test_a_failed_window_leaves_the_badge_running(self):
        for code_of_window in (1, 3):
            code, text = self.run_window(code_of_window)
            self.assertEqual(code, 0, text)
            self.assertIn("the window failed (code %d)" % code_of_window, text)
            self.assertEqual(text.count("the window failed"), 1)
            self.assertIn("still running", text)
            self.assertEqual(self.flash()[-1], 0x42)

    def test_a_window_that_does_not_exit_is_killed(self):
        shown = badgesim.Window(argparse.Namespace(window=None), self.fail)
        shown.process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(shown.process.kill)
        with mock.patch.object(badgesim.Window, "WAIT", 0.1):
            shown.close()
        self.assertEqual(shown.process.returncode, -signal.SIGKILL)

    def test_a_window_that_cannot_start(self):
        code, text = self.run_window(0, window=os.path.join(self.dir, "none"))
        self.assertEqual(code, 0, text)
        self.assertIn("no window", text)
        self.assertIn("still running", text)

    def test_wayland_alone_is_a_display(self):
        code, text = self.run_window(10, display="WAYLAND_DISPLAY")
        self.assertEqual(code, 0, text)
        self.assertTrue(os.path.exists(self.log))

    def test_no_window_without_a_display_or_with_the_option(self):
        for extra, display in ((("--no-window",), "DISPLAY"), ((), None)):
            code, text = self.run_window(10, *extra, display=display, mode="")
            self.assertEqual(code, 0, text)
            self.assertNotIn("close the window", text)
            self.assertFalse(os.path.exists(self.log))


if __name__ == "__main__":
    unittest.main()

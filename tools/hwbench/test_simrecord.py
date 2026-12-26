# SPDX-License-Identifier: Apache-2.0
"""Tests for simrecord.py, simsteps.py and simsides.py, against the fake badge."""

import contextlib
import gc
import io
import itertools
import json
import os
import re
import struct
import subprocess
import tempfile
import time
import types
import unittest
from unittest import mock

import devices
import fakebadge
import repl
import serialmux
import simbackup
import simcompare
import simrecord
import simsides
import simsteps
import test_simbackup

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
    serial = simsides.EMULATED_SERIAL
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
        self.assertNotIn(">>>", json.dumps(got["console"]["boot"][:2]))
        self.assertEqual(got["facts"], {"port closed: boot": 1})
        self.assertEqual(got["state"]["selection"], ["clock", None, "saved", ""])
        self.assertEqual(got["state"]["slots"], ["clock", None, 2, 2])
        self.assertEqual(got["state"]["starts and stops"], [[1, 0], [0, 0]])
        self.assertEqual(got["state"]["public files"], {
            "/system/apps/": "folder", "/system/apps/clock/": "folder",
            "/system/apps/clock/main.py": simsides.sha256(b"clock")})
        self.assertEqual(got["state"]["private files"], {"/settings.json": simsides.sha256(b"{}")})
        self.assertEqual(got["screens"], [{"button": None, "shows": "the clock", "shot": "H5.08-01.png"}])

    def test_each_compared_restart_sets_the_clock_first(self):
        done = []
        self.side.restart = self.side.hold_c = self.side.disk_mode = lambda: done.append("restart")
        self.side.edit = lambda operations: None
        with mock.patch.object(self.r, "set_clock", lambda: done.append("clock")):
            with self.r.step("H4.03"):
                for restart in (self.r.boot, self.r.hold_c, lambda: self.r.drive([])):
                    done.clear()
                    restart()
                    self.assertEqual(done, ["clock", "restart"])

    def test_state_without_a_runtime(self):
        self.image.started = False
        with self.r.step("H4.03"):
            self.r.probe()
        self.assertEqual(self.saved("H4.03")["state"]["slots"], simsteps.NO_APP)

    def test_another_error_of_the_supervisor_is_no_state(self):
        def broken(n):
            raise RuntimeError("broken")
        self.image.occupant = broken
        self.fake.namespace["__builtins__"]["__import__"]("_zeniba").occupant = broken
        with self.assertRaises(repl.ReplError):
            with self.r.step("H4.03"):
                self.r.probe()
        self.assertIn("broken", self.saved("H4.03")["stopped"])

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

    def test_a_second_restart_is_not_lost(self):
        """A crash after the boot: the lines before it stay, and it counts."""
        def restart():
            since = self.side.badge.mark("restart")
            self.fake.reboot()
            self.side.wait_restart(simsides.BOOTED, since)
            self.fake.emit("Guru meditation\r\n")
            self.side.quiet()
            since = self.side.badge.mark("the crash")
            self.fake.reboot()
            self.side.wait_restart(simsides.BOOTED, since)
        with mock.patch.object(self.side, "restart", restart):
            with self.r.step("H5.08"):
                self.r.boot()
        got = self.saved("H5.08")
        self.assertIn("Guru meditation", " ".join(got["console"]["boot"]))
        self.assertEqual(got["facts"]["port closed: boot"], 2)

    def test_a_restart_that_is_over_before_the_first_look_counts(self):
        def port(event, count):
            end = time.monotonic() + 30
            while open(self.side.log).read().count('"%s ' % event) < count:
                self.assertLess(time.monotonic(), end, event)
                time.sleep(0.01)

        badge = self.side.badge
        badge.wait_connected(3.0)
        early = badge.mark("restart")
        self.fake.disconnect()
        port("close", 1)
        self.fake.connect()
        port("open", 2)
        self.fake.emit("ZenibaOS: Wi-Fi stays off\r\n")
        self.side.wait_restart(simsides.BOOTED, early, 3.0)
        with self.assertRaisesRegex(simsides.Stopped, "no restart"):
            self.side.wait_restart(simsides.BOOTED, badge.mark("later"), 0.5)

    def crash(self):
        """A restart that the recorder did not ask for."""
        self.fake.reboot()
        self.side.badge.wait_disconnected(3.0)
        self.side.badge.wait_connected(3.0)
        self.side.quiet()

    def test_every_close_outside_of_a_planned_restart_is_kept(self):
        def silent():
            self.fake.boot_text = ""
            self.crash()

        def edit(operations):
            self.crash()
            silent()

        with self.r.step("H5.05"):
            self.crash()
            self.r.take("buttons")
        silent()
        self.r.aside("between the steps")
        with mock.patch.object(self.side, "disk_mode", self.crash), mock.patch.object(self.side, "edit", edit), \
                mock.patch.object(self.r, "set_clock"):
            with self.r.step("H5.01"):
                self.r.drive([])
        self.assertEqual(self.saved("H5.05")["facts"], {"port closed: buttons": 1})
        self.assertEqual(self.saved("H5.01")["facts"], {
            "port closed: between the steps": 1, "port closed: disk mode": 1, "port closed: boot after the drive": 2})

    def test_the_restart_after_the_drive_is_a_fact_without_text(self):
        with mock.patch.object(self.side, "disk_mode"), mock.patch.object(self.side, "edit"), \
                mock.patch.object(self.r, "set_clock"):
            with self.r.step("H5.01"):
                self.r.drive([])
        self.assertEqual(self.saved("H5.01")["facts"]["port closed: boot after the drive"], 0)

    def test_restarts_after_a_cut_are_counted(self):
        def cut(number, total):
            for _ in range(number):
                self.crash()

        loop = mock.Mock(loop_code=lambda *_: "print('CUTLOOP saved x')", check_code=lambda: "pass",
                         parse_check=lambda _: {"private": "x"}, judge=lambda *_: {})
        with mock.patch.object(self.side, "cut_power", cut):
            with self.r.step("H8.1"):
                self.r.cut_save(1, loop)
                self.r.cut_save(2, loop)
        self.assertEqual(self.saved("H8.1")["facts"], {
            "port closed: saves, cut and boot 1": 1, "port closed: saves, cut and boot 2": 2})

    TRACE = 'Traceback (most recent call last):\r\n  File "x"\r\nKeyboardInterrupt: \r\n'

    def cut_with(self, planted):
        """H8.1's first cut, with text from the badge during the save loop.
        Returns what the comparer calls a crash in the kept lines."""
        def cut(number, total):
            self.fake.emit(planted)
            self.side.quiet()
            self.crash()

        loop = mock.Mock(loop_code=lambda *_: "print('CUTLOOP saved x')", check_code=lambda: "pass",
                         parse_check=lambda _: {"private": "x"}, judge=lambda *_: {})
        # The boot's prompt must be in the log, or the traceback joins it.
        self.side.badge.expect("^>>> $", 3.0, 0)
        # The shell runs, so our Ctrl-C has an answer. Until then no other byte
        # has one: an app does not read the console.
        self.fake.app_running, feed = True, self.fake._feed_friendly
        self.fake._feed_friendly = lambda byte: feed(byte) if byte == 3 or not self.fake.app_running else None
        with mock.patch.object(self.side, "cut_power", cut):
            with self.r.step("H8.1"):
                self.r.cut_save(1, loop)
        got = self.saved("H8.1")
        self.assertIn("Traceback", "".join(got["console not compared"]["saves, cut and boot 1"]))
        return [(what, found) for what, wanted, found in simcompare.missed("H8.1", got) if wanted == "no crash"]

    def test_the_answer_to_our_own_ctrl_c_is_no_crash(self):
        self.assertEqual(self.cut_with(""), [])

    def test_a_later_interrupt_in_the_save_loop_is_a_crash(self):
        self.assertEqual(self.cut_with(self.TRACE),
                         [("console not compared, saves, cut and boot 1", ["KeyboardInterrupt: "])])

    def test_a_traceback_between_the_mark_and_the_ctrl_c_is_a_crash(self):
        write, planted = self.side.badge.write, [self.TRACE]

        def late_write(data, log=None):
            if b"\x03" in data and planted:
                self.fake.emit(planted.pop())
                self.side.badge.expect("KeyboardInterrupt", 3.0, self.r.mark)
            write(data, log)

        # The boot's prompt must be in the log, or the planted line joins it.
        self.side.badge.expect("^>>> $", 3.0, 0)
        with mock.patch.object(self.side.badge, "write", late_write):
            with self.r.step("H8.1"):
                self.r.run("pass")
        got = self.saved("H8.1")
        self.assertIn(("console not compared, at the prompt", "no crash", ["KeyboardInterrupt: "]),
                      simcompare.missed("H8.1", got))

    # What can stand in the log: a write of Ctrl-C, a close, a prompt, and the
    # header, a frame and the last line of a traceback, of ours or another one,
    # and a frame with a prompt behind it.
    # A small letter is the same line, whose first byte came before the last
    # write although it stands behind it.
    LOG = {"W": ("tx", "\r\x03\x03"), "C": ("ev", "close eof"), "P": ("rx", ">>> "), "F": ("rx", '  File "x"'),
           "H": ("rx", "Traceback (most recent call last):"), "E": ("rx", "KeyboardInterrupt: "),
           "V": ("rx", "ValueError: x"), "Q": ("rx", '  File "x">>> ')}

    def log(self, order):
        out, written = [], 0.0
        for n, x in enumerate(order, 1):
            d, s = self.LOG[x.upper()]
            out.append({"d": d, "s": s, "m": written - 0.5 if x.islower() else float(n)})
            if d == "rx":
                out[-1]["p"] = x in "PpQ"
            if x == "W":
                written = float(n)
        return out

    def test_which_tracebacks_are_excused_in_every_order(self):
        """The rule, written a second time as a pattern over the letters: after
        a write only lines that are no header, prompt or close, then a header,
        frames and the exception, none of which came early."""
        rule, excused = re.compile("W[FfEeV]*(H)F*E"), 0
        for size in range(1, 7):
            for order in itertools.product("WCPQHhFEeV" if size < 6 else "WPHhEe", repeat=size):
                order = "".join(order)
                wanted = [len(re.sub("[WC]", "", order[:x.start(1)])) for x in rule.finditer(order)]
                excused += len(wanted)
                if simrecord.answers(self.log(order)) != wanted:
                    self.fail("%s: %s, not %s" % (order, simrecord.answers(self.log(order)), wanted))
        self.assertGreater(excused, 100)

    def test_lines_that_a_write_cuts_in_two(self):
        header, end, ctrl_c = "Traceback (most recent call last):", "KeyboardInterrupt: ", None
        for texts, wanted in (
                ((ctrl_c, "Trace~", header[5:], end), [0]),
                (("Trace~", ctrl_c, header[5:], end), []),
                ((ctrl_c, header, "Keyboard~", ctrl_c, "Interrupt: "), []),
                ((ctrl_c, header, end + "~", ctrl_c, ""), []),
                ((ctrl_c, header, end + "~"), []),
                ((">~", ctrl_c, ">> ~", header, end), []),
                ((">>> ~", ctrl_c, header, end), [1]),
                ((ctrl_c, ">>> " + header, end), []),
                ((ctrl_c, header, end + ">>> ~"), []),
                ((ctrl_c, header, '  File "x">>> ~', end), []),
                ((ctrl_c, header, '  File "x"', '  >>> File "y"', end), []),
                ((ctrl_c, header, "", end), [])):
            records = [{"d": "tx", "s": "\r\x03\x03", "m": n} if x is None else
                       {"d": "rx", "s": x.rstrip("~"), "p": x.endswith("~"), "m": n} for n, x in enumerate(texts)]
            self.assertEqual((texts, simrecord.answers(records)), (texts, wanted))

    def test_the_multiplexer_logs_a_new_partial_line_behind_a_later_write(self):
        """Why the time counts too: only an old partial line is logged before
        the write."""
        mux = serialmux.Mux("x", os.path.join(self.tmp, "mux.jsonl"), os.path.join(self.tmp, "x.sock"),
                            partial_ms=60000)
        mux._log_fd = os.open(mux._log_path, os.O_WRONLY | os.O_CREAT, 0o600)
        self.addCleanup(os.close, mux._log_fd)
        mux._ingest(b"Traceback (most")
        mux._write_record("tx", "\r\x03\x03")
        mux._ingest(b" recent call last):\r\nKeyboardInterrupt: \r\n")
        records = repl.logparse.read_log(mux._log_path)
        self.assertEqual([x["d"] for x in records], ["tx", "rx", "rx"])
        self.assertLess(records[1]["m"], records[0]["m"])
        self.assertEqual(simrecord.answers(records), [])

    def test_no_line_falls_between_two_reads(self):
        """A line that comes right after the reading of the log."""
        read, late = simrecord.read_log, ["in between"]

        def read_log(path, offset):
            got = read(path, offset)
            if late:
                text = late.pop()
                self.fake.emit(text + "\r\n")
                self.side.badge.expect(text, 3.0, 0)
            return got

        with self.r.step("H5.05"):
            self.fake.emit("first\r\n")
            self.side.badge.expect("first", 3.0, 0)
            with mock.patch.object(simrecord, "read_log", read_log):
                self.r.take("one")
            self.r.take("two")
        console = self.saved("H5.05")["console"]
        self.assertIn("first", " ".join(console["one"]))
        self.assertIn("in between", " ".join(console["two"]))

    def test_lines_at_the_prompt_are_kept(self):
        """What a running app prints between the Ctrl-C and the end of the code,
        and what comes between two steps."""
        with self.r.step("H5.05"):
            self.r.run("print('a worker says so')")
        self.r.run("print('between two steps')")
        with self.r.step("H5.06"):
            pass
        for id, text in (("H5.05", "a worker says so"), ("H5.06", "between two steps")):
            got = self.saved(id)
            self.assertIn(text, json.dumps(got["console not compared"]))
            self.assertNotIn(text, json.dumps(got["console"]))

    def soft(self):
        with mock.patch.object(simrecord.Recorder, "SOFT_S", 0.5):
            with self.r.step("SOFT"):
                self.r.soft_reset()
        facts = self.saved("SOFT")["facts"]
        return (facts["after the soft reset"], facts["soft reset: the port closed, times"],
                facts["soft reset: the port is there at the end"], facts["soft reset: error"])

    def test_soft_reset_without_an_answer(self):
        self.assertEqual(self.soft(), ("no answer in 0 s", 0, True, "ReplTimeout"))
        self.assertEqual(self.side.recovered, 1)

    def test_soft_reset_that_takes_the_port_away(self):
        with mock.patch.object(self.side.badge, "write", lambda data: self.fake.disconnect()):
            self.assertEqual(self.soft(), ("the port is gone", 1, False, "ReplTimeout"))
        self.assertEqual(self.side.recovered, 1)

    def test_soft_reset_that_answers(self):
        with mock.patch.object(self.side.badge, "write", lambda data: self.fake.emit(self.fake.boot_text)):
            self.assertEqual(self.soft(), ("started the shell again", 0, True, "none"))
        self.assertEqual(self.side.recovered, 0)

    def test_trouble_at_the_bench_is_recorded(self):
        for error in (RuntimeError("unmount failed"), devices.AmbiguousDevice("two drives"), KeyboardInterrupt(),
                      subprocess.CalledProcessError(1, "gdbus", stderr=b"not authorised")):
            with self.assertRaises(type(error)):
                with self.r.step("H8.3"):
                    raise error
            self.assertIn(type(error).__name__, self.saved("H8.3")["stopped"])
            self.assertIsInstance(error, simrecord.TROUBLE)
        self.assertIn("not authorised", self.saved("H8.3")["stopped"])

    def test_an_earlier_attempt_is_kept(self):
        with self.assertRaises(RuntimeError):
            with self.r.step("H5.08"):
                raise RuntimeError("first")
        with self.r.step("H5.08"):
            pass
        with open(self.path) as f:
            data = json.load(f)
        self.assertNotIn("stopped", data["steps"]["H5.08"])
        self.assertEqual([x["stopped"] for x in data["replaced"]["H5.08"]], ["RuntimeError: first"])

    def record(self, group, start=None):
        """The command's own loop, with one group."""
        args = types.SimpleNamespace(start=start, uf2=self.uf2, pair_drive=None)
        with mock.patch.object(simsteps, "GROUPS", ((group, (simsteps.BY_ID["H5.08"],)),)), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = simrecord.record(args, self.side, self.path)
        with open(self.path) as f:
            return code, err.getvalue(), json.load(f)

    def test_the_command_names_the_step_that_stopped(self):
        released = []

        def group(r):
            with r.step("H5.08"):
                raise KeyboardInterrupt

        with mock.patch.object(self.side, "open", lambda: None), \
                mock.patch.object(self.side, "close", lambda: released.append(1)):
            code, err, data = self.record(group)
        self.assertEqual((code, released), (130, [1]))
        self.assertIn("in the step H5.08: KeyboardInterrupt", err)
        self.assertIn("in the step H5.08: KeyboardInterrupt", data["stops"][0])
        self.assertIn("KeyboardInterrupt", data["steps"]["H5.08"]["stopped"])

    def test_the_step_that_stopped_is_not_the_one_with_the_same_reason(self):
        """An older attempt that stopped for the same reason stays in the record."""
        reason = "RuntimeError: x"
        with open(self.path, "w") as f:
            json.dump({"side": "emulator", "serial": self.side.serial, "sessions": [], "steps": {"SMOKE.1": {"stopped": reason}},
                       "image": simrecord.identify(self.side, self.uf2)}, f)

        def group(r):
            with r.step("H5.08"):
                raise RuntimeError("x")

        with mock.patch.object(self.side, "open"), mock.patch.object(self.side, "close"), \
                mock.patch.object(self.side, "restart"), mock.patch.object(self.side, "disk_mode"), \
                mock.patch.object(self.side, "edit"):
            _, err, data = self.record(group, "H5.08")
        self.assertIn("in the step H5.08: " + reason, err)
        self.assertIn("go on with --from H5.08", err)
        self.assertEqual(data["stops"], ["in the step H5.08: " + reason])

    def test_a_stop_outside_of_a_step_names_the_step_to_go_on_with(self):
        def group(r):
            raise RuntimeError("x")

        with mock.patch.object(self.side, "open"), mock.patch.object(self.side, "close"):
            _, err, data = self.record(group)
            self.assertIn("outside of a step", err)
            self.assertIn("go on with --from H5.08", err)
            # Before the first group: the badge is known, and no step has run.
            with mock.patch.object(self.side, "prompt", side_effect=RuntimeError("x")), \
                    mock.patch.object(simrecord, "identify", return_value=data["image"]):
                self.assertIn("go on with --from SMOKE.1", self.record(group)[1])
            os.unlink(self.path)
            args = types.SimpleNamespace(start=None, uf2=self.uf2, pair_drive=None)
            with mock.patch.object(simrecord, "identify", side_effect=RuntimeError("x")), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(simrecord.record(args, self.side, self.path), 1)
        self.assertIn("without --from", err.getvalue())
        self.assertFalse(os.path.exists(self.path))

    def test_goes_on_only_with_the_record_of_the_same_badge(self):
        for side, serial in (("badge", self.side.serial), ("emulator", "8899aabbccddeeff"), (None, None)):
            with open(self.path, "w") as f:
                json.dump({"side": side, "serial": serial, "steps": {}}, f)
            with mock.patch.object(self.side, "open", side_effect=AssertionError("opened")), \
                    mock.patch.object(self.side, "close"):
                with self.assertRaisesRegex(SystemExit, "is the record of the .*Nothing was touched"):
                    self.record(lambda r: None, "H5.08")

    def test_identity(self):
        got = simrecord.identify(self.side, self.uf2)
        self.assertEqual((got["version"], got["machine"], got["flash_sha256"]),
                         ("v1", "Tufty", simsides.sha256(FLASH)))
        self.assertEqual(got["uf2_sha256"], simsides.sha256(uf2()))
        # Without the RP2350-E10 block.
        self.assertEqual(got["flash_ranges"], [[0x10000000, 0x10000000 + len(FLASH)]])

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
            command = ["badge", "--uf2", "x", "--work", tmp, "--serial", "0" * 16]
            self.assertEqual(simrecord.main(command), 0)
            self.assertEqual(simrecord.main(command + ["--go"]), 0)
            self.assertEqual(out.getvalue().count("Nothing was touched"), 2)
            with self.assertRaisesRegex(SystemExit, "backup is not good.*Nothing was touched"):
                simrecord.main(command + ["--go", "--backup", tmp])

    def test_the_backup_of_another_badge(self):
        other = "8899aabbccddeeff"
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(simbackup, "PARTS", test_simbackup.PARTS), \
                mock.patch.object(simsides, "Hardware", side_effect=AssertionError("opened")):
            tool = simbackup.Picotool(other.upper(), run=test_simbackup.FakePicotool(other.upper()))
            folder = simbackup.save(os.path.join(tmp, "backups"), other, tool, say=lambda text: None)
            command = ["badge", "--uf2", "x", "--work", tmp, "--backup", folder, "--go", "--serial"]
            with self.assertRaisesRegex(SystemExit, "it is of the badge 8899AABBCCDDEEFF.*Nothing was touched"):
                simrecord.main(command + ["0011223344556677"])
            with self.assertRaisesRegex(AssertionError, "opened"):  # its own badge goes on
                simrecord.main(command + [other])

    def test_an_old_record_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.mkdir(os.path.join(tmp, "apps"))
            command = ["emulator", "--uf2", "x", "--work", tmp, "--program", "x"]
            with self.assertRaisesRegex(SystemExit, "no record"):
                simrecord.main(command + ["--from", "H5.08"])
            with open(os.path.join(tmp, "emulator.json"), "w") as f:
                f.write("{}")
            with self.assertRaisesRegex(SystemExit, "there already"):
                simrecord.main(command)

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

    def test_the_interrupted_copy_is_made_again(self):
        calls, facts = [], {}
        stub = mock.MagicMock()
        stub.drive = lambda operations, cut=None: calls.append((operations, cut))
        stub.fact = facts.__setitem__
        with mock.patch.object(simsteps, "CUT_BYTES", 1000), mock.patch.object(simsteps, "test_app", list):
            stub.digest = lambda path: simsides.sha256(calls[0][1][0]) if path == "/system/cut.bin" else None
            simsteps.cut_copy(stub)
        operations, (data, path) = calls[0]
        self.assertEqual((len(data), path), (1000, "cut.bin"))
        self.assertIn(("file", data, path), operations)
        self.assertEqual(facts, {"the repeated copy is whole on the badge": True})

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
            # A number that is not on the list and an empty reason are asked again.
            numbers, reasons = iter(["", ",", " , ,", "\u00b2", "4", "2"]), iter(["", "no seconds"])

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
                if "numbers" in text:
                    return next(numbers)
                if "differs?" in text:
                    return next(reasons)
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
                    self.assertEqual(side.walk((("b", "WK free"), ("a", "x"), ("a", "y")), None),
                                     ["same", "not the same: no seconds", "same"])
                    side.wait_line("worker Minutely stopped", since, 3.0)
                    actions += [recovery, fake.disconnect, back]
                    side.hold_c()
                    side.cut_power(1, 1)
                    self.assertEqual(actions, [])
                    self.assertTrue(side.badge.connected())
                finally:
                    side.close()
                    fake.stop()

    def drive(self, answers):
        """A badge's side whose lsblk gives these answers, and what was done."""
        done = []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        side = simsides.Hardware(tmp.name, "0011223344556677", simsides.Person(say=done.append, sound=False))
        answers = iter(answers)

        def lsblk():
            path, serial, tran = next(answers)
            return [{"path": path, "fstype": "vfat", "size": 1, "serial": serial, "tran": tran}]

        for name, value in (("lsblk", lsblk), ("mount", lambda path: done.append("mount " + path)),
                            ("unmount", lambda path: done.append("unmount " + path)),
                            ("eject", lambda path: done.append("eject " + path))):
            patch = mock.patch.object(devices, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(simsides.subprocess, "run", lambda *a, **k: done.append("format"))
        patch.start()
        self.addCleanup(patch.stop)
        return side, done

    def test_a_device_that_changed_is_left_alone(self):
        good = ("/dev/sdx", "0011223344556677", "usb")
        for other in (("/dev/sdx", "8899aabbccddeeff", "usb"), ("/dev/sdx", good[1], "sata"), ("/dev/sdy",) + good[1:]):
            # The drive is found, and then something else has its name.
            side, done = self.drive([good, other, other])
            with self.assertRaisesRegex(simsides.SideError, "no longer the badge's drive"):
                side.edit([("format",)])
            self.assertEqual(done, [])
            # The same after the unmount: nothing is formatted.
            side, done = self.drive([good, good, other])
            with self.assertRaises(simsides.SideError):
                side.edit([("format",)])
            self.assertEqual(done, ["unmount /dev/sdx"])

    def test_a_device_that_changed_before_the_mount_or_the_eject(self):
        good, other = ("/dev/sdx", "0011223344556677", "usb"), ("/dev/sdx", "8899aabbccddeeff", "usb")
        side, done = self.drive([good, other, other])
        side.badge = mock.Mock()
        with self.assertRaisesRegex(simsides.SideError, "no longer the badge's drive"):
            side.edit([("clear",)])
        self.assertEqual(done, [])
        side, done = self.drive([good, good, other])
        side.badge = mock.Mock()
        with self.assertRaisesRegex(simsides.SideError, "no longer the badge's drive"):
            side.edit([])
        self.assertEqual(done, ["unmount /dev/sdx"])

    def test_the_drive_is_let_go_after_a_stop(self):
        good = ("/dev/sdx", "0011223344556677", "usb")
        side, done = self.drive([good] * 9)
        with mock.patch.object(simsides.Hardware, "_apply", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                side.edit([("clear",)])
        side.release()
        side.release()
        self.assertEqual(done, ["mount /dev/sdx", "unmount /dev/sdx"])

    def test_the_emulator_says_why_it_ended(self):
        with tempfile.TemporaryDirectory() as tmp:
            side = simsides.Emulator(tmp, "x", "x", "x")
            self.addCleanup(side.close)
            self.assertIsNone(side.ended())
            with open(side.console, "w") as f:
                f.write('time=1 level=ERROR msg="core0 halted" reason="execution from address 0" pc=0\n')
            side.process = types.SimpleNamespace(poll=lambda: 3, returncode=3)
            self.assertEqual(side.ended(), "the emulator ended with code 3: core0 halted, execution from address 0")
            side.process = None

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

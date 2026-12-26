# SPDX-License-Identifier: Apache-2.0
"""The runner end to end: a session, the mux in its own process, the fake
badge, and a small phase with an auto step, a manual step, a step that
needs the operator and a failing step."""

import contextlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import evidence
import fakebadge
import hwbench
import phases
import repl


def _quiet(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = hwbench.main(argv)
    return rc, out.getvalue()


def _hello(ctx):
    b = phases.badge_ready(ctx, timeout=5.0)
    return {"answer": b.run("print('hello', 6 * 7)").strip()}


def _needs_flag(ctx):
    flag = ctx.path / "flag"
    if not flag.exists():
        raise phases.NeedOperator("Create the flag.", "Nothing")
    return {"flag": True}


SECRET = "a-test-passphrase"


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.link = d / "ttyFAKE"
        self.fake = fakebadge.FakeBadge(str(self.link)).start()
        self.addCleanup(self.fake.stop)
        self.session = d / "session"
        self.bench = d / "bench"
        self.bench.mkdir(mode=0o700)
        phases.write_private(self.bench / "redact.txt", SECRET + "\n")
        for name, value in (("HWBENCH_SESSION", self.session), ("BENCH", self.bench)):
            self.addCleanup(self._restore_env, name, os.environ.get(name))
            os.environ[name] = str(value)
        phases.PHASES["T9"] = [
            phases.Step("T9.01", "Hello through the raw REPL", action=_hello,
                        expect=(("answer", r"hello 42"),), timeout=3.0, gates=("test gate",)),
            phases.Step("T9.02", "Press A", "manual", instruction="Press A.", screen="A pressed",
                        expect=(("press", r"^ZenibaOS: pressed A$"),), timeout=3.0),
            phases.Step("T9.03", "Needs the operator first", action=_needs_flag),
            phases.Step("T9.04", "Never printed", expect=(("absent", r"never printed"),), timeout=0.5),
        ]
        self.addCleanup(phases.PHASES.pop, "T9", None)
        self.assertEqual(_quiet(["init", "--note", "test"])[0], 0)
        self.assertEqual(_quiet(["mux", "start", "--device", str(self.link)])[0], 0)
        self.addCleanup(_quiet, ["mux", "stop"])

    @staticmethod
    def _restore_env(name, old):
        if old is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = old

    def _phase(self, *steps):
        phases.PHASES["T9"] = list(steps)

    def _last(self, step_id):
        return evidence.Session.open(self.session).latest()[step_id]

    def _verdicts(self):
        return {k: v["verdict"] for k, v in evidence.Session.open(self.session).latest().items()}

    def test_phase(self):
        rc, out = _quiet(["run", "T9"])
        self.assertEqual(rc, hwbench.EXIT_MANUAL, out)
        self.assertIn("MANUAL T9.02", out)
        self.assertEqual(self._verdicts(), {"T9.01": "pass"})

        # The operator presses A; the badge prints the line the step expects.
        time.sleep(0.2)
        self.fake.emit("ZenibaOS: pressed A\r\n")
        rc, out = _quiet(["done", "T9.02", "--pass", "--note", "saw A"])
        # T9.02 passes, then T9.03 asks for the operator.
        self.assertEqual(rc, hwbench.EXIT_MANUAL, out)
        self.assertIn("Create the flag.", out)
        self.assertEqual(self._verdicts()["T9.02"], "pass")

        (self.session / "flag").write_text("x")
        rc, out = _quiet(["done", "T9.03", "--pass"])
        # T9.03 passes on its second run, then T9.04 fails its check.
        self.assertEqual(rc, hwbench.EXIT_FAIL, out)
        v = self._verdicts()
        self.assertEqual((v["T9.03"], v["T9.04"]), ("pass", "fail"))

        rc, out = _quiet(["skip", "T9.04", "--note", "not on this board"])
        self.assertEqual(rc, 0, out)
        self.assertIn("phase T9 complete", out)
        self.assertEqual(self._verdicts()["T9.04"], "skip")

        rc, report = _quiet(["report"])
        self.assertEqual(rc, 0)
        self.assertIn("T9.01", report)
        self.assertIn("test gate", report)

    def test_manual_failure_keeps_the_step(self):
        _quiet(["run", "T9"])
        rc, out = _quiet(["done", "T9.02", "--fail", "--note", "screen stayed dark"])
        self.assertEqual(rc, hwbench.EXIT_FAIL, out)
        self.assertEqual(self._verdicts()["T9.02"], "fail")
        state = evidence.Session.open(self.session).get_state()
        self.assertEqual(state["next"], "T9.02")

    def test_a_failure_on_a_resumed_step_is_a_failure(self):
        proof = Path(self.tmp.name) / "proof.txt"
        proof.write_text("x")
        self.assertEqual(_quiet(["run", "T9", "--only", "T9.03"])[0], hwbench.EXIT_MANUAL)
        (self.session / "flag").write_text("x")  # the action would pass now
        rc, out = _quiet(["done", "T9.03", "--fail", "--note", "could not", "--attach", str(proof)])
        self.assertEqual(rc, hwbench.EXIT_FAIL, out)
        rec = self._last("T9.03")
        self.assertEqual((rec["verdict"], [a["name"] for a in rec["attachments"]]), ("fail", ["proof.txt"]))

    def test_a_resumed_step_keeps_its_attachments(self):
        proof = Path(self.tmp.name) / "proof.txt"
        proof.write_text("x")
        _quiet(["run", "T9", "--only", "T9.03"])
        (self.session / "flag").write_text("x")
        _quiet(["done", "T9.03", "--pass", "--attach", str(proof), "--no-continue"])
        rec = self._last("T9.03")
        self.assertEqual((rec["verdict"], [a["name"] for a in rec["attachments"]]), ("pass", ["proof.txt"]))

    def test_a_measurement_waits_for_its_values(self):
        self._phase(phases.Step("T9.01", "Measure", "measure", instruction="Read the meter.", asks=("ma", "v")))
        rc, out = _quiet(["run", "T9"])
        self.assertEqual(rc, hwbench.EXIT_MANUAL, out)
        self.assertEqual(self._verdicts(), {})
        with self.assertRaises(SystemExit) as e:
            _quiet(["done", "T9.01", "--pass", "--value", "ma=70"])
        self.assertIn("v", str(e.exception))
        with self.assertRaises(SystemExit):
            _quiet(["record", "T9.01", "--verdict", "info", "--note", "x"])
        rc, out = _quiet(["done", "T9.01", "--pass", "--value", "ma=70", "--value", "v=5"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(self._last("T9.01")["data"], {"ma": "70", "v": "5"})

    def test_skip_refuses_while_another_step_is_pending(self):
        _quiet(["run", "T9", "--only", "T9.03"])
        with self.assertRaises(SystemExit):
            _quiet(["skip", "T9.02", "--note", "x"])
        self.assertEqual(evidence.Session.open(self.session).get_state()["pending"]["id"], "T9.03")

    def test_an_after_check_that_breaks_leaves_a_record(self):
        def broken(ctx):
            raise phases.NeedOperator("connect it")

        self._phase(phases.Step("T9.01", "Breaks", "manual", instruction="x", after=broken))
        _quiet(["run", "T9"])
        rc, out = _quiet(["done", "T9.01", "--pass"])
        self.assertEqual(rc, hwbench.EXIT_FAIL, out)
        self.assertEqual(self._last("T9.01")["verdict"], "fail")

    def _launch(self, *lines):
        def action(ctx):
            for line in lines:
                self.fake.emit("ZenibaOS: %s\r\n" % line)

        return action

    def test_a_failure_line_after_the_expected_one_fails(self):
        self._phase(phases.Step("T9.01", "Launch", expect=(("up", phases._ZEN + "foreground clock launched"),),
                                action=self._launch("foreground clock launched as instance 1",
                                                    "foreground clock failed to start: AttributeError"),
                                fail_on=(phases._FG_FAILED,), settle=1.0, timeout=3.0))
        self.assertEqual(_quiet(["run", "T9"])[0], hwbench.EXIT_FAIL)

    def _limits_of_a_reset(self, *flags):
        """Runs H5.08, whose waits all end at once, and returns their limits."""
        limits = []

        def wait(name):
            def ends(badge, *args, **named):
                limits.append((name, named["timeout"] if named else args[-1]))
                return True
            return ends

        def checks(ctx, step, offset, deadline):
            limits.append(("boot lines", round(deadline - time.monotonic())))
            return []

        with mock.patch.multiple(repl.Badge, wait_connected=wait("port"), interrupt=wait("prompt"),
                                 reset=wait("raw prompt"), wait_closed=wait("unplug"),
                                 wait_reopened=wait("port")), \
                mock.patch.object(hwbench, "_checks", checks):
            rc, out = _quiet(["run", "H5", "--only", "H5.08", *flags])
        self.assertEqual(rc, 0, out)
        return limits

    def _until_recorded(self, event, count):
        """Waits until the mux has written this record so many times."""
        end = time.monotonic() + 30
        while (self.session / "serial.jsonl").read_text().count('"%s ' % event) < count:
            self.assertLess(time.monotonic(), end, event)
            time.sleep(0.01)

    def _restart_ends(self):
        """The port closes and opens again, and both are over on return."""
        path = self.session / "serial.jsonl"
        self._until_recorded("open", 1)
        closed, opened = (path.read_text().count('"%s ' % event) for event in ("close", "open"))
        self.fake.disconnect()
        self._until_recorded("close", closed + 1)
        self.fake.connect()
        self._until_recorded("open", opened + 1)

    def test_a_restart_that_is_over_before_the_first_look_counts(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        with mock.patch.object(repl.Badge, "reset", lambda badge, timeout: self._restart_ends()):
            phases.reset_via_repl(ctx)

    def test_a_badge_that_does_not_reset_fails(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        self._restart_ends()  # before the mark, so it must not count
        phases.badge_ready(ctx)
        with mock.patch.object(repl.Badge, "reset", lambda badge, timeout: None), \
                mock.patch.object(phases, "badge_ready", lambda ctx: ctx.badge()), \
                mock.patch.object(ctx, "limit", lambda seconds: 0.5):
            with self.assertRaisesRegex(phases.StepError, "the badge did not reset"):
                phases.reset_via_repl(ctx)

    def _eject(self, restart):
        """Runs eject() on a drive whose eject does `restart`."""
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        drive = mock.Mock()
        drive.eject.side_effect = lambda path: restart() or "eject"
        with mock.patch.object(phases, "devices", lambda: drive):
            return phases.eject(ctx, {"path": "/dev/none"})

    def test_an_eject_whose_restart_is_over_before_the_first_look(self):
        def restart():
            self._restart_ends()
            self.fake.emit("ZenibaOS: launcher: 2 packages\r\n")

        self.assertEqual(self._eject(restart), "eject")

    def test_an_eject_without_a_restart_fails(self):
        self._restart_ends()  # before the mark, so it must not count
        wait = repl.Badge.wait_closed
        with mock.patch.object(repl.Badge, "wait_closed", lambda badge, since, timeout: wait(badge, since, 0.5)):
            with self.assertRaisesRegex(phases.StepError, "did not reset after the eject"):
                self._eject(lambda: None)

    def test_a_badge_that_stays_away_fails(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        phases.badge_ready(ctx)

        def leave(badge, timeout):
            self.fake.disconnect()
            self._until_recorded("close", 1)

        with mock.patch.object(repl.Badge, "reset", leave), \
                mock.patch.object(phases, "badge_ready", lambda ctx: ctx.badge()), \
                mock.patch.object(ctx, "limit", lambda seconds: 0.5):
            with self.assertRaisesRegex(phases.StepError, "did not come back after the reset"):
                phases.reset_via_repl(ctx)

    def test_a_badge_keeps_its_limits(self):
        self.assertEqual(self._limits_of_a_reset(), [
            ("port", 20), ("prompt", 5), ("raw prompt", 30), ("unplug", 10), ("port", 30), ("boot lines", 30)])
        self.assertNotIn("emulated", self._last("H5.08")["data"])

    def test_the_emulator_gets_longer(self):
        self.assertEqual(self._limits_of_a_reset("--emulated"), [
            ("port", 80), ("prompt", 20), ("raw prompt", 120), ("unplug", 40), ("port", 120), ("boot lines", 120)])
        self.assertIs(self._last("H5.08")["data"]["emulated"], True)

    def test_a_badge_never_gets_the_emulators_limits(self):
        for device in ("/dev/ttyACM0", "", None):
            evidence.Session.open(self.session).update_info(mux_device=device)
            with self.assertRaises(SystemExit) as e:
                _quiet(["run", "T9", "--emulated"])
            self.assertIn("only for the emulator's port", str(e.exception))
        self.assertEqual(self._verdicts(), {})

    def test_expected_lines_out_of_order_fail(self):
        for first, second, want in (("one", "two", "pass"), ("two", "one", "fail")):
            self._phase(phases.Step("T9.01", "Order", expect=(("1", "ZenibaOS: one"), ("2", "ZenibaOS: two")),
                                    action=self._launch(first, second), in_order=True, timeout=3.0))
            _quiet(["run", "T9", "--only", "T9.01"])
            self.assertEqual(self._last("T9.01")["verdict"], want)

    def test_secrets_stay_out_of_the_session(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        said = []
        ctx.out = said.append
        ctx.run(["true", SECRET])
        self.assertEqual(said, ["$ true [redacted]"])
        with self.assertRaises(phases.StepError) as e:
            ctx.run(["sh", "-c", "echo %s >&2; exit 3" % SECRET])
        self.assertNotIn(SECRET, str(e.exception))
        b = phases.badge_ready(ctx, timeout=5.0)
        self.assertEqual(b.run("x = %r\nprint(len(x))" % SECRET, secret=True).strip(), str(len(SECRET)))
        self.assertEqual(ctx.session.leaks(), [])
        self.assertIn("[code withheld]", (self.session / "serial.jsonl").read_text())

        # What slips past all of that stops the report.
        (self.session / "fixture.out").write_text("key " + SECRET)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            rc, out = _quiet(["report"])
        self.assertEqual((rc, out), (hwbench.EXIT_FAIL, ""))
        self.assertIn("fixture.out", err.getvalue())
        self.assertNotIn(SECRET, err.getvalue())

    def test_a_generated_key_is_a_secret_at_once(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        hs = phases.hotspot_env(ctx)
        with self.assertRaises(evidence.SessionError):
            ctx.session.update_info(oops=hs["key"])
        self.assertIn(hs["key"], (self.bench / "redact.txt").read_text())
        self.assertIn(SECRET, (self.bench / "redact.txt").read_text())

    def test_recording_needs_the_list_of_secrets(self):
        del os.environ["BENCH"]
        with self.assertRaises(SystemExit):
            _quiet(["run", "T9"])
        self.assertEqual(self._verdicts(), {})

    def test_the_public_volume_needs_a_known_badge(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        with self.assertRaises(phases.StepError) as e:
            phases.public_volume(ctx, timeout=0.1)
        self.assertIn("serial number", str(e.exception))

    def test_a_boot_drive_beside_a_running_badge_is_not_flashed(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        ctx.session.update_info(board={"usb_serial": "49a88fae7ca2f00b"})
        self.assertTrue(ctx.badge().wait_connected(3.0))
        import devices

        with mock.patch.object(phases, "image_path", return_value=Path("x.uf2")), \
                mock.patch.object(devices, "lsblk", return_value=[]), \
                mock.patch.object(devices, "find_boot_drive", return_value={"path": "/dev/sdz1"}), \
                mock.patch.object(devices, "mount") as mounted:
            with self.assertRaises(phases.StepError) as e:
                phases.flash(ctx, "candidate")
        self.assertIn("another board", str(e.exception))
        mounted.assert_not_called()

    def test_another_boards_boot_drive_is_not_flashed(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        ctx.session.update_info(board={"usb_serial": "49a88fae7ca2f00b"})
        import devices

        drive = {"path": "/dev/sdz1", "serial": None, "parent": {"serial": "E0C9125B0D9B"}}
        with mock.patch.object(phases, "image_path", return_value=Path("x.uf2")), \
                mock.patch.object(devices, "lsblk", return_value=[]), \
                mock.patch.object(devices, "find_boot_drive", return_value=drive), \
                mock.patch.object(type(ctx.badge()), "connected", return_value=False), \
                mock.patch.object(devices, "mount") as mounted:
            with self.assertRaises(phases.StepError) as e:
                phases.flash(ctx, "candidate")
        self.assertIn("not the badge's", str(e.exception))
        mounted.assert_not_called()

    def test_the_fixture_stops_when_this_process_started_it(self):
        import subprocess
        import sys

        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "fixture.py"])
        (ctx.path / "fixture.pid").write_text("%d good\n" % p.pid)
        self.assertEqual(phases.fixture_pid(ctx), (p.pid, "good"))
        phases.fixture_stop(ctx)
        self.assertEqual(phases.fixture_pid(ctx), (None, None))
        p.returncode = 0  # collected by fixture_pid()

    def test_a_stale_pid_file_stops_nothing(self):
        import subprocess
        import sys

        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            (ctx.path / "fixture.pid").write_text("%d good\n" % p.pid)
            self.assertEqual(phases.fixture_pid(ctx), (None, None))
            phases.fixture_stop(ctx)
            self.assertIsNone(p.poll())
        finally:
            p.kill()
            p.wait()

    def test_a_session_without_a_serial_flashes_nothing(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        ctx.session.update_info(board={})
        import devices

        drive = {"path": "/dev/sdz1", "serial": None, "parent": {"serial": "E0C9125B0D9B"}}
        with mock.patch.object(phases, "image_path", return_value=Path("x.uf2")), \
                mock.patch.object(devices, "lsblk", return_value=[]), \
                mock.patch.object(devices, "find_boot_drive", return_value=drive), \
                mock.patch.object(type(ctx.badge()), "connected", return_value=False), \
                mock.patch.object(devices, "mount") as mounted:
            with self.assertRaises(phases.StepError) as e:
                phases.flash(ctx, "candidate")
        self.assertIn("names no badge", str(e.exception))
        mounted.assert_not_called()

    def test_a_session_without_a_serial_leaves_the_badge_running(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        ctx.session.update_info(board={})
        import devices

        with mock.patch.object(phases, "image_path", return_value=Path("x.uf2")), \
                mock.patch.object(devices, "lsblk", return_value=[]), \
                mock.patch.object(devices, "find_boot_drive", return_value=None), \
                mock.patch.object(type(ctx.badge()), "bootloader") as boot:
            with self.assertRaises(phases.StepError):
                phases.flash(ctx, "candidate")
        boot.assert_not_called()

    def test_bench_script_requires_exclusive_serial_access(self):
        ctx = mock.Mock()
        ctx.mux_running.return_value = True
        ctx.badge.return_value.status.return_value = {"path": str(self.link)}
        with mock.patch.object(hwbench, "mux_stop", return_value=1), mock.patch.object(phases.subprocess, "run") as run:
            with self.assertRaisesRegex(phases.StepError, "serial mux still running"):
                phases.bench_sh(ctx, "record")
            run.assert_not_called()

    def test_flash_needs_the_mux(self):
        self.assertEqual(_quiet(["mux", "stop"])[0], 0)
        self.assertFalse(hwbench.mux_alive(self.session))
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        with mock.patch.object(phases, "image_path", return_value=Path("x.uf2")):
            with self.assertRaises(phases.StepError) as e:
                phases.flash(ctx, "candidate")
        self.assertIn("mux", str(e.exception))

    def test_an_error_that_quotes_a_secret_still_leaves_a_record(self):
        def action(ctx):
            raise phases.StepError("bad line: " + SECRET)

        self._phase(phases.Step("T9.01", "Leaky", action=action))
        self.assertEqual(_quiet(["run", "T9"])[0], hwbench.EXIT_FAIL)
        self.assertEqual(self._last("T9.01")["observed"], "bad line: [redacted]")

    def test_a_failure_keeps_its_figures(self):
        def action(ctx):
            raise phases.StepError("too slow", data={"runs": {"a": {"up_after_on_s": 120.0}}})

        self._phase(phases.Step("T9.01", "Slow", action=action))
        self.assertEqual(_quiet(["run", "T9"])[0], hwbench.EXIT_FAIL)
        self.assertEqual(self._last("T9.01")["data"], {"runs": {"a": {"up_after_on_s": 120.0}}})

    def test_a_lost_list_of_secrets_stops_recording(self):
        (self.bench / "redact.txt").unlink()
        phases.write_private(self.bench / "hotspot.json", "{}")
        with self.assertRaises(SystemExit):
            _quiet(["run", "T9"])
        with self.assertRaises(SystemExit):
            _quiet(["report"])

    def test_attachments_survive_a_second_request(self):
        proof = Path(self.tmp.name) / "proof.txt"
        proof.write_text("x")
        _quiet(["run", "T9", "--only", "T9.03"])
        self.assertEqual(_quiet(["done", "T9.03", "--pass", "--attach", str(proof)])[0], hwbench.EXIT_MANUAL)
        (self.session / "flag").write_text("x")
        _quiet(["done", "T9.03", "--pass", "--no-continue"])
        self.assertEqual([a["name"] for a in self._last("T9.03")["attachments"]], ["proof.txt"])

    def test_checks_read_only_what_follows_the_last_reset(self):
        def action(ctx):
            self._launch("foreground clock launched as instance 1")(ctx)
            time.sleep(0.3)
            ctx.check_from = ctx.badge().mark("reset")

        self._phase(phases.Step("T9.01", "Reset", action=action, timeout=0.5,
                                expect=(("up", phases._ZEN + "foreground clock launched"),)))
        self.assertEqual(_quiet(["run", "T9"])[0], hwbench.EXIT_FAIL)

    def test_a_reported_failure_does_not_wait_and_keeps_the_capture(self):
        self._phase(phases.Step("T9.01", "P08", "manual", instruction="x", timeout=60.0,
                                expect=(("end", r"P08 .* END run="),),
                                after=lambda ctx: phases._p08_export(ctx, "p08-run9")))
        _quiet(["run", "T9"])
        self.fake.emit("P08 0 ms BEGIN run=p8aa power_on_run=1 version=x\r\n")
        time.sleep(0.3)
        t0 = time.monotonic()
        rc, out = _quiet(["done", "T9.01", "--fail", "--note", "hung"])
        self.assertEqual(rc, hwbench.EXIT_FAIL, out)
        self.assertLess(time.monotonic() - t0, 5.0)
        self.assertIn("BEGIN run=p8aa", (self.session / "p08-run9.log").read_text())

    def test_a_script_runs_on_a_fresh_interpreter(self):
        ctx = hwbench.Ctx(hwbench.open_session(recording=True), hwbench.repo_root())
        off = phases.script_start(ctx, "print()\nfor i in range(3):\n    print('TAG i=%d' % i)\nprint('TAG done')\n")
        lines = phases.script_wait(ctx, off, "^TAG done", 5)
        self.assertEqual([x for x in lines if x.startswith("TAG i")], ["TAG i=0", "TAG i=1", "TAG i=2"])
        off = phases.script_start(ctx, "print()\nraise ValueError('no')\n")
        with self.assertRaises(phases.StepError) as e:
            phases.script_wait(ctx, off, "^TAG done", 5)
        self.assertIn("ValueError", str(e.exception))
        self.assertTrue(ctx.badge().interrupt())

    def test_a_blank_value_is_no_value(self):
        self._phase(phases.Step("T9.01", "Measure", "measure", instruction="x", asks=("ma",)))
        _quiet(["run", "T9"])
        with self.assertRaises(SystemExit):
            _quiet(["done", "T9.01", "--pass", "--value", "ma= "])

    def test_done_refuses_a_step_that_is_not_pending(self):
        with self.assertRaises(SystemExit):
            _quiet(["done", "T9.02", "--pass"])


class OnlySerialPortTest(unittest.TestCase):
    PIMORONI = "/dev/serial/by-id/usb-Pimoroni_Pimoroni_Tufty_2350_MicroPython_49a88fae7ca2f00b-if00"
    OTHER = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A50285BI-if00"

    def _with(self, *ports):
        import devices

        return mock.patch.object(devices, "find_serial_ports", return_value=list(ports))

    def test_one_badge(self):
        with self._with(self.OTHER, self.PIMORONI):
            self.assertIn("49[aA]88", phases.only_serial_port())

    def test_none_or_two_is_refused(self):
        for ports in ((), (self.OTHER,), (self.PIMORONI, self.PIMORONI.replace("49a8", "59a8"))):
            with self._with(*ports), self.assertRaises(SystemExit):
                phases.only_serial_port()


class PhaseTableTest(unittest.TestCase):
    def test_every_measurement_without_an_action_waits_for_values(self):
        for steps in phases.PHASES.values():
            for s in steps:
                if s.kind == "measure" and s.action is None:
                    self.assertTrue(s.needs_operator and s.asks, s.id)

    def test_the_broken_clock_check_does_not_match_a_launch(self):
        import re

        _, pattern = phases.find_step("H5.09").expect[0]
        self.assertFalse(re.search(pattern, "ZenibaOS: foreground clock launched as instance 1"))
        self.assertTrue(re.search(pattern, "ZenibaOS: foreground clock failed to start: AttributeError"))
        self.assertIn(phases._FG_FAILED, phases.find_step("H5.12").fail_on)

    def test_home_fails_on_a_slow_procman_hook(self):
        # HF13: session 3 logged this line in H5.05 and the step passed.
        import re

        step = phases.find_step("H5.05")
        self.assertIn(phases._PROCMAN_SLOW, step.fail_on)
        self.assertGreater(step.settle, 0)
        self.assertTrue(re.search(phases._PROCMAN_SLOW, "ZenibaOS: home hook of zeniba_procman took 136 ms"))
        _, pattern = step.expect[0]
        line = "ZenibaOS: procman: Home gen=2 queued=0 free=7000000 alloc=1000000"
        self.assertTrue(re.search(pattern, line))
        self.assertFalse(re.search(phases._PROCMAN_SLOW, line))

    def test_step_ids_are_unique_and_in_their_phase(self):
        seen = set()
        for name, steps in phases.PHASES.items():
            for s in steps:
                self.assertEqual(s.phase, name, s.id)
                self.assertNotIn(s.id, seen)
                seen.add(s.id)
                self.assertIn(s.kind, ("auto", "manual", "measure"), s.id)
                if s.kind == "auto":
                    self.assertIsNotNone(s.action, s.id)
                if s.kind == "manual":
                    self.assertTrue(s.instruction, s.id)

    def test_no_top_level_name_is_defined_twice(self):
        import ast

        for mod in ("phases.py", "hwbench.py"):
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), mod), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            names = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))]
            self.assertEqual(sorted(n for n in set(names) if names.count(n) > 1), [], mod)

    def test_expectations_compile(self):
        import re

        for steps in phases.PHASES.values():
            for s in steps:
                for _, pattern in s.expect:
                    re.compile(pattern)


class StepActionTest(unittest.TestCase):
    """Step actions whose badge and drive are stand-ins."""

    def test_a_growing_heap_fails_the_held_step(self):
        good = {"resumed": True, "bounded": True, "alloc_growth": 40, "alloc_first_median": 1010,
                "alloc_last_median": 1050, "alloc_first": 1000, "alloc_last": 1060}
        for got, fails in ((good, False), (dict(good, bounded=False), True), (dict(good, resumed=False), True)):
            with mock.patch.object(phases, "script_start", return_value=0), \
                    mock.patch.object(phases, "script_wait", return_value=[]), \
                    mock.patch.object(phases, "keep_lines", return_value="held.txt"), \
                    mock.patch.object(phases, "parsed", return_value=got), \
                    mock.patch.object(phases, "reset_via_repl"):
                if fails:
                    with self.assertRaises(phases.StepError) as e:
                        phases.h7_held(None)
                    # The figures stay in the record of the failure.
                    self.assertEqual(e.exception.data["alloc_last_median"], 1050)
                else:
                    self.assertEqual(phases.h7_held(None)["log"], "held.txt")

    def _rejoin(self, verdicts=None, wait=None, sleep=None, mark=None, switch=None):
        """Runs H7.06 with a stand-in badge. Returns the step's result or
        the exception it raised, and the host's switches, sleeps and
        attached logs. `wait` gets each awaited pattern and the number of
        scripts started; `sleep`, `mark` and `switch` may raise."""
        events = []
        verdicts = dict(verdicts or {})
        badge = mock.Mock()
        badge.lines_since.return_value = [phases.logparse.Line("REJOIN done", 5.0, 5.0)]
        if mark:
            badge.mark.side_effect = mark
        ctx = mock.Mock()
        ctx.badge.return_value = badge
        names = iter("abc")

        def judge(lines, off_t, on_t):
            name = next(names)
            events.append(("judge", name, off_t <= on_t))
            ok = verdicts.get(name, True)
            return {"ok": ok, "failed": [] if ok else ["link up within 100 s"]}

        def script_wait(ctx, off, done, timeout):
            events.append(("wait", done))
            if wait:
                wait(done, events.count("start"))
            return []

        def do_switch(on):
            events.append(("hotspot", on))
            if switch:
                switch(on)

        def do_sleep(s):
            events.append(("sleep", s))
            if sleep:
                sleep(s)

        with mock.patch.object(phases, "script_start", side_effect=lambda ctx, code: events.append("start") or 7), \
                mock.patch.object(phases, "script_wait", side_effect=script_wait), \
                mock.patch.object(phases, "keep_lines", side_effect=lambda ctx, name, lines: name), \
                mock.patch.object(phases.badgecode, "judge_rejoin", side_effect=judge), \
                mock.patch.object(phases, "reset_via_repl"):
            try:
                got = phases.h7_rejoin(ctx, switch=do_switch, sleep=do_sleep)
            except BaseException as e:
                got = e
        return got, events

    @staticmethod
    def _switches(events):
        return [e[1] for e in events if e[0] == "hotspot"]

    def test_rejoin_runs_three_outages(self):
        got, events = self._rejoin()
        switches = [e for e in events if e == "start" or e[0] in ("hotspot", "sleep")]
        self.assertEqual(switches, [
            "start", ("hotspot", False), ("sleep", 60), ("hotspot", True),
            "start", ("hotspot", False), ("sleep", 180), ("hotspot", True),
            # The boot with the hotspot off: it goes off before the reset.
            ("hotspot", False), "start", ("sleep", 80), ("hotspot", True)])
        self.assertEqual(sorted(got), ["a", "b", "c"])
        self.assertEqual([got[k]["log"] for k in "abc"], ["h7-rejoin-a.txt", "h7-rejoin-b.txt", "h7-rejoin-c.txt"])
        self.assertTrue(all(e[2] for e in events if e[0] == "judge"))

    def test_the_ready_pattern_matches_the_snippets_row(self):
        row = "REJOIN ms=4100 wlan=3 starts=1 seq=1 status=0 joins=1 retries=None note='up'"
        self.assertRegex(row, phases.REJOIN_READY_RE)
        self.assertNotRegex(row.replace("status=0", "status=5"), phases.REJOIN_READY_RE)
        self.assertNotRegex(row.replace("'up'", "'joining'"), phases.REJOIN_READY_RE)

    def test_rejoin_fails_when_one_run_fails(self):
        got, _ = self._rejoin(verdicts={"b": False})
        self.assertIsInstance(got, phases.StepError)
        self.assertIn("b: link up within 100 s", str(got))
        self.assertEqual(sorted(got.data), ["a", "b", "c"])

    def test_an_error_after_the_hotspot_is_back_does_not_switch_again(self):
        def wait(done, started):
            if "done" in done:
                raise phases.StepError("the script raised")

        got, events = self._rejoin(wait=wait)
        self.assertIsInstance(got, phases.StepError)
        self.assertIn("run a:", str(got))
        self.assertEqual(self._switches(events), [False, True])

    def test_an_interrupt_during_the_outage_turns_the_hotspot_back_on(self):
        def sleep(s):
            raise KeyboardInterrupt

        got, events = self._rejoin(sleep=sleep)
        self.assertIsInstance(got, KeyboardInterrupt)
        self.assertEqual(self._switches(events), [False, True])

    def test_an_error_before_the_shell_started_turns_the_hotspot_back_on(self):
        # Sub-run c switches the hotspot off before the soft reset.
        def wait(done, started):
            if started == 3 and "start" in done:
                raise phases.StepError("no start line")

        got, events = self._rejoin(wait=wait)
        self.assertIsInstance(got, phases.StepError)
        self.assertIn("run c:", str(got))
        self.assertEqual(self._switches(events), [False, True, False, True, False, True])

    def test_a_failed_mark_turns_the_hotspot_back_on(self):
        def mark(text):
            if text == "hotspot down":
                raise OSError("the mux went away")

        got, events = self._rejoin(mark=mark)
        self.assertIsInstance(got, OSError)
        self.assertEqual(str(got), "the mux went away")
        self.assertEqual(self._switches(events), [False, True])

    def test_a_failed_restore_does_not_hide_the_error(self):
        def mark(text):
            raise OSError("the mux went away")

        def switch(on):
            if on:
                raise RuntimeError("nmcli timed out")

        got, events = self._rejoin(mark=mark, switch=switch)
        self.assertIsInstance(got, OSError)
        self.assertEqual(self._switches(events), [False, True])

    def _scan(self, root, **patches):
        (root / "apps" / "mine").mkdir(parents=True)
        (root / "apps" / "mine" / "main.py").write_text("x = 1\n")
        with mock.patch.object(phases, "enter_disk_mode", return_value=({"path": "/dev/sdz"}, str(root))), \
                mock.patch.object(phases, "devices", return_value=mock.Mock()), \
                mock.patch.object(phases, "eject") as eject:
            with contextlib.ExitStack() as stack:
                for target, name, value in patches.get("broken", ()):
                    stack.enter_context(mock.patch.object(target, name, value))
                with self.assertRaises(OSError):
                    phases.h6_scan(None)
        eject.assert_called_once()
        self.assertEqual((root / "apps" / "mine" / "main.py").read_text(), "x = 1\n")
        self.assertEqual(sorted(p.name for p in (root / "apps").iterdir()), ["mine"])
        self.assertFalse((root / "apps-aside").exists())

    def test_the_scan_step_puts_the_apps_back_when_it_cannot_start(self):
        def half_copy(_ctx, mnt, _src, dst):
            (Path(mnt) / dst).mkdir(parents=True)
            raise OSError("drive full")

        def no_rename(_self, _target):
            raise OSError("read-only")

        for broken in ((phases, "copy_into", half_copy), (Path, "rename", no_rename)):
            with tempfile.TemporaryDirectory() as tmp:
                self._scan(Path(tmp), broken=(broken,))


class SnapshotTests(unittest.TestCase):
    def test_camera_controls(self):
        for model, enabled, tuned in (("HD Pro Webcam C920", "1", True),
                                      ("HD Pro Webcam C920", "0", False),
                                      ("Other", "1", False)):
            with self.subTest(model=model, enabled=enabled), tempfile.TemporaryDirectory() as tmp:
                ctx = mock.Mock(path=Path(tmp))
                with (mock.patch.dict(os.environ, HWBENCH_TUNE=enabled),
                      mock.patch.object(phases, "CAMERA", tmp),
                      mock.patch.object(phases.shutil, "which", return_value="available"),
                      mock.patch.object(Path, "is_file", return_value=True),
                      mock.patch.object(Path, "read_text", return_value=model),
                      mock.patch.object(phases.time, "sleep"),
                      mock.patch.object(phases.subprocess, "Popen") as start,
                      mock.patch.object(phases.subprocess, "run") as controls):
                    proc = start.return_value.__enter__.return_value
                    proc.poll.side_effect = [None, 0] if tuned else [0]
                    proc.returncode = 0
                    (ctx.path / "frame.jpg").touch()
                    phases.snapshot(ctx, "frame")
                    ctx.session.attach.assert_called_once()
                    self.assertEqual(controls.call_count, 2 if tuned else 0)
                    if tuned:
                        self.assertIn("focus_absolute=100", controls.call_args.args[0][-1])
                        self.assertIn("exposure_time_absolute=156", controls.call_args.args[0][-1])


if __name__ == "__main__":
    unittest.main()

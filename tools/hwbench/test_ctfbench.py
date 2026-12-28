# SPDX-License-Identifier: Apache-2.0
"""ctfbench's sequence and judgement with a fake badge, a fake laptop and the
loopback server of test_ctfplay."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "apps" / "ctf"))

import ctfbadge  # noqa: E402
import ctfbench  # noqa: E402
import ctfplay  # noqa: E402
import evidence  # noqa: E402
import repl  # noqa: E402
import rounds  # noqa: E402
import test_ctfplay  # noqa: E402

KEY = "keykeykey234"


class Settings:
    ssid, channel, season = "ParcelDesk-7", 9, "hamburg-1"

    def points(self, id):
        return test_ctfplay.POINTS[id]


class World:
    """One clock, one access point. Faults are names in `broken`."""

    def __init__(self, *broken):
        self.now, self.up, self.broken = 0.0, False, set(broken)
        self.up_until = None
        self.scores = {}

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Link:
    def __init__(self, world):
        self.world = world

    def mark(self, label):
        return 0

    def wait_connected(self, timeout):
        return "no-serial" not in self.world.broken

    def expect(self, pattern, timeout, since):
        if "no-line" in self.world.broken:
            raise repl.ReplTimeout("nothing")
        return pattern

    def run(self, code):
        return "SCORES %s\n" % json.dumps({} if "lost" in self.world.broken else self.world.scores)


class Driver:
    way = "fake"

    def __init__(self, world):
        self.world, self.link = world, Link(world)
        self.log = []

    def act(self, name, up):
        self.log.append(name)
        if name not in self.world.broken:
            self.world.up = up
        self.world.now += 1
        return self.world.now - 1

    def boot(self):
        pass

    def fresh(self):
        pass

    def restart(self):
        self.log.append("restart")
        self.world.up = "autostart" in self.world.broken

    def start(self):
        self.world.up = True

    def key(self):
        return KEY

    def ended(self):
        return {"sessions": True, "listeners": True, "radio": "radio-unsure" not in self.world.broken}

    def home(self):
        if "home" in self.world.broken:
            self.world.up = False

    def other_app(self):
        return "Clock"

    def wake(self):
        pass

    def wait_boot(self, since):
        pass

    def booted(self, since):
        pass

    def stop(self):
        return self.act("stop", False)

    def processes_stop(self):
        return self.act("processes", False)

    def sleep(self):
        return self.act("sleep", False)

    def soft_reset(self):
        return self.act("soft-reset", False)

    def reset(self):
        return self.act("reset", False)

    def stall(self):
        """The timer cuts the power 20 s after the Ctrl-C."""
        at = self.world.now
        if "stall-early" in self.world.broken:
            self.world.up = False
        elif "stall" not in self.world.broken:
            self.world.up_until = at + 20
        return at

    def restarted(self, since):
        return "no-restart" not in self.world.broken

    def interrupt(self):
        self.world.now += 1

    def fault(self):
        self.log.append("fault")
        if "fault" not in self.world.broken and "no-fault" not in self.world.broken:
            self.world.up = False

    def prompt_back(self, since):
        return "OSError" if "no-fault" in self.world.broken else None

    def disk(self):
        if "disk-row" in self.world.broken:
            raise ctfbadge.BadgeError("no such row")
        return self.act("disk", False)


class Laptop:
    def __init__(self, world):
        self.world, self.left, self.joins = world, 0, []

    def seen(self, ssid, channel):
        self.world.now += 0.3
        if self.world.up_until is not None and self.world.now >= self.world.up_until:
            self.world.up, self.world.up_until = False, None
        return None if "scan" in self.world.broken else self.world.up

    def scan(self, ssid, channel):
        return []

    def join(self, ssid, key):
        self.joins.append(key == KEY)
        if key == KEY:
            return "no address" if "rejoin" in self.world.broken and len(self.joins) > 2 else "ok"
        return "ok" if "open-key" in self.world.broken else "timeout" if "slow-key" in self.world.broken else "auth"

    def badge_route_problem(self, address):
        return "a tunnel" if "route" in self.world.broken else None

    def connection(self):
        return {"address": "192.168.4.16", "prefix": 24, "gateway": "", "dns": [],
                "options": {"dhcp_lease_time": "86400"}}

    def route(self, add, check=True):
        pass

    def route_goes_to_badge(self):
        return True

    def leave(self):
        self.left += 1

    def stop_capture(self):
        pass


def bench(world, badge=None):
    def dial(address, iface, source=None, timeout=10.0):
        assert iface == "wlan9"
        if address[0] == ctfplay.HOST and badge:
            return badge.connect()
        raise TimeoutError

    results = ctfbench.Results(out=lambda line: None)
    b = ctfbench.Bench(Driver(world), Laptop(world), results, Settings(), test_ctfplay.PAGES, rounds, dial=dial,
                       iface="wlan9", eject=lambda: None, clock=world.clock, sleep=world.sleep)
    return b, results


def verdicts(results):
    return {k: v["verdict"] for k, v in results.cases.items()}


class SessionTest(unittest.TestCase):
    def test_start_join_play_and_refusals(self):
        badge = test_ctfplay.FakeBadge()
        self.addCleanup(badge.close)
        b, results = bench(World(), badge)
        with mock.patch.object(ctfbench.Bench, "dns_answers", lambda self, address: False):
            b.session()
        got = verdicts(results)
        # The fake scan has no entry to judge the air by.
        self.assertEqual(got.pop("air.scan"), "fail")
        self.assertEqual({k: v for k, v in got.items() if v != "pass"},
                         {"air.beacon-rate": "skip", "air.capture": "skip"})
        self.assertIn("join.no-internet", got)
        self.assertIn("refuse.host-origin", got)
        self.assertEqual(sorted(b.awards.values()), [7, 7])
        self.assertEqual(b.laptop.left, 1)

        with tempfile.TemporaryDirectory() as tmp:
            session = evidence.Session.create(os.path.join(tmp, "s"), info={"board": {"usb_serial": "ABC"}})
            results.write(session)
            text = "".join(p.read_text() for p in session.path.rglob("*") if p.is_file())
            self.assertNotIn(KEY, text)
            for token in results.secrets:
                self.assertNotIn(token, text)
            rows = json.loads((session.path / "results.json").read_text())["cases"]
            self.assertEqual([r["id"] for r in rows], [c for c, _ in ctfbench.CASES])
            self.assertEqual(next(r for r in rows if r["id"] == "end.stop")["verdict"], "skip")


class JoinTest(unittest.TestCase):
    def join(self, *broken):
        b, results = bench(World(*broken))
        with mock.patch.object(ctfbench.Bench, "dns_answers", lambda self, address: False):
            address = b.join(KEY)
        return address, verdicts(results), b.laptop.joins

    def test_right_wrong_right(self):
        address, got, joins = self.join()
        self.assertEqual((address, got["join.wrong-key"], joins), ("192.168.4.16", "pass", [True, False, True]))

    def test_only_a_failed_authentication_counts(self):
        self.assertEqual(self.join("open-key")[1]["join.wrong-key"], "fail")
        self.assertEqual(self.join("slow-key")[1]["join.wrong-key"], "skip")
        address, got, _ = self.join("rejoin")
        self.assertEqual((address, got["join.wrong-key"]), (None, "skip"))

    def test_nothing_is_sent_past_another_route(self):
        address, got, _ = self.join("route")
        self.assertEqual((address, got["join.route"]), (None, "fail"))
        self.assertNotIn("join.no-internet", got)


class Socket:
    def __init__(self, log, refuse, fails=None):
        self.log, self.refuse, self.fails = log, refuse, fails or {}

    def setsockopt(self, *args):
        if self.refuse:
            raise PermissionError("no")
        self.log.append(args)

    def recvfrom(self, size):
        raise self.fails.get("recvfrom", TimeoutError())

    def __getattr__(self, name):
        def call(*args):
            if name in self.fails:
                raise self.fails[name]
            self.log.append((name,))

        return call

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class OnlyTheBadgeTest(unittest.TestCase):
    def sockets(self, refuse=False):
        log = []
        return log, mock.patch.object(ctfbench.socket, "socket", lambda *a: Socket(log, refuse))

    def test_every_socket_is_tied_to_the_adapter_first(self):
        tie = (ctfbench.socket.SOL_SOCKET, ctfbench.socket.SO_BINDTODEVICE, b"wlan9\0")
        log, patch = self.sockets()
        with patch:
            ctfbench.dial(("192.168.4.1", 80), "wlan9", "192.168.4.16")
        self.assertEqual(log[0], tie)
        self.assertIn(("connect",), log)
        b, _ = bench(World())
        log, patch = self.sockets()
        with patch:
            self.assertFalse(b.dns_answers("192.168.4.16"))
        self.assertEqual(log[0], tie)
        self.assertIn(("sendto",), log)

    def test_without_the_tie_nothing_is_sent(self):
        b, _ = bench(World())
        log, patch = self.sockets(refuse=True)
        with patch:
            with self.assertRaises(ctfbench.NotBound):
                ctfbench.dial(("192.168.4.1", 80), "wlan9")
            with self.assertRaises(ctfbench.NotBound):
                b.dns_answers("192.168.4.16")
        self.assertNotIn(("connect",), log)
        self.assertNotIn(("sendto",), log)
        self.assertFalse(issubclass(ctfbench.NotBound, OSError))  # or it would pass for a refusal


class DnsTest(unittest.TestCase):
    def test_only_a_receive_timeout_is_no_answer(self):
        for fails, want in (({}, False), ({"sendto": OSError("unreachable")}, None),
                            ({"bind": OSError("no address")}, None), ({"recvfrom": ConnectionRefusedError()}, None),
                            ({"sendto": TimeoutError()}, None)):
            b, results = bench(World())
            with mock.patch.object(ctfbench.socket, "socket", lambda *a: Socket([], False, fails)):
                self.assertIs(b.dns_answers("192.168.4.16"), want, fails)
                b.no_internet("192.168.4.16")
            self.assertEqual(verdicts(results)["join.no-internet"], "pass" if want is False else "skip", fails)


class EndTest(unittest.TestCase):
    def ends(self, *broken):
        world = World(*broken)
        world.scores = {"bench-a": 7, "bench-b": 7}
        b, results = bench(world)
        b.awards = dict(world.scores)
        b.ends()
        return verdicts(results), results

    def test_every_end_that_works(self):
        got, results = self.ends()
        self.assertEqual(set(got.values()), {"pass"}, results.cases)
        self.assertEqual(len(got), 9)
        self.assertTrue(18 <= results.cases["end.stall"]["data"]["gone_s"] <= 25)
        self.assertLessEqual(results.cases["end.fault"]["data"]["gone_s"], 5)

    def test_a_hotspot_that_stays_fails(self):
        for fault, case in (("stop", "end.stop"), ("processes", "end.processes"), ("sleep", "end.sleep"),
                            ("soft-reset", "end.soft-reset"), ("reset", "end.reset"), ("stall", "end.stall"),
                            ("fault", "end.fault"), ("disk", "end.disk"), ("home", "end.home"),
                            ("radio-unsure", "end.stop")):
            self.assertEqual(self.ends(fault)[0][case], "fail", fault)

    def test_the_guard_needs_its_time_and_a_restart(self):
        self.assertEqual(self.ends("stall-early")[0]["end.stall"], "fail")
        got = self.ends("no-restart")[0]
        self.assertEqual((got["end.stall"], got["end.fault"]), ("fail", "fail"))
        got, results = self.ends("no-line")
        self.assertEqual(got["end.stall"], "pass")
        self.assertIn("was not seen", results.cases["end.stall"]["note"])

    def test_a_console_that_cannot_fault_is_not_checked(self):
        got, results = self.ends("no-fault")
        self.assertEqual(got["end.fault"], "skip")
        self.assertIn("did not fault: OSError", results.cases["end.fault"]["note"])

    def test_an_end_that_was_not_caused_leaves_no_hotspot_behind(self):
        world = World("no-fault")
        b, _ = bench(world)
        b.ends()
        log = b.driver.log
        self.assertEqual(log[log.index("fault") + 1], "restart")

    def test_coming_back_by_itself_or_losing_scores_fails(self):
        for fault in ("autostart", "lost"):
            self.assertEqual(self.ends(fault)[0]["end.sleep"], "fail", fault)

    def test_no_scan_is_never_a_pass(self):
        self.assertEqual(set(self.ends("scan")[0].values()), {"skip"})

    def test_a_hotspot_that_stops_starting_fails(self):
        world = World()
        b, results = bench(world)
        b.driver.start = lambda: None
        b.ends()
        self.assertEqual(verdicts(results)["end.sleep"], "skip")  # it never started
        b.started = True
        b.ends()
        self.assertEqual({verdicts(results)[c] for c in ("end.home", "end.sleep", "end.fault")}, {"fail"})

    def test_no_confirmed_scores_is_not_a_pass(self):
        b, results = bench(World())
        b.ends()
        self.assertEqual(verdicts(results)["end.stop"], "skip")

    def test_one_broken_end_does_not_hide_the_others(self):
        for broken in ("disk-row", "no-serial"):
            got, _ = self.ends(broken)
            self.assertEqual((got["end.disk"], got["end.stall"], got["end.fault"]), ("fail", "pass", "pass"), broken)


class ResultsTest(unittest.TestCase):
    def test_cases_that_never_ran_are_not_checked(self):
        lines = []
        results = ctfbench.Results(out=lines.append)
        results.secrets.append(KEY)
        results.add("join.key", "pass", "with " + KEY, {"key": KEY})
        self.assertNotIn(KEY, lines[0])
        rows = results.finish()
        self.assertFalse(results.failed())
        self.assertEqual([r["id"] for r in rows], [c for c, _ in ctfbench.CASES])
        self.assertEqual({r["verdict"] for r in rows if r["id"] != "join.key"}, {"skip"})

    def test_exit_codes(self):
        results = ctfbench.Results(out=lambda line: None)
        for case, _ in ctfbench.CASES:
            results.add(case, "skip" if case in ctfbench.CAPTURE_CASES else "pass")
        self.assertEqual((results.exit_code(None), results.exit_code("wlan8")), (0, 2))
        results.add("end.fault", "skip")
        self.assertEqual(results.exit_code(None), 2)
        results.add("restore.badge", "fail")
        self.assertEqual(results.exit_code(None), 1)


class WriteTest(unittest.TestCase):
    def written(self, results):
        with tempfile.TemporaryDirectory() as tmp:
            session = evidence.Session.create(os.path.join(tmp, "s"), info={})
            refused = results.write(session)
            rows = json.loads((session.path / "results.json").read_text())["cases"]
            report = (session.path / "report.md").read_text()
            return refused, rows, report, [s["step"] for s in session.steps()]

    def results(self, names=(), secrets=()):
        results = ctfbench.Results(out=lambda line: None)
        results.names += names
        results.secrets += secrets
        for case, _ in ctfbench.CASES:
            results.add(case, "pass", "Sleep on Hotspot", {"seen": True, "freq_mhz": 2452, "list": ["Sleep"]})
        return results

    def test_a_connection_named_like_a_case_loses_nothing(self):
        names = ["Sleep", "Hotspot", "true", "2452", "pass", "auto", "CTF22"]
        refused, rows, report, steps = self.written(self.results(names))
        self.assertEqual((refused, len(rows), steps), ([], len(ctfbench.CASES), [c for c, _ in ctfbench.CASES]))
        for row in rows:
            for name in ("Sleep", "Hotspot"):
                self.assertNotIn(name, row["title"] + row["note"] + json.dumps(row["data"]))
        self.assertEqual(rows[0]["data"]["freq_mhz"], 2452)
        self.assertIn("end.sleep", report)

    def test_a_record_that_the_session_refuses_is_still_in_the_results(self):
        refused, rows, report, steps = self.written(self.results(secrets=["end.sleep"]))
        self.assertEqual(refused, ["end.sleep"])
        self.assertEqual(len(rows), len(ctfbench.CASES))
        self.assertEqual(len(steps), len(ctfbench.CASES) - 1)
        self.assertIn("end.reset", report)


class CommandTest(unittest.TestCase):
    def main(self, *argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = ctfbench.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def test_dry_run_is_the_default(self):
        info = {"main": True, "connected": True, "connection": "Home", "other_default": []}
        with mock.patch("ctflaptop.Laptop.inspect", return_value=info), \
                mock.patch("ctfbadge.Link", side_effect=AssertionError("no port in a dry run")):
            out = []
            args = mock.Mock(go=False, iface="wlan9", monitor=None, hands=False)
            self.assertEqual(ctfbench.cmd_run(args, out.append), 0)
        text = "\n".join(out)
        self.assertIn("offline until the run ends", text)
        self.assertIn("end.stall", text)

    def test_refusals_exit_2(self):
        run = ("run", "--serial", "ABC", "--iface", "wlan9", "--go")
        code, text = self.main(*run)
        self.assertEqual(code, 2, text)
        with tempfile.TemporaryDirectory() as bench_dir:
            os.chmod(bench_dir, 0o700)
            env = {"BENCH": bench_dir, "HWBENCH_SESSION": os.path.join(bench_dir, "s")}
            Path(bench_dir, "ctf-network.json").write_text("{}")
            code, text = self.main(*run, env=env)
            self.assertIn("restore", text)
            self.assertEqual(code, 2)

    def test_no_backup_no_run(self):
        driver = mock.Mock()
        driver.link.run.return_value = 'BKF ["/a", "0"]\nBKF-END\n'
        with tempfile.TemporaryDirectory() as bench_dir:
            with self.assertRaises(ctfbench.Refused):
                ctfbench.check_badge(driver, bench_dir, "ABC")

    def test_wrong_image(self):
        driver = mock.Mock()
        for name in ("zenibaos-v1", "zenibaos-ctf-badge", "zenibaos-ctf-badge on 2026-12-23",
                     "zenibaos-ctf-2026", "zenibaos-ctf-20261223.1-badge"):
            driver.link.run.return_value = 'ID ["bw-1.29.0-gc-%s", "Tufty"]\n' % name
            with self.assertRaises(ctfbench.Refused, msg=name):
                ctfbench.identity(driver, ctfbench.VERSION_TAG)
        for name in ("zenibaos-ctf", "zenibaos-ctf on 2026-12-23",
                     "bw-1.29.0-gc-zenibaos-ctf-20261223.1 on 2026-12-23"):
            driver.link.run.return_value = 'ID ["bw-1.29.0-gc-%s", "Tufty"]\n' % name
            ctfbench.identity(driver, ctfbench.VERSION_TAG)

    def test_only_a_bench_season_without_scores(self):
        with tempfile.TemporaryDirectory() as folder:
            ctfbench.check_season(folder, "bench-1")
            record = Path(folder, "private", "zeniba", "ctf", "s-bench-1.json")
            record.parent.mkdir(parents=True)
            record.write_bytes(b"x")
            for season in ("bench-1", "hamburg-1", "workbench-1"):
                with self.assertRaises(ctfbench.Refused, msg=season):
                    ctfbench.check_season(folder, season)
            ctfbench.check_season(folder, "bench-2")

    def test_no_backup_or_results_inside_a_repository(self):
        with tempfile.TemporaryDirectory() as repo:
            os.mkdir(os.path.join(repo, ".git"))
            inside = os.path.join(repo, "bench")
            os.mkdir(inside, 0o700)
            code, text = self.main("restore", env={"BENCH": inside})
            self.assertEqual(code, 2, text)
            self.assertIn("Git repository", text)
            with tempfile.TemporaryDirectory() as bench_dir:
                os.chmod(bench_dir, 0o700)
                code, text = self.main("run", "--serial", "ABC", "--iface", "wlan9", "--go",
                                       env={"BENCH": bench_dir, "HWBENCH_SESSION": os.path.join(repo, "s")})
                self.assertIn("Git repository", text)

    def test_restore_deletes_a_capture_left_behind(self):
        with tempfile.TemporaryDirectory() as bench_dir:
            os.chmod(bench_dir, 0o700)
            capture = Path(bench_dir, "ctf-air.pcap")
            capture.write_bytes(b"x")
            self.assertEqual(self.main("restore", env={"BENCH": bench_dir})[0], 0)
            self.assertFalse(capture.exists())

    def whole_run(self, restart_fails=False):
        """cmd_run with everything around the sequence faked."""
        serial = "0123456789ABCDEF"
        driver = mock.Mock(way="fake")
        if restart_fails:
            driver.restart.side_effect = OSError("port /dev/x-%s-if00 is gone" % serial)
        laptop = mock.Mock()
        laptop.inspect.return_value = {"main": False, "connected": False, "connection": "", "other_default": []}
        laptop.restore.return_value = []

        def session(run):
            for case, _ in ctfbench.CASES:
                if not case.startswith("restore."):
                    run.results.add(case, "pass")
            run.results.add("run", "pass", "read %s" % serial.lower())

        with tempfile.TemporaryDirectory() as bench_dir:
            os.chmod(bench_dir, 0o700)
            out = os.path.join(bench_dir, "s")
            with mock.patch.dict(os.environ, {"BENCH": bench_dir, "HWBENCH_SESSION": out}), \
                    mock.patch.multiple(ctfbench, port_of=mock.Mock(), bound=mock.Mock(),
                                        identity=mock.Mock(return_value=("v", "m")),
                                        check_badge=mock.Mock(return_value=(bench_dir, 3)),
                                        read_package=mock.Mock(return_value=(Settings(), {}, rounds))), \
                    mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="abc")), \
                    mock.patch("ctflaptop.Laptop", return_value=laptop), mock.patch("ctfbadge.Link"), \
                    mock.patch("ctfbadge.Pad", return_value=driver), mock.patch("signal.signal"), \
                    mock.patch.object(ctfbench.Bench, "session", session), \
                    mock.patch.object(ctfbench.Bench, "ends", lambda run: None):
                args = mock.Mock(go=True, iface="wlan9", monitor=None, hands=False, image=None, serial=serial)
                code = ctfbench.cmd_run(args, lambda line: None)
            files = {p.name: p.read_text() for p in Path(out).rglob("*") if p.is_file()}
        return code, files, serial

    def test_the_serial_number_stays_out_of_the_results(self):
        code, files, serial = self.whole_run()
        self.assertEqual(code, 0, files.get("results.json"))
        self.assertTrue({"session.json", "results.json", "report.md"} <= set(files))
        for name, text in files.items():
            self.assertNotIn(serial.lower(), text.lower(), name)

    def test_a_badge_that_does_not_restart_fails_the_run(self):
        code, files, serial = self.whole_run(restart_fails=True)
        self.assertEqual(code, 1)
        self.assertNotIn(serial, files["results.json"])

    def test_the_lost_connection_is_named(self):
        info = {"main": True, "connected": True, "connection": "Home", "other_default": ["eth0"]}
        self.assertIn("eth0 stays", ctfbench.lost_text(info, "wlan9"))
        info["connected"] = False
        self.assertIn("carries no connection", ctfbench.lost_text(info, "wlan9"))


if __name__ == "__main__":
    unittest.main()

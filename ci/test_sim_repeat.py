#!/usr/bin/env python3
"""Tests of ci/sim-repeat.py with made-up results. They build nothing."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("sim_repeat", os.path.join(HERE, "sim-repeat.py"))
sr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sr)

USB, USBIP = "tufty2350-sim-usb-x", "tufty2350-sim-usbip-x"


def result(job, sets=2, **more):
    return dict({
        "job": job, "run": "7", "commit": "c0ffee", "changed_files": False, "asked": 2, "status": "complete",
        "checks": {USB: {"limit": None}, USBIP: {"limit": 1200}}, "images_seconds": 900.0,
        "cpus": 4, "max_jobs": "4", "cores": "0",
        "sets": [{"set": n, "seconds": 600.0, "checks": {
            USB: {"outcome": "pass", "start": 0.0, "seconds": 100.0 * job + n},
            USBIP: {"outcome": "pass", "start": 1.0, "seconds": 500.0}}} for n in range(1, sets + 1)],
    }, **more)


class Total(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = temporary.name

    def add(self, r, logs={}, name=None):
        sr.write_results(os.path.join(self.dir, name or "sim-repeat-%d" % r["job"]), r, logs)

    def total(self, jobs=2, sets=2):
        text, good = sr.add_up(self.dir, jobs, sets)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = sr.main(["total", "--jobs", str(jobs), "--sets", str(sets), self.dir])
        self.assertEqual(code, 0 if good else 1)
        self.assertEqual(out.getvalue(), text + "\n")
        return text, good

    def test_all_passed(self):
        self.add(result(1))
        self.add(result(2))
        text, good = self.total()
        self.assertTrue(good)
        self.assertIn("**Every repeat passed.**", text)
        self.assertIn("Commit: `c0ffee`", text)
        self.assertIn("Sets: 4 of 4", text)
        # 101, 102, 201 and 202 s.
        self.assertIn("| `%s` | 4 | 0 | 0 | 0 | 152 s | 202 s | none |" % USB, text)
        self.assertIn("| `%s` | 4 | 0 | 0 | 0 | 500 s | 500 s | 1200 s |" % USBIP, text)

    def test_a_single_artifact_has_no_directory(self):
        self.add(result(1), name=".")
        self.assertTrue(self.total(jobs=1)[1])
        text, good = self.total(jobs=2)
        self.assertFalse(good)
        self.assertIn("Job 2 is missing", text)

    def test_missing_job(self):
        self.add(result(1))
        self.add(result(3))
        text, good = self.total(jobs=3)
        self.assertFalse(good)
        self.assertIn("Job 2 is missing", text)
        self.assertIn("Sets: 4 of 6", text)
        self.assertIn("No check failed. The measurement is incomplete.", text)

    def test_no_job_at_all(self):
        for directory in (self.dir, os.path.join(self.dir, "none")):
            text, good = sr.add_up(directory, 1, 2)
            self.assertFalse(good)
            self.assertIn("No check ran", text)
            self.assertNotIn("No check failed", text)

    def test_stopped_early(self):
        self.add(result(1))
        self.add(result(2, sets=1, status="stopped early"))
        text, good = self.total()
        self.assertFalse(good)
        self.assertIn("Job 2 ran 1 of 2 sets", text)
        self.assertIn("Sets: 3 of 4", text)

    def test_ended_by_github(self):
        self.add(result(1))
        self.add(result(2, sets=1, status="running"))
        self.assertIn("ended during a set", self.total()[0])
        self.add(result(2, sets=2, status="running"))
        self.assertFalse(self.total()[1])

    def test_images_failed(self):
        self.add(result(1))
        self.add(result(2, sets=0, status="images failed"))
        text, good = self.total()
        self.assertFalse(good)
        self.assertIn("Job 2 ran no check: the images did not build", text)
        self.assertIn("| `%s` | 2 | 0 | 0 | 0 |" % USB, text)

    def test_failures_are_listed_with_their_log(self):
        self.add(result(1))
        r = result(2)
        r["sets"][1]["checks"][USB] = {"outcome": "fail", "seconds": 40.0, "log": "logs/set02-%s.log" % USB}
        r["sets"][0]["checks"][USBIP] = {"outcome": "unfinished", "seconds": 2700.0, "log": "logs/set01-%s.log" % USBIP}
        self.add(r, {"set02-%s.log" % USB: "first\nresult: FAIL\n" + "x\n" * 20 + "no <pixel>\n", "set01-%s.log" % USBIP: "stuck\n"})
        text, good = self.total()
        self.assertFalse(good)
        self.assertIn("Results that are not a pass: 2.", text)
        self.assertIn("`%s`, set 2, job 2: fail after 40 s" % USB, text)
        self.assertIn("no &lt;pixel&gt;</pre>", text)
        self.assertIn("<pre>result: FAIL\n[...]\nx\n", text)
        self.assertNotIn("first", text)
        self.assertIn("`%s`, set 1, job 2: unfinished after 2700 s" % USBIP, text)
        self.assertIn("| `%s` | 3 | 1 | 0 | 0 |" % USB, text)
        self.assertIn("| `%s` | 3 | 0 | 1 | 0 |" % USBIP, text)

    def test_a_check_without_a_result_is_not_a_pass(self):
        r = result(1)
        del r["sets"][0]["checks"][USB]
        self.add(r)
        text, good = self.total(jobs=1)
        self.assertFalse(good)
        self.assertIn("| `%s` | 1 | 0 | 0 | 1 |" % USB, text)

    def test_jobs_must_agree(self):
        self.add(result(1))
        self.add(result(2, commit="decade"))
        text, good = self.total()
        self.assertFalse(good)
        self.assertIn("different commits", text)
        self.add(result(2, checks={USB: {"limit": None}}))
        self.assertIn("different lists of checks", self.total()[0])

    def test_a_job_needs_its_list_of_checks(self):
        self.add(result(1))
        for r in (result(2, checks={}), result(2, checks={}, status="images")):
            self.add(r)
            text, good = self.total()
            self.assertFalse(good)
            self.assertIn("Job 2 has no list of checks", text)
            self.assertIn("different lists of checks", text)
            self.assertIn("`%s` has 2 of 4 results" % USB, text)
        self.add(result(1, checks={}))
        text, good = self.total()
        self.assertFalse(good)
        self.assertIn("No check ran", text)

    def test_every_check_needs_every_result(self):
        # Both jobs agree on a list that lacks a check they ran.
        for job in (1, 2):
            self.add(result(job, checks={USB: {"limit": None}}))
        text, good = self.total()
        self.assertFalse(good)
        self.assertIn("Job 1 has results of checks that it does not list", text)

    def test_each_set_counts_once(self):
        self.add(result(1))
        r = result(2)
        r["sets"][1]["set"] = 1
        self.add(r)
        text, good = self.total()
        self.assertFalse(good)
        self.assertIn("Job 2 does not have each set once", text)

    def test_every_failure_is_listed(self):
        names = ["tufty2350-sim-workflow-netnative-%d" % i for i in range(8)]
        log = "&" * 200 + "\n"
        for job in range(1, 21):
            sets = [{"set": n, "seconds": 2700.0, "checks": {
                name: {"outcome": "unfinished", "seconds": 2700.0, "log": "logs/set%02d-%s.log" % (n, name)}
                for name in names}} for n in range(1, 31)]
            self.add(result(job, checks={name: {"limit": None} for name in names}, sets=0) | {"sets": sets},
                     {"set%02d-%s.log" % (n, name): log * 20 for n in range(1, 31) for name in names})
        text, good = self.total(jobs=20, sets=30)
        self.assertFalse(good)
        self.assertLess(len(text.encode()), 1 << 20)
        self.assertNotIn("Cut here", text)
        lines = set(text.splitlines())
        for job in range(1, 21):
            for n in range(1, 31):
                for name in names:
                    self.assertIn("- `%s`, set %d, job %d: unfinished after 2700 s" % (name, n, job), lines)

    def test_excerpts_fit_after_escaping(self):
        for limit in (200, 1000, 3000):
            text = sr.escaped("FAIL: & < >\n" + "&\u00e9" * 5000 + "\n", limit)
            self.assertLessEqual(len(text.encode()), limit)
            self.assertIn("&amp;", text)

    def test_two_results_of_one_job(self):
        self.add(result(1))
        self.add(result(1), name="other")
        self.assertFalse(self.total(jobs=1)[1])

    def test_many_failures_stay_within_the_limits(self):
        logs, sets = {}, []
        for n in range(1, 31):
            checks = {}
            for i in range(8):
                name = "tufty2350-sim-c%d" % i
                file = "set%02d-%s.log" % (n, name)
                logs[file] = "&é\n" * 100000 + "end\n"
                checks[name] = {"outcome": "fail", "seconds": 1.0, "log": "logs/" + file}
            sets.append({"set": n, "seconds": 9.0, "checks": checks})
        names = {"tufty2350-sim-c%d" % i: {"limit": None} for i in range(8)}
        for job in (1, 2):
            self.add(result(job, checks=names, sets=0) | {"sets": sets}, logs)
        guard = subprocess.run([os.path.join(HERE, "results.sh"), "verify-text", os.path.join(self.dir, "sim-repeat-1")],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.assertEqual(guard.returncode, 0, guard.stdout)
        text, _ = self.total(sets=30)
        self.assertLess(len(text.encode()), 1 << 20)
        self.assertEqual(text.count("end</pre>"), 480)


class Run(unittest.TestCase):
    def test_watch(self):
        watch = sr.Watch()
        for now, event in enumerate([
                {"action": "start", "id": 1, "type": 105, "fields": ["/nix/store/a.drv", "", 1, 1]},
                {"action": "start", "id": 2, "type": 105, "fields": ["/nix/store/b.drv", "", 1, 1]},
                {"action": "result", "id": 1, "type": 101, "fields": ["one"]},
                {"action": "result", "id": 2, "type": 101, "fields": ["two"]},
                {"action": "stop", "id": 1},
                {"action": "msg", "level": 0, "msg": "\x1b[31merror:\x1b[0m b failed"}]):
            watch.feed("@nix " + json.dumps(event) + "\n", now)
        watch.feed("plain\n", 9)
        self.assertEqual(watch.builds["/nix/store/a.drv"], {"start": 0, "stop": 4, "lines": ["one"]})
        self.assertEqual(watch.builds["/nix/store/b.drv"], {"start": 1, "stop": None, "lines": ["two"]})
        self.assertEqual(watch.errors, ["error: b failed", "plain"])

    def test_judge(self):
        build = {"start": 0, "stop": 1, "lines": []}
        self.assertEqual(sr.judge(build, True, None)[0], "pass")
        self.assertEqual(sr.judge(build, False, None)[0], "fail")
        # It had failed before the set was stopped because of another check.
        self.assertEqual(sr.judge(build, False, 2)[0], "fail")
        self.assertEqual(sr.judge(build, True, 2)[0], "pass")
        # It still ran then. Nix ends it, or never says so.
        self.assertEqual(sr.judge(dict(build, stop=3), False, 2)[0], "unfinished")
        self.assertEqual(sr.judge(dict(build, stop=None), False, 2)[0], "unfinished")
        # An output that nobody built in this set is no pass.
        self.assertEqual(sr.judge(None, True, None)[0], "not run")
        self.assertEqual(sr.judge(None, False, None)[0], "not run")
        self.assertEqual(sr.judge(None, False, 2)[0], "not run")

    def test_clean(self):
        self.assertEqual(sr.clean("\x1b[1;31mred\x1b[0m\ta\r\nb\0c\x07\n"), "red\ta\nb?c?\n")

    def test_time_is_left_for_the_guard_and_the_upload(self):
        with open(os.path.join(HERE, "..", ".github", "workflows", "sim-repeat.yml")) as f:
            self.assertIn("    timeout-minutes: %d\n" % 360, f.read())
        last_start = sr.RUN_MINUTES - sr.SET_MINUTES
        self.assertLessEqual(last_start + sr.SET_MINUTES + 30, 360)

    def test_plan(self):
        def plan(jobs, sets):
            return subprocess.run([sys.executable, os.path.join(HERE, "sim-repeat.py"), "plan", "--jobs", jobs,
                                   "--sets", sets], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.assertEqual(json.loads(plan("3", "20").stdout), [1, 2, 3])
        for jobs, sets in (("0", "1"), ("21", "1"), ("1", "0"), ("1", "31"), ("1.5", "1"), ("", "1"), ("-1", "1")):
            self.assertNotEqual(plan(jobs, sets).returncode, 0, (jobs, sets))


if __name__ == "__main__":
    unittest.main()

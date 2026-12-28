#!/usr/bin/env python3
"""Tests of ci/nightly.py with a GitHub that is made up. They need no network."""

import contextlib
import io
import json
import os
import re
import unittest
from unittest import mock

import nightly

GROUPS = ["sim-usbip", "sim-ctf"]
WHERE = {"repository": "https://github.com/o/r", "run": "7", "attempt": "1", "sha": "ab" * 20}
BAD = "##[error]Process completed with exit code 1."


def log(*lines):
    return "﻿" + "".join("2026-12-28T01:23:45.1234567Z %s\n" % line for line in lines)


def job(number, name, conclusion, step="Build the checks"):
    return {"id": number, "name": name, "conclusion": conclusion,
            "steps": [{"name": "Set up job", "conclusion": "success"}, {"name": step, "conclusion": conclusion}]}


def passed():
    return [job(1, "plan", "success"), job(2, "sim-usbip", "success"), job(3, "sim-ctf", "success"),
            job(4, "sweep", "success")]


def needs(plan="success", check="success", sweep="success"):
    return {"plan": {"result": plan}, "check": {"result": check}, "sweep": {"result": sweep}}


class Fake:
    def __init__(self, jobs, logs=None):
        self.the_jobs, self.logs = jobs, logs or {}
        self.issues, self.the_comments = [], []
        self.broken = 0  # how many more calls fail
        self.lost = False  # GitHub writes, but its answer gets lost

    def jobs(self, run, attempt):
        if self.the_jobs is None:
            raise OSError("503")
        return self.the_jobs

    def log(self, number):
        if number not in self.logs:
            raise OSError("404")
        return self.logs[number]

    def comments(self, number):
        return [{"body": body, "user": {"login": nightly.BOT}} for n, body in self.the_comments if n == number]

    def fail(self):
        if self.broken:
            self.broken -= 1
            raise OSError("502")

    def open_issues(self):
        self.fail()
        return [issue for issue in self.issues if issue["state"] == "open"]

    def add(self, title, body, user=nightly.BOT):
        self.issues.append({"number": len(self.issues) + 1, "title": title, "body": body, "state": "open",
                            "user": {"login": user}})

    def create(self, title, body):
        self.add(title, body)
        return self.answer("new")

    def comment(self, number, body):
        self.the_comments.append((number, body))
        return self.answer("comment")

    def answer(self, url):
        if self.lost:
            self.lost = False
            raise OSError("timeout")
        return url


def report(github, results, run="7"):
    with contextlib.redirect_stdout(io.StringIO()):
        return nightly.report(github, results, GROUPS, dict(WHERE, run=run), wait=lambda seconds: None)


class Issues(unittest.TestCase):
    def failing(self):
        jobs = passed()
        jobs[1] = job(2, "sim-usbip", "failure")
        return Fake(jobs, {2: log("start", "FAIL: no drive", BAD, "Post job cleanup.")})

    def test_a_pass_writes_nothing(self):
        github = Fake(passed())
        self.assertTrue(report(github, needs()))
        self.assertEqual((github.issues, github.the_comments), ([], []))

    def test_first_second_and_after_closing(self):
        github = self.failing()
        self.assertTrue(report(github, needs(check="failure")))
        self.assertEqual([issue["title"] for issue in github.issues], ["Nightly failure: sim-usbip"])
        body = github.issues[0]["body"]
        for part in ("`sim-usbip`", WHERE["sha"], "/actions/runs/7", "/job/2", "`Build the checks`", "FAIL: no drive"):
            self.assertIn(part, body)
        self.assertNotIn("cleanup", body)
        # Somebody gives the issue a better title. It is still found.
        github.issues[0]["title"] = "sim-usbip hangs"
        report(github, needs(check="failure"), "8")
        self.assertEqual((len(github.issues), [number for number, _ in github.the_comments]), (1, [1]))
        self.assertIn("FAIL: no drive", github.the_comments[0][1])
        github.issues[0]["state"] = "closed"
        report(github, needs(check="failure"), "9")
        self.assertEqual((len(github.issues), len(github.the_comments)), (2, 1))

    def test_each_check_has_its_own_issue(self):
        github = self.failing()
        github.the_jobs[3] = job(4, "sweep", "failure")
        report(github, needs(check="failure", sweep="failure"))
        self.assertEqual(len(github.issues), 2)
        report(github, needs(check="failure", sweep="failure"), "8")
        self.assertEqual(sorted(number for number, _ in github.the_comments), [1, 2])

    def test_an_issue_of_somebody_else_does_not_count(self):
        github = self.failing()
        github.add("Nightly failure: sim-usbip", nightly.marker("sim-usbip"), user="somebody")
        report(github, needs(check="failure"))
        self.assertEqual((len(github.issues), github.the_comments), (2, []))

    def test_every_other_end_is_reported(self):
        for conclusion in ("cancelled", "timed_out", "skipped", "startup_failure", "neutral"):
            github = Fake(passed()[:3] + [job(4, "sweep", conclusion)])
            self.assertTrue(report(github, needs(sweep="cancelled")))
            self.assertEqual([issue["title"] for issue in github.issues], ["Nightly failure: sweep"], conclusion)
            self.assertIn("GitHub gave no log", github.issues[0]["body"])

    def test_a_failure_before_the_checks(self):
        github = Fake([job(1, "plan", "failure"), job(9, "${{ matrix.group }}", "skipped"), job(4, "sweep", "success")])
        report(github, needs(plan="failure", check="skipped"))
        self.assertEqual([issue["title"] for issue in github.issues], ["Nightly failure: plan"])
        self.assertIn("did not run: `sim-usbip`, `sim-ctf`", github.issues[0]["body"])

    def test_a_check_without_a_job(self):
        github = Fake([entry for entry in passed() if entry["name"] != "sim-ctf"])
        report(github, needs(check="skipped"))
        self.assertEqual([issue["title"] for issue in github.issues], ["Nightly failure: sim-ctf"])

    def test_a_job_that_github_does_not_list_is_no_pass(self):
        github = Fake([entry for entry in passed() if entry["name"] != "sweep"])
        report(github, needs())
        self.assertEqual([issue["title"] for issue in github.issues], ["Nightly failure: sweep"])
        self.assertIn("GitHub lists no job of it", github.issues[0]["body"])

    def test_an_unknown_result_is_no_pass(self):
        github = Fake(passed()[:3] + [job(4, "sweep", None)])
        report(github, {"plan": {"result": "success"}, "check": {"result": "success"}})
        self.assertEqual([issue["title"] for issue in github.issues], ["Nightly failure: sweep"])

    def test_without_the_list_of_jobs(self):
        # Nobody knows whether each check ran, so the job ends red.
        github = Fake(None)
        self.assertFalse(report(github, needs()))
        self.assertEqual(github.issues, [])
        self.assertFalse(report(github, needs(check="failure")))
        self.assertEqual(len(github.issues), 2)

    def test_a_late_result_is_not_a_failure(self):
        github = Fake(passed()[:3] + [job(4, "sweep", None)])
        self.assertTrue(report(github, needs()))
        self.assertEqual(github.issues, [])

    def test_a_failure_that_cannot_be_reported(self):
        github = self.failing()
        github.broken = 3
        self.assertFalse(report(github, needs(check="failure")))
        # A short trouble is none.
        github.broken = 2
        self.assertTrue(report(github, needs(check="failure")))
        self.assertEqual(len(github.issues), 1)

    def test_a_lost_answer_writes_nothing_twice(self):
        github = self.failing()
        for run in ("7", "8"):
            github.lost = True
            self.assertTrue(report(github, needs(check="failure"), run))
        self.assertEqual((len(github.issues), len(github.the_comments)), (1, 1))

    def test_the_job_ends_red_without_an_issue(self):
        env = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "7",
               "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "ab" * 20, "NEEDS": json.dumps(needs(check="failure"))}
        for broken, ends in ((99, True), (0, False)):
            github = self.failing()
            github.the_jobs = [entry for entry in github.the_jobs if entry["name"] != "sim-ctf"]
            github.broken = broken
            with (mock.patch.dict(os.environ, env), mock.patch.object(nightly, "GitHub", lambda _: github),
                  mock.patch.object(nightly.scope, "nightly", lambda: ["sim-usbip"]),
                  mock.patch.object(nightly.time, "sleep"), contextlib.redirect_stdout(io.StringIO())):
                if ends:
                    with self.assertRaises(SystemExit) as end:
                        nightly.main(["report"])
                    self.assertEqual(end.exception.code, 1)
                else:
                    nightly.main(["report"])


class Log(unittest.TestCase):
    def test_the_end_of_the_failed_step(self):
        self.assertEqual(nightly.useful_end(log("a", "##[error]a program's own", "b", BAD, "clean up", BAD)),
                         "a\n##[error]a program's own\nb\n" + BAD)
        limit = "##[error]The job has exceeded the maximum execution time of 3m0s"
        cancelled = "##[error]The operation was canceled."
        self.assertTrue(nightly.useful_end(log("a", cancelled, limit, "clean up")).endswith(limit))
        self.assertEqual(nightly.useful_end(log("a", "b")), "a\nb")
        self.assertEqual(nightly.useful_end(""), "")

    def test_the_size(self):
        long = nightly.useful_end(log(*["%d %s" % (n, "x" * 1000) for n in range(500)], BAD))
        self.assertLessEqual(len(long), nightly.LOG_CHARACTERS)
        self.assertTrue(long.endswith(BAD))
        self.assertEqual(len(nightly.useful_end(log(*"y" * 500)).split("\n")), nightly.LOG_LINES)
        # Fences and text included, far below GitHub's limit.
        ticks = nightly.useful_end(log(*["`" * 1000] * 500))
        self.assertLess(len(nightly.text("x", "", "", WHERE, None, ticks)), 30000)

    def test_only_text(self):
        got = nightly.useful_end(log("\x1b[31mred\x1b[0m", "UF2\0\x01W\x9e", "a‮b​ c", "café"))
        self.assertEqual(got, "red\nUF2??W?\na?b??c\ncafé")

    def test_nothing_leaves_the_fence(self):
        hostile = ["```", "@somebody", "````` text", "</details> <img src=x>", "    ~~~", "#1 [x](http://e.invalid)"]
        body = nightly.text("sim-usbip", "It failed.", "", WHERE, job(2, "sim-usbip", "failure"),
                            nightly.useful_end(log(*hostile)))
        opening = re.search(r"^(`{3,})text$", body, re.M)
        inside, after = body[opening.end():].split("\n" + opening[1] + "\n", 1)
        self.assertEqual(inside.strip("\n").split("\n"), hostile)
        self.assertNotRegex(inside, r"(?m)^ *`{%d,}" % len(opening[1]))
        self.assertNotIn("@", body[:opening.start()] + after)
        self.assertEqual(nightly.code("a`@b\n"), "`a??b?`")

    def test_the_text_goes_to_gh_as_json(self):
        calls = []

        class Done:
            returncode, stdout, stderr = 0, b'{"html_url": "u"}', b""

        def run(command, input, **_):
            calls.append((command, input))
            return Done
        self.addCleanup(setattr, nightly.subprocess, "run", nightly.subprocess.run)
        nightly.subprocess.run = run
        nightly.GitHub("o/r").create("t", "$(id) `id`")
        self.assertEqual(calls[0][0], ("gh", "api", "repos/o/r/issues", "--input", "-"))
        self.assertEqual(json.loads(calls[0][1]), {"title": "t", "body": "$(id) `id`"})


    def test_a_log_with_colours(self):
        # `gh` of December 2026 refuses such a log without the flag, and an older one does not know it.
        for known in (True, False):
            def run(command, **_):
                flag = "--allow-escape-sequences" in command

                class Done:
                    returncode = 0 if flag == known else 1
                    stdout, stderr = b"\x1b[31mred", b"" if known else b"unknown flag: --allow-escape-sequences"
                return Done
            with mock.patch.object(nightly.subprocess, "run", run):
                self.assertEqual(nightly.useful_end(nightly.GitHub("o/r").log(3)), "red")


class Calls(unittest.TestCase):
    """The class GitHub, with a `gh` that answers from a table of paths."""

    ANSWERS = {
        "/actions/runs/7/attempts/1/jobs?per_page=100": [{"jobs": [{"name": "a"}]}, {"jobs": [{"name": "b"}]}],
        "/issues?state=open&per_page=100": [[{"number": 1}, {"number": 2, "pull_request": {}}], [{"number": 3}]],
        "/issues/3/comments?per_page=100": [[{"body": "x"}], []],
        "/issues/3/comments": {"html_url": "c"},
        "/issues": {"html_url": "i"},
    }

    def run_gh(self, command, input, **_):
        self.assertEqual(command[:2], ("gh", "api"))
        path = command[2].removeprefix("repos/o/r")
        self.assertIn(path, self.ANSWERS)
        self.assertEqual(command[3:], ("--input", "-") if input else ("--paginate", "--slurp"))

        class Done:
            returncode, stdout, stderr = 0, json.dumps(self.ANSWERS[path]).encode(), b""
        return Done

    def test_the_paths(self):
        github = nightly.GitHub("o/r")
        with mock.patch.object(nightly.subprocess, "run", self.run_gh):
            self.assertEqual([entry["name"] for entry in github.jobs("7", "1")], ["a", "b"])
            # A pull request is an issue too, for this API.
            self.assertEqual([entry["number"] for entry in github.open_issues()], [1, 3])
            self.assertEqual(github.comments(3), [{"body": "x"}])
            self.assertEqual((github.create("t", "b"), github.comment(3, "b")), ("i", "c"))

    def test_the_path_of_a_log(self):
        def run(command, **_):
            self.assertEqual(command[2], "repos/o/r/actions/jobs/5/logs")

            class Done:
                returncode, stdout, stderr = 0, b"x", b""
            return Done
        with mock.patch.object(nightly.subprocess, "run", run):
            self.assertEqual(nightly.GitHub("o/r").log(5), "x")


class Workflow(unittest.TestCase):
    def test_the_names_of_the_jobs(self):
        with open(nightly.__file__.replace("ci/nightly.py", ".github/workflows/nightly.yml"), encoding="utf-8") as file:
            workflow = file.read()
        for part in ("  plan:\n    name: plan\n", "  sweep:\n    name: sweep\n", "    name: ${{ matrix.group }}\n",
                     "needs: [plan, check, sweep]\n    if: always()"):
            self.assertIn(part, workflow)
        self.assertEqual(workflow.count(": write"), 1)

    def test_the_memory_of_the_sweep(self):
        with open(nightly.__file__.replace("ci/nightly.py", ".github/workflows/nightly.yml"), encoding="utf-8") as file:
            sweep = file.read().split("\n  sweep:\n")[1].split("\n  report:\n")[0]
        steps = {step.split("\n")[0]: step for step in sweep.split("      - name: ")[1:]}
        names = list(steps)
        # An older pass does not count after a build that failed.
        self.assertLess(names.index("Note that the sweep starts"), names.index("Build the image and the emulator"))
        # Nothing is stored that the guard has not accepted.
        self.assertIn("        id: result\n", steps["Write down the result"])
        self.assertIn('ci/results.sh verify-sweep "$MEMORY"\n', steps["Write down the result"])
        self.assertIn("        if: always() && steps.result.outcome == 'success'\n", steps["Note the result"])
        self.assertIn("        if: always() && steps.guard.outcome == 'success'\n", steps["Upload the report"])
        self.assertEqual(sweep.count("uses: actions/cache/save@"), 2)


if __name__ == "__main__":
    unittest.main()

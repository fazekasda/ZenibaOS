#!/usr/bin/env python3
"""Tests of ci/nightly.py with a GitHub that is made up. They need no network."""

import contextlib
import io
import json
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
        self.issues, self.comments = [], []
        self.broken = False

    def jobs(self, run, attempt):
        if self.the_jobs is None:
            raise OSError("503")
        return self.the_jobs

    def log(self, number):
        if number not in self.logs:
            raise OSError("404")
        return self.logs[number]

    def open_issues(self):
        return [issue for issue in self.issues if issue["state"] == "open"]

    def add(self, title, body, user=nightly.BOT):
        self.issues.append({"number": len(self.issues) + 1, "title": title, "body": body, "state": "open",
                            "user": {"login": user}})

    def create(self, title, body):
        if self.broken:
            raise OSError("403")
        self.add(title, body)
        return "new"

    def comment(self, number, body):
        self.comments.append((number, body))
        return "comment"


def report(github, results):
    with contextlib.redirect_stdout(io.StringIO()):
        return nightly.report(github, results, GROUPS, WHERE, wait=lambda seconds: None)


class Issues(unittest.TestCase):
    def failing(self):
        jobs = passed()
        jobs[1] = job(2, "sim-usbip", "failure")
        return Fake(jobs, {2: log("start", "FAIL: no drive", BAD, "Post job cleanup.")})

    def test_a_pass_writes_nothing(self):
        github = Fake(passed())
        self.assertTrue(report(github, needs()))
        self.assertEqual((github.issues, github.comments), ([], []))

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
        report(github, needs(check="failure"))
        self.assertEqual((len(github.issues), [number for number, _ in github.comments]), (1, [1]))
        self.assertIn("FAIL: no drive", github.comments[0][1])
        github.issues[0]["state"] = "closed"
        report(github, needs(check="failure"))
        self.assertEqual((len(github.issues), len(github.comments)), (2, 1))

    def test_each_check_has_its_own_issue(self):
        github = self.failing()
        github.the_jobs[3] = job(4, "sweep", "failure")
        report(github, needs(check="failure", sweep="failure"))
        self.assertEqual(len(github.issues), 2)
        report(github, needs(check="failure", sweep="failure"))
        self.assertEqual(sorted(number for number, _ in github.comments), [1, 2])

    def test_an_issue_of_somebody_else_does_not_count(self):
        github = self.failing()
        github.add("Nightly failure: sim-usbip", nightly.marker("sim-usbip"), user="somebody")
        report(github, needs(check="failure"))
        self.assertEqual((len(github.issues), github.comments), (2, []))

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

    def test_without_the_list_of_jobs(self):
        self.assertTrue(report(Fake(None), needs()))
        github = Fake(None)
        report(github, needs(check="failure"))
        self.assertEqual(len(github.issues), 2)

    def test_a_late_result_is_not_a_failure(self):
        github = Fake(passed()[:3] + [job(4, "sweep", None)])
        self.assertTrue(report(github, needs()))
        self.assertEqual(github.issues, [])

    def test_a_failure_that_cannot_be_reported(self):
        github = self.failing()
        github.broken = True
        self.assertFalse(report(github, needs(check="failure")))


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


class Workflow(unittest.TestCase):
    def test_the_names_of_the_jobs(self):
        with open(nightly.__file__.replace("ci/nightly.py", ".github/workflows/nightly.yml"), encoding="utf-8") as file:
            workflow = file.read()
        for part in ("  plan:\n    name: plan\n", "  sweep:\n    name: sweep\n", "    name: ${{ matrix.group }}\n",
                     "needs: [plan, check, sweep]\n    if: always()"):
            self.assertIn(part, workflow)
        self.assertEqual(workflow.count(": write"), 1)


if __name__ == "__main__":
    unittest.main()

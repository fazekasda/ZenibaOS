#!/usr/bin/env python3
"""Tests of ci/scope.py: which groups run for which event. They need Git only.
ci/test_groups.py has the ones that need Nix."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

import scope

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHELL = "experiment/setup/zeniba_display.py"  # needs no USB/IP check
DISK = "firmware/usbdisk/zeniba_disk.c"  # needs it


def without(*names):
    return [name for name in scope.GROUPS if name not in names]


def decide(event, changed, night=False, wanted=()):
    return scope.decide(event, list(wanted), changed, night)[:3]


class Lists(unittest.TestCase):
    def test_every_name_matches_a_file(self):
        files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True, text=True)
        files = files.stdout.split("\0")[:-1]
        for names in (scope.USB, scope.NOT_READ, scope.OTHER):
            for name in names:
                self.assertTrue(any(scope.matches(path, name) for path in files),
                                "%s of ci/scope.py matches no file. Correct the list" % name)

    def test_a_file(self):
        for path, runs in {
            DISK: True,
            "tools/sim/usbip.py": True,
            "tools/sim/patches/0099-new.patch": True,
            "experiment/volumes/zeniba_volumes.py": True,
            "flake.lock": True,
            "ci/groups.nix": True,
            ".github/workflows/check.yml": True,
            # Named although its folder is in another list.
            "firmware/net/profile_vfs.c": True,
            "experiment/netnative/test/shell/k16_fake.py": True,
            # In no list.
            "a-new-folder/file.c": True,
            "firmware/runtime/zeniba_new.c": True,
            "docs.py": True,
            "": True,
            # A Nix file can change the check without being read by it.
            "experiment/ctf/default.nix": True,
            "rust/flake.nix": False,
            SHELL: False,
            "firmware/net/udp.c": False,
            "firmware/runtime/znet_wlan.c": False,
            "docs/usb-disk.md": False,
            "tools/sim/README.md": False,
            "apps/ctf/web.py": False,
        }.items():
            self.assertEqual(scope.needs_usbip(path)[0], runs, path)


class Decide(unittest.TestCase):
    def test_a_pull_request(self):
        self.assertEqual(decide("pull_request", [SHELL]), (without("sim-usbip"), ["sim-usbip"], True))
        self.assertEqual(decide("pull_request", [SHELL, DISK]), (scope.GROUPS, [], True))
        self.assertEqual(decide("pull_request", ["new"]), (scope.GROUPS, [], True))

    def test_in_doubt_everything_runs(self):
        for changed in (None, []):
            self.assertEqual(decide("pull_request", changed), (scope.GROUPS, [], True))
            self.assertEqual(decide("push", changed), (scope.GROUPS, [], True))

    def test_main_runs_usbip_after_every_merge(self):
        self.assertEqual(decide("push", [SHELL]), (scope.GROUPS, [], True))

    def test_only_rust(self):
        rust = ["rust/a.rs", ".github/workflows/rust.yml"]
        for event in ("pull_request", "push"):
            self.assertFalse(decide(event, rust)[2])
            self.assertTrue(decide(event, rust + ["docs/a.md"])[2])
        self.assertTrue(decide("push", ["rust.md"])[2])

    def test_by_hand(self):
        for night in (False, True):
            self.assertEqual(decide("workflow_dispatch", None, night), (scope.GROUPS, [], True))
            self.assertEqual(decide("workflow_dispatch", None, night, ["sim-usbip", "v1"]),
                             (["v1", "sim-usbip"], [], True))
        with self.assertRaises(SystemExit):
            decide("workflow_dispatch", None, wanted=["v1", "sim"])

    def test_the_switch_after_40c3(self):
        self.assertIn("sim-ctf", decide("pull_request", [DISK], False)[0])
        self.assertIn("sim-ctf", decide("push", [DISK], False)[0])
        self.assertEqual(scope.nightly(False), ["sim-usbip"])
        self.assertEqual(decide("pull_request", [DISK], True), (without("sim-ctf"), ["sim-ctf"], True))
        self.assertEqual(decide("pull_request", [SHELL], True),
                         (without("sim-usbip", "sim-ctf"), ["sim-usbip", "sim-ctf"], True))
        self.assertEqual(decide("push", None, True), (without("sim-ctf"), ["sim-ctf"], True))
        self.assertEqual(scope.nightly(True), ["sim-usbip", "sim-ctf"])

    def test_the_switch_is_one_line(self):
        with open(os.path.join(ROOT, "ci", "scope.py"), encoding="utf-8") as file:
            source = file.read()
        line = "\nCTF_AT_NIGHT = %s\n"
        self.assertEqual(source.count(line % scope.CTF_AT_NIGHT), 1)
        for night in (False, True):
            names = {"__name__": "scope"}
            exec(source.replace(line % scope.CTF_AT_NIGHT, line % night), names)
            self.assertEqual("sim-ctf" in names["nightly"](), night)

    def test_what_runs_at_night_has_a_group(self):
        self.assertLessEqual(set(scope.nightly(True)), set(scope.GROUPS))


class Verify(unittest.TestCase):
    def problems(self, event="pull_request", wanted=(), left=("sim-usbip",), ran=None, reports=None, night=False):
        ran = without(*left) if ran is None else ran
        return scope.problems(event, list(wanted), ran, list(left), ran if reports is None else reports, night)

    def test_good(self):
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.problems(left=()), [])
        self.assertEqual(self.problems("push", left=()), [])
        self.assertEqual(self.problems(left=["sim-usbip", "sim-ctf"], night=True), [])
        self.assertEqual(self.problems("push", left=["sim-ctf"], night=True), [])
        self.assertEqual(self.problems("workflow_dispatch", ["v1"], (), ["v1"]), [])

    def test_a_missing_group(self):
        self.assertEqual(self.problems(ran=without("sim-usbip", "v1")), ["v1 is missing"])
        self.assertEqual(self.problems(left=(), ran=without("sim-usbip")), ["sim-usbip is missing"])
        self.assertEqual(len(self.problems(left=(), ran=[])), len(scope.GROUPS))
        self.assertEqual(self.problems("workflow_dispatch", ["v1", "native"], (), ["v1"]), ["native is missing"])

    def test_a_group_that_may_not_be_left_out(self):
        self.assertTrue(self.problems(left=["sim-ctf"]))
        self.assertTrue(self.problems(left=["v1"], night=True))
        for event in ("push", "workflow_dispatch"):
            self.assertTrue(self.problems(event))
        self.assertTrue(self.problems("workflow_dispatch", ["v1", "sim-usbip"], ["sim-usbip"], ["v1"]))

    def test_a_missing_report(self):
        self.assertEqual(self.problems(reports=without("sim-usbip", "native")), ["native has no report"])


class Program(unittest.TestCase):
    """`decide` and `verify` as the workflow runs them, in a Git repository."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.folder)
        self.git("init", "--quiet", "-b", "main")
        self.commit("start", "old name.c")

    def git(self, *command):
        return subprocess.run(("git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false") + command,
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message, *paths):
        for path in paths:
            if os.path.dirname(path):
                os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a") as file:
                file.write(message)
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", message)

    def merge(self, *paths):
        self.git("switch", "--quiet", "-c", "topic")
        self.commit("change", *paths)
        self.git("switch", "--quiet", "main")
        self.git("merge", "--quiet", "--no-ff", "-m", "merge", "topic")

    def run_main(self, *arguments, **env):
        with open("output", "w"):
            pass
        env["GITHUB_OUTPUT"] = "output"
        shown = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(shown):
            scope.main(list(arguments))
        with open("output") as file:
            values = dict(line.rstrip("\n").split("=", 1) for line in file)
        return {k: json.loads(v) for k, v in values.items()}, shown.getvalue()

    def left_out(self, **env):
        return self.run_main("decide", **env)[0]["left_out"]

    def test_the_merge_of_a_pull_request(self):
        self.merge(SHELL)
        with mock.patch.object(scope, "CTF_AT_NIGHT", False):
            self.assertEqual(self.left_out(EVENT="pull_request"), ["sim-usbip"])
            self.assertEqual(self.left_out(EVENT="workflow_dispatch"), [])

    def test_a_file_that_moves_away_counts(self):
        self.commit("disk", DISK)
        self.git("switch", "--quiet", "-c", "topic")
        os.makedirs("docs")
        self.git("mv", DISK, "docs/disk.md")
        self.commit("move")
        self.git("switch", "--quiet", "main")
        self.git("merge", "--quiet", "--no-ff", "-m", "merge", "topic")
        self.assertNotIn("sim-usbip", self.left_out(EVENT="pull_request"))

    def test_a_strange_name_is_only_text(self):
        self.merge("a\n::error::x\n- é.c")
        values, shown = self.run_main("decide", EVENT="pull_request")
        self.assertNotIn("sim-usbip", values["left_out"])
        self.assertNotIn("\n::", shown)

    def test_an_unreadable_diff(self):
        # No merge commit, so nobody knows the base.
        self.commit("change", SHELL)
        self.assertNotIn("sim-usbip", self.left_out(EVENT="pull_request"))
        # A push whose old commit is not there.
        values, _ = self.run_main("decide", EVENT="push", BEFORE="0" * 40)
        self.assertEqual(values["build"], True)
        self.assertNotIn("sim-usbip", values["left_out"])

    def test_verify(self):
        ran = without("sim-usbip")
        env = {"EVENT": "pull_request", "RAN": json.dumps(ran), "LEFT_OUT": '["sim-usbip"]'}
        for name in ran:
            os.makedirs("reports/report-" + name)
        with mock.patch.object(scope, "CTF_AT_NIGHT", False):
            self.run_main("verify", "reports", **env)
            with self.assertRaises(SystemExit):
                self.run_main("verify", "reports", **dict(env, EVENT="push"))
            os.rmdir("reports/report-v1")
            with self.assertRaises(SystemExit):
                self.run_main("verify", "reports", **env)


if __name__ == "__main__":
    unittest.main()

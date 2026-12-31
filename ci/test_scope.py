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
BENCH = "tools/hwbench/hwbench.py"  # needs no USB/IP check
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
            "experiment/netnative/test/shell/k16_fake.py": True,
            # The check reads a reason, stops the network and opens pages.
            "firmware/src/net/profile_codec.rs": True,
            "firmware/net/trust.c": True,
            "firmware/runtime/znet_radio_lifecycle.c": True,
            "experiment/network-service/zeniba_net.py": True,
            "experiment/refapps/zeniba_netapi.py": True,
            "experiment/setup/zeniba_display.py": True,
            "experiment/launcher/zeniba_icons.py": True,
            "firmware/runtime/tests/unix/zops/zotest.c": True,
            "firmware/runtime/tests/host_new.c": True,
            # In no list.
            "a-new-folder/file.c": True,
            "firmware/runtime/zeniba_new.c": True,
            "docs.py": True,
            "": True,
            # A Nix file can change the check without being read by it.
            "experiment/ctf/default.nix": True,
            "rust/flake.nix": False,
            BENCH: False,
            "firmware/runtime/tests/host_ops.c": False,
            "docs/usb-disk.md": False,
            "tools/sim/README.md": False,
            "apps/ctf/web.py": False,
        }.items():
            self.assertEqual(scope.needs_usbip(path)[0], runs, path)


class Decide(unittest.TestCase):
    def test_a_pull_request(self):
        self.assertEqual(decide("pull_request", [BENCH]), (without("sim-usbip"), ["sim-usbip"], True))
        self.assertEqual(decide("pull_request", [BENCH, DISK]), (scope.GROUPS, [], True))
        self.assertEqual(decide("pull_request", ["new"]), (scope.GROUPS, [], True))

    def test_in_doubt_everything_runs(self):
        for changed in (None, []):
            self.assertEqual(decide("pull_request", changed), (scope.GROUPS, [], True))
            self.assertEqual(decide("push", changed), (scope.GROUPS, [], True))

    def test_main_runs_usbip_after_every_merge(self):
        self.assertEqual(decide("push", [BENCH]), (scope.GROUPS, [], True))

    def test_only_rust(self):
        rust = ["rust/a.rs", ".github/workflows/rust.yml", ".github/workflows/rust-boot.yml"]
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

    def test_the_switch(self):
        self.assertIn("sim-ctf", decide("pull_request", [DISK], False)[0])
        self.assertIn("sim-ctf", decide("push", [DISK], False)[0])
        self.assertEqual(scope.nightly(False), ["sim-usbip"])
        self.assertEqual(decide("pull_request", [DISK], True), (without("sim-ctf"), ["sim-ctf"], True))
        self.assertEqual(decide("pull_request", [BENCH], True),
                         (without("sim-usbip", "sim-ctf"), ["sim-usbip", "sim-ctf"], True))
        self.assertEqual(decide("push", None, True), (without("sim-ctf"), ["sim-ctf"], True))
        self.assertEqual(scope.nightly(True), ["sim-usbip", "sim-ctf"])

    def test_the_ctf_check_runs_at_night(self):
        self.assertIs(scope.CTF_AT_NIGHT, True)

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
    """What the last job says, if `scope` said RAN, LEFT and BUILD."""

    def problems(self, changed=(BENCH,), left=("sim-usbip",), ran=None, reports=None, night=False, event="pull_request",
                 wanted=(), build=True):
        ran = without(*left) if ran is None else ran
        due = scope.decide(event, list(wanted), changed and list(changed), night)
        return scope.problems(due, ran, list(left), build, ran if reports is None else reports)

    def test_good(self):
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.problems([DISK], ()), [])
        self.assertEqual(self.problems(event="push", left=()), [])
        self.assertEqual(self.problems(left=["sim-usbip", "sim-ctf"], night=True), [])
        self.assertEqual(self.problems(event="push", left=["sim-ctf"], night=True), [])
        self.assertEqual(self.problems(None, (), ["v1"], event="workflow_dispatch", wanted=["v1"]), [])
        self.assertEqual(self.problems(["rust/a.rs"], build=False, reports=[]), [])

    def test_more_than_is_due_is_no_fault(self):
        # `scope` could not read the changes, and the last job can.
        self.assertEqual(self.problems(left=()), [])
        self.assertEqual(self.problems(["rust/a.rs"], left=()), [])

    def test_a_missing_group(self):
        self.assertEqual(self.problems(ran=without("sim-usbip", "v1")), ["v1 is missing"])
        self.assertEqual(self.problems(left=(), ran=without("sim-usbip")), ["sim-usbip neither ran nor was left out"])
        self.assertEqual(self.problems([DISK], (), without("sim-usbip")), ["sim-usbip is missing"])
        self.assertEqual(len(self.problems([DISK], (), [])), len(scope.GROUPS))
        self.assertEqual(self.problems(None, (), ["v1"], event="workflow_dispatch", wanted=["v1", "native"]),
                         ["native is missing"])

    def test_a_group_that_may_not_be_left_out(self):
        for case in (dict(left=["sim-ctf"]), dict(left=["v1"], night=True), dict(changed=[DISK]), dict(changed=None),
                     dict(changed=[]), dict(event="push"), dict(event="workflow_dispatch"),
                     dict(event="workflow_dispatch", wanted=["v1", "sim-usbip"], ran=["v1"])):
            self.assertTrue(self.problems(**case), case)

    def test_nothing_to_build(self):
        for changed in ([BENCH], ["rust/a.rs", DISK], None, []):
            self.assertIn("there was something to build",
                          self.problems(changed, (), reports=[], build=False), changed)
        self.assertTrue(self.problems(build=None))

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
        self.merge(BENCH)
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
        self.commit("change", BENCH)
        self.assertNotIn("sim-usbip", self.left_out(EVENT="pull_request"))
        # A push whose old commit is not there.
        values, _ = self.run_main("decide", EVENT="push", BEFORE="0" * 40)
        self.assertEqual(values["build"], True)
        self.assertNotIn("sim-usbip", values["left_out"])

    def report(self, name, text="ok"):
        os.makedirs(name, exist_ok=True)
        with open(name + "/log.txt", "w") as file:
            file.write(text)

    def refused(self, **env):
        with self.assertRaises(SystemExit):
            self.run_main("verify", "reports", **env)

    def test_verify(self):
        self.merge(BENCH)
        ran = without("sim-usbip")
        env = {"EVENT": "pull_request", "RAN": json.dumps(ran), "LEFT_OUT": '["sim-usbip"]', "NEEDED": "true"}
        for name in ran:
            self.report("reports/report-" + name)
        with mock.patch.object(scope, "CTF_AT_NIGHT", False):
            self.run_main("verify", "reports", **env)
            for name, value in (("EVENT", "push"), ("RAN", ""), ("RAN", "[]"), ("RAN", json.dumps(ran[1:])),
                                ("LEFT_OUT", ""), ("NEEDED", ""), ("NEEDED", "false")):
                self.refused(**dict(env, **{name: value}))
            self.report("reports/report-v1", "")
            self.refused(**env)
            os.remove("reports/report-v1/log.txt")
            self.refused(**env)
            self.report("reports/report-v1")
            # The changes are not known here, so nothing may be left out.
            self.commit("no merge", BENCH)
            self.refused(**env)

    def test_verify_a_change_to_rust(self):
        self.merge("rust/a.rs")
        with mock.patch.object(scope, "CTF_AT_NIGHT", False):
            values, _ = self.run_main("decide", EVENT="pull_request")
            env = {"EVENT": "pull_request", "RAN": json.dumps(values["groups"]),
                   "LEFT_OUT": json.dumps(values["left_out"]), "NEEDED": json.dumps(values["build"])}
            self.assertEqual(env["NEEDED"], "false")
            self.run_main("verify", "reports", **env)
            self.commit("more", "a.c")
            self.refused(**env)

    def test_a_single_report_has_no_folder_of_its_own(self):
        self.assertEqual(scope.found_reports("reports", ["v1"]), [])
        self.report("reports")
        self.assertEqual(scope.found_reports("reports", ["v1"]), ["v1"])
        self.assertEqual(scope.found_reports("reports", ["v1", "native"]), [])
        self.report("reports/report-native")
        self.assertEqual(scope.found_reports("reports", ["v1"]), [])

    def test_nightly(self):
        for night, groups in ((False, ["sim-usbip"]), (True, ["sim-usbip", "sim-ctf"])):
            with mock.patch.object(scope, "CTF_AT_NIGHT", night):
                self.assertEqual(self.run_main("nightly")[0], {"groups": groups})


class Workflow(unittest.TestCase):
    def test_the_last_job_decides_for_itself(self):
        with open(os.path.join(ROOT, ".github", "workflows", "check.yml"), encoding="utf-8") as file:
            job = file.read().split("\n  all-checks:\n")[1]
        steps = job.split("\n      - ")
        step = next(text for text in steps if "run: ci/scope.py verify result-reports" in text)
        # On every run that is good so far, not only after a build.
        self.assertNotRegex(step, r"(?m)^ *(if|continue-on-error):")
        for line in ("EVENT: ${{ github.event_name }}", "BEFORE: ${{ github.event.before }}",
                     "WANTED: ${{ inputs.groups }}", "NEEDED: ${{ needs.scope.outputs.build }}",
                     "RAN: ${{ needs.scope.outputs.groups }}", "LEFT_OUT: ${{ needs.scope.outputs.left_out }}"):
            self.assertIn("\n          %s\n" % line, step)
        checkout = next(text for text in steps if "actions/checkout@" in text)
        self.assertIn("fetch-depth: 2", checkout)
        self.assertNotIn("if:", checkout)


if __name__ == "__main__":
    unittest.main()

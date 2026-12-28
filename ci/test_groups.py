#!/usr/bin/env python3
"""Tests of ci/groups.nix, and of what the groups need. They build nothing.

- `problems` finds a check in no group and one in two.
- The workflow has a job for every group, and ci/results.sh can store it.
- No group but those in `firmware` depends on a firmware image.
- The USB/IP check does not read what ci/scope.py says that it does not read.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

import scope

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(*command):
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    if done.returncode:
        raise AssertionError(f"{' '.join(command[:3])}: {done.stderr}")
    return done.stdout


def groups(expression):
    """EXPRESSION, with the attributes of ci/groups.nix in scope."""
    return json.loads(run("nix-instantiate", "--eval", "--strict", "--json", "--expr",
                          f"with import {ROOT}/ci/groups.nix; {expression}"))


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as file:
        return file.read()


def matrix(workflow):
    """The names of the jobs that the workflow makes: the list of ci/scope.py, if
    the matrix takes its groups from there."""
    parts = ("group: ${{ fromJSON(needs.scope.outputs.groups) }}\n",
             "groups: ${{ steps.decide.outputs.groups }}\n",
             "ci/scope.py decide")
    return scope.GROUPS if all(part in workflow for part in parts) else []


def firmware_builds(derivations):
    """Those of DERIVATIONS that have picotool as an input. The Pico SDK needs it
    to make a UF2 file, so every image has it, whatever its name and outputs. The
    Arm compiler would not tell: many host checks compile a file for the badge,
    and one builds MicroPython for QEMU, without any image."""
    found = set()
    for path in derivations:
        with open(path, encoding="utf-8", errors="replace") as file:
            if re.search(r'"/nix/store/[0-9a-z]{32}-picotool-[^"/]*\.drv"', file.read()):
                found.add(path)
    return found


def derivations(path):
    """Every derivation that building PATH may build."""
    closure = run("nix-store", "--query", "--requisites", path).split()
    return {path for path in closure if path.endswith(".drv")}


class Rules(unittest.TestCase):
    def problems(self, checks, held):
        quoted = lambda names: "[" + " ".join(json.dumps(name) for name in names) + "]"
        sets = " ".join(f"{group} = {quoted(names)};" for group, names in held.items())
        found = groups(f"problems {{ checks = {quoted(checks)}; groups = {{ {sets} }}; }}")
        # These few names do not use every rule.
        return [message for message in found if "remove that rule" not in message]

    def test_longest_prefix_decides(self):
        for check, group in {
            "tufty2350": "storage-images",
            "tufty2350-reference": "early-images",
            "tufty2350-p05-experiment": "early-images",
            "tufty2350-s02-storage": "early-images",
            "tufty2350-s03-volumes": "storage-images",
            "tufty2350-u01-launcher": "storage-images",
            "tufty2350-u04-refapps": "v1",
            "tufty2350-v1-candidate": "v1",
            "tufty2350-netnative": "native",
            "tufty2350-netnative-abi": "native",
            "tufty2350-netnative-service-link": "native",
            "tufty2350-netnative-port-lock-link": "native",
            "tufty2350-netnative-full-service-link": "full-ctf",
            "tufty2350-ctf": "full-ctf",
            "tufty2350-sim-smoke-v1-candidate": "v1",
            "tufty2350-sim-smoke-ctf": "sim-ctf",
            "tufty2350-sim-usb-netnative": "sim-native",
            "tufty2350-sim-usbip-netnative": "sim-usbip",
            "tufty2350-sim-nobody-thought-of": "sim-native",
            "setup-host-tests": "host-settings",
            "setup-display-tests": "host-shell",
            "ctf-worker-tests": "host-ctf",
            "ctf-store-tests": "host-apps",
            "netnative-tcp-rx-tests": "host-transport",
            "netnative-parity": "host-network",
            "a-check-nobody-thought-of": "host-apps",
        }.items():
            self.assertEqual(groups(f'groupOf "{check}"'), group, check)

    def test_good_groups(self):
        self.assertEqual(self.problems(["a", "b"], {"x": ["a"], "y": ["b"]}), [])

    def test_a_check_in_no_group(self):
        self.assertEqual(self.problems(["a", "b"], {"x": ["a"]}), ["b is in no group"])

    def test_a_check_in_two_groups(self):
        self.assertEqual(self.problems(["a", "b"], {"x": ["a", "b"], "y": ["b"]}),
                         ["b is in more than one group: x y"])

    def test_no_such_check(self):
        self.assertEqual(self.problems(["a"], {"x": ["a", "b"]}), ["x holds b, which is no check"])

    def test_an_empty_group(self):
        self.assertEqual(self.problems(["a"], {"x": ["a"], "y": []}), ["y holds no check"])

    def test_a_rule_without_a_check(self):
        found = groups('problems { checks = [ "a" ]; groups = { x = [ "a" ]; }; }')
        self.assertIn("no check starts with setup-, so remove that rule", found)


class Jobs(unittest.TestCase):
    def setUp(self):
        self.names = groups("names")
        self.workflow = read(".github", "workflows", "check.yml")

    def test_every_group_has_one_job(self):
        self.assertEqual(sorted(matrix(self.workflow)), sorted(self.names))

    def test_a_matrix_that_does_not_use_the_list_is_seen(self):
        fixed = self.workflow.replace("${{ fromJSON(needs.scope.outputs.groups) }}", "[native]")
        self.assertEqual(matrix(fixed), [])

    def test_results_can_be_stored(self):
        pattern = re.search(r"^stored_name='(.*)'$", read("ci", "results.sh"), re.M)[1]
        for name in self.names:
            self.assertRegex(f"/nix/store/{'0' * 32}-ci-{name}", pattern)
        for name in ("host-other", "images", "older-images", "sim", "native-3.1.1", "tufty2350-netnative"):
            self.assertNotRegex(f"/nix/store/{'0' * 32}-ci-{name}", pattern)

    def test_no_group_restores_the_cache_of_another(self):
        # The workflow restores the newest key that starts with results-GROUP-.
        for a in self.names:
            for b in self.names:
                self.assertFalse(a != b and b.startswith(a + "-"), f"{b} starts with {a}-")


class Firmware(unittest.TestCase):
    """What each group would build, from its derivations. This also evaluates
    every group, so it fails if ci/default.nix finds a problem."""

    @classmethod
    def setUpClass(cls):
        system = run("nix", "eval", "--impure", "--raw", "--expr", "builtins.currentSystem")
        packages = json.loads(run("nix", "eval", "--json", f".#packages.{system}", "--apply",
                                  'p: builtins.mapAttrs (_: d: d.drvPath) (builtins.listToAttrs (builtins.filter '
                                  '(x: builtins.match "(tufty2350|ci-).*" x.name != null) (map (name: { inherit name; '
                                  'value = p.${name}; }) (builtins.attrNames p))))'))
        cls.paths = {name: path for name, path in packages.items() if not name.startswith("ci-")}
        cls.images = set(cls.paths.values())
        cls.firmware = groups("firmware")
        cls.needs = {}
        for name in groups("names"):
            if f"ci-{name}" not in packages:
                raise AssertionError(f"flake.nix has no package ci-{name}")
            cls.needs[name] = firmware_builds(derivations(packages[f"ci-{name}"]))

    def test_images_are_recognised(self):
        # The control: the same search finds every image where they are built.
        self.assertGreater(len(self.images), 20)
        needs = set().union(*(self.needs[name] for name in self.firmware))
        self.assertLessEqual(self.images, needs)
        for name in self.firmware:
            self.assertTrue(self.needs[name], f"{name} builds no firmware")

    def test_a_job_builds_the_images_that_it_records(self):
        # What keeps the jobs short (task E22). An image that starts from the
        # objects of another needs that one too, and this finds it.
        names = " ".join(json.dumps(name) for name in self.paths)
        recorded = groups(f"recorded [ {names} ]")
        self.assertEqual(sorted(recorded), sorted(self.firmware))
        for name in self.firmware:
            self.assertEqual(sorted(self.needs[name] & self.images),
                             sorted({self.paths[image] for image in recorded[name]}), name)
            # What is left are the audits, which read an image with picotool, and
            # the two images of the port lock's link check, which are no package.
            others = [path for path in self.needs[name] - self.images
                      if not re.search(r"/[0-9a-z]{32}-check-tufty2350[^/]*\.drv$", path)]
            self.assertEqual(len(others), 2 if name == "native" else 0, (name, others))

    def test_the_names_say_which_groups_build_firmware(self):
        # The last job of the workflow goes by the name.
        for name in self.needs:
            self.assertEqual(name.startswith("host-"), name not in self.firmware, name)

    def test_a_changed_image_is_recognised(self):
        # Images that are no package. The first has no `objects` output either.
        for package, change in {
            "tufty2350-reference": "p: p.uncached.drvPath",
            "tufty2350-boardtest": 'p: (p.overrideAttrs { ZENIBA_PLANTED = "1"; }).drvPath',
        }.items():
            path = run("nix", "eval", "--raw", f".#{package}", "--apply", change)
            self.assertNotIn(path, self.images)
            self.assertIn(path, firmware_builds(derivations(path)), package)

    def test_no_other_group_builds_an_image(self):
        for name, needs in self.needs.items():
            if name not in self.firmware:
                self.assertEqual(sorted(needs), [], f"{name} would build firmware. Name the check that needs it "
                                 "tufty2350-..., or take what it needs from the image's sources")


class NotRead(unittest.TestCase):
    """ci/scope.py leaves out the USB/IP check if a pull request changes only
    files that the check does not read, or that somebody judged. This proves the
    first half: change every such file, and the check stays the same."""

    CHECK = "checks.x86_64-linux.tufty2350-sim-usbip-netnative.drvPath"

    def check(self, changed):
        """The check's derivation in a copy with a line more in the CHANGED files."""
        with tempfile.TemporaryDirectory() as folder:
            copy = os.path.join(folder, "source")
            for path in self.files:
                target = os.path.join(copy, path)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(os.path.join(ROOT, path), target, follow_symlinks=False)
            for path in changed:
                with open(os.path.join(copy, path), "ab") as file:
                    file.write(b"\n")
            return run("nix", "eval", "--raw", f"path:{copy}#{self.CHECK}")

    def test_the_check_does_not_read_them(self):
        self.files = [path for path in run("git", "ls-files", "-z").split("\0")[:-1]
                      if os.path.isfile(os.path.join(ROOT, path))]
        unread = [path for path in self.files if scope.needs_usbip(path) == (False, "a text")
                  or scope.needs_usbip(path)[1].startswith("in NOT_READ")]
        self.assertGreater(len(unread), 500)
        self.assertEqual(self.check(unread), run("nix", "eval", "--raw", f".#{self.CHECK}"))
        # The control: a file that the image is built from.
        self.assertNotEqual(self.check(["firmware/runtime/znet_wlan.c"]), self.check([]))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Tests of ci/groups.nix, and of what the groups need. They build nothing.

- `problems` finds a check in no group and one in two.
- The workflow has a job for every group, and ci/results.sh can store it.
- No group but those in `firmware` depends on a firmware image.
"""

import json
import os
import re
import subprocess
import unittest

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
    """The names in every `group: [...]` of the workflow."""
    lists = re.findall(r"^\s*group: \[([^\]]*)\]", workflow, re.M)
    return [name.strip() for names in lists for name in names.split(",") if name.strip()]


def with_objects(paths):
    """The derivations among PATHS with an `objects` output, as every image that
    passes its compiled objects on to the next one has."""
    found = set()
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as file:
            if '("objects","/nix/store/' in file.read():
                found.add(path)
    return found


class Rules(unittest.TestCase):
    def problems(self, checks, held):
        quoted = lambda names: "[" + " ".join(json.dumps(name) for name in names) + "]"
        sets = " ".join(f"{group} = {quoted(names)};" for group, names in held.items())
        found = groups(f"problems {{ checks = {quoted(checks)}; groups = {{ {sets} }}; }}")
        # These few names do not use every rule.
        return [message for message in found if "remove that rule" not in message]

    def test_longest_prefix_decides(self):
        for check, group in {
            "tufty2350": "images",
            "tufty2350-netnative-abi": "images",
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

    def test_every_group_has_one_job(self):
        self.assertEqual(sorted(matrix(read(".github", "workflows", "check.yml"))), sorted(self.names))

    def test_a_missing_job_is_seen(self):
        self.assertNotEqual(sorted(matrix("        group: [images, host-shell]\n")), sorted(self.names))

    def test_results_can_be_stored(self):
        pattern = re.search(r"^stored_name='(.*)'$", read("ci", "results.sh"), re.M)[1]
        for name in self.names:
            self.assertRegex(f"/nix/store/{'0' * 32}-ci-{name}", pattern)
        self.assertNotRegex(f"/nix/store/{'0' * 32}-ci-host-other", pattern)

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
        cls.images = {path for name, path in packages.items() if not name.startswith("ci-")}
        cls.firmware = groups("firmware")
        cls.needs = {}
        for name in groups("names"):
            if f"ci-{name}" not in packages:
                raise AssertionError(f"flake.nix has no package ci-{name}")
            closure = run("nix-store", "--query", "--requisites", packages[f"ci-{name}"]).split()
            derivations = {path for path in closure if path.endswith(".drv")}
            cls.needs[name] = (derivations & cls.images) | with_objects(derivations)

    def test_images_are_recognised(self):
        # The control: the same search finds every image where they are built.
        self.assertGreater(len(self.images), 20)
        self.assertLessEqual(self.images, self.needs["images"])
        self.assertGreater(len(with_objects(self.needs["images"])), 10)

    def test_no_other_group_builds_an_image(self):
        for name, needs in self.needs.items():
            if name not in self.firmware:
                self.assertEqual(sorted(needs), [], f"{name} would build firmware. Name the check that needs it "
                                 "tufty2350-..., or take what it needs from the image's sources")


if __name__ == "__main__":
    unittest.main()

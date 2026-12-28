#!/usr/bin/env python3
"""Which groups of ci/groups.nix run, and when (task E23).

  ci/scope.py decide         for the job `scope` of check.yml: the groups of this run
  ci/scope.py verify DIR     for its last job: no group and no report in DIR is missing
  ci/scope.py nightly        for nightly.yml: the groups that run at night

`decide` and `verify` take their input from the environment and `decide` and
`nightly` write to $GITHUB_OUTPUT. They need nothing but Git and Python.

A pull request leaves out sim-usbip if every file that it changes is known to
have nothing to do with USB, the disk mode, the volumes or the emulator. Every
other file runs it, also one that no list below names. `ci/scope.py why FILE...`
says what decides about a file.
"""

import fnmatch
import json
import os
import subprocess
import sys

# One job of check.yml for each. ci/test_groups.py compares this with ci/groups.nix.
GROUPS = """early-images storage-images v1 native full-ctf sim-native sim-usbip sim-ctf
            host-settings host-shell host-ctf host-apps host-network host-transport""".split()

# THE SWITCH AFTER 40C3. False: the CTF image's emulator check, sim-ctf, runs for
# pull requests and on main. True: it runs at night only. This line is the whole
# switch. ci/test_scope.py tests both positions.
CTF_AT_NIGHT = False

# In all three lists a name that ends in "/" is a folder with all that is in it,
# and "*" stands for anything. ci/test_scope.py fails if one matches no file.

# These run sim-usbip, even where a list below names their folder. A file that no
# list names runs it too, so this list need not be complete.
USB = [
    # The check, and whatever decides how it is built and when it runs.
    "tools/sim/",
    "ci/",
    ".github/workflows/check.yml",
    ".github/workflows/nightly.yml",
    "flake.nix",
    "flake.lock",
    "reference/",
    "apps/clock/",
    # USB, the disk mode, the flash, the volumes and the file systems.
    "firmware/storage/",
    "firmware/usbdisk/",
    "firmware/runtime/zeniba_files_guard.c",
    "firmware/runtime/zeniba_fs_guard.c",
    "firmware/net/profile_vfs.*",
    "firmware/src/net/profile_store.rs",
    "experiment/storage/",
    "experiment/usbdisk/",
    "experiment/volumes/",
    "experiment/netconfig/",
    "experiment/netnative/default.nix",
    "experiment/netnative/fs_guard.py",
    "experiment/netnative/patches/",
    # The shell starts the disk mode. The check opens these two pages.
    "experiment/launcher/zeniba_shell.py",
    "experiment/setup/zeniba_files.py",
    "experiment/setup/zeniba_wifi_page.py",
    # Draws the screens that the check expects.
    "experiment/netnative/test/shell/k16_fake.py",
]

# The check does not read these. ci/test_groups.py changes all of them and
# compares the check's derivation. A Nix file can change it without being read
# by it, so none counts here, see needs_usbip().
NOT_READ = [
    "*.md",
    "docs/",
    "rust/",
    ".github/workflows/rust.yml",
    "apps/citizen/",
    "apps/ctf/",
    "tests/",
    "tools/citizen_art.py",
    "tools/hwbench/",
    "tools/launcher_icons/",
    "tools/paced-fixture/",
    "experiment/board-services/boardtest/",
    "experiment/board-services/test/",
    "experiment/ctf/",
    "experiment/lifecycle/test/",
    "experiment/netnative/ctf/",
    "experiment/netnative/examples/",
    "experiment/netnative/pools/",
    "experiment/netnative/test/",
    "experiment/netnative/walkup-preview/",
    "experiment/network-service/test/",
    "experiment/packages/test/",
    "experiment/procman/test/",
    "experiment/setup/test/",
]

# These are in the image, or in the tools that draw the expected screens. A
# person looked at them: networking, and pages that the check does not open.
OTHER = [
    "apps/minutely/",
    "experiment/launcher/zeniba_icons.py",
    "experiment/network-service/",
    "experiment/procman/zeniba_procman.py",
    "experiment/refapps/zeniba_netapi.py",
    "experiment/setup/zeniba_display.py",
    "experiment/setup/zeniba_keyboard.py",
    "experiment/setup/zeniba_power_page.py",
    "experiment/setup/zeniba_system.py",
    "experiment/setup/zeniba_time_page.py",
    "firmware/net/",
    "firmware/runtime/tests/",
    "firmware/runtime/znet_*",
    "firmware/src/net/",
]


def matches(path, name):
    if "*" in name:
        return fnmatch.fnmatchcase(path, name)
    return path.startswith(name) if name.endswith("/") else path == name


def found(path, names):
    return next((name for name in names if matches(path, name)), None)


def needs_usbip(path):
    """(whether a change of PATH runs sim-usbip, why)"""
    # First, because the notes about the emulator are beside it.
    if path.endswith(".md"):
        return False, "a text"
    name = found(path, USB)
    if name:
        return True, "in USB: " + name
    if path.endswith(".nix") and not path.startswith("rust/"):
        return True, "a Nix file"
    for title, names in (("NOT_READ", NOT_READ), ("OTHER", OTHER)):
        name = found(path, names)
        if name:
            return False, "in %s: %s" % (title, name)
    return True, "in no list"


def only_rust(path):
    """The all-Rust experiment has a workflow of its own, rust.yml."""
    return path.startswith("rust/") or path == ".github/workflows/rust.yml"


def may_leave_out(event, ctf_at_night):
    left = []
    if event == "pull_request":
        left.append("sim-usbip")
    if ctf_at_night and event in ("pull_request", "push"):
        left.append("sim-ctf")
    return left


def decide(event, wanted, changed, ctf_at_night):
    """(groups, groups left out, whether there is anything to build, reasons).
    WANTED: the groups that a person asked for, or []. CHANGED: the changed
    files, or None if they are not known. Then everything runs."""
    unknown = [name for name in wanted if name not in GROUPS]
    if unknown:
        raise SystemExit("ci/scope.py: no such group: " + " ".join(unknown))
    if wanted:
        return [name for name in GROUPS if name in wanted], [], True, ["a person chose the groups"]
    left, reasons = may_leave_out(event, ctf_at_night), []
    if "sim-ctf" in left:
        reasons.append("sim-ctf is left out: it runs at night")
    if "sim-usbip" in left:
        cause = "the changed files are not known"
        if changed:
            cause = next(("%s is %s" % (path, why) for path in changed
                          for runs, why in [needs_usbip(path)] if runs), None)
        if cause:
            left.remove("sim-usbip")
            reasons.append("sim-usbip runs: " + cause)
        else:
            reasons.append("sim-usbip is left out: no changed file has to do with USB, the disk, the volumes"
                           " or the emulator. It runs on main and at night")
    build = not (changed and all(only_rust(path) for path in changed))
    if not build:
        reasons.append("nothing to build: only the all-Rust experiment changed")
    return [name for name in GROUPS if name not in left], left, build, reasons


def problems(event, wanted, groups, left, reports, ctf_at_night):
    """What is wrong with a run that has built GROUPS and left out LEFT.
    REPORTS: the groups whose report is there."""
    bad = []
    due = wanted or GROUPS
    allowed = [] if wanted else may_leave_out(event, ctf_at_night)
    for name in due:
        if name not in groups and name not in left:
            bad.append("%s is missing" % name)
    for name in left:
        if name not in allowed:
            bad.append("%s may not be left out here" % name)
        if name in groups:
            bad.append("%s ran and was left out" % name)
    for name in groups:
        if name not in due:
            bad.append("%s was not asked for" % name)
        if name not in reports:
            bad.append("%s has no report" % name)
    return bad


def nightly(ctf_at_night=None):
    if ctf_at_night is None:
        ctf_at_night = CTF_AT_NIGHT
    return ["sim-usbip"] + (["sim-ctf"] if ctf_at_night else [])


def git(*command):
    return subprocess.run(("git",) + command, check=True, stdout=subprocess.PIPE).stdout


def changed_files(event, before):
    """The files that this event changed, or None if that is not known."""
    try:
        if event == "pull_request":
            # Checked out as a merge commit, whose first parent is the base.
            git("rev-parse", "--verify", "--quiet", "HEAD^2")
            base = "HEAD^1"
        elif event == "push":
            git("fetch", "--quiet", "--depth=1", "origin", before)
            base = before
        else:
            return None
        names = git("diff", "--name-only", "--no-renames", "-z", base, "HEAD")
        return names.decode("utf-8", "surrogateescape").split("\0")[:-1]
    except (subprocess.CalledProcessError, OSError) as e:
        print("::warning::the changed files are not known, so everything runs: %s" % e)
        return None


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        for name, value in values.items():
            file.write("%s=%s\n" % (name, json.dumps(value)))


def main(arguments):
    command, rest = (arguments or [""])[0], arguments[1:]
    env = os.environ
    if command == "decide" and not rest:
        event, wanted = env["EVENT"], env.get("WANTED", "").split()
        groups, left, build, reasons = decide(event, wanted, changed_files(event, env.get("BEFORE", "")), CTF_AT_NIGHT)
        # A file name in a reason is data. It must not start a workflow command.
        for line in reasons:
            print("- " + ascii(line)[1:-1])
        output(groups=groups, left_out=left, build=build)
    elif command == "verify" and len(rest) == 1:
        groups = json.loads(env["RAN"])
        reports = [name for name in groups if os.path.isdir(os.path.join(rest[0], "report-" + name))]
        # download-artifact makes a folder per report, but not for a single one.
        if len(groups) == 1 and os.path.isdir(rest[0]) and os.listdir(rest[0]):
            reports = groups
        bad = problems(env["EVENT"], env.get("WANTED", "").split(), groups, json.loads(env["LEFT_OUT"]),
                       reports, CTF_AT_NIGHT)
        if bad:
            raise SystemExit("ci/scope.py: " + "; ".join(bad))
        print("ran: %s\nleft out: %s" % (" ".join(groups), " ".join(json.loads(env["LEFT_OUT"])) or "nothing"))
    elif command == "nightly" and not rest:
        output(groups=nightly())
        print("at night: " + " ".join(nightly()))
    elif command == "why" and rest:
        for path in rest:
            runs, why = needs_usbip(path)
            print("%s: %s sim-usbip, %s" % (path, "runs" if runs else "does not need", why))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

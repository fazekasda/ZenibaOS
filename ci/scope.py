#!/usr/bin/env python3
"""Which groups of ci/groups.nix run, and when (task E23).

  ci/scope.py decide         for the job `scope` of check.yml: the groups of this run
  ci/scope.py verify DIR     for its last job: decides again, and compares with what ran
  ci/scope.py nightly        for nightly.yml: the groups that run at night

`decide` and `verify` take their input from the environment and `decide` and
`nightly` write to $GITHUB_OUTPUT. They need nothing but Git and Python.

A pull request leaves out sim-usbip only if no file that it changes can reach
that check: texts, tests, tools and apps that it does not use. Every other file
runs it, also one that no list below names. `ci/scope.py why FILE...`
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

# In the inputs of the check, but a person looked and nothing of them can reach
# it. Not for files of the image: the check boots the whole shell, opens pages,
# reads the reason for a broken wifi.json and stops the network service before
# the disk mode, so it can find faults in all of that. In doubt a file goes in no
# list. A folder only if no file that comes later can matter.
OTHER = [
    # An app that the check does not install. The sources of the drawn screens
    # hold it for the candidate's host tests.
    "apps/minutely/",
    # Programs and scripts of host tests. The build of the image deletes them,
    # and the MicroPython that draws the screens does not compile them. The C
    # modules beside them are compiled into it, so they are not here.
    "firmware/runtime/tests/host_heapsample.c",
    "firmware/runtime/tests/host_ipc.c",
    "firmware/runtime/tests/host_ops.c",
    "firmware/runtime/tests/host_relay.c",
    "firmware/runtime/tests/host_safepoint.c",
    "firmware/runtime/tests/host_supervisor.c",
    "firmware/runtime/tests/unix/test_ipc.py",
    "firmware/runtime/tests/unix/test_loader.py",
    "firmware/runtime/tests/unix/test_op_open.py",
    "firmware/runtime/tests/unix/test_p05_fixture.py",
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
    """The all-Rust experiment has workflows of its own, rust.yml and
    rust-boot.yml."""
    return path.startswith("rust/") or path in (".github/workflows/rust.yml", ".github/workflows/rust-boot.yml")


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
            reasons.append("sim-usbip is left out: no changed file can reach it. It runs on main and at night")
    build = not (changed and all(only_rust(path) for path in changed))
    if not build:
        reasons.append("nothing to build: only the all-Rust experiment changed")
    return [name for name in GROUPS if name not in left], left, build, reasons


def problems(due, ran, left, build, reports):
    """What is wrong with a run. DUE is what decide() says here, in the last job.
    RAN, LEFT and BUILD are what the job `scope` said, so what the other jobs
    did. To run more than is due is no fault: `scope` may not have known the
    changed files. REPORTS: the groups whose report is there."""
    groups, may_go, due_build, _ = due
    bad = []
    if build not in (True, False):
        bad.append("nobody said whether there is anything to build")
    if build is False and due_build:
        bad.append("there was something to build")
    for name in groups:
        if name not in ran:
            bad.append("%s is missing" % name)
    for name in may_go:
        if name not in ran and name not in left:
            bad.append("%s neither ran nor was left out" % name)
    for name in left:
        if name not in may_go:
            bad.append("%s may not be left out" % name)
        if name in ran:
            bad.append("%s ran and was left out" % name)
    for name in ran:
        if name not in groups and name not in may_go:
            bad.append("%s was not asked for" % name)
        if build is not False and name not in reports:
            bad.append("%s has no report" % name)
    return bad


def found_reports(folder, groups):
    """Those of GROUPS that have a report with something in it. The action
    download-artifact makes a folder for each artifact, but puts the files of a
    single one straight into FOLDER."""
    def filled(path):
        return any(os.path.getsize(os.path.join(base, name)) for base, _, names in os.walk(path) for name in names)

    if len(groups) == 1:
        there = os.listdir(folder) if os.path.isdir(folder) else []
        return groups if filled(folder) and not any(name.startswith("report-") for name in there) else []
    return [name for name in groups if filled(os.path.join(folder, "report-" + name))]


def from_scope(name):
    """An output of the job `scope`, or None if it got lost."""
    try:
        return json.loads(os.environ.get(name, ""))
    except ValueError:
        return None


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


def decide_here():
    """decide() for this event and checkout. Two jobs ask, each by itself."""
    env = os.environ
    event, wanted = env["EVENT"], env.get("WANTED", "").split()
    return decide(event, wanted, changed_files(event, env.get("BEFORE", "")), CTF_AT_NIGHT)


def main(arguments):
    command, rest = (arguments or [""])[0], arguments[1:]
    if command == "decide" and not rest:
        groups, left, build, reasons = decide_here()
        # A file name in a reason is data. It must not start a workflow command.
        for line in reasons:
            print("- " + ascii(line)[1:-1])
        output(groups=groups, left_out=left, build=build)
    elif command == "verify" and len(rest) == 1:
        ran, left, build = from_scope("RAN") or [], from_scope("LEFT_OUT") or [], from_scope("NEEDED")
        due = decide_here()
        bad = problems(due, ran, left, build, found_reports(rest[0], ran))
        if bad:
            raise SystemExit("ci/scope.py: " + "; ".join(bad))
        if build:
            print("ran: %s\nleft out: %s" % (" ".join(ran), " ".join(left) or "nothing"))
        else:
            print("nothing to build: only the all-Rust experiment changed")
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

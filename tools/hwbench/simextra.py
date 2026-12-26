#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""What a script can do better than a person in the extra parts of the E21
session (docs/emulator-badge-comparison.md, "Extra parts for the badge only").

  apps     finds the drive of this badge, and with --go deletes everything on
           it and copies the two test apps
  log      reads the console log of the multiplexer and says for each start of
           Load test whether the launcher read the drive while the worker loaded,
           and for each format of the settings volume whether the worker was
           stopped before it

It is no part of the comparison: simrecord.py and simcompare.py do not use it.
"""

import argparse
import os
import re
import sys
import tempfile

import logparse
import simbackup
import simsides

HERE = os.path.dirname(os.path.abspath(__file__))
APPS = ("loadtest", "scantest")
SCAN = "ZenibaOS: launcher: "
SPAWNED = re.compile(r"ZenibaOS: worker (.+) spawned as instance ")
LOADED = "LOADTEST worker loaded"
NOT_LOADED = "ZenibaOS: worker Load test failed to start"
ERASES = "This erases every file on the private volume"


# ---- the console log ----

def boots(records):
    """The lines of each time that the port was open. RESET closes it."""
    out, part = [], []
    for x in records + [{"d": "ev", "s": "close"}]:
        part.append(x)
        if x["d"] == "ev" and x["s"].startswith("close"):
            out.append([line.text.strip() for line in logparse.lines(part)])
            part = []
    return out


def load_run(lines):
    """(the verdict, whether it counts as a run with HOME) of a start of Load
    test at boot, or None if this boot has none."""
    spawned = next((i for i, x in enumerate(lines) if x.startswith("ZenibaOS: worker Load test spawned")), None)
    if spawned is None or any(x.startswith(SCAN) for x in lines[:spawned]):
        return None  # not there, or started by hand from the launcher
    end = next((i for i, x in enumerate(lines) if i > spawned and x.startswith((LOADED, NOT_LOADED))), None)
    if end is None:
        return "NO END: the worker neither loaded nor failed before the port closed or the log ended", False
    if lines[end].startswith(NOT_LOADED):
        return "NOT LOADED: " + lines[end], False
    homes = sum(x.startswith(SCAN) for x in lines[spawned:end])
    if not homes:
        return "loaded, but the launcher did not read the drive in that time: no run with HOME", False
    return "loaded. Reads of the drive by the launcher in that time: %d" % homes, True


def formats(lines):
    """(the verdict, whether it is good) of each format of the settings volume."""
    out = []
    for i, line in enumerate(lines):
        if not line.startswith(ERASES):
            continue
        name = "format of the settings volume: "
        started = [(n, SPAWNED.match(x)[1]) for n, x in enumerate(lines[:i]) if SPAWNED.match(x)]
        if not started:
            out.append((name + "NO WORKER was started before it, so it shows nothing", False))
            continue
        at, worker = started[-1]
        stopped = next((n for n, x in enumerate(lines) if n > at and x == "ZenibaOS: worker %s stopped" % worker), None)
        if stopped is not None and stopped < i:
            out.append((name + "the worker %s was stopped before it" % worker, True))
        else:
            out.append((name + "THE WORKER %s WAS NOT STOPPED BEFORE IT" % worker, False))
    return out


def judge(records):
    """The lines of the report."""
    out, runs, good = [], 0, 0
    for lines in boots(records):
        run = load_run(lines)
        if run:
            runs += 1
            good += run[1]
            out.append("start %d of Load test: %s" % (runs, run[0]))
        out += [text for text, _ in formats(lines)]
    out.append("%d starts of Load test, %d of them loaded with HOME in the right time" % (runs, good))
    return out


# ---- the drive in USB disk mode ----

def apps(serial, backup, go, say=print):
    simbackup.check(backup, serial)
    say("the backup is good")
    with tempfile.TemporaryDirectory() as work:
        side = simsides.Hardware(work, serial)
        try:
            path = side._volume()
            root = side._mount(path)
            say("%s is the drive of the badge %s. It holds: %s"
                % (path, serial, ", ".join(sorted(os.listdir(root))) or "nothing"))
            if go:
                side._apply(root, ("clear",))
                for name in APPS:
                    side._apply(root, ("tree", os.path.join(HERE, "packages", name), "apps/" + name))
            side._unmount(path)
            if go:
                simsides.devices.eject(side._same(path))
                say("everything on it was deleted, and it has the apps %s. The badge restarts" % ", ".join(APPS))
            else:
                say("nothing was changed. Add --go to delete all this and to copy the test apps")
        finally:
            side.release()
            side.close()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    q = sub.add_parser("apps")
    q.add_argument("--serial", required=True)
    q.add_argument("--backup", required=True, help="the folder that simbackup.py made")
    q.add_argument("--go", action="store_true", help="delete everything on the drive and copy the apps")
    q = sub.add_parser("log")
    q.add_argument("log")
    a = p.parse_args(argv)
    try:
        if a.command == "apps":
            apps(a.serial, a.backup, a.go)
        else:
            print("\n".join(judge(logparse.read_log(a.log))))
    except (simbackup.BackupError, simsides.SideError, OSError, RuntimeError, ValueError) as e:
        print("simextra: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

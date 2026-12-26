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
import time

import logparse
import simbackup
import simsides
import simsteps

HERE = os.path.dirname(os.path.abspath(__file__))
APPS = ("loadtest", "scantest")


# ---- the console log ----
#
# A verdict is GOOD only if every line that it needs is there, whole, in one boot
# and in the right order. FAILED is what the badge did wrong. INCONCLUSIVE is
# everything else: it proves nothing, also when the screen looked right.

GOOD, FAILED, INCONCLUSIVE = "GOOD", "FAILED", "INCONCLUSIVE"
SELECTED = re.compile(r"ZenibaOS: boot selection foreground='loadtest' worker='loadtest' \(saved\)")
NEW_BOOT = re.compile(r"ZenibaOS: boot selection |MPY: soft reboot")
SPAWNED = re.compile(r"ZenibaOS: worker (.+) spawned as instance \d+")
LAUNCHED = re.compile(r"ZenibaOS: foreground Load test launched as instance \d+")
SCANNED = re.compile(r"ZenibaOS: launcher: [1-9]\d* packages \(scanned\)")
LOADED = re.compile(r"LOADTEST worker loaded, reads \d+")
WORKER = "ZenibaOS: worker Load test "
STOPPED = WORKER + "stopped"
FAILED_START = WORKER + "failed to start"
ERASES = re.compile(r"This erases every file on the private volume .*anything else cancels\.")
# What may stand between the launcher and the format, besides the worker's stop:
# the app's stop, an empty line and a note about a slow hook.
HARMLESS = re.compile(r"|ZenibaOS: foreground .+ stopped( by the shell)?|ZenibaOS: \S+ hook of .+ took \d+ ms")
CRASH = re.compile("|".join("(?:%s)" % x.replace("(?i)", "") for x in simsteps.CRASHES), re.IGNORECASE)
JOINED = re.compile(r".+(ZenibaOS: |LOADTEST |This erases every file)")  # one line lost its end to the next
LOAD_S = 30.0  # when the app says NOT LOADED


class Boot:
    """The whole lines of one boot. `whole` is False if the log ended or was
    ended before the port closed, or if its last line has no end. `end` is the
    time of its last record."""

    def __init__(self, lines, end, whole):
        self.lines, self.end, self.whole = lines, end, whole
        self.texts = [x.text.strip() for x in lines]

    def find(self, pattern, first=0, last=None):
        """The places of the lines that match as a whole."""
        return [i for i in range(first, len(self.texts) if last is None else last) if pattern.fullmatch(self.texts[i])]


def boots(records):
    """The log in pieces that hold no more than one boot each. The port closes at
    a RESET. A multiplexer that is ended with Ctrl-C writes no "close", and the
    next one begins with "open". A soft reset does neither."""
    out, part = [], []

    def flush(closed):
        rx = [x for x in part if x["d"] == "rx"]
        if rx:
            lines = logparse.lines(part)
            cut = bool(rx[-1].get("p"))
            if cut:
                lines = lines[:-1]  # it never got its end
            starts = [i for i, x in enumerate(lines) if NEW_BOOT.search(x.text)]
            cuts = sorted({0, len(lines), *starts})
            for a, b in zip(cuts, cuts[1:]):
                last = b == len(lines)
                out.append(Boot(lines[a:b], part[-1]["m"] if last else lines[b].m, (closed and not cut) or not last))
        part.clear()

    for x in records:
        if x["d"] == "ev" and x["s"].startswith("open"):
            flush(False)
        part.append(x)
        if x["d"] == "ev" and x["s"].startswith("close"):
            flush(True)
    flush(False)
    return out


def load_run(boot):
    """(place of the line, verdict, text) of the start of Load test's worker at
    boot, or None if this boot has none."""
    spawned = [i for i in boot.find(SPAWNED) if boot.texts[i].startswith(WORKER)]
    if not boot.find(SELECTED):
        if not spawned or any(x.startswith("ZenibaOS: launcher: ") for x in boot.texts[:spawned[0]]):
            return None  # not there, or started by hand from the launcher
        return spawned[0], INCONCLUSIVE, "the log does not show how the worker was started"
    if not spawned:
        return 0, INCONCLUSIVE, "the log has no line about the start of the worker"
    at = spawned[0]
    end = next((i for i in range(at + 1, len(boot.texts))
                if LOADED.fullmatch(boot.texts[i]) or boot.texts[i].startswith(WORKER)), None)
    if end is None:
        if any("LOADTEST" in x or JOINED.match(x) for x in boot.texts[at:]):
            return at, INCONCLUSIVE, "a line of the log is not whole. The screen decides"
        seconds = boot.end - boot.lines[at].m
        if not boot.whole:
            return at, INCONCLUSIVE, "NO END: the log was cut after %d s. The screen decides" % seconds
        if seconds >= LOAD_S:
            return at, FAILED, "NO END: neither loaded nor failed in %d s. Do not repeat it" % seconds
        return at, INCONCLUSIVE, ("NO END: the port closed after %d s. Repeat it only if you pressed RESET while the count"
                                  " was still moving. If not, X2 has failed" % seconds)
    text = boot.texts[end]
    if not LOADED.fullmatch(text):
        if text == STOPPED or SPAWNED.fullmatch(text):
            return at, INCONCLUSIVE, "the worker was stopped or started again during the load"
        return at, FAILED, "NOT LOADED: " + text
    if any(JOINED.match(x) for x in boot.texts[at:end]):
        return at, INCONCLUSIVE, "two lines of the log are joined"
    launched = boot.find(LAUNCHED, at, end)
    scans = boot.find(SCANNED, launched[0], end) if launched else []
    if not scans:
        return at, INCONCLUSIVE, ("loaded, and the launcher did not read the drive in that time. Right for run 1, which has"
                                  " no HOME. In any other run HOME came too late: repeat it")
    return at, GOOD, "loaded. Reads of the drive by the launcher in that time: %d" % len(scans)


def formats(boot):
    """The same for each format of the settings volume. The line is printed
    before the format begins, so this says nothing about its end.

    The order is enough, without a time. After a stop by hand in Processes the
    way to the format leads over the launcher, which prints its line again.
    Sleep, a refused disk mode and a refused or other format print lines of
    their own."""
    out = []
    for i in boot.find(ERASES):
        spawned = boot.find(SPAWNED, 0, i)
        at = spawned[-1] if spawned else None
        loaded = boot.find(LOADED, at, i) if spawned else []
        opened = boot.find(SCANNED, 0, i)
        verdict = INCONCLUSIVE
        if not loaded or not boot.texts[at].startswith(WORKER):
            text = "no worker of Load test had loaded in this boot"
        elif not opened or opened[-1] < loaded[-1]:
            text = "the log has no launcher between the load and the format"
        else:
            earlier = [x for x in boot.texts[at + 1:opened[-1]] if x.startswith(WORKER)]
            between = boot.texts[opened[-1] + 1:i]
            other = [x for x in between if x != STOPPED and not HARMLESS.fullmatch(x)]
            if any(JOINED.match(x) for x in boot.texts[at:i]):
                text = "two lines of the log are joined"
            elif earlier:
                text = "the worker had ended before the recovery screen was opened: " + earlier[0]
            elif other:
                text = "something else came between the launcher and the format: " + other[0]
            elif STOPPED not in between:
                verdict, text = FAILED, "the worker was NOT stopped before it"
            else:
                verdict, text = GOOD, "the worker was stopped first. Whether the format finished is not in the log"
        out.append((i, verdict, "format of the settings volume: " + text))
    return out


def judge(records):
    """[(time, verdict, text)] in the order of the log."""
    out = []
    for boot in boots(records):
        run = load_run(boot)
        found = [(run[0], run[1], "start of Load test: " + run[2])] if run else []
        found += formats(boot)
        found += [(i, FAILED, "a crash in the log: " + x) for i, x in enumerate(boot.texts) if CRASH.search(x)][:1]
        out += [(boot.lines[i].t, verdict, text) for i, verdict, text in found]
    return out


def report(records):
    found = judge(records)
    out = ["%s  %-12s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)), verdict, text)
           for t, verdict, text in found]
    return out + ["%d GOOD, %d FAILED, %d INCONCLUSIVE" % tuple(
        sum(x[1] == verdict for x in found) for verdict in (GOOD, FAILED, INCONCLUSIVE))]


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
            print("\n".join(report(logparse.read_log(a.log))))
    except (simbackup.BackupError, simsides.SideError, OSError, RuntimeError, ValueError) as e:
        print("simextra: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Backs a badge's flash up before the comparison (task E21) and puts both
volumes back after it. See docs/emulator-badge-comparison.md.

    simbackup.py save    --serial S --out DIR --go   read the firmware and both volumes, twice
    simbackup.py check   FOLDER --serial S           is this a whole backup of this badge?
    simbackup.py restore FOLDER --serial S --go      write both volumes and read them back

The badge must be in its boot ROM. picotool compares the serial number with
case, and the boot ROM has it in upper case. `restore` writes no firmware.
The files hold the badge's Wi-Fi key: the folder is private.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

# (name, first address, address behind the last), from experiment/storage/layout.py.
PARTS = (
    ("firmware", 0x10000000, 0x10300000),
    ("public", 0x10300000, 0x10F00000),
    ("private", 0x10F00000, 0x10FFE000),
)
VOLUMES = ("public", "private")
SUMS = "before.sha256"


class BackupError(Exception):
    pass


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def serial_of(text):
    if not re.fullmatch(r"[0-9a-fA-F]{16}", text or ""):
        raise BackupError("%r is not the serial number of a badge" % text)
    return text.upper()


class Picotool:
    def __init__(self, serial, program="picotool", run=subprocess.run):
        self.serial, self.program, self._run = serial, program, run

    def __call__(self, *arguments):
        command = [self.program, *arguments, "--ser", self.serial]
        try:
            p = self._run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
        except (OSError, subprocess.SubprocessError) as e:
            raise BackupError("picotool did not run: %s" % e) from None
        if p.returncode:
            raise BackupError("picotool %s failed with code %d: %s"
                              % (arguments[0], p.returncode, (p.stdout + p.stderr).strip()[-400:]))

    def read(self, name, path):
        """Saves a part to a new file of the right size."""
        first, end = next((a, b) for n, a, b in PARTS if n == name)
        if os.path.lexists(path):
            raise BackupError("%s is there already" % path)
        self("save", "-v", "-r", "0x%08x" % first, "0x%08x" % end, path, "-t", "bin")
        size = os.path.getsize(path) if os.path.isfile(path) else -1
        if size != end - first:
            raise BackupError("the %s part has %d bytes and must have %d" % (name, size, end - first))
        return path

    def write(self, name, path):
        self("load", "-v", path, "-t", "bin", "-o", "0x%08x" % next(a for n, a, _ in PARTS if n == name))


def backups(out, serial):
    """The finished backups of a badge in a folder."""
    names = os.listdir(out) if os.path.isdir(out) else []
    return sorted(n for n in names if n.startswith("backup-%s-" % serial))


def save(out, serial, tool, say=print, now=time.localtime):
    """Reads every part twice. The folder gets its name when all is good."""
    serial = serial_of(serial)
    os.makedirs(out, mode=0o700, exist_ok=True)
    there = backups(out, serial)
    if there:
        raise BackupError("%s has a backup of this badge already: %s. A second one could hold what the comparison wrote."
                          " Name another folder if you want one" % (out, ", ".join(there)))
    stamp = time.strftime("%Y%m%d-%H%M%S", now())
    work = tempfile.mkdtemp(prefix="incomplete-%s-" % stamp, dir=out)  # mode 700
    sums = []
    for name, _, _ in PARTS:
        say("reading the %s part twice" % name)
        path = tool.read(name, os.path.join(work, name + ".bin"))
        again = tool.read(name, os.path.join(work, name + ".again"))
        found = digest(path)
        if digest(again) != found:
            raise BackupError("two reads of the %s part differ. Nothing is a backup in %s" % (name, work))
        os.unlink(again)
        os.chmod(path, 0o400)
        sums.append((found, name + ".bin"))
    for name, text in ((SUMS, "".join("%s  %s\n" % x for x in sums)),
                       ("badge.json", json.dumps({"serial": serial, "made": stamp}) + "\n")):
        with open(os.path.join(work, name), "x") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(os.path.join(work, name), 0o400)
    folder = os.path.join(out, "backup-%s-%s" % (serial, stamp))
    os.rename(work, folder)
    check(folder, serial)
    return folder


def check(folder, serial):
    """Raises BackupError unless this is a whole backup of this badge."""
    serial = serial_of(serial)
    try:
        with open(os.path.join(folder, "badge.json")) as f:
            made_of = json.load(f)["serial"]
        with open(os.path.join(folder, SUMS)) as f:
            sums = dict(reversed(line.split()) for line in f)
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise BackupError("%s is no finished backup: %s" % (folder, e)) from None
    if made_of != serial:
        raise BackupError("it is of the badge %s, not of %s" % (made_of, serial))
    if set(sums) != {name + ".bin" for name, _, _ in PARTS}:
        raise BackupError("%s does not name the three parts" % SUMS)
    for name, first, end in PARTS:
        path = os.path.join(folder, name + ".bin")
        if not os.path.isfile(path) or os.path.getsize(path) != end - first:
            raise BackupError("%s.bin is missing or has the wrong size" % name)
        if digest(path) != sums[name + ".bin"]:
            raise BackupError("%s.bin does not match %s" % (name, SUMS))


def restore(folder, serial, tool, say=print):
    """Writes both volumes, reads both back and compares both."""
    check(folder, serial)
    for name in VOLUMES:
        say("writing the %s volume" % name)
        tool.write(name, os.path.join(folder, name + ".bin"))
    wrong = []
    with tempfile.TemporaryDirectory(prefix="readback-", dir=os.path.dirname(os.path.realpath(folder))) as work:
        for name in VOLUMES:
            say("reading the %s volume back" % name)
            back = tool.read(name, os.path.join(work, name + ".bin"))
            if digest(back) != digest(os.path.join(folder, name + ".bin")):
                wrong.append(name)
    if wrong:
        raise BackupError("not restored: the badge's %s differs from the backup. Do not press RESET. Run restore again"
                          % " and ".join(wrong))


def main(argv=None, run=subprocess.run):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("save", "check", "restore"):
        q = sub.add_parser(name)
        q.add_argument("--serial", required=True)
        if name == "save":
            q.add_argument("--out", required=True, help="a folder outside of every Git checkout")
        else:
            q.add_argument("folder")
        if name != "check":
            q.add_argument("--go", action="store_true", help="do it; without this nothing is touched")
    a = p.parse_args(argv)
    try:
        tool = Picotool(serial_of(a.serial), run=run)
        if a.command == "check":
            check(a.folder, a.serial)
            print("good: a whole backup of the badge %s" % tool.serial)
        elif not a.go:
            print("Would %s. Add --go. Nothing was touched." % (
                "read the flash of the badge into %s" % a.out if a.command == "save" else
                "write both volumes of %s to the badge" % a.folder))
        elif a.command == "save":
            print("Backup: %s" % save(a.out, a.serial, tool))
        else:
            restore(a.folder, a.serial, tool)
            print("Both volumes are as before. Now press RESET once.")
    except BackupError as e:
        print("simbackup: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

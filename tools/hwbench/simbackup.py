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
MANIFEST = "manifest.json"


class BackupError(Exception):
    pass


class Damaged(BackupError):
    """A file of the backup is not what the manifest says."""


def in_checkout(path):
    """Is this path inside of a Git checkout, also when it does not exist yet?"""
    real = os.path.realpath(path)
    while real != os.path.dirname(real):
        if os.path.exists(os.path.join(real, ".git")):
            return True
        real = os.path.dirname(real)
    return False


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
    if in_checkout(out):
        raise BackupError("%s is in a Git checkout. The backup holds the badge's Wi-Fi key: name a folder outside" % out)
    os.makedirs(out, mode=0o700, exist_ok=True)
    there = backups(out, serial)
    if there:
        raise BackupError("%s has a backup of this badge already: %s. A second one could hold what the comparison"
                          " wrote. Name another folder if you want one" % (out, ", ".join(there)))
    stamp = time.strftime("%Y%m%d-%H%M%S", now())
    work = tempfile.mkdtemp(prefix="incomplete-%s-" % stamp, dir=out)  # mode 700
    parts = []
    for name, first, end in PARTS:
        say("reading the %s part twice" % name)
        path = tool.read(name, os.path.join(work, name + ".bin"))
        again = tool.read(name, os.path.join(work, name + ".again"))
        found = digest(path)
        if digest(again) != found:
            raise BackupError("two reads of the %s part differ. Nothing is a backup in %s" % (name, work))
        os.unlink(again)
        os.chmod(path, 0o400)
        parts.append({"name": name, "first": first, "end": end, "size": os.path.getsize(path), "sha256": found})
    # One file for all, so that no digest can stand under another serial number.
    with open(os.path.join(work, MANIFEST), "x") as f:
        json.dump({"serial": serial, "made": stamp, "parts": parts}, f, indent=1)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.chmod(os.path.join(work, MANIFEST), 0o400)
    folder = os.path.join(out, "backup-%s-%s" % (serial, stamp))
    os.rename(work, folder)
    check(folder, serial)
    return folder


def check(folder, serial):
    """Raises BackupError unless this is a whole backup of this badge. Returns
    {part: its digest}."""
    serial = serial_of(serial)
    try:
        with open(os.path.join(folder, MANIFEST)) as f:
            manifest = json.load(f)
        made_of = manifest["serial"]
        ranges = [(x["name"], x["first"], x["end"], x["size"]) for x in manifest["parts"]]
        sums = {x["name"]: x["sha256"] for x in manifest["parts"]}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise BackupError("%s is no finished backup: %s" % (folder, e)) from None
    if made_of != serial:
        raise BackupError("it is of the badge %s, not of %s" % (made_of, serial))
    if ranges != [(name, first, end, end - first) for name, first, end in PARTS]:
        raise BackupError("%s does not name the three parts with their ranges and sizes" % MANIFEST)
    for name, first, end in PARTS:
        path = os.path.join(folder, name + ".bin")
        if not os.path.isfile(path) or os.path.getsize(path) != end - first:
            raise Damaged("%s.bin is missing or has the wrong size" % name)
        if digest(path) != sums[name]:
            raise Damaged("%s.bin does not match %s" % (name, MANIFEST))
    return sums


def restore(folder, serial, tool, say=print):
    """Writes both volumes, reads both back and compares both with the digests
    that were checked before the first write."""
    try:
        try:
            _restore(folder, check(folder, serial), tool, say)
        except Damaged:
            raise
        except BackupError:
            check(folder, serial)  # did it fail because of the backup itself?
            raise
    except Damaged as e:
        raise Damaged("the backup is no longer good: %s. Do not restore from it again, and do not press RESET. Keep the"
                      " whole folder with manifest.json and every other copy of it: a copy that passes check can still"
                      " be restored" % e) from None


def _restore(folder, checked, tool, say):
    for name in VOLUMES:
        say("writing the %s volume" % name)
        tool.write(name, os.path.join(folder, name + ".bin"))
    wrong = []
    with tempfile.TemporaryDirectory(prefix="readback-", dir=os.path.dirname(os.path.realpath(folder))) as work:
        for name in VOLUMES:
            say("reading the %s volume back" % name)
            back = tool.read(name, os.path.join(work, name + ".bin"))
            if digest(back) != checked[name]:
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
            print("Both volumes are as before. Now press RESET once, or restore the firmware first.")
    except BackupError as e:
        print("simbackup: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

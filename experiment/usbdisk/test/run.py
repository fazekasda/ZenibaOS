#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs the S05 unix-port fixture and its mutants.

  run.py --upy <unix port with _zeniba_disk> --src <boot modules>
         --fakes <fakes> --voltest <experiment/volumes/test> [--log DIR]

disk_mode.py must print "disk_mode: ok". Each mutant removes one ownership
rule from a copy of the modules and must make it fail; a pattern that does
not occur exactly once is an error, so a refactor cannot retire a mutant.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))

MUTANTS = (
    ("disk boot mounts the public volume", "zeniba_volumes.py",
     [("    if disk_owned():\n        _unmount()\n        _set(RELEASED, DISK_REASON)\n        return public_state()\n", "")]),
    ("format while the host owns the volume", "zeniba_volumes.py",
     [("    if disk_owned():\n        # S05", "    if False:\n        # S05")]),
    ("main.py runs apps in a disk-mode boot", "main.py",
     [("if zeniba_disk.disk_boot():", "if False:")]),
    ("request resets without releasing the volume", "zeniba_disk.py",
     [("    zv.release_public()\n    try:\n        log(", "    try:\n        log(")]),
    ("recovery offers retry and format to a disk-mode boot", "zeniba_recovery.py",
     [("        if choice in (\"r\", \"p\", \"d\") and zv.disk_owned():\n            log(REFUSED)\n        elif",
       "        if False:\n            pass\n        elif"),
      ("    if zv.disk_owned():\n        log(REFUSED)\n        return REFUSED\n", "")]),
    ("enter skips the core 1 check", "zeniba_disk.py",
     [("    if not _core1_idle():", "    if False:")]),
)


def run(a, src):
    cmd = [a.upy, "-X", "heapsize=96M", os.path.join(HERE, "disk_mode.py"), src, a.fakes, a.voltest]
    p = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=1800)
    out = p.stdout + p.stderr
    return p.returncode == 0 and "disk_mode: ok" in out.splitlines(), out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for k in ("upy", "src", "fakes", "voltest"):
        ap.add_argument("--" + k, required=True)
    ap.add_argument("--log")
    a = ap.parse_args()
    for k in ("upy", "src", "fakes", "voltest"):
        setattr(a, k, os.path.abspath(getattr(a, k)))
    if a.log:
        os.makedirs(a.log, exist_ok=True)
    failed = []
    ok, out = run(a, a.src)
    print(out)
    print("%s fixture disk_mode" % ("ok  " if ok else "FAIL"))
    if not ok:
        failed.append("disk_mode")
    for label, fname, edits in MUTANTS:
        work = tempfile.mkdtemp(prefix="s05-mutant-")
        try:
            msrc = os.path.join(work, "src")
            shutil.copytree(a.src, msrc)
            path = os.path.join(msrc, fname)
            with open(path) as f:
                text = f.read()
            for old, new in edits:
                if text.count(old) != 1:
                    print("FAIL mutant %r: pattern found %d times: %r" % (label, text.count(old), old))
                    failed.append("mutant " + label)
                    break
                text = text.replace(old, new)
            else:
                with open(path, "w") as f:
                    f.write(text)
                ok, out = run(a, msrc)
                if a.log:
                    safe = "".join(c if c.isalnum() else "_" for c in label)
                    with open(os.path.join(a.log, "mutant_" + safe + ".log"), "w") as f:
                        f.write(out)
                fails = [l for l in out.splitlines() if l.startswith("FAIL ")]
                print("%s mutant %s: %s" % ("FAIL" if ok else "ok  ", label,
                                            "passed" if ok else "fails (%s)" % (fails[0] if fails else
                                                                                out.strip().splitlines()[-1:])))
                if ok:
                    failed.append("mutant " + label)
        finally:
            shutil.rmtree(work)
    if failed:
        print("FAILED: " + ", ".join(failed))
        sys.exit(1)
    print("s05 disk_mode tests: ok")


main()

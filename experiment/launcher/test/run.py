#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs the U01 shell fixture and its mutants on the pinned unix port.

  run.py --upy <micropython> --src <dir with what the U01 image freezes>
         --fakes <dir with the fakes> --harness <experiment/volumes/test>
         [--log DIR]

<micropython> is the zeniba-shell variant: the FAT and littlefs drivers,
every import routed through the P05 loader (_zltest), the S05
_zeniba_disk with simulated hooks and the Rust supervisor (_zsv). The
fixture must print "shell: ok". Each mutant removes one safeguard from a
copy of zeniba_shell.py and must make the fixture fail with a check that
mentions its reason; a mutant whose pattern is not found exactly once is an
error, so a refactor cannot silently retire it. Exit status 0 only if the
fixture passes and every mutant fails.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = "shell"
MODULE = "zeniba_shell.py"

# label, [(old, new), ...], text a failing check must contain
MUTANTS = (
    ("foreground launched before the worker",
     [("        if wk is not None:\n            self.spawn(wk[2], WORKER_START_MS)\n"
       "        if fg is not None:\n            self.launch_foreground(fg[2])\n",
       "        if fg is not None:\n            self.launch_foreground(fg[2])\n"
       "        if wk is not None:\n            self.spawn(wk[2], WORKER_START_MS)\n")],
     "before the foreground launched"),
    ("Wi-Fi joined before the foreground",
     [("        self.start_saved(sel[\"worker\"], sel[\"foreground\"])\n        self.start_network()\n",
       "        self.start_network()\n        self.start_saved(sel[\"worker\"], sel[\"foreground\"])\n")],
     "after the foreground ran"),
    ("disk-mode boot not checked first",
     [("        if zd is not None and zd.disk_boot():\n", "        if False:\n")],
     "disk screen"),
    ("recovery gesture ignored",
     [("        if held & GESTURE_MASK:\n", "        if False:\n")],
     "recovery with the reason"),
    ("unusable public volume not sent to recovery",
     [("        if zv.needs_recovery():\n            self.log(\"public volume unusable",
       "        if False:\n            self.log(\"public volume unusable")],
     "recovery on screen"),
    ("a failed foreground keeps the display",
     [("                    self.open_launcher(why)\n", "                    pass\n")],
     "the launcher"),
    ("a failed worker stops the boot",
     [("                self.note(\"wk_skipped\", why=wk[1])\n",
       "                self.note(\"wk_skipped\", why=wk[1])\n                return\n")],
     "the clock"),
    ("launches use only the boot registration",
     [("        why = self.register(FG_REF if role == \"foreground\" else WORKER_REF, root, entry)\n",
       "        why = None\n")],
     "extra packages launched"),
    ("registration does not wait out a pending launch",
     [("                if e.args[0] != EBUSY:\n", "                if True:\n")],
     "waits the launch out"),
    ("disk mode requested without stopping the apps",
     [("            zd.request(stop=self.stop_all, log=print)\n",
       "            zd.request(log=print)\n")],
     "both slots free"),
    ("format without stopping the apps",
     [("            if not self.stop_guests():\n                self.note(\"format_refused\")\n",
       "            if False:\n                self.note(\"format_refused\")\n")],
     "stopped before the first format write"),
    ("format with a slot still occupied",
     [("            if not self.stop_guests():\n                self.note(\"format_refused\")\n",
       "            if not self.stop_guests() and False:\n                self.note(\"format_refused\")\n")],
     "format refused"),
    ("disk mode with a slot still occupied",
     [("        if not self.stop_guests():\n            self.reason = \"An app did not stop; USB disk mode",
       "        if not self.stop_guests() and False:\n            self.reason = \"An app did not stop; USB disk mode")],
     "disk mode refused"),
    ("recovery disk mode without the stop",
     [("runtime: the network started at boot is shut down too.\n                return self.disk_request()\n",
       "runtime: the network started at boot is shut down too.\n                return zr.disk_mode(print)\n")],
     "network is shut down before the disk-mode reset"),
    ("incompatible package launched",
     [("            root, entry = p.launch(role)\n        except ValueError as e:\n            why = e.args[0]",
       "            root, entry = p.root, getattr(p, role)\n        except ValueError as e:\n            why = e.args[0]")],
     "eink"),
    ("Home not latched",
     [("            self.z.press_home()\n", "            pass\n")],
     "Home"),
    ("format after one press",
     [("        if self.presses < 3:\n", "        if False:\n")],
     "nothing written"),
    ("a stopped worker's reason is not kept",
     [("                self.worker_note = \"%s %s\" % (self.wk_label, stop_text(reason, detail))\n", "")],
     "reason is kept"),
)


def run(upy, src, fakes, harness):
    cmd = [upy, "-X", "heapsize=96M", os.path.join(HERE, FIXTURE + ".py"), src, fakes, harness]
    p = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=1800)
    out = p.stdout + p.stderr
    return p.returncode == 0 and (FIXTURE + ": ok") in out.splitlines(), out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--upy", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--fakes", required=True)
    ap.add_argument("--harness", required=True)
    ap.add_argument("--log", help="directory for each run's output")
    a = ap.parse_args()
    a.upy, a.src, a.fakes, a.harness = (os.path.abspath(x) for x in (a.upy, a.src, a.fakes, a.harness))
    if a.log:
        a.log = os.path.abspath(a.log)
        os.makedirs(a.log, exist_ok=True)
    failed = []

    def save(name, out):
        if a.log:
            safe = "".join(c if c.isalnum() else "_" for c in name)
            with open(os.path.join(a.log, safe + ".log"), "w") as f:
                f.write(out)

    ok, out = run(a.upy, a.src, a.fakes, a.harness)
    save(FIXTURE, out)
    print(out)
    print("%s fixture %s" % ("ok  " if ok else "FAIL", FIXTURE))
    if not ok:
        failed.append(FIXTURE)
    for label, edits, must in MUTANTS:
        work = tempfile.mkdtemp(prefix="u01-mutant-")
        try:
            msrc = os.path.join(work, "src")
            shutil.copytree(a.src, msrc)
            path = os.path.join(msrc, MODULE)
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
                ok, out = run(a.upy, msrc, a.fakes, a.harness)
                save("mutant " + label, out)
                fails = [line for line in out.splitlines() if line.startswith("FAIL ")]
                if ok:
                    print("FAIL mutant %s: passed" % label)
                    failed.append("mutant " + label)
                elif not any(must in line for line in fails):
                    # It must fail for the reason it was written for.
                    print("FAIL mutant %s: no failing check mentions %r (%s)" % (
                        label, must, fails[:2] or out.strip().splitlines()[-1:]))
                    failed.append("mutant " + label)
                else:
                    print("ok   mutant %s: fails (%s)" % (label, [f for f in fails if must in f][0]))
        finally:
            shutil.rmtree(work)
    print("mutants: %d" % len(MUTANTS))
    if failed:
        print("FAILED: " + ", ".join(failed))
        sys.exit(1)
    print("u01 host tests: ok")


main()

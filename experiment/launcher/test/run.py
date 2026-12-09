#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs a shell fixture and its mutants on the pinned unix port.

  run.py --upy <micropython> --src <dir with what the U01 image freezes>
         --fakes <dir with the fakes> --harness <experiment/volumes/test>
         [--fixture shell] [--mutants mutants] [--log DIR]

<micropython> is the zeniba-shell variant: the FAT and littlefs drivers,
every import routed through the P05 loader (_zltest), the S05
_zeniba_disk with simulated hooks and the Rust supervisor (_zsv).

--fixture is a fixture's module name in this directory, or a path to its
.py file; it must print "<name>: ok". This directory is on MICROPYPATH, so
a fixture elsewhere can import shellkit. --mutants is a Python module name
in this directory or a path to a .py file defining MUTANTS, a tuple of
(label, [(old, new), ...], text a failing check must contain[, file]):
each removes one safeguard from a copy of file in <src> (zeniba_shell.py
by default) and must make the fixture fail with a check that mentions its
reason. A pattern not found exactly once is an error, so a refactor cannot
silently retire a mutant.

Prints "mutants: N passed of M" (a mutant passes when the fixture catches
it) and "<name> host tests: ok". Exit status 0 only if the fixture passes
and every mutant fails it. The temporary paths of <src>, <fakes> and each
mutant's copy are replaced by <src>, <fakes> and <mutant> in the output and
the saved logs, so the logs do not depend on mktemp.
"""
import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE = "zeniba_shell.py"


def resolve(name):
    if name.endswith(".py") or os.sep in name:
        return os.path.abspath(name)
    return os.path.join(HERE, name + ".py")


def load(path):
    spec = importlib.util.spec_from_file_location(os.path.basename(path)[:-3], path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Runner:
    def __init__(self, a):
        self.a = a
        self.fixture = resolve(a.fixture)
        self.name = os.path.basename(self.fixture)[:-3]
        self.subst = [(a.src, "<src>"), (a.fakes, "<fakes>")]

    def clean(self, out, extra=()):
        for path, tag in sorted(list(extra) + self.subst, key=lambda p: -len(p[0])):
            out = out.replace(path, tag)
        return out

    def run(self, src, extra=()):
        a = self.a
        env = dict(os.environ, MICROPYPATH=".frozen:" + HERE)
        cmd = [a.upy, "-X", "heapsize=96M", self.fixture, src, a.fakes, a.harness]
        p = subprocess.run(cmd, cwd=os.path.dirname(self.fixture), capture_output=True, text=True,
                           timeout=1800, env=env)
        out = self.clean(p.stdout + p.stderr, extra)
        return p.returncode == 0 and (self.name + ": ok") in out.splitlines(), out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--upy", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--fakes", required=True)
    ap.add_argument("--harness", required=True)
    ap.add_argument("--fixture", default="shell")
    ap.add_argument("--mutants", default="mutants")
    ap.add_argument("--log", help="directory for each run's output")
    a = ap.parse_args()
    a.upy, a.src, a.fakes, a.harness = (os.path.abspath(x) for x in (a.upy, a.src, a.fakes, a.harness))
    if a.log:
        a.log = os.path.abspath(a.log)
        os.makedirs(a.log, exist_ok=True)
    r = Runner(a)
    mutants = load(resolve(a.mutants)).MUTANTS
    failed = []

    def save(name, out):
        if a.log:
            safe = "".join(c if c.isalnum() else "_" for c in name)
            with open(os.path.join(a.log, safe + ".log"), "w") as f:
                f.write(out)

    ok, out = r.run(a.src)
    save(r.name, out)
    print(out)
    print("%s fixture %s" % ("ok  " if ok else "FAIL", r.name))
    if not ok:
        failed.append(r.name)
    caught = 0
    for m in mutants:
        label, edits, must = m[:3]
        module = m[3] if len(m) > 3 else MODULE
        work = tempfile.mkdtemp(prefix="shell-mutant-")
        try:
            msrc = os.path.join(work, "src")
            shutil.copytree(a.src, msrc)
            path = os.path.join(msrc, module)
            with open(path) as f:
                text = f.read()
            for old, new in edits:
                if text.count(old) != 1:
                    print("FAIL mutant %r: pattern found %d times in %s: %r" % (label, text.count(old), module, old))
                    failed.append("mutant " + label)
                    break
                text = text.replace(old, new)
            else:
                with open(path, "w") as f:
                    f.write(text)
                ok, out = r.run(msrc, [(msrc, "<mutant>")])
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
                    caught += 1
                    print("ok   mutant %s: fails (%s)" % (label, [f for f in fails if must in f][0]))
        finally:
            shutil.rmtree(work)
    print("mutants: %d passed of %d" % (caught, len(mutants)))
    if failed:
        print("FAILED: " + ", ".join(failed))
        sys.exit(1)
    print("%s host tests: ok" % r.name)


main()

#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs a shell fixture and its mutants on the pinned unix port.

  run.py --upy <micropython> --src <dir with what the U01 image freezes>
         --fakes <dir with the fakes> --harness <experiment/volumes/test>
         [--fixture shell] [--mutants mutants] [--log DIR] [--jobs N]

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

--jobs runs that many of them at once, each in its own process on its own
copy of <src>; the results are printed in the order of MUTANTS.

--log keeps the whole output of the fixture and of every mutant that is not
caught as it must be. A caught mutant's log is brief: the cases with a
failing check, those checks (the first BRIEF_FAILS of them) and the last
lines. The rest repeats the fixture's own log, and CI stores every log in a
report of at most 2 MiB (ci/results.sh).
"""
import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE = "zeniba_shell.py"
BRIEF_FAILS = 20  # failing checks kept in a caught mutant's log
BRIEF_TAIL = 3  # last lines kept, for the fixture's own verdict


def brief(label, must, out):
    """The log of a caught mutant: what failed and where, not the passing
    checks that the fixture's own log already holds."""
    lines = out.splitlines()
    keep, case, fails = [], None, 0
    for line in lines:
        if line.startswith("-- "):
            case = line
        elif line.startswith("FAIL ") or line.startswith("Traceback") or line.startswith("  File ") \
                or (keep and keep[-1].startswith("  File ") and not line.startswith(("ok ", "-- "))):
            if line.startswith("FAIL "):
                fails += 1
                if fails > BRIEF_FAILS:
                    continue
            if case is not None:
                keep.append(case)
                case = None
            keep.append(line)
    head = ["mutant %s: caught, %d failing checks; must mention %r." % (label, fails, must),
            "Brief log: the cases that failed and their checks. The passing checks are in the fixture's log."]
    if fails > BRIEF_FAILS:
        keep.append("... %d more failing checks" % (fails - BRIEF_FAILS))
    return "\n".join(head + keep + ["..."] + lines[-BRIEF_TAIL:]) + "\n"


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
    ap.add_argument("--jobs", type=int, default=1, help="fixture and mutant runs at once")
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

    def fixture_run():
        ok, out = r.run(a.src)
        save(r.name, out)
        return ok, "%s\n%s fixture %s" % (out, "ok  " if ok else "FAIL", r.name), r.name

    def mutant_run(label, edits, must, module=MODULE):
        name = "mutant " + label
        work = tempfile.mkdtemp(prefix="shell-mutant-")
        try:
            msrc = os.path.join(work, "src")
            shutil.copytree(a.src, msrc)
            path = os.path.join(msrc, module)
            with open(path) as f:
                text = f.read()
            for old, new in edits:
                if text.count(old) != 1:
                    return False, "FAIL mutant %r: pattern found %d times in %s: %r" % (
                        label, text.count(old), module, old), name
                text = text.replace(old, new)
            with open(path, "w") as f:
                f.write(text)
            ok, out = r.run(msrc, [(msrc, "<mutant>")])
        finally:
            shutil.rmtree(work)
        fails = [line for line in out.splitlines() if line.startswith("FAIL ")]
        if ok:
            save(name, out)
            return False, "FAIL mutant %s: passed" % label, name
        if not any(must in line for line in fails):
            # It must fail for the reason it was written for.
            save(name, out)
            return False, "FAIL mutant %s: no failing check mentions %r (%s)" % (
                label, must, fails[:2] or out.strip().splitlines()[-1:]), name
        save(name, brief(label, must, out))
        return True, "ok   mutant %s: fails (%s)" % (label, [f for f in fails if must in f][0]), name

    caught = 0
    with ThreadPoolExecutor(max(1, a.jobs)) as pool:
        tasks = [pool.submit(fixture_run)] + [pool.submit(mutant_run, *m) for m in mutants]
        for i, task in enumerate(tasks):
            good, report, name = task.result()
            print(report, flush=True)
            if not good:
                failed.append(name)
            elif i > 0:
                caught += 1
    print("mutants: %d passed of %d" % (caught, len(mutants)))
    if failed:
        print("FAILED: " + ", ".join(failed))
        sys.exit(1)
    print("%s host tests: ok" % r.name)


main()

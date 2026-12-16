#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs the native networking host fixtures on their isolated unix port.

  run.py --upy <micropython> [--only NAME ...] [--jobs N]

--upy is the `netnative` port of experiment/unix-ports.nix. Each run gets its
own directory with only harness.py and its fixture, and an environment
without the port's default module directories.

A fixture passes if it exits with status 0 and its last line is
"<name>: ok". Each mutant edits a copy of its fixture and must fail with
the exit status and an output line its table row names. A mutant that passes, or fails in
another way, fails the suite. Exit status 0 only if everything passes.

--jobs runs that many fixtures and mutants at once; the results are printed
in the order of the tables.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
TIMEOUT_S = 60

FIXTURES = ("smoke", "fake")

START = "nf.reset()  # start\n"


def plant(defect):
    """Plants defect `defect` of netfake.h in the fake right after the reset."""
    return [(START, START + "nf.defect(%d)\n" % defect)]


# label, fixture, [(old, new), ...], exit status, text a line of the output
# must contain
MUTANTS = (
    ("broken assertion", "smoke",
     [('== "zeniba-netnative"', '== "another-port"')],
     1, "FAIL runs on the netnative port"),
    ("missing module", "smoke",
     [('importable("struct")', 'importable("zeniba_absent")')],
     1, "FAIL built-in modules import"),
    # Exits with status 0, so only the missing last line gives it away.
    ("fixture stops early", "smoke",
     [('finish("smoke")\n', "")],
     0, "ok   no V1 module zeniba_wifi"),
    # A fake that misbehaves must be caught: each row plants one defect of
    # netfake.h into the C fake itself.
    ("fake clock saturates", "fake", plant(1), 1, "FAIL advance wraps at 2^32"),
    ("fake read loses a byte", "fake", plant(2), 1, "FAIL device reads in order"),
    ("fake write overcounts", "fake", plant(3), 1, "FAIL write into a full ring is partial"),
    # The sanitizers stop these two before the fixture can look.
    ("fake ring overrun", "fake", plant(4), 1, "ERROR: AddressSanitizer: global-buffer-overflow"),
    ("fake undefined shift", "fake", plant(5), 1, "runtime error: shift exponent 32"),
)

# The port is built with AddressSanitizer and UndefinedBehaviorSanitizer.
# MicroPython frees nothing at exit, so leak checks stay off. Any report
# ends the run with status 1.
ENV = {
    "MICROPYPATH": "",
    "ASAN_OPTIONS": "detect_leaks=0:exitcode=1",
    "UBSAN_OPTIONS": "halt_on_error=1:print_stacktrace=1",
}


def run(upy, fixture, edits=()):
    """Runs one fixture. Returns whether it passed, its exit status (None
    after a timeout) and its output."""
    work = tempfile.mkdtemp(prefix="netnative-")
    try:
        shutil.copy(os.path.join(HERE, "harness.py"), work)
        with open(os.path.join(HERE, fixture + ".py")) as f:
            text = f.read()
        for old, new in edits:
            if text.count(old) != 1:
                return False, None, "pattern found %d times: %r\n" % (text.count(old), old)
            text = text.replace(old, new)
        path = os.path.join(work, fixture + ".py")
        with open(path, "w") as f:
            f.write(text)
        try:
            p = subprocess.run([upy, path], cwd=work, env=ENV, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            return False, None, (e.stdout or b"").decode(errors="replace") + "timeout\n"
        out = p.stdout.decode(errors="replace")
        return p.returncode == 0 and out.splitlines()[-1:] == [fixture + ": ok"], p.returncode, out
    finally:
        shutil.rmtree(work)


def fixture_run(upy, name):
    ok, status, out = run(upy, name)
    return ok, "%s%s fixture %s (status %s)" % (out, "ok  " if ok else "FAIL", name, status)


def mutant_run(upy, label, fixture, edits, want_status, want_line):
    passed, status, out = run(upy, fixture, edits)
    if not passed and status == want_status and any(want_line in line for line in out.splitlines()):
        return True, "ok   mutant %s: %s fails (status %s, %r)" % (label, fixture, status, want_line)
    return False, "%sFAIL mutant %s: %s %s (status %s), expected status %s and %r" % (
        out, label, fixture, "passed" if passed else "failed differently", status, want_status, want_line)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--upy", required=True)
    ap.add_argument("--only", nargs="+", choices=FIXTURES, default=FIXTURES)
    ap.add_argument("--jobs", type=int, default=1)
    a = ap.parse_args()
    upy = os.path.abspath(a.upy)
    failed = 0
    with ThreadPoolExecutor(max(1, a.jobs)) as pool:
        tasks = [pool.submit(fixture_run, upy, name) for name in a.only]
        tasks += [pool.submit(mutant_run, upy, *m) for m in MUTANTS if m[1] in a.only]
        for task in tasks:
            ok, report = task.result()
            print(report, flush=True)
            failed += not ok
    if failed:
        print("netnative host tests: FAILED %d of %d runs" % (failed, len(tasks)))
        return 1
    print("netnative host tests: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())

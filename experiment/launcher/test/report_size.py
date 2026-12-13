#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Checks what a host-test derivation stores, before CI stores it.

  report_size.py BUDGET test-log logs/<fixture> [logs/<fixture> ...]

CI keeps each check's text output in one report, and ci/results.sh refuses a
report over 2 MiB. A host-test derivation calls this on its output with a
BUDGET below that, so the room left is known at build time and not found
out at export. It checks:

  * the files add up to at most BUDGET bytes;
  * each logs/<fixture> holds the fixture's whole log, ending in
    "<fixture>: ok";
  * each caught mutant's log is brief (run.py's brief()): it starts with
    "mutant <label>: caught", names a failing check and stays under
    BRIEF_MAX bytes, so a new mutant or page costs little;
  * brief() itself keeps the failing checks and their cases and drops the
    passing ones, on a synthetic log.

Prints the sizes and "report size: ok", or exits 1.
"""
import importlib.util
import os
import sys

BRIEF_MAX = 16 * 1024
CI_MAX = 2 * 1024 * 1024  # max_report_bytes in ci/results.sh


def fail(msg):
    print("FAIL " + msg)
    sys.exit(1)


def load_brief():
    # run.py runs main() on import; take brief() from its source alone.
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run.py")
    with open(path) as f:
        src = f.read()
    start = src.index("BRIEF_FAILS =")
    end = src.index("\ndef resolve(")
    ns = {}
    exec(src[start:end], ns)
    return ns["brief"]


def self_test():
    brief = load_brief()
    out = "\n".join(["-- case one", "ok   passes 1", "ok   passes 2", "-- case two", "ok   passes 3",
                     "FAIL the reason (x)", "ok   passes 4", "Traceback (most recent call last):",
                     "  File \"f.py\", line 3, in <module>", "KeyError: app", "2 checks", "x: FAILED"]
                    + ["-- case %d" % i for i in range(3, 40)] + ["FAIL more %d" % i for i in range(30)])
    b = brief("label", "the reason", out)
    lines = b.splitlines()
    if not lines[0].startswith("mutant label: caught, 31 failing checks"):
        fail("brief(): the first line names the mutant and counts its failing checks (%r)" % lines[0])
    if "-- case two" not in lines or "FAIL the reason (x)" not in lines or "-- case one" in lines:
        fail("brief(): keeps the failing check and its case, drops cases that passed (%r)" % lines[:6])
    if [l for l in lines if l.startswith("ok ")]:
        fail("brief(): drops passing checks")
    if "KeyError: app" not in lines or "  File \"f.py\", line 3, in <module>" not in lines:
        fail("brief(): keeps a traceback (%r)" % lines)
    body = lines[:lines.index("...")]
    if len([l for l in body if l.startswith("FAIL ")]) != 20 or body[-1] != "... 11 more failing checks":
        fail("brief(): at most 20 failing checks, then a count (%r)" % lines[-6:])
    print("ok   brief() keeps failures, their cases and tracebacks, and drops passing checks")


def main():
    if len(sys.argv) < 4:
        fail("usage: report_size.py BUDGET test-log logs/<fixture> ...")
    budget = int(sys.argv[1])
    if not 0 < budget < CI_MAX:
        fail("the budget %d is not below the %d bytes CI stores" % (budget, CI_MAX))
    self_test()
    total = os.path.getsize(sys.argv[2])
    for d in sys.argv[3:]:
        name = os.path.basename(d.rstrip("/"))
        files = sorted(os.listdir(d))
        size = sum(os.path.getsize(os.path.join(d, f)) for f in files)
        total += size
        with open(os.path.join(d, name + ".log")) as f:
            if name + ": ok" not in f.read().splitlines():
                fail("%s: the fixture's whole log, ending in %r" % (d, name + ": ok"))
        mutants = [f for f in files if f.startswith("mutant_")]
        for m in mutants:
            path = os.path.join(d, m)
            with open(path) as f:
                text = f.read()
            if not text.startswith("mutant ") or ": caught," not in text.splitlines()[0]:
                fail("%s: a caught mutant's log is brief (%r)" % (path, text[:80]))
            if "\nFAIL " not in text:
                fail("%s: names the failing check" % path)
            if len(text) > BRIEF_MAX:
                fail("%s: %d bytes, over %d" % (path, len(text), BRIEF_MAX))
        print("ok   %s: %d bytes, the fixture's log and %d brief mutant logs" % (d, size, len(mutants)))
    print("report size: %d bytes of %d (CI stores at most %d)" % (total, budget, CI_MAX))
    if total > budget:
        fail("the report holds %d bytes, over its budget of %d" % (total, budget))
    print("report size: ok")


main()

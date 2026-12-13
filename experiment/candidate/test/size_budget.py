#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Boundary tests for the firmware size budget of the U03 and V1 candidate
audits (docs/size-budget.md).

Loads each audit given with --audit NAME=PATH and checks:

  * the limits: at most 96 KiB of growth over U01, at least 384 KiB free
    in the firmware partition;
  * size_budget() at both boundaries: the limit itself passes, one byte
    past it fails, and the failure message names the measured value and
    the limit; growth of zero or less fails too;
  * main() hands every size_budget() result to expect(), and nothing else
    in the audit compares against GROWTH_MAX or FREE_MIN.

Prints one line per check. Any failed check exits 1.
"""

import argparse
import ast
import importlib.util
import sys

GROWTH = 96 * 1024
FREE = 384 * 1024
failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def load(path):
    spec = importlib.util.spec_from_file_location("audit_%d" % len(sys.modules), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def verdicts(mod, grow, free):
    return [ok for ok, _ in mod.size_budget(grow, free)]


def budget_uses(path):
    """The names that read GROWTH_MAX or FREE_MIN outside size_budget(), and
    whether main() has `for ok, msg in size_budget(...): expect(ok, msg)`."""
    with open(path) as f:
        tree = ast.parse(f.read())
    stray, wired = [], False
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Name) and node.id in ("GROWTH_MAX", "FREE_MIN") and fn.name != "size_budget":
                stray.append("%s in %s()" % (node.id, fn.name))
            if (fn.name == "main" and isinstance(node, ast.For) and isinstance(node.iter, ast.Call)
                    and getattr(node.iter.func, "id", None) == "size_budget" and isinstance(node.target, ast.Tuple)
                    and len(node.body) == 1 and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Call)
                    and getattr(node.body[0].value.func, "id", None) == "expect"):
                call = node.body[0].value
                wired = [getattr(a, "id", None) for a in call.args] == [e.id for e in node.target.elts]
    return stray, wired


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--audit", action="append", required=True, metavar="NAME=PATH",
                   help="an audit.py with size_budget(), and the name to report it under")
    a = p.parse_args()
    for arg in a.audit:
        name, path = arg.split("=", 1)
        mod = load(path)
        check(mod.GROWTH_MAX == GROWTH, "%s: GROWTH_MAX is %d (%d)" % (name, GROWTH, mod.GROWTH_MAX))
        check(mod.FREE_MIN == FREE, "%s: FREE_MIN is %d (%d)" % (name, FREE, mod.FREE_MIN))
        check(verdicts(mod, GROWTH, FREE) == [True, True], "%s: growth %d and %d free pass" % (name, GROWTH, FREE))
        check(verdicts(mod, 1, 2 * 1024 * 1024) == [True, True], "%s: growth 1 and a near-empty partition pass" % name)
        check(verdicts(mod, GROWTH + 1, FREE) == [False, True], "%s: growth %d fails, only the growth check" % (name, GROWTH + 1))
        check(verdicts(mod, GROWTH, FREE - 1) == [True, False], "%s: %d free fails, only the free check" % (name, FREE - 1))
        check(verdicts(mod, GROWTH + 1, FREE - 1) == [False, False], "%s: both past the limit, both fail" % name)
        check(verdicts(mod, 0, FREE)[0] is False and verdicts(mod, -4, FREE)[0] is False,
              "%s: growth of 0 or less fails" % name)
        msgs = [m for _, m in mod.size_budget(GROWTH + 1, FREE - 1)]
        check(str(GROWTH + 1) in msgs[0] and str(GROWTH) in msgs[0], "%s: growth message names %d and the limit (%r)"
              % (name, GROWTH + 1, msgs[0]))
        check(str(FREE - 1) in msgs[1] and str(FREE) in msgs[1], "%s: free message names %d and the limit (%r)"
              % (name, FREE - 1, msgs[1]))
        stray, wired = budget_uses(path)
        check(wired, "%s: main() passes every size_budget() result to expect()" % name)
        check(not stray, "%s: no other check reads the limits (%r)" % (name, stray))
    if failures:
        print("%d check(s) failed" % len(failures), file=sys.stderr)
        sys.exit(1)
    print("size budget: ok")


if __name__ == "__main__":
    main()

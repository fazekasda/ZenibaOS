#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Boundary tests for the size budget of the CTF badge audit
(docs/size-budget.md): the floor of free space only, where the V1 candidate
has a growth limit too.

  size_budget.py <experiment/ctf/audit.py> <experiment/candidate/audit.py>

Prints one line per check. Any failed check exits 1.
"""

import ast
import importlib.util
import sys

GROWTH, FREE = 96 * 1024, 384 * 1024
failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def wired(path):
    """Whether main() has `for ok, msg in size_budget(grow, free, canda.FREE_MIN): expect(ok, msg)`."""
    with open(path) as f:
        tree = ast.parse(f.read())
    want = ast.dump(ast.parse("for ok, msg in size_budget(grow, free, canda.FREE_MIN):\n    expect(ok, msg)").body[0])
    return any(ast.dump(n) == want for fn in tree.body if getattr(fn, "name", None) == "main" for n in ast.walk(fn))


def main():
    ctf, v1 = load("ctf_audit", sys.argv[1]), load("candidate_audit", sys.argv[2])

    def verdicts(grow, free):
        return [ok for ok, _ in ctf.size_budget(grow, free, v1.FREE_MIN)]

    check((v1.GROWTH_MAX, v1.FREE_MIN) == (GROWTH, FREE), "the V1 candidate keeps its limits (%d, %d)" % (GROWTH, FREE))
    for grow in (GROWTH, GROWTH + 1, 2 * GROWTH):
        check(verdicts(grow, FREE) == [True, True], "growth %d and %d free pass" % (grow, FREE))
    check([ok for ok, _ in v1.size_budget(GROWTH + 1, FREE)] == [False, True], "growth %d still fails for V1" % (GROWTH + 1))
    for grow in (1, GROWTH + 1):
        check(verdicts(grow, FREE - 1) == [True, False], "growth %d and %d free fail, only the free check" % (grow, FREE - 1))
    check(verdicts(0, FREE)[0] is False and verdicts(-4, FREE)[0] is False, "growth of 0 or less fails")
    msgs = [m for _, m in ctf.size_budget(GROWTH + 1, FREE - 1, v1.FREE_MIN)]
    check(str(GROWTH + 1) in msgs[0], "the report has the growth (%r)" % msgs[0])
    check(str(FREE - 1) in msgs[1] and str(FREE) in msgs[1], "and the free space with its floor (%r)" % msgs[1])
    check(wired(sys.argv[1]), "main() passes every size_budget() result to expect(), with V1's floor")
    if failures:
        print("%d check(s) failed" % len(failures), file=sys.stderr)
        sys.exit(1)
    print("ctf size budget: ok")


if __name__ == "__main__":
    main()

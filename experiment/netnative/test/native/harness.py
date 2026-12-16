# SPDX-License-Identifier: Apache-2.0
"""Checks for the native networking fixtures, on the unix port.

A fixture calls check() for each assertion and finish() as its last
statement. run.py accepts a run only if it exits with status 0 and its last
line is the one finish() prints.
"""
import sys

_failed = []
_count = 0


def check(cond, name):
    global _count
    _count += 1
    if not cond:
        _failed.append(name)
    print("%s %s" % ("ok  " if cond else "FAIL", name))


def finish(fixture):
    if _failed or not _count:
        print("%s: FAILED %d of %d checks" % (fixture, len(_failed), _count))
        sys.exit(1)
    print("%s: ok" % fixture)

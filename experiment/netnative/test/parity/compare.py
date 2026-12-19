#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N46: compare the native service traces with the V1 traces.

Every difference must be listed in EXPECTED_DIFFS below and in the
"Expected differences from V1" table of experiment/netnative/README.md.
An unlisted difference, a stale listed difference, or a missing trace fails
the check. The check exits 1 on failure and prints `FAIL compare ...`.
"""
import argparse
import json
import sys
from pathlib import Path

# case -> JSON pointer -> (expected V1 value, expected native value, reason).
# The reason names the row in the expected-differences table of
# experiment/netnative/README.md. A different value at a listed path is a
# failure; only these exact values are expected.
EXPECTED_DIFFS = {
    "handover_queue": {
        "/events/2/posts": (1, 2, "handover-retry"),
        "/result/posts_same_generation": (1, 2, "handover-retry"),
        "/counters/posts": (2, 3, "handover-retry"),
        "/counters/accepted": (1, 2, "handover-retry"),
    },
    "clock_sync": {
        "/events/1/peer/0": ("10.0.0.2", "10.0.0.100", "fixture-dns"),
    },
}


def flatten_diff(v1, nat, path=""):
    """Yields (path, v1 value, native value) for every difference."""
    if isinstance(v1, dict) and isinstance(nat, dict):
        for k in sorted(set(v1) | set(nat)):
            p = path + "/" + k
            if k not in v1:
                yield (p, "<missing>", nat[k])
            elif k not in nat:
                yield (p, v1[k], "<missing>")
            else:
                yield from flatten_diff(v1[k], nat[k], p)
        return
    if isinstance(v1, list) and isinstance(nat, list):
        if len(v1) != len(nat):
            yield (path + "/len", len(v1), len(nat))
        for i in range(min(len(v1), len(nat))):
            yield from flatten_diff(v1[i], nat[i], path + "/" + str(i))
        return
    if type(v1) is not type(nat) or v1 != nat:
        yield (path or "/", v1, nat)


def child_paths(node):
    """Yields list-item pointers so a missing item is reported as the item."""
    if isinstance(node, list):
        for i in range(len(node)):
            yield "/" + str(i)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--v1", required=True)
    ap.add_argument("--native", required=True)
    ap.add_argument("--only", action="append", default=[])
    args = ap.parse_args()
    v1dir, natdir = Path(args.v1), Path(args.native)
    cases = sorted(p.stem for p in v1dir.glob("*.json"))
    if args.only:
        cases = [c for c in cases if c in args.only]
        missing_only = [c for c in args.only if c not in cases]
        for c in missing_only:
            print("FAIL compare %s: no V1 fixture" % c)
            return 1
    if not cases:
        print("FAIL compare: no V1 traces")
        return 1
    failures = 0
    for case in cases:
        natfile = natdir / (case + ".json")
        if not natfile.exists():
            print("FAIL compare %s: native trace is missing" % case)
            failures += 1
            continue
        try:
            v1 = json.loads((v1dir / (case + ".json")).read_text())
            nat = json.loads(natfile.read_text())
        except Exception as e:  # noqa: BLE001
            print("FAIL compare %s: %r" % (case, e))
            failures += 1
            continue
        if nat.get("case") != case or v1.get("case") != case:
            print("FAIL compare %s: trace names differ (%r, %r)"
                  % (case, v1.get("case"), nat.get("case")))
            failures += 1
            continue
        actual = list(flatten_diff(v1, nat))
        by_path = {p: (a, b) for p, a, b in actual}
        expect = EXPECTED_DIFFS.get(case, {})
        bad = False
        for path, a, b in actual:
            if path not in expect:
                print("FAIL compare %s: undocumented difference at %s: V1=%r native=%r"
                      % (case, path, a, b))
                failures += 1
                bad = True
            else:
                ev1, enat, reason = expect[path]
                if (type(a) is not type(ev1) or a != ev1 or
                        type(b) is not type(enat) or b != enat):
                    print("FAIL compare %s: expected-difference values changed at %s (%s): "
                          "expected V1=%r native=%r, got V1=%r native=%r"
                          % (case, path, reason, ev1, enat, a, b))
                    failures += 1
                    bad = True
                else:
                    print("note expected difference %s %s (%s): V1=%r native=%r"
                          % (case, path, reason, a, b))
        for path, (_ev1, _enat, reason) in sorted(expect.items()):
            if path not in by_path:
                # An expected difference that is gone makes the table stale.
                print("FAIL compare %s: documented difference at %s (%s) no longer occurs"
                      % (case, path, reason))
                failures += 1
                bad = True
        if not bad:
            print("ok compare %s" % case)
    if failures:
        print("FAIL compare: %d undocumented or stale differences" % failures)
        return 1
    print("parity compare: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())

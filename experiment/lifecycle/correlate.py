#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Correlates a P08 badge log with the P06 fixture's event log.

    python3 experiment/lifecycle/correlate.py --badge p08-run1.log \\
        --fixture p08-good.jsonl [--out merged.txt]

Reads the "P08 TL" timeline of the badge's console capture, judges the
replace scenario with the same checks the badge runs
(zeniba_p08_trace.evaluate_replacement), and matches the run's request IDs
against the fixture log: one request per ID, no repeat, the server's digest
equal to the worker's, the owned scenario's transfer never completed, and
the server's pause spanning the replacement and the handled press for every
clock offset that causality allows (zeniba_p08_trace.correlate). It also
requires the badge's own verdict to be RESULT PASS. It prints one merged
timeline on the badge's clock, with the server's events shifted by the
upper bound of that offset. Exit status 0 when every check passes, 1
otherwise, 2 for unusable input.
"""

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import zeniba_p08_trace as tr  # noqa: E402

SCENARIO = re.compile(r"P08 +-?\d+ ms SCENARIO (\S+)")
MANIFEST = re.compile(r"P08 +-?\d+ ms MANIFEST size=(\d+) sha256=([0-9a-f]{64})")
OWNED = "owned"
RESULT = re.compile(r"P08 +-?\d+ ms (RESULT .*)$")


def split(lines):
    """Timeline events per scenario, the manifest and the badge's verdict."""
    scenarios = {}
    current = None
    manifest = None
    verdict = None
    for line in lines:
        m = SCENARIO.search(line)
        if m:
            current = m.group(1)
            scenarios.setdefault(current, [])
            continue
        m = MANIFEST.search(line)
        if m:
            manifest = (int(m.group(1)), m.group(2))
        m = RESULT.search(line)
        if m:
            verdict = m.group(1)
        ev = tr.parse(line)
        if ev is not None and current is not None:
            scenarios[current].append(ev)
    return scenarios, manifest, verdict


def requests(scenarios):
    out = {}
    for name, events in scenarios.items():
        for ev in events:
            if ev[1] == tr.OPEN:
                out[name] = ev[2].get("request")
                break
    return out


def analyse(badge_lines, server_events):
    """Returns (checks, merged lines)."""
    scenarios, manifest, verdict = split(badge_lines)
    checks = []
    merged = []
    if verdict is not None:
        merged.append("badge %s" % verdict)
    checks.append(("badge-result", verdict is not None and verdict.startswith("RESULT PASS "),
                   verdict or "no RESULT line"))
    rq = requests(scenarios)
    if "replace" in scenarios and manifest is not None and "replace" in rq:
        expect = {"size": manifest[0], "digest": manifest[1], "request": rq["replace"]}
        checks += tr.evaluate_replacement(scenarios["replace"], "replace", expect)
    else:
        checks.append(("replace-present", False, "scenario=%s manifest=%s" % ("replace" in scenarios, manifest)))
    offset = None
    for name, request in sorted(rq.items()):
        # The owned scenario stops its worker mid-transfer on purpose.
        sub, off = tr.correlate(scenarios[name], server_events, request, complete=name != OWNED)
        checks += [("%s-%s" % (name, n), ok, d) for n, ok, d in sub]
        if name == "replace":
            offset = off
    if offset is not None and "replace" in scenarios:
        rows = [(t, "badge  %-16s %s" % (n, " ".join("%s=%s" % kv for kv in sorted(f.items()))))
                for t, n, f in scenarios["replace"]]
        rid = rq["replace"]
        for e in server_events:
            if e.get("request_id") == rid:
                extra = " ".join("%s=%s" % (k, e[k]) for k in ("count", "bytes", "ms", "sha256") if k in e)
                rows.append((e["t_ms"] * 1000 + offset, "server %-16s %s" % (e["event"], extra)))
        rows.sort(key=lambda r: r[0])
        merged += ["%12.3f ms  %s" % (t / 1000.0, text) for t, text in rows]
    # Requests the badge never logged an open for must not appear either:
    # the server sees exactly the IDs of this run, once each.
    prefix = None
    for request in rq.values():
        prefix = request.rsplit("-", 1)[0]
        break
    if prefix is not None:
        seen = {}
        for e in server_events:
            rid = e.get("request_id", "")
            if e.get("event") == "request" and rid.startswith(prefix + "-"):
                seen[rid] = seen.get(rid, 0) + 1
        unknown = sorted(r for r in seen if r not in rq.values())
        checks.append(("run-requests-known", not unknown, "unknown=%s" % unknown))
        checks.append(("run-requests-once", all(n == 1 for n in seen.values()), "%s" % sorted(seen.items())))
    return checks, merged


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--badge", required=True, help="console capture of the P08 run")
    p.add_argument("--fixture", required=True, action="append", help="fixture JSON-lines log (repeatable)")
    p.add_argument("--out", help="write the merged timeline here as well")
    a = p.parse_args(argv)
    try:
        with open(a.badge, errors="replace") as f:
            badge = f.read().splitlines()
        server = []
        for path in a.fixture:
            with open(path) as f:
                server += [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError) as e:
        print("correlate: %s" % e, file=sys.stderr)
        return 2
    checks, merged = analyse(badge, server)
    for line in merged:
        print(line)
    for name, ok, detail in checks:
        print("%s %s %s" % ("PASS" if ok else "FAIL", name, detail))
    failed = [n for n, ok, _ in checks if not ok]
    print("CORRELATE %s %d/%d" % ("PASS" if not failed else "FAIL", len(checks) - len(failed), len(checks)))
    if a.out:
        with open(a.out, "w") as f:
            f.write("\n".join(merged + ["%s %s %s" % ("PASS" if ok else "FAIL", n, d) for n, ok, d in checks]) + "\n")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())

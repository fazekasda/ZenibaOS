#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Correlates one P08 badge run with the P06 fixture's event log.

    python3 experiment/lifecycle/correlate.py --badge p08-run1.log \\
        --fixture p08-good.jsonl [--out merged.txt]

The tool fails closed. It passes a run only when the evidence describes
exactly one complete run of the expected image and nothing contradicts it:

- The capture holds one run, from its BEGIN line to its END line with the
  same run ID, and no P08 output outside them. The image version is the P08
  candidate's.
- The run has every scenario (replace, raise, owned, badboot, home) once, in
  order, every expected badge check exactly once and passing, no skipped
  check, a RESULT PASS that counts them, and its RADIO, MEM and LIMIT lines.
- Every timeline event is well formed (zeniba_p08_trace.SCHEMA). The
  foregrounds, workers, generations, tokens, operation handles and request
  IDs of each scenario fit together, and every press is physical. The
  records system code writes (launches, notices, worker starts, counts) are
  exactly the sequence the firmware produces, with the foreground each
  scenario leaves carried into the next (lifecycle_script).
- The fixture records of the run's requests all come from one fixture
  session that served the good certificate. Their times rise in file order.
  Each request arrived once with count 1 and the parameters the badge asked
  for, wrote one first chunk, paused once and ended once: `complete` with
  the manifest's size and digest for replace and raise, `aborted` short of
  the body for owned.
- One clock maps fixture time onto badge time for all three transfers at
  once: rising at a rate within 100 ppm of 1 and meeting every causal
  constraint at the fixture instant where it holds. On every such clock the
  fixture's pause spans the replacement and the handled press.

It prints one merged timeline on the badge's clock, with the fixture's
records at the latest badge time any such clock allows, then one line per
check. Exit status 0 when every check passes, 1 otherwise, 2 for unusable
input.
"""

import argparse
import json
import os
import re
import sys
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import zeniba_p08_trace as tr  # noqa: E402

# The candidate's MICROPY_GIT_TAG (experiment/lifecycle/default.nix), the
# first word of os.uname().version on the badge.
EXPECTED_VERSION = "bw-1.29.0-gc-zenibaos-p08"
SCENARIOS = ("replace", "raise", "owned", "badboot", "home")
SEED = "zenibaos"
# Scenario -> (request name, terminal fixture event, RUN field of its pause,
# RUN field of its chunk interval).
TRANSFERS = {
    "replace": ("main", "complete", "pause_ms", "interval_ms"),
    "raise": ("raise", "complete", "control_pause_ms", "interval_ms"),
    "owned": ("owned", "aborted", "owned_pause_ms", "owned_interval_ms"),
}
# Clock assumptions (docs/lifecycle-gate.md, "One clock"). Causality bounds
# the badge time of each fixture event (Trajectory). Every constraint is
# widened by exactly what these three constants allow and by nothing else:
# - The fixture stamps `first_chunk` and `complete` up to TOLERANCE_US after
#   the write they report. Only upper bounds come from such writes.
# - The fixture rounds t_ms to 0.1 ms: each stamp is within ROUND_US of the
#   true time.
# - The two crystals run at rates within DRIFT_PPM of each other.
TOLERANCE_US = 5000
ROUND_US = 50
DRIFT_PPM = 100
# A fixture difference of two rounded t_ms stamps is within this of the
# true one.
ROUND_PAIR_MS = 0.1
# The PCF85063A and the always-on timer must hold a time TLS accepts.
MIN_UTC_YEAR = 2025
FIXTURE_ROOT = re.compile(r"/p08-[0-9a-f]{8}$")

# Badge checks a passing run reports, per scenario, and for the whole run.
RUN_CHECKS = ("board-init", "worker-loop-started", "join", "manifest", "fixture-removed", "adapter-clean", "collections-clean",
              "ops-table-never-full", "net-clean", "display-ok")
SCENARIO_CHECKS = {
    "replace": tuple("replace-" + n for n in tr.REPLACE_CHECKS)
    + ("replace-worker-occupant", "replace-old-fg-replaced", "replace-released"),
    "raise": ("raise-reaches-supervisor", "raise-during-download", "raise-worker-completes", "raise-one-request",
              "raise-next-foreground"),
    "owned": ("owned-transfer-running", "owned-child-stopped", "owned-socket-released", "owned-handles-released",
              "owned-late-completion-detached", "owned-late-post-stale", "owned-slot-reclaimed",
              "owned-one-request"),
    "badboot": ("badboot-start-failed", "badboot-clock-runs", "badboot-slot-reclaimed"),
    "home": ("home-queue-full", "home-taken", "home-latched-during-callback", "home-preempts-queue",
             "home-stop-on-home", "home-garbage"),
}
# Metric lines: (prefix, fields that must be non-negative integers).
METRICS = {
    "RADIO service": ("polls", "gap_us_max", "gap_active_us_max", "gaps_over_20ms", "gaps_over_50ms",
                      "gaps_over_100ms", "poll_us_max", "join_ms"),
    "RADIO dispatch": ("callback0_us_max", "callback1_us_max", "gc_stopped0_us_max", "gc_stopped1_us_max"),
    "MEM sram": ("power_on_run", "samples", "sample_ms", "static", "malloc_live_begin", "malloc_live_max",
                 "malloc_live_end", "arena_begin", "arena_end", "arena_max_since_power_on", "heap_region",
                 "stack0_watermark"),
    "MEM psram": ("size", "samples", "gc_heap", "gc_used_begin", "gc_used_max", "gc_used_end",
                  "gc_used_after_collect", "runtime_gc_used_max", "stack1_watermark"),
}
LIMITS = ("radio-gap", "association")

LOG = re.compile(r"P08 +-?\d+ ms (.*?)\s*$")
KV = re.compile(r"([a-z_0-9]+)=(\S+)")


def _fields(text):
    return dict((k, tr._value(v) if k not in tr.TEXT_FIELDS else v) for k, v in KV.findall(text))


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _us(rec):
    return round(rec["t_ms"] * 1000)


def read_capture(lines):
    """The P08 records of a console capture in order: ("log", text) for
    "P08 <ms> ms <text>" lines and ("tl", event) for timeline lines."""
    out = []
    for line in lines:
        ev = tr.parse(line)
        if ev is not None:
            out.append(("tl", ev))
            continue
        m = LOG.search(line)
        if m:
            out.append(("log", m.group(1)))
    return out


def logs(records, prefix):
    return [text for kind, text in records if kind == "log" and (text == prefix or text.startswith(prefix + " "))]


class Checks:
    def __init__(self):
        self.items = []

    def add(self, name, ok, detail=""):
        self.items.append((name, bool(ok), detail))
        return bool(ok)


def bound(records):
    """(run ID, the records between BEGIN and END, detail) or (None, None,
    detail) unless the capture holds exactly one bounded run."""
    begins = [i for i, (k, t) in enumerate(records) if k == "log" and t.startswith("BEGIN ")]
    ends = [i for i, (k, t) in enumerate(records) if k == "log" and t.startswith("END ")]
    detail = "begin=%d end=%d records=%d" % (len(begins), len(ends), len(records))
    if len(begins) != 1 or len(ends) != 1:
        return None, None, detail
    b, e = begins[0], ends[0]
    run = _fields(records[b][1]).get("run")
    end_run = _fields(records[e][1]).get("run")
    detail += " run=%s end_run=%s first=%d last=%d" % (run, end_run, b, e)
    if b != 0 or e != len(records) - 1 or not isinstance(run, str) or run != end_run:
        return None, None, detail
    return run, records[b:e + 1], detail


def badge_structure(c, run, records, scenarios, version):
    """Identity, configuration, scenario order, check lines, verdict and
    metrics of the run. Returns (config, manifest, events per scenario)."""
    begin = _fields(records[0][1])
    text = records[0][1]
    ver = text.split(" version=", 1)[1].split() if " version=" in text else []
    images = logs(records, "IMAGE")
    c.add("image-identity", ver[:1] == [version] and _num(begin.get("power_on_run")) and begin["power_on_run"] >= 1
          and len(images) == 1 and images[0].endswith("version=" + " ".join(ver)),
          "version=%s want=%s power_on_run=%s image_lines=%d" % (" ".join(ver) or None, version,
                                                                 begin.get("power_on_run"), len(images)))
    runs = logs(records, "RUN")
    cfg = _fields(runs[0]) if len(runs) == 1 else {}
    keys = ("size", "pause_ms", "control_pause_ms", "owned_pause_ms", "interval_ms", "owned_interval_ms", "port")
    c.add("run-config", len(runs) == 1 and cfg.get("id") == run and all(_num(cfg.get(k)) and cfg[k] > 0 for k in keys)
          and cfg.get("synthetic") == 0,
          "lines=%d %s" % (len(runs), " ".join("%s=%s" % (k, cfg.get(k)) for k in ("id",) + keys + ("synthetic",))))
    mans = logs(records, "MANIFEST")
    man = _fields(mans[0]) if len(mans) == 1 else {}
    c.add("manifest-line", len(mans) == 1 and man.get("size") == cfg.get("size") and tr._is_hex(man.get("sha256"), 64),
          "lines=%d size=%s sha256=%s" % (len(mans), man.get("size"), man.get("sha256")))

    # Scenario order, and timeline events only inside a scenario.
    per = {}
    order = []
    outside = 0
    current = None
    for kind, item in records:
        if kind == "log" and item.startswith("SCENARIO "):
            current = item.split()[1]
            order.append(current)
            per.setdefault(current, [])
        elif kind == "tl":
            if current is None:
                outside += 1
            else:
                per[current].append(item)
    c.add("badge-scenarios", tuple(order) == tuple(scenarios) and outside == 0,
          "order=%s want=%s outside=%d" % (",".join(order), ",".join(scenarios), outside))
    every = [ev for evs in per.values() for ev in evs]
    bad = tr.invalid(every)
    c.add("timeline-typed", not bad, " ".join(bad[:8]))
    presses = [ev for ev in every if ev[1] in (tr.PRESS, tr.HOME_PRESS)]
    c.add("input-physical-all", presses and all(ev[2].get("synthetic") == 0 for ev in presses),
          "presses=%d synthetic=%d" % (len(presses), sum(1 for ev in presses if ev[2].get("synthetic") != 0)))

    # Check lines: every expected check once, passing, nothing else.
    lines = logs(records, "CHECK")
    seen = {}
    odd = []
    for line in lines:
        words = line.split()
        if len(words) < 3 or words[1] not in ("PASS", "FAIL", "SKIP"):
            odd.append(line[:40])
            continue
        seen.setdefault(words[2], []).append(words[1])
    want = set(RUN_CHECKS)
    for s in scenarios:
        want.update(SCENARIO_CHECKS[s])
    missing = sorted(want - set(seen))
    extra = sorted(set(seen) - want)
    twice = sorted(n for n, v in seen.items() if len(v) > 1)
    notpass = sorted(n for n, v in seen.items() if v != ["PASS"])
    c.add("badge-checks", not (missing or extra or twice or notpass or odd),
          "checks=%d missing=%s extra=%s repeated=%s not_pass=%s malformed=%d"
          % (len(lines), missing[:6], extra[:6], twice[:6], notpass[:6], len(odd)))
    results = logs(records, "RESULT")
    m = re.match(r"RESULT PASS (\d+)/(\d+) checks passed$", results[0]) if len(results) == 1 else None
    c.add("badge-result", m is not None and int(m.group(1)) == int(m.group(2)) == len(lines),
          "%s lines=%d checks=%d" % (results[0] if len(results) == 1 else "no single RESULT line", len(results),
                                     len(lines)))

    # Metrics of this run, typed, and the stated limits.
    problems = []
    metric = {}
    for prefix, keys in METRICS.items():
        found = logs(records, prefix)
        if len(found) != 1:
            problems.append("%s:%d" % (prefix.replace(" ", "_"), len(found)))
            continue
        f = _fields(found[0])
        metric[prefix] = f
        problems += ["%s.%s=%s" % (prefix.split()[1], k, f.get(k)) for k in keys
                     if not (isinstance(f.get(k), int) and f[k] >= 0)]
    if metric.get("MEM sram", {}).get("power_on_run") != begin.get("power_on_run"):
        problems.append("power_on_run")
    for name in ("RADIO service", "MEM sram", "MEM psram"):
        key = "polls" if name == "RADIO service" else "samples"
        if not metric.get(name, {}).get(key):
            problems.append("%s.%s=0" % (name.split()[1], key))
    for limit in LIMITS:
        if len(logs(records, "LIMIT " + limit)) != 1:
            problems.append("LIMIT_" + limit)
    if len(logs(records, "CLEANUP")) != 1:
        problems.append("CLEANUP")
    c.add("run-metrics", not problems, " ".join(problems[:8]))
    board_records(c, records)
    cleanup_records(c, records)
    return cfg, man, per


def board_records(c, records):
    """The board came up: both init statuses 0, the PCF85063A readable and
    set, the always-on timer holding a time TLS accepts, and frames
    presented. Read from the BOARD and CLOCK lines themselves, not from the
    badge's board-init and display-ok summaries."""
    inits = logs(records, "BOARD init")
    clocks = logs(records, "CLOCK always-on timer")
    frames = [_fields(t) for t in logs(records, "BOARD") if t.startswith("BOARD frames=")]
    b = _fields(inits[0]) if len(inits) == 1 else {}
    k = clocks[0].split() if len(clocks) == 1 else []
    kf = _fields(clocks[0]) if len(clocks) == 1 else {}
    ok = (len(inits) == 1 and b.get("rtc") == 0 and b.get("display") == 0 and b.get("status") == 0
          and re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$", str(b.get("rtc_now", ""))) is not None
          and int(str(b.get("rtc_now", "0"))[:4] or 0) >= MIN_UTC_YEAR
          and len(clocks) == 1 and len(k) >= 4 and k[3] in ("kept", "copied-from-pcf85063a")
          and _num(kf.get("utc_year")) and kf["utc_year"] >= MIN_UTC_YEAR
          and len(frames) == 1 and _num(frames[0].get("frames")) and frames[0]["frames"] > 0)
    c.add("board-record", ok, "init_lines=%d rtc=%s display=%s status=%s rtc_now=%s clock=%s utc_year=%s frames=%s"
          % (len(inits), b.get("rtc"), b.get("display"), b.get("status"), b.get("rtc_now"),
             k[3] if len(k) >= 4 else None, kf.get("utc_year"), frames[0].get("frames") if len(frames) == 1 else None))


def cleanup_records(c, records):
    """The run wrote its packages under one fresh /p08-<8 hex> directory and
    removed it: one SETUP line naming the root, one CLEANUP line naming the
    same root with nothing left."""
    setups = [t for t in logs(records, "SETUP") if t.startswith("SETUP wrote ")]
    refused = [t for t in logs(records, "SETUP") if t.startswith("SETUP refused")]
    cleanups = logs(records, "CLEANUP")
    m = re.match(r"SETUP wrote [1-9]\d* package files under (\S+)$", setups[0]) if len(setups) == 1 else None
    root = m.group(1) if m else None
    want = "CLEANUP removed the fixture under %s" % root
    ok = (root is not None and FIXTURE_ROOT.match(root) is not None and not refused and len(cleanups) == 1
          and cleanups[0] == want)
    c.add("cleanup-record", ok, "setup_lines=%d refused=%d root=%s cleanup=%s" % (
        len(setups), len(refused), root, cleanups[0] if len(cleanups) == 1 else "%d lines" % len(cleanups)))


def _one(evs, name, **match):
    found = tr.select(evs, name, **match)
    return found[0] if len(found) == 1 else None


def _stops(evs, slot, gen):
    return [e for e in tr.select(evs, tr.NOTICE, kind="stopped", slot=slot) if e[2]["gen"] == gen]


def scenario_identity(c, name, evs, request, size, digest):
    """Every causal record of one scenario is there, once, in the order the
    badge's system loop produces it, and the generations, tokens, operation
    handles and request IDs fit together. The replace scenario has its own,
    fuller checks in zeniba_p08_trace.evaluate_replacement.

    The runtime's other notices (instances starting, the previous
    scenario's foreground stopped as replaced by this one's first launch,
    the worker stopped at the scenario's end) are not this check's
    business; scenario_lifecycle requires each of them exactly where the
    firmware writes it. A stop of an instance this scenario relies on,
    before it is done with it, fails here too."""
    problems = []

    def need(ok, what):
        if not ok:
            problems.append(what)

    t = lambda e: e[0]  # noqa: E731
    counts = tr.select(evs, tr.SERVER_COUNT)
    if name in ("raise", "owned"):
        first_app = "raiser" if name == "raise" else "owner"
        fg = _one(evs, tr.FG_STARTED, app=first_app)
        nxt = _one(evs, tr.FG_STARTED, app="clock")
        ws = _one(evs, tr.WORKER_STARTED)
        op = _one(evs, tr.OPEN)
        fb = _one(evs, tr.FIRST_BYTES)
        count = counts[0] if len(counts) == 1 else None
        need(fg and nxt and ws and op and fb and count, "events")
        if problems:
            return c.add("%s-identity" % name, False, " ".join(problems))
        need(nxt[2]["gen"] > fg[2]["gen"] and t(nxt) > t(fg), "next-foreground")
        ident = (ws[2]["gen"], ws[2]["token"])
        worker = [e for e in evs if e[1] in (tr.OPEN, tr.FIRST_BYTES, tr.FINAL_BYTES, tr.DIGEST)]
        need(all((e[2]["gen"], e[2]["token"]) == ident for e in worker), "worker-token")
        need(op[2]["request"] == request, "request")
        need(t(fg) <= t(ws) <= t(op) <= t(fb), "worker-order")
        need(count[2]["request"] == request and count[2]["count"] == 1, "server-count")
        fg_stops = _stops(evs, 0, fg[2]["gen"])
        if name == "raise":
            stop = fg_stops[0] if len(fg_stops) == 1 else None
            fin = _one(evs, tr.FINAL_BYTES)
            dig = _one(evs, tr.DIGEST)
            need(stop is not None and stop[2]["reason"] == "raised", "raised-notice")
            need(fin is not None and dig is not None and fin[2]["code"] == 0 and fin[2]["bytes"] == size
                 and dig[2]["sha"] == digest and dig[2]["ok"] == 1 and dig[2]["header_ok"] == 1, "completed")
            need(not tr.select(evs, tr.REPLACE), "no-replace")
            if stop is not None and fin is not None and dig is not None:
                need(t(fb) <= t(stop) <= t(fin) and t(nxt) >= t(stop), "raise-during-download")
                # The worker's digest follows its final bytes, the badge
                # asks the fixture for its count after that, and only then
                # starts the next foreground.
                need(t(fin) <= t(dig), "digest-after-final")
                need(t(dig) <= t(count) <= t(nxt), "clock-after-count")
                need(not [e for e in _stops(evs, 1, ws[2]["gen"]) if t(e) < t(nxt)], "worker-kept")
        else:
            rep = _one(evs, tr.REPLACE)
            child_stops = _stops(evs, 1, ws[2]["gen"])
            stop = child_stops[0] if len(child_stops) == 1 else None
            owner_stop = fg_stops[0] if len(fg_stops) == 1 else None
            new = _one(evs, tr.WORKER_RECLAIMED)
            need(rep is not None and rep[2]["from_gen"] == fg[2]["gen"] and rep[2]["app"] == "clock"
                 and t(fb) < t(rep) <= t(nxt), "replace")
            # The owner stopped as replaced after system code replaced it
            # and before the next foreground ran.
            need(owner_stop is not None and owner_stop[2]["reason"] == "replaced" and rep is not None
                 and t(rep) <= t(owner_stop) <= t(nxt), "owner-replaced")
            need(stop is not None and stop[2]["reason"] == "owner-stopped", "owner-stopped")
            # The child stopped while its download was running: after its
            # first bytes and the replacement of its owner, and before
            # anything reused its slot.
            need(stop is not None and rep is not None and t(fb) < t(rep) <= t(stop), "stopped-mid-transfer")
            need(not tr.select(evs, tr.FINAL_BYTES) and not tr.select(evs, tr.DIGEST), "no-final-bytes")
            need(new is not None and stop is not None and new[2]["gen"] > ws[2]["gen"] and t(new) > t(stop),
                 "slot-reclaimed")
            # The badge asks for the server's count after the reclaim.
            need(new is not None and t(new) <= t(count), "count-after-reclaim")
    elif name == "badboot":
        failed = [e for e in tr.select(evs, tr.NOTICE, kind="stopped", slot=1) if e[2]["reason"] == "start-failed"]
        new = _one(evs, tr.WORKER_RECLAIMED)
        need(len(failed) == 1 and new is not None and new[2]["gen"] > failed[0][2]["gen"]
             and t(new) > t(failed[0]), "start-failed-then-reclaimed")
        # Nothing else stopped in the worker slot before the reclaim.
        need(new is not None and not [e for e in tr.select(evs, tr.NOTICE, kind="stopped", slot=1)
                                      if t(e) <= t(new) and e not in failed], "worker-slot-quiet")
        # The foreground kept running: nothing in this scenario stopped,
        # replaced or started one.
        need(not tr.select(evs, tr.NOTICE, slot=0) and not tr.select(evs, tr.FG_STARTED)
             and not tr.select(evs, tr.REPLACE), "foreground-untouched")
        need(not counts, "no-server-count")
    elif name == "home":
        long_fg = _one(evs, tr.FG_STARTED, app="long")
        taken = tr.select(evs, tr.HOME_TAKEN)
        presses = tr.select(evs, tr.HOME_PRESS)
        need(long_fg is not None and len(taken) == 1 and taken[0][2]["gen"] == long_fg[2]["gen"]
             and t(long_fg) <= t(taken[0]), "taken-gen")
        need(presses and all(p[2]["synthetic"] == 0 for p in presses) and taken and long_fg is not None
             and t(long_fg) <= t(presses[0]) <= t(taken[0]), "physical-home")
        # Stop on Home: the held foreground is stopped as replaced after Home
        # took it, and a newer clock starts after that.
        if long_fg is not None and len(taken) == 1:
            stops = _stops(evs, 0, long_fg[2]["gen"])
            stop = stops[0] if len(stops) == 1 else None
            nxt = [e for e in tr.select(evs, tr.FG_STARTED, app="clock") if e[2]["gen"] > long_fg[2]["gen"]]
            need(stop is not None and stop[2]["reason"] == "replaced" and t(taken[0]) <= t(stop), "held-stopped")
            need(len(nxt) == 1 and stop is not None and t(stop) <= t(nxt[0]), "replacement-started")
        need(not counts, "no-server-count")
    return c.add("%s-identity" % name, not problems, " ".join(problems) or "ok")


# ---- the lifecycle script ----
#
# System code on core 0 records these events with the time it records them
# (zeniba_p08.Experiment.tl without t_us), in the order zeniba_p08.py runs:
# its scenario code, the notices the supervisor queues (firmware/src/
# supervisor/mod.rs) and the progress watch() sees. A passing run has
# exactly the script below for each of them, in file order with times that
# never fall. The worker's own events (open, first_bytes, final_bytes), the
# presses and input_handled carry the guests' earlier timestamps and are
# checked elsewhere.
SCRIPTED = (tr.LINK_UP, tr.LINK_CHECK, tr.WORKER_STARTED, tr.WORKER_RECLAIMED, tr.REPLACE, tr.FG_STARTED,
            tr.FG_FAILED, tr.NOTICE, tr.SERVER_COUNT, tr.DIGEST, tr.HOME_TAKEN)


class _Sym:
    """A generation the script names: "f" symbols are foreground
    generations, "w" worker ones. A symbol binds to the first value it
    matches and two symbols of one slot never share a value."""

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return self.name


ANY = object()


def _step(key, name, after=(), **fields):
    return (key, name, tuple(after), fields)


def _started(key, slot, sym, after):
    return _step(key, tr.NOTICE, after, kind="started", slot=slot, gen=sym, reason="-", cls=0, line=0)


def _stopped(key, slot, sym, reason, after):
    # The supervisor puts an exception's class and line only into raised
    # and start-failed notices (firmware/src/runtime.rs); the P08 apps raise
    # ValueError, class 6.
    if reason in ("raised", "start-failed"):
        return _step(key, tr.NOTICE, after, kind="stopped", slot=slot, gen=sym, reason=reason, cls=6, line=ANY)
    return _step(key, tr.NOTICE, after, kind="stopped", slot=slot, gen=sym, reason=reason, cls=0, line=0)


def _launch(prefix, sym, app, after, incoming):
    """launch_fg(): the incoming foreground, if any, stopped as replaced,
    the new one's started notice, then fg_started. Returns the steps and
    the key of fg_started."""
    steps = []
    if incoming is not None:
        steps.append(_stopped(prefix + "stop-incoming", 0, incoming, "replaced", after))
        after = (prefix + "stop-incoming",)
    steps.append(_started(prefix + "started-" + app, 0, sym, after))
    steps.append(_step(prefix + "fg-" + app, tr.FG_STARTED, (prefix + "started-" + app,), gen=sym, app=app))
    return steps, prefix + "fg-" + app


def lifecycle_script(scenario, incoming, requests):
    """(steps, foreground left running) of one scenario as zeniba_p08.py
    and the supervisor produce it, given the foreground generation symbol
    the previous scenario left running (None for an empty slot). Each step
    is (key, event name, keys it follows, field patterns)."""
    p = scenario + ":"
    sym = lambda n: _Sym(scenario + "." + n)  # noqa: E731
    request = requests.get(scenario)
    if scenario == "replace":
        a, b, w = sym("fA"), sym("fB"), sym("w")
        steps = [_step(p + "link-up", tr.LINK_UP)]
        more, fg = _launch(p, a, "clock", (p + "link-up",), incoming)
        steps += more
        steps += [
            _started(p + "worker-started-notice", 1, w, (fg,)),
            _step(p + "worker-started", tr.WORKER_STARTED, (p + "worker-started-notice",), gen=w),
            _step(p + "replace", tr.REPLACE, (p + "worker-started",), from_gen=a, app="buttons"),
            _stopped(p + "clock-replaced", 0, a, "replaced", (p + "replace",)),
            _started(p + "started-buttons", 0, b, (p + "clock-replaced",)),
            _step(p + "fg-buttons", tr.FG_STARTED, (p + "started-buttons",), gen=b, app="buttons"),
            _step(p + "digest", tr.DIGEST, (p + "fg-buttons",), gen=w),
            _step(p + "count", tr.SERVER_COUNT, (p + "digest",), request=request),
            _step(p + "link-check", tr.LINK_CHECK, (p + "count",)),
            _stopped(p + "worker-stopped", 1, w, "requested", (p + "link-check",)),
        ]
        return steps, b
    if scenario == "raise":
        c, d, w = sym("fC"), sym("fD"), sym("w")
        steps, fg = _launch(p, c, "raiser", (), incoming)
        steps += [
            _started(p + "worker-started-notice", 1, w, (fg,)),
            _step(p + "worker-started", tr.WORKER_STARTED, (p + "worker-started-notice",), gen=w),
            _stopped(p + "raised", 0, c, "raised", (p + "worker-started",)),
            _step(p + "digest", tr.DIGEST, (p + "raised",), gen=w),
            _step(p + "count", tr.SERVER_COUNT, (p + "digest",), request=request),
        ]
        # The raiser already left the slot: no replaced notice.
        more, fg = _launch(p, d, "clock", (p + "count",), None)
        steps += more
        steps.append(_stopped(p + "worker-stopped", 1, w, "requested", (fg,)))
        return steps, d
    if scenario == "owned":
        e, f, k, m = sym("fE"), sym("fF"), sym("wK"), sym("wL")
        steps, fg = _launch(p, e, "owner", (), incoming)
        first = (p + "stop-incoming",) if incoming is not None else ()
        steps += [
            # The owner's start() spawns its child, whose started notice
            # may come before or after the owner's own.
            _started(p + "child-started-notice", 1, k, first),
            _step(p + "child-started", tr.WORKER_STARTED, (fg, p + "child-started-notice"), gen=k),
            _step(p + "replace", tr.REPLACE, (p + "child-started",), from_gen=e, app="clock"),
            # Replacing the owner stops it and its child, in either order.
            # The supervisor admits the clock only after both left
            # (Supervisor::admit_foreground).
            _stopped(p + "owner-replaced", 0, e, "replaced", (p + "replace",)),
            _stopped(p + "child-stopped", 1, k, "owner-stopped", (p + "replace",)),
            _started(p + "started-clock", 0, f, (p + "owner-replaced", p + "child-stopped")),
            _step(p + "fg-clock", tr.FG_STARTED, (p + "started-clock",), gen=f, app="clock"),
            _started(p + "reclaim-notice", 1, m, (p + "fg-clock",)),
            _step(p + "reclaimed", tr.WORKER_RECLAIMED, (p + "reclaim-notice",), gen=m),
            _step(p + "count", tr.SERVER_COUNT, (p + "reclaimed",), request=request),
            _stopped(p + "worker-stopped", 1, m, "requested", (p + "count",)),
        ]
        return steps, f
    if scenario == "badboot":
        j, m = sym("wJ"), sym("wM")
        steps = []
        after = ()
        fg = incoming
        if incoming is None:
            # Without the network scenarios badboot launches its own clock.
            fg = sym("fF")
            steps, last = _launch(p, fg, "clock", (), None)
            after = (last,)
        steps += [
            _stopped(p + "start-failed", 1, j, "start-failed", after),
            _started(p + "reclaim-notice", 1, m, (p + "start-failed",)),
            _step(p + "reclaimed", tr.WORKER_RECLAIMED, (p + "reclaim-notice",), gen=m),
            _stopped(p + "worker-stopped", 1, m, "requested", (p + "reclaimed",)),
        ]
        return steps, fg
    if scenario == "home":
        g, h = sym("fG"), sym("fH")
        steps, fg = _launch(p, g, "long", (), incoming)
        steps += [
            _step(p + "taken", tr.HOME_TAKEN, (fg,), gen=g),
            _stopped(p + "long-replaced", 0, g, "replaced", (p + "taken",)),
            _started(p + "started-clock", 0, h, (p + "long-replaced",)),
            _step(p + "fg-clock", tr.FG_STARTED, (p + "started-clock",), gen=h, app="clock"),
            # The run's end stops the last clock (zeniba_p08.run, finally).
            _stopped(p + "end-stopped", 0, h, "requested", (p + "fg-clock",)),
        ]
        return steps, None
    return [], incoming


def _fits(ev, step, bound):
    """New bindings if event `ev` is `step` under `bound`, else None."""
    if ev[1] != step[1]:
        return None
    new = {}
    for key, want in step[3].items():
        got = ev[2].get(key)
        if want is ANY:
            continue
        if isinstance(want, _Sym):
            have = bound.get(want.name, new.get(want.name))
            if have is not None:
                if got != have:
                    return None
                continue
            taken = [v for s, v in list(bound.items()) + list(new.items())
                     if s.split(".")[-1][:1] == want.name.split(".")[-1][:1] and v == got]
            if not isinstance(got, int) or isinstance(got, bool) or got < 1 or taken:
                return None
            new[want.name] = got
        elif got != want:
            return None
    return new


def match_script(events, steps, bound):
    """Matches the scripted events (in file order) to the steps, each once
    and after the steps it follows. Returns (bindings, problems)."""
    best = {"depth": -1, "bound": dict(bound), "done": ()}

    def rec(i, done, b):
        if i > best["depth"]:
            best.update(depth=i, bound=dict(b), done=tuple(done))
        if i == len(events):
            return b if len(done) == len(steps) else None
        for step in steps:
            if step[0] in done or not all(a in done for a in step[2]):
                continue
            new = _fits(events[i], step, b)
            if new is None:
                continue
            got = rec(i + 1, done + [step[0]], dict(b, **new))
            if got is not None:
                return got
        return None

    got = rec(0, [], dict(bound))
    if got is not None:
        return got, []
    i = best["depth"]
    missing = [s[0] for s in steps if s[0] not in best["done"]]
    problems = []
    if i < len(events):
        ev = events[i]
        problems.append("unexpected:%d:%s:%s" % (ev[0], ev[1], ",".join(
            "%s=%s" % kv for kv in sorted(ev[2].items()) if kv[0] in ("kind", "slot", "gen", "reason", "app",
                                                                      "from_gen", "request"))))
    if missing:
        problems.append("missing:%s" % ",".join(m.split(":", 1)[1] for m in missing[:6]))
    return best["bound"], problems


def scenario_lifecycle(c, scenarios, per, requests):
    """Each scenario's scripted events against lifecycle_script(), with the
    foreground and worker generations carried across scenario boundaries:
    a scenario must stop exactly the foreground the previous one left
    running, and nothing may start, stop, replace or take an instance the
    script does not."""
    bound = {}
    incoming = None
    for s in scenarios:
        steps, outgoing = lifecycle_script(s, incoming, requests)
        events = [e for e in per.get(s, []) if e[1] in SCRIPTED]
        problems = []
        times = [e[0] for e in events]
        back = next((i for i in range(1, len(times)) if not (isinstance(times[i], int) and isinstance(
            times[i - 1], int) and times[i] >= times[i - 1])), None)
        if back is not None:
            problems.append("time-falls:%s:%s<%s" % (events[back][1], times[back], times[back - 1]))
        bound, more = match_script(events, steps, bound)
        problems += more
        c.add("%s-lifecycle" % s, not problems, " ".join(problems) or "ok %s" % " ".join(
            "%s=%d" % (k.split(".", 1)[1], v) for k, v in sorted(bound.items()) if k.startswith(s + ".")))
        incoming = outgoing


# Events that bring a new instance generation into a slot.
def _introduced(ev):
    name, f = ev[1], ev[2]
    if name == tr.FG_STARTED:
        return 0, f["gen"]
    if name in (tr.WORKER_STARTED, tr.WORKER_RECLAIMED):
        return 1, f["gen"]
    if name == tr.NOTICE and f.get("reason") == "start-failed":
        return f["slot"], f["gen"]
    return None


def scenario_boundaries(c, scenarios, per):
    """The scenarios ran one after another on one clock: each has events,
    none starts before the previous one's last event, and every generation a
    scenario brings into a slot is newer than any that slot had before."""
    problems = []
    last_t = None
    newest = {}
    for s in scenarios:
        evs = per.get(s, [])
        if not evs:
            problems.append("%s:empty" % s)
            continue
        times = [e[0] for e in evs if isinstance(e[0], int)]
        if last_t is not None and times and min(times) < last_t:
            problems.append("%s:starts=%d<previous_end=%d" % (s, min(times), last_t))
        if times:
            last_t = max(times) if last_t is None else max(last_t, max(times))
        for ev in sorted(evs, key=lambda e: e[0]):
            try:
                got = _introduced(ev)
            except (KeyError, TypeError):
                got = None
            if got is None or not isinstance(got[1], int):
                continue
            slot, gen = got
            if gen <= newest.get(slot, 0):
                problems.append("%s:slot%d_gen=%d<=%d" % (s, slot, gen, newest.get(slot, 0)))
            newest[slot] = max(newest.get(slot, 0), gen)
    return c.add("scenario-boundaries", not problems, " ".join(problems[:6]) or "ok")


# ---- the fixture side ----


def pick_session(c, server, prefix):
    """The one fixture session that holds the run's records, all of its
    records in file order, or None."""
    untyped = [r for r in server if not isinstance(r.get("session"), str) or not _num(r.get("t_ms"))
               or not isinstance(r.get("event"), str)]
    sessions = []
    for r in server:
        rid = r.get("request_id")
        if isinstance(rid, str) and rid.startswith(prefix) and r.get("session") not in sessions:
            sessions.append(r.get("session"))
    recs = [r for r in server if len(sessions) == 1 and r.get("session") == sessions[0]]
    head = recs[0] if recs else {}
    listening = sum(1 for r in recs if r.get("event") == "listening")
    c.add("fixture-session", not untyped and len(sessions) == 1 and head.get("event") == "listening"
          and head.get("variant") == "good" and listening == 1,
          "sessions=%s untyped=%d first=%s variant=%s" % (sessions, len(untyped), head.get("event"),
                                                          head.get("variant")))
    times = [r["t_ms"] for r in recs if _num(r.get("t_ms"))]
    c.add("fixture-monotonic", recs and times == sorted(times) and times[0] >= 0,
          "records=%d first_backwards=%s" % (len(recs), next(
              (i for i in range(1, len(times)) if times[i] < times[i - 1]), None)))
    return recs if len(sessions) == 1 else None


def min_sleep_ms(params, written):
    """The least time the fixture can take from its `pause` record to the
    attempt to write chunk index `written` (0-based), which is the next
    write after `written` chunks went out. The fixture
    (tools/paced-fixture/fixture.py, _paced) logs `pause` and sleeps
    first_pause_ms before chunk 1 and sleeps interval_ms before every later
    chunk. time.sleep() never returns early."""
    if written < 1:
        return 0
    return params["first_pause_ms"] + max(written - 1, 0) * params["interval_ms"]


def chunks_in(size, chunk):
    return -(-size // chunk)


class Trajectory:
    """What causality says about g, the badge time of a fixture instant.

    g maps true fixture time (us) onto badge time (us). The two crystals
    run at rates within DRIFT_PPM of each other, so g rises at least
    (1 - R) and at most (1 + R) us per us, with R = DRIFT_PPM * 1e-6. Each
    causal relation is one constraint at a known fixture instant x: a lower
    bound g(x) >= L (the fixture event came after a badge event) or an upper
    bound g(x) <= U (it came before one). The caller folds the stamping and
    rounding allowances into x and nothing else widens a constraint.

    floor(x) is the least g(x) any trajectory meeting every lower bound can
    have: the largest lower bound carried to x at the slowest rate forward
    and the fastest backward. That floor is itself a trajectory, rising at
    (1 - R) or (1 + R) between corners, and every trajectory meeting the
    lower bounds lies on or above it. So the constraints have a solution
    exactly when the floor meets every upper bound, and the floor at x is
    the earliest badge time x can have on any feasible trajectory. All
    arithmetic is exact."""

    R = Fraction(DRIFT_PPM, 10 ** 6)

    def __init__(self):
        self.lows = []
        self.highs = []

    def low(self, x, value, what):
        self.lows.append((Fraction(x), Fraction(value), what))

    def high(self, x, value, what):
        self.highs.append((Fraction(x), Fraction(value), what))

    def extend(self, other):
        self.lows += other.lows
        self.highs += other.highs

    @classmethod
    def _carry(cls, value, x0, x, slow, fast):
        return value + (x - x0) * (slow if x >= x0 else fast)

    def floor(self, x):
        """The earliest badge time of fixture instant x, or None without a
        lower bound."""
        x = Fraction(x)
        if not self.lows:
            return None
        return max(self._carry(v, x0, x, 1 - self.R, 1 + self.R) for x0, v, _ in self.lows)

    def ceiling(self, x):
        """The latest badge time of fixture instant x, or None without an
        upper bound."""
        x = Fraction(x)
        if not self.highs:
            return None
        return min(self._carry(v, x0, x, 1 + self.R, 1 - self.R) for x0, v, _ in self.highs)

    def conflicts(self):
        """Pairs of a lower and an upper bound that no trajectory meets
        together: the badge time between them needs more drift than R
        allows over the fixture time between them."""
        out = []
        for lx, lv, lw in self.lows:
            for hx, hv, hw in self.highs:
                span = abs(hx - lx)
                need = lv - hv + (hx - lx)  # drift needed: badge gap beyond the fixture gap
                if lx > hx:
                    need = lv - hv - span
                allows = self.R * span
                if need > allows:
                    out.append("%s vs %s needs=%.1fus over=%dus allows=%.1fus" % (
                        lw, hw, float(need), int(span), float(allows)))
        return out

    def describe(self):
        return " ".join(["lo:%s@%d=%d" % (w, int(x), int(v)) for x, v, w in self.lows]
                        + ["hi:%s@%d=%d" % (w, int(x), int(v)) for x, v, w in self.highs])


def transfer_checks(c, scenario, evs, recs, request, expect):
    """Fixture records of one request against the badge's trace of it.
    Returns its clock constraints (Trajectory), or None."""
    name = lambda n: "%s-%s" % (scenario, n)  # noqa: E731
    mine = [r for r in recs if r.get("request_id") == request]
    by = {}
    for r in mine:
        by.setdefault(r.get("event"), []).append(r)
    size, pause, interval = expect["size"], expect["pause_ms"], expect["interval_ms"]
    req = by.get("request", [])
    r0 = req[0] if len(req) == 1 else {}
    chunk = r0.get("chunk")
    chunk_ok = isinstance(chunk, int) and not isinstance(chunk, bool) and chunk >= 1
    c.add(name("server-request"), len(req) == 1 and r0.get("count") == 1 and r0.get("repeat") is False
          and not by.get("repeat_detected") and r0.get("size") == size and r0.get("seed") == SEED
          and r0.get("first_pause_ms") == pause and r0.get("interval_ms") == interval and chunk_ok,
          "requests=%d count=%s repeat=%s repeats=%d size=%s seed=%s chunk=%s first_pause_ms=%s interval_ms=%s "
          "want=%d/%d/%d" % (len(req), r0.get("count"), r0.get("repeat"), len(by.get("repeat_detected", [])),
                             r0.get("size"), r0.get("seed"), chunk, r0.get("first_pause_ms"), r0.get("interval_ms"),
                             size, pause, interval))
    chunks = by.get("first_chunk", [])
    ch = chunks[0] if len(chunks) == 1 else {}
    fb = _one(evs, tr.FIRST_BYTES)
    first = ch.get("bytes")
    # The fixture logs `pause` just before it writes the second chunk
    # (tools/paced-fixture/fixture.py, _paced), so a transfer with a pause
    # record has a body longer than one chunk, and its first chunk is a
    # whole one.
    split = chunk_ok and isinstance(size, int) and chunk < size
    c.add(name("server-first-chunk"), len(chunks) == 1 and split and isinstance(first, int)
          and not isinstance(first, bool) and first == chunk and fb is not None and fb[2]["bytes"] <= first,
          "chunks=%d bytes=%s chunk=%s size=%s badge_first=%s" % (len(chunks), first, chunk, size,
                                                                  fb and fb[2]["bytes"]))
    pauses = by.get("pause", [])
    pz = pauses[0] if len(pauses) == 1 else {}
    c.add(name("server-pause"), len(pauses) == 1 and pz.get("ms") == pause and split,
          "pauses=%d ms=%s want=%d second_chunk=%s" % (len(pauses), pz.get("ms"), pause, split))
    ends = by.get("complete", []) + by.get("aborted", [])
    end = ends[0] if len(ends) == 1 else {}
    fin = _one(evs, tr.FINAL_BYTES)
    dig = _one(evs, tr.DIGEST)
    sent = end.get("bytes")
    if expect["terminal"] == "complete":
        ok = (end.get("event") == "complete" and sent == size and end.get("count") == 1
              and end.get("sha256") == expect["digest"] and dig is not None and dig[2]["sha"] == end.get("sha256")
              and fin is not None and fin[2]["bytes"] == size and _num(end.get("duration_ms")))
    else:
        # Positive evidence of the cancellation: the fixture's next write
        # after the pause failed. It had sent whole chunks, at least the
        # first, and not the body. The badge never saw the last byte.
        ok = (end.get("event") == "aborted" and end.get("count") == 1 and isinstance(sent, int)
              and not isinstance(sent, bool) and chunk_ok and isinstance(first, int) and first <= sent < size
              and sent % chunk == 0 and fin is None and dig is None)
    c.add(name("server-terminal"), ok, "terminals=%d event=%s bytes=%s first=%s chunk=%s sha256=%s want=%s" % (
        len(ends), end.get("event"), sent, first, chunk, end.get("sha256"), expect["terminal"]))
    have = len(req) == len(chunks) == len(pauses) == len(ends) == 1
    if not (have and split and isinstance(sent, int) and all(_num(x.get("t_ms")) for x in (r0, ch, pz, end))):
        c.add(name("server-order"), False, "incomplete records or no second chunk")
        return None
    # Order, and no faster than the fixture can send: from its pause record
    # to the terminal it slept before every chunk after the first. A
    # complete record wrote all of them; an aborted one failed on the write
    # after `sent` bytes.
    params = {"first_pause_ms": pause, "interval_ms": interval}
    if end.get("event") == "complete":
        need = min_sleep_ms(params, chunks_in(size, chunk) - 1)
    else:
        need = min_sleep_ms(params, sent // chunk)
    took = end["t_ms"] - pz["t_ms"]
    ordered = r0["t_ms"] <= ch["t_ms"] <= pz["t_ms"] <= end["t_ms"] and took >= need - ROUND_PAIR_MS
    detail = "request=%s first_chunk=%s pause=%s end=%s pause_to_end_ms=%.1f min_ms=%d" % (
        r0["t_ms"], ch["t_ms"], pz["t_ms"], end["t_ms"], took, need)
    if end.get("event") == "complete" and _num(end.get("duration_ms")):
        # duration_ms runs from just after the request record to the
        # complete record, so it fits between them and covers every sleep.
        dur = end["duration_ms"]
        ordered = (ordered and dur >= need - ROUND_PAIR_MS
                   and dur <= end["t_ms"] - r0["t_ms"] + ROUND_PAIR_MS)
        detail += " duration_ms=%s" % dur
    c.add(name("server-order"), ordered, detail)
    opened = _one(evs, tr.OPEN, request=request)
    if opened is None or fb is None:
        c.add(name("causal-order"), False, "open=%s first_bytes=%s" % (opened is not None, fb is not None))
        return None
    # Causality, each at the fixture instant where it holds:
    # - The fixture logged the request after it arrived, so after the
    #   worker's open(); g(stamp + rounding) >= open.
    # - It logged the request before it wrote the first chunk, which the
    #   worker read at first_bytes; g(stamp - rounding) <= first_bytes.
    # - It wrote the first chunk up to TOLERANCE_US before stamping it, and
    #   the worker read it later; g(stamp - rounding - tolerance) <=
    #   first_bytes. The same for the last chunk and final_bytes.
    # - owned: the write that failed came after the badge closed the
    #   socket, which it did after it started the replacement, and the
    #   fixture logged `aborted` after that; g(stamp + rounding) >= replace.
    b = Trajectory()
    who = lambda n: "%s:%s" % (scenario, n)  # noqa: E731
    b.low(_us(r0) + ROUND_US, opened[0], who("request>open"))
    b.high(_us(r0) - ROUND_US, fb[0], who("request<first_bytes"))
    b.high(_us(ch) - ROUND_US - TOLERANCE_US, fb[0], who("first_chunk<first_bytes"))
    if end.get("event") == "complete" and fin is not None:
        b.high(_us(end) - ROUND_US - TOLERANCE_US, fin[0], who("complete<final_bytes"))
    if end.get("event") == "aborted" and expect.get("stop_after") is not None:
        b.low(_us(end) + ROUND_US, expect["stop_after"], who("aborted>replace"))
    conflicts = b.conflicts()
    c.add(name("causal-order"), not conflicts, " ".join(conflicts[:4]) or b.describe())
    return b


def analyse(badge_lines, server_events, scenarios=SCENARIOS, version=EXPECTED_VERSION):
    """Returns (checks, merged lines). `scenarios` exists for the host test,
    which runs only some of them; the command line always requires all."""
    c = Checks()
    merged = []
    records = read_capture(badge_lines)
    run, records, detail = bound(records)
    c.add("run-bounded", run is not None, detail)
    if run is None:
        return c.items, merged
    cfg, man, per = badge_structure(c, run, records, scenarios, version)
    size, digest = man.get("size"), man.get("sha256")
    results = logs(records, "RESULT")
    if results:
        merged.append("badge %s" % results[-1])
    requests = {}
    for s in scenarios:
        evs = per.get(s, [])
        if s in TRANSFERS:
            requests[s] = "%s-%s" % (run, TRANSFERS[s][0])
        if s == "replace":
            for n, ok, d in tr.evaluate_replacement(evs, "replace", {"digest": digest, "size": size,
                                                                     "request": requests[s]}):
                c.add(n, ok, d)
        else:
            scenario_identity(c, s, evs, requests.get(s), size, digest)
    scenario_lifecycle(c, scenarios, per, requests)
    scenario_boundaries(c, scenarios, per)

    recs = pick_session(c, server_events, run + "-") if requests else None
    if requests:
        seen = {}
        for r in server_events:
            rid = r.get("request_id")
            if r.get("event") == "request" and isinstance(rid, str) and rid.startswith(run + "-"):
                seen[rid] = seen.get(rid, 0) + 1
        c.add("run-requests", sorted(seen) == sorted(requests.values()) and all(n == 1 for n in seen.values()),
              "seen=%s want=%s" % (sorted(seen.items()), sorted(requests.values())))
    bounds = {}
    for s, request in sorted(requests.items()):
        evs = per.get(s, [])
        rep = _one(evs, tr.REPLACE)
        expect = {"size": size, "digest": digest, "pause_ms": cfg.get(TRANSFERS[s][2]), "terminal": TRANSFERS[s][1],
                  "interval_ms": cfg.get(TRANSFERS[s][3]),
                  "stop_after": rep[0] if s == "owned" and rep is not None else None}
        if recs is None or not all(isinstance(expect[k], int) for k in ("pause_ms", "interval_ms", "size")):
            c.add("%s-fixture" % s, False, "no usable fixture session or configuration")
            continue
        b = transfer_checks(c, s, evs, recs, request, expect)
        if b is not None:
            bounds[s] = b
    common = None
    if requests:
        if len(bounds) == len(requests):
            common = Trajectory()
            for b in bounds.values():
                common.extend(b)
            conflicts = common.conflicts()
            c.add("fixture-common-offset", not conflicts, " ".join(conflicts[:4]) or common.describe())
            if conflicts:
                common = None
        else:
            c.add("fixture-common-offset", False, "bounds for %s of %s" % (sorted(bounds), sorted(requests)))
    if "replace" in requests:
        evs = per.get("replace", [])
        rep, _fgs, handled, _press = tr.replacement_events(evs)
        pauses = [r for r in (recs or []) if r.get("request_id") == requests["replace"] and r.get("event") == "pause"]
        if common is None or rep is None or handled is None or len(pauses) != 1 or not _num(pauses[0].get("ms")):
            c.add("replace-server-paused-across-input", False, "offset=%s replace=%s handled=%s pauses=%d" % (
                common is not None, rep is not None, handled is not None, len(pauses)))
        else:
            # The fixture held the body from its first-chunk write to its
            # next write. The worker read the first chunk after it was
            # written, so the hold began before the badge's first_bytes,
            # and the replacement must follow those. The next write came
            # no sooner than the pause after the pause record: at fixture
            # time `resume` or later. Common.floor(resume) is the earliest
            # badge time of that instant on any trajectory that meets every
            # constraint of the run, so the hold spans the handled press on
            # all of them when handled <= floor(resume). The constraints
            # have no conflict here (common is None otherwise).
            fb = _one(evs, tr.FIRST_BYTES)
            resume = _us(pauses[0]) - ROUND_US + pauses[0]["ms"] * 1000
            earliest = common.floor(resume)
            ok = (fb is not None and fb[0] <= rep[0] and earliest is not None and handled[0] <= earliest)
            c.add("replace-server-paused-across-input", ok,
                  "held_us=[%s, %s] replace=%d handled=%d on the badge clock, worst case over feasible clocks; "
                  "next write at fixture_us>=%d" % (fb and fb[0], "none" if earliest is None else "%d" % (
                      earliest // 1), rep[0], handled[0], resume))
    if common is not None and recs is not None:
        rows = []
        for s in scenarios:
            for t, n, f in per.get(s, []):
                rows.append((t, "badge  %-8s %-16s %s" % (s, n, " ".join("%s=%s" % kv for kv in sorted(f.items())))))
        wanted = set(requests.values())
        for r in recs:
            if r.get("request_id") in wanted:
                extra = " ".join("%s=%s" % (k, r[k]) for k in ("count", "bytes", "ms", "sha256") if k in r)
                # The latest badge time the constraints allow for the record.
                rows.append((round(common.ceiling(_us(r))), "server %-8s %-16s %s" % (
                    r["request_id"].rsplit("-", 1)[1], r["event"], extra)))
        rows.sort(key=lambda row: row[0])
        merged += ["%12.3f ms  %s" % (t / 1000.0, text) for t, text in rows]
    return c.items, merged


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--badge", required=True, help="console capture of exactly one P08 run")
    p.add_argument("--fixture", required=True, action="append", help="fixture JSON-lines log (repeatable)")
    p.add_argument("--version", default=EXPECTED_VERSION, help="expected image version tag (default %(default)s)")
    p.add_argument("--out", help="write the merged timeline and the checks here as well")
    a = p.parse_args(argv)
    try:
        with open(a.badge, errors="replace") as f:
            badge = f.read().splitlines()
        server = []
        for path in a.fixture:
            with open(path) as f:
                for line in f:
                    if line.strip():
                        rec = json.loads(line)
                        if not isinstance(rec, dict):
                            raise ValueError("%s: a record is not an object" % path)
                        server.append(rec)
    except (OSError, ValueError) as e:
        print("correlate: %s" % e, file=sys.stderr)
        return 2
    checks, merged = analyse(badge, server, version=a.version)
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

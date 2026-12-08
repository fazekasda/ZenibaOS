# SPDX-License-Identifier: Apache-2.0
"""Decides whether the S02 bench's paced download overlapped a settings save.

    python3 correlate_s02.py <badge log> <fixture events.jsonl> [--drift-ppm N]

The badge log holds the bench's "S02 " lines (zeniba_s02.py). The fixture log
is the P06 fixture's JSON-lines event log, from `serve --log-chunks`. The
two clocks are unrelated, so the script bounds the offset between them from
pairs whose order causality fixes, and claims only what those bounds prove.

theta is fixture time minus badge time at the same instant.

  upper bound  The body request left the badge after open() was called
               (NET open_us) and reached the fixture before its `request`
               record was stamped:  theta <= request.t_ms - open_us.
  lower bound  No byte of a chunk left the fixture before `start_ms`, and
               the badge had read it by the time of a READS record that
               counts past the chunk's first byte:
               theta >= chunk.start_ms - read_us.

Fixture times carry 0.1 ms rounding, so each bound widens by 0.05 ms. The
crystals may differ in rate by up to --drift-ppm (default 200), so a bound
taken at badge time e holds at badge time t only after widening by
drift * |t - e|. If some lower bound exceeds some upper bound, the logs
contradict causality (wrong session, wrong request, a clock that jumped),
and the verdict is INCONCLUSIVE.

Each WINDOW line has two intervals on the badge clock: the save call
[save_t0, save_t1], and the window [t0, t1] around it, which also covers
the counter reads, so every flash unit, core 1 iteration and collection
and finished frame the line counts happened inside [t0, t1]. The window's
sample_us is the part outside the save call.

A save is proven to overlap the transfer when, with every offset the bounds
allow:
  - the badge had read body bytes before save_t0 (local, a read implies
    arrival),
  - the fixture started writing some chunk inside [save_t0, save_t1], and
  - the fixture started writing some chunk after save_t1.
A save is refuted when every chunk start provably fell before save_t0 or
after save_t1, and undecided otherwise.
Only saves whose window shows flash units, core 1 progress and a finished
frame count. So a proven save establishes: the fixture was writing the
digest-verified body while the save call ran, and in the window around
that call (the call plus sample_us of counter reads) the service ran flash
units, core 1 iterated and a frame finished. It does not establish that
the core 1 iterations or the frame fell inside the call rather than the
sample_us around it, nor when bytes arrived on the badge: nothing on the
badge timestamps arrival, and a read after the save says nothing about
when the bytes came. The report says so on every run.

Verdict:
  FAIL          the badge's own RESULT failed, or the transfer is not one
                intact, digest-verified response (badge digest, manifest,
                fixture `complete` and chunk records disagree, the request
                repeated or aborted), or every counted window is proven to
                have had no chunk started inside it.
  INCONCLUSIVE  records missing, bounds inconsistent, or no window could be
                decided (for example windows shorter than the offset
                uncertainty).
  PASS          intact transfer and at least one proven window.
"""

from __future__ import annotations

import argparse
import json
import re
import sys

ROUND_US = 50  # fixture times are rounded to 0.1 ms
LINE = re.compile(r"S02 (WINDOW|NET|READS|RESULT|BEGIN) ?(.*)$")
KV = re.compile(r"(\w+)=(\S*)")


class Inconclusive(Exception):
    pass


class Failed(Exception):
    pass


def parse_badge(text):
    windows, reads, net, result = [], [], None, None
    for raw in text.splitlines():
        m = LINE.search(raw)
        if not m:
            continue
        kind, rest = m.groups()
        if kind == "WINDOW":
            f = {k: v for k, v in KV.findall(rest)}
            try:
                windows.append({k: int(f[k]) for k in (
                    "save", "t0_us", "t1_us", "save_t0_us", "save_t1_us", "flash_units", "core1_loops",
                    "frames_done", "ok")})
                w = windows[-1]
                if not w["t0_us"] <= w["save_t0_us"] <= w["save_t1_us"] <= w["t1_us"]:
                    raise Inconclusive("WINDOW line whose save call is not inside its window: %r" % raw)
            except (KeyError, ValueError) as e:
                raise Inconclusive("WINDOW line without %s: %r" % (e, raw)) from None
        elif kind == "READS":
            for item in rest.split():
                t, _, n = item.partition(":")
                reads.append((int(t), int(n)))
        elif kind == "NET":
            if net is not None:
                raise Inconclusive("more than one NET line")
            net = {k: v for k, v in KV.findall(rest)}
        elif kind == "RESULT":
            result = rest.split()[0] if rest else ""
    return windows, reads, net, result


def fixture_records(lines, request_id):
    recs = [r for r in lines if r.get("request_id") == request_id]
    if not recs:
        raise Inconclusive("the fixture log has no records for request %s" % request_id)
    sessions = {r["session"] for r in recs}
    if len(sessions) != 1:
        raise Inconclusive("request %s appears in %d fixture sessions" % (request_id, len(sessions)))
    return recs


def offset_bounds(net, reads, chunks, request):
    """Lists of (badge time of the evidence, bound) in microseconds."""
    upper = [(int(net["open_us"]), request["t_ms"] * 1000 + ROUND_US - int(net["open_us"]))]
    lower = []
    starts = [(c["offset"], c["start_ms"] * 1000 - ROUND_US) for c in chunks]
    j = -1
    for t, count in sorted(reads, key=lambda r: r[1]):
        # The last chunk whose first byte is within the bytes read by then.
        while j + 1 < len(starts) and starts[j + 1][0] < count:
            j += 1
        if j >= 0:
            lower.append((t, starts[j][1] - t))
    return lower, upper


def bound_at(bounds, t0, t1, drift, sign):
    """The bound that holds at every badge time in [t0, t1]."""
    vals = [b - sign * drift * max(abs(t0 - e), abs(t1 - e)) for e, b in bounds]
    return max(vals) if sign > 0 else min(vals)


def correlate(badge_text, fixture_lines, drift_ppm=200.0):
    out = []
    say = out.append
    drift = drift_ppm * 1e-6
    try:
        windows, reads, net, result = parse_badge(badge_text)
        if result is None:
            raise Inconclusive("the badge log has no RESULT line")
        if result == "FAIL":
            raise Failed("the badge's local checks failed (RESULT FAIL)")
        if net is None or net.get("request_id") in (None, "None") or net.get("open_us") in (None, "None"):
            raise Inconclusive("the badge log has no NET line for a body request")
        if not windows:
            raise Inconclusive("the badge log has no WINDOW lines")
        if not reads:
            raise Inconclusive("the badge log has no READS lines")
        rid = net["request_id"]
        recs = fixture_records(fixture_lines, rid)
        requests = [r for r in recs if r["event"] == "request"]
        complete = [r for r in recs if r["event"] == "complete"]
        chunks = sorted((r for r in recs if r["event"] == "chunk"), key=lambda r: r["index"])
        if [r for r in recs if r["event"] in ("repeat_detected", "aborted")] or len(requests) != 1 \
                or requests[0].get("count") != 1:
            raise Failed("request %s repeated or aborted at the fixture" % rid)
        if len(complete) != 1:
            raise Failed("request %s has no single `complete` record" % rid)
        if not chunks:
            raise Inconclusive("the fixture log has no `chunk` records (run serve with --log-chunks)")
        # One intact, digest-verified response.
        size = int(net["size"])
        offsets = 0
        for i, c in enumerate(chunks):
            if c["index"] != i or c["offset"] != offsets:
                raise Inconclusive("chunk records of %s are not contiguous at index %d" % (rid, i))
            offsets += c["bytes"]
        c = complete[0]
        checks = {
            "badge digest matches the manifest": net.get("match") == "1" and net["sha256"] == net["expected"],
            "fixture sent the manifest digest": c["sha256"] == net["expected"],
            "sizes agree": int(net["bytes"]) == size == c["bytes"] == offsets,
        }
        for name, ok in checks.items():
            say("integrity %s: %s" % ("ok  " if ok else "FAIL", name))
        if not all(checks.values()):
            raise Failed("the transfer is not one intact, digest-verified response")
        say("transfer %s: %d bytes in %d chunks, sha256 %s, fixture session %s"
            % (rid, size, len(chunks), c["sha256"], c["session"]))
        if reads != sorted(reads) or any(b[1] < a[1] for a, b in zip(reads, reads[1:])):
            raise Inconclusive("READS records are not in time order")

        lower, upper = offset_bounds(net, reads, chunks, requests[0])
        if not lower:
            raise Inconclusive("no read covers a chunk start")
        lo = max(b for _, b in lower)
        hi = min(b for _, b in upper)
        say("clock offset theta = fixture - badge: %d us <= theta <= %d us before drift (%d lower, %d upper "
            "bounds), uncertainty %.1f ms" % (lo, hi, len(lower), len(upper), (hi - lo) / 1000))
        # Every pair of bounds must agree at both evidence times.
        for e_l, b_l in lower:
            for e_u, b_u in upper:
                if b_l - drift * abs(e_l - e_u) > b_u:
                    raise Inconclusive("clock bounds contradict each other (a read at %d us needs theta >= %d, "
                                       "the request at %d us needs theta <= %d): the logs do not describe one "
                                       "causal run" % (e_l, b_l, e_u, b_u))
        first_read = reads[0][0]
        starts = [ch["start_ms"] * 1000 for ch in chunks]
        counted = [w for w in windows if w["flash_units"] > 0 and w["core1_loops"] > 0 and w["frames_done"] > 0
                   and w["ok"]]
        say("windows: %d, counted (flash units, core 1 progress and a finished frame inside): %d"
            % (len(windows), len(counted)))
        if counted:
            say("sample_us (window minus save call) of counted windows: max %d us"
                % max((w["t1_us"] - w["t0_us"]) - (w["save_t1_us"] - w["save_t0_us"]) for w in counted))
        proven, refuted, undecided = [], [], []
        for w in counted:
            # The save call itself; local progress is counted over the window around it.
            t0, t1 = w["save_t0_us"], w["save_t1_us"]
            lo_w = bound_at(lower, t0, t1, drift, +1) - ROUND_US
            hi_w = bound_at(upper, t0, t1, drift, -1) + ROUND_US
            # A chunk start s happened at badge time s - theta.
            inside = [i for i, s in enumerate(starts) if s - hi_w >= t0 and s - lo_w <= t1]
            after = [i for i, s in enumerate(starts) if s - hi_w > t1]
            maybe = [i for i, s in enumerate(starts) if not (s - lo_w < t0 or s - hi_w > t1)]
            before = first_read < t0
            desc = ("save %d [%d, %d] us (%.1f ms, window %.1f ms), offset uncertainty %.1f ms"
                    % (w["save"], t0, t1, (t1 - t0) / 1000, (w["t1_us"] - w["t0_us"]) / 1000,
                       (hi_w - lo_w) / 1000))
            if before and inside and after:
                i = inside[0]
                later = [t for t, n in reads if n > chunks[i]["offset"]]
                proven.append(w)
                say("proven   %s: bytes read before the save (first read %d us); chunk %d (offset %d) started "
                    "between %d and %d us on the badge clock, during the save call; chunk %d started after it; "
                    "the badge read chunk %d at %s us" % (desc, first_read, i, chunks[i]["offset"], starts[i] - hi_w, starts[i] - lo_w,
                              after[0], i, later[0] if later else "?"))
            elif not maybe:
                refuted.append(w)
                say("refuted  %s: every chunk started provably before or after the save call" % desc)
            else:
                undecided.append(w)
                say("undecided %s: %d chunk starts may fall inside, %d provably do; bytes read before the save: "
                    "%s; a chunk provably started after it: %s" % (desc, len(maybe), len(inside), before, bool(after)))
        say("not measured: when bytes arrived on the badge. A chunk the fixture started during a save was "
            "read only at the time shown, after the save returned. Local progress is counted over the window "
            "around the save call, which includes sample_us of counter reads, so a core 1 iteration or a "
            "finished frame may lie there rather than inside the call.")
        if proven:
            return "PASS", out, "%d of %d counted windows proven to overlap the transfer" % (len(proven), len(counted))
        if counted and len(refuted) == len(counted):
            raise Failed("no counted window overlapped the transfer: every one is proven to have had no chunk "
                         "started inside it")
        raise Inconclusive("%d counted windows, none proven (%d undecided, %d refuted)"
                           % (len(counted), len(undecided), len(refuted)))
    except Failed as e:
        return "FAIL", out, str(e)
    except Inconclusive as e:
        return "INCONCLUSIVE", out, str(e)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("badge_log")
    p.add_argument("fixture_log")
    p.add_argument("--drift-ppm", type=float, default=200.0)
    a = p.parse_args(argv)
    with open(a.badge_log, errors="replace") as f:
        badge = f.read()
    with open(a.fixture_log) as f:
        lines = [json.loads(line) for line in f if line.strip()]
    verdict, report, reason = correlate(badge, lines, a.drift_ppm)
    for line in report:
        print("S02 CORRELATE " + line)
    print("S02 CORRELATE RESULT %s %s" % (verdict, reason))
    return 0 if verdict == "PASS" else (1 if verdict == "FAIL" else 2)


if __name__ == "__main__":
    sys.exit(main())

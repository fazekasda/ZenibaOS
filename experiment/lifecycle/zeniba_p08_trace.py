# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS P08 timeline: one monotonic event trace for the lifecycle gate,
# its log format and the checks that read it. The badge experiment
# (zeniba_p08.py), the host scenario test and the host correlator
# (correlate.py) all use this module, so the badge and the host judge a run
# the same way. It runs unchanged under MicroPython and CPython.
#
# Every event has a time in microseconds since the start of the run on the
# badge's monotonic timer, a name and integer or short text fields. The
# badge prints each one as a line:
#
#   P08 TL <t_us> <name> key=value key=value ...
#
# Values never contain spaces. Credentials and network names never appear.

PREFIX = "P08 TL "

# Event names. Who records them is in brackets.
LINK_UP = "link_up"  # [system] association up: joins, link_lost
WORKER_STARTED = "worker_started"  # [system] gen, token
OPEN = "open"  # [worker] gen, token, request id
FIRST_BYTES = "first_bytes"  # [worker] gen, token, bytes
REPLACE = "replace"  # [system] from_gen, app
FG_STARTED = "fg_started"  # [system] gen, app
PRESS = "press"  # [system] seq, mask, edge (observation time), synthetic
INPUT_HANDLED = "input_handled"  # [foreground] gen, seq
FINAL_BYTES = "final_bytes"  # [worker] gen, token, bytes, code
DIGEST = "digest"  # [worker] gen, token, ok, header_ok
SERVER_COUNT = "server_count"  # [system] request id count
LINK_CHECK = "link_check"  # [system] joins, link_lost, state at the end


def fmt(t_us, name, fields):
    parts = [PREFIX + "%d %s" % (t_us, name)]
    for key in sorted(fields):
        value = fields[key]
        if isinstance(value, bool):
            value = 1 if value else 0
        parts.append("%s=%s" % (key, value))
    return " ".join(parts)


def _value(text):
    if text and (text[0] == "-" and text[1:].isdigit() or text.isdigit()):
        return int(text)
    return text


def parse(line):
    """The event in a log line as (t_us, name, fields), or None. Accepts
    lines with anything before the prefix, such as a capture timestamp."""
    i = line.find(PREFIX)
    if i < 0:
        return None
    words = line[i + len(PREFIX) :].split()
    if len(words) < 2 or not words[0].lstrip("-").isdigit():
        return None
    fields = {}
    for word in words[2:]:
        j = word.find("=")
        if j > 0:
            fields[word[:j]] = _value(word[j + 1 :])
    return (int(words[0]), words[1], fields)


def parse_lines(lines):
    out = []
    for line in lines:
        ev = parse(line)
        if ev is not None:
            out.append(ev)
    return out


def first(events, name, **match):
    for ev in events:
        if ev[1] == name and all(ev[2].get(k) == v for k, v in match.items()):
            return ev
    return None


def select(events, name, **match):
    return [ev for ev in events if ev[1] == name and all(ev[2].get(k) == v for k, v in match.items())]


def replacement_events(events):
    """The replace scenario's key events: (replace, new foreground started,
    input handled by it, the press it handled). Any may be None."""
    rep = first(events, REPLACE)
    fgs = handled = press = None
    if rep is not None:
        for ev in events:
            if ev[1] == FG_STARTED and ev[0] >= rep[0] and ev[2].get("gen") != rep[2].get("from_gen"):
                fgs = ev
                break
    if fgs is not None:
        for ev in events:
            if ev[1] == INPUT_HANDLED and ev[2].get("gen") == fgs[2].get("gen") and ev[0] >= fgs[0]:
                handled = ev
                press = first(events, PRESS, seq=ev[2].get("seq"))
                break
    return rep, fgs, handled, press


def evaluate_replacement(events, scenario, expect):
    """Checks of the main acceptance scenario: replace the foreground during
    a download. `events` are this scenario's events in any order.
    `expect` holds `digest` (manifest SHA-256 hex), `size` (body bytes) and
    `request` (the request ID). Returns [(name, ok, detail)]."""
    checks = []

    def check(name, ok, detail=""):
        checks.append(("%s-%s" % (scenario, name), bool(ok), detail))

    started = first(events, WORKER_STARTED)
    opened = first(events, OPEN)
    fb = first(events, FIRST_BYTES)
    rep, fgs, handled, press = replacement_events(events)
    fin = first(events, FINAL_BYTES)
    dig = first(events, DIGEST)
    have = all(e is not None for e in (started, opened, fb, rep, fgs, handled, press, fin, dig))
    check("events-present", have, " ".join(
        "%s=%s" % (n, "y" if e is not None else "n")
        for n, e in (("worker", started), ("open", opened), ("first", fb), ("replace", rep), ("fg", fgs),
                     ("press", press), ("handled", handled), ("final", fin), ("digest", dig))
    ))
    if not have:
        return checks
    t = lambda e: e[0]  # noqa: E731
    check("first-bytes-before-replacement", t(fb) < t(rep), "first=%d replace=%d" % (t(fb), t(rep)))
    check("replacement-before-input", t(rep) <= t(fgs) <= t(handled),
          "replace=%d fg_started=%d handled=%d" % (t(rep), t(fgs), t(handled)))
    check("press-after-replacement", t(rep) <= t(press) <= t(handled),
          "replace=%d press=%d handled=%d" % (t(rep), t(press), t(handled)))
    check("input-before-final-bytes", t(handled) < t(fin), "handled=%d final=%d" % (t(handled), t(fin)))
    check("final-before-digest", t(fin) <= t(dig), "final=%d digest=%d" % (t(fin), t(dig)))
    check("input-by-replacement", handled[2].get("gen") == fgs[2].get("gen") != rep[2].get("from_gen"),
          "handled_gen=%s new=%s old=%s" % (handled[2].get("gen"), fgs[2].get("gen"), rep[2].get("from_gen")))
    check("input-physical", press[2].get("synthetic") == 0,
          "synthetic=%s seq=%s latency_us=%d" % (press[2].get("synthetic"), press[2].get("seq"), t(handled) - t(press)))
    gen, token = started[2].get("gen"), started[2].get("token")
    worker_events = [e for e in events if e[1] in (OPEN, FIRST_BYTES, FINAL_BYTES, DIGEST)]
    same = all(e[2].get("gen") == gen and e[2].get("token") == token for e in worker_events)
    check("worker-unchanged", same and len(worker_events) == 4,
          "gen=%s token=%s events=%d" % (gen, token, len(worker_events)))
    check("bytes", fin[2].get("bytes") == expect.get("size") and fin[2].get("code") == 0,
          "bytes=%s code=%s want=%s" % (fin[2].get("bytes"), fin[2].get("code"), expect.get("size")))
    check("digest", dig[2].get("ok") == 1 and dig[2].get("sha") == expect.get("digest") and dig[2].get("header_ok") == 1,
          "sha=%s want=%s header_ok=%s" % (dig[2].get("sha"), expect.get("digest"), dig[2].get("header_ok")))
    check("request-id", opened[2].get("request") == expect.get("request"),
          "id=%s" % opened[2].get("request"))
    count = first(events, SERVER_COUNT)
    check("one-server-request", count is not None and count[2].get("count") == 1,
          "count=%s" % (count and count[2].get("count")))
    link = first(events, LINK_CHECK)
    up = first(events, LINK_UP)
    check("association-continuous",
          link is not None and up is not None and link[2].get("state") == "up"
          and link[2].get("joins") == up[2].get("joins") and link[2].get("link_lost") == up[2].get("link_lost"),
          "joins=%s/%s link_lost=%s/%s state=%s" % (
              up and up[2].get("joins"), link and link[2].get("joins"),
              up and up[2].get("link_lost"), link and link[2].get("link_lost"), link and link[2].get("state")))
    return checks


# Tolerance of every clock comparison in correlate(). The fixture stamps an
# event just after the write it reports, and the badge's and the host's
# crystals drift apart by up to about 100 ppm over a 30 s download.
CORRELATE_TOLERANCE_US = 5000


def correlate(events, server, request, complete=True):
    """Compares the badge's trace of one scenario with the P06 fixture's
    JSON-lines events (dicts) for one request ID.

    The two clocks are independent. Causality bounds the offset that maps
    server time onto badge time instead of a guess: the server logs
    `request` after the worker called open(), so offset >= open - request.
    It wrote the first chunk and the last byte before the worker read them,
    so offset <= first_bytes - first_chunk and offset <= final_bytes -
    complete. Every check that compares the two clocks must hold for every
    offset in that interval.

    `complete` says whether the transfer should finish. The owned scenario
    stops its worker mid-transfer, so there the server must not report the
    body complete. Returns [(name, ok, detail)] and the offset in us used for
    the merged timeline (the upper bound), or None."""
    checks = []
    tol = CORRELATE_TOLERANCE_US
    reqs = [e for e in server if e.get("request_id") == request]
    by = {}
    for e in reqs:
        by.setdefault(e.get("event"), []).append(e)
    checks.append(("server-one-request", len(by.get("request", [])) == 1 and not by.get("repeat_detected"),
                   "requests=%d repeats=%d" % (len(by.get("request", [])), len(by.get("repeat_detected", [])))))
    opened = first(events, OPEN, request=request)
    fb = first(events, FIRST_BYTES)
    fin = first(events, FINAL_BYTES)
    dig = first(events, DIGEST)
    sreq = (by.get("request") or [None])[0]
    chunk = (by.get("first_chunk") or [None])[0]
    pause = (by.get("pause") or [None])[0]
    done = (by.get("complete") or [None])[0]
    if complete:
        checks.append(("server-complete", done is not None, "aborted=%d" % len(by.get("aborted", []))))
    else:
        checks.append(("server-not-complete", done is None and fin is None,
                       "complete=%d aborted=%d final_bytes=%s"
                       % (len(by.get("complete", [])), len(by.get("aborted", [])), fin is not None)))
    if opened is None or fb is None or sreq is None or chunk is None:
        checks.append(("aligned", False, "open=%s first_bytes=%s request=%s first_chunk=%s" % (
            opened is not None, fb is not None, sreq is not None, chunk is not None)))
        return checks, None
    lo = opened[0] - round(sreq["t_ms"] * 1000)
    hi = fb[0] - round(chunk["t_ms"] * 1000)
    if complete and done is not None and fin is not None:
        hi = min(hi, fin[0] - round(done["t_ms"] * 1000))
    # An empty interval means one of the orders above is violated: the two
    # traces do not describe the same transfer.
    checks.append(("causal-order", lo <= hi + tol, "offset_us in [%d, %d]" % (lo, hi)))
    if complete and done is not None and dig is not None:
        checks.append(("server-digest-matches", done.get("sha256") == dig[2].get("sha"),
                       "server=%s badge=%s" % (done.get("sha256"), dig[2].get("sha"))))
    rep, _fgs, handled, _press = replacement_events(events)
    if rep is not None and handled is not None:
        # The server held the body after its first chunk from before the
        # replacement until after the new foreground handled the press, for
        # every offset within the bounds.
        if pause is None:
            checks.append(("server-paused-across-input", False, "no pause event"))
        else:
            p0 = round(pause["t_ms"] * 1000)
            p1 = p0 + pause.get("ms", 0) * 1000
            checks.append(("server-paused-across-input",
                           p0 + hi <= rep[0] + tol and handled[0] <= p1 + lo + tol,
                           "pause_us=[%d, %d] replace=%d handled=%d on the badge clock, worst case"
                           % (p0 + hi, p1 + lo, rep[0], handled[0])))
    return checks, hi

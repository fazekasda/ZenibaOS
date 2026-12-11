# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS P08 timeline: one monotonic event trace for the lifecycle gate,
# its log format, its field types and the checks of the replace scenario.
# The badge experiment (zeniba_p08.py), the host scenario test and the host
# correlator (correlate.py) all use this module, so the badge and the host
# judge a run the same way. It runs unchanged under MicroPython and CPython.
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
LINK_UP = "link_up"  # [system] service link state at the start: joins, link_lost, state
WORKER_STARTED = "worker_started"  # [system] gen, token
OPEN = "open"  # [worker] gen, token, request id, op (operation handle)
FIRST_BYTES = "first_bytes"  # [worker] gen, token, bytes
REPLACE = "replace"  # [system] from_gen, app
FG_STARTED = "fg_started"  # [system] gen, app
FG_FAILED = "fg_failed"  # [system] app
PRESS = "press"  # [system] seq, mask, edge (observation time), synthetic
INPUT_HANDLED = "input_handled"  # [foreground] gen, seq
FINAL_BYTES = "final_bytes"  # [worker] gen, token, bytes, code
DIGEST = "digest"  # [worker] gen, token, sha, ok, header_ok
SERVER_COUNT = "server_count"  # [system] request id count
LINK_CHECK = "link_check"  # [system] the same at the end, and the service's link samples since link_up
NOTICE = "notice"  # [system] kind, slot, gen, reason, cls, line
WORKER_RECLAIMED = "worker_reclaimed"  # [system] gen of a worker that took a freed slot
HOME_PRESS = "home_press"  # [system] synthetic
HOME_TAKEN = "home_taken"  # [system] gen

# Fields that are always text, even when every character is a digit: a
# worker token such as 12345678 must not turn into a number.
TEXT_FIELDS = ("token", "sha", "request", "app", "state", "kind", "reason")


def fmt(t_us, name, fields):
    parts = [PREFIX + "%d %s" % (t_us, name)]
    for key in sorted(fields):
        value = fields[key]
        if isinstance(value, bool):
            value = 1 if value else 0
        parts.append("%s=%s" % (key, value))
    return " ".join(parts)


def record(t_us, name, fields):
    """(event, line) for one observation. The event is the line parsed
    back, so the badge's own checks see exactly what the log says."""
    line = fmt(t_us, name, fields)
    return parse(line), line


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
            key = word[:j]
            fields[key] = word[j + 1 :] if key in TEXT_FIELDS else _value(word[j + 1 :])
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


# ---- field types ----

HEX = "0123456789abcdef"


def _is_int(v, low):
    return isinstance(v, int) and not isinstance(v, bool) and v >= low


def _is_hex(v, n):
    return isinstance(v, str) and len(v) == n and all(c in HEX for c in v)


def _is_text(v):
    return isinstance(v, str) and 0 < len(v) <= 64


# Type names: count (>= 0), pos (> 0), signed, flag (0 or 1), token (8 hex),
# sha (64 hex), text.
_CHECKS = {
    "count": lambda v: _is_int(v, 0),
    "pos": lambda v: _is_int(v, 1),
    "signed": lambda v: _is_int(v, -(1 << 31)),
    "flag": lambda v: v in (0, 1) and not isinstance(v, bool),
    "token": lambda v: _is_hex(v, 8),
    "sha": lambda v: _is_hex(v, 64),
    "text": _is_text,
}

_LINK = {"joins": "count", "link_lost": "count", "state": "text"}
_WORKER = {"gen": "pos", "token": "token"}

SCHEMA = {
    LINK_UP: _LINK,
    LINK_CHECK: dict(_LINK, samples="count", down="count", gap_us="count"),
    WORKER_STARTED: _WORKER,
    OPEN: dict(_WORKER, request="text", op="pos"),
    FIRST_BYTES: dict(_WORKER, bytes="pos"),
    REPLACE: {"from_gen": "pos", "app": "text"},
    FG_STARTED: {"gen": "pos", "app": "text"},
    FG_FAILED: {"app": "text"},
    PRESS: {"seq": "pos", "mask": "pos", "synthetic": "flag"},
    INPUT_HANDLED: {"gen": "pos", "seq": "pos"},
    FINAL_BYTES: dict(_WORKER, bytes="count", code="signed"),
    DIGEST: dict(_WORKER, sha="sha", ok="flag", header_ok="flag"),
    SERVER_COUNT: {"request": "text", "count": "signed"},
    NOTICE: {"kind": "text", "slot": "count", "gen": "pos", "reason": "text", "cls": "count", "line": "count"},
    WORKER_RECLAIMED: {"gen": "pos"},
    HOME_PRESS: {"synthetic": "flag"},
    HOME_TAKEN: {"gen": "pos"},
}


def invalid(events):
    """Events that break the schema: an unknown name, a missing or extra
    field, a value of the wrong type, or a negative time. Returns short
    descriptions; empty when every event is well formed."""
    bad = []
    for t, name, fields in events:
        spec = SCHEMA.get(name)
        if spec is None:
            bad.append("%d:%s:unknown" % (t, name))
            continue
        if not _is_int(t, 0):
            bad.append("%r:%s:time" % (t, name))
        for key in fields:
            if key not in spec:
                bad.append("%d:%s:extra-%s" % (t, name, key))
        for key, kind in spec.items():
            if key not in fields:
                bad.append("%d:%s:missing-%s" % (t, name, key))
            elif not _CHECKS[kind](fields[key]):
                bad.append("%d:%s:%s=%s" % (t, name, key, fields[key]))
    return bad


# ---- the replace scenario ----

# The apps of the replace scenario: the original foreground and the one that
# replaces it.
ORIGINAL_APP = "clock"
REPLACEMENT_APP = "buttons"

# Events the replace scenario records exactly once. Two of any of them make
# the run ambiguous.
REPLACE_ONCE = (LINK_UP, WORKER_STARTED, OPEN, FIRST_BYTES, REPLACE, FINAL_BYTES, DIGEST, SERVER_COUNT, LINK_CHECK)

# Every check evaluate_replacement() reports on a complete, well-formed
# trace, without the scenario prefix.
REPLACE_CHECKS = (
    "typed", "events-unique", "events-present", "original-foreground", "replacement-foreground",
    "first-bytes-before-replacement", "replacement-before-input", "press-after-replacement",
    "input-before-final-bytes", "worker-order", "input-by-replacement", "input-physical", "worker-unchanged",
    "bytes", "digest", "request-id", "one-server-request", "link-counters-unchanged", "replaced-notice",
    "end-order",
)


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

    bad = invalid(events)
    check("typed", not bad, " ".join(bad[:6]))
    counts = dict((n, len(select(events, n))) for n in REPLACE_ONCE)
    counts[FG_STARTED] = len(select(events, FG_STARTED))
    check("events-unique", counts[FG_STARTED] == 2 and all(counts[n] == 1 for n in REPLACE_ONCE),
          " ".join("%s=%d" % (n, counts[n]) for n in sorted(counts)))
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
    if not have or bad:
        return checks
    t = lambda e: e[0]  # noqa: E731
    old = rep[2]["from_gen"]
    orig = first(events, FG_STARTED, gen=old)
    check("original-foreground", orig is not None and orig[2]["app"] == ORIGINAL_APP and t(orig) <= t(started),
          "gen=%d app=%s" % (old, orig and orig[2]["app"]))
    check("replacement-foreground", fgs[2]["app"] == rep[2]["app"] == REPLACEMENT_APP and fgs[2]["gen"] > old,
          "gen=%d app=%s from_gen=%d" % (fgs[2]["gen"], fgs[2]["app"], old))
    check("first-bytes-before-replacement", t(fb) < t(rep), "first=%d replace=%d" % (t(fb), t(rep)))
    check("replacement-before-input", t(rep) <= t(fgs) <= t(handled),
          "replace=%d fg_started=%d handled=%d" % (t(rep), t(fgs), t(handled)))
    check("press-after-replacement", t(rep) <= t(press) <= t(handled),
          "replace=%d press=%d handled=%d" % (t(rep), t(press), t(handled)))
    check("input-before-final-bytes", t(handled) < t(fin), "handled=%d final=%d" % (t(handled), t(fin)))
    check("worker-order", t(started) <= t(opened) <= t(fb) and t(fin) <= t(dig),
          "started=%d open=%d first=%d final=%d digest=%d" % (t(started), t(opened), t(fb), t(fin), t(dig)))
    check("input-by-replacement", handled[2]["gen"] == fgs[2]["gen"] != old,
          "handled_gen=%d new=%d old=%d" % (handled[2]["gen"], fgs[2]["gen"], old))
    check("input-physical", press[2]["synthetic"] == 0,
          "synthetic=%d seq=%d latency_us=%d" % (press[2]["synthetic"], press[2]["seq"], t(handled) - t(press)))
    gen, token = started[2]["gen"], started[2]["token"]
    worker_events = [e for e in events if e[1] in (OPEN, FIRST_BYTES, FINAL_BYTES, DIGEST)]
    same = all(e[2]["gen"] == gen and e[2]["token"] == token for e in worker_events)
    check("worker-unchanged", same and len(worker_events) == 4,
          "gen=%d token=%s events=%d" % (gen, token, len(worker_events)))
    check("bytes", fin[2]["bytes"] == expect.get("size") and fin[2]["code"] == 0 and fb[2]["bytes"] <= fin[2]["bytes"],
          "bytes=%d first=%d code=%d want=%s" % (fin[2]["bytes"], fb[2]["bytes"], fin[2]["code"], expect.get("size")))
    check("digest", dig[2]["ok"] == 1 and dig[2]["sha"] == expect.get("digest") and dig[2]["header_ok"] == 1,
          "sha=%s want=%s header_ok=%d" % (dig[2]["sha"], expect.get("digest"), dig[2]["header_ok"]))
    check("request-id", opened[2]["request"] == expect.get("request"), "id=%s" % opened[2]["request"])
    count = first(events, SERVER_COUNT)
    check("one-server-request", count is not None and count[2]["count"] == 1
          and count[2]["request"] == opened[2]["request"],
          "count=%s" % (count and count[2]["count"]))
    # What the service saw, not the radio: link_lost and joins move only when
    # a service poll finds the link down or a join starts: system code's, or
    # the service's own retry after a loss (HF11). A driver that rejoins by
    # itself moves neither. `samples` counts those polls. A drop and recovery
    # between two polls leaves no trace here. docs/lifecycle-gate.md#timeline-and-measurements.
    link = first(events, LINK_CHECK)
    up = first(events, LINK_UP)
    ok = (link is not None and up is not None and up[2]["state"] == link[2]["state"] == "up"
          and link[2]["joins"] == up[2]["joins"] and link[2]["link_lost"] == up[2]["link_lost"]
          and link[2]["samples"] > 0 and link[2]["down"] == 0 and t(up) <= t(opened) and t(dig) <= t(link))
    check("link-counters-unchanged", ok,
          "joins=%s/%s link_lost=%s/%s state=%s samples=%s down=%s sample_gap_us_max=%s" % (
              up and up[2]["joins"], link and link[2]["joins"], up and up[2]["link_lost"],
              link and link[2]["link_lost"], link and link[2]["state"], link and link[2]["samples"],
              link and link[2]["down"], link and link[2]["gap_us"]))
    # The supervisor stopped the original foreground as replaced, once,
    # after system code decided to replace it and before the new one ran.
    stops = select(events, NOTICE, kind="stopped", slot=0, gen=old)
    n = stops[0] if len(stops) == 1 else None
    check("replaced-notice", n is not None and n[2]["reason"] == "replaced" and t(rep) <= t(n) <= t(fgs),
          "notices=%d reason=%s replace=%d notice=%s fg_started=%d" % (
              len(stops), n and n[2]["reason"], t(rep), n and t(n), t(fgs)))
    # The end of the scenario in order: digest, the server's count, the link
    # check. Neither the worker nor the new foreground stopped before it.
    early = [e for e in select(events, NOTICE, kind="stopped")
             if (e[2]["slot"] == 1 and e[2]["gen"] == gen and (link is None or t(e) < t(link)))
             or (e[2]["slot"] == 0 and e[2]["gen"] == fgs[2]["gen"])]
    check("end-order", count is not None and link is not None and t(dig) <= t(count) <= t(link) and not early,
          "digest=%d count=%s link_check=%s early_stops=%d" % (
              t(dig), count and t(count), link and t(link), len(early)))
    return checks

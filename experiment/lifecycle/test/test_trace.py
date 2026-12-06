# SPDX-License-Identifier: Apache-2.0
"""The P08 timeline format, the replace-scenario checks and the correlator
against hand-written traces: a passing run, and one run for each way the
gate must fail."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import correlate  # noqa: E402
import zeniba_p08_trace as tr  # noqa: E402

DIGEST = "ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f"
REQUEST = "p8deadbeef-main"
EXPECT = {"digest": DIGEST, "size": 65536, "request": REQUEST}


def good_trace():
    w = {"gen": 1, "token": "0a1b2c3d"}
    return [
        (100, tr.LINK_UP, {"joins": 1, "link_lost": 0, "state": "up"}),
        (1000, tr.FG_STARTED, {"gen": 1, "app": "clock"}),
        (2000, tr.WORKER_STARTED, dict(w)),
        (2500, tr.OPEN, dict(w, request=REQUEST)),
        (900000, tr.FIRST_BYTES, dict(w, bytes=512)),
        (905000, tr.REPLACE, {"from_gen": 1, "app": "buttons"}),
        (930000, tr.FG_STARTED, {"gen": 2, "app": "buttons"}),
        (3000000, tr.PRESS, {"seq": 1, "mask": 16, "synthetic": 0}),
        (3004000, tr.INPUT_HANDLED, {"gen": 2, "seq": 1}),
        (22000000, tr.FINAL_BYTES, dict(w, bytes=65536, code=0)),
        (22001000, tr.DIGEST, dict(w, sha=DIGEST, ok=1, header_ok=1)),
        (22500000, tr.SERVER_COUNT, {"request": REQUEST, "count": 1}),
        (22600000, tr.LINK_CHECK, {"joins": 1, "link_lost": 0, "state": "up"}),
    ]


def failed(events, expect=EXPECT):
    return sorted(n for n, ok, _ in tr.evaluate_replacement(events, "replace", expect) if not ok)


def edit(events, name, **fields):
    out = []
    for t, n, f in events:
        if n == name:
            f = dict(f, **fields)
        out.append((t, n, f))
    return out


def retime(events, name, t_new):
    return sorted([(t_new if n == name else t, n, f) for t, n, f in events], key=lambda e: e[0])


class Format(unittest.TestCase):
    def test_round_trip(self):
        for ev in good_trace():
            line = tr.fmt(*ev)
            self.assertTrue(line.startswith("P08 TL "))
            self.assertEqual(tr.parse("[12:00:00.123] " + line), ev)

    def test_rejects_other_lines(self):
        for line in ("P08    12 ms CHECK PASS x", "P08 TL x y", "P08 TL 12", "random"):
            self.assertIsNone(tr.parse(line))
        self.assertEqual(tr.parse("P08 TL -5 press seq=-1 mask=a")[2], {"seq": -1, "mask": "a"})


class Replacement(unittest.TestCase):
    def test_good_run_passes(self):
        checks = tr.evaluate_replacement(good_trace(), "replace", EXPECT)
        self.assertEqual([n for n, ok, _ in checks if not ok], [])
        self.assertGreaterEqual(len(checks), 13)

    def test_replacement_before_first_bytes_fails(self):
        self.assertIn("replace-first-bytes-before-replacement",
                      failed(retime(good_trace(), tr.REPLACE, 800000)))

    def test_input_after_final_bytes_fails(self):
        ev = retime(retime(good_trace(), tr.INPUT_HANDLED, 22000500), tr.PRESS, 22000400)
        self.assertIn("replace-input-before-final-bytes", failed(ev))

    def test_input_to_the_old_foreground_does_not_count(self):
        bad = failed(edit(good_trace(), tr.INPUT_HANDLED, gen=1))
        self.assertIn("replace-events-present", bad)

    def test_synthetic_press_fails_physical_check_only(self):
        self.assertEqual(failed(edit(good_trace(), tr.PRESS, synthetic=1)), ["replace-input-physical"])

    def test_new_worker_token_fails(self):
        self.assertEqual(failed(edit(good_trace(), tr.FINAL_BYTES, token="ffffffff")),
                         ["replace-worker-unchanged"])

    def test_press_before_the_replacement_fails(self):
        self.assertEqual(failed(retime(good_trace(), tr.PRESS, 904000)), ["replace-press-after-replacement"])

    def test_digest_and_size(self):
        self.assertIn("replace-digest", failed(edit(good_trace(), tr.DIGEST, sha="00" * 32, ok=0)))
        self.assertIn("replace-digest", failed(edit(good_trace(), tr.DIGEST, header_ok=0)))
        self.assertIn("replace-bytes", failed(edit(good_trace(), tr.FINAL_BYTES, bytes=60000)))
        self.assertIn("replace-bytes", failed(edit(good_trace(), tr.FINAL_BYTES, code=9)))

    def test_repeated_request_fails(self):
        self.assertEqual(failed(edit(good_trace(), tr.SERVER_COUNT, count=2)), ["replace-one-server-request"])

    def test_link_loss_or_rejoin_fails(self):
        self.assertEqual(failed(edit(good_trace(), tr.LINK_CHECK, link_lost=1)), ["replace-association-continuous"])
        self.assertEqual(failed(edit(good_trace(), tr.LINK_CHECK, joins=2)), ["replace-association-continuous"])

    def test_missing_events(self):
        ev = [e for e in good_trace() if e[1] != tr.FIRST_BYTES]
        self.assertEqual(failed(ev), ["replace-events-present"])


def server_log(request=REQUEST, repeat=False, sha=DIGEST):
    ev = [
        {"t_ms": 10, "event": "request", "request_id": request, "count": 1},
        {"t_ms": 12, "event": "first_chunk", "request_id": request, "bytes": 1024},
        {"t_ms": 12, "event": "pause", "request_id": request, "ms": 20000},
        {"t_ms": 21100, "event": "complete", "request_id": request, "bytes": 65536, "sha256": sha},
    ]
    if repeat:
        ev.append({"t_ms": 30000, "event": "repeat_detected", "request_id": request, "count": 2})
        ev.append({"t_ms": 30000, "event": "request", "request_id": request, "count": 2})
    return ev


OWNED_REQUEST = "p8deadbeef-owned"


def owned_trace():
    w = {"gen": 3, "token": "11223344"}
    return [
        (40000000, tr.FG_STARTED, {"gen": 5, "app": "owner"}),
        (40100000, tr.WORKER_STARTED, dict(w)),
        (40101000, tr.OPEN, dict(w, request=OWNED_REQUEST)),
        (41000000, tr.FIRST_BYTES, dict(w, bytes=512)),
        (41200000, tr.REPLACE, {"from_gen": 5, "app": "clock"}),
        (41250000, tr.FG_STARTED, {"gen": 6, "app": "clock"}),
        (41400000, tr.SERVER_COUNT, {"request": OWNED_REQUEST, "count": 1}),
    ]


def owned_server_log(complete=False):
    # Server clock 10 ms behind the badge's run start, as in server_log().
    ev = [
        {"t_ms": 40100, "event": "request", "request_id": OWNED_REQUEST, "count": 1},
        {"t_ms": 40900, "event": "first_chunk", "request_id": OWNED_REQUEST, "bytes": 1024},
        {"t_ms": 40900, "event": "pause", "request_id": OWNED_REQUEST, "ms": 120000},
    ]
    if complete:
        ev.append({"t_ms": 160900, "event": "complete", "request_id": OWNED_REQUEST, "bytes": 65536,
                   "sha256": DIGEST})
    else:
        ev.append({"t_ms": 160900, "event": "aborted", "request_id": OWNED_REQUEST, "count": 1, "bytes": 1024,
                   "error": "BrokenPipeError"})
    return ev


def badge_log(events, owned=None, verdict="RESULT PASS 40/40 checks passed"):
    lines = ["P08     100 ms MANIFEST size=65536 sha256=%s" % DIGEST, "P08     200 ms SCENARIO replace"]
    lines += [tr.fmt(*e) for e in events]
    if owned is not None:
        lines.append("P08   39000 ms SCENARIO owned")
        lines += [tr.fmt(*e) for e in owned]
    lines.append("P08   90000 ms " + verdict)
    return lines


def failures(checks):
    return sorted(n for n, ok, _ in checks if not ok)


class Correlate(unittest.TestCase):
    def test_good_run(self):
        checks, merged = correlate.analyse(badge_log(good_trace()), server_log())
        self.assertEqual([n for n, ok, _ in checks if not ok], [])
        self.assertIn("badge RESULT PASS 40/40 checks passed", merged)
        # The merged timeline puts the server's pause between the worker's
        # first and final bytes on the badge's clock.
        order = [line.split()[3] for line in merged[1:]]
        self.assertLess(order.index("first_chunk"), order.index("input_handled"))
        self.assertLess(order.index("complete"), order.index("final_bytes"))

    def test_repeat_and_digest_mismatch_fail(self):
        checks, _ = correlate.analyse(badge_log(good_trace()), server_log(repeat=True))
        bad = sorted(n for n, ok, _ in checks if not ok)
        self.assertIn("replace-server-one-request", bad)
        self.assertIn("run-requests-once", bad)
        checks, _ = correlate.analyse(badge_log(good_trace()), server_log(sha="11" * 32))
        self.assertIn("replace-server-digest-matches", [n for n, ok, _ in checks if not ok])

    def test_unknown_request_of_the_run_fails(self):
        extra = server_log() + [{"t_ms": 50, "event": "request", "request_id": "p8deadbeef-retry", "count": 1}]
        checks, _ = correlate.analyse(badge_log(good_trace()), extra)
        self.assertIn("run-requests-known", [n for n, ok, _ in checks if not ok])

    def test_owned_transfer_must_not_complete(self):
        checks, _ = correlate.analyse(badge_log(good_trace(), owned_trace()), server_log() + owned_server_log())
        self.assertEqual(failures(checks), [])
        self.assertIn("owned-server-not-complete", [n for n, _ok, _ in checks])
        checks, _ = correlate.analyse(badge_log(good_trace(), owned_trace()),
                                      server_log() + owned_server_log(complete=True))
        self.assertEqual(failures(checks), ["owned-server-not-complete"])

    def test_clocks_that_contradict_causality_fail(self):
        # The server reports the first chunk 50 ms after the badge read it,
        # once the offset is fixed by the request.
        server = server_log()
        server[1] = dict(server[1], t_ms=950)
        checks, _ = correlate.analyse(badge_log(good_trace()), server)
        self.assertIn("replace-causal-order", failures(checks))

    def test_pause_must_span_the_handled_press(self):
        # A 2 s pause ended long before the press at 3.0 s was handled.
        server = server_log()
        server[2] = dict(server[2], ms=2000)
        checks, _ = correlate.analyse(badge_log(good_trace()), server)
        self.assertEqual(failures(checks), ["replace-server-paused-across-input"])

    def test_badge_verdict_must_pass(self):
        for verdict in ("RESULT FAIL 39/40 checks passed failed: home-taken",
                        "RESULT INCOMPLETE 38/38 checks passed incomplete: synthetic input"):
            checks, _ = correlate.analyse(badge_log(good_trace(), verdict=verdict), server_log())
            self.assertEqual(failures(checks), ["badge-result"])
        checks, _ = correlate.analyse(badge_log(good_trace())[:-1], server_log())
        self.assertEqual(failures(checks), ["badge-result"])

    def test_missing_scenario(self):
        checks, _ = correlate.analyse(["P08 1 ms nothing"], server_log())
        self.assertIn("replace-present", [n for n, ok, _ in checks if not ok])


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: Apache-2.0
"""The P08 timeline format, the replace-scenario checks and the correlator
against hand-written runs: one complete passing run with its fixture log,
and one mutation of it for each way the gate must fail closed."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import math
import random
import re
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import correlate  # noqa: E402
import zeniba_p08_trace as tr  # noqa: E402

DIGEST = "ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f"
RUN = "p8deadbeef"
REQUEST = RUN + "-main"
RAISE_REQUEST = RUN + "-raise"
OWNED_REQUEST = RUN + "-owned"
EXPECT = {"digest": DIGEST, "size": 65536, "request": REQUEST}
SESSION = "0123456789abcdef"
# Badge time = fixture time + OFFSET_US. Any value works; the correlator
# never assumes one.
OFFSET_US = -7_300_000
VERSION = correlate.EXPECTED_VERSION + " on 2026-12-01"

W1 = {"gen": 1, "token": "0a1b2c3d"}
W2 = {"gen": 2, "token": "12345678"}  # all digits: must stay a text token
W3 = {"gen": 3, "token": "11223344"}


def _n(t, slot, gen, reason, kind="stopped", cls=0, line=0):
    return (t, tr.NOTICE, {"kind": kind, "slot": slot, "gen": gen, "reason": reason, "cls": cls, "line": line})


# The traces below hold every event zeniba_p08.py records on a passing run,
# runtime notices included: a started notice before each fg_started,
# worker_started and worker_reclaimed, the foreground the previous scenario
# left stopped as replaced by the next launch, each scenario's worker
# stopped at its end and the last clock stopped when the run ends.


def good_trace():
    return [
        (1_000_000, tr.LINK_UP, {"joins": 1, "link_lost": 0, "state": "up"}),
        _n(1_005_000, 0, 1, "-", "started"),
        (1_010_000, tr.FG_STARTED, {"gen": 1, "app": "clock"}),
        _n(1_015_000, 1, 1, "-", "started"),
        (1_020_000, tr.WORKER_STARTED, dict(W1)),
        (1_021_000, tr.OPEN, dict(W1, request=REQUEST, op=1)),
        (1_175_000, tr.FIRST_BYTES, dict(W1, bytes=512)),
        (1_180_000, tr.REPLACE, {"from_gen": 1, "app": "buttons"}),
        _n(1_190_000, 0, 1, "replaced"),
        _n(1_195_000, 0, 2, "-", "started"),
        (1_200_000, tr.FG_STARTED, {"gen": 2, "app": "buttons"}),
        (4_000_000, tr.PRESS, {"seq": 1, "mask": 16, "synthetic": 0}),
        (4_004_000, tr.INPUT_HANDLED, {"gen": 2, "seq": 1}),
        (22_430_000, tr.FINAL_BYTES, dict(W1, bytes=65536, code=0)),
        (22_431_000, tr.DIGEST, dict(W1, sha=DIGEST, ok=1, header_ok=1)),
        (22_700_000, tr.SERVER_COUNT, {"request": REQUEST, "count": 1}),
        (22_800_000, tr.LINK_CHECK, {"joins": 1, "link_lost": 0, "state": "up", "samples": 4000, "down": 0,
                                     "gap_us": 9000}),
        _n(22_900_000, 1, 1, "requested"),
    ]


def raise_trace():
    return [
        _n(24_990_000, 0, 2, "replaced"),
        _n(24_995_000, 0, 3, "-", "started"),
        (25_000_000, tr.FG_STARTED, {"gen": 3, "app": "raiser"}),
        _n(25_005_000, 1, 2, "-", "started"),
        (25_010_000, tr.WORKER_STARTED, dict(W2)),
        (25_011_000, tr.OPEN, dict(W2, request=RAISE_REQUEST, op=2)),
        (25_120_000, tr.FIRST_BYTES, dict(W2, bytes=512)),
        _n(25_300_000, 0, 3, "raised", cls=6, line=9),
        (30_410_000, tr.FINAL_BYTES, dict(W2, bytes=65536, code=0)),
        (30_411_000, tr.DIGEST, dict(W2, sha=DIGEST, ok=1, header_ok=1)),
        (30_600_000, tr.SERVER_COUNT, {"request": RAISE_REQUEST, "count": 1}),
        _n(30_650_000, 0, 4, "-", "started"),
        (30_700_000, tr.FG_STARTED, {"gen": 4, "app": "clock"}),
        _n(30_800_000, 1, 2, "requested"),
    ]


def owned_trace():
    return [
        _n(39_990_000, 0, 4, "replaced"),
        _n(39_995_000, 0, 5, "-", "started"),
        (40_000_000, tr.FG_STARTED, {"gen": 5, "app": "owner"}),
        _n(40_050_000, 1, 3, "-", "started"),
        (40_100_000, tr.WORKER_STARTED, dict(W3)),
        (40_101_000, tr.OPEN, dict(W3, request=OWNED_REQUEST, op=3)),
        (40_220_000, tr.FIRST_BYTES, dict(W3, bytes=512)),
        (41_000_000, tr.REPLACE, {"from_gen": 5, "app": "clock"}),
        _n(41_040_000, 0, 5, "replaced"),
        _n(41_045_000, 1, 3, "owner-stopped"),
        _n(41_048_000, 0, 6, "-", "started"),
        (41_050_000, tr.FG_STARTED, {"gen": 6, "app": "clock"}),
        _n(41_390_000, 1, 4, "-", "started"),
        (41_400_000, tr.WORKER_RECLAIMED, {"gen": 4}),
        (41_700_000, tr.SERVER_COUNT, {"request": OWNED_REQUEST, "count": 1}),
        _n(41_800_000, 1, 4, "requested"),
    ]


def badboot_trace():
    return [
        _n(45_100_000, 1, 5, "start-failed", cls=6, line=2),
        _n(47_690_000, 1, 6, "-", "started"),
        (47_700_000, tr.WORKER_RECLAIMED, {"gen": 6}),
        _n(47_800_000, 1, 6, "requested"),
    ]


def home_trace():
    return [
        _n(49_990_000, 0, 6, "replaced"),
        _n(49_995_000, 0, 7, "-", "started"),
        (50_000_000, tr.FG_STARTED, {"gen": 7, "app": "long"}),
        (51_000_000, tr.HOME_PRESS, {"synthetic": 0}),
        (52_600_000, tr.HOME_TAKEN, {"gen": 7}),
        _n(53_190_000, 0, 7, "replaced"),
        _n(53_195_000, 0, 8, "-", "started"),
        (53_200_000, tr.FG_STARTED, {"gen": 8, "app": "clock"}),
        _n(53_300_000, 0, 8, "requested"),
    ]


TRACES = {"replace": good_trace, "raise": raise_trace, "owned": owned_trace, "badboot": badboot_trace,
          "home": home_trace}


def log(ms, text):
    return "P08 %7d ms %s" % (ms, text)


def badge_log(run=RUN, scenarios=correlate.SCENARIOS, traces=None, version=VERSION, power_on_run=1,
              verdict=None, extra_checks=(), synthetic=0):
    """A capture of one complete run with every check passing."""
    traces = traces or {}
    out = [log(0, "BEGIN run=%s power_on_run=%d release=1.29.0 version=%s" % (run, power_on_run, version)),
           log(1, "ZenibaOS P08 lifecycle gate, Pimoroni Tufty 2350 (ZenibaOS P08 lifecycle) with RP2350"),
           log(1, "IMAGE release=1.29.0 version=%s" % version),
           log(2, "BOARD init rtc=0 display=0 rtc_now=2026-12-01T10:00:00 status=0 utc_year=2026"),
           log(2, "CLOCK always-on timer kept utc_year=2026"),
           log(3, "RUN id=%s fixture=zeniba-fixture.test port=8443 size=65536 pause_ms=20000 control_pause_ms=4000 "
                  "owned_pause_ms=120000 interval_ms=20 owned_interval_ms=100 synthetic=%d" % (run, synthetic))]
    checks = list(correlate.RUN_CHECKS)
    out.append(log(4, "SETUP wrote 16 package files under /p08-0badc0de"))
    out.append(log(900, "MANIFEST size=65536 sha256=%s" % DIGEST))
    for s in scenarios:
        out.append(log(950, "SCENARIO %s" % s))
        out += [tr.fmt(*e) for e in (traces.get(s) or TRACES[s])()]
        checks += correlate.SCENARIO_CHECKS[s]
    out += [log(60000, "CLEANUP removed the fixture under /p08-0badc0de"),
            log(60000, "BOARD frames=420"),
            log(60001, "RADIO service polls=12000 gap_us_max=1600000 gap_active_us_max=40000 gaps_over_20ms=30 "
                       "gaps_over_50ms=12 gaps_over_100ms=9 poll_us_max=8000 join_ms=2100"),
            log(60001, "RADIO dispatch callback0_us_max=1500300 callback1_us_max=9000 gc_stopped0_us_max=12000 "
                       "gc_stopped1_us_max=11000"),
            log(60001, "LIMIT radio-gap unmeasured: the RADIO lines time core 0's service polls and callbacks, "
                       "not CYW43 driver servicing"),
            log(60001, "LIMIT association sampled: the link is read at each service poll, a drop shorter than "
                       "gap_active_us_max can go unseen"),
            log(60002, "MEM sram power_on_run=%d samples=590 sample_ms=100 static=217668 malloc_live_begin=30000 "
                       "malloc_live_max=52000 malloc_live_end=31000 arena_begin=60000 arena_end=64000 "
                       "arena_max_since_power_on=64000 heap_region=260000 stack0_watermark=5400" % power_on_run),
            log(60002, "MEM psram size=8388608 samples=12000 gc_heap=7000000 gc_used_begin=200000 "
                       "gc_used_max=1900000 gc_used_end=300000 gc_used_after_collect=150000 "
                       "runtime_gc_used_max=1800000 stack1_watermark=6000")]
    checks += list(extra_checks)
    out += [log(60003, "CHECK PASS %s detail" % n) for n in checks]
    out.append(log(60004, verdict or "RESULT PASS %d/%d checks passed" % (len(checks), len(checks))))
    out.append(log(60005, "END run=%s" % run))
    return out


def server_log(run=RUN, session=SESSION, offset_us=OFFSET_US, listening=True):
    """The fixture's records for the good run, in time order."""

    def at(badge_us):
        return round((badge_us - offset_us) / 1000.0, 1)

    def transfer(rid, req_us, chunk_us, pause_ms, end, end_us, end_fields, interval_ms=20):
        params = {"size": 65536, "seed": "zenibaos", "chunk": 1024, "first_pause_ms": pause_ms,
                  "interval_ms": interval_ms}
        return [
            {"t_ms": at(req_us), "event": "request", "request_id": rid, "count": 1, "repeat": False,
             "peer": "192.0.2.7", **params},
            {"t_ms": at(chunk_us), "event": "first_chunk", "request_id": rid, "bytes": 1024},
            {"t_ms": at(chunk_us + 100), "event": "pause", "request_id": rid, "ms": pause_ms},
            dict({"t_ms": at(end_us), "event": end, "request_id": rid, "count": 1}, **end_fields),
        ]

    recs = []
    if listening:
        recs.append({"t_ms": 0.0, "event": "listening", "bind": "0.0.0.0", "port": 8443, "variant": "good",
                     "state_dir": "/state", "generation": "g1"})
    # Each terminal comes no sooner than the fixture can send: its pause,
    # then 62 more chunk intervals for a complete body of 64 chunks, or one
    # interval before the failed third write of the owned body.
    recs += transfer(run + "-main", 1_150_000, 1_160_000, 20000, "complete", 22_420_000,
                     {"bytes": 65536, "sha256": DIGEST, "duration_ms": 21265.0})
    recs += transfer(run + "-raise", 25_100_000, 25_110_000, 4000, "complete", 30_400_000,
                     {"bytes": 65536, "sha256": DIGEST, "duration_ms": 5295.0})
    recs += transfer(run + "-owned", 40_200_000, 40_210_000, 120000, "aborted", 160_400_000,
                     {"bytes": 2048, "error": "BrokenPipeError"}, interval_ms=100)
    recs.sort(key=lambda r: r["t_ms"])
    for r in recs:
        r["session"] = session
    return recs


def failed(events, expect=EXPECT):
    return sorted(n for n, ok, _ in tr.evaluate_replacement(events, "replace", expect) if not ok)


def edit(events, name, **fields):
    return [(t, n, dict(f, **fields) if n == name else f) for t, n, f in events]


def retime(events, name, t_new):
    return sorted([(t_new if n == name else t, n, f) for t, n, f in events], key=lambda e: e[0])


def failures(checks):
    return sorted(n for n, ok, _ in checks if not ok)


def server_edit(recs, request, name, **fields):
    out = copy.deepcopy(recs)
    for r in out:
        if r.get("request_id") == request and r["event"] == name:
            r.update(fields)
    return out


class Format(unittest.TestCase):
    def test_round_trip(self):
        for ev in good_trace() + raise_trace():
            line = tr.fmt(*ev)
            self.assertTrue(line.startswith("P08 TL "))
            self.assertEqual(tr.parse("[12:00:00.123] " + line), ev)

    def test_digit_tokens_stay_text(self):
        ev, line = tr.record(5, tr.WORKER_STARTED, {"gen": 2, "token": "12345678"})
        self.assertEqual(ev[2]["token"], "12345678")
        self.assertEqual(tr.invalid([ev]), [])

    def test_record_normalises_booleans(self):
        ev, _line = tr.record(5, tr.DIGEST, dict(W1, sha=DIGEST, ok=True, header_ok=False))
        self.assertEqual((ev[2]["ok"], ev[2]["header_ok"]), (1, 0))
        self.assertEqual(tr.invalid([ev]), [])

    def test_rejects_other_lines(self):
        for line in ("P08    12 ms CHECK PASS x", "P08 TL x y", "P08 TL 12", "random"):
            self.assertIsNone(tr.parse(line))
        self.assertEqual(tr.parse("P08 TL -5 press seq=-1 mask=a")[2], {"seq": -1, "mask": "a"})

    def test_schema(self):
        good = [e for trace in TRACES.values() for e in trace()]
        self.assertEqual(tr.invalid(good), [])
        for bad in [
            (5, "mystery", {}),
            (-1, tr.HOME_TAKEN, {"gen": 1}),
            (5, tr.WORKER_STARTED, {"gen": 1}),
            (5, tr.WORKER_STARTED, {"gen": 1, "token": "xyz"}),
            (5, tr.WORKER_STARTED, {"gen": 0, "token": "0a1b2c3d"}),
            (5, tr.DIGEST, dict(W1, sha="None", ok=0, header_ok=0)),
            (5, tr.PRESS, {"seq": 1, "mask": 16, "synthetic": 2}),
            (5, tr.OPEN, dict(W1, request=REQUEST)),
            (5, tr.HOME_TAKEN, {"gen": 1, "extra": 1}),
        ]:
            self.assertTrue(tr.invalid([bad]), bad)


class Replacement(unittest.TestCase):
    def test_good_run_passes(self):
        checks = tr.evaluate_replacement(good_trace(), "replace", EXPECT)
        self.assertEqual([n for n, ok, _ in checks if not ok], [])
        self.assertEqual([n for n, _ok, _ in checks], ["replace-" + n for n in tr.REPLACE_CHECKS])

    def test_replacement_before_first_bytes_fails(self):
        self.assertIn("replace-first-bytes-before-replacement",
                      failed(retime(good_trace(), tr.REPLACE, 1_100_000)))

    def test_input_after_final_bytes_fails(self):
        ev = retime(retime(good_trace(), tr.INPUT_HANDLED, 22_430_500), tr.PRESS, 22_430_400)
        self.assertIn("replace-input-before-final-bytes", failed(ev))

    def test_input_to_the_old_foreground_does_not_count(self):
        self.assertIn("replace-events-present", failed(edit(good_trace(), tr.INPUT_HANDLED, gen=1)))

    def test_synthetic_press_fails_physical_check_only(self):
        self.assertEqual(failed(edit(good_trace(), tr.PRESS, synthetic=1)), ["replace-input-physical"])

    def test_new_worker_token_fails(self):
        self.assertEqual(failed(edit(good_trace(), tr.FINAL_BYTES, token="ffffffff")),
                         ["replace-worker-unchanged"])

    def test_press_before_the_replacement_fails(self):
        self.assertEqual(failed(retime(good_trace(), tr.PRESS, 1_179_000)), ["replace-press-after-replacement"])

    def test_original_and_replacement_foregrounds(self):
        ev = [(t, n, dict(f, app="owner") if n == tr.FG_STARTED and f["gen"] == 1 else f) for t, n, f in good_trace()]
        self.assertEqual(failed(ev), ["replace-original-foreground"])
        ev = [(t, n, dict(f, app="clock") if n == tr.FG_STARTED and f["gen"] == 2 else f) for t, n, f in good_trace()]
        self.assertEqual(failed(ev), ["replace-replacement-foreground"])

    def test_duplicate_events_are_ambiguous(self):
        ev = good_trace() + [(1_300_000, tr.REPLACE, {"from_gen": 2, "app": "buttons"})]
        self.assertIn("replace-events-unique", failed(ev))
        ev = good_trace() + [(1_022_000, tr.OPEN, dict(W1, request=REQUEST, op=4))]
        self.assertIn("replace-events-unique", failed(ev))

    def test_untyped_event_fails(self):
        self.assertIn("replace-typed", failed(edit(good_trace(), tr.DIGEST, sha="None")))
        self.assertIn("replace-typed", failed(edit(good_trace(), tr.OPEN, op=0)))

    def test_digest_and_size(self):
        self.assertIn("replace-digest", failed(edit(good_trace(), tr.DIGEST, sha="00" * 32, ok=0)))
        self.assertIn("replace-digest", failed(edit(good_trace(), tr.DIGEST, header_ok=0)))
        self.assertIn("replace-bytes", failed(edit(good_trace(), tr.FINAL_BYTES, bytes=60000)))
        self.assertIn("replace-bytes", failed(edit(good_trace(), tr.FINAL_BYTES, code=9)))

    def test_repeated_request_fails(self):
        self.assertEqual(failed(edit(good_trace(), tr.SERVER_COUNT, count=2)), ["replace-one-server-request"])

    def test_link_counters(self):
        for fields in ({"link_lost": 1}, {"joins": 2}, {"down": 1}, {"samples": 0}, {"state": "lost"}):
            self.assertEqual(failed(edit(good_trace(), tr.LINK_CHECK, **fields)),
                             ["replace-link-counters-unchanged"], fields)

    def test_missing_events(self):
        ev = [e for e in good_trace() if e[1] != tr.FIRST_BYTES]
        self.assertEqual(failed(ev), ["replace-events-present", "replace-events-unique"])


def analyse(badge=None, server=None, **kw):
    return correlate.analyse(badge if badge is not None else badge_log(),
                             server if server is not None else server_log(), **kw)


class Correlate(unittest.TestCase):
    def assertFails(self, checks, *names):
        bad = failures(checks)
        for name in names:
            self.assertIn(name, bad)
        return bad

    def test_good_run(self):
        checks, merged = analyse()
        self.assertEqual(failures(checks), [], [c for c in checks if not c[1]])
        self.assertIn("badge RESULT PASS", merged[0])
        names = [n for n, _ok, _d in checks]
        for name in ("run-bounded", "image-identity", "badge-checks", "run-metrics", "fixture-session",
                     "fixture-common-offset", "owned-server-terminal", "replace-server-paused-across-input",
                     "raise-identity", "owned-identity", "badboot-identity", "home-identity"):
            self.assertIn(name, names)
        # The merged timeline puts each fixture record at the latest badge
        # time the bounds allow: the first chunk before the handled press,
        # and the complete no later than the worker's final bytes plus the
        # stamping and rounding allowance.
        at = dict(((w[2], w[3], w[4]), float(w[0])) for w in (line.split() for line in merged[1:]))
        self.assertLess(at[("server", "main", "first_chunk")], at[("badge", "replace", "input_handled")])
        self.assertLessEqual(at[("server", "main", "complete")],
                             at[("badge", "replace", "final_bytes")]
                             + (correlate.TOLERANCE_US + 2 * correlate.ROUND_US) / 1000.0 + 1.0)

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            badge = Path(d) / "run.log"
            fixture = Path(d) / "good.jsonl"
            badge.write_text("\n".join(["MicroPython banner", ">>> "] + badge_log()) + "\n")
            fixture.write_text("\n".join(json.dumps(r) for r in server_log()) + "\n")
            self.assertEqual(correlate.main(["--badge", str(badge), "--fixture", str(fixture),
                                             "--out", str(Path(d) / "m.txt")]), 0)
            badge.write_text("\n".join(badge_log(scenarios=("replace",))) + "\n")
            self.assertEqual(correlate.main(["--badge", str(badge), "--fixture", str(fixture)]), 1)
            fixture.write_text("[1, 2]\n")
            self.assertEqual(correlate.main(["--badge", str(badge), "--fixture", str(fixture)]), 2)

    # ---- partial and mixed runs ----

    def test_replace_only_run_with_pass_verdict_fails(self):
        """A capture with only the replace scenario and a RESULT PASS that
        counts its own checks is not a passing run."""
        badge = badge_log(scenarios=("replace",))
        server = [r for r in server_log() if r.get("request_id") in (None, REQUEST)]
        checks, _ = analyse(badge, server)
        self.assertFails(checks, "badge-scenarios", "badge-checks", "raise-identity", "owned-identity",
                         "run-requests")
        # The replace scenario itself is consistent. Only the pause check,
        # which needs one offset for every transfer of the run, fails.
        self.assertEqual([n for n in failures(checks) if n.startswith("replace-")],
                         ["replace-server-paused-across-input"])

    def test_two_runs_in_one_capture_fail(self):
        checks, _ = analyse(badge_log() + badge_log(run="p8cafef00d"))
        self.assertEqual(failures(checks), ["run-bounded"])

    def test_mixed_runs_fail(self):
        """Scenarios of another run spliced into this one: the other run's
        events carry its own request IDs and the fixture has no records of
        them in this run's session."""
        other = "p8cafef00d"
        lines = badge_log()
        i = lines.index(log(950, "SCENARIO raise"))
        k = lines.index(log(60000, "CLEANUP removed the fixture under /p08-0badc0de"))
        spliced = lines[:i] + [line.replace(RUN + "-", other + "-") for line in lines[i:k]] + lines[k:]
        server = server_log() + server_log(run=other, session="fedcba9876543210")
        checks, _ = analyse(spliced, server)
        self.assertEqual(failures(checks), [
            "fixture-common-offset", "owned-causal-order", "owned-identity", "owned-lifecycle", "raise-causal-order",
            "raise-identity", "raise-lifecycle", "replace-server-paused-across-input"])

    def test_fixture_records_from_two_sessions_fail(self):
        """The raise request logged by a restarted fixture: its times count
        from another zero, so the run is rejected rather than aligned."""
        server = server_log()
        restarted = [dict(r, session="fedcba9876543210") for r in server if r.get("request_id") == RAISE_REQUEST]
        listening = dict(server[0], session="fedcba9876543210")
        server = [r for r in server if r.get("request_id") != RAISE_REQUEST] + [listening] + restarted
        checks, _ = analyse(server=server)
        self.assertFails(checks, "fixture-session")

    def test_records_without_session_fail(self):
        server = [{k: v for k, v in r.items() if k != "session"} for r in server_log()]
        checks, _ = analyse(server=server)
        self.assertFails(checks, "fixture-session")

    def test_output_outside_the_run_fails(self):
        checks, _ = analyse(badge_log() + [tr.fmt(70_000_000, tr.HOME_TAKEN, {"gen": 9})])
        self.assertEqual(failures(checks), ["run-bounded"])
        checks, _ = analyse(badge_log()[:-1])
        self.assertEqual(failures(checks), ["run-bounded"])

    def test_wrong_image_fails(self):
        checks, _ = analyse(badge_log(version="bw-1.29.0-gc-zenibaos-p07 on 2026-12-01"))
        self.assertEqual(failures(checks), ["image-identity"])

    def test_badge_checks_must_all_pass(self):
        badge = badge_log()
        badge = [line.replace("CHECK PASS home-taken", "CHECK FAIL home-taken") for line in badge]
        checks, _ = analyse(badge)
        self.assertEqual(failures(checks), ["badge-checks"])
        badge = [line.replace("CHECK PASS home-taken", "CHECK SKIP home-taken") for line in badge_log()]
        self.assertEqual(failures(analyse(badge)[0]), ["badge-checks"])
        badge = [line for line in badge_log() if "CHECK PASS home-garbage" not in line]
        self.assertEqual(failures(analyse(badge)[0]), ["badge-checks", "badge-result"])
        checks, _ = analyse(badge_log(extra_checks=("home-taken",)))
        self.assertIn("badge-checks", failures(checks))

    def test_badge_verdict_must_pass(self):
        for verdict in ("RESULT FAIL 79/80 checks passed failed: home-taken",
                        "RESULT INCOMPLETE 78/78 checks passed incomplete: synthetic input",
                        "RESULT PASS 3/3 checks passed"):
            checks, _ = analyse(badge_log(verdict=verdict))
            self.assertEqual(failures(checks), ["badge-result"], verdict)

    def test_metrics_and_limits_required(self):
        for prefix in ("RADIO service", "MEM sram", "MEM psram", "LIMIT radio-gap"):
            badge = [line for line in badge_log() if (" ms %s" % prefix) not in line]
            self.assertEqual(failures(analyse(badge)[0]), ["run-metrics"], prefix)
        badge = [line for line in badge_log() if " ms CLEANUP" not in line]
        self.assertEqual(failures(analyse(badge)[0]), ["cleanup-record", "run-metrics"])
        badge = [line.replace("samples=590", "samples=0") for line in badge_log()]
        self.assertEqual(failures(analyse(badge)[0]), ["run-metrics"])
        badge = [line.replace("malloc_live_max=52000", "malloc_live_max=None") for line in badge_log()]
        self.assertEqual(failures(analyse(badge)[0]), ["run-metrics"])
        # A MEM line from another power-on run.
        badge = [line.replace("MEM sram power_on_run=1", "MEM sram power_on_run=2") for line in badge_log()]
        self.assertEqual(failures(analyse(badge)[0]), ["run-metrics"])

    def test_synthetic_input_fails(self):
        traces = {"home": lambda: edit(home_trace(), tr.HOME_PRESS, synthetic=1)}
        checks, _ = analyse(badge_log(traces=traces))
        self.assertFails(checks, "input-physical-all", "home-identity")
        checks, _ = analyse(badge_log(synthetic=1))
        self.assertFails(checks, "run-config")
        traces = {"replace": lambda: edit(good_trace(), tr.PRESS, synthetic=1)}
        checks, _ = analyse(badge_log(traces=traces))
        self.assertFails(checks, "input-physical-all", "replace-input-physical")

    def test_scenario_identity(self):
        cases = {
            "raise": lambda: edit(raise_trace(), tr.FINAL_BYTES, token="ffffffff"),
            "owned": lambda: [e for e in owned_trace() if e[1] != tr.WORKER_RECLAIMED],
            "badboot": lambda: edit(badboot_trace(), tr.WORKER_RECLAIMED, gen=5),
            "home": lambda: edit(home_trace(), tr.HOME_TAKEN, gen=8),
        }
        for name, trace in cases.items():
            checks, _ = analyse(badge_log(traces={name: trace}))
            self.assertIn("%s-identity" % name, failures(checks), name)
        # The owned worker must never reach its final bytes.
        extra = owned_trace() + [(41_100_000, tr.FINAL_BYTES, dict(W3, bytes=65536, code=0))]
        checks, _ = analyse(badge_log(traces={"owned": lambda: extra}))
        self.assertFails(checks, "owned-identity", "owned-server-terminal")
        # The raise notice must land between the worker's first and final bytes.
        late = [(30_420_000, n, f) if n == tr.NOTICE else (t, n, f) for t, n, f in raise_trace()]
        checks, _ = analyse(badge_log(traces={"raise": lambda: late}))
        self.assertIn("raise-identity", failures(checks))

    # ---- the reviewer's fixture mutations ----

    def test_count_two_fails(self):
        checks, _ = analyse(server=server_edit(server_log(), REQUEST, "request", count=2, repeat=True))
        self.assertFails(checks, "replace-server-request")
        checks, _ = analyse(server=server_edit(server_log(), REQUEST, "complete", count=2))
        self.assertFails(checks, "replace-server-terminal")

    def test_complete_length_one_fails(self):
        checks, _ = analyse(server=server_edit(server_log(), REQUEST, "complete", bytes=1))
        self.assertEqual(failures(checks), ["replace-server-terminal"])

    def test_reversed_timestamps_fail(self):
        recs = server_log()
        req = next(r for r in recs if r.get("request_id") == REQUEST and r["event"] == "request")
        chunk = next(r for r in recs if r.get("request_id") == REQUEST and r["event"] == "first_chunk")
        req["t_ms"], chunk["t_ms"] = chunk["t_ms"], req["t_ms"]
        checks, _ = analyse(server=recs)
        self.assertFails(checks, "replace-server-order")
        # File order against time order.
        recs = server_log()
        i = next(i for i, r in enumerate(recs) if r.get("request_id") == RAISE_REQUEST and r["event"] == "complete")
        recs[i], recs[i - 1] = recs[i - 1], recs[i]
        checks, _ = analyse(server=recs)
        self.assertFails(checks, "fixture-monotonic")

    def test_missing_terminal_fails(self):
        for request, event, name in ((REQUEST, "complete", "replace-server-terminal"),
                                     (OWNED_REQUEST, "aborted", "owned-server-terminal")):
            recs = [r for r in server_log() if not (r.get("request_id") == request and r["event"] == event)]
            checks, _ = analyse(server=recs)
            self.assertFails(checks, name)

    def test_owned_transfer_must_be_aborted(self):
        recs = server_edit(server_log(), OWNED_REQUEST, "aborted", event="complete", bytes=65536, sha256=DIGEST)
        checks, _ = analyse(server=recs)
        # Sending the rest of the owned body would also take 62 intervals of
        # 100 ms after the pause, longer than the record allows.
        self.assertEqual(failures(checks), ["owned-server-order", "owned-server-terminal"])
        recs = server_edit(recs, OWNED_REQUEST, "complete", t_ms=round((126_400_000 + 40_210_000 - OFFSET_US) / 1000.0, 1),
                           duration_ms=126_300.0)
        recs.sort(key=lambda r: r["t_ms"])
        self.assertEqual(failures(analyse(server=recs)[0]), ["owned-server-terminal"])
        # An abort after the whole body is no abort, and 64 chunks could not
        # have gone out by then either.
        recs = server_edit(server_log(), OWNED_REQUEST, "aborted", bytes=65536)
        self.assertEqual(failures(analyse(server=recs)[0]), ["owned-server-order", "owned-server-terminal"])

    def test_shifted_owned_timestamps_fail(self):
        """Each transfer alone stays causally consistent when its records
        move 2 s later, but no single clock offset fits all three."""
        recs = copy.deepcopy(server_log())
        for r in recs:
            if r.get("request_id") == OWNED_REQUEST:
                r["t_ms"] = round(r["t_ms"] + 2000, 1)
        recs.sort(key=lambda r: r["t_ms"])
        checks, _ = analyse(server=recs)
        self.assertEqual(failures(checks), ["fixture-common-offset", "replace-server-paused-across-input"])

    def test_clocks_that_contradict_causality_fail(self):
        # The fixture reports the request 200 ms earlier: its request to
        # first chunk now takes longer than the badge's open to first bytes.
        recs = server_edit(server_log(), REQUEST, "request",
                           t_ms=round((1_150_000 - 200_000 - OFFSET_US) / 1000.0, 1))
        checks, _ = analyse(server=recs)
        self.assertFails(checks, "replace-causal-order")

    def test_pause_must_span_the_handled_press(self):
        # A 2 s pause ended long before the press at 4.0 s was handled.
        checks, _ = analyse(badge_log(), server_edit(server_log(), REQUEST, "pause", ms=2000))
        self.assertFails(checks, "replace-server-paused-across-input", "replace-server-pause")
        # The configured pause, but the press came after it ended.
        late = retime(retime(good_trace(), tr.PRESS, 21_100_000), tr.INPUT_HANDLED, 21_104_000)
        checks, _ = analyse(badge_log(traces={"replace": lambda: late}))
        self.assertEqual(failures(checks), ["replace-server-paused-across-input"])

    def test_wrong_request_parameters_fail(self):
        for fields in ({"size": 1024}, {"seed": "other"}, {"first_pause_ms": 0}, {"interval_ms": 100},
                       {"interval_ms": 0}):
            checks, _ = analyse(server=server_edit(server_log(), RAISE_REQUEST, "request", **fields))
            self.assertIn("raise-server-request", failures(checks), fields)
        # An unpaced owned body can finish into the kernel before the reset.
        checks, _ = analyse(server=server_edit(server_log(), OWNED_REQUEST, "request", interval_ms=20))
        self.assertEqual(failures(checks), ["owned-server-request"])

    def test_first_chunk_must_match(self):
        checks, _ = analyse(server=server_edit(server_log(), REQUEST, "first_chunk", bytes=100))
        self.assertIn("replace-server-first-chunk", failures(checks))

    def test_unknown_or_repeated_request_of_the_run_fails(self):
        extra = server_log() + [{"t_ms": 999_999.0, "session": SESSION, "event": "request",
                                 "request_id": RUN + "-retry", "count": 1, "repeat": False}]
        self.assertIn("run-requests", failures(analyse(server=extra)[0]))
        rep = copy.deepcopy(server_log())
        rep.append(dict(next(r for r in rep if r["event"] == "request"), t_ms=999_999.0, count=2, repeat=True))
        rep.append({"t_ms": 999_999.0, "session": SESSION, "event": "repeat_detected", "request_id": REQUEST,
                    "count": 2})
        self.assertFails(analyse(server=rep)[0], "run-requests", "replace-server-request")


def shifted(recs, request, ms):
    out = copy.deepcopy(recs)
    for r in out:
        if r.get("request_id") == request:
            r["t_ms"] = round(r["t_ms"] + ms, 1)
    out.sort(key=lambda r: r["t_ms"])
    return out


def detail(checks, name):
    return next(d for n, _ok, d in checks if n == name)


def replace_badge(trace):
    return badge_log(traces={"replace": lambda: trace})


class BadgeRecords(unittest.TestCase):
    """Each of these passed the e04909b correlator: it read only the badge's
    CHECK summaries for them, or did not look at all."""

    def only(self, badge, *names):
        self.assertEqual(failures(analyse(badge)[0]), sorted(names))

    def test_board_init_must_succeed(self):
        for old, new in (("BOARD init rtc=0", "BOARD init rtc=3"),
                         ("display=0 rtc_now", "display=1 rtc_now"),
                         ("status=0 utc_year=2026", "status=1 utc_year=2026"),
                         ("rtc_now=2026-12-01T10:00:00", "rtc_now=2021-01-01T00:00:00"),
                         ("CLOCK always-on timer kept utc_year=2026", "CLOCK always-on timer unset utc_year=2021"),
                         ("CLOCK always-on timer kept utc_year=2026", "CLOCK always-on timer kept utc_year=2021"),
                         ("BOARD frames=420", "BOARD frames=0")):
            self.only([line.replace(old, new) for line in badge_log()], "board-record")
        for gone in ("BOARD init", "CLOCK always-on", "BOARD frames="):
            self.only([line for line in badge_log() if (" ms %s" % gone) not in line], "board-record")

    def test_cleanup_must_remove_the_run_fixture(self):
        for old, new in (("/p08-0badc0de\n", "/p08-0badc0de; left /p08-0badc0de/main.py\n"),
                         ("under /p08-0badc0de\n", "under /p08-0badc0df\n")):
            badge = [(line + "\n").replace(old, new).rstrip("\n") if " ms CLEANUP" in line else line
                     for line in badge_log()]
            self.only(badge, "cleanup-record")
        self.only([line for line in badge_log() if " ms SETUP" not in line], "cleanup-record")
        badge = [line.replace("SETUP wrote 16 package files under /p08-0badc0de", "SETUP wrote 16 package files under /")
                 for line in badge_log()]
        self.only([line.replace("fixture under /p08-0badc0de", "fixture under /") for line in badge], "cleanup-record")

    def test_home_stops_the_held_foreground_and_starts_a_clock(self):
        cases = (
            [e for e in home_trace() if e[1] != tr.NOTICE],
            edit(home_trace(), tr.NOTICE, reason="raised"),
            [e for e in home_trace() if not (e[1] == tr.FG_STARTED and e[2]["app"] == "clock")],
            # The clock started before Home took the long foreground.
            [(51_500_000, n, f) if n == tr.FG_STARTED and f["app"] == "clock" else (t, n, f)
             for t, n, f in home_trace()],
            # The notice came before Home took the foreground.
            [(52_000_000, n, f) if n == tr.NOTICE else (t, n, f) for t, n, f in home_trace()],
        )
        for trace in cases:
            checks, _ = analyse(badge_log(traces={"home": lambda trace=trace: sorted(trace, key=lambda e: e[0])}))
            self.assertIn("home-identity", failures(checks), trace)

    def test_owned_child_stops_during_its_download(self):
        def moved_child(t_new):
            return moved(owned_trace(), tr.NOTICE, t_new, reason="owner-stopped")

        # Stopped before its first bytes, or before its owner was replaced.
        for t_new in (40_200_000, 40_900_000):
            checks, _ = analyse(badge_log(traces={"owned": lambda t_new=t_new: moved_child(t_new)}))
            self.assertEqual(failures(checks), ["owned-identity", "owned-lifecycle"], t_new)
        # The owner's own stop is missing, or has another reason.
        for trace in (without(owned_trace(), tr.NOTICE, slot=0, gen=5, kind="stopped"),
                      edit_one(owned_trace(), tr.NOTICE, {"slot": 0, "gen": 5, "kind": "stopped"}, reason="raised")):
            checks, _ = analyse(badge_log(traces={"owned": lambda trace=trace: trace}))
            self.assertEqual(failures(checks), ["owned-identity", "owned-lifecycle"])

    def test_scenarios_follow_one_another(self):
        # badboot recorded before owned's last event.
        early = [(t - 4_000_000, n, f) for t, n, f in badboot_trace()]
        self.only(badge_log(traces={"badboot": lambda: early}), "scenario-boundaries")
        # badboot's failed worker reuses an older generation: owned's
        # reclaimed worker's.
        old_gen = edit_one(badboot_trace(), tr.NOTICE, {"reason": "start-failed"}, gen=4)
        self.only(badge_log(traces={"badboot": lambda: old_gen}), "scenario-boundaries", "badboot-lifecycle")
        # home starts a foreground generation that raise already used.
        home = [(t, n, dict(f, gen=3) if f.get("gen") == 7 else f) for t, n, f in home_trace()]
        self.only(badge_log(traces={"home": lambda: home}), "scenario-boundaries", "home-lifecycle")
        # An empty badboot scenario.
        checks, _ = analyse(badge_log(traces={"badboot": lambda: []}))
        self.assertEqual(sorted(set(failures(checks)) & {"scenario-boundaries", "badboot-identity"}),
                         ["badboot-identity", "scenario-boundaries"])

    def test_badboot_leaves_the_foreground_alone(self):
        trace = badboot_trace() + [(46_000_000, tr.NOTICE, {"kind": "stopped", "slot": 0, "gen": 6,
                                                            "reason": "raised", "cls": 6, "line": 1})]
        checks, _ = analyse(badge_log(traces={"badboot": lambda: sorted(trace, key=lambda e: e[0])}))
        self.assertEqual(failures(checks), ["badboot-identity", "badboot-lifecycle"])


def notice(t, slot, gen, reason, kind="stopped"):
    return (t, tr.NOTICE, {"kind": kind, "slot": slot, "gen": gen, "reason": reason, "cls": 0, "line": 0})


def without(trace, name, **match):
    """The trace less the one event that matches."""
    hits = [e for e in trace if e[1] == name and all(e[2].get(k) == v for k, v in match.items())]
    assert len(hits) == 1, hits
    return [e for e in trace if e is not hits[0]]


def edit_one(trace, name, match, **fields):
    """The trace with the one event that matches edited."""
    hits = [e for e in trace if e[1] == name and all(e[2].get(k) == v for k, v in match.items())]
    assert len(hits) == 1, hits
    return [(e[0], e[1], dict(e[2], **fields)) if e is hits[0] else e for e in trace]


def moved(trace, name, t_new, **match):
    hits = [e for e in trace if e[1] == name and all(e[2].get(k) == v for k, v in match.items())]
    assert len(hits) == 1, hits
    return sorted([(t_new, e[1], e[2]) if e is hits[0] else e for e in trace], key=lambda e: e[0])


class CausalRecords(unittest.TestCase):
    """Each record a scenario needs, removed or put out of order one at a
    time. The rest of the run stays valid, so exactly the scenario's own
    check fails, and the untouched run passes."""

    def fails(self, scenario, trace):
        checks, _ = analyse(badge_log(traces={scenario: lambda: trace}))
        return failures(checks)

    def test_untouched_run_passes(self):
        self.assertEqual(failures(analyse()[0]), [])

    def test_every_scripted_record_is_required(self):
        """Each system-loop record of a scenario, runtime notices included,
        removed one at a time: that scenario's lifecycle fails."""
        for scenario, make in TRACES.items():
            trace = make()
            for e in trace:
                if e[1] not in correlate.SCRIPTED:
                    continue
                less = [x for x in trace if x is not e]
                self.assertIn("%s-lifecycle" % scenario, self.fails(scenario, less), (scenario, e))

    def test_replace_records(self):
        stop = {"slot": 0, "gen": 1, "kind": "stopped"}
        cases = {
            "no replaced notice": without(good_trace(), tr.NOTICE, **stop),
            "notice reason": edit_one(good_trace(), tr.NOTICE, stop, reason="raised"),
            "notice before replace": moved(good_trace(), tr.NOTICE, 1_177_000, **stop),
            "notice after new foreground": moved(good_trace(), tr.NOTICE, 1_300_000, **stop),
            "two notices": sorted(good_trace() + [notice(1_192_000, 0, 1, "replaced")], key=lambda e: e[0]),
        }
        for what, trace in cases.items():
            self.assertEqual(self.fails("replace", trace), ["replace-lifecycle", "replace-replaced-notice"], what)
        worker_stop = {"slot": 1, "gen": 1, "kind": "stopped"}
        cases = {
            "count before digest": moved(good_trace(), tr.SERVER_COUNT, 22_430_500),
            "link check before count": moved(good_trace(), tr.LINK_CHECK, 22_650_000),
            "worker stopped before link check": moved(good_trace(), tr.NOTICE, 22_750_000, **worker_stop),
            "new foreground stopped": sorted(good_trace() + [notice(22_750_000, 0, 2, "raised")],
                                             key=lambda e: e[0]),
        }
        for what, trace in cases.items():
            self.assertEqual(self.fails("replace", trace), ["replace-end-order", "replace-lifecycle"], what)

    def test_raise_records(self):
        raised = {"slot": 0, "gen": 3, "kind": "stopped"}
        both = ["raise-identity", "raise-lifecycle"]
        cases = {
            # The worker's final bytes carry its own timestamp, so only the
            # identity check sees this one.
            "digest before final bytes": (moved(raise_trace(), tr.DIGEST, 30_405_000), ["raise-identity"]),
            "clock before the count": (moved(raise_trace(), tr.FG_STARTED, 30_500_000, app="clock"), both),
            "count before the digest": (moved(raise_trace(), tr.SERVER_COUNT, 30_410_500), both),
            "count missing": (without(raise_trace(), tr.SERVER_COUNT), both),
            "count of another request": (edit(raise_trace(), tr.SERVER_COUNT, request=REQUEST), both),
            "two counts": (sorted(raise_trace() + [(30_620_000, tr.SERVER_COUNT, {"request": RAISE_REQUEST,
                                                                                  "count": 1})],
                                  key=lambda e: e[0]), both),
            "raised notice missing": (without(raise_trace(), tr.NOTICE, **raised), both),
            "raised notice twice": (sorted(raise_trace() + [notice(25_400_000, 0, 3, "raised")],
                                           key=lambda e: e[0]), both),
            "worker before raiser": (moved(raise_trace(), tr.WORKER_STARTED, 24_990_000), both),
            "worker stopped before the clock": (moved(raise_trace(), tr.NOTICE, 30_620_000, slot=1, gen=2,
                                                      kind="stopped"), both),
            "a replace event": (sorted(raise_trace() + [(25_200_000, tr.REPLACE, {"from_gen": 3, "app": "clock"})],
                                       key=lambda e: e[0]), both),
        }
        for what, (trace, want) in cases.items():
            self.assertEqual(self.fails("raise", trace), want, what)

    def test_owned_records(self):
        owner = {"slot": 0, "gen": 5, "kind": "stopped"}
        child = {"slot": 1, "gen": 3, "kind": "stopped"}
        both = ["owned-identity", "owned-lifecycle"]
        cases = {
            "owner notice missing": without(owned_trace(), tr.NOTICE, **owner),
            "owner notice after the clock": moved(owned_trace(), tr.NOTICE, 41_055_000, **owner),
            "owner notice before replace": moved(owned_trace(), tr.NOTICE, 40_990_000, **owner),
            "child notice missing": without(owned_trace(), tr.NOTICE, **child),
            "child notice twice": sorted(owned_trace() + [notice(41_046_000, 1, 3, "owner-stopped")],
                                         key=lambda e: e[0]),
            "count before reclaim": moved(owned_trace(), tr.SERVER_COUNT, 41_300_000),
            "count missing": without(owned_trace(), tr.SERVER_COUNT),
            "count of another request": edit(owned_trace(), tr.SERVER_COUNT, request=RAISE_REQUEST),
            "worker before owner": moved(owned_trace(), tr.WORKER_STARTED, 39_990_000),
            "replace of another generation": edit(owned_trace(), tr.REPLACE, from_gen=4),
        }
        for what, trace in cases.items():
            self.assertEqual(self.fails("owned", trace), both, what)

    def test_badboot_and_home_records(self):
        cases = {
            "worker stopped before reclaim": sorted(badboot_trace() + [notice(46_000_000, 1, 4, "requested")],
                                                    key=lambda e: e[0]),
            "reclaim missing": without(badboot_trace(), tr.WORKER_RECLAIMED),
            "a server count": badboot_trace() + [(47_750_000, tr.SERVER_COUNT, {"request": REQUEST, "count": 1})],
        }
        for what, trace in cases.items():
            self.assertEqual(self.fails("badboot", trace), ["badboot-identity", "badboot-lifecycle"], what)
        cases = {
            "held stop twice": sorted(home_trace() + [notice(53_192_000, 0, 7, "replaced")], key=lambda e: e[0]),
            "clock before the stop": moved(home_trace(), tr.FG_STARTED, 53_100_000, app="clock"),
            "home taken missing": without(home_trace(), tr.HOME_TAKEN),
        }
        for what, trace in cases.items():
            self.assertEqual(self.fails("home", trace), ["home-identity", "home-lifecycle"], what)


class Lifecycle(unittest.TestCase):
    """The foreground and worker transitions zeniba_p08.py and the
    supervisor produce, across scenario boundaries. The first three cases
    are the independent review's mutations of cd397df, which passed it."""

    def fails(self, **traces):
        checks, _ = analyse(badge_log(traces=dict((s, lambda t=t: t) for s, t in traces.items())))
        return failures(checks)

    def test_review_owned_clock_after_reclaim_and_count(self):
        # The owned scenario's clock recorded after the worker reclaim and
        # the server count, re-sorted or left in file order.
        late = moved(owned_trace(), tr.FG_STARTED, 41_800_000, app="clock")
        self.assertEqual(self.fails(owned=late), ["owned-lifecycle"])
        in_place = [(41_800_000, n, f) if n == tr.FG_STARTED and f["app"] == "clock" else (t, n, f)
                    for t, n, f in owned_trace()]
        self.assertEqual(self.fails(owned=in_place), ["owned-lifecycle"])
        self.assertIn("time-falls", detail(analyse(badge_log(traces={"owned": lambda: in_place}))[0],
                                           "owned-lifecycle"))

    def test_review_owned_clock_raised_at_the_end(self):
        trace = owned_trace() + [notice(41_900_000, 0, 6, "raised")]
        self.assertEqual(self.fails(owned=trace), ["owned-lifecycle"])
        trace = owned_trace() + [(41_900_000, tr.NOTICE, {"kind": "stopped", "slot": 0, "gen": 6, "reason": "raised",
                                                          "cls": 6, "line": 3})]
        self.assertEqual(self.fails(owned=trace), ["owned-lifecycle"])

    def test_review_replace_after_the_last_home_clock(self):
        for t in (53_250_000, 53_400_000):
            trace = sorted(home_trace() + [(t, tr.REPLACE, {"from_gen": 8, "app": "buttons"})], key=lambda e: e[0])
            self.assertEqual(self.fails(home=trace), ["home-lifecycle"], t)

    def test_home_end(self):
        end = {"slot": 0, "gen": 8, "kind": "stopped"}
        cases = {
            "last clock never stopped": without(home_trace(), tr.NOTICE, **end),
            "last clock replaced": edit_one(home_trace(), tr.NOTICE, end, reason="replaced"),
            "last clock raised": edit_one(home_trace(), tr.NOTICE, end, reason="raised", cls=6, line=4),
            "a foreground after the end": home_trace() + [notice(53_400_000, 0, 9, "-", "started"),
                                                          (53_410_000, tr.FG_STARTED, {"gen": 9, "app": "clock"})],
            "a worker after the end": home_trace() + [notice(53_400_000, 1, 7, "-", "started")],
            "home taken twice": sorted(home_trace() + [(52_700_000, tr.HOME_TAKEN, {"gen": 7})], key=lambda e: e[0]),
        }
        for what, trace in cases.items():
            self.assertIn("home-lifecycle", self.fails(home=trace), what)

    def test_owned_to_badboot_to_home(self):
        """badboot leaves owned's clock running and home replaces exactly
        that one."""
        incoming = {"slot": 0, "kind": "stopped", "reason": "replaced", "gen": 6}
        cases = {
            "badboot restarts the clock": (sorted(badboot_trace() + [
                notice(45_000_000, 0, 6, "replaced"), notice(45_010_000, 0, 7, "-", "started"),
                (45_020_000, tr.FG_STARTED, {"gen": 7, "app": "clock"})], key=lambda e: e[0]), "badboot"),
            "badboot stops the clock": (sorted(badboot_trace() + [notice(46_000_000, 0, 6, "requested")],
                                               key=lambda e: e[0]), "badboot"),
            "home stops another generation": (edit_one(home_trace(), tr.NOTICE, incoming, gen=5), "home"),
            "home stops nothing": (without(home_trace(), tr.NOTICE, **incoming), "home"),
        }
        for what, (trace, scenario) in cases.items():
            self.assertIn("%s-lifecycle" % scenario, self.fails(**{scenario: trace}), what)
        # The owned clock already stopped as raised, home has nothing to
        # replace: both scenarios fail.
        owned = owned_trace() + [(41_900_000, tr.NOTICE, {"kind": "stopped", "slot": 0, "gen": 6,
                                                          "reason": "raised", "cls": 6, "line": 3})]
        home = without(home_trace(), tr.NOTICE, **incoming)
        got = self.fails(owned=owned, home=home)
        self.assertIn("owned-lifecycle", got)
        self.assertIn("home-lifecycle", got)

    def test_scenario_handover(self):
        """Each scenario starts by stopping the foreground the previous
        one left, by generation."""
        cases = {
            "raise stops the clock instead of the buttons": (
                "raise", edit_one(raise_trace(), tr.NOTICE, {"slot": 0, "gen": 2}, gen=1)),
            "raise stops nothing": ("raise", without(raise_trace(), tr.NOTICE, slot=0, gen=2)),
            "owned stops the raiser": ("owned", edit_one(owned_trace(), tr.NOTICE, {"slot": 0, "gen": 4}, gen=3)),
            "replace's worker still running into raise": (
                "replace", without(good_trace(), tr.NOTICE, slot=1, gen=1, kind="stopped")),
            "a failed launch": ("raise", sorted(raise_trace() + [(25_001_000, tr.FG_FAILED, {"app": "clock"})],
                                                key=lambda e: e[0])),
            "a stray started notice": ("badboot", sorted(badboot_trace() + [notice(46_000_000, 1, 9, "-", "started")],
                                                         key=lambda e: e[0])),
        }
        for what, (scenario, trace) in cases.items():
            self.assertIn("%s-lifecycle" % scenario, self.fails(**{scenario: trace}), what)

    def test_firmware_interleavings_pass(self):
        """What the supervisor may order either way: the owned child's
        started notice before its owner's, and the child's stop before its
        owner's."""
        trace = owned_trace()
        trace = moved(trace, tr.NOTICE, 39_993_000, slot=1, gen=3, kind="started")
        trace = moved(trace, tr.NOTICE, 41_030_000, slot=1, gen=3, kind="stopped")
        self.assertEqual(self.fails(owned=trace), [])

    def test_badboot_without_network_launches_its_clock(self):
        """Without provisioning zeniba_p08.py runs badboot and home only, and
        badboot launches the clock itself."""
        badboot = [notice(45_000_000, 0, 1, "-", "started"), (45_010_000, tr.FG_STARTED, {"gen": 1, "app": "clock"}),
                   notice(45_100_000, 1, 1, "start-failed"), notice(47_690_000, 1, 2, "-", "started"),
                   (47_700_000, tr.WORKER_RECLAIMED, {"gen": 2}), notice(47_800_000, 1, 2, "requested")]
        badboot[2] = (45_100_000, tr.NOTICE, dict(badboot[2][2], cls=6, line=2))
        home = [(t, n, dict(f, gen=f["gen"] - 5) if n in (tr.NOTICE, tr.FG_STARTED, tr.HOME_TAKEN)
                 and f.get("slot", 0) == 0 else f) for t, n, f in home_trace()]
        scenarios = ("badboot", "home")
        checks, _ = analyse(badge_log(scenarios=scenarios, traces={"badboot": lambda: badboot, "home": lambda: home}),
                            scenarios=scenarios)
        self.assertEqual([n for n in failures(checks) if n.endswith("-lifecycle")], [])
        self.assertEqual([n for n, _ok, _d in checks if n.endswith("-lifecycle")],
                         ["badboot-lifecycle", "home-lifecycle"])


class FixturePhysics(unittest.TestCase):
    """Byte counts and durations the fixture's write loop can produce."""

    def test_minimum_sleep(self):
        p = {"first_pause_ms": 20000, "interval_ms": 20}
        self.assertEqual(correlate.chunks_in(65536, 1024), 64)
        self.assertEqual(correlate.chunks_in(65537, 1024), 65)
        self.assertEqual(correlate.chunks_in(1, 1024), 1)
        self.assertEqual(correlate.min_sleep_ms(p, 0), 0)
        self.assertEqual(correlate.min_sleep_ms(p, 1), 20000)
        self.assertEqual(correlate.min_sleep_ms(p, 2), 20020)
        self.assertEqual(correlate.min_sleep_ms(p, 63), 20000 + 62 * 20)
        self.assertEqual(correlate.min_sleep_ms(p, 65535), 20000 + 65534 * 20)

    def test_one_byte_chunks_cannot_finish_in_time(self):
        """A one-byte chunk size makes 65,536 writes with 65,534 intervals of
        20 ms after the pause: 1,330,680 ms. A complete 21 s later is not
        what the fixture's loop produces."""
        recs = server_edit(server_log(), REQUEST, "request", chunk=1)
        recs = server_edit(recs, REQUEST, "first_chunk", bytes=1)
        trace = edit(good_trace(), tr.FIRST_BYTES, bytes=1)
        checks, _ = analyse(replace_badge(trace), recs)
        self.assertEqual(failures(checks), ["replace-server-order"])
        self.assertIn("min_ms=1330680", detail(checks, "replace-server-order"))

    def test_complete_at_the_physical_limit(self):
        recs = server_log()
        pause = next(r for r in recs if r.get("request_id") == REQUEST and r["event"] == "pause")
        need = 20000 + 62 * 20

        def at(delta_ms, duration_ms=None):
            out = server_edit(recs, REQUEST, "complete", t_ms=round(pause["t_ms"] + delta_ms, 1),
                              duration_ms=duration_ms if duration_ms is not None else need + 5.0)
            return failures(analyse(server=out)[0])

        self.assertEqual(at(need - correlate.ROUND_PAIR_MS), [])
        self.assertEqual(at(need - 0.2), ["replace-server-order"])
        self.assertEqual(at(need - 500.0), ["replace-server-order"])
        # duration_ms must cover the sleeps and fit between request and complete.
        self.assertEqual(at(need + 5.0, duration_ms=need - 1.0), ["replace-server-order"])
        self.assertEqual(at(need + 5.0, duration_ms=need + 100.0), ["replace-server-order"])

    def test_owned_abort_bytes(self):
        for sent in (512, 1500, 0):
            recs = server_edit(server_log(), OWNED_REQUEST, "aborted", bytes=sent)
            self.assertIn("owned-server-terminal", failures(analyse(server=recs)[0]), sent)
        # Four chunks out means three sleeps after the first: the pause and
        # two intervals, then the failed fifth write after a third.
        recs = server_edit(server_log(), OWNED_REQUEST, "aborted", bytes=4096)
        self.assertEqual(failures(analyse(server=recs)[0]), ["owned-server-order"])
        recs = server_edit(server_log(), OWNED_REQUEST, "aborted", bytes=1024)
        self.assertEqual(failures(analyse(server=recs)[0]), [])

    def with_chunk(self, request, chunk, first=None, **terminal):
        recs = server_edit(server_log(), request, "request", chunk=chunk)
        recs = server_edit(recs, request, "first_chunk", bytes=chunk if first is None else first)
        for event, fields in terminal.items():
            recs = server_edit(recs, request, event, **fields)
        return failures(analyse(server=recs)[0])

    def test_one_chunk_body_cannot_pause(self):
        """The fixture logs `pause` just before its second write. A body
        that fits one chunk has no second write, so a pause record next to
        a first chunk of the whole body is not what the fixture produces."""
        for chunk in (65536, 65537, 70000):
            # server-order refuses to time it, so no clock either.
            self.assertEqual(self.with_chunk(REQUEST, chunk, first=65536), [
                "fixture-common-offset", "replace-server-first-chunk", "replace-server-order",
                "replace-server-pause", "replace-server-paused-across-input"], chunk)
        # A first chunk that is not a whole chunk.
        self.assertEqual(self.with_chunk(REQUEST, 1024, first=65536),
                         ["replace-server-first-chunk"])
        self.assertEqual(self.with_chunk(REQUEST, 4096, first=1024), ["replace-server-first-chunk"])

    def test_two_and_three_chunk_bodies(self):
        # 65,535 + 1 and 32,768 + 32,768 bytes: the complete needs only the
        # pause after the pause record. 32,767 makes three chunks: one
        # interval more.
        for chunk in (65535, 32768, 32767):
            self.assertEqual(self.with_chunk(REQUEST, chunk), [], chunk)
        self.assertEqual(correlate.chunks_in(65536, 32767), 3)
        recs = server_log()
        pause = next(r for r in recs if r.get("request_id") == REQUEST and r["event"] == "pause")
        for chunk, need in ((32768, 20000), (32767, 20020)):
            for delta, want in ((need - 0.1, []), (need - 0.2, ["replace-server-order"])):
                self.assertEqual(self.with_chunk(REQUEST, chunk, complete={
                    "t_ms": round(pause["t_ms"] + delta, 1), "duration_ms": need + 5.0}), want, (chunk, delta))

    def test_owned_abort_with_large_chunks(self):
        # Two chunks: the only abort the loop can log after a pause is on
        # the second write, after exactly one chunk.
        self.assertEqual(self.with_chunk(OWNED_REQUEST, 65535, aborted={"bytes": 65535}), [])
        for sent in (1024, 2048, 65536):
            self.assertIn("owned-server-terminal", self.with_chunk(OWNED_REQUEST, 65535, aborted={"bytes": sent}),
                          sent)
        # One chunk for the whole body: no pause, so no abort after one.
        self.assertIn("owned-server-pause", self.with_chunk(OWNED_REQUEST, 65536, aborted={"bytes": 65536}))

    def test_unusable_chunk_parameter(self):
        for chunk in (0, None, "1024", True):
            recs = server_edit(server_log(), RAISE_REQUEST, "request", chunk=chunk)
            self.assertIn("raise-server-request", failures(analyse(server=recs)[0]), chunk)


# ---- an independent oracle for the clock constraints ----

ORACLE_R = Fraction(1, 10_000)  # 100 ppm


def stamp_us(rec):
    """A fixture stamp in microseconds, exactly: t_ms has one decimal."""
    return Fraction(str(rec["t_ms"])) * 1000


def oracle_constraints(server, traces):
    """The documented causal constraints (docs/lifecycle-gate.md, "One clock"),
    derived again here from the fixture records and the badge traces:
    (fixture instant, badge time) pairs for g >= and for g <=."""
    lows, highs = [], []
    for scenario, request in (("replace", REQUEST), ("raise", RAISE_REQUEST), ("owned", OWNED_REQUEST)):
        evs = traces[scenario]()
        when = lambda name: next(t for t, n, _f in evs if n == name)  # noqa: E731
        recs = dict((r["event"], r) for r in server if r.get("request_id") == request)
        lows.append((stamp_us(recs["request"]) + 50, when(tr.OPEN)))
        highs.append((stamp_us(recs["request"]) - 50, when(tr.FIRST_BYTES)))
        highs.append((stamp_us(recs["first_chunk"]) - 5050, when(tr.FIRST_BYTES)))
        if "complete" in recs:
            highs.append((stamp_us(recs["complete"]) - 5050, when(tr.FINAL_BYTES)))
        else:
            lows.append((stamp_us(recs["aborted"]) + 50, when(tr.REPLACE)))
    return lows, highs


def bellman_ford(lows, highs, target=None):
    """(feasible, least g(target)) for an increasing g with slope in
    [1 - R, 1 + R] between fixture instants, as a system of difference
    constraints v - u <= w solved by Bellman-Ford with exact arithmetic.
    The least g(target) is minus the shortest path from target to the
    zero node; None when nothing bounds it from below."""
    points = sorted(set([x for x, _ in lows + highs] + ([target] if target is not None else [])))
    nodes = list(range(len(points))) + ["z"]
    index = dict((x, i) for i, x in enumerate(points))
    edges = []
    for i in range(len(points) - 1):
        d = points[i + 1] - points[i]
        edges.append((i, i + 1, (1 + ORACLE_R) * d))
        edges.append((i + 1, i, -(1 - ORACLE_R) * d))
    edges += [(index[x], "z", -Fraction(v)) for x, v in lows]
    edges += [("z", index[x], Fraction(v)) for x, v in highs]

    def relax(dist):
        changed = False
        for u, v, w in edges:
            if dist[u] is not None and (dist[v] is None or dist[u] + w < dist[v]):
                dist[v] = dist[u] + w
                changed = True
        return changed

    # From a virtual source at distance 0 to every node: still improving
    # after one pass per node means a negative cycle, so no solution.
    dist = dict((n, Fraction(0)) for n in nodes)
    for _ in range(len(nodes) + 1):
        if not relax(dist):
            break
    else:
        return False, None
    if target is None:
        return True, None
    dist = dict((n, None) for n in nodes)
    dist[index[target]] = Fraction(0)
    for _ in range(len(nodes)):
        if not relax(dist):
            break
    return True, None if dist["z"] is None else -dist["z"]


class ClockBounds(unittest.TestCase):
    """The common clock, the pause proof and their edges, against the
    Bellman-Ford oracle above."""

    def traces(self):
        return {"replace": good_trace, "raise": raise_trace, "owned": owned_trace}

    def resume(self, server):
        pause = next(r for r in server if r.get("request_id") == REQUEST and r["event"] == "pause")
        return stamp_us(pause) - 50 + pause["ms"] * 1000

    def test_trajectory_matches_the_oracle(self):
        """Random constraint sets: the same verdict, the same least badge
        time at every probed instant, exactly."""
        rng = random.Random(8)
        feasible = infeasible = 0
        for _ in range(400):
            t = correlate.Trajectory()
            lows, highs = [], []
            for kind, out in (("low", lows), ("high", highs)):
                for _k in range(rng.randint(0, 4)):
                    x = rng.randint(0, 40) * 250_000
                    v = x + rng.randint(-3000, 3000)
                    out.append((x, v))
                    getattr(t, kind)(x, v, kind)
            probe = rng.randint(0, 40) * 250_000 + rng.randint(-999, 999)
            ok, least = bellman_ford(lows, highs, probe)
            self.assertEqual(not t.conflicts(), ok, (lows, highs))
            if ok:
                feasible += 1
                self.assertEqual(t.floor(probe), least, (lows, highs, probe))
            else:
                infeasible += 1
        self.assertGreater(feasible, 50)
        self.assertGreater(infeasible, 50)

    def test_drift_is_a_rate_over_the_time_between_constraints(self):
        t = correlate.Trajectory()
        t.low(0, 0, "a")
        t.high(10_000_000, 9_999_000, "b")  # 10 s later, 1 ms slower: 100 ppm exactly
        self.assertEqual(t.conflicts(), [])
        t.high(10_000_000, 9_998_999, "c")
        self.assertEqual(len(t.conflicts()), 1)
        t = correlate.Trajectory()
        t.high(0, 0, "a")
        t.low(10_000_000, 10_001_000, "b")
        self.assertEqual(t.conflicts(), [])
        t.low(10_000_000, 10_001_001, "c")
        self.assertEqual(len(t.conflicts()), 1)
        self.assertIsNone(correlate.Trajectory().floor(0))

    def test_owned_shift_of_minus_115_5_ms_is_infeasible(self):
        """The owned request's lower bound against the raise transfer's
        complete: 1400 us of drift needed over 9.69 s of fixture time,
        where 100 ppm allows 969 us. The e04909b and 99bde16 correlators
        accepted this by letting the bound sit anywhere in a badge
        interval."""
        recs = shifted(server_log(), OWNED_REQUEST, -115.5)
        checks, _ = analyse(server=recs)
        self.assertEqual(failures(checks), ["fixture-common-offset", "replace-server-paused-across-input"])
        d = detail(checks, "fixture-common-offset")
        self.assertIn("owned:request>open vs raise:complete<final_bytes needs=1400.0us over=9689600us "
                      "allows=969.0us", d)
        self.assertEqual(bellman_ford(*oracle_constraints(recs, self.traces()))[0], False)

    def test_common_offset_edges_agree_with_the_oracle(self):
        """Every owned shift in 0.1 ms steps across both edges, plus some
        far away: the correlator passes exactly the shifts the oracle finds
        feasible. The edges fall at -115.0/-115.1 ms and +105.6/+105.7 ms."""
        shifts = [round(-116.0 + i / 10, 1) for i in range(21)] + [round(104.6 + i / 10, 1) for i in range(21)]
        shifts += [0, -111, 50, -2000, 2000]
        verdicts = {}
        for ms in shifts:
            recs = shifted(server_log(), OWNED_REQUEST, ms)
            ok = "fixture-common-offset" not in failures(analyse(server=recs)[0])
            self.assertEqual(ok, bellman_ford(*oracle_constraints(recs, self.traces()))[0], ms)
            verdicts[ms] = ok
        self.assertEqual((verdicts[-115.0], verdicts[-115.1], verdicts[105.6], verdicts[105.7]),
                         (True, False, True, False))

    def test_pause_proof_is_the_least_feasible_badge_time(self):
        """The provable end of the hold is the oracle's least badge time of
        the fixture's next write over every feasible clock. A press handled
        at it passes; one microsecond later fails. Checked with no shift and
        at both feasibility edges."""
        for ms in (0, -111, -115.0, 105.6):
            recs = shifted(server_log(), OWNED_REQUEST, ms)
            ok, least = bellman_ford(*oracle_constraints(recs, self.traces()), target=self.resume(recs))
            self.assertTrue(ok)
            end = math.floor(least)

            def handled_at(t):
                trace = retime(retime(good_trace(), tr.INPUT_HANDLED, t), tr.PRESS, 4_000_000)
                return analyse(replace_badge(trace), recs)[0]

            self.assertEqual(failures(handled_at(end)), [], ms)
            self.assertEqual(failures(handled_at(end + 1)), ["replace-server-paused-across-input"], ms)
            self.assertIn("held_us=[1175000, %d]" % end, detail(handled_at(end), "replace-server-paused-across-input"))
        # e04909b accepted a press handled up to 21,177,100 us with owned
        # 111 ms early.
        recs = shifted(server_log(), OWNED_REQUEST, -111)
        trace = retime(retime(good_trace(), tr.INPUT_HANDLED, 21_177_000), tr.PRESS, 4_000_000)
        self.assertEqual(failures(analyse(replace_badge(trace), recs)[0]), ["replace-server-paused-across-input"])

    def test_conflicting_clocks_stop_the_pause_check(self):
        checks, _ = analyse(server=shifted(server_log(), OWNED_REQUEST, -2000))
        self.assertIn("offset=False", detail(checks, "replace-server-paused-across-input"))


if __name__ == "__main__":
    unittest.main()

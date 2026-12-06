# SPDX-License-Identifier: Apache-2.0
"""The P08 timeline format, the replace-scenario checks and the correlator
against hand-written runs: one complete passing run with its fixture log,
and one mutation of it for each way the gate must fail closed."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import re
import sys
import tempfile
import unittest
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


def good_trace():
    return [
        (1_000_000, tr.LINK_UP, {"joins": 1, "link_lost": 0, "state": "up"}),
        (1_010_000, tr.FG_STARTED, {"gen": 1, "app": "clock"}),
        (1_020_000, tr.WORKER_STARTED, dict(W1)),
        (1_021_000, tr.OPEN, dict(W1, request=REQUEST, op=1)),
        (1_175_000, tr.FIRST_BYTES, dict(W1, bytes=512)),
        (1_180_000, tr.REPLACE, {"from_gen": 1, "app": "buttons"}),
        (1_190_000, tr.NOTICE, {"kind": "stopped", "slot": 0, "gen": 1, "reason": "replaced", "cls": 0, "line": 0}),
        (1_200_000, tr.FG_STARTED, {"gen": 2, "app": "buttons"}),
        (4_000_000, tr.PRESS, {"seq": 1, "mask": 16, "synthetic": 0}),
        (4_004_000, tr.INPUT_HANDLED, {"gen": 2, "seq": 1}),
        (22_430_000, tr.FINAL_BYTES, dict(W1, bytes=65536, code=0)),
        (22_431_000, tr.DIGEST, dict(W1, sha=DIGEST, ok=1, header_ok=1)),
        (22_700_000, tr.SERVER_COUNT, {"request": REQUEST, "count": 1}),
        (22_800_000, tr.LINK_CHECK, {"joins": 1, "link_lost": 0, "state": "up", "samples": 4000, "down": 0,
                                     "gap_us": 9000}),
    ]


def raise_trace():
    return [
        (25_000_000, tr.FG_STARTED, {"gen": 3, "app": "raiser"}),
        (25_010_000, tr.WORKER_STARTED, dict(W2)),
        (25_011_000, tr.OPEN, dict(W2, request=RAISE_REQUEST, op=2)),
        (25_120_000, tr.FIRST_BYTES, dict(W2, bytes=512)),
        (25_300_000, tr.NOTICE, {"kind": "stopped", "slot": 0, "gen": 3, "reason": "raised", "cls": 6, "line": 9}),
        (30_410_000, tr.FINAL_BYTES, dict(W2, bytes=65536, code=0)),
        (30_411_000, tr.DIGEST, dict(W2, sha=DIGEST, ok=1, header_ok=1)),
        (30_600_000, tr.SERVER_COUNT, {"request": RAISE_REQUEST, "count": 1}),
        (30_700_000, tr.FG_STARTED, {"gen": 4, "app": "clock"}),
    ]


def owned_trace():
    return [
        (40_000_000, tr.FG_STARTED, {"gen": 5, "app": "owner"}),
        (40_100_000, tr.WORKER_STARTED, dict(W3)),
        (40_101_000, tr.OPEN, dict(W3, request=OWNED_REQUEST, op=3)),
        (40_220_000, tr.FIRST_BYTES, dict(W3, bytes=512)),
        (41_000_000, tr.REPLACE, {"from_gen": 5, "app": "clock"}),
        (41_040_000, tr.NOTICE, {"kind": "stopped", "slot": 0, "gen": 5, "reason": "replaced", "cls": 0, "line": 0}),
        (41_050_000, tr.FG_STARTED, {"gen": 6, "app": "clock"}),
        (41_060_000, tr.NOTICE, {"kind": "stopped", "slot": 1, "gen": 3, "reason": "owner-stopped", "cls": 0,
                                 "line": 0}),
        (41_400_000, tr.WORKER_RECLAIMED, {"gen": 4}),
        (41_700_000, tr.SERVER_COUNT, {"request": OWNED_REQUEST, "count": 1}),
    ]


def badboot_trace():
    return [
        (45_100_000, tr.NOTICE, {"kind": "stopped", "slot": 1, "gen": 5, "reason": "start-failed", "cls": 6,
                                 "line": 2}),
        (47_700_000, tr.WORKER_RECLAIMED, {"gen": 6}),
    ]


def home_trace():
    return [
        (50_000_000, tr.FG_STARTED, {"gen": 7, "app": "long"}),
        (51_000_000, tr.HOME_PRESS, {"synthetic": 0}),
        (52_600_000, tr.HOME_TAKEN, {"gen": 7}),
        (53_190_000, tr.NOTICE, {"kind": "stopped", "slot": 0, "gen": 7, "reason": "replaced", "cls": 0, "line": 0}),
        (53_200_000, tr.FG_STARTED, {"gen": 8, "app": "clock"}),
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
            "fixture-common-offset", "owned-causal-order", "owned-identity", "raise-causal-order", "raise-identity",
            "replace-server-paused-across-input"])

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
        def moved(t_new):
            return sorted([(t_new, n, f) if n == tr.NOTICE and f["slot"] == 1 else (t, n, f)
                           for t, n, f in owned_trace()], key=lambda e: e[0])

        # Stopped before its first bytes, or before its owner was replaced.
        for t_new in (40_200_000, 40_900_000):
            checks, _ = analyse(badge_log(traces={"owned": lambda t_new=t_new: moved(t_new)}))
            self.assertEqual(failures(checks), ["owned-identity"], t_new)
        # The owner's own stop is missing, or has another reason.
        for trace in ([e for e in owned_trace() if not (e[1] == tr.NOTICE and e[2]["slot"] == 0)],
                      [(t, n, dict(f, reason="raised") if n == tr.NOTICE and f["slot"] == 0 else f)
                       for t, n, f in owned_trace()]):
            checks, _ = analyse(badge_log(traces={"owned": lambda trace=trace: trace}))
            self.assertEqual(failures(checks), ["owned-identity"])

    def test_scenarios_follow_one_another(self):
        # badboot recorded before owned's last event.
        early = [(t - 4_000_000, n, f) for t, n, f in badboot_trace()]
        self.only(badge_log(traces={"badboot": lambda: early}), "scenario-boundaries")
        # badboot's failed worker reuses an older generation.
        old_gen = [(t, n, dict(f, gen=4) if n == tr.NOTICE else f) for t, n, f in badboot_trace()]
        self.only(badge_log(traces={"badboot": lambda: old_gen}), "scenario-boundaries")
        # home starts a foreground generation that raise already used.
        home = [(t, n, dict(f, gen=3) if n == tr.FG_STARTED and f["app"] == "long" else f) for t, n, f in home_trace()]
        home = [(t, n, dict(f, gen=3) if n in (tr.HOME_TAKEN, tr.NOTICE) else f) for t, n, f in home]
        self.only(badge_log(traces={"home": lambda: home}), "scenario-boundaries")
        # An empty badboot scenario.
        checks, _ = analyse(badge_log(traces={"badboot": lambda: []}))
        self.assertEqual(sorted(set(failures(checks)) & {"scenario-boundaries", "badboot-identity"}),
                         ["badboot-identity", "scenario-boundaries"])

    def test_badboot_leaves_the_foreground_alone(self):
        trace = badboot_trace() + [(46_000_000, tr.NOTICE, {"kind": "stopped", "slot": 0, "gen": 6,
                                                            "reason": "raised", "cls": 6, "line": 1})]
        checks, _ = analyse(badge_log(traces={"badboot": lambda: sorted(trace, key=lambda e: e[0])}))
        self.assertEqual(failures(checks), ["badboot-identity"])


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

    def test_unusable_chunk_parameter(self):
        for chunk in (0, None, "1024", True):
            recs = server_edit(server_log(), RAISE_REQUEST, "request", chunk=chunk)
            self.assertIn("raise-server-request", failures(analyse(server=recs)[0]), chunk)


class ClockBounds(unittest.TestCase):
    """The common offset and the pause proof under the stated tolerance,
    rounding and drift, never from an empty interval."""

    def test_owned_shift_of_minus_111_ms_is_feasible(self):
        recs = shifted(server_log(), OWNED_REQUEST, -111)
        checks, _ = analyse(server=recs)
        self.assertEqual(failures(checks), [])
        d = detail(checks, "replace-server-paused-across-input")
        lo, hi = [int(x) for x in re.search(r"at handled \[(-?\d+), (-?\d+)\]", d).groups()]
        self.assertLessEqual(lo, hi)

    def test_owned_shift_feasibility_boundary(self):
        # The owned request's lower bound meets the raise transfer's upper
        # bounds plus 5 ms stamping, 2 x 50 us rounding and 100 ppm of the
        # 15.2 s between them: feasible up to -115.6 ms.
        self.assertEqual(failures(analyse(server=shifted(server_log(), OWNED_REQUEST, -115.6))[0]), [])
        bad = failures(analyse(server=shifted(server_log(), OWNED_REQUEST, -115.7))[0])
        self.assertEqual(bad, ["fixture-common-offset", "replace-server-paused-across-input"])

    def test_reversed_interval_never_proves_the_pause(self):
        """With owned shifted by -111 ms the e04909b correlator took
        lo > hi as a valid interval and used its upper end for the start
        of the pause and its lower end for the end. A handled press just
        after the pause's provable end then passed."""
        recs = shifted(server_log(), OWNED_REQUEST, -111)

        def handled_at(t):
            trace = retime(retime(good_trace(), tr.INPUT_HANDLED, t), tr.PRESS, 4_000_000)
            return analyse(replace_badge(trace), recs)[0]

        def provable_end(checks):
            d = detail(checks, "replace-server-paused-across-input")
            return int(re.search(r"held_us=\[-?\d+, (-?\d+)\]", d).group(1))

        # The end moves with the drift allowance at the handled time, by
        # 1e-4 us per us: settle it at the time it is checked.
        stop = provable_end(handled_at(4_004_000))
        for _ in range(3):
            stop = provable_end(handled_at(stop))
        self.assertEqual(failures(handled_at(stop - 1)), [])
        self.assertEqual(failures(handled_at(stop + 2)), ["replace-server-paused-across-input"])
        # e04909b accepted a press handled up to 21,177,100 us here.
        self.assertLess(stop, 21_171_000)
        self.assertEqual(failures(handled_at(21_177_000)), ["replace-server-paused-across-input"])

    def test_conflicting_bounds_stop_the_pause_check(self):
        b = correlate.Bounds()
        b.low(1000, 0, 0, "a")
        b.high(0, 0, 0, "b")
        self.assertTrue(b.conflicts())
        lo, hi = b.at(0)
        self.assertGreater(lo, hi)
        checks, _ = analyse(server=shifted(server_log(), OWNED_REQUEST, -2000))
        self.assertIn("offset=False", detail(checks, "replace-server-paused-across-input"))

    def test_drift_allowance_grows_with_time(self):
        b = correlate.Bounds()
        b.low(0, 0, 0, "a")
        b.high(0, 0, 0, "b")
        lo, hi = b.at(10_000_000)
        self.assertAlmostEqual(lo, -1000)
        self.assertAlmostEqual(hi, 1000)
        b.low(1500, 10_000_000, 10_000_000, "c")
        self.assertTrue(b.conflicts())
        b = correlate.Bounds()
        b.high(0, 0, 0, "b")
        b.low(999, 10_000_000, 10_000_000, "c")
        self.assertFalse(b.conflicts())


if __name__ == "__main__":
    unittest.main()

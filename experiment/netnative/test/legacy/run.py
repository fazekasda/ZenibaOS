#!/usr/bin/env python3
"""N01: deterministic V1 HTTPS replay tests.

Runs the real V1 worker (apps/minutely/worker.py) against the real P07
network service on the existing host rig, with the P06 paced HTTPS fixture
serving synthetic bodies, for four transfers: good, chunked, refused and
cancelled. Each scenario records one JSON trace with the case, the ordered
events, the result and the counters - no random values, no timing - and
asserts the expected behavior.

Standalone: no shared registry changes, no badge, no Wi-Fi.

    nix develop -c python3 experiment/netnative/test/legacy/run.py

Options:
    --json            print one JSON document instead of pretty traces
    --trace-dir DIR   also write one JSON file per scenario trace

N05 (experiment/netnative/test/native) registers these fixtures into the
host check by importing replay.run_scenario() and these check functions.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import replay  # noqa: E402
from replay import Fixture, HostRig, zn  # noqa: E402,F401  (re-export for N05)


def expect(checks, name, ok, detail=""):
    checks.append({"check": name, "ok": bool(ok), "detail": detail})


def client_events(trace):
    return [e for e in trace["events"] if "seq" in e]


def server_side(trace):
    return [e for e in trace["events"] if e.get("side") == "server"]


def terminal(trace):
    hits = [e for e in server_side(trace) if e["kind"] in ("complete", "aborted")]
    return hits[-1] if hits else None


def service_check(checks, trace, want):
    svc = trace["counters"]["service"]
    expect(checks, "service-opened-one", svc["opened"] == 1, "opened=%d" % svc["opened"])
    if want is not None:
        expect(checks, "service-ended", svc["ended"] == want, "ended=%r" % (svc["ended"],))
    expect(checks, "service-no-double-end", svc["double_end"] == 0)
    expect(checks, "service-released",
           svc["active_final"] == 0 and svc["sockets_open_final"] == 0 and svc["dns_pending_final"] == 0,
           "active=%d sockets=%d dns=%d" % (svc["active_final"], svc["sockets_open_final"], svc["dns_pending_final"]))


def order_check(checks, trace, client_want, server_want):
    got = [e["kind"] for e in client_events(trace)]
    expect(checks, "event-order", got == client_want, "got=%r" % (got,))
    got = [e["kind"] for e in server_side(trace)]
    expect(checks, "server-event-order", got == server_want, "got=%r" % (got,))


def check_good(trace, exp):
    checks = []
    r = trace["result"]
    expect(checks, "end-delivered-once", trace["counters"]["dispatch"]["ends_delivered"] == 1)
    ends = [e for e in client_events(trace) if e["kind"] == "end"]
    expect(checks, "end-code-ok", bool(ends) and ends[0]["code"] == zn.NAMES[zn.OK],
           "codes=%r" % ([e["code"] for e in ends],))
    expect(checks, "result-status-ok", r.get("status") == zn.OK and r.get("code") == zn.NAMES[zn.OK],
           "result=%r" % (r,))
    expect(checks, "body-bytes-complete", r.get("body_bytes") == exp["bytes"],
           "bytes=%r want=%d" % (r.get("body_bytes"), exp["bytes"]))
    expect(checks, "body-digest", r.get("body_digest") == exp["d31"],
           "digest=%r want=%r" % (r.get("body_digest"), exp["d31"]))
    term = terminal(trace)
    expect(checks, "server-complete-sha",
           bool(term) and term["kind"] == "complete" and term["bytes"] == exp["bytes"]
           and term["sha256"] == exp["sha"],
           "terminal=%r" % (term,))
    srv = trace["counters"]["server"]
    expect(checks, "request-count-one", srv["request_count"] == 1 and srv["request_events"] == 1,
           "server=%r" % (srv,))
    expect(checks, "no-repeat", srv["repeat_detected"] == 0)
    order_check(checks, trace,
                ["start", "ev_net", "open", "end", "body", "result"],
                ["request", "first_chunk", "pause", "complete"])
    service_check(checks, trace, {zn.NAMES[zn.OK]: 1})
    return checks


def check_chunked(trace, exp):
    checks = check_good(trace, exp)
    req = [e for e in server_side(trace) if e["kind"] == "request"]
    expect(checks, "chunked-framing",
           bool(req) and req[0]["params"].get("framing") == "chunked" and req[0]["params"].get("chunk") == 100,
           "request=%r" % (req,))
    return checks


def check_refused(trace, exp):
    checks = []
    r = trace["result"]
    expect(checks, "end-delivered-once", trace["counters"]["dispatch"]["ends_delivered"] == 1)
    ends = [e for e in client_events(trace) if e["kind"] == "end"]
    expect(checks, "end-code-connect", bool(ends) and ends[0]["code"] == zn.NAMES[zn.ERR_CONNECT],
           "codes=%r" % ([e["code"] for e in ends],))
    expect(checks, "result-status-connect", r.get("status") == zn.ERR_CONNECT, "result=%r" % (r,))
    expect(checks, "body-bytes-zero", r.get("body_bytes") == 0, "bytes=%r" % (r.get("body_bytes"),))
    srv = trace["counters"]["server"]
    expect(checks, "server-never-reached", srv["request_events"] == 0 and srv["request_count"] == 0,
           "server=%r" % (srv,))
    order_check(checks, trace,
                ["start", "ev_net", "open", "end", "body", "result"],
                [])
    service_check(checks, trace, {zn.NAMES[zn.ERR_CONNECT]: 1})
    return checks


def check_cancelled(trace, exp):
    checks = []
    r = trace["result"]
    expect(checks, "no-end-delivered", trace["counters"]["dispatch"]["ends_delivered"] == 0)
    expect(checks, "no-result-published", r.get("latest_seq") == 0 and r.get("status") is None,
           "result=%r" % (r,))
    expect(checks, "worker-status-initial", trace["counters"]["worker"]["latest_status"] == -1,
           "worker=%r" % (trace["counters"]["worker"],))
    svc = trace["counters"]["service"]
    expect(checks, "service-ended-cancelled", svc["ended"] == {zn.NAMES[zn.ERR_CANCELLED]: 1},
           "ended=%r" % (svc["ended"],))
    expect(checks, "cancel-is-silent", svc["end_posts"] == 0 and svc["opened"] == 1,
           "end_posts=%d" % svc["end_posts"])
    srv = trace["counters"]["server"]
    expect(checks, "request-count-one", srv["request_count"] == 1 and srv["request_events"] == 1,
           "server=%r" % (srv,))
    term = terminal(trace)
    expect(checks, "server-aborted-partial",
           bool(term) and term["kind"] == "aborted" and term["bytes"] == 1024,
           "terminal=%r" % (term,))
    expect(checks, "no-complete", not any(e["kind"] == "complete" for e in server_side(trace)))
    order_check(checks, trace,
                ["start", "ev_net", "open", "close"],
                ["request", "first_chunk", "pause", "aborted"])
    service_check(checks, trace, None)  # ended already checked above
    return checks


def build_specs(rig):
    _, port = rig.endpoint["good"]
    dead = replay.closed_port()
    common = {"size": replay.DEFAULT_SIZE, "seed": replay.DEFAULT_SEED}
    good_params = dict(common, chunk=1024, first_pause_ms=200, interval_ms=5, framing="length")
    chunked_params = dict(common, chunk=100, first_pause_ms=200, interval_ms=5, framing="chunked")
    cancel_params = dict(common, chunk=1024, first_pause_ms=5000, interval_ms=5, framing="length")

    def wait_settled(_rig, state):
        return state["app"] is not None and state["app"].mod.LATEST["seq"] >= 1

    def wait_first_chunk(request_id):
        def wait(rig, _state):
            return any(e["event"] == "first_chunk" and e.get("request_id") == request_id
                       for e in rig.fixture.events("good"))
        return wait

    def wait_aborted(request_id):
        # The server only notices the closed connection on its next write,
        # which is the chunk after the pause ends, so `aborted` lands late.
        def wait(rig, _state):
            return any(e["event"] == "aborted" and e.get("request_id") == request_id
                       for e in rig.fixture.events("good"))
        return wait

    def cancel_transfer(rig, state):
        for t in list(rig.svc._transfers):
            if t.owner == (replay.WORKER_SLOT, state["generation"]) and not t.ended:
                t.close()
                state["record"]("close", tid=t.id)
                return
        state["record"]("close_missing")  # checks fail below; never expected

    return [
        {"name": "good", "request_id": "n01-good", "params": good_params,
         "url": replay.paced_url(port, "n01-good", **good_params),
         "pump_ms": 30000, "wait": wait_settled, "checks": check_good},
        {"name": "chunked", "request_id": "n01-chunked", "params": chunked_params,
         "url": replay.paced_url(port, "n01-chunked", **chunked_params),
         "pump_ms": 60000, "wait": wait_settled, "checks": check_chunked},
        {"name": "refused", "request_id": "n01-refused", "params": good_params,
         "url": replay.paced_url(dead, "n01-refused", **good_params),
         "pump_ms": 15000, "wait": wait_settled, "checks": check_refused},
        {"name": "cancelled", "request_id": "n01-cancelled", "params": cancel_params,
         "url": replay.paced_url(port, "n01-cancelled", **cancel_params),
         "pump_ms": 15000, "wait": wait_first_chunk("n01-cancelled"),
         "act": cancel_transfer, "settle_ms": 12000,
         "settle_until": wait_aborted("n01-cancelled"), "checks": check_cancelled},
    ]


def global_checks(rig, traces, exp):
    checks = []
    all_events = rig.fixture.events("good")
    requests = [e for e in all_events if e["event"] == "request"]
    expect(checks, "fixture-body-recipe", exp["sha"] == replay.BODY_SHA256,
           "sha=%r" % (exp["sha"],))
    expect(checks, "total-requests-three", len(requests) == 3,
           "requests=%d" % len(requests))
    expect(checks, "each-request-count-one", all(e["count"] == 1 for e in requests),
           "counts=%r" % ([e["count"] for e in requests],))
    expect(checks, "no-repeat-detected",
           not any(e["event"] == "repeat_detected" for e in all_events))
    expect(checks, "no-tls-error",
           not any(e["event"] == "tls_error" for e in all_events))
    expect(checks, "no-double-end-any", rig.svc.stats["double_end"] == 0)
    expect(checks, "resources-released",
           rig.svc.active() == 0 and not rig.port.open_sockets and rig.port.dns_pending() == 0,
           "active=%d sockets=%d dns=%d" % (rig.svc.active(), len(rig.port.open_sockets), rig.port.dns_pending()))
    expect(checks, "all-scenarios-ran", len(traces) == 4, "traces=%d" % len(traces))
    return checks


def main(argv=None):
    ap = argparse.ArgumentParser(description="N01 deterministic V1 HTTPS replay tests")
    ap.add_argument("--json", action="store_true", help="print one JSON document")
    ap.add_argument("--trace-dir", help="also write one JSON file per scenario trace")
    args = ap.parse_args(argv)

    # Prove the recomputed body recipe matches the fixture's own manifest
    # constant before spending a second on scenarios.
    body = replay.fixture_body()
    exp = {"sha": hashlib.sha256(body).hexdigest(), "d31": replay.worker_digest(body), "bytes": len(body)}

    fx, rig = replay.build_rig()
    traces, failures = [], []
    try:
        for spec in build_specs(rig):
            trace = replay.run_scenario(rig, spec)
            trace["checks"] = spec["checks"](trace, exp)
            traces.append(trace)
            failures.extend((spec["name"], c["check"], c["detail"]) for c in trace["checks"] if not c["ok"])
        gchecks = global_checks(rig, traces, exp)
        failures.extend(("global", c["check"], c["detail"]) for c in gchecks if not c["ok"])
    finally:
        rig.sv.close()
        fx.stop()

    if args.trace_dir:
        out = Path(args.trace_dir)
        out.mkdir(parents=True, exist_ok=True)
        for trace in traces:
            (out / ("%s.json" % trace["case"])).write_text(json.dumps(trace, indent=1) + "\n")

    if args.json:
        doc = {"body": {"bytes": exp["bytes"], "sha256": exp["sha"], "digest31": exp["d31"]},
               "scenarios": traces, "global_checks": gchecks,
               "failures": [{"scenario": s, "check": c, "detail": d} for s, c, d in failures]}
        print(json.dumps(doc, indent=1))
    else:
        for trace in traces:
            print("== %s (%s)" % (trace["case"], trace["request_id"]))
            print(json.dumps(trace, indent=1))
        print("== summary")
        print(json.dumps({"global_checks": gchecks,
                          "failures": [{"scenario": s, "check": c, "detail": d} for s, c, d in failures]},
                         indent=1))

    total = sum(len(t["checks"]) for t in traces) + len(gchecks)
    if failures:
        print("FAIL: %d of %d checks failed" % (len(failures), total), file=sys.stderr)
        for s, c, d in failures:
            print("  %s/%s: %s" % (s, c, d), file=sys.stderr)
        return 1
    print("PASS: %d checks, 4 scenarios" % total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
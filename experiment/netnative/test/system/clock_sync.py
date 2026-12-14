#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N02a: one successful SNTP query (SET09A) against the real network service.

Reuses the time fixture's QueryTests (scripted port, manual clock) from
experiment/network-service. Synthetic packets only: no server, no RTC write,
no hardware. Run standalone; it prints one stable JSON trace:

    python3 experiment/netnative/test/system/clock_sync.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
for _p in (ROOT / "experiment/network-service", ROOT / "experiment/network-service/test"):
    sys.path.insert(0, str(_p))

import zeniba_net as zn  # noqa: E402
from test_network_time import UTC_2026, QueryTests  # noqa: E402

CASE = "clock_sync"
REQUEST = b"\x23" + bytes(39) + b"\x01" * 8  # version 4, client mode, cookie 1


def trace():
    """Drive one query to a good answer and record what happened."""
    t = QueryTests()
    port, sv, svc = t.make(year=2021)  # the clock is unset: when time is needed
    q = t.ask(svc)
    events = [{"kind": "query", "state": "pending",
               "pending": q.result() is None and q.utc() is None}]
    s = port.udp[0]
    events.append({"kind": "request", "well_formed": s.sent == [REQUEST],
                   "peer": list(s.peer)})
    port.now += 40
    t.answer(port)  # the fixture's synthetic 48-byte reply
    svc.poll()
    events.append({"kind": "reply", "state": "accepted"})
    result = q.result()
    return {
        "case": CASE,
        "events": events,
        "result": {"status": result[0], "detail": result[1],
                   "utc": q.utc(), "rtt_ms": q.rtt_ms},
        "counters": {
            "time_ended_ok": svc.stats["time_ended"][zn.OK],
            "sockets_open": svc.stats["sockets_open"],
            "dns_open": svc.stats["dns_open"],
            "udp_closes": [x.close_calls for x in port.udp],
            "requests_sent": len(s.sent),
        },
    }


def main():
    tr = trace()
    assert tr["case"] == CASE
    assert tr["events"][0]["pending"], "the query starts pending"
    assert tr["events"][1]["well_formed"], "the well-formed request went out"
    assert tr["result"] == {"status": zn.OK, "detail": 0,
                            "utc": UTC_2026, "rtt_ms": 40}, tr["result"]
    c = tr["counters"]
    assert (c["sockets_open"], c["dns_open"]) == (0, 0), "the query released its resources"
    assert c["udp_closes"] == [1], "the socket was closed exactly once"
    assert (c["time_ended_ok"], c["requests_sent"]) == (1, 1)
    print(json.dumps(tr, sort_keys=True))


if __name__ == "__main__":
    main()
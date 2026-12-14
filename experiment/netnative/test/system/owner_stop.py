#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N02c: an owner stop against the real network service (P07 scripted port).

Reuses test_service's make/run rig: a worker opens a transfer that waits in
HEAD, the supervisor stops it, and the service must end it silently with
ERR_STOPPED, release every resource, and deliver no end or stale event to
the next generation. Synthetic only; run standalone:

    python3 experiment/netnative/test/system/owner_stop.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
for _p in (ROOT / "experiment/network-service", ROOT / "experiment/network-service/test"):
    sys.path.insert(0, str(_p))

import zeniba_net as zn  # noqa: E402
from test_service import make, run  # noqa: E402

CASE = "owner_stop"


def trace():
    """Stop a running worker and record what the service and supervisor saw."""
    port, sv, svc = make([None] * 1000)  # no bytes ever arrive: the wait is in HEAD
    t = sv.as_worker(svc.open, "https://h.test:8443/paced/x")
    run(port, svc, 3)
    events = [{"kind": "open", "phase": t.phase, "result": t.result()}]

    sv.stop(1, 1)  # the owner instance stops under its running transfer
    run(port, svc, 3)
    events.append({"kind": "stop", "result": t.result(), "queued": sv.take()})

    sv.generation[1] = 2  # a replacement generation takes the slot
    run(port, svc, 10)
    events.append({"kind": "next_generation", "queued": sv.take()})

    return {
        "case": CASE,
        "events": events,
        "result": {
            "active": svc.active(),
            "transfer_forgotten": svc.transfer(t.id) is None,
            "stale_posts": sv.stale,
        },
        "counters": {
            "ended_stopped": svc.stats["ended"][zn.ERR_STOPPED],
            "ended_other": sum(svc.stats["ended"]) - svc.stats["ended"][zn.ERR_STOPPED],
            "double_end": svc.stats["double_end"],
            "end_posts": svc.stats["end_posts"],
            "events_stale": svc.stats["events_stale"],
            "sockets_open": svc.stats["sockets_open"],
            "conn_closed": port.conns[0].closed,
            "close_calls": port.conns[0].close_calls,
        },
    }


def main():
    tr = trace()
    assert tr["case"] == CASE
    e = tr["events"]
    assert e[0]["phase"] == zn.HEAD and e[0]["result"] is None, "the transfer waits in HEAD"
    assert e[1]["result"] == (zn.ERR_STOPPED, 0), "the stop ends it with ERR_STOPPED"
    assert e[1]["queued"] == [], "the end is silent: nothing reaches the stopped owner"
    assert e[2]["queued"] == [], "the next generation gets no stale event"
    r = tr["result"]
    assert r["active"] == 0 and r["transfer_forgotten"], "the service forgot the transfer"
    assert r["stale_posts"] == 0, "no post was even attempted for the dead owner"
    c = tr["counters"]
    assert (c["ended_stopped"], c["ended_other"]) == (1, 0), "exactly one ERR_STOPPED"
    assert (c["double_end"], c["end_posts"], c["events_stale"]) == (0, 0, 0)
    # Both of the service's close references hit the rig's one object.
    assert (c["sockets_open"], c["conn_closed"], c["close_calls"]) == (0, True, 2)
    print(json.dumps(tr, sort_keys=True))


if __name__ == "__main__":
    main()
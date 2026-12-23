#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N02h: sleep quiescence against the real shell methods and the real service.

The launcher runs its normal stop loop against a scripted supervisor while
a worker waits for response headers. Observe the transfer at shutdown to
check that the stop notice has already ended it. Run standalone with
python3 experiment/netnative/test/system/sleep.py
"""

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[4]
for _p in (ROOT / "experiment/network-service", ROOT / "experiment/network-service/test",
           ROOT / "experiment/launcher"):
    sys.path.insert(0, str(_p))

import zeniba_net as zn  # noqa: E402
from test_service import make, run  # noqa: E402

CASE = "sleep"

# zeniba_shell imports the badge's clock and volume modules at import time;
# stub only those two (home.py does the same).
with patch.dict(sys.modules, {
    "time": SimpleNamespace(ticks_ms=lambda: time.monotonic_ns() // 1_000_000,
                            ticks_diff=lambda a, b: a - b, ticks_add=lambda a, b: a + b),
    "zeniba_volumes": SimpleNamespace(PUBLIC_ROOT="/public"),
}):
    import zeniba_shell as js


def trace():
    """Sleep mid-transfer: quiesce() over a worker whose transfer waits."""
    port, sv, svc = make([None] * 1000)  # no bytes ever arrive: the wait is in HEAD
    t = sv.as_worker(svc.open, "https://h.test:8443/paced/x")
    run(port, svc, 3)
    steps = [{"kind": "open", "phase": t.phase, "result": t.result(), "queued": sv.take()}]
    logs = []
    with patch.dict(sys.modules, {"_zeniba": sv, "_zeniba_board": SimpleNamespace()}):
        sh = js.Shell(log=logs.append)
    sh.runtime, sh.zn, sh.svc, sh.net_note = True, zn, svc, zn.LINK_NAMES[svc.link]
    sh.wifi = SimpleNamespace(poll=lambda: None)
    sh.procs[js.WORKER] = js.Proc(1, "net", "Net", "worker")
    sh.wk_gen, sh.wk_label = 1, "Net"
    orig = svc.shutdown

    def shutdown():  # what the stop notice left behind when the service goes down
        steps.append({"kind": "shutdown", "transfer_ended_before": t.result()})
        return orig()

    svc.shutdown = shutdown
    steps.append({"kind": "quiesce", "ok": sh.quiesce()})
    return {
        "case": CASE,
        "events": steps,
        "result": {
            "terminal": list(t.result()),
            "active": svc.active(),
            "transfer_forgotten": svc.transfer(t.id) is None,
            "link": zn.LINK_NAMES[svc.link],
            "port_up": port.up,
            "slots": [sv.occupant(js.FG), sv.occupant(js.WORKER)],
            "svc_detached": sh.svc is None,
            "net_note": sh.net_note,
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
            "queued_after": sv.take(),
            "logs": logs,
        },
    }


def main():
    tr = trace()
    assert tr["case"] == CASE
    e = tr["events"]
    assert e[0]["phase"] == zn.HEAD and e[0]["result"] is None, "the transfer waits in HEAD"
    assert e[0]["queued"] == [], "nothing was posted before the stop"
    assert e[1]["transfer_ended_before"] == (zn.ERR_STOPPED, 0), \
        "the stop notice ended it during the pump, before the shutdown"
    assert e[2]["ok"] is True, "quiesce succeeded"
    r = tr["result"]
    assert r["terminal"] == [zn.ERR_STOPPED, 0], "the observed terminal code is ERR_STOPPED"
    assert r["active"] == 0 and r["transfer_forgotten"], "the service forgot the transfer"
    assert (r["link"], r["port_up"], r["svc_detached"]) == ("off", False, True)
    assert r["net_note"] == "off", "the launcher reports the network off"
    assert r["slots"] == [0, 0], "both slots are free"
    c = tr["counters"]
    assert (c["ended_stopped"], c["ended_other"]) == (1, 0), "exactly one ERR_STOPPED"
    assert (c["double_end"], c["end_posts"], c["events_stale"]) == (0, 0, 0)
    assert c["queued_after"] == [], "no end post reached anyone"
    assert c["logs"] == ["worker Net stopped"], "the expected stop logs once"
    # Both of the service's close references hit the rig's one object.
    assert (c["sockets_open"], c["conn_closed"], c["close_calls"]) == (0, True, 2)
    print(json.dumps(tr, sort_keys=True))


if __name__ == "__main__":
    main()

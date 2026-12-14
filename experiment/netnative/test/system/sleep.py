#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N02h: sleep quiescence against the real shell methods and the real service.

A minimal shell double with runtime on and z set to the P07 rig carries the
unbound zeniba_shell.Shell.quiesce and Shell.stop_guests while one worker
transfer waits in HEAD. The pump applies the stop notice before stop_guests()
shuts the service down, so the transfer ends ERR_STOPPED, not ERR_SHUTDOWN,
the service is dropped and the association left. Synthetic only; run
standalone: python3 experiment/netnative/test/system/sleep.py
"""

import json
import sys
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
    "time": SimpleNamespace(ticks_ms=lambda: 0, ticks_diff=lambda a, b: a - b),
    "zeniba_volumes": SimpleNamespace(PUBLIC_ROOT="/public"),
}):
    import zeniba_shell as js


class Double:
    """The minimal shell: only what quiesce() and stop_guests() touch."""
    zn = zn
    runtime = True
    collect = js.Shell.collect  # the real notice handling
    emit = js.Shell.emit
    ended = js.Shell.ended
    expect = js.Shell.expect
    note = js.Shell.note
    stop_guests = js.Shell.stop_guests

    def __init__(self, sv, svc):
        self.z, self.svc = sv, svc
        self.procs = {js.FG: None, js.WORKER: js.Proc(1, "net", "Net", "worker")}
        self.notices, self.expected, self.events, self.logs = [], [], [], []
        self.hooks = dict((e, []) for e in js.EVENTS)
        self.wk_gen, self.wk_label = 1, "Net"
        self.worker_note, self.net_note = "", "on"
        self.dirty, self.ops, self.to_clear, self._depth = False, 0, [], 0

    def log(self, line):
        self.logs.append(line)

    def pump(self, ms, until=None):
        """Shell.pump's stand-in: run the supervisor, apply its notices, and
        stop when `until` holds or the ms budget is spent."""
        for _ in range(ms // js.TICK_MS):
            self.z.run(js.TICK_MS)
            self.collect()
            if until is not None and until():
                return True
        return bool(until and until())


def trace():
    """Sleep mid-transfer: quiesce() over a worker whose transfer waits."""
    port, sv, svc = make([None] * 1000)  # no bytes ever arrive: the wait is in HEAD
    t = sv.as_worker(svc.open, "https://h.test:8443/paced/x")
    run(port, svc, 3)
    steps = [{"kind": "open", "phase": t.phase, "result": t.result(), "queued": sv.take()}]
    sh = Double(sv, svc)
    orig = svc.shutdown

    def shutdown():  # what the stop notice left behind when the service goes down
        steps.append({"kind": "shutdown", "transfer_ended_before": t.result()})
        return orig()

    svc.shutdown = shutdown
    steps.append({"kind": "quiesce", "ok": js.Shell.quiesce(sh)})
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
            "logs": sh.logs,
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
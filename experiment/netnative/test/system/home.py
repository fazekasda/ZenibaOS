#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N02d: a Home hold against the real launcher methods and the real service.

A minimal shell double carries the unbound zeniba_shell.Shell.home and
Shell.poll_network while the P07 test_service rig scripts one worker
transfer. Home marks the foreground held and opens the launcher, but the
hold never touches the network: the transfer runs on through poll_network
to a successful end, with no link loss. Synthetic only:

    python3 experiment/netnative/test/system/home.py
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
from test_service import HEAD_OK, body, ends, make, run  # noqa: E402

CASE = "home"
DATA = body(300)

# zeniba_shell imports the badge's clock and volume modules at import time;
# stub only those two and keep the real zeniba_ui beside them.
with patch.dict(sys.modules, {
    "time": SimpleNamespace(ticks_ms=lambda: 0, ticks_diff=lambda a, b: a - b),
    "zeniba_volumes": SimpleNamespace(PUBLIC_ROOT="/public"),
}):
    import zeniba_shell as js


class Double:
    """The minimal shell: only what the two real methods touch."""
    zn = zn
    mode, reason, net_note, dirty = "app", "", "off", False

    def __init__(self, svc):
        self.procs = {js.FG: None, js.WORKER: None}
        self.hooks = {"home": []}
        self.events = []
        self.svc = svc
        self.wifi = SimpleNamespace(poll=lambda: None)

    def note(self, what, **fields):
        self.events.append((what, fields))

    def open_launcher(self, why="", good=False):  # home()'s UI half
        self.mode, self.reason = "launcher", why
        self.note("launcher", why=why)


def trace():
    """Home mid-transfer, then keep pumping through the real poll_network."""
    # Force a would-block so half the body is still on the wire at Home.
    port, sv, svc = make([HEAD_OK % len(DATA) + DATA[:150], None, DATA[150:], b""])
    t = sv.as_worker(svc.open, "https://h.test:8443/paced/x")
    run(port, svc, 1)
    assert t.phase == zn.BODY and t.result() is None, "Home must interrupt a live download"
    sh = Double(svc)
    sh.procs[js.FG] = js.Proc(1, "clock", "Clock", "fg")
    js.Shell.home(sh, 1)  # the real home() on the double
    held = sh.procs[js.FG].held
    steps = [{"kind": "home", "phase": t.phase, "held": held}]
    got, events = bytearray(), []
    for _ in range(60):
        js.Shell.poll_network(sh)
        assert sh.procs[js.FG].held and svc.link == zn.LINK_UP
        port.now += 10
        events += sv.take()
        buf = bytearray(97)
        while (n := sv.as_worker(t.readinto, buf)):
            got += buf[:n]
        if t.ended:
            break
    steps.append({"kind": "worker_end", "bytes": len(got), "result": t.result()})
    assert t.result() == (zn.OK, len(DATA)), "worker must finish while held"
    sv.as_worker(t.close)
    run(port, svc, 3)
    return {
        "case": CASE,
        "events": steps,
        "home": {"held": held, "mode": sh.mode, "reason": sh.reason,
                 "still_held_at_end": sh.procs[js.FG].held},
        "result": {"read": bytes(got) == DATA, "transfer": t.result(),
                   "ends": ends(events), "link": zn.LINK_NAMES[svc.link],
                   "port_up": port.up, "active": svc.active()},
        "counters": {"ended_ok": svc.stats["ended"][zn.OK],
                     "ended_other": sum(svc.stats["ended"]) - svc.stats["ended"][zn.OK],
                     "double_end": svc.stats["double_end"],
                     "sockets_open": svc.stats["sockets_open"],
                     "conn_closed": port.conns[0].closed,
                     "close_calls": port.conns[0].close_calls,
                     "link_notes": [f for w, f in sh.events if w == "link"]},
    }


def main():
    tr = trace()
    assert tr["case"] == CASE
    h = tr["home"]
    assert h["held"] and h["still_held_at_end"], "Home holds the foreground"
    assert (h["mode"], h["reason"]) == ("launcher", js.HOME_REASON), "the launcher opens"
    r = tr["result"]
    assert r["read"] and r["transfer"] == (zn.OK, len(DATA)), "the worker transfer ends OK"
    assert len(r["ends"]) == 1 and r["ends"][0][1] == zn.OK, "exactly one END, code OK"
    assert (r["link"], r["port_up"], r["active"]) == ("up", True, 0), "no link loss; released"
    c = tr["counters"]
    assert (c["ended_ok"], c["ended_other"], c["double_end"]) == (1, 0, 0)
    # Both of the service's close references hit the rig's one object.
    assert (c["sockets_open"], c["conn_closed"], c["close_calls"]) == (0, True, 2)
    assert c["link_notes"] == [{"state": "up"}], "the only link note is the first up"
    print(json.dumps(tr, sort_keys=True))


if __name__ == "__main__":
    main()

# SPDX-License-Identifier: Apache-2.0
# V1 Sleep/wake trace on the V1 shell unix port using the existing V1
# launcher shellkit, the real V1 zeniba_shell, zeniba_wifi, zeniba_net and
# zeniba_netapi modules. The fake radio/DNS are the launcher test stand-ins;
# no transfer runs, so no TLS or socket is needed.
#
#   micropython v1_wake_mpy.py <src> <fakes> <harness>
import sys

from shellkit import A, BASE, DOWN, FG, HOME, RUNNING, WK, board, check, h, shell, volume, z
import zeniba_netapi  # noqa: F401 - pre-boot import so the extension is frozen/reachable

SSID_A = "zeniba-synthetic-a"
KEY_A = "synthetic-passphrase-a1"
WIFI_A = ('{"v":1,"selected":"%s","networks":[{"ssid":"%s","key":"%s"}]}'
          % (SSID_A, SSID_A, KEY_A)).encode()

NET_WORKER = b'''EV_NET = 0x4E10
EVENTS = []


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == EV_NET:
        EVENTS.append("ev_net")
'''


def dump(o):
    if o is None:
        return "null"
    if o is True:
        return "true"
    if o is False:
        return "false"
    if isinstance(o, int):
        return str(o)
    if isinstance(o, str):
        out = ['"']
        for ch in o:
            c = ord(ch)
            if ch == '"':
                out.append('\\"')
            elif ch == "\\":
                out.append("\\\\")
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif c < 32:
                out.append("\\u%04x" % c)
            else:
                out.append(ch)
        out.append('"')
        return "".join(out)
    if isinstance(o, (list, tuple)):
        return "[" + ", ".join(dump(v) for v in o) + "]"
    if isinstance(o, dict):
        return "{" + ", ".join(dump(k) + ": " + dump(o[k]) for k in sorted(o)) + "}"
    return dump(str(o))


files = dict(BASE)
files["apps/net/app.json"] = b'{"worker": "worker.py", "name": "Net"}'
files["apps/net/worker.py"] = NET_WORKER
files["ca.der"] = b""
volume(files, selection=("clock", "net"), wifi=WIFI_A)
sh = shell()
for _ in range(400):
    sh.loop(1)
    if sh.svc is not None and sh.svc.link == 2:
        break
old_svc = sh.svc
boot_link = sh.zn.LINK_NAMES[sh.svc.link] if sh.svc is not None else "none"
old_mod = z.modules(WK)
old_worker = old_mod.get("worker") if old_mod else None
if old_worker is not None:
    for _ in range(200):
        sh.loop(1)
        if "ev_net" in old_worker.EVENTS:
            break
wmod = z.modules(WK)
worker_before = wmod.get("worker") if wmod else None
boot_ev_net = bool(worker_before is not None and "ev_net" in worker_before.EVENTS)
shutdown_calls = [0]
if old_svc is not None:
    orig_shutdown = old_svc.shutdown
    def _count_shutdown():
        shutdown_calls[0] += 1
        return orig_shutdown()
    old_svc.shutdown = _count_shutdown
quiet_ok = sh.quiesce()
active_after_quiesce = sh.svc is not None
shutdowns = shutdown_calls[0]
started = sh.start_defaults()
new_svc = sh.svc
for _ in range(400):
    sh.loop(1)
    if sh.svc is not None and sh.svc.link == 2:
        break
wmod2 = z.modules(WK)
worker2 = wmod2.get("worker") if wmod2 else None
new_ev_net = False
for _ in range(200):
    sh.loop(1)
    if worker2 is not None and "ev_net" in worker2.EVENTS:
        new_ev_net = True
        break
new_worker_ev_net = new_ev_net
link_up = sh.svc is not None and sh.svc.link == 2
link_name = sh.zn.LINK_NAMES[sh.svc.link] if sh.svc is not None else "none"
worker_running = z.phase(WK) == RUNNING
import zeniba_net_device as dev
driver_joins = len([x for x in dev.log if x[0] == "join"])
tr = {
    "case": "wake",
    "events": [
        {"kind": "boot", "link": boot_link},
        {"kind": "quiesce", "ok": quiet_ok},
        {"kind": "wake", "started": started},
        {"kind": "link_up", "link": link_name},
    ],
    "result": {
        "quiesce_ok": quiet_ok,
        "started": started,
        "new_worker_ev_net": new_worker_ev_net,
        "worker_running": worker_running,
        "link": link_up,
    },
    "errors": [],
    "counters": {
        "starts_after_quiesce": 1 if old_svc is not None else 0,
        "shutdowns_after_quiesce": shutdowns,
        "starts_after_wake": 1 if new_svc is not None and new_svc is not old_svc else 0,
        "driver_joins": driver_joins,
        "boot_ev_net": boot_ev_net,
        "active_after_quiesce": active_after_quiesce,
    },
}
print("TRACE " + dump(tr))

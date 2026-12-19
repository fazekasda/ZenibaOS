# SPDX-License-Identifier: Apache-2.0
# V1 Sleep/wake trace on the V1 shell unix port using the existing V1
# launcher shellkit, the real V1 zeniba_shell, zeniba_wifi, zeniba_net and
# zeniba_netapi modules. The fake radio/DNS are the launcher test stand-ins;
# no transfer runs, so no TLS or socket is needed.
#
#   micropython v1_wake_mpy.py <src> <fakes> <harness>
import sys

import shellkit as sk
from shellkit import A, BASE, DOWN, FG, HOME, RUNNING, WK, board, check, h, volume, z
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

# Boot like shellkit.shell(), but wrap zeniba_net.Service first so every
# service start in the whole scenario is observed. The V1 shell creates its
# Service inside Shell.start_network(); the wrapper records which phase it
# started in, without changing the class behaviour.
sk.boot(False)
z._clear()
board._reset()
sk.dev.log[:] = []
sk._zeniba_net._inits[0] = 0
import zeniba_shell
import zeniba_net as v1_net
START_LOG = []
PHASE = ["boot"]
_RealService = v1_net.Service


class ObservedService(_RealService):
    def __init__(self, *args, **kwargs):
        START_LOG.append(PHASE[0])
        super().__init__(*args, **kwargs)


v1_net.Service = ObservedService
zeniba_shell._ticks = z._ticks_ms
zeniba_shell._boot_buttons = lambda: 0
_log = sk.Log()
sh = zeniba_shell.Shell(log=_log, console=_log)
sh.boot()
sh.logged = _log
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
PHASE[0] = "quiesce"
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
PHASE[0] = "wake"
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
events = [
    {"kind": "boot", "link": boot_link},
    {"kind": "quiesce", "ok": quiet_ok},
    {"kind": "wake", "started": started},
    {"kind": "link_up", "link": link_name},
]
if new_svc is None:
    cleanup = {"open_handles": 0, "open_sockets": 0, "active_transfers": 0,
               "dns_pending": 0}
else:
    cleanup = {
        "open_handles": new_svc.active(),
        "open_sockets": new_svc.stats["sockets_open"],
        "active_transfers": new_svc.active(),
        "dns_pending": new_svc.stats["dns_open"],
    }
errors = [line for line in sh.logged.lines
          if "error" in line.lower() or "fail" in line.lower()]
tr = {
    "case": "wake",
    "events": events,
    "result": {
        "quiesce_ok": quiet_ok,
        "started": started,
        "new_worker_ev_net": new_worker_ev_net,
        "worker_running": worker_running,
        "link": link_up,
    },
    "errors": errors,
    "after_close": [e for e in events if e.get("kind") == "after_close"],
    "cleanup": cleanup,
    "counters": {
        "start_sequence": START_LOG,
        "starts_total": len(START_LOG),
        "starts_before_quiesce": sum(1 for p in START_LOG if p == "boot"),
        "starts_at_wake": sum(1 for p in START_LOG if p == "wake"),
        "shutdowns_after_quiesce": shutdowns,
        "driver_joins": driver_joins,
        "boot_ev_net": boot_ev_net,
        "active_after_quiesce": active_after_quiesce,
    },
}
print("TRACE " + dump(tr))

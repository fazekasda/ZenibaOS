#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run one existing N02 CPython trace script unchanged in this process and
attach the observations the parity comparison needs: observed errors,
events delivered after close, and the cleanup counters of the real V1
Service instance(s) the script created.

  python3 -I v1_observe.py <scenario> <script.py> [log]

The script's own main() runs with its assertions and prints its JSON trace;
this wrapper only adds fields derived from the live V1 Service objects and
the raw trace.
"""
import contextlib
import importlib.util
import io
import json
import sys
from pathlib import Path

SCENARIO = sys.argv[1]
SCRIPT = Path(sys.argv[2])
LOG = Path(sys.argv[3]) if len(sys.argv) > 3 else None
ROOT = SCRIPT.resolve().parents[4]
for _p in (ROOT / "experiment/network-service",
           ROOT / "experiment/network-service/test",
           ROOT / "experiment/refapps"):
    sys.path.insert(0, str(_p))

instances = []
if SCENARIO in ("clock_sync", "owner_stop", "home", "sleep"):
    import zeniba_net as zn
    RealService = zn.Service

    class ObservedService(RealService):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            instances.append(self)

    zn.Service = ObservedService

spec = importlib.util.spec_from_file_location("parity_v1_" + SCENARIO, str(SCRIPT))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

sys.argv = [str(SCRIPT)] + ([str(LOG)] if LOG is not None else [])
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    mod.main()
out = buf.getvalue()
raw = None
for line in reversed(out.splitlines()):
    s = line.strip()
    if s.startswith("{"):
        raw = json.loads(s)
        break
if raw is None:
    raise SystemExit("v1_observe: no JSON trace from %s:\n%s" % (SCRIPT, out[-2000:]))

events = raw.get("events", [])
errors = [e for e in events if e.get("kind") in
          ("open_error", "event_error", "pump_timeout", "error")]
after_close = [e for e in events if e.get("kind") == "after_close"]
if "errors" in raw and raw["errors"]:
    errors = list(raw["errors"])
raw["errors"] = errors
raw["after_close"] = after_close

if instances:
    svc = instances[-1]
    active = svc.active()
    raw["cleanup"] = {
        "open_handles": active,
        "open_sockets": svc.stats["sockets_open"],
        "active_transfers": active,
        "dns_pending": svc.stats["dns_open"],
    }
elif SCENARIO == "handover_queue":
    raw["cleanup"] = {"installed_facades": len(raw.get("result", {}).get("injected", []))}
elif SCENARIO in ("reconnect", "save_during_download"):
    text = LOG.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    released = any("every handle, socket and DNS entry was released" in l for l in lines)
    final_clean = any("final: no double end, no socket open" in l for l in lines)
    raw["cleanup"] = {
        "no_socket_open": final_clean,
        "no_double_end": final_clean,
        "every_handle_socket_dns_released": released,
    }
else:
    raise SystemExit("v1_observe: no cleanup observation for " + SCENARIO)

print(json.dumps(raw, sort_keys=True))

# SPDX-License-Identifier: Apache-2.0
#
# N02g: a failed Join & save trial (SET03) on the S06 FAT harness, against
# the real zeniba_wifi, the real P07 service and its badge port: network A
# is saved and selected, a Join & save attempt on network B with the wrong
# key meets a radio that refuses it, and the attempt is single - one join,
# failed as "rejected", credentials dropped, nothing retried, the saved
# file and its selection untouched. Synthetic only; one TRACE line, never
# an SSID or a key. Run: micropython trial_failed.py <src> <fakes>
import json
import sys
import time

SRC, FAKES = sys.argv[1:3]
sys.path.insert(0, FAKES)
sys.path.insert(0, SRC)

# The scripted radio: every association is refused at once, status -3, the
# CYW43 report of a bad key. No transfer runs: connect() is the whole radio.
class WLAN:
    joins = []  # the ssid of every connect(), for the attempt count

    def __init__(self, interface): pass
    def active(self, on=None): return True
    def config(self, pm=None, **kw): pass
    def connect(self, ssid, key): WLAN.joins.append(ssid)
    def disconnect(self): pass
    def ipconfig(self, dhcp4=None): pass
    def status(self, what=None): return -55 if what == "rssi" else -3

class _Module: pass

network = _Module()
network.STA_IF = 0
network.WLAN = WLAN
sys.modules["network"] = network
sys.modules["_zeniba_net"] = _Module()  # no transfer: DNS unused

import zeniba_net as zn
import zeniba_net_device as dev
from s06_harness import NET_A, NET_B, boot, case, check, finish, host_read, no_secret

# No instance runs: system code; no transfer opens, so nothing ever posts.
Sup = type("Sup", (), {"current": lambda self: None})

def prepare(b):
    # The owner builds the service at boot; here: before the volumes are
    # read, on the scripted radio, and attached after the boot.
    b.svc = zn.Service(dev.Port(), Sup())

case("trial_failed")
b = boot(prepare)
svc = b.svc
b.wf.attach(svc, b"synthetic-ca")

summ = b.wf.save(*NET_A)  # network A is saved and selected
file_a = host_read("wifi.json")

r = b.wf.join_network(NET_B[0], "synthetic-wrong-key-9", save=True)
check(r["phase"] == "joining" and r["mode"] == "saved" and "key" not in r, "returns at once: joining, no key")
svc.poll(); b.wf.poll()
t = b.wf.trial()
check(t["phase"] == "failed" and t["failure"] == "rejected" and "may be wrong" in t["hint"], "failed as rejected")
check(len(WLAN.joins) == 1 and svc.stats["joins"] == 1, "exactly one join attempt")
check(svc.link == zn.LINK_FAILED and svc.network() is None and b.wf._s["trial"]["key"] is None, "credentials gone")

svc.link_since = time.ticks_add(svc.link_since, -6000)  # past the first retry pause
for _ in range(150):
    svc.poll(); b.wf.poll()
check(len(WLAN.joins) == 1 and svc.stats["joins"] == 1 and svc.stats["retries"] == 0, "nothing retried")

st = b.wf.status()
kept = st["selected"] == NET_A[0] and b.wf.load()["selected"] == NET_A[0]
same = host_read("wifi.json") == file_a
check(kept and same and st["target"] is None and st["source"] is None, "A still selected, file unchanged")

tr = {"case": "trial_failed",
      "events": [{"kind": "save", "result": summ["state"]},
                 {"kind": "join", "result": r["phase"], "mode": r["mode"], "interrupted": r["interrupted"]},
                 {"kind": "poll", "result": t["phase"], "failure": t["failure"]}],
      "result": {"phase": t["phase"], "failure": t["failure"], "link": zn.LINK_NAMES[svc.link],
                 "selection_kept": kept, "file_unchanged": same},
      "counters": {"joins": svc.stats["joins"], "retries": svc.stats["retries"],
                   "interrupted": r["interrupted"], "transfers": st["transfers"]}}

def dump(o):
    """json.dumps with sorted keys: this port's dicts iterate in hash order."""
    if isinstance(o, dict): return "{" + ", ".join('"%s": %s' % (k, dump(o[k])) for k in sorted(o)) + "}"
    if isinstance(o, list): return "[" + ", ".join(dump(v) for v in o) + "]"
    return json.dumps(o)

line = "TRACE " + dump(tr)
no_secret(line, "the trace")
print(line)
finish("trial_failed")

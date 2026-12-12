# SPDX-License-Identifier: Apache-2.0
#
# SET03 host fixture: trial joins, profile edits, disable, forget and the
# status the settings UI reads.
#
#   micropython wifi_trial.py <src> <fakes>
#
# Runs on the pinned unix port with the S03 volumes on the fake flash, the
# P07 service and its badge port (zeniba_net_device.Port) unchanged. The
# radio is a network.WLAN stand-in that keeps two CYW43/lwIP behaviours the
# trial code must cope with:
#
#   - disconnect() returns before the link goes down: status() still reads
#     3 (up) for LAG_MS afterwards;
#   - the netif keeps its DHCP address across associations: if nothing
#     clears it, the next association reads up at once with the address of
#     the network it left. ipconfig(dhcp4=False) clears it, as lwIP's
#     dhcp_release_and_stop() does, and dhcp4=True arms DHCP for the next
#     association.
#
# Transfers resolve a host whose DNS answer never arrives, so they stay
# live (resolving or waiting for the link) until something ends them. No
# server runs. Prints "wifi_trial: ok" and never an SSID or a key.
import sys
import time

SRC, FAKES = sys.argv[1:3]
sys.path.insert(0, FAKES)
sys.path.insert(0, SRC)


# ---- the radio -------------------------------------------------------------------

class Radio:
    networks = {}  # ssid -> (key, address)
    link = None  # the ssid the driver is associated with
    ip = None  # the netif's address
    dhcp = True
    lease_at = None  # (address, ticks) of a DHCP lease on its way
    pending = None  # (ssid, key, ticks) of a join on its way
    down_at = None  # ticks of the link-down event after disconnect()
    code = 0  # status after a failed join
    active = False
    join_ms = 60
    LAG_MS = 40
    DHCP_MS = 20
    silent = ()  # joins never answer
    noip = ()  # associates, never gets a lease
    joins = []  # ssid of every connect()
    pm = []  # every pm value configured


def _now():
    return time.ticks_ms()


def _due(t):
    return t is not None and time.ticks_diff(_now(), t) >= 0


def _tick():
    r = Radio
    if _due(r.down_at):
        r.link = None
        r.down_at = None
    p = r.pending
    if p is not None and _due(p[2]) and p[0] not in r.silent:
        r.pending = None
        net = r.networks.get(p[0])
        if net is None:
            r.code = -2
        elif net[0] != p[1]:
            r.code = -3
        else:
            r.code = 0
            r.link = p[0]
            if r.ip is None and r.dhcp and p[0] not in r.noip:
                r.lease_at = (net[1], time.ticks_add(_now(), r.DHCP_MS))
    if r.lease_at is not None and _due(r.lease_at[1]):
        if r.link is not None and r.networks[r.link][1] == r.lease_at[0]:
            r.ip = r.lease_at[0]
        r.lease_at = None


class _WLAN:
    PM_NONE = 0xA11140
    PM_POWERSAVE = 0x111022

    def __init__(self, interface):
        pass

    def active(self, on=None):
        if on is None:
            return Radio.active
        Radio.active = bool(on)

    def config(self, pm=None, **kw):
        if pm is not None:
            Radio.pm.append(pm)

    def connect(self, ssid, key):
        Radio.joins.append(ssid)
        Radio.code = 0
        Radio.pending = (ssid, key, time.ticks_add(_now(), Radio.join_ms))

    def disconnect(self):
        Radio.pending = None
        Radio.code = 0
        if Radio.link is not None and Radio.down_at is None:
            Radio.down_at = time.ticks_add(_now(), Radio.LAG_MS)

    def ipconfig(self, dhcp4=None):
        if dhcp4 is False:
            Radio.ip = None
            Radio.lease_at = None
            Radio.dhcp = False
        elif dhcp4:
            Radio.dhcp = True

    def ifconfig(self):
        return (Radio.ip or "0.0.0.0", "255.255.255.0", "0.0.0.0", "0.0.0.0")

    def status(self, what=None):
        _tick()
        if what == "rssi":
            return -55
        if Radio.link is not None:
            return 3 if Radio.ip is not None else 2
        if Radio.pending is not None:
            return 1
        return Radio.code


def drop():
    """The access point goes away: link down, address kept, as lwIP does."""
    Radio.link = None
    Radio.down_at = None


class _Module:
    pass


network = _Module()
network.STA_IF = 0
network.WLAN = _WLAN
sys.modules["network"] = network

_dns = {}
_next = [1]


def _dns_start(host):
    _next[0] += 1
    _dns[_next[0]] = host
    return _next[0]


def _dns_poll(t):
    return None  # the answer never arrives: the transfer stays live


def _dns_cancel(t):
    _dns.pop(t, None)


zn_dns = _Module()
zn_dns.dns_start, zn_dns.dns_poll, zn_dns.dns_cancel = _dns_start, _dns_poll, _dns_cancel
zn_dns.init = lambda: None
sys.modules["_zeniba_net"] = zn_dns

import zeniba_net as zn  # noqa: E402
import zeniba_net_device as dev  # noqa: E402
from s06_harness import (NET_A, NET_B, NET_C, NET_D, NET_E, boot, check, errno_of, finish,  # noqa: E402
                         host_read, host_write, no_secret)
import s03_harness as h  # noqa: E402
import rp2  # noqa: E402

ADDR = {NET_A[0]: "10.0.1.20", NET_B[0]: "10.0.2.20", NET_E[0]: "10.0.5.20"}
Radio.networks = {NET_A[0]: (NET_A[1], ADDR[NET_A[0]]), NET_B[0]: (NET_B[1], ADDR[NET_B[0]]),
                  NET_E[0]: (NET_E[1], ADDR[NET_E[0]]), NET_D[0]: (NET_D[1], "10.0.4.20")}


# ---- the supervisor and a worker ---------------------------------------------------

class Sup:
    """Synchronous stand-in for _zeniba: generation-checked posts, current()
    bound only inside a callback."""

    def __init__(self):
        self.generation = [0, 0]
        self.ctx = None
        self.queue = []

    def current(self):
        return self.ctx

    def occupant(self, slot):
        return self.generation[slot]

    def post(self, slot, generation, kind, arg):
        if generation == 0 or self.generation[slot] != generation:
            return zn.SV_ERR_STALE
        self.queue.append((slot, generation, kind, arg))
        return zn.SV_OK

    def call(self, slot, fn, *args):
        self.ctx = (slot, self.generation[slot])
        try:
            return fn(*args)
        finally:
            self.ctx = None


class Worker:
    """Slot 1. Holds one transfer that never completes."""

    def __init__(self, sv, svc):
        self.sv, self.svc = sv, svc
        sv.generation[1] += 1
        self.gen = sv.generation[1]
        self.t = sv.call(1, svc.open, "https://slow.test/x", 1024, 600000, 600000)

    def ends(self):
        return [(zn.end_code(a), self.t.detail) for s, g, k, a in self.sv.queue
                if s == 1 and g == self.gen and k == zn.EV_END and zn.end_id(a) == self.t.id]

    def close(self):
        self.sv.call(1, self.t.close)


def pump(ms, until=None):
    end = time.ticks_add(_now(), ms)
    while time.ticks_diff(end, _now()) > 0:
        svc.poll()
        b.wf.poll()
        if until is not None and until():
            return True
        time.sleep_ms(2)
    return until is None


def trial_done():
    t = b.wf.trial()
    return t is not None and t["phase"] != b.wf.T_JOINING


def on(label):
    return Radio.link == label


def no_retry(what):
    """Moves the link's last change 6 s back, past the first retry pause,
    and checks that no join follows."""
    n = len(Radio.joins)
    svc.link_since = time.ticks_add(svc.link_since, -6000)
    pump(300)
    check(len(Radio.joins) == n and Radio.link is None and Radio.pending is None,
          "%s: no automatic retry and no fallback join (%d joins after)" % (what, len(Radio.joins) - n))


def stored():
    return host_read("wifi.json")


def flash_ops():
    return rp2.counts["erase"] + rp2.counts["program"]


def leaks(*values):
    no_secret(repr(values), "the reasons, hints and errors")


def message(fn, *args):
    try:
        fn(*args)
    except Exception as e:  # noqa: BLE001
        return "%s: %s" % (type(e).__name__, e)
    return ""


# ---- boot: network A saved earlier and joined by start() ------------------------------
h.case("trial fixture")
h.make_vendor_fat()
b = boot()
b.wf.save(*NET_A)
h.down()
b = boot()
b.wf.boot_read(lambda line: None)
sv = Sup()
svc = zn.Service(dev.Port(), sv)
b.wf.attach(svc, b"ca")
st = b.wf.status()
check(st["link"] == "off" and st["ssid"] is None and st["selected"] == NET_A[0] and st["trial"] is None,
      "status before the join: off, A selected, no trial")
check(b.wf.start() and pump(3000, lambda: svc.link == zn.LINK_UP), "start() joins the saved network A")
st = b.wf.status()
check(st["ssid"] == NET_A[0] and st["source"] == "saved" and st["selected"] == NET_A[0]
      and st["ip"] == ADDR[NET_A[0]] and st["rssi"] == -55 and st["transfers"] == 0,
      "status: live A from the saved settings, its address and signal (%r, %r)" % (st["ip"], st["rssi"]))
check(st["power_save"] is False and Radio.pm == [_WLAN.PM_NONE], "power saving is off by default")
w = Worker(sv, svc)
pump(50)
check(b.wf.status()["transfers"] == 1, "status counts the live transfer a switch would end")
file_a = stored()

# ---- guest context, bad arguments ------------------------------------------------
check(errno_of(sv.call, 1, b.wf.join_network, NET_B[0], NET_B[1]) == "WifiError",
      "join_network() from a guest is refused")
check(errno_of(b.wf.join_network, NET_B[0], "short") == "ValueError", "an invalid key is refused")
check(svc.link == zn.LINK_UP and on(NET_A[0]) and w.ends() == [], "refusals changed nothing")

# ---- Join once with a wrong key: one attempt, then off ----------------------------
joins0 = len(Radio.joins)
r = b.wf.join_network(NET_B[0], "synthetic-wrong-key-9")
check(r["phase"] == "joining" and r["mode"] == "once" and r["interrupted"] == 1 and "key" not in r,
      "join_network() returns at once: joining, one transfer ended, no key in the result")
st = b.wf.status()
check(st["source"] == "trial" and st["target"] == NET_B[0] and st["ssid"] is None and st["selected"] == NET_A[0],
      "status while joining: the trial's target, A still the saved selection")
pump(50)
check(w.ends() == [(zn.ERR_LINK, b.wf.LINK_RECONNECT)], "the worker's transfer got one END: link, detail 5")
pump(3000, trial_done)
r = b.wf.trial()
check(r["phase"] == "failed" and r["failure"] == "rejected" and "may be wrong" in r["hint"],
      "a refused join fails as rejected, the hint says the key may be wrong (%r)" % (r["failure"],))
check(svc.link == zn.LINK_FAILED and svc.network() is None and b.wf._s["trial"]["key"] is None,
      "the trial's credentials are gone from the service and the module")
st = b.wf.status()
check(st["failure"] == "rejected" and st["target"] is None and st["ssid"] is None and st["selected"] == NET_A[0],
      "status after the failure: the reason, no live network, A still selected")
check(len(Radio.joins) == joins0 + 1 and stored() == file_a, "one join attempt, the file unchanged")
no_retry("a failed Join once")
leaks(r["reason"], r["hint"], st["hint"])
w.close()

# ---- not found, timeout, no address ------------------------------------------------
r = b.wf.join_network(*NET_C)
pump(3000, trial_done)
check(b.wf.trial()["failure"] == "not-found", "an unknown network fails as not-found")
no_retry("a network that was not found")
Radio.silent = (NET_D[0],)
b.wf.join_network(NET_D[0], NET_D[1], timeout_ms=300)
check(not pump(250, trial_done) and b.wf.trial()["phase"] == "joining", "a silent network is still joining at 250 ms")
pump(3000, trial_done)
check(b.wf.trial()["failure"] == "timeout", "and fails as timeout at its deadline")
no_retry("a timed-out join")
Radio.silent, Radio.noip = (), (NET_D[0],)
b.wf.join_network(NET_D[0], NET_D[1], timeout_ms=300)
pump(3000, trial_done)
check(b.wf.trial()["failure"] == "no-address", "an association without a lease fails as no-address")
no_retry("a join without an address")
Radio.noip = ()

# ---- cancel --------------------------------------------------------------------
Radio.join_ms = 2000
w = Worker(sv, svc)
b.wf.join_network(*NET_B)
pump(100)
r = b.wf.cancel_join()
check(r["phase"] == "cancelled" and svc.link == zn.LINK_OFF and svc.network() is None
      and b.wf._s["trial"]["key"] is None, "cancel_join(): cancelled, link off, credentials dropped")
pump(2500)
check(Radio.link is None and svc.link == zn.LINK_OFF, "the cancelled join never associates")
no_retry("a cancelled join")
check(b.wf.cancel_join()["phase"] == "cancelled", "a second cancel_join() changes nothing")
Radio.join_ms = 60
w.close()

# ---- Join once succeeds on B, with B's own address ------------------------------------
b.wf.select(NET_A[0])
b.wf.reconnect()
pump(3000, lambda: svc.link == zn.LINK_UP)
check(on(NET_A[0]) and Radio.ip == ADDR[NET_A[0]], "back on A")
w = Worker(sv, svc)
pump(50)
r = b.wf.join_network(*NET_B)
check(r["interrupted"] == 1, "the switch ended the worker's transfer")
pump(3000, trial_done)
st = b.wf.status()
check(b.wf.trial()["phase"] == "connected" and st["ssid"] == NET_B[0] and st["source"] == "once"
      and st["selected"] == NET_A[0], "Join once: connected to B, live B, A still the saved selection")
check(st["ip"] == ADDR[NET_B[0]], "the link came up with B's address, not A's stale one (%r)" % (st["ip"],))
check(stored() == file_a, "Join once wrote nothing")
w.close()
# The session rejoins B after an outage.
joins0 = len(Radio.joins)
drop()
pump(100, lambda: svc.link == zn.LINK_LOST)
svc.link_since = time.ticks_add(svc.link_since, -6000)
pump(3000, lambda: svc.link == zn.LINK_UP)
check(len(Radio.joins) == joins0 + 1 and Radio.joins[-1] == NET_B[0] and b.wf.status()["ssid"] == NET_B[0],
      "after an outage the session joins B again by itself")
# A new service (wake from Sleep, restart) starts from the saved settings.
svc.shutdown()
svc = zn.Service(dev.Port(), sv)
b.wf.attach(svc, b"ca")
check(b.wf.start() and pump(3000, lambda: svc.link == zn.LINK_UP) and on(NET_A[0])
      and b.wf.status()["source"] == "saved", "a new service joins the saved network A, not the session")

# ---- Join & save ------------------------------------------------------------------
ops0 = flash_ops()
b.wf.save(NET_C[0], NET_C[1], select=False)
plain_save_ops = flash_ops() - ops0
file_ac = stored()
r = b.wf.join_network(NET_B[0], "synthetic-wrong-key-9", save=True)
check(r["mode"] == "saved", "Join & save started")
pump(3000, trial_done)
check(b.wf.trial()["phase"] == "failed" and stored() == file_ac, "a failed Join & save writes nothing")
no_retry("a failed Join & save")
r = b.wf.join_network(*NET_B, save=True)
check(stored() == file_ac, "nothing is saved before the association")
pump(3000, trial_done)
st = b.wf.status()
summ = b.wf.load()
check(b.wf.trial()["phase"] == "saved" and st["source"] == "saved" and summ["selected"] == NET_B[0]
      and st["ip"] == ADDR[NET_B[0]], "Join & save: joined B with its address, then saved and selected it")
check(b.wf.selected_config() == {"ssid": NET_B[0], "key": NET_B[1]}, "the saved record has B's key")
b.wf.save(*NET_D, select=False)
check(len(b.wf.load()["networks"]) == 4, "four networks saved")
joins0 = len(Radio.joins)
check(errno_of(b.wf.join_network, NET_E[0], NET_E[1], True) == "FullError"
      and len(Radio.joins) == joins0 and on(NET_B[0]), "a fifth without a replacement is refused before any join")
check(errno_of(b.wf.join_network, NET_E[0], NET_E[1], True, "not-saved") == "ValueError",
      "a replacement that is not saved is refused")
leaks(message(b.wf.join_network, NET_E[0], NET_E[1], True))
before = stored()
ops0 = flash_ops()
b.wf.join_network(NET_E[0], NET_E[1], True, NET_C[0])
pump(3000, trial_done)
names = [n["ssid"] for n in b.wf.load()["networks"]]
check(b.wf.trial()["phase"] == "saved" and names == [NET_A[0], NET_E[0], NET_B[0], NET_D[0]]
      and b.wf.current()["selected"] == NET_E[0], "E took C's place and is selected")
check(flash_ops() - ops0 == plain_save_ops, "the replacement was one save (%d flash operations, a plain save %d)"
      % (flash_ops() - ops0, plain_save_ops))
# Connected but not saved: the volume goes away during the join.
b.wf.join_network(*NET_A, save=True)
b.zv.release_public()
pump(3000, trial_done)
r = b.wf.trial()
st = b.wf.status()
check(r["phase"] == "connected-not-saved" and r["reason"] == "save raised OSError errno 19"
      and st["ssid"] == NET_A[0] and st["source"] == "once", "the save failed after the join: connected, not saved")
b.zv.retry_public()
check(b.wf.load()["selected"] == NET_E[0], "the file still selects E")
leaks(r["reason"])

# ---- malformed file -----------------------------------------------------------------
good = stored()
b.zv.release_public()
host_write("wifi.json", b'{"v": 1, "selected": ')
b.zv.retry_public()
joins0 = len(Radio.joins)
for name, call in (("join_network", lambda: b.wf.join_network(NET_B[0], NET_B[1], True)),
                   ("replace", lambda: b.wf.replace(NET_A[0], *NET_B)),
                   ("edit", lambda: b.wf.edit(NET_A[0], key=NET_B[1])),
                   ("forget_network", lambda: b.wf.forget_network(NET_A[0]))):
    check(errno_of(call) == "MalformedError", "%s refuses a malformed file" % name)
check(stored() == b'{"v": 1, "selected": ' and len(Radio.joins) == joins0, "nothing written, nothing joined")
leaks(message(b.wf.edit, NET_A[0], None, NET_B[1]))
b.wf.join_network(NET_B[0], NET_B[1], True, None, True)
pump(3000, trial_done)
check(b.wf.trial()["phase"] == "saved" and [n["ssid"] for n in b.wf.load()["networks"]] == [NET_B[0]],
      "with the wearer's confirmation Join & save replaces the malformed file")

# ---- edit, rekey, replace -------------------------------------------------------------
b.wf.save(*NET_A, select=False)
b.wf.rekey(NET_A[0], "synthetic-wrong-key-9")
summ = b.wf.load()
check(summ["selected"] == NET_B[0] and b.wf._s["record"]["networks"][1] == (NET_A[0], "synthetic-wrong-key-9"),
      "rekey changes the key only")
b.wf.edit(NET_B[0], new_ssid=NET_E[0], key=NET_E[1])
check(b.wf.selected_config() == {"ssid": NET_E[0], "key": NET_E[1]}, "edit renames and rekeys; the selection follows")
check(errno_of(b.wf.edit, NET_E[0], NET_A[0]) == "ValueError", "a rename onto a saved name is refused")
check(svc.link == zn.LINK_UP and on(NET_B[0]), "edits never touch the link")
b.wf.replace(NET_E[0], *NET_B)
check(b.wf.selected_config() == {"ssid": NET_B[0], "key": NET_B[1]}, "replace swaps one network for another")
leaks(message(b.wf.edit, NET_A[0], None, "short"), message(b.wf.edit, NET_A[0], NET_B[0]),
      message(b.wf.replace, NET_E[0], *NET_A), message(b.wf.join_network, NET_E[0], "short"))

# ---- forget -----------------------------------------------------------------------
b.wf.reconnect()
pump(3000, lambda: svc.link == zn.LINK_UP)
w = Worker(sv, svc)
pump(50)
r = b.wf.forget_network(NET_A[0])
check(not r["disconnected"] and svc.link == zn.LINK_UP, "forgetting another network leaves the link up")
r = b.wf.forget_network(NET_B[0])
check(r["disconnected"] and r["interrupted"] == 1 and svc.link == zn.LINK_OFF and r["summary"]["selected"] is None,
      "forgetting the live network disconnects and ends its transfer")
pump(100)
check(w.ends() == [(zn.ERR_LINK, b.wf.LINK_RECONNECT)] and Radio.link is None, "one END, the radio left")
no_retry("a forgotten network")
w.close()
b.wf.save(*NET_A)
b.wf.save(*NET_B)
b.wf.reconnect()
pump(3000, lambda: svc.link == zn.LINK_UP)
check(errno_of(b.wf.forget_all) == "ValueError" and len(b.wf.load()["networks"]) == 2,
      "forget_all() without confirmation writes nothing")
r = b.wf.forget_all(True)
check(r["disconnected"] and r["summary"]["networks"] == [] and svc.link == zn.LINK_OFF,
      "forget_all(True): nothing saved, the live network disconnected")
no_retry("forget_all")
b.zv.release_public()
host_write("wifi.json", b"not json")
b.zv.retry_public()
check(b.wf.forget_all(True)["summary"]["state"] == "ok", "forget_all(True) also replaces a malformed file")

# ---- disable --------------------------------------------------------------------
b.wf.save(*NET_A)
b.wf.reconnect()
pump(3000, lambda: svc.link == zn.LINK_UP)
w = Worker(sv, svc)
pump(50)
r = b.wf.disable()
check(r == {"interrupted": 1, "saved": True, "reason": ""} and svc.link == zn.LINK_OFF and svc.network() is None,
      "disable(): the transfer ended, link off, saved for the next boot")
check(b.wf.load()["selected"] is None and [n["ssid"] for n in b.wf.load()["networks"]] == [NET_A[0]],
      "the file keeps the network and selects none")
no_retry("disable")
w.close()
b.wf.attach(svc, b"ca")
check(not b.wf.start() and svc.link == zn.LINK_OFF, "after disable, start() stays off")
b.wf.select(NET_A[0])
b.wf.reconnect()
pump(3000, lambda: svc.link == zn.LINK_UP)
b.zv.release_public()
r = b.wf.disable()
check(r["saved"] is False and r["reason"] == "save raised OSError errno 19" and svc.link == zn.LINK_OFF,
      "disable() with the volume away: off now, and says it is not saved")
b.zv.retry_public()

# ---- reconnect replaces a trial; power saving ------------------------------------------
Radio.join_ms = 1000
b.wf.join_network(*NET_B)
b.wf.reconnect()
check(b.wf.trial()["phase"] == "cancelled", "a reconnect cancels a running trial")
Radio.join_ms = 60
pump(3000, lambda: svc.link == zn.LINK_UP)
check(on(NET_A[0]) and b.wf.status()["source"] == "saved", "and joins the saved network")
Radio.pm[:] = []
check(b.wf.set_power_save(True) and b.wf.status()["power_save"] and Radio.pm == [_WLAN.PM_POWERSAVE],
      "power saving turns on at once")
b.wf.join_network(*NET_B)
pump(3000, trial_done)
check(Radio.pm[-1] == _WLAN.PM_POWERSAVE, "and stays on for the next join")
check(not b.wf.set_power_save(False) and Radio.pm[-1] == _WLAN.PM_NONE and not b.wf.power_save(),
      "and turns off again")

svc.shutdown()
check(svc.stats["double_end"] == 0 and svc.stats["sockets_open"] == 0 and svc.stats["dns_open"] == 0,
      "final: no double end, no socket or DNS request left")
finish("wifi_trial")

# SPDX-License-Identifier: Apache-2.0
#
# S06 host fixture: saved settings and the P07 network service together.
#
#   micropython wifi_network.py <src> <fakes> <fixture host> <port> <ca.der> <run id>
#
# Runs on the pinned unix port with the S03 volumes on the fake flash and the
# P07 badge port (zeniba_net_device.Port): its sockets and mbedTLS are real.
# The radio is simulated. Two synthetic networks, A and B, each have their own
# credentials and their own DNS answer for the fixture host: A resolves it to
# 127.0.0.1, B to 127.0.0.2, where test/run.py runs one P06 server each, on
# the same port. A connection to the other network's address is refused, so a
# fetch can only reach the server of the network the radio is associated
# with, and the server logs show which network carried each request.
#
# Prints "S06 TL <ms> ..." timeline lines, "S06 REQUEST <id> <network>
# <expect>" for every request the runner must find in the fixture logs, and
# "wifi_network: ok". Never prints an SSID or key.
import sys
import time

SRC, FAKES, HOST, PORT, CA, RUN_ID = sys.argv[1:7]
PORT = int(PORT)
sys.path.insert(0, FAKES)
sys.path.insert(0, SRC)

with open(CA, "rb") as _f:
    CA_DER = _f.read()


# ---- the simulated radio ------------------------------------------------------

JOIN_MS = 30


class Radio:
    # ssid -> (key, address of the fixture host on that network, label)
    networks = {}
    associated = None  # ssid
    status = 0
    pending = None  # (ssid, key, ready_at)
    joins = []  # (label or "?", outcome)
    fail_connect = 0  # the next n connect() calls raise OSError(EIO)


class _WLAN:
    PM_NONE = 0

    def __init__(self, interface):
        pass

    def active(self, on):
        pass

    def config(self, **kw):
        pass

    def connect(self, ssid, key):
        if Radio.fail_connect:
            Radio.fail_connect -= 1
            raise OSError(5)  # the driver refused, as CYW43 can when busy
        Radio.associated = None
        Radio.status = 1  # joining
        Radio.pending = (ssid, key, time.ticks_add(time.ticks_ms(), JOIN_MS))

    def disconnect(self):
        Radio.associated = None
        Radio.status = 0
        Radio.pending = None

    def status(self):
        p = Radio.pending
        if p is not None and time.ticks_diff(time.ticks_ms(), p[2]) >= 0:
            Radio.pending = None
            net = Radio.networks.get(p[0])
            if net is None:
                Radio.status = -2  # no network
                Radio.joins.append(("?", "no-network"))
            elif net[0] != p[1]:
                Radio.status = -3  # bad auth
                Radio.joins.append((net[2], "bad-auth"))
            else:
                Radio.status = 3
                Radio.associated = p[0]
                Radio.joins.append((net[2], "up"))
        return Radio.status


def label():
    return Radio.networks[Radio.associated][2] if Radio.associated else None


class _Module:
    pass


network = _Module()
network.STA_IF = 0
network.WLAN = _WLAN
sys.modules["network"] = network

_dns = {}
_next = [1]


def _dns_start(host):
    t = _next[0]
    _next[0] += 1
    _dns[t] = host
    return t


def _dns_poll(t):
    host = _dns.pop(t)
    if Radio.associated is None:
        return -1
    if host != HOST:
        return -100
    return Radio.networks[Radio.associated][1]


def _dns_cancel(t):
    _dns.pop(t, None)


zn_dns = _Module()
zn_dns.dns_start, zn_dns.dns_poll, zn_dns.dns_cancel = _dns_start, _dns_poll, _dns_cancel
zn_dns.init = lambda: None
sys.modules["_zeniba_net"] = zn_dns

# Everything is imported before the first boot mounts the private volume at
# "/", after which these directories are out of reach.
import binascii  # noqa: E402
import hashlib  # noqa: E402

import zeniba_net as zn  # noqa: E402
import zeniba_net_device as dev  # noqa: E402
from s06_harness import NET_A, NET_B, boot, check, down, errno_of, finish, host_read, host_write  # noqa: E402
import s03_harness as h  # noqa: E402
import rp2  # noqa: E402

Radio.networks = {NET_A[0]: (NET_A[1], "127.0.0.1", "A"), NET_B[0]: (NET_B[1], "127.0.0.2", "B")}

T0 = time.ticks_ms()


def tl(text):
    print("S06 TL %d %s" % (time.ticks_diff(time.ticks_ms(), T0), text))


class Port(dev.Port):
    """The badge port. Only the routing is simulated: a connection goes out
    only to the address of the associated network."""

    def __init__(self):
        super().__init__()
        self.raw = []
        self.connects = []  # (network label, address)

    def connect(self, addr, port):
        if Radio.associated is None or addr != Radio.networks[Radio.associated][1]:
            raise OSError(113)  # EHOSTUNREACH
        self.connects.append((label(), addr))
        s = super().connect(addr, port)
        self.raw.append(s)
        return s


# ---- the supervisor -----------------------------------------------------------


class Sup:
    """Synchronous stand-in for _zeniba with the P03/P04 event contract:
    generation-checked posts, depth-8 queues, current() bound only inside a
    callback, stopped notices."""

    DEPTH = 8

    def __init__(self):
        self.generation = [0, 0]
        self.next_gen = [1, 1]
        self.instances = [None, None]
        self.queues = [[], []]
        self.notes = []
        self.ctx = None
        self.delivered = []  # (slot, generation, kind, arg)

    def current(self):
        return self.ctx

    def occupant(self, slot):
        return self.generation[slot]

    def post(self, slot, generation, kind, arg):
        if generation == 0 or self.generation[slot] != generation:
            return zn.SV_ERR_STALE
        if len(self.queues[slot]) >= self.DEPTH:
            return zn.SV_ERR_FULL
        self.queues[slot].append((generation, kind, arg))
        return zn.SV_OK

    def launch(self, slot, app):
        assert not self.generation[slot]
        g = self.next_gen[slot]
        self.next_gen[slot] += 1
        self.generation[slot] = g
        self.instances[slot] = app
        self.queues[slot] = []
        self.call(slot, g, app.start, (slot, g))
        return g

    def stop(self, slot, generation):
        if self.generation[slot] != generation:
            return zn.SV_ERR_STALE
        self.generation[slot] = 0
        self.instances[slot] = None
        self.queues[slot] = []
        self.notes.append((2, slot, generation))
        return zn.SV_OK

    def call(self, slot, g, fn, *args):
        self.ctx = (slot, g)
        try:
            fn(*args)
        finally:
            self.ctx = None

    def run(self):
        for slot in (0, 1):
            while self.queues[slot]:
                g, kind, arg = self.queues[slot].pop(0)
                app = self.instances[slot]
                if app is None or g != self.generation[slot]:
                    continue
                self.delivered.append((slot, g, kind, arg))
                # on_event is optional, as in zl_call_event().
                if hasattr(app, "on_event"):
                    self.call(slot, g, app.on_event, (slot, g), kind, arg)


# ---- guests ---------------------------------------------------------------------

BODY = 65536
BODY_SHA256 = "ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f"


def url(name, pause_ms, interval_ms=10):
    rid = "%s-%s" % (RUN_ID, name)
    return rid, "https://%s:%d/paced/%s?size=%d&seed=zenibaos&first_pause_ms=%d&interval_ms=%d" % (
        HOST, PORT, rid, BODY, pause_ms, interval_ms)


class Fetcher:
    """Opens one transfer at start() and records what it hears. on_first,
    if set, runs inside the callback that read the first bytes: that is
    where a guest saves settings during the paced pause."""

    def __init__(self, name, pause_ms, on_first=None):
        self.rid, self.url = url(name, pause_ms)
        self.on_first = on_first
        self.bytes = 0
        self.hash = hashlib.sha256()
        self.ends = []  # (code, detail)
        self.foreign = 0
        self.first_ms = None
        self.final_ms = None
        self.header = None
        self.t = None
        self.error = None
        self.buf = bytearray(512)

    def start(self, ctx):
        self.ctx = ctx
        self.t = WIFI_SVC[0].open(self.url, buffer=1024, idle_ms=20000, deadline_ms=60000)

    def on_event(self, ctx, kind, arg):
        t = self.t
        tid = zn.end_id(arg) if kind == zn.EV_END else arg
        if t is None or tid != t.id:
            self.foreign += 1
            return
        if kind == zn.EV_READABLE:
            while True:
                n = t.readinto(self.buf)
                if not n:
                    break
                self.hash.update(memoryview(self.buf)[:n])
                self.bytes += n
            if self.first_ms is None and self.bytes:
                self.first_ms = time.ticks_ms()
                tl("first-bytes %s gen=%d bytes=%d" % (self.rid, ctx[1], self.bytes))
                if self.on_first is not None:
                    try:
                        self.on_first(self)
                    except Exception as e:  # noqa: BLE001
                        self.error = e
            return
        if kind == zn.EV_END:
            self.ends.append(t.result())
            self.header = t.header("x-zeniba-body-sha256")
            self.final_ms = time.ticks_ms()
            tl("end %s gen=%d code=%s detail=%d bytes=%d" % (self.rid, ctx[1], zn.NAMES[t.code], t.detail, self.bytes))
            t.close()

    def digest(self):
        return binascii.hexlify(self.hash.digest()).decode()


class Idle:
    def __init__(self):
        self.events = []

    def start(self, ctx):
        pass

    def on_event(self, ctx, kind, arg):
        self.events.append((kind, arg))


# ---- the rig ------------------------------------------------------------------

WIFI_SVC = [None]
LINK_SAMPLES = []


def pump(ms, until=None):
    """Core 0's loop: the service, the saved-settings poll, stopped
    notices, then the dispatchers. Samples the link after every step."""
    end = time.ticks_add(time.ticks_ms(), ms)
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        svc.poll()
        r = b.wf.poll()
        if r is not None:
            tl("reconnect applied requests=%d-%d result=%r" % (r[0], r[1], r[2:]))
        for kind, slot, g in sv.notes:
            svc.instance_stopped(slot, g)
        sv.notes = []
        sv.run()
        LINK_SAMPLES.append((svc.link, label()))
        if until is not None and until():
            return True
        time.sleep_ms(2)
    return until is None


def flash_writes():
    return rp2.counts["erase"] + rp2.counts["program"]


def stored_selected():
    data = host_read("wifi.json")
    import json

    return json.loads(data)["selected"] if data else None


# ---- boot: settings saved earlier, read by the boot reader, joined by start() ----
h.case("network fixture")
h.make_vendor_fat()
b = boot()
b.wf.save(*NET_A)
down()
b = boot()
summ = b.wf.boot_read(lambda line: print(line))
check(summ["state"] == "ok" and b.wf.selected_config()["ssid"] == NET_A[0], "boot reader: network A selected")
sv = Sup()
port = Port()
svc = zn.Service(port, sv)
WIFI_SVC[0] = svc
b.wf.attach(svc, CA_DER)
check(b.wf.start(), "start() configures the service and starts a join")
check(svc.link == zn.LINK_JOINING, "start() returns without waiting for the join")
pump(3000, lambda: svc.link == zn.LINK_UP)
check(svc.link == zn.LINK_UP and label() == "A", "joined network A with its saved credentials")
tl("link up network=%s joins=%d" % (label(), svc.stats["joins"]))
FACADE = b.wf.facade()

# ---- 1. save new credentials during a paced response ----
saved = {}


def save_b(f):
    saved["writes0"] = flash_writes()
    saved["t0"] = time.ticks_ms()
    saved["link"] = (svc.link, label())
    saved["summary"] = FACADE.save(*NET_B)
    saved["t1"] = time.ticks_ms()
    saved["writes"] = flash_writes() - saved["writes0"]
    saved["stored"] = stored_selected()
    tl("save from guest gen=%d flash_ops=%d took_ms=%d selected-on-flash=%s" % (
        f.ctx[1], saved["writes"], time.ticks_diff(saved["t1"], saved["t0"]),
        "B" if saved["stored"] == NET_B[0] else "?"))


joins0 = svc.stats["joins"]
LINK_SAMPLES[:] = []
old = Fetcher("old", 1500, save_b)
g_old = sv.launch(1, old)
print("S06 REQUEST %s A ok" % old.rid)
pump(30000, lambda: old.ends)
check(old.error is None and "summary" in saved, "the guest's save ran inside its callback (%r)" % (old.error,))
check(saved.get("writes", 0) > 0 and saved.get("stored") == NET_B[0],
      "the save reached flash before it returned: wifi.json selects B (%d flash operations)" % saved.get("writes", 0))
check(old.first_ms is not None and old.final_ms is not None
      and time.ticks_diff(saved["t0"], old.first_ms) >= 0 and time.ticks_diff(old.final_ms, saved["t1"]) > 0,
      "the save ran after the first bytes and before the final bytes")
check(old.ends == [(zn.OK, BODY)] and old.bytes == BODY and old.digest() == BODY_SHA256
      and old.header == BODY_SHA256, "the transfer completed: one ok END, 65,536 bytes, digest matches")
check(svc.stats["joins"] == joins0 and svc.stats["link_lost"] == 0
      and all(s == (zn.LINK_UP, "A") for s in LINK_SAMPLES),
      "the association stayed on A throughout: no join, no loss (%d samples)" % len(LINK_SAMPLES))
check(port.connects[-1] == ("A", "127.0.0.1"), "the transfer went over network A")
check(FACADE.saved()["selected"] == NET_B[0] and FACADE.link() == "up", "the guest sees B saved, link up")
sv.stop(1, g_old)
pump(50)

# ---- 2. explicit reconnect from a guest, then a fetch on network B ----
def ask_reconnect():
    n[0] = FACADE.reconnect()


def select_a_and_reconnect():
    FACADE.select(NET_A[0])
    n[0] = FACADE.reconnect()


asker = Idle()
g_ask = sv.launch(1, asker)
n = [None]
sv.call(1, g_ask, ask_reconnect)
check(svc.link == zn.LINK_UP and label() == "A", "a guest's reconnect request changes nothing until core 0 applies it")
pump(3000, lambda: svc.link == zn.LINK_UP and label() == "B")
check(FACADE.result(n[0]) == ("joining", 0, ""), "the request was applied: joining, no transfer interrupted (%r)"
      % (FACADE.result(n[0]),))
check(svc.link == zn.LINK_UP and label() == "B" and svc.stats["joins"] == joins0 + 1,
      "the badge left A and joined B with B's saved credentials")
tl("link up network=%s joins=%d" % (label(), svc.stats["joins"]))
sv.stop(1, g_ask)
pump(50)
new = Fetcher("new", 200)
g_new = sv.launch(1, new)
print("S06 REQUEST %s B ok" % new.rid)
pump(30000, lambda: new.ends)
check(new.ends == [(zn.OK, BODY)] and new.digest() == BODY_SHA256, "the fetch after the reconnect completed, digest matches")
check(port.connects[-1] == ("B", "127.0.0.2"), "and went over network B")
sv.stop(1, g_new)
pump(50)

# ---- 3. reconnect interrupts live transfers: one END each, to the right instance ----
fg = Fetcher("cut-fg", 5000)
w2 = Fetcher("cut-w", 5000)
g_fg = sv.launch(0, fg)
g_w2 = sv.launch(1, w2)
print("S06 REQUEST %s B cut" % fg.rid)
print("S06 REQUEST %s B cut" % w2.rid)
pump(15000, lambda: fg.first_ms is not None and w2.first_ms is not None)
check(fg.first_ms is not None and w2.first_ms is not None, "both transfers are in their paced pause")
# The foreground selects A and asks for a reconnect.
sv.call(0, g_fg, select_a_and_reconnect)
ended0 = svc.stats["ended"][zn.ERR_LINK]
# Core 0 applies it; before the ENDs are delivered the worker is replaced.
svc.poll()
r = b.wf.poll()
tl("reconnect applied requests=%d-%d result=%r" % (r[0], r[1], r[2:]))
check(r[2:] == ("joining", 2, ""), "reconnect interrupted both live transfers (%r)" % (r,))
sv.stop(1, g_w2)
w3 = Idle()
g_w3 = sv.launch(1, w3)
pump(3000, lambda: svc.link == zn.LINK_UP and label() == "A")
pump(300)
check(fg.ends == [(zn.ERR_LINK, b.wf.LINK_RECONNECT)],
      "the foreground got exactly one END: link, detail reconnect (%r)" % (fg.ends,))
check(w2.ends == [] and w3.events == [] and g_w3 != g_w2,
      "the stopped worker got nothing and its replacement no network event")
fg_got = [d for d in sv.delivered if d[0] == 0 and d[1] == g_fg and d[2] == zn.EV_END]
check(len(fg_got) == 1, "one END delivered, addressed to the foreground's generation")
check(svc.stats["ended"][zn.ERR_LINK] == ended0 + 2 and svc.stats["double_end"] == 0,
      "two transfers ended with link, none ended twice")
check(svc.active() == 0 and svc.stats["sockets_open"] == 0 and svc.stats["dns_open"] == 0
      and not [s for s in port.raw if s.fileno() >= 0], "every handle, socket and DNS entry was released")
check(svc.link == zn.LINK_UP and label() == "A", "the badge is on network A")
after = Fetcher("after", 200)
sv.stop(1, g_w3)
pump(50)
g_after = sv.launch(1, after)
print("S06 REQUEST %s A ok" % after.rid)
pump(30000, lambda: after.ends)
check(after.ends == [(zn.OK, BODY)] and after.digest() == BODY_SHA256 and port.connects[-1][0] == "A",
      "a new transfer after the reconnect completes on network A")
sv.stop(1, g_after)
sv.stop(0, g_fg)
pump(50)

# ---- 3b. an owner stopped before the reconnect: its transfer ends silently ----
gone = Fetcher("gone", 5000)
g_gone = sv.launch(1, gone)
print("S06 REQUEST %s A cut" % gone.rid)
pump(15000, lambda: gone.first_ms is not None)
stopped0, link0 = svc.stats["ended"][zn.ERR_STOPPED], svc.stats["ended"][zn.ERR_LINK]
sv.stop(1, g_gone)
w4 = Idle()
g_w4 = sv.launch(1, w4)
# No poll between the stop and the reconnect: the service has not seen it.
r = b.wf.reconnect()
check(r == ("joining", 0, ""), "reconnect counts no live transfer for a stopped owner (%r)" % (r,))
pump(3000, lambda: svc.link == zn.LINK_UP)
pump(300)
check(svc.stats["ended"][zn.ERR_STOPPED] == stopped0 + 1 and svc.stats["ended"][zn.ERR_LINK] == link0,
      "the stopped owner's transfer ended as stopped, not link")
check(gone.ends == [] and w4.events == [] and svc.active() == 0,
      "no END to the stopped instance or its replacement, handle released")
sv.stop(1, g_w4)
pump(50)

# ---- 4. unusable settings: reconnect refuses and changes nothing ----
b.zv.release_public()
host_write("wifi.json", b'{"v": 1, "selected": ')
b.zv.retry_public()
keep = Fetcher("keep", 1000)
g_keep = sv.launch(1, keep)
print("S06 REQUEST %s A ok" % keep.rid)
joins1 = svc.stats["joins"]
pump(15000, lambda: keep.first_ms is not None)
sv.call(1, g_keep, ask_reconnect)
pump(30000, lambda: keep.ends)
res = FACADE.result(n[0])
check(res is not None and res[:2] == ("refused", 0) and "malformed" in res[2],
      "reconnect with a malformed file is refused (%r)" % (res,))
check(keep.ends == [(zn.OK, BODY)] and svc.stats["joins"] == joins1 and label() == "A",
      "the running transfer completed and the association stayed on A")
try:
    b.wf.reconnect()
    check(False, "system reconnect() raises WifiError on a malformed file")
except b.wf.WifiError as e:
    check(svc.link == zn.LINK_UP and e.state == "refused",
          "system reconnect() raises WifiError (refused) on a malformed file, link unchanged")
sv.stop(1, g_keep)
pump(50)

# ---- 5. released for disk mode: the guest's save fails, nothing else changes ----
b.zv.release_public()
probe = Idle()
g_probe = sv.launch(1, probe)
err = []
sv.call(1, g_probe, err.append, errno_of(FACADE.save, *NET_A))
check(err == [19] and svc.link == zn.LINK_UP, "released: the guest's save raises ENODEV, the link is unchanged")
sv.stop(1, g_probe)
b.zv.retry_public()
b.wf.save(*NET_A)
pump(50)

# ---- 6. a wrong key fails the join; the right one recovers ----
b.wf.save(NET_B[0], "synthetic-wrong-key-9")
check(b.wf.reconnect() == ("joining", 0, ""), "reconnect to B with a wrong key starts a join")
pump(3000, lambda: svc.link == zn.LINK_FAILED)
check(svc.link == zn.LINK_FAILED and Radio.joins[-1] == ("B", "bad-auth"), "the join fails: bad authentication")
b.wf.save(*NET_B)
b.wf.reconnect()
pump(3000, lambda: svc.link == zn.LINK_UP)
check(svc.link == zn.LINK_UP and label() == "B", "with the right key the badge joins B")
b.wf.select(None)
check(b.wf.reconnect() == ("off", 0, "") and svc.link == zn.LINK_OFF and Radio.associated is None,
      "selecting no network and reconnecting turns the link off")

# ---- 7. results belong to the operation that served the request ----
b.wf.select(NET_A[0])
asker = Idle()
g_ask = sv.launch(1, asker)
sv.call(1, g_ask, ask_reconnect)
first = n[0]
sv.call(1, g_ask, ask_reconnect)
second = n[0]
check(FACADE.result(first) is None and FACADE.result(second) is None, "queued requests report None")
in_flight = []
disconnect = _WLAN.disconnect


def observe_batch():
    later = FACADE.reconnect()
    in_flight.append((FACADE.result(first), FACADE.result(second), later, FACADE.result(later)))


def disconnect_with_guest(wlan):
    sv.call(1, g_ask, observe_batch)
    disconnect(wlan)


_WLAN.disconnect = disconnect_with_guest
try:
    r = b.wf.poll()
finally:
    _WLAN.disconnect = disconnect
check(in_flight == [(None, None, second + 1, None)], "both in-flight requests and the new request report pending")
tl("reconnect applied requests=%d-%d result=%r" % (r[0], r[1], r[2:]))
check(r[:2] == (first, second) and FACADE.result(first) == FACADE.result(second) == ("joining", 0, ""),
      "two requests queued before a poll are served by one operation and share its result")
later = second + 1
check(FACADE.result(later) is None, "publishing one batch leaves a request issued during it pending")
r = b.wf.poll()
check(r[:2] == (later, later) and FACADE.result(later) == ("joining", 0, ""),
      "the next poll publishes the in-flight arrival's own result")
pump(3000, lambda: svc.link == zn.LINK_UP)
b.zv.release_public()
host_write("wifi.json", b'{"v": 1, "selected": ')
b.zv.retry_public()
sv.call(1, g_ask, ask_reconnect)
third = n[0]
pump(200, lambda: FACADE.result(third) is not None)
check(FACADE.result(third)[0] == "refused" and FACADE.result(first) == ("joining", 0, ""),
      "a later refused request does not change an earlier request's success (%r, %r)"
      % (FACADE.result(first), FACADE.result(third)))
b.zv.release_public()
host_write("wifi.json", b'{"v": 1, "selected": null, "networks": []}')
b.zv.retry_public()
b.wf.save(*NET_A)
check(svc.link == zn.LINK_UP and label() == "A", "the refused request left the link on A")
for _ in range(b.wf.HISTORY):
    sv.call(1, g_ask, ask_reconnect)
    pump(3000, lambda: FACADE.result(n[0]) is not None and svc.link == zn.LINK_UP)
check(FACADE.result(first) == ("expired", 0, "") and FACADE.result(third)[0] == "expired"
      and FACADE.result(n[0]) == ("joining", 0, ""),
      "after %d more operations the oldest results report expired, the newest its own" % b.wf.HISTORY)
check(errno_of(FACADE.result, n[0] + 1) == "ValueError" and errno_of(FACADE.result, 0) == "ValueError",
      "result() of a number never handed out raises ValueError")

# ---- 8. the radio raises during a reconnect ----
live = Fetcher("fail-join", 5000)
sv.stop(1, g_ask)
pump(50)
g_live = sv.launch(1, live)
print("S06 REQUEST %s A cut" % live.rid)
pump(15000, lambda: live.first_ms is not None)
Radio.fail_connect = 1
sv.call(1, g_live, ask_reconnect)
failed_req = n[0]
pump(500, lambda: live.ends)
res = FACADE.result(failed_req)
check(res is not None and res[:2] == ("failed", 1) and res[2] == "join raised OSError errno 5",
      "a join that raises gives the requester a terminal failed result, redacted (%r)" % (res,))
check(live.ends == [(zn.ERR_LINK, b.wf.LINK_RECONNECT)], "the interrupted transfer got exactly one END (%r)" % (live.ends,))
check(svc.link == zn.LINK_FAILED and Radio.associated is None, "the link is left failed, the radio left")
pump(300)
check(live.ends == [(zn.ERR_LINK, b.wf.LINK_RECONNECT)] and svc.stats["double_end"] == 0,
      "the core 0 loop kept running and no END was repeated")
# HF11: the reconnect left the radio, so the service does not rejoin by
# itself. Move the failure 6 s into the past instead of waiting out the
# first 5 s retry pause.
joins_failed = svc.stats["joins"]
svc.link_since = time.ticks_add(svc.link_since, -6000)
pump(300)
check(svc.link == zn.LINK_FAILED and Radio.associated is None and svc.stats["joins"] == joins_failed,
      "after a reconnect that raised, no automatic retry joins (%s, joins %d -> %d)"
      % (zn.LINK_NAMES[svc.link], joins_failed, svc.stats["joins"]))
sv.call(1, g_live, ask_reconnect)
pump(3000, lambda: svc.link == zn.LINK_UP)
check(FACADE.result(n[0]) == ("joining", 0, "") and label() == "A", "the next reconnect succeeds")
sv.stop(1, g_live)
pump(50)
Radio.fail_connect = 1
try:
    b.wf.reconnect()
    check(False, "a system reconnect whose join raises raises WifiError")
except b.wf.WifiError as e:
    check(e.state == "failed" and str(e) == "join raised OSError errno 5" and svc.link == zn.LINK_FAILED,
          "a system reconnect whose join raises raises WifiError (failed), redacted")
check(b.wf.reconnect() == ("joining", 0, ""), "and a system retry starts a join")
pump(3000, lambda: svc.link == zn.LINK_UP)
after2 = Fetcher("after-fail", 200)
g_after2 = sv.launch(1, after2)
print("S06 REQUEST %s A ok" % after2.rid)
pump(30000, lambda: after2.ends)
check(after2.ends == [(zn.OK, BODY)] and after2.digest() == BODY_SHA256, "a transfer after the recovered reconnect completes")
sv.stop(1, g_after2)
pump(50)
tl("joins %s" % " ".join("%s:%s" % j for j in Radio.joins))

svc.shutdown()
check(svc.stats["double_end"] == 0 and svc.stats["sockets_open"] == 0, "final: no double end, no socket open")
print("simulated: radio association, DNS and routing; real: sockets, mbedTLS, P06 servers, FAT on fake flash")
finish("wifi_network")

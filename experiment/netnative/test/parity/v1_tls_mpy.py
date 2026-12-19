# SPDX-License-Identifier: Apache-2.0
# V1 TLS fail-closed trace on the V1 netcfg unix port with the real V1
# network service and device port against the P06 fixture servers.
#
#   micropython v1_tls_mpy.py <src> <fakes> <case> <good_port> <wrong_port>
#       <untrusted_port> <ca.der>
import sys
import time

SRC, FAKES, CASE = sys.argv[1], sys.argv[2], sys.argv[3]
P_GOOD, P_WRONG, P_UNTR, CA_PATH = int(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6]), sys.argv[7]
sys.path.insert(0, FAKES)
sys.path.insert(0, SRC)


class _WLAN:
    PM_NONE = 0
    PM_POWERSAVE = 1

    def __init__(self, interface):
        pass

    def active(self, *a):
        return True

    def config(self, **kw):
        pass

    def connect(self, ssid, key):
        pass

    def disconnect(self):
        pass

    def ipconfig(self, **kw):
        pass

    def status(self, what=None):
        return -55 if what == "rssi" else 3


class _Mod:
    pass


network = _Mod()
network.STA_IF = 0
network.WLAN = _WLAN
sys.modules["network"] = network
znet = _Mod()
znet.init = lambda: None
znet.dns_start = lambda host: 1
znet.dns_poll = lambda token: "127.0.0.1"
znet.dns_cancel = lambda token: None
sys.modules["_zeniba_net"] = znet

import zeniba_net as zn  # noqa: E402
import zeniba_net_device as dev  # noqa: E402


class Port(dev.Port):
    def __init__(self):
        super().__init__()
        self.year = None
        self.dns_open = {}
        self.next_dns = 1
        self.connects = 0
        self.dns_starts = 0

    def utc_year(self):
        return self.year if self.year is not None else time.gmtime()[0]

    def connect(self, addr, port):
        self.connects += 1
        return super().connect(addr, port)

    def dns_start(self, host):
        self.dns_starts += 1
        token = self.next_dns
        self.next_dns += 1
        self.dns_open[token] = host
        return token

    def dns_poll(self, token):
        self.dns_open.pop(token, None)
        return (1, "127.0.0.1")

    def dns_cancel(self, token):
        self.dns_open.pop(token, None)


class Sup:
    DEPTH = 8

    def __init__(self):
        self.generation = [0, 0]
        self.next_gen = [1, 1]
        self.instances = [None, None]
        self.queues = [[], []]
        self.ctx = None

    def register(self, ref, factory):
        self.apps[ref] = factory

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

    def spawn_worker(self, app):
        g = self.next_gen[1]
        self.next_gen[1] += 1
        self.generation[1] = g
        self.instances[1] = app
        self.queues[1] = []
        self.ctx = (1, g)
        try:
            app.start((1, g))
        finally:
            self.ctx = None
        return g

    def run(self):
        while self.queues[1]:
            g, kind, arg = self.queues[1].pop(0)
            app = self.instances[1]
            if app is None or g != self.generation[1]:
                continue
            self.ctx = (1, g)
            try:
                app.on_event((1, g), kind, arg)
            finally:
                self.ctx = None


EV_NET = 0x4E10
EVENTS = []
AFTER_CLOSE = []
STATE = {"t": None, "digest": 0, "size": 0, "status": None, "closed": False, "read": False,
         "seq": 0}


class Worker:
    def __init__(self, url):
        self.url = url

    def start(self, ctx):
        EVENTS.append({"kind": "start"})

    def on_event(self, ctx, kind, arg):
        if STATE["closed"]:
            AFTER_CLOSE.append({"kind": "after_close", "event_kind": kind})
        if kind == EV_NET:
            EVENTS.append({"kind": "ev_net"})
            t = SVC[0].open(self.url, buffer=1024, deadline_ms=60000, idle_ms=15000)
            STATE["t"] = t
            EVENTS.append({"kind": "open", "tid": t.id, "deadline_ms": t.deadline_ms,
                           "idle_ms": t.idle_ms})
        elif kind == zn.EV_READABLE:
            self._read()
        elif kind == zn.EV_END:
            code = zn.end_code(arg)
            tid = zn.end_id(arg)
            EVENTS.append({"kind": "end", "code": zn.NAMES[code], "tid": tid})
            self._read()
            STATE["status"] = code
            STATE["seq"] += 1
            EVENTS.append({"kind": "body", "bytes": STATE["size"],
                           "digest": "%08x" % STATE["digest"]})
            EVENTS.append({"kind": "result", "latest_seq": STATE["seq"], "status": code})
            t = STATE["t"]
            if t is not None and not STATE["closed"]:
                t.close()
                STATE["closed"] = True

    def _read(self):
        t = STATE["t"]
        if t is None:
            return
        buf = bytearray(256)
        while True:
            n = t.readinto(buf)
            if not n:
                return
            d = STATE["digest"]
            for i in range(n):
                d = (d * 31 + buf[i]) & 0xFFFFFFFF
            STATE["digest"] = d
            STATE["size"] += n
            STATE["read"] = True


SVC = [None]
sv = Sup()
port = Port()
svc = zn.Service(port, sv)
with open(CA_PATH, "rb") as f:
    ca = f.read()
svc.configure({"ssid": "unix"}, ca)
if CASE == "tls_unset_clock":
    port.year = 2021
    url = "https://zeniba-fixture.test:%d/paced/parity-001" % P_GOOD
elif CASE == "tls_wrong_name":
    url = "https://zeniba-fixture.test:%d/paced/parity-001" % P_WRONG
else:
    url = "https://zeniba-fixture.test:%d/paced/parity-001" % P_UNTR
SVC[0] = svc
svc.join()
for _ in range(20):
    svc.poll()
    if svc.link == zn.LINK_UP:
        break
worker = Worker(url)
sv.spawn_worker(worker)
sv.post(1, sv.generation[1], 0x4E10, 0)
end = time.ticks_add(time.ticks_ms(), 10000)
while STATE["status"] is None and time.ticks_diff(end, time.ticks_ms()) > 0:
    svc.poll()
    sv.run()
    time.sleep_ms(1)
for _ in range(20):
    svc.poll()
    sv.run()
assert STATE["status"] is not None, "V1 transfer did not end"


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


cleanup = {
    "open_handles": svc.active(),
    "open_sockets": svc.stats["sockets_open"],
    "active_transfers": svc.active(),
    "dns_pending": svc.stats["dns_open"],
}
tr = {
    "case": CASE,
    "events": EVENTS,
    "result": {
        "status": STATE["status"],
        "code": zn.NAMES[STATE["status"]],
        "latest_seq": STATE["seq"],
        "body_bytes": STATE["size"],
    },
    "errors": [zn.NAMES[STATE["status"]]],
    "after_close": AFTER_CLOSE,
    "cleanup": cleanup,
    "counters": {
        "peer_accepted": port.connects,
        "dns_queries": port.dns_starts,
    },
}
print("TRACE " + dump(tr))

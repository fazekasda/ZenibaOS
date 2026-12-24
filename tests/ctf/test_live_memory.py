# SPDX-License-Identifier: Apache-2.0
"""The live rounds of the CTF's worker (apps/ctf/live.py and web.py) when
memory runs out. As test_worker_memory.py, whose stand-ins and shortage it has
in small, but in a process of its own: the sweeps there need a heap that is
not fragmented by these, and these one that is larger.

  micropython -X heapsize=4M tests/ctf/test_live_memory.py APP STORE

The radio and the server are fake_znet.py. Every callback of the worker finds
the heap filled up to a few free bytes while datagrams of all three ports, the
two HTTP routes and the relay's stream are under way. Nothing may raise, and
with memory again everything has to work: the session, the ports, the routes
and the answer. What was lost for lack of memory is sent again, as a player
does."""
import gc
import sys

APP, STORE = sys.argv[1:3]
sys.path.insert(0, STORE)
sys.path.insert(0, APP)
sys.path.insert(0, __file__.rsplit("/", 1)[0] if "/" in __file__ else ".")

NOW = [0]
REPLIES = [None] * 8
TIMERS, SIGNALS = [], []


class Zeniba:
    EXIT = object()

    @staticmethod
    def after(ms, callback, period=None):
        if period is None:
            TIMERS.append((NOW[0] + ms, callback))
        return 1


class Ipc:
    OK = 0

    @staticmethod
    def register(name, handler):
        return 0

    @staticmethod
    def reply(rid, value):
        REPLIES[rid] = value
        return True


class Volumes:
    APPS_DIR = "/system/apps"


class Shell:
    """Core 0."""

    def __init__(self):
        self.z = self
        self.events = []

    def post(self, slot, gen, kind, arg):
        self.events.append(arg)
        return 0

    def log(self, s):
        pass


sys.modules["_zeniba"] = Zeniba
sys.modules["zeniba_ipc"] = Ipc
sys.modules["zeniba_volumes"] = Volumes

import fake_znet  # noqa: E402
import zeniba_ctfstore as cs  # noqa: E402

net = fake_znet.Net(lambda callback: (7, lambda: SIGNALS.append(callback)))
sys.modules["znet"] = net

import settings as schema  # noqa: E402

DOCUMENT = schema.dump(schema.Settings({
    "version": 1, "season": "hamburg-1", "mode": "hotspot", "site": "https://ctf.example.org/", "ssid": "ParcelDesk-7",
    "channel": 1, "maxPlayers": 2, "inbox": {"acceptMessages": True, "capacity": 50},
    "challenges": [{"id": id, "points": 10} for id in schema.CHALLENGES]}))
del sys.modules["settings"]

import rounds  # noqa: E402
import worker  # noqa: E402

worker._ticks = worker.web._ticks = worker.live._ticks = lambda: NOW[0]
worker.rand = lambda: rounds.mix(5)
cs.settings = lambda: (DOCUMENT, "token")
cs.season = lambda name: {"rules": None, "players": []}
cs.page = lambda name: b"a page"
cs.award = lambda name, rules, nick, i: True
cs.Store.mail_limit = lambda self, *args: self._request(lambda *a: None, *args)
cs._ticket[0] = "12345678"

# ---- the shortage ----

HOG = [None] * 6000


def fill(free):
    hole = bytearray(free) if free else None
    gc.disable()
    n = 0
    for size in (1 << 16, 1 << 13, 1 << 10, 256, 64, 0):
        gc.collect()
        try:
            while True:
                HOG[n] = bytearray(size) if size else (n,)
                n += 1
        except MemoryError:
            pass
    del hole
    gc.enable()


def empty():
    i = 0
    while i < 6000:  # range() would need memory
        HOG[i] = None
        i += 1


short = [None]


def call(fn, *args):
    if short[0] is None:
        return fn(*args)
    gc.collect()
    fill(short[0])
    try:
        return fn(*args)
    finally:
        empty()


# ---- the game ----

shell, store = Shell(), cs.Store()
sys.modules["zeniba_ctfstore"] = store
worker.start((1, 1))
worker.on_event((1, 1), cs.EV_STORE, 0)


def drive(steps):
    for _ in range(steps):
        net.step()
        NOW[0] += 10
        cs.serve(shell, 1, store)
        events, shell.events = shell.events, []
        for n in events:
            call(worker.on_event, (1, 1), cs.EV_STORE, n)
        while SIGNALS:
            call(SIGNALS.pop(0), (1, 1), 7)
        due = [t for t in TIMERS if t[0] <= NOW[0]]
        for t in due:
            TIMERS.remove(t)
            call(t[1], (1, 1), 1)
        if not NOW[0] % 1000:
            call(worker.tick, (1, 1), 1)


def ask(*value):
    REPLIES[1] = None
    worker.on_request((1, 1), 1, list(value))
    for _ in range(3000):
        if REPLIES[1] is not None:
            return REPLIES[1]
        drive(1)
    raise AssertionError("no reply to %r" % (value,))


drive(200)
assert ask("admin", "12345678", "start") == {"state": "on"}
assert ask("join", "Ada")["sid"] == 1
seeds = dict([(id, ask("round", 1, id)["seed"]) for id in ("ranges", "relay", "zones")])
name = "_parcel._tcp.%s.example" % seeds["zones"]
query = b"\x12\x34\0\0\0\1\0\0\0\0\0\0" + b"".join(
    [bytes((len(x),)) + x.encode() for x in name.split(".")]) + b"\0\0\x21\0\1"


def http(path, method="GET", body=None, **headers):
    fields = {"Host": "192.168.4.1"}
    fields.update(headers)
    c = fake_znet.Client(method, path, fields, body or b"")
    assert net.connect(c)
    return c


def play_once():
    """What a player does in one go. Returns the HTTP clients."""
    net.sent = []
    net.datagram(4210, b"HELLO " + seeds["relay"].encode(), source_port=5001)
    net.datagram(4210, b"AGAIN " + seeds["relay"].encode() + b" 1", source_port=5002)
    net.datagram(5300, query, source_port=5003)
    net.datagram(5301, query, source_port=5004)
    token = "1" * 32
    clients = [http("/ranges/" + seeds["ranges"], Range="bytes=0-511"), http("/ranges/" + seeds["ranges"], "HEAD"),
               http("/zones/aaaaaaaa"),
               http("/api/answer", "POST", b'{"id": "relay", "seed": "%s", "answer": "x"}' % seeds["relay"].encode(),
                    Origin="http://192.168.4.1", Cookie="ctf=" + token),
               http("/api/me", Cookie="ctf=" + token)]
    drive(120)
    return clients


def works():
    NOW[0] += 2000  # past the quiet after a stream
    clients = play_once()
    for c in clients:
        assert c.whole, "no reply with memory: %r %r" % (c.path, c.status)
    assert [c.status for c in clients] == [206, 200, 404, 200, 200], [c.status for c in clients]
    ports = [to[1] for port, data, to in net.sent]
    counts = [ports.count(n) for n in (5001, 5002, 5003, 5004)]
    assert counts == [14, 1, 1, 1], counts
    w = worker.W
    assert w.state == "on" and w.sids == [1, 0] and len(net.endpoints) == 3, (w.state, w.sids)


def settle(clients):
    """What was left undone is let go, and the queues run dry."""
    for c in clients:
        c.leave()
    NOW[0] += 40000
    net.signal()  # one that was lost for lack of memory
    drive(200)


works()
lost = 0
# From nothing free to more than a round and its HEAD need at once.
free = 0
while free <= 40 * 1024:
    NOW[0] += 2000
    worker.W.web.live.made.clear()  # the rounds are made while memory is short
    short[0] = free
    try:
        clients = play_once()
    except Exception:
        short[0] = None
        empty()
        print("FAIL in a live round with %d bytes free" % free)
        raise
    short[0] = None
    if len(net.sent) != 17 or [c for c in clients if not c.whole]:
        lost += 1
    settle(clients)
    works()
    settle([])
    free += 64 if free < 2048 else 512 if free < 8192 else 4096
assert lost > 10, "the shortage was not felt"
print("figure: live rounds with 0 to 40 KiB free: %d times something was lost, all worked again" % lost)
gc.collect()
before = gc.mem_alloc()
worker.W.web.live.made.clear()
worker.W.web.live.streams.clear()
gc.collect()
print("figure: heap: %d bytes for the rounds and the stream of one session" % (before - gc.mem_alloc()))
print("test_live_memory: ok")

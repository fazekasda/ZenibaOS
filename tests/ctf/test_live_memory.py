# SPDX-License-Identifier: Apache-2.0
"""The live rounds of the CTF's worker (apps/ctf/live.py and web.py) when
memory runs out. As test_worker_memory.py, whose stand-ins and shortage it has
in small, but in a process of its own: the sweeps there need a heap that is
not fragmented by these, and these one that is larger.

  micropython -X heapsize=4M tests/ctf/test_live_memory.py APP STORE

MICROPYTHON has to be the unix port without the static buffer for exceptions.

First, what has to hold after a failure at each place that can have one, with
stand-ins that fail on demand:

- a datagram that runs out of memory costs only itself: the other ports are
  read and the streams go on;
- a reply that sendto() had no memory for waits and is sent again, and a
  datagram of a stream is not skipped;
- a timer is thought armed only if z.after() has armed it;
- a request that runs out of memory is kept and worked on again, and one that
  cannot be taken in is closed;
- a start of the ports that fails part way is finished by the next one, and
  close() leaves none open;
- what take() and send() make is whole or not there when it cannot be made;
- all replies that wait are sent, in their order;
- close() shuts the ports before it could run out of memory, and so does the
  close of a request that has none;
- these need no memory at all: a look at idle ports and streams, the replies
  that wait, a round that is made and drop().

Then the whole worker. The radio and the server are fake_znet.py. Every callback of the worker finds
the heap filled up to a few free bytes while datagrams of all three ports, the
two HTTP routes and the relay's stream are under way. Nothing may raise, and
with memory again everything has to work: the session, the ports, the routes
and the answer. What was lost for lack of memory is sent again, as a player
does."""
import gc
import micropython
import sys

APP, STORE = sys.argv[1:3]
sys.path.insert(0, STORE)
sys.path.insert(0, APP)
sys.path.insert(0, __file__.rsplit("/", 1)[0] if "/" in __file__ else ".")

NOW = [0]
REPLIES = [None] * 8
TIMERS, SIGNALS = [], []
REFUSE_TIMER = [False]  # the next z.after() has no memory


class Zeniba:
    EXIT = object()

    @staticmethod
    def after(ms, callback, period=None):
        if REFUSE_TIMER[0]:
            REFUSE_TIMER[0] = False
            raise MemoryError()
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

# ---- each place that can fail ----

TO = ("192.168.4.16", 5000)


class Port:
    """An endpoint. It needs no memory."""

    def __init__(self):
        self.come = []
        self.sent = []
        self.takes = True  # what sendto() answers
        self.short = 0  # calls that have no memory
        self.deaf = False  # recvfrom() has none
        self.shut = False

    def recvfrom(self):
        if self.deaf:
            self.deaf = False
            raise MemoryError()
        return self.come.pop(0) if self.come else None

    def sendto(self, data, to):
        if self.short:
            self.short -= 1
            raise MemoryError()
        if self.takes:
            self.sent.append(data)
        return self.takes

    def close(self):
        self.shut = True


class Game:
    def find(self, id, seed):
        return None


class Owner:
    """As much of the worker as live.py and web.py ask for."""

    game = Game()
    state = "on"


def fresh():
    part = worker.live.Live(Owner())
    part.ends = [Port(), Port(), Port()]
    part.budget = 4
    del TIMERS[:]
    return part


def locked(fn):
    """(whether fn() came through without any memory, what it returned). Only
    local names here: a new global one needs memory."""
    value = None
    micropython.heap_lock()
    try:
        value = fn()
        ok = True
    except MemoryError:
        ok = False
    micropython.heap_unlock()
    return ok, value


def no_memory_needed(what, fn):
    assert locked(fn)[0], what + " needs memory"


def survives(what, fn):
    try:
        return fn()
    except MemoryError:
        raise AssertionError(what + " has let a lack of memory out")


def streaming(part, datagrams, due):
    s = part.streams[1] = worker.live.Stream(TO, datagrams, due)
    return s


# A datagram that costs memory: the other ports and the stream go on.
part = fresh()
part.ends[0].deaf = True
part.ends[1].come.append((b"\x12\x34\0\0\0\1\0\0\0\0\0\0\x01x\0\0\x01\0\1", TO))
streaming(part, [b"one", b"two"], NOW[0])
survives("a datagram", part.turn)
assert part.ends[1].sent and part.ends[0].sent == [b"one"], "the others go on after a datagram without memory"

# sendto() without memory: the reply waits, the stream repeats its datagram.
part = fresh()
part.ends[1].short = 1
survives("a reply", lambda: part.send(1, b"reply", TO, NOW[0]))
assert len(part.waiting) == 1, "the reply waits"
part.flush(NOW[0])
assert part.ends[1].sent == [b"reply"] and not part.waiting, "and is sent"
part.ends[0].short = 1
s = streaming(part, [b"one", b"two"], NOW[0])
survives("a stream", lambda: part.pump(NOW[0]))
assert s.at == 0 and s.datagrams, "the datagram is still to be sent"
part.pump(s.due)
assert part.ends[0].sent == [b"one"], "and is sent next"

# A timer that could not be set is not thought to be.
part = fresh()
streaming(part, [b"one", b"two"], NOW[0] + 40)
REFUSE_TIMER[0] = True
try:
    part.pump(NOW[0])
except MemoryError:
    pass
assert not part.timer and not TIMERS, "no timer of the stream is thought armed"
part.pump(NOW[0])
assert part.timer and len(TIMERS) == 1, "the next look arms it"

web = worker.web.Web(Owner(), {}, None)
del TIMERS[:]
REFUSE_TIMER[0] = True
try:
    web.later()
except MemoryError:
    pass
assert not web.timer and not TIMERS, "no timer of the requests is thought armed"
web.later()
assert web.timer and len(TIMERS) == 1, "the next one arms it"
del TIMERS[:]


# A request without memory is kept, and one that gets no Item is closed.
def starved(item):
    raise MemoryError()


class Req:
    def __init__(self):
        self.closed = False  # a new name would need memory in close()

    def close(self):
        self.closed = True


web.step = starved
assert survives("a step of a request", lambda: web.advance(None)) is None, "the request is kept"
req = Req()
admit, close = web.admit, web.close


def take():
    taken = admit(req)
    close(req)
    return taken


ok, taken = locked(take)
assert ok and taken is False and req.closed and not web.items, "a request without memory is closed (%r)" % (taken,)


# A start of the ports that fails part way, and their end.
class Radio:
    short = True

    def __init__(self):
        self.opened = []

    def udp_listen(self, number):
        if number == 5301 and self.short:
            self.short = False
            raise MemoryError()
        self.opened.append((number, Port()))
        return self.opened[-1][1]


part, radio = worker.live.Live(Owner()), Radio()
try:
    part.listen(radio)
except MemoryError:
    pass
part.listen(radio)
assert [n for n, e in radio.opened] == [4210, 5300, 5301], "each port is opened once"
part.close()
assert all(e.shut for n, e in radio.opened) and part.ends == [None] * 3, "no port is left open"

# What needs no memory.
part = fresh()
s = streaming(part, [b"one"], NOW[0] + 40)
part.timer = True
part.made[1] = (b"s" * 16, {"relay": "a round"})
no_memory_needed("a look at idle ports and a stream", part.turn)
get = part.round
ok, found = locked(lambda: get(1, "relay", 0))
assert ok and found == "a round", "a round that is made needs memory"
part.waiting.append((1, b"held", TO, NOW[0]))
part.ends[1].takes = False
now = NOW[0]
no_memory_needed("a look at the replies that wait", lambda: part.flush(now))
assert part.waiting, "the reply still waits"
drop = part.drop
no_memory_needed("drop()", lambda: drop(1))
# close() only makes things smaller, which cannot fail. A locked heap refuses
# that too, in the last lines of close(). So close() may raise here, but only
# once the ports are shut.
part = fresh()
ports = part.ends[:]
locked(part.close)
assert [p.shut for p in ports] == [True] * 3, "close() shuts the ports without memory (%r)" % [p.shut for p in ports]


# Each thing that take() and send() make. Whatever fails, nothing is left half
# made: a stream is whole or not there, and the next datagram works.
class Finds(Owner):
    class game:
        @staticmethod
        def find(id, seed):
            return 1


class Once:
    """Calls `made`, but not the first time: there is no memory then."""

    def __init__(self, made):
        self.made, self.short = made, True

    def __call__(self, *args):
        if self.short:
            self.short = False
            raise MemoryError()
        return self.made(*args)


class Full:
    """A list or dict that is empty and can take nothing."""

    def __len__(self):
        return 0

    def __iter__(self):
        return iter(())

    def get(self, key):
        return None

    def append(self, item):
        raise MemoryError()

    def __setitem__(self, key, value):
        raise MemoryError()


class Round:
    failing = None  # the call that has no memory, once

    def __init__(self, seed, secret):
        Round.fail("round")
        self.secret = secret

    @staticmethod
    def fail(what):
        if Round.failing == what:
            Round.failing = None
            raise MemoryError()

    def stream(self):
        Round.fail("stream")
        return [b"one", b"two"]

    def part(self, n):
        return b"part"


def take(part, data):
    try:
        part.take(0, data, TO, NOW[0])
        return False
    except MemoryError:
        return True


class Rules:
    pass


Rules.Round = Round
HELLO, AGAIN = b"HELLO 00000001", b"AGAIN 00000001 1"
relay_rules, stream_class = worker.live.RULES["relay"], worker.live.Stream
worker.live.RULES["relay"] = Rules
for what in ("round", "stream", "Stream()"):
    part = fresh()
    part.w = Finds()
    part.made[1] = (b"k" * 16, {})
    if what == "Stream()":
        worker.live.Stream = Once(stream_class)
    else:
        Round.failing = what
    assert take(part, HELLO), what + " was not made to fail"
    worker.live.Stream = stream_class
    assert not part.streams and part.made[1][0] == b"k" * 16, what + " has left something half made"
    survives("the stream after " + what, lambda: part.pump(NOW[0]))
    assert not take(part, HELLO), what
    part.pump(NOW[0])
    assert part.ends[0].sent == [b"one"], what + ": the next HELLO starts the stream"
for what in ("the dict of the AGAIN times", "the list of the AGAIN times"):
    part = fresh()
    part.w = Finds()
    if what.startswith("the dict"):
        part.asked = Full()
    else:
        part.asked[1] = Full()
    assert take(part, AGAIN), what + " was not made to fail"
    part.asked = {}
    assert not take(part, AGAIN) and part.ends[0].sent == [b"part"], what + ": the next AGAIN is answered"
worker.live.RULES["relay"] = relay_rules

part = fresh()
part.ends[1].takes = False
full = part.waiting = Full()
try:
    part.send(1, b"reply", TO, NOW[0])
except MemoryError:
    pass
part.waiting = []
part.pump(NOW[0])
part.send(1, b"next", TO, NOW[0])
assert len(part.waiting) == 1, "a reply waits after one that could not"

# All replies that wait are sent, in their order.
part = fresh()
part.ends[1].takes = False
part.send(1, b"one", TO, NOW[0])
part.send(1, b"two", TO, NOW[0])
part.flush(NOW[0])
assert len(part.waiting) == 2, "a flush that sends nothing keeps both replies"
part.ends[1].takes = True
part.flush(NOW[0])
assert part.ends[1].sent == [b"one", b"two"] and not part.waiting, "both replies are sent, in order"


# A request whose close() has no memory: it is gone.
class Deaf:
    def close(self):
        raise MemoryError()


survives("the close of a request", lambda: web.close(Deaf()))
print("ok   each place that can fail")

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


# A request that the app lets go of unfinished is aborted, as in the firmware,
# and noted in net.dropped. There must be none.
net.held = lambda: [item.req for item in worker.W.web.items]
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


def none_forgotten():
    assert not net.dropped, "a request was forgotten: %r" % ([c.path for c in net.dropped],)


def works():
    NOW[0] += 2000  # past the quiet after a stream
    clients = play_once()
    for c in clients:
        assert c.whole, "no reply with memory: %r %r" % (c.path, c.status)
    assert [c.status for c in clients] == [206, 200, 404, 200, 200], [c.status for c in clients]
    ports = [to[1] for port, data, to in net.sent]
    counts = [ports.count(n) for n in (5001, 5002, 5003, 5004)]
    assert counts == [14, 1, 1, 1], counts
    none_forgotten()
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
    none_forgotten()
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

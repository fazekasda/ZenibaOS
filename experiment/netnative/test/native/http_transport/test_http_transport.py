# SPDX-License-Identifier: Apache-2.0
"""CTF11 HTTP transport test on the host.

  micropython test_http_transport.py

Runs on the zeniba-nethttplwip unix port: the network service of the CTF
image with znet.http_listen(), the Rust session rules, the transport
znet_http_lwip.c, the TCP leaves and the pinned lwIP core. `_nsvctest` plays
the radio, DHCP and the clock. `_nhttest` holds TCP clients on the same stack
and the two seams with which the test plays core 1.
"""
import gc
import sys
import vfs

import _nhttest as c
import _nsvctest as n
import _zpvtest as zp

import znet
import zeniba_netsvc as zn
import zeniba_wifi as w

WIFI_JSON = b'{"v":1,"selected":"lab-net","networks":[{"ssid":"lab-net","key":"synthetic-key-1"}]}'
EIO, EBADF, ENOMEM, ENODEV, EADDRINUSE = 5, 9, 12, 19, 98
UP = 2
PORT = 8080
# _nhttest.transport() indices.
OPENED, REFUSED, REMOTE, WITHDRAWN, EXPIRED, ENDED, ACCEPTED, FULL = range(8)

failed = []
count = 0


def check(cond, name):
    global count
    count += 1
    if not cond:
        failed.append(name)
        print("FAIL " + name)
        raise SystemExit(1)


def errno(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except OSError as e:
        return e.args[0]
    return 0


def scrub(depth=40):
    pad = [0] * 8
    return scrub(depth - 1) + len(pad) if depth else 0


check(sys.implementation._build == "zeniba-nethttplwip", "runs on the zeniba-nethttplwip port")


class Owner:
    """One instance: its watch and what its handler does with a request."""

    def __init__(self, slot, gen):
        self.slot, self.gen = slot, gen
        self.requests = []
        self.closed = 0
        self.links = 0
        self.handler = None
        self.enter()
        self.handle = znet.watch(lambda ctx, h: None)

    def enter(self):
        n.bind(self.slot, self.gen)

    def events(self):
        self.enter()
        for e in znet.events(self.handle):
            if e.kind == znet.REQUEST:
                self.requests.append(e.value)
                if self.handler:
                    self.handler(e.value)
            elif e.kind == znet.CLOSED:
                self.closed += 1
            else:
                self.links += 1


svc = None
owners = []


def pump(turns=1, ms=5):
    for _ in range(turns):
        n.advance(ms)
        if svc is not None:
            svc.poll()
        for o in owners:
            o.events()
    if owners:
        owners[0].enter()


def until(cond, name, turns=400):
    for _ in range(turns):
        if cond():
            break
        pump()
    check(cond(), name)


def idle():
    """Lets lwIP's timers end every connection that both sides closed."""
    for _ in range(10):
        if c.pcbs()[1:] == (0, 0):
            return
        n.advance(60000)
    check(False, "closed connections end")


def published_up():
    snap = n.published()
    return svc.link == UP and snap is not None and snap[2] & 32 != 0


def get(path, extra=""):
    return ("GET %s HTTP/1.1\r\nHost: t\r\n%s\r\n" % (path, extra)).encode()


def body(i):
    raw = c.received(i)
    k = raw.find(b"\r\n\r\n")
    return raw[k + 4:] if k >= 0 else None


def hello(req):
    if req.path == "/":
        req.reply(200, b"Hello from Tufty", content_type="text/plain")
    else:
        req.reply(404, b"Missing")


# ---- without the service and without a link ---------------------------------

n.init()
n.runtime_init()
zp.erase()
vfs.VfsFat.mkfs(zp.dev())
fs = vfs.VfsFat(zp.dev())
vfs.mount(fs, "/system")
with open("/system/wifi.json", "wb") as f:
    f.write(WIFI_JSON)
n.vm_start()
zn.attach_volume(fs)
check(w.boot_read()["state"] == "ok", "the saved network is loaded")

a = Owner(1, 7)
owners.append(a)
check(errno(znet.http_listen, PORT) == ENODEV, "no service: http_listen raises ENODEV")

svc = zn.start(object())
check(errno(znet.http_listen, PORT) == EIO, "no address yet: http_listen raises EIO")
check(w.start() is True, "the station joins")
until(published_up, "the link comes up")

# ---- one request ------------------------------------------------------------

a.handler = hello
srv = znet.http_listen(PORT)
check(srv.port == PORT and not srv.closed, "http_listen returns an open server")
check(c.pcbs()[0] == 1, "one listening socket")
check(errno(znet.http_listen, PORT) == EADDRINUSE, "a port in use raises EADDRINUSE")
check(c.pcbs()[0] == 1, "the refused listen leaves no socket")

c.connect(0, PORT, False)
until(lambda: c.state(0)[0], "a client connects")
c.send(0, get("/"))
until(lambda: c.state(0)[1], "the server closes after its reply")
raw = c.received(0)
check(raw.startswith(b"HTTP/1.1 200 ") and body(0) == b"Hello from Tufty", "the client gets the reply")
check(c.state(0)[2] == 0, "the connection ended with a FIN, not a reset")
c.end(0, 0)

c.connect(0, PORT, False)
c.send(0, b"GET /x HT")
pump(5)
c.send(0, b"TP/1.1\r\nHost: t\r\n\r\n")
until(lambda: c.state(0)[1], "a request in two parts is answered")
check(c.received(0).startswith(b"HTTP/1.1 404 ") and body(0) == b"Missing", "the second path gets its 404")
c.end(0, 0)

# A client that shuts its sending side right after the request still gets
# the reply.
c.connect(0, PORT, False)
until(lambda: c.state(0)[0], "a third client connects")
c.send(0, get("/"))
c.end(0, 2)
until(lambda: c.state(0)[1], "a half-closed client is answered")
check(body(0) == b"Hello from Tufty", "the half-closed client gets the reply")
c.end(0, 0)

# ---- a request body and a kept connection -----------------------------------

bodies = []


def post(req):
    got = bytearray()
    buf = bytearray(300)
    bodies.append((req, got, buf))


def feed():
    for item in list(bodies):
        req, got, buf = item
        while True:
            k = req.readinto(buf)
            if k is None:
                break
            if k == 0:
                req.reply(200, b"%d" % len(got), keep_alive=True)
                bodies.remove(item)
                break
            got.extend(buf[:k])
            sent_back.append(bytes(buf[:k]))


a.handler = post
data = bytes((i * 7 + 3) & 255 for i in range(5000))
for turn in range(2):
    sent_back = []
    if turn == 0:
        c.connect(0, PORT, False)
        until(lambda: c.state(0)[0], "the posting client connects")
    before = len(c.received(0))
    c.send(0, b"POST /note HTTP/1.1\r\nHost: t\r\nContent-Length: 5000\r\n\r\n")
    for off in range(0, 5000, 1000):
        c.send(0, data[off:off + 1000])
    for _ in range(200):
        pump()
        a.enter()
        feed()
        if c.received(0)[before:].endswith(b"\r\n\r\n5000"):
            break
    check(c.received(0)[before:].endswith(b"\r\n\r\n5000"), "request %d on one connection is answered" % (turn + 1))
    check(b"".join(sent_back) == data, "body %d arrives complete and in order" % (turn + 1))
check(not c.state(0)[1], "the kept connection stays open")
c.end(0, 0)
pump(5)

# ---- a long reply to a client that stops reading ----------------------------

LONG = bytes((i * 31 + (i >> 8)) & 255 for i in range(30000))
streams = []


def stream(req):
    if req.path == "/long":
        req.reply(200, length=len(LONG))
        streams.append([req, 0])
    else:
        hello(req)


def flow():
    a.enter()
    for item in list(streams):
        try:
            item[1] += item[0].write(LONG[item[1]:item[1] + 512])
        except OSError:
            streams.remove(item)
            continue
        if item[1] == len(LONG):
            streams.remove(item)


a.handler = stream
c.connect(0, PORT, True)
until(lambda: c.state(0)[0], "the slow client connects")
c.send(0, get("/long"))
for _ in range(120):
    pump()
    flow()
stalled = len(c.received(0))
check(0 < stalled < 8000, "a client that does not read stops the reply at its window")
c.connect(1, PORT, False)
c.send(1, get("/"))
until(lambda: c.state(1)[1], "another client is answered meanwhile")
check(body(1) == b"Hello from Tufty", "the other client gets its reply")
c.end(1, 0)
check(len(c.received(0)) == stalled, "the slow client got nothing more")
c.release(0)
for _ in range(600):
    pump()
    flow()
    if c.state(0)[1]:
        break
check(c.state(0)[1] and body(0) == LONG, "all 30,000 bytes arrive once the client reads")
c.end(0, 0)

# ---- more clients than the server takes -------------------------------------

a.handler = None
a.requests.clear()
for i in range(8):
    c.connect(i, PORT, False)
    c.send(i, get("/"))
    if i % 4 == 3:
        pump(20)  # the backlog holds four
check(len(a.requests) == 5, "four durable clients and one more are served")
over = [i for i in range(8) if c.state(i)[1] or c.state(i)[2]]
check(len(over) == 3 and not c.received(over[0]), "the others are turned away")
for req in a.requests:
    hello(req)
until(lambda: sum(1 for i in range(8) if body(i) == b"Hello from Tufty") == 5, "every accepted client is answered")
for i in range(8):
    c.end(i, 0)
a.requests.clear()
pump(10)
check(c.binding()[1] == c.binding()[2], "every connection of the binding ended")

# ---- a client that resets ---------------------------------------------------

c.connect(0, PORT, False)
until(lambda: c.state(0)[0], "a client connects before it resets")
c.send(0, get("/"))
until(lambda: a.requests, "its request arrives")
c.end(0, 1)
pump(5)
check(errno(a.requests[0].reply, 200, b"late") in (0, EBADF), "a reply to a reset client does no harm")
pump(5)
check(errno(a.requests[0].reply, 200, b"later") == EBADF, "the request is stale after the reset")
check(c.binding()[1] == c.binding()[2], "the reset connection is freed")
a.requests.clear()
a.handler = hello

# ---- no TCP PCB left --------------------------------------------------------

idle()
c.spare_pcbs(1)
c.connect(0, PORT, False)
c.send(0, get("/"))
pump(40)
check(not c.received(0), "without a free PCB a client gets no connection")
second = errno(znet.http_listen, PORT + 1)
check(second == ENOMEM, "without a free PCB http_listen raises ENOMEM")
c.spare_pcbs(-1)
until(lambda: c.state(0)[1], "the client's retry succeeds once a PCB is free", 2000)
check(body(0) == b"Hello from Tufty", "the retried client gets the reply")
c.end(0, 0)

# ---- close and listen again -------------------------------------------------

c.connect(0, PORT, False)
until(lambda: c.state(0)[0], "a client is connected at the close")
srv.close()
check(errno(znet.http_listen, PORT) == EADDRINUSE, "the port is taken until the next step")
pump()
check(c.pcbs()[0] == 0, "the closed server has no listening socket")
srv = znet.http_listen(PORT)
check(not srv.closed, "the port is free after one step")
until(lambda: c.state(0)[1] or c.state(0)[2], "the closed server ends its client")
c.end(0, 0)

many = [srv] + [znet.http_listen(PORT + k) for k in range(1, 4)]
check(c.pcbs()[0] == 4, "four servers listen")
check(errno(znet.http_listen, PORT + 4) == ENOMEM, "a fifth raises ENOMEM")
for s in many[1:]:
    s.close()
del s
many = None
pump()
check(c.pcbs()[0] == 1, "three closed servers leave one")

# ---- core 1 -----------------------------------------------------------------


def poll_once():
    n.advance(5)
    svc.poll()


t = c.transport()
c.core(1, poll_once)
far = znet.http_listen(PORT + 1)
check(c.transport()[REMOTE] == t[REMOTE] + 1, "core 0 opens the listener for core 1")
check(far.port == PORT + 1 and c.pcbs()[0] == 2, "core 1 gets its server")
check(errno(znet.http_listen, PORT) == EADDRINUSE, "core 1 sees a port in use")
c.core(0, None)
c.connect(0, PORT + 1, False)
c.send(0, get("/"))
until(lambda: c.state(0)[1], "the server opened from core 1 answers")
check(body(0) == b"Hello from Tufty", "its client gets the reply")
c.end(0, 0)

waited = [0]


def busy():
    waited[0] += 10
    n.advance(10)


t = c.transport()
c.core(1, busy)
check(errno(znet.http_listen, PORT + 2) == EIO, "core 0 does not answer: core 1 gets EIO")
check(waited[0] == 200, "core 1 waited 200 ms")
c.core(0, None)
pump(5)
check(c.transport()[WITHDRAWN] == t[WITHDRAWN] + 1 and c.transport()[REMOTE] == t[REMOTE],
      "the withdrawn request is never run")
check(c.pcbs()[0] == 2, "and opened nothing")


class Retired(Exception):
    pass


def retire():
    poll_once()
    raise Retired()


c.core(1, retire)
try:
    znet.http_listen(PORT + 2)
    check(False, "core 1 is retired in the wait")
except Retired:
    pass
check(c.pcbs()[0] == 3, "the answer nobody collected holds a listener")
check(errno(znet.http_listen, PORT + 3) == EIO, "the mailbox is not reused before that")
c.core(0, None)
pump(45)
check(c.pcbs()[0] == 2 and c.transport()[EXPIRED] == 1, "core 0 closes it")
c.core(1, poll_once)
again = znet.http_listen(PORT + 2)
check(not again.closed, "core 1 can listen again")
c.core(0, None)
again.close()
far.close()
pump()
check(c.pcbs()[0] == 1, "both are closed")

# ---- the owner stops --------------------------------------------------------

b = Owner(0, 3)
b.handler = hello
owners.append(b)
b.enter()
other = znet.http_listen(PORT + 1)
c.connect(0, PORT, False)
c.connect(1, PORT + 1, False)
until(lambda: c.state(0)[0] and c.state(1)[0], "a client of each instance connects")
svc.instance_stopped(1, 7)
owners.remove(a)
pump(5)
check(srv.closed and not other.closed, "a stopped instance loses its server, the other keeps its own")
check(c.pcbs()[0] == 1 and (c.state(0)[1] or c.state(0)[2]), "its socket and its client's connection end")
c.send(1, get("/"))
until(lambda: c.state(1)[1], "the other instance still answers")
check(body(1) == b"Hello from Tufty", "with its own reply")
b.enter()
mine = znet.http_listen(PORT)
check(not mine.closed, "the port of the stopped instance is free")
for i in range(2):
    c.end(i, 0)

# ---- the link is lost and comes back ----------------------------------------

b.handler = None
c.connect(0, PORT, False)
until(lambda: c.state(0)[0], "a client connects before the link is lost")
c.send(0, get("/"))
until(lambda: b.requests, "its request waits for a reply")
t = c.transport()
epoch = n.published()[0]
n.link_fault(1)
until(lambda: svc.link != UP, "the link is lost")
until(lambda: n.published()[0] != epoch, "the interface epoch moves on", 4000)
check(c.transport()[ENDED] == t[ENDED] + 2 and c.pcbs()[0] == 0, "both listeners end with the link")
b.enter()
check(errno(b.requests[0].reply, 200, b"x") == EBADF, "the request of the lost link is stale")
b.requests.clear()
n.link_fault(0)
until(published_up, "the link comes back", 20000)
b.handler = hello
mine.close()
other.close()
pump()
b.enter()
mine = znet.http_listen(PORT)
c.connect(0, PORT, False)
c.send(0, get("/"))
until(lambda: c.state(0)[1], "a new server on the same port answers")
check(body(0) == b"Hello from Tufty", "with its reply")
c.end(0, 0)

# ---- shutdown, restart and the end of the VM --------------------------------

c.connect(0, PORT, False)
until(lambda: c.state(0)[0], "a client is connected at the shutdown")
b.enter()
svc.shutdown()
check(mine.closed and c.pcbs()[0] == 0, "shutdown closes the server and its socket")
check(errno(znet.http_listen, PORT) == ENODEV, "after shutdown http_listen raises ENODEV")
check(c.pcbs()[1] <= 2, "shutdown leaves its client's connection closing and no other")
c.end(0, 1)
svc = zn.start(object())
check(w.start() is True, "the station joins again")
until(published_up, "the link comes up after the restart", 20000)
mine = znet.http_listen(PORT)
c.connect(0, PORT, False)
c.send(0, get("/"))
until(lambda: c.state(0)[1], "the restarted service answers")
check(body(0) == b"Hello from Tufty", "with the reply")
c.end(0, 0)

# A server that nobody refers to is closed by its finaliser.
mine = None
scrub()
gc.collect()
pump(3)
check(c.pcbs()[0] == 0, "a dropped server closes its socket")

last = znet.http_listen(PORT)
c.connect(0, PORT, False)
until(lambda: c.state(0)[0], "a client is connected at the soft reset")
n.soft_reset()
owners.clear()
svc = None
n.bind(-1, 0)
check(last.closed and c.pcbs()[0] == 0, "the soft reset closes the last server")
c.end(0, 1)
idle()
check(c.pcbs() == (0, 0, 0), "no TCP PCB is left")
rt = n.runtime()
check(rt[3] == 0, "every lwIP call held the port lock")
check(rt[4] == 0, "no wire frame was dropped")

print("http transport: ok (%d checks)" % count)

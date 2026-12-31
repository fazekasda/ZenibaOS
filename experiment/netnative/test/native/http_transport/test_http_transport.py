# SPDX-License-Identifier: Apache-2.0
"""CTF11 HTTP transport test on the host.

  micropython test_http_transport.py [heap]

Runs on the zeniba-nethttplwip unix port: the network service of the CTF
image with znet.http_listen(), the Rust session rules, the transport
znet_http_lwip.c, the TCP leaves and the pinned lwIP core. `_nsvctest` plays
the radio, DHCP and the clock. `_nhttest` holds TCP clients on the same stack
and the seams with which the test plays core 1.

With `heap` it runs only the setup and heap(), for a build whose lwIP heap has
the badge's size.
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
OPENED, REFUSED, REMOTE, WITHDRAWN, EXPIRED, ENDED, ACCEPTED, FULL, STALLED, CUT, SMALL, HALF_OPEN, REMSS = range(13)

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


def raised(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except Exception as e:  # noqa: BLE001
        return e
    return None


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


LONG = bytes((i * 31 + (i >> 8)) & 255 for i in range(30000))
FITS = 7400  # the client's window takes 6,400; lwIP and the binding the rest
streams = []


def stream(req):
    """/long, /fits and a number get that many bytes, as fast as write() takes
    them. A number with k in front keeps the connection."""
    size = {"/long": len(LONG), "/fits": FITS}.get(req.path)
    if req.path[-1].isdigit():
        size = int(req.path.lstrip("/k"))
    if size:
        req.reply(200, length=size, keep_alive=req.path[1] == "k")
        streams.append([req, 0, size])
    else:
        hello(req)


def flow():
    a.enter()
    for item in list(streams):
        req, at, size = item
        try:
            item[1] += req.write(LONG[at:min(at + 512, size)])
        except OSError:
            streams.remove(item)
            continue
        if item[1] == size:
            streams.remove(item)


def run(ms, each=None):
    """Lets ms pass with the app offering its bytes; each() runs once a second."""
    for k in range(ms // 50):
        if each and k % 20 == 0:
            each()
        pump(1, 50)
        flow()


def held(clients, path):
    """The clients ask for path and read nothing, until their windows are full."""
    for i in clients:
        c.connect(i, PORT, True)
        c.send(i, get(path))
        run(50)
    for _ in range(100):
        if all(len(c.received(i)) == 6400 for i in clients):
            run(600)
            return
        run(50)
    check(False, "a client that reads nothing gets one window")


def gone(clients, name):
    """The server has no connection left. A client whose window is shut does not
    accept a reset, but the next thing it says is answered with one."""
    check(c.server_pcbs()[0] == 0, name)
    for i in clients:
        c.release(i)
        c.send(i, b"x")
    run(200)
    check(all(c.state(i)[2] != 0 for i in clients), name + ", with a reset")
    check(c.binding()[1] == c.binding()[2], name + ", and no peer slot")
    for i in clients:
        c.end(i, 1)


def quiet(i, half, port=PORT, owner=None):
    """Client i has its reply and the server is about to close."""
    owner = owner or a
    c.connect(i, port, False)
    until(lambda: c.state(i)[0], "client %d connects" % i)
    c.send(i, get("/"))
    if half:
        c.end(i, 2)
    for _ in range(40):
        svc.poll()
        owner.events()
        n.advance(5)
        if body(i) == b"Hello from Tufty":
            break
    n.advance(300)  # its delayed ACK
    check(body(i) == b"Hello from Tufty" and c.server_pcbs()[1] == c.server_pcbs()[3] == 0,
          "its reply arrived before the FIN")


def stalls(srv):
    """Clients that hold a connection, against the two deadlines. Returns the
    server that is open at the end."""
    a.handler = stream

    five = range(5)
    held(five, "/fits")
    check(not streams and c.binding()[1] == c.binding()[2], "five replies are finished and closed")
    check(c.server_pcbs()[0] == 5, "their connections still wait for the clients")
    run(9000)
    check(c.server_pcbs()[0] == 5, "they have some time")
    run(7000)
    gone(five, "a finished reply gives its connection up")

    held([0], "/long")
    streams[0][0].close()
    run(10000)
    check(c.server_pcbs()[0] == 1, "Request.close() gives sent bytes some time")
    run(6000)
    gone([0], "Request.close() gives its connection up")

    held([0], "/long")
    srv.close()
    run(16000)
    gone([0], "Server.close() gives its connection up")
    a.enter()
    srv = znet.http_listen(PORT)

    held([0], "/long")
    t = c.transport()
    check(len(streams) == 1, "the app still offers bytes")
    run(16000)
    check(c.transport()[STALLED] == t[STALLED] + 1 and not streams, "a send to a stalled client fails")
    gone([0], "an app that goes on gives its connection up")

    held([0], "/long")
    run(16000, lambda: c.trickle(0, 1))
    gone([0], "a live client that takes a byte a second")
    held([0], "/fits")
    run(16000, lambda: c.trickle(0, 1))
    gone([0], "a closing client that takes a byte a second")

    held([0], "/long")
    for _ in range(6):
        c.trickle(0, 800)
        run(5000)
    check(len(streams) == 1 and c.state(0)[2] == 0, "a client that takes 800 bytes in 5 s is only slow")
    c.release(0)
    run(4000)
    check(body(0) == LONG, "and gets all its bytes")
    c.end(0, 0)
    run(200)

    # Progress at 8 s and 17 s after the close, then a client that does not
    # close its side: only the limit after close() ends that before 31 s.
    held([0], "/fits")
    run(7000)
    c.trickle(0, 1024)
    run(9000)
    check(c.server_pcbs()[0] == 1, "progress starts the shorter deadline again")
    c.release(0)
    run(1000)
    check(c.server_pcbs()[2] == 1 and len(body(0)) == FITS, "the FIN follows the last byte")
    run(3000)
    gone([0], "no close takes longer than 20 s")

    # The three states in which the peer owes something after the last byte.
    quiet(0, False)
    run(500)
    check(c.server_pcbs()[2] == 1, "FIN_WAIT_2: the client does not close")
    run(13000)
    check(c.server_pcbs()[2] == 1, "it has some time")
    run(3000)
    gone([0], "a client that never closes")
    for half, state in ((False, 1), (True, 3)):
        quiet(0, half)
        c.deaf(0)
        run(13000)
        check(c.server_pcbs()[state] == 1, "the FIN is not answered")
        run(3000)
        check(c.server_pcbs()[0] == 0, "a client that vanished before the FIN")
        c.end(0, 1)

    # A place in use for a close holds up an accept no longer than that.
    for i in range(6):
        quiet(i, False)
        run(50)
    t = c.transport()
    c.connect(6, PORT, False)
    c.send(6, get("/"))
    run(1000)
    check(c.transport()[FULL] > t[FULL] and not c.received(6), "six closing connections hold up a seventh")
    run(16000)
    check(body(6) == b"Hello from Tufty", "until the first deadline")
    for i in range(7):
        c.end(i, 1)
    run(200)
    return srv


def small_segments():
    """Clients that make lwIP cut a reply into tiny segments. lwIP then takes no
    byte of a send that needs more than 32 pbufs."""
    a.handler = stream
    shapes = [(1, 0), (3, 0), (50, 0), (535, 0), (0, 2), (0, 32), (0, 1070)]
    for mss, window in shapes:
        t = c.transport()
        c.shape(mss, window)
        c.connect(0, PORT, False)
        c.send(0, get("/"))
        c.shape(0, 0)
        run(100)
        check(c.transport()[SMALL] == t[SMALL] + 1 and c.state(0)[2] != 0 and c.server_pcbs()[0] == 0,
              "MSS %d, window %d: the client is refused" % (mss, window))
    for mss, window in ((-1, 0), (536, 0), (0, 1072)):
        c.shape(mss, window)
        c.connect(0, PORT, False)
        c.send(0, get("/2000"))
        c.shape(0, 0)
        run(2000)
        check(body(0) == LONG[:2000], "MSS %d, window %d: the client is served" % (mss, window))
        c.end(0, 0)
        run(200)

    # The deadline behind the floor: the malformed request of a client that is
    # gone or stays, and a reply to one that stays.
    c.floor(0)
    for name, shape in (("MSS", (1, 0)), ("window", (0, 2))):
        for gone_ in (True, False):
            t = c.transport()
            c.shape(*shape)
            for i in range(5):
                c.connect(i, PORT, False)
                c.send(i, b"BAD\r\n\r\n" if i % 2 else get("/long"))
                run(300)
                if gone_:
                    c.deaf(i)
            c.shape(0, 0)
            check(c.server_pcbs()[0] == 5 and c.queued()[0] == 0, "a tiny %s: no byte of five replies is taken" % name)
            run(11000)
            check(c.server_pcbs()[0] == 5, "a tiny %s: they have some time" % name)
            run(5000)
            check(c.server_pcbs()[0] == 0 and c.transport()[STALLED] == t[STALLED] + 5 and not streams,
                  "a tiny %s ends at the deadline, the client %s" % (name, "gone" if gone_ else "there"))
            check(gone_ or all(c.state(i)[2] != 0 for i in range(5)), "with a reset")
            check(c.binding()[1] == c.binding()[2], "and no peer slot")
            for i in range(5):
                c.end(i, 1)
    c.floor(536)

    # The same state without a fault of the client: others fill the heap.
    for ms, name in ((10000, "answers"), (16000, "ends")):
        c.connect(0, PORT, False)
        run(300)
        c.hog(True)
        c.send(0, get("/2000"))
        run(ms)
        c.hog(False)
        run(1000)
        ok = body(0) == LONG[:2000] if ms < 15000 else c.state(0)[2] != 0
        check(ok, "a full heap for %d s %s a healthy client" % (ms // 1000, name))
        c.end(0, 1)
        streams.clear()
        run(200)


def late_mss():
    """Clients that send the MSS option again after the handshake, and others that
    send it in their name. lwIP takes it from every segment."""
    def served(name, before, size):
        t = c.transport()
        check(body(0) == LONG[:size], name + ": the client gets every byte")
        check(c.state(0)[2] == 0 and t[SMALL] == before[SMALL] and t[REMSS] > before[REMSS],
              name + ": the accepted MSS is back and nobody is reset")
        c.end(0, 0)
        run(200)

    a.handler = stream
    for mss in (17, 16, 1, 600):
        name = "MSS %d with the request" % mss
        t = c.transport()
        c.connect(0, PORT, False)
        until(lambda: c.state(0)[0], "a client connects with a full MSS")
        run(100)
        c.late_mss(0, mss)
        c.send(0, get("/long"))
        most = 0
        for _ in range(80):
            run(50)
            most = max(most, c.queued()[1])
        check(most <= 8, name + ": its bytes are not cut into more pbufs")
        served(name, t, len(LONG))
    # A raised one: the bytes that wait for a shut window would fill segments
    # longer than the client takes.
    for mss in (800, 1460):
        name = "MSS %d after 600" % mss
        t = c.transport()
        c.shape(600, 0)
        c.connect(0, PORT, True)
        c.shape(0, 0)
        until(lambda: c.state(0)[0], "a client connects with an MSS of 600")
        c.late_mss(0, mss)
        c.send(0, get("/long"))
        run(2000)
        c.release(0)
        run(4000)
        check(c.longest(0) == 600, name + ": no segment is longer than the client first said")
        served(name, t, len(LONG))
    # Bytes in segments of 800 are already queued, some of them not yet sent.
    for mss in (17, 600):
        t = c.transport()
        held([0], "/long")
        c.late_mss(0, mss)
        c.trickle(0, 1)
        run(100)
        c.release(0)
        run(4000)
        served("MSS %d with an acknowledgment" % mss, t, len(LONG))
    # The option repeated: not allowed either, but harmless.
    c.connect(0, PORT, False)
    until(lambda: c.state(0)[0], "a client connects to repeat its MSS")
    run(100)
    c.late_mss(0, 1460)
    c.send(0, get("/2000"))
    run(1000)
    check(body(0) == LONG[:2000], "the same MSS again changes nothing")
    c.end(0, 0)
    run(200)

    # Somebody else sends it every 100 ms, with a sequence number that lwIP drops.
    for mss in (1, 17):
        name = "a forged MSS %d" % mss
        t = c.transport()
        c.connect(0, PORT, False)
        until(lambda: c.state(0)[0], "a client connects")
        c.send(0, get("/long"))
        ms = 0
        while body(0) != LONG and ms < 5000:
            if ms % 100 == 0:
                c.forge(0, mss)
            pump()
            flow()
            ms += 5
        print("%s every 100 ms: 30,000 bytes took %d ms" % (name, ms))
        served(name, t, len(LONG))
    # It does not keep a client that reads nothing.
    t = c.transport()
    held([0], "/long")
    ms = most = 0
    while c.server_pcbs()[0] and ms < 30000:
        c.forge(0, 17)
        pump(1, 100)
        flow()
        ms += 100
        most = max(most, c.queued()[1])
    print("a client that reads nothing beside a forged MSS: cut after %.1f s, at most %d pbufs" % (ms / 1000, most))
    check(ms <= 16000 and most <= 8 and c.transport()[STALLED] == t[STALLED] + 1, "a forged MSS does not hold a client that reads nothing")
    c.end(0, 1)
    streams.clear()
    run(200)

    # lwIP repeats lost bytes with it: with an MSS of 1 no segment would fit.
    c.connect(0, PORT, False)
    until(lambda: c.state(0)[0], "a client connects before it goes away")
    c.send(0, get("/k700"))
    run(1000)
    at = len(c.received(0))
    c.send(0, get("/1000"))
    n.advance(5)
    c.deaf(0)
    run(6000)
    c.hear(0)
    for _ in range(1600):
        c.forge(0, 1)
        pump()
        flow()
    check(c.received(0)[at:].endswith(LONG[:1000]), "lost bytes are repeated beside a forged MSS")
    c.end(0, 1)
    streams.clear()
    run(200)

    # A closed connection sends nothing new, so the option is of no use there.
    held([0], "/fits")
    c.late_mss(0, 17)
    c.trickle(0, 1)
    run(1000)
    check(c.queued()[1] <= 8, "a closed connection does not cut its bytes again")
    c.release(0)
    run(1000)
    check(len(body(0)) == FITS and c.state(0)[1] and c.state(0)[2] == 0, "its client gets the reply and a FIN")
    c.end(0, 0)
    run(200)

    # A window that is small at the accept was larger before.
    t = c.transport()
    c.connect(0, PORT, False)
    c.narrow(0, 500)
    n.advance(5)
    c.send(0, get("/2000"))
    n.advance(5)
    run(300)
    c.narrow(0, 0)
    run(2000)
    check(c.transport()[SMALL] == t[SMALL] and body(0) == LONG[:2000], "a client with a small window for a moment is served")
    c.end(0, 0)
    run(200)


def outages():
    """How long a client can be away while its reply is sent. It depends on when
    lwIP's timer, which ticks twice a second, sends the lost bytes again."""
    a.handler = stream

    def survived(kept, ms):
        n_ = 0
        for phase in range(10):
            c.connect(0, PORT, False)
            until(lambda: c.state(0)[0], "a client connects before it goes away")
            if kept:
                c.send(0, get("/k700"))
                run(1000)
            n.advance(1 + 50 * phase)
            at = len(c.received(0))
            c.send(0, get("/2000"))
            n.advance(5)
            c.deaf(0)
            run(ms)
            c.hear(0)
            run(21000 - ms)
            n_ += c.received(0)[at:].endswith(LONG[:2000])
            c.end(0, 1)
            streams.clear()
            run(200)
        return n_

    for kept in (False, True):
        got = [(s, survived(kept, s * 1000)) for s in (5, 7, 8, 10, 12, 14)]
        print("a %s connection survives, of ten outages: %s" % (
            "kept" if kept else "new", ", ".join("%d of %d s" % (k, s) for s, k in got)))
        check(all(k == 10 for s, k in got if s <= (10 if kept else 7)),
              "a client on a %s connection gets its reply after an outage" % ("kept" if kept else "new"))


def pace():
    """How fast a healthy client is served, and an app that writes slowly."""
    a.handler = stream
    for size in (700, 1000, FITS):
        for keep in ("", "k"):
            c.connect(0, PORT, False)
            until(lambda: c.state(0)[0], "a client connects for its page")
            n.advance(300)
            c.send(0, get("/%s%d" % (keep, size)))
            ms = 0
            while body(0) != LONG[:size] and ms < 1000:
                pump()
                flow()
                ms += 5
            print("%5d bytes%s: %d ms" % (size, ", kept" if keep else "", ms))
            check(ms <= 40 + size // 80, "the end of a reply does not wait for a delayed ACK")
            c.end(0, 0)
            run(300)

    slow = []
    a.handler = lambda req: (req.reply(200, length=1000), slow.append(req))
    c.connect(0, PORT, False)
    c.send(0, get("/"))
    run(100)
    # Its acknowledgments are always one write behind, as on a slow link.
    c.behind(0, 5)
    most = at = 0
    while at < 1000:
        a.enter()
        try:
            at += slow[0].write(LONG[at:at + 4])
        except OSError:
            break
        run(100)
        most = max(most, c.queued()[1])
    c.behind(0, 0)
    run(2000)
    check(body(0) == LONG[:1000] and c.state(0)[2] == 0, "4 bytes every 100 ms reach a healthy client for 25 s")
    c.end(0, 0)
    run(300)
    slow.clear()
    # Every write its own segment, until the queue is full.
    c.connect(0, PORT, True)
    c.send(0, get("/"))
    run(100)
    c.deaf(0)
    for _ in range(100):
        a.enter()
        slow[0].write(b"12345")
        pump()
        most = max(most, c.queued()[1])
    check(most == 8, "small writes take at most eight pbufs")
    slow[0].close()
    run(16000)
    check(c.server_pcbs()[0] == 0, "and their connection ends")
    c.end(0, 1)
    a.handler = stream


def edges():
    """States of a connection that the other parts do not reach."""
    a.handler = stream
    held([0], "/long")
    check(c.queued()[0] == 1600, "at most 1,600 bytes are on their way to a client")
    # The app pauses in the middle of its reply.
    req = streams.pop()[0]
    run(16000)
    check(c.server_pcbs()[0] == 0, "a stalled client ends while the app writes nothing")
    a.enter()
    check(errno(lambda: [req.write(LONG[:512]) or pump() for _ in range(9)]) == EBADF, "the app learns it from its next writes")
    c.end(0, 1)
    run(100)

    # A kept connection that was idle for longer than the stall deadline.
    c.connect(0, PORT, False)
    c.send(0, get("/k700"))
    run(14000)
    check(body(0) == LONG[:700] and not c.state(0)[1], "a kept connection waits for its next request")
    run(2000)
    check(c.state(0)[1], "it is closed after 15 s")
    run(3000)
    check(c.state(0)[2] == 0 and c.server_pcbs()[2] == 1, "and the client has time to close its side")
    c.end(0, 0)
    run(200)
    check(c.server_pcbs()[0] == 0, "which ends it without a reset")

    # What a closed connection still receives.
    # (On this wire it is in lwIP's heap, on the badge in the pbuf pool.)
    held([0], "/fits")
    full = c.heap_left()
    for _ in range(12):
        c.send(0, b"x" * 100)
        run(50)
    run(500)
    check(c.server_pcbs()[0] == 1 and c.heap_left() == full, "a closed connection keeps no received data")
    c.release(0)
    run(1000)
    check(len(body(0)) == FITS and c.state(0)[1] and c.state(0)[2] == 0, "and its client gets the reply and a FIN")
    c.end(0, 0)
    run(200)

    # lwIP gives the memory of an ended connection to the next ones, before the
    # transport looked.
    a.handler = hello
    quiet(0, False)
    run(500)
    check(c.server_pcbs()[2] == 1, "a client keeps its side open")
    a.handler = None
    a.requests.clear()
    c.end(0, 1)
    n.advance(15500)
    for i in range(1, 4):
        c.connect(i, PORT, False)
        c.send(i, get("/"))
    n.advance(50)
    t = c.transport()
    run(200)
    check(len(a.requests) == 3 and c.transport()[CUT] == t[CUT] and all(c.state(i)[2] == 0 for i in range(1, 4)),
          "a deadline of an ended connection spares the next clients")
    for req in a.requests:
        hello(req)
    run(500)
    check(all(body(i) == b"Hello from Tufty" for i in range(1, 4)), "which get their replies")
    for i in range(1, 4):
        c.end(i, 0)
    a.requests.clear()
    run(200)

    # Half-open connections: a silent one, one that repeats its SYN and one that
    # acknowledges what was never sent.
    SYN, ACK = 2, 16
    t = c.transport()
    for k in range(3):
        c.raw(20000 + k, PORT, SYN, 100, 0)
    run(50)
    check(c.server_pcbs()[0] == 3, "three handshakes are open")

    def rubbish():
        c.raw(20001, PORT, SYN, 100, 0)
        c.raw(20002, PORT, ACK, 101, 5)

    run(8000, rubbish)
    check(c.server_pcbs()[0] == 3, "they have some time")
    run(3000, rubbish_ack)
    check(c.server_pcbs()[0] == 0 and c.transport()[HALF_OPEN] == t[HALF_OPEN] + 3, "each ends at the deadline")

    # The same for another service of the badge is not the transport's business.
    c.other(9000)
    c.raw(20003, 9000, SYN, 100, 0)
    for _ in range(12):
        run(1000)
        c.raw(20003, 9000, ACK, 101, 5)
    check(c.other(9000) == 1 and c.transport()[HALF_OPEN] == t[HALF_OPEN] + 3, "another service's handshake is spared")
    c.other(0)

    # A handshake that took long, of a client that then waits for a session.
    # Five clients took one each, and are gone while the app works on their
    # requests.
    a.handler = None
    a.requests.clear()
    for i in range(5):
        c.connect(i, PORT, False)
        c.send(i, get("/"))
        run(100)
        c.end(i, 1)
    run(100)
    check(len(a.requests) == 5 and c.server_pcbs()[0] == 0, "five requests outlive their clients")
    t = c.transport()
    c.connect(4, PORT, False)
    c.deaf(4)
    run(8000)
    c.hear(4)
    ms = 8000
    while not c.state(4)[0] and ms < 15000:
        run(100)
        ms += 100
    print("a handshake with a deaf client ends after %.1f s" % (ms / 1000))
    check(c.state(4)[0] and ms > 8000, "a handshake ends late")
    run(13000)
    check(c.state(4)[2] == 0 and c.transport()[HALF_OPEN] == t[HALF_OPEN],
          "a client that finished its handshake late is not reset")
    run(8000)
    # state() is (connected, the badge closed, reset, ...). The queue gives a
    # client up with a reset alone. One that got a session and was cut later for
    # being silent would see the badge close first, so that must not have happened.
    check(not c.state(4)[1] and c.state(4)[2] != 0, "it waits for a session no longer than the queue allows")
    for req in a.requests:
        req.close()
    a.requests.clear()
    for i in range(5):
        c.end(i, 1)
    run(200)
    a.handler = stream

    # lwIP refused a send once, then took it. After that the app pauses.
    slow = []
    a.handler = lambda req: (req.reply(200, length=1000), slow.append(req))
    c.connect(0, PORT, False)
    run(300)
    c.hog(True)
    c.send(0, get("/"))
    run(300)
    a.enter()
    slow[0].write(LONG[:500])
    run(1000)
    check(not body(0), "a full heap holds a reply up")
    c.hog(False)
    run(1000)
    check(body(0) == LONG[:500], "it goes out when there is memory")
    run(16000)
    a.enter()
    check(errno(lambda: slow[0].write(LONG[500:1000])) == 0, "a pause of the app is no stall of the client")
    run(1000)
    check(body(0) == LONG[:1000], "and the client gets the rest")
    c.end(0, 0)
    run(200)
    a.handler = stream


def rubbish_ack():
    c.raw(20002, PORT, 16, 101, 5)


def lifetimes():
    """How long one client holds a connection that does its worst in each state
    and never closes its side. docs/ctf-network.md has these times."""
    POST = b"POST /n HTTP/1.1\r\nHost: t\r\nContent-Length: 5000\r\n\r\n"
    bodies_ = []

    def answer(req):
        if req.method == "POST":
            bodies_.append(req)
        else:
            stream(req)

    a.handler = answer

    def drain():
        a.enter()
        for req in bodies_:
            try:
                while req.readinto(bytearray(500)):
                    pass
            except OSError:
                pass

    def sip(k):
        if k % 14 == 13:
            c.trickle(0, 800)

    def drip(k):
        c.send(0, b"x")

    for name, hold, first, each, low, high in (
        ("silent", False, b"", None, 20, 21),
        ("a head byte a second", False, b"", drip, 5, 6),
        ("no request but rubbish", False, b"BAD\r\n\r\n", None, 15, 16),
        ("a body byte a second", False, POST, drip, 60, 61),
        ("a body that stops halfway", False, POST + b"x" * 2500, None, 20, 21),
        ("a kept connection left idle", False, get("/k700"), None, 20, 21),
        ("a finished reply not read", True, get("/fits"), None, 15, 16),
        ("a finished reply read slowly", True, get("/fits"), sip, 20, 21),
        ("30,000 bytes read slowly", True, get("/long"), sip, 380, 450),
    ):
        c.connect(0, PORT, hold)
        until(lambda: c.server_pcbs()[0] == 1, "a client connects to stay")
        if first:
            c.send(0, first)
        ms = k = 0
        while c.server_pcbs()[0] and ms < 600000:
            pump(1, 50)
            flow()
            drain()
            ms += 50
            if each and ms % 1000 == 0:
                each(k)
                k += 1
        print("%s: %.1f s" % (name, ms / 1000))
        check(low * 1000 <= ms <= high * 1000, "a client holds a connection for so long: " + name)
        check(c.binding()[1] == c.binding()[2], "and its peer slot no longer")
        c.end(0, 1)
        bodies_.clear()
        run(100)
    a.handler = stream


def wrap():
    """The deadlines over the wrap of the millisecond clock."""
    a.handler = stream
    for at in (1 << 31, (1 << 32) - 5000):
        n.set_ticks(at)
        pump(20)
    held([0], "/fits")
    held([1], "/long")
    check(c.server_pcbs()[0] == 2, "two clients stall before the wrap")
    run(3000)
    check(c.server_pcbs()[0] == 2, "the wrap does not end them")
    run(13000)
    gone(range(2), "they end at the deadline after it")


def heap(srv):
    """The badge's lwIP heap with clients that stop reading."""
    a.handler = stream

    c.connect(0, PORT, False)
    c.send(0, get("/long"))
    ms = 0
    while body(0) != LONG and ms < 60000:
        pump()
        flow()
        ms += 5
    check(body(0) == LONG, "a client that reads gets all its bytes")
    print("30,000 bytes took %d ms" % ms)
    c.end(0, 0)
    run(500)

    print("lwIP heap left, no client: %d" % c.heap_left())
    for i in range(4):
        c.connect(i, PORT, True)
        c.send(i, get("/long"))
        run(1500)
        print("lwIP heap left, %d stalled: %d" % (i + 1, c.heap_left()))
        if i == 0:
            c.connect(5, PORT, False)
            c.send(5, get("/"))
            run(1000)
            check(body(5) == b"Hello from Tufty", "another client is answered beside a stalled one")
            c.end(5, 0)
    check(c.server_pcbs()[0] == len(streams) == 4, "four clients stall")
    seen = []
    # The memory of the first one lets the last one read on for a moment, which
    # is progress.
    ms = 0
    while c.server_pcbs()[0] and ms < 60000:
        run(100)
        ms += 100
        if c.server_pcbs()[0] == 3 and not seen:
            seen.append(ms)
    print("the first of four stalled clients ends after %.1f s, the last after %.1f s" % (seen[0] / 1000, ms / 1000))
    check(ms <= 32000, "none of them needs more than two deadlines")
    gone(range(4), "four stalled clients on the badge's heap")

    # A healthy client that comes while the four stall.
    waits = []
    for after in range(0, 20000, 2500):
        for i in range(4):
            c.connect(i, PORT, True)
            c.send(i, get("/long"))
            run(1500)
        run(after)
        c.connect(5, PORT, False)
        # The clients of the test share the badge's heap; a phone has its own.
        # So this one asks again until its request finds memory.
        ms, asked = 0, False
        while body(5) != LONG[:2000] and not c.state(5)[2] and ms < 60000:
            asked = asked or c.send(5, get("/2000")) == 0
            pump()
            flow()
            ms += 5
        waits.append((after, ms, body(5) == LONG[:2000]))
        c.end(5, 1)
        for i in range(4):
            c.end(i, 1)
        streams.clear()
        run(300)
    print("a healthy client beside four stalled ones: " + ", ".join(
        "%s %.1f s after it came %.1f s later" % ("served" if ok else "cut", ms / 1000, after / 1000)
        for after, ms, ok in waits))
    check(max(ms for _, ms, _ in waits) <= 20000, "a healthy client is served or cut within 20 s")
    for i in range(4):
        c.connect(i, PORT, False)
        c.send(i, get("/"))
    run(2000)
    check(all(body(i) == b"Hello from Tufty" for i in range(4)), "the next clients are answered")
    for i in range(4):
        c.end(i, 1)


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
if len(sys.argv) > 1:
    heap(srv)
    print("http transport heap: ok (%d checks)" % count)
    raise SystemExit(0)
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

# The end of the stream inside a request ends the connection at once, not at
# the head deadline.
c.connect(0, PORT, False)
until(lambda: c.state(0)[0], "a fourth client connects")
c.send(0, b"GET /x HT")
pump(5)
seen = len(a.requests)
c.end(0, 2)
pump(100)
check(c.state(0)[1] and c.received(0).startswith(b"HTTP/1.1 400 "), "half a request and a FIN get a 400 at once")
check(len(a.requests) == seen, "and no request comes of it")
check(c.binding()[1] == c.binding()[2] and c.server_pcbs()[0] == 0, "its connection is freed")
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
pump(20)
idle()
srv = stalls(srv)
idle()
small_segments()
idle()
late_mss()
idle()
outages()
idle()
pace()
idle()
edges()
idle()
wrap()
idle()
lifetimes()
idle()

# ---- more clients than the server takes -------------------------------------

# Five are served. The others wait in the listener's queue, and the app answers
# one request every two seconds.
a.handler = None
a.requests.clear()
for i in range(7):
    c.connect(i, PORT, False)
    c.send(i, get("/"))
    pump(20)
check(len(a.requests) == 5, "four durable clients and one more are served")
check(all(c.state(i)[1] == 0 and c.state(i)[2] == 0 for i in range(7)),
      "the other two wait and are not turned away")
left = set(range(7))
for k in range(7):
    until(lambda: len(a.requests) > k, "request %d of seven arrives" % (k + 1))
    run(2000)
    a.enter()
    hello(a.requests[k])
    run(200)
    for i in [i for i in left if body(i) == b"Hello from Tufty"]:
        check(c.received(i).startswith(b"HTTP/1.1 200 "), "a waiting client gets a 200")
        c.end(i, 0)
        left.remove(i)
check(not left, "seven clients each get their reply")
a.requests.clear()
pump(10)
check(c.binding()[1] == c.binding()[2], "every connection of the binding ended")

# ---- clients that wait ------------------------------------------------------


def occupy(path="/"):
    """Five clients whose requests the app keeps: no session is left."""
    a.handler = None
    a.requests.clear()
    for i in range(5):
        c.connect(i, PORT, False)
        c.send(i, get(path))
        pump(20)
    check(len(a.requests) == 5, "five requests are held")


def queue_two():
    for i in (5, 6):
        c.connect(i, PORT, False)
        c.send(i, get("/"))
        pump(20)
    check(waiting((5, 6)), "two clients wait")


def waiting(clients):
    return all(c.state(i)[0] and not c.state(i)[1] and not c.state(i)[2] for i in clients)


def answer(clients, name):
    """Answers every request until each of these clients has its reply."""
    left = set(clients)
    done = len(a.requests) - 5
    for _ in range(100):
        a.enter()
        for req in a.requests[done:]:
            hello(req)
        done = len(a.requests)
        run(100)
        for i in [i for i in left if body(i) == b"Hello from Tufty"]:
            c.end(i, 0)
            left.remove(i)
        if not left:
            break
    check(not left, name)


# Silent clients wait in the queue while every session is taken.
idle()
occupy()
for i in range(5, 9):
    c.connect(i, PORT, False)
    pump(20)
check(waiting(range(5, 9)), "four silent clients wait in the queue")
run(17500)
check(waiting(range(5, 9)), "the queued clients have some time")
# Its TCP gives up after about 20 s, so it asks only now.
c.connect(9, PORT, False)
run(1000)
check(not c.state(9)[0] and not c.state(9)[2], "a client behind a full queue gets no answer yet")
run(2000)
check(all(c.state(i)[2] != 0 for i in range(5, 9)), "an idle queued client is dropped after 20 s")
check(waiting(range(5)), "the served clients are not")
for _ in range(200):
    if c.state(9)[0]:
        break
    run(100)
check(c.state(9)[0], "their places in the queue are free again")
check(c.server_pcbs()[0] == 6, "and their TCP connections")
c.send(9, get("/"))
done = list(a.requests)
a.enter()
for req in done:
    hello(req)
run(200)
until(lambda: len(a.requests) == 6, "a freed session takes the client without a new event")
a.enter()
hello(a.requests[5])
run(200)
check(all(body(i) == b"Hello from Tufty" for i in (0, 1, 2, 3, 4, 9)), "the served clients and the late one get their replies")
for i in range(10):
    c.end(i, 0)
pump(10)

# Five clients that stop in their body hold every session for 15 s. The client
# behind them is still waiting then, and gets the first place.
idle()
a.handler = None
a.requests.clear()
for i in range(5):
    c.connect(i, PORT, False)
    c.send(i, b"POST / HTTP/1.1\r\nHost: t\r\nContent-Length: 10\r\n\r\nhalf.")
    pump(20)
c.connect(5, PORT, False)
c.send(5, get("/"))
run(13000)
check(len(a.requests) == 5 and waiting([5]), "it waits behind five idle bodies")
run(4000)
check(len(a.requests) == 6, "and gets a place when the first of them is cut")
a.enter()
hello(a.requests[5])
run(200)
check(body(5) == b"Hello from Tufty", "with its reply")
for i in range(6):
    c.end(i, 0)
run(200)

# Every session and every place in the queue is taken, and lwIP has no PCB for
# one more client. The clients that are in lose nothing.
idle()
occupy()
for i in range(5, 8):
    c.connect(i, PORT, False)
    c.send(i, get("/"))
    pump(20)
c.spare_pcbs(1)
c.connect(8, PORT, False)
run(500)
check(not c.state(8)[0] and not c.state(8)[2], "without a free PCB one more client gets no answer")
check(waiting(range(8)), "and nobody else is dropped for it")
c.end(8, 1)
answer(range(8), "the clients that were in all get their replies")
c.spare_pcbs(-1)
pump(10)

# Closing the server, losing the link and (below) ending the VM drop the queue.
occupy()
queue_two()
a.enter()
srv.close()
pump(5)
check(all(c.state(i)[2] != 0 for i in (5, 6)), "Server.close() drops the queued clients")
check(c.server_pcbs()[0] <= 5, "and frees their connections")
for i in range(7):
    c.end(i, 1)
pump(10)
srv = znet.http_listen(PORT)

occupy()
queue_two()
epoch = n.published()[0]
n.link_fault(1)
until(lambda: svc.link != UP and n.published()[0] != epoch, "the link is lost with clients in the queue")
check(c.server_pcbs()[0] == 0, "no queued connection outlives the link")
for i in range(7):
    c.end(i, 1)
n.link_fault(0)
until(published_up, "the link comes back with an empty queue", 20000)
a.enter()
srv.close()
pump()
srv = znet.http_listen(PORT)

# Two servers share the sessions. A freed one goes to each in turn.
a.enter()
second = znet.http_listen(PORT + 1)
occupy("/a")
paths = []
a.handler = lambda req: paths.append(req.path)
for i, port, path in ((5, PORT, "/a"), (6, PORT, "/a"), (7, PORT + 1, "/b"), (8, PORT + 1, "/b")):
    c.connect(i, port, False)
    c.send(i, get(path))
    pump(20)
check(len(a.requests) == 5 and waiting(range(5, 9)), "no session is free for either server")
ended = set()
for k in range(4):
    a.enter()
    hello(a.requests[k])
    for _ in range(20):
        run(100)
        for i in range(9):
            if i not in ended and c.state(i)[1]:
                c.end(i, 0)
                ended.add(i)
        if len(a.requests) == 6 + k:
            break
    check(len(a.requests) == 6 + k, "a freed session takes one waiting client")
check(sorted(paths[:2]) == sorted(paths[2:4]) == ["/a", "/b"], "two servers get the freed sessions in turn")
a.enter()
for req in a.requests[4:]:
    hello(req)
run(500)
check(all(c.state(i)[1] for i in range(9)), "and every client of both gets its reply")
for i in range(9):
    if i not in ended:
        c.end(i, 0)
second.close()
a.requests.clear()
pump(10)
check(c.binding()[1] == c.binding()[2], "every connection of the binding ended again")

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

# ---- the answer deadline (CTF28) --------------------------------------------

ANSWER_MS = 45000  # ZNHT_ANSWER_MS
kept = []


def freed():
    return c.binding()[1] == c.binding()[2]


def ask(i, path="/"):
    """Client i asks, and the app keeps the request. No time passes after the
    pump that completes it."""
    n_before = len(kept)
    c.connect(i, PORT, False)
    c.send(i, get(path))
    until(lambda: len(kept) > n_before, "client %d's request arrives" % i)
    return kept[-1]


def later(ms):
    """Lets ms pass and steps the service once."""
    n.advance(ms)
    svc.poll()
    a.enter()


def stale(req, name):
    a.enter()
    check(errno(req.reply, 200, b"late") == EBADF, name + ": reply() raises EBADF")
    check(errno(req.write, b"late") == EBADF, name + ": write() raises EBADF")
    check(errno(req.close) == EBADF, name + ": close() raises EBADF")
    check(errno(lambda: req.path) == EBADF, name + ": and so does the path")


pump(20)
idle()
a.handler = kept.append
old = ask(0)
later(ANSWER_MS - 5)
check(not freed() and not c.state(0)[1], "a request without a reply is kept until the deadline")
later(5)
pump(5)
check(freed() and c.state(0)[1] and c.received(0) == b"", "at the deadline it is closed and its place is free")
stale(old, "an ended request")
c.end(0, 0)

new = ask(0)
stale(old, "a request whose place has a new client")
old = None
kept[:] = [new]
scrub()
gc.collect()
pump(3)
a.enter()
new.reply(200, LONG[:1000])
run(200)
check(body(0) == LONG[:1000], "the new client of the place gets its reply")
c.end(0, 0)

# An answer just before the deadline, also one after the CTF's longest wait.
for at in (25000, ANSWER_MS - 5):
    pump(20)
    idle()
    req = ask(0)
    later(at)
    req.reply(200, LONG[:1000])
    run(200)
    check(body(0) == LONG[:1000], "an answer after %d ms arrives whole" % at)
    c.end(0, 0)

# A length reply that the app stops writing.
pump(20)
idle()
req = ask(0)
later(30000)
req.reply(200, length=3000)
pump(5)
later(ANSWER_MS - 100)
check(not freed(), "reply() starts the time again")
check(req.write(LONG[:512]) == 512, "the app writes a part")
pump(5)
later(ANSWER_MS - 100)
check(not freed() and body(0) == LONG[:512], "write() starts the time again")
later(100)
pump(5)
check(freed() and c.state(0)[1] and body(0) == LONG[:512], "a stalled length reply is closed short")
stale(req, "a stalled length reply")
c.end(0, 0)

# Every place is taken by a request without a reply, one of a client that reset.
pump(20)
idle()
kept.clear()
for i in range(5):
    ask(i)
c.end(0, 1)
later(ANSWER_MS - 100)
check(c.binding()[1] - c.binding()[2] == 5, "five requests hold five places")
later(100)
pump(5)
check(freed() and all(c.state(i)[1] for i in range(1, 5)), "all five places are free again")
for i in range(5):
    c.end(i, 0)
for i, req in enumerate(kept):
    stale(req, "ended request %d" % i)
pump(20)
idle()
kept.clear()
for i in range(5):
    ask(i)
for req in kept:
    req.reply(200, b"Hello from Tufty")
run(200)
check(all(body(i) == b"Hello from Tufty" for i in range(5)), "five new clients are served")
for i in range(5):
    c.end(i, 0)

# While the body comes, the session's deadlines hold and not this one.
pump(20)
idle()
kept.clear()
c.connect(0, PORT, False)
c.send(0, b"POST / HTTP/1.1\r\nHost: t\r\nContent-Length: 5\r\n\r\n")
until(lambda: kept, "a request arrives before its body")
for k in range(5):
    run(10000)
    c.send(0, b"x")
    pump(5)
check(not freed(), "a body that takes 50 s is not ended by the answer deadline")
later(ANSWER_MS - 100)
check(not freed(), "the time starts when the request is complete")
later(100)
pump(5)
check(freed(), "and ends it then")
c.end(0, 0)

# Over the wrap of the millisecond clock.
pump(20)
idle()
n.set_ticks(0x100000000 - 20000)
pump(5)
kept.clear()
ask(0)
pump(1)  # a step before the wrap
later(ANSWER_MS - 10)
check(not freed(), "the wrap does not end a request early")
later(5)
pump(5)
check(freed() and c.state(0)[1], "nor late")
c.end(0, 0)
pump(20)
idle()

# An app that takes no events for long. Its ended requests stay queued, 16 at
# most, and give way to a live event.
take = a.events


def unheard(count):
    """count requests that the app never takes, each ended by the deadline."""
    a.events = lambda: None
    for k in range(count):
        c.connect(k % 5, PORT, False)
        c.send(k % 5, get("/"))
        pump(20)
        if k % 5 == 4 or k == count - 1:
            later(ANSWER_MS)
            pump(5)
            for i in range(k % 5 + 1):
                c.end(i, 0)
            pump(20)


kept.clear()
unheard(16)
check(freed(), "16 requests that the app never took are ended")
c.connect(0, PORT, False)
c.send(0, get("/"))
pump(20)
check(not c.state(0)[1] and not freed(), "a full queue of ended requests does not refuse a new one")
a.events = take
pump(2)
check(len(kept) == 1, "and only the new one reaches the app")
kept[0].reply(200, b"Hello from Tufty")
run(200)
check(body(0) == b"Hello from Tufty", "with its reply")
c.end(0, 0)
pump(20)
idle()
unheard(16)
a.enter()
closes = a.closed
srv.close()
a.events = take
pump(2)
check(a.closed == closes + 1, "a full queue of ended requests does not lose CLOSED")
srv = znet.http_listen(PORT)
idle()
kept.clear()
a.requests.clear()

# The same full queue with a live request and a CLOSED among the ended ones:
# another event takes only the ended ones out.
other = znet.http_listen(PORT + 1)
unheard(14)
c.connect(0, PORT, False)
c.send(0, get("/live"))
pump(20)
other.close()
pump(2)
c.connect(1, PORT, False)
c.send(1, get("/new"))
pump(20)
a.events = take
seen = []
a.enter()
for _ in range(3):
    for e in znet.events(a.handle):
        if e.kind == znet.REQUEST:
            seen.append(e.value.path)
            e.value.reply(200)
        elif e.kind == znet.CLOSED:
            seen.append("closed")
check(seen == ["/live", "closed", "/new"], "a full queue keeps a live request and CLOSED, in order")
run(200)
c.end(0, 0)
c.end(1, 0)
pump(20)
other = None
idle()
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


# Core 0 gives the answer up between core 1's look at it and its taking it.
def too_late():
    n.advance(200)
    svc.poll()


t = c.transport()
c.on_collect(too_late)
c.core(1, poll_once)
check(errno(znet.http_listen, PORT + 2) == EIO, "an answer withdrawn at the last moment raises EIO")
c.on_collect(None)
c.core(0, None)
pump()
check(c.pcbs()[0] == 2 and c.transport()[EXPIRED] == t[EXPIRED] + 1, "and its listener is closed")

# The service or the instance stops while core 1 waits: before core 0 took the
# request, and after it answered. A stop while core 0 answers cannot happen:
# both run on core 0.


class Reset(Exception):
    pass


def reset():
    poll_once()
    raise Reset()


t = c.transport()
c.core(1, reset)
try:
    znet.http_listen(PORT + 2)
    check(False, "core 1 is reset in the wait")
except Reset:
    pass
check(c.pcbs()[0] == 3, "the answer nobody collected holds a listener")
check(errno(znet.http_listen, PORT + 3) == EIO, "the mailbox is not reused before that")
c.core(0, None)
pump(45)
check(c.pcbs()[0] == 2 and c.transport()[EXPIRED] == t[EXPIRED] + 1, "core 0 closes it")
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
a.handler = stream
held([5], "/long")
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
check(c.server_pcbs()[0] > 0 and not c.state(5)[2], "its client that reads nothing has some time")
c.send(1, get("/"))
until(lambda: c.state(1)[1], "the other instance still answers")
check(body(1) == b"Hello from Tufty", "with its own reply")
run(16000)
gone([5], "a stopped instance gives its connections up")
b.enter()
mine = znet.http_listen(PORT)
check(not mine.closed, "the port of the stopped instance is free")
for i in range(2):
    c.end(i, 0)

# An instance stops while its call on core 1 waits, before and after core 0
# answers. The call finishes first and the listener goes with it.
for name, turn in (
    ("before the answer", lambda: (svc.instance_stopped(1, 9), poll_once())),
    ("after the answer", lambda: (poll_once(), svc.instance_stopped(1, 9))),
):
    n.bind(1, 9)
    before = c.pcbs()[0]
    c.core(1, turn)
    check(errno(znet.http_listen, PORT + 5) == EBADF, "an instance stopped " + name + " gets no server")
    c.core(0, None)
    b.enter()
    pump(3)
    check(c.pcbs()[0] == before, "and its listener is closed, " + name)

# ---- the link is lost and comes back ----------------------------------------

# One client never closed, one vanished before it acknowledged the reply, and
# one waits for a reply.
quiet(1, False, owner=b)
run(500)
c.connect(2, PORT, False)
until(lambda: c.state(2)[0], "a client connects before it goes deaf")
c.send(2, get("/"))
n.advance(5)
c.deaf(2)
run(500)
b.handler = None
c.connect(0, PORT, False)
until(lambda: c.state(0)[0], "a client connects before the link is lost")
c.send(0, get("/"))
until(lambda: b.requests, "its request waits for a reply")
t = c.transport()
epoch = n.published()[0]
n.link_fault(1)
check(c.server_pcbs() == (3, 0, 1, 0), "three connections in three phases")
until(lambda: svc.link != UP and n.published()[0] != epoch, "the link is lost and the epoch moves on")
check(c.server_pcbs()[0] == 0, "all three end with the link")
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

def restart():
    global svc
    svc = zn.start(object())
    check(c.binding() == (0, 0, 0, 0, 0), "a restarted service has a fresh binding")
    check(w.start() is True, "the station joins again")
    until(published_up, "the link comes up after the restart", 20000)
    b.enter()


# One client is live, one never closes and one stopped reading.
c.connect(0, PORT, False)
until(lambda: c.state(0)[0], "a client is connected at the shutdown")
c.connect(1, PORT, False)
c.send(1, get("/"))
run(1000)
streams.clear()
b.handler = lambda req: req.reply(200, LONG[:1000])
c.connect(2, PORT, False)
until(lambda: c.state(2)[0], "a client connects before it goes deaf")
c.send(2, get("/"))
n.advance(5)
c.deaf(2)
run(500)
check(c.server_pcbs() == (3, 0, 1, 0), "three connections in three phases again")
b.enter()
svc.shutdown()
check(mine.closed and c.pcbs()[0] == 0, "shutdown closes the server and its socket")
check(errno(znet.http_listen, PORT) == ENODEV, "after shutdown http_listen raises ENODEV")
check(c.server_pcbs()[0] == 0, "shutdown leaves no connection behind")
check(c.binding()[1] == c.binding()[2], "and no peer slot")
for i in range(3):
    c.end(i, 1)
restart()

# The service stops while core 1 waits, before and after core 0 answers. On the badge
# shutdown() refuses beside a worker (../ctf_radio). Here the worker slot is empty, as for a
# plain thread on core 1.
t = c.transport()
for name, turn in (
    ("before the answer", lambda: (svc.shutdown(), n.advance(5))),
    ("after the answer", lambda: (svc.poll(), svc.shutdown())),
):
    c.core(1, turn)
    check(errno(znet.http_listen, PORT) == EIO, "a service stopped " + name + " raises EIO")
    c.core(0, None)
    check(c.pcbs()[0] == 0 and c.transport()[WITHDRAWN] == t[WITHDRAWN], "at once and without a listener")
    restart()
b.handler = hello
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
b.handler = None
b.requests.clear()
for i in range(6):
    c.connect(i, PORT, False)
    c.send(i, get("/"))
    pump(20)
check(len(b.requests) == 5 and c.state(5)[0] and not c.state(5)[2],
      "five clients are served and one waits at the soft reset")
n.soft_reset()
n.advance(50)
check(c.state(5)[2] != 0, "the soft reset drops the queued client")
owners.clear()
svc = None
n.bind(-1, 0)
check(last.closed and c.pcbs()[0] == 0, "the soft reset closes the last server")
n.vm_start()
check(c.binding() == (0, 0, 0, 0, 0), "the new VM has a fresh binding")
for i in range(6):
    c.end(i, 1)
idle()
check(c.pcbs() == (0, 0, 0), "no TCP PCB is left")

# All five sessions were taken at the reset. The new VM has each of them again,
# and its server queues and serves as before.
n.runtime_init()
zn.attach_volume(fs)
check(w.boot_read()["state"] == "ok", "the new VM loads the saved network")
svc = zn.start(object())
check(w.start() is True, "the station joins after the soft reset")
until(published_up, "the link comes up after the soft reset", 20000)
d = Owner(0, 4)
owners.append(d)
last = znet.http_listen(PORT)
for i in range(6):
    c.connect(i, PORT, False)
    c.send(i, get("/"))
    pump(20)
check(len(d.requests) == 5 and waiting([5]), "after the reset five are served again and one waits")
d.enter()
hello(d.requests[0])
until(lambda: len(d.requests) == 6, "and the waiting one is taken when a session is free")
d.enter()
for req in d.requests[1:]:
    hello(req)
run(500)
check(all(body(i) == b"Hello from Tufty" for i in range(6)), "with every reply")
for i in range(6):
    c.end(i, 0)
d.enter()
last.close()
pump()
idle()
check(c.pcbs() == (0, 0, 0), "and no TCP PCB is left again")
# The app's headers on the wire, after a call that was refused.
def part(req):
    check(type(raised(req.reply, 206, b"ab", headers=(("Content-Length", "9"),))) is ValueError,
          "a reserved header raises ValueError")
    req.reply(206, b"ab", headers=(("Content-Range", "bytes 0-1/3200"), ("ETag", '"e1"'),
                                   ("Accept-Ranges", "bytes")))


d.enter()
d.handler = part
last = znet.http_listen(PORT)
c.connect(0, PORT, False)
c.send(0, get("/"))
until(lambda: c.state(0)[1], "a partial reply is sent")
check(c.received(0) == b'HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 0-1/3200\r\nETag: "e1"\r\n'
      b"Accept-Ranges: bytes\r\nContent-Length: 2\r\nConnection: close\r\n\r\nab",
      "the headers arrive as given")
c.end(0, 0)
d.enter()
last.close()
pump()
idle()
check(c.pcbs() == (0, 0, 0), "and no TCP PCB is left after it")
rt = n.runtime()
check(rt[3] == 0, "every lwIP call held the port lock")
check(rt[4] == 0, "no wire frame was dropped")

print("http transport: ok (%d checks)" % count)

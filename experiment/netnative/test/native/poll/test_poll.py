# SPDX-License-Identifier: Apache-2.0
# N58: the poll ioctl and the poller (firmware/runtime/znet_poll.c, module
# _znet_poll) on the unix port, over the socket objects of N57
# (znet_socket.c) and the model of the service in ../socket/usermod/zstest.c.
# Prints "case_<name>: ok" for each case and "poll: ok" last. A failing case
# prints "FAIL <name>" and the reason, then exits.
#
# What this proves: the bridge from the service's readiness bits to the
# object-valued results of the poller, its masks, zero-time passes, error and
# hangup flags, the rejection of blocking waits and the handling of stale
# handles, against a model written from znet_socket.h ("poll() answers what a
# call would do now"). It also runs the vendor select.poll over the same
# sockets and requires the same answers, because the stock poller reaches the
# same ioctl. What it does not prove: that the transport rows (N27, N30 to
# N33, N54) set those bits the way the model does, a real lwIP stack, the
# runtime's coalesced readiness signal (N45), the guest resolver that maps
# `select` to this module (N60), or the badge.
import gc
import io
import sys
import time

import _znet_poll as pl
import _znet_socket as sk
import _zstest as zs

try:
    import select as stock
except ImportError:
    stock = None

if sys.implementation._build != "zeniba-netpoll":
    raise SystemExit("wrong port: " + sys.implementation._build)

# The unix port uses the host's errno numbers: Linux.
EIO, EBADF, EAGAIN, ENOMEM, ENOENT, EINVAL = 5, 9, 11, 12, 2, 22
EOPNOTSUPP, ECONNABORTED, ECONNRESET, ETIMEDOUT, ECONNREFUSED, EINPROGRESS = 95, 103, 104, 110, 111, 115

# Service error codes, znet_socket.h.
E_AGAIN, E_BADF, E_CONNRESET, E_CONNREFUSED, E_TIMEDOUT, E_IO = 1, 7, 10, 11, 13, 20
# Indices of the socket stats().
S_OPENED, S_ACCEPTED, S_REFUSED, S_CLOSED, S_FINALISED, S_BAD = range(6)

IN, OUT, ERR, HUP, NVAL = pl.POLLIN, pl.POLLOUT, pl.POLLERR, pl.POLLHUP, pl.POLLNVAL
BOTH = IN | OUT

CASE = ["start"]
PEER = b"\x0a\x00\x00\x09"
AGREED = [0]  # answers the stock poller was compared on


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail("%s: %s" % (CASE[0], what))


def eq(a, b, what):
    if a != b:
        raise Fail("%s: %s: %r != %r" % (CASE[0], what, a, b))


def raises(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return
    except Exception as e:  # noqa: BLE001
        raise Fail("%s: %r instead of %s" % (CASE[0], e, exc.__name__))
    raise Fail("%s: no %s" % (CASE[0], exc.__name__))


def raises_errno(code, fn, *args):
    try:
        fn(*args)
    except OSError as e:
        if e.args[0] != code:
            raise Fail("%s: errno %r instead of %d" % (CASE[0], e.args[0], code))
        return
    except Exception as e:  # noqa: BLE001
        raise Fail("%s: %r instead of OSError(%d)" % (CASE[0], e, code))
    raise Fail("%s: no OSError(%d)" % (CASE[0], code))


def scrub():
    # Overwrites the stack the collector scans conservatively.
    def deep(n):
        pad = [0] * 8
        if n:
            return deep(n - 1) + len(pad)
        return 0

    deep(40)


def fresh():
    scrub()
    gc.collect()
    zs.reset()
    zs.service(True)
    zs.instance(0, 1)


def connected(ip="10.0.0.9", port=80):
    s = sk.socket()
    raises_errno(EINPROGRESS, s.connect, (ip, port))
    zs.connect_result(s.resource[0], 0)
    return s, s.resource[0]


def dgram(port=None):
    d = sk.socket(sk.AF_INET, sk.SOCK_DGRAM)
    if port is not None:
        d.bind(("", port))
    return d


def listener(port, backlog=4):
    s = sk.socket()
    s.bind(("", port))
    s.listen(backlog)
    return s


def balanced():
    a = zs.admission()
    eq(a[0], a[1], "admitted == released")
    eq(a[2], 0, "no admission entry left")
    eq(zs.live(), 0, "no resource left")


class Hook(io.IOBase):
    """A stream whose poll answer is guest code, as an io.IOBase subclass has."""

    def __init__(self, fn):
        self.fn = fn

    def ioctl(self, req, arg):
        if req == 3:  # MP_STREAM_POLL
            return self.fn(self, arg)
        return 0


def ours(items):
    """The answer of a new poller for [(obj, mask), ...], as [(obj, flags)].
    The vendor poller over the same objects must answer the same."""
    p = pl.poll()
    for obj, mask in items:
        p.register(obj, mask)
    got = p.poll(0)
    if stock is not None:
        q = stock.poll()
        for obj, mask in items:
            q.register(obj, mask)
        want = q.poll(0)
        a = sorted((id(o), f) for o, f in got)
        b = sorted((id(o), f) for o, f in want)
        eq(a, b, "vendor poller answers differently")
        AGREED[0] += len(items)
    return got


def flags(obj, mask=BOTH):
    """The flags of one object at mask, 0 when it is not in the answer."""
    got = ours([(obj, mask)])
    if not got:
        return 0
    check(got[0][0] is obj, "result names the registered object")
    return got[0][1]


def pairs(p):
    return [(o, f) for o, f in p.poll(0)]


def same(got, want, what):
    eq(len(got), len(want), what + " (count)")
    for (o, f), (wo, wf) in zip(got, want):
        check(o is wo, what + " (object)")
        eq(f, wf, what + " (flags)")


# ---- cases ---------------------------------------------------------------


def case_module():
    eq((IN, OUT, ERR, HUP, NVAL), (1, 4, 8, 16, 32), "constants")
    if stock is not None:
        eq((IN, OUT, ERR, HUP), (stock.POLLIN, stock.POLLOUT, stock.POLLERR, stock.POLLHUP), "vendor values")
    p = pl.poll()
    for name in ("register", "unregister", "modify", "poll"):
        check(hasattr(p, name), "method " + name)
    check(not hasattr(p, "ipoll"), "ipoll is not provided")
    check(not hasattr(pl, "select"), "select.select is not provided")
    check(pl.poll() is not p, "a new poller each call")
    fresh()
    eq(p.poll(0), [], "empty poller")
    eq(zs.calls("poll"), 0, "an empty pass asks nobody")
    eq(zs.poll_stats(), (1, 0), "counters")


def case_object_results():
    fresh()
    l = listener(80)
    c, ci = connected()
    d = dgram(7000)
    p = pl.poll()
    p.register(l, IN)
    p.register(c, IN)
    p.register(d, IN)
    eq(p.poll(0), [], "nothing is ready")
    zs.peer_connect(80, PEER, 5)
    zs.peer_send(ci, b"hi")
    r = p.poll(0)
    check(type(r) is list, "a list")
    check(r is not p.poll(0), "a new list for each pass")
    same(r, [(l, IN), (c, IN)], "ready in registration order")
    for item in r:
        check(type(item) is tuple and len(item) == 2, "a pair")
        check(type(item[1]) is int, "flags are an int")
    # The design example: the registered object is item[0].
    taken = []
    for item in p.poll(0):
        if item[0] is l and item[1] & pl.POLLIN:
            taken.append(l.accept())
    eq(len(taken), 1, "one accept")
    conn, addr = taken[0]
    eq(addr, ("10.0.0.9", 5), "peer")
    same(pairs(p), [(c, IN)], "the listener is quiet once accepted")
    # An accepted stream is an ordinary object to register.
    p.register(conn, OUT)
    same(pairs(p), [(c, IN), (conn, OUT)], "accepted stream is writable")
    eq(c.recv(8), b"hi", "data was not taken by the pass")
    check(zs.inject(7000, PEER, 9, b"x"), "datagram queued")
    same(pairs(p), [(d, IN), (conn, OUT)], "datagram readable")
    check(p.poll(0)[0][0] is d, "the same object comes back")


def case_zero_time():
    fresh()
    c, ci = connected()
    l = listener(81)
    d = dgram(7001)
    p = pl.poll()
    eq(p.poll(0), [], "empty poller")
    eq(zs.calls("poll"), 0, "an empty pass asks nobody")
    p.register(c, IN)
    p.register(l, IN)
    p.register(d, IN)
    before = zs.calls("poll")
    t0 = time.ticks_ms()
    for _ in range(200):
        eq(p.poll(0), [], "idle pass")
    elapsed = time.ticks_diff(time.ticks_ms(), t0)
    eq(zs.calls("poll") - before, 600, "one service call per object per pass")
    check(elapsed < 5000, "200 passes took %d ms" % elapsed)
    eq(zs.poll_stats(), (201, 0), "passes counted")
    # A pass has no side effect: nothing was taken, sent, accepted or cleared.
    zs.peer_send(ci, b"abc")
    zs.peer_fin(ci)
    zs.peer_connect(81, PEER, 7)
    for _ in range(50):
        eq(len(p.poll(0)), 2, "ready sockets")
    for op in ("recv", "send", "accept", "take_error", "recvfrom", "sendto", "close"):
        eq(zs.calls(op), 0, "no " + op)
    eq(c.recv(10), b"abc", "queued data intact")
    eq(c.recv(10), b"", "EOF intact")
    conn, _ = l.accept()
    conn.close()


def case_blocking_waits():
    fresh()
    c, ci = connected()
    p = pl.poll()
    p.register(c)
    zs.peer_send(ci, b"x")
    base = zs.poll_stats()
    waits = ((), (None,), (1,), (100,), (-1,), (True,), (1000000,))
    for args in waits:
        raises_errno(EOPNOTSUPP, p.poll, *args)
    eq(zs.poll_stats(), (base[0], base[1] + len(waits)), "refusals counted, no pass made")
    eq(zs.calls("poll"), 0, "no object was asked")
    q = pl.poll()
    raises_errno(EOPNOTSUPP, q.poll, 10)
    raises_errno(EOPNOTSUPP, q.poll)
    # A wrong type is a TypeError, not a refusal.
    n = zs.poll_stats()[1]
    raises(TypeError, p.poll, "0")
    raises(TypeError, p.poll, 0, 0)
    eq(zs.poll_stats()[1], n + 0, "only waits are counted as refused")
    # After a refusal the poller works.
    same(pairs(p), [(c, BOTH)], "poll(0) after refusals")
    eq(zs.poll_stats()[0], base[0] + 1, "one pass")


def case_masks():
    fresh()
    c, ci = connected()
    zs.peer_send(ci, b"x")  # readable and writable
    p = pl.poll()
    p.register(c)
    same(pairs(p), [(c, BOTH)], "default mask is POLLIN | POLLOUT")
    p.register(c, IN)
    same(pairs(p), [(c, IN)], "IN only")
    p.modify(c, OUT)
    same(pairs(p), [(c, OUT)], "OUT only")
    p.modify(c, 0)
    same(pairs(p), [], "mask 0 asks for nothing")
    p.modify(c, BOTH | 0x40 | 0x80)
    same(pairs(p), [(c, BOTH)], "unknown bits are dropped")
    p.register(c, -1)
    same(pairs(p), [(c, BOTH)], "all bits")
    p.register(c, 0xFFFF)
    same(pairs(p), [(c, BOTH)], "all bits, large")
    # Error and hangup are reported whether asked for or not.
    zs.peer_reset(ci, E_CONNRESET)
    p.modify(c, 0)
    same(pairs(p), [(c, ERR | HUP)], "ERR and HUP with mask 0")
    p.modify(c, OUT)
    same(pairs(p), [(c, ERR | HUP)], "OUT is not set on a failed stream")
    p.modify(c, IN)
    same(pairs(p), [(c, IN | ERR | HUP)], "IN asked")
    p.modify(c, ERR | HUP)
    same(pairs(p), [(c, ERR | HUP)], "ERR | HUP asked: IN is not reported")
    c.close()
    # Place, replacement, removal.
    fresh()
    a, ai = connected()
    b, bi = connected()
    e, ei = connected()
    for i in (ai, bi, ei):
        zs.peer_send(i, b"x")
    p = pl.poll()
    p.register(a, IN)
    p.register(b, OUT)
    p.register(e, IN)
    same(pairs(p), [(a, IN), (b, OUT), (e, IN)], "registration order")
    p.register(a, BOTH)
    same(pairs(p), [(a, BOTH), (b, OUT), (e, IN)], "re-register replaces the mask and keeps the place")
    p.unregister(b)
    same(pairs(p), [(a, BOTH), (e, IN)], "unregister keeps the masks of the others")
    p.unregister(b)
    p.modify(e, OUT)
    same(pairs(p), [(a, BOTH), (e, OUT)], "mask after a removal")
    raises_errno(ENOENT, p.modify, b, IN)
    p.register(b, IN)
    same(pairs(p), [(a, BOTH), (e, OUT), (b, IN)], "re-registered goes last")
    raises(OSError, p.register, 5)
    raises(OSError, p.register, object())
    raises(TypeError, p.modify, a, "x")
    eq(len(pairs(p)), 3, "failed registrations changed nothing")
    # Capacity.
    q = pl.poll()
    objs = [io.BytesIO() for _ in range(32)]
    for o in objs:
        q.register(o, IN)
    q.register(objs[0], OUT)
    raises_errno(ENOMEM, q.register, io.BytesIO())
    q.unregister(objs[5])
    q.register(io.BytesIO(), IN)
    raises_errno(ENOMEM, q.register, io.BytesIO())


def case_states():
    fresh()
    # A new stream has nothing.
    s = sk.socket()
    eq(flags(s), 0, "new stream")
    eq(flags(s, OUT), 0, "new stream is not writable")
    # A listener.
    l = listener(82)
    eq(flags(l), 0, "empty listener")
    zs.peer_connect(82, PEER, 3)
    eq(flags(l), IN, "queued connection, and never OUT")
    eq(flags(l, OUT), 0, "listener is not writable")
    conn, _ = l.accept()
    eq(flags(l), 0, "level drops once accepted")
    eq(flags(conn), OUT, "accepted stream is writable")
    conn.close()
    # A connecting stream, then up.
    t = sk.socket()
    raises_errno(EINPROGRESS, t.connect, ("10.0.0.9", 80))
    ti = t.resource[0]
    eq(flags(t), 0, "connecting")
    zs.peer_send(ti, b"early")  # data cannot make a connecting socket readable
    eq(flags(t, OUT), 0, "connecting is not writable")
    zs.connect_result(ti, 0)
    eq(flags(t, OUT), OUT, "connect completed")
    eq(flags(t), BOTH, "connect completed, data queued")
    t.recv(10)
    # A refused connect: ERR | HUP, even for a mask that asks for IN only.
    f = sk.socket()
    raises_errno(EINPROGRESS, f.connect, ("10.0.0.9", 81))
    fi = f.resource[0]
    zs.connect_result(fi, E_CONNREFUSED)
    eq(flags(f, IN), ERR | HUP, "failed connect, IN asked")
    eq(flags(f, OUT), ERR | HUP, "failed connect, OUT asked")
    eq(f.getsockopt(sk.SOL_SOCKET, sk.SO_ERROR), ECONNREFUSED, "SO_ERROR")
    eq(flags(f), 0, "quiet once SO_ERROR was read")
    # A connected stream: data, EOF, repeated.
    c, ci = connected()
    eq(flags(c), OUT, "connected")
    zs.peer_send(ci, b"abc")
    eq(flags(c), BOTH, "data")
    eq(flags(c, IN), IN, "data, IN asked")
    zs.peer_fin(ci)
    eq(flags(c), BOTH, "data and EOF")
    eq(c.recv(10), b"abc", "data")
    eq(flags(c), BOTH, "EOF is readable, not a hangup")
    eq(c.recv(10), b"", "EOF")
    eq(flags(c), BOTH, "EOF is a level")
    eq(c.recv(10), b"", "EOF again")
    # The window.
    w, wi = connected()
    zs.set_window(wi, 0)
    eq(flags(w), 0, "window 0")
    zs.set_window(wi, 5)
    eq(flags(w), OUT, "window opened")
    eq(w.send(b"12345"), 5, "sent")
    eq(flags(w), 0, "window used up")
    eq(zs.peer_read(wi), b"12345", "peer took it")
    eq(flags(w), OUT, "window returned")
    # A datagram socket.
    d = dgram(7002)
    eq(flags(d), OUT, "datagram socket writable")
    eq(flags(d, IN), 0, "datagram socket, IN asked, empty")
    check(zs.inject(7002, PEER, 9, b"x"), "queued")
    eq(flags(d), BOTH, "datagram")
    check(zs.inject(7002, PEER, 9, b""), "empty datagram queued")
    eq(d.recv(8), b"x", "first")
    eq(flags(d, IN), IN, "an empty datagram is data")
    eq(d.recv(8), b"", "empty")
    eq(flags(d, IN), 0, "drained")
    zs.set_link(False)
    eq(flags(d, OUT), 0, "no link, not writable")
    zs.set_link(True)
    eq(flags(d, OUT), OUT, "link back")
    eq(AGREED[0] > 25, True, "the vendor poller was compared")


def case_error_and_hangup():
    fresh()
    # A reset with data queued: readable first, error and hangup beside it.
    c, ci = connected()
    zs.peer_send(ci, b"tail")
    zs.peer_reset(ci, E_CONNRESET)
    eq(flags(c), IN | ERR | HUP, "reset with data")
    eq(flags(c, OUT), ERR | HUP, "reset, OUT asked")
    eq(c.recv(10), b"tail", "queued bytes come before the error")
    eq(flags(c, IN), IN | ERR | HUP, "the error is still to be read")
    raises_errno(ECONNRESET, c.recv, 10)
    # SO_ERROR clears the pending error and leaves the hangup.
    eq(c.getsockopt(sk.SOL_SOCKET, sk.SO_ERROR), ECONNRESET, "SO_ERROR")
    eq(flags(c, 0), HUP, "ERR cleared, HUP stays")
    eq(flags(c), IN | HUP, "IN stays while a read reports the error")
    # A timeout, the same way.
    t, ti = connected()
    zs.peer_reset(ti, E_TIMEDOUT)
    eq(flags(t, 0), ERR | HUP, "timeout")
    # The interface ended: stream and datagram socket.
    s, si = connected()
    d = dgram(7003)
    l = listener(83)
    zs.interface_change()
    eq(flags(s), IN | ERR | HUP, "stream of the old interface")
    eq(flags(s, OUT), ERR | HUP, "never writable")
    eq(flags(d), IN | ERR, "datagram socket of the old interface, no OUT")
    eq(flags(l, IN), IN | ERR | HUP, "listener of the old interface")
    # IN means a read does not raise EAGAIN.
    for sock in (s, d, l):
        try:
            sock.accept() if sock is l else sock.recv(8)
        except OSError as e:
            check(e.args[0] == ECONNABORTED, "ended resource reads ECONNABORTED, not %r" % (e.args,))
        else:
            raise Fail("%s: an ended resource read" % CASE[0])
    # Closing ends it all.
    for sock in (s, d, l, c, t):
        sock.close()
    balanced()


def case_no_idle_spin():
    fresh()
    N = 1000
    # Idle readers: nothing is taken, nothing is sent, nothing grows.
    c, ci = connected()
    p = pl.poll()
    p.register(c, IN)
    gc.collect()
    free0 = gc.mem_free()
    for _ in range(N):
        if p.poll(0):
            raise Fail("%s: an idle socket was reported" % CASE[0])
    gc.collect()
    check(gc.mem_free() >= free0 - 1024, "memory grew over %d passes" % N)
    eq(zs.calls("poll"), N, "one service call per pass")
    eq(zs.calls("recv") + zs.calls("send"), 0, "no I/O")
    # Writable interest on sockets that cannot write: quiet, one call each.
    fresh()
    e, ei = connected()
    zs.interface_change()  # ends e only: the rest below belongs to the new epoch
    s = sk.socket()
    l = listener(84)
    t = sk.socket()
    raises_errno(EINPROGRESS, t.connect, ("10.0.0.9", 80))
    f, fi = connected()
    zs.set_window(fi, 0)
    p = pl.poll()
    for sock in (s, l, t, f, e):
        p.register(sock, OUT)
    for _ in range(500):
        got = p.poll(0)
        # e ended with its interface: ERR | HUP, which is the end, not writable.
        if [(o is e, fl) for o, fl in got] != [(True, ERR | HUP)]:
            raise Fail("%s: %r" % (CASE[0], [fl for _, fl in got]))
    eq(zs.calls("poll"), 500 * 5, "one call per object per pass")
    eq(zs.calls("send") + zs.calls("sendto"), 0, "nothing was sent")
    # A full cycle: the writer sends only when the pass says it can.
    fresh()
    c, ci = connected()
    p = pl.poll()
    p.register(c, OUT)
    zs.set_window(ci, 3000)
    payload = bytes((i * 7) & 0xFF for i in range(10000))
    tail = payload
    received = b""
    sends = idle = turn = 0
    while tail:
        turn += 1
        check(turn < 200, "the writer did not finish")
        got = p.poll(0)
        if not got:
            idle += 1
            if idle % 3 == 0:
                received += zs.peer_read(ci)  # the peer drains, which opens the window
                zs.set_window(ci, 3000)
            continue
        eq(got[0][1], OUT, "writable")
        n = c.write(tail)
        check(n is not None and n > 0, "a writable socket took data")
        sends += 1
        tail = tail[n:]
    p.modify(c, IN)
    for _ in range(100):
        eq(p.poll(0), [], "nothing to send, nothing asked, nothing reported")
    received += zs.peer_read(ci)
    eq(received, payload, "bytes and order")
    check(idle >= 2, "the writer was held back")
    eq(zs.calls("send") > 0, True, "sent")
    c.close()


def case_stale_handles():
    fresh()
    a, ai = connected()
    b, bi = connected()
    p = pl.poll()
    p.register(a, IN)
    p.register(b, OUT)
    same(pairs(p), [(b, OUT)], "before")
    a.close()
    n = zs.calls("poll")
    same(pairs(p), [(a, NVAL), (b, OUT)], "closed is NVAL, the others still answer")
    eq(zs.calls("poll") - n, 1, "a closed socket is not asked")
    p.modify(a, 0)
    same(pairs(p), [(a, NVAL), (b, OUT)], "NVAL whatever the mask")
    p.unregister(a)
    same(pairs(p), [(b, OUT)], "unregistered")
    b.close()
    # An index the service reuses does not revive an object that still holds
    # the old identity: the service frees both silently, new sockets take the
    # same places with new sequence numbers.
    fresh()
    x, xi = connected()
    y, yi = connected()
    old = (x.resource, y.resource)
    p = pl.poll()
    p.register(x, BOTH)
    p.register(y, BOTH)
    zs.owner_stopped(0, 1)
    u = dgram(7005)
    v = dgram(7006)
    eq(sorted([u.resource[0], v.resource[0]]), sorted([old[0][0], old[1][0]]), "indexes reused")
    check(zs.inject(7005, PEER, 9, b"x"), "queued")
    p.register(u, IN)
    p.register(v, IN)
    same(pairs(p), [(x, NVAL), (y, NVAL), (u, IN)], "the old objects stay NVAL, the new ones answer for themselves")
    u.close()
    v.close()
    x.close()
    y.close()
    balanced()
    # The service lost them: owner stop and shutdown. The objects still say open.
    fresh()
    x, xi = connected()
    y = dgram(7004)
    p = pl.poll()
    p.register(x, BOTH)
    p.register(y, BOTH)
    zs.owner_stopped(0, 1)
    same(pairs(p), [(x, NVAL), (y, NVAL)], "owner stopped")
    check(x.resource is not None, "the object has not been told")
    x.close()
    y.close()
    eq(zs.live(), 0, "closing after the service freed them is quiet")
    fresh()
    z, zi = connected()
    p = pl.poll()
    p.register(z, BOTH)
    zs.shutdown()
    same(pairs(p), [(z, NVAL)], "shutdown")
    z.close()
    # The service says STALE for one socket: NVAL for that one only.
    fresh()
    a, ai = connected()
    b, bi = connected()
    p = pl.poll()
    p.register(a, OUT)
    p.register(b, OUT)
    zs.force("poll", -E_BADF)
    same(pairs(p), [(a, NVAL), (b, OUT)], "stale answer from the service")
    # No service bound at all.
    zs.service(False)
    same(pairs(p), [(a, NVAL), (b, NVAL)], "no service")
    zs.service(True)
    # Another instance and the system.
    p.modify(a, IN)
    zs.instance(1, 1)
    raises_errno(EBADF, p.poll, 0)
    zs.instance(0, 2)
    raises_errno(EBADF, p.poll, 0)
    zs.instance(None)
    same(pairs(p), [(b, OUT)], "system code may poll")
    zs.instance(0, 1)
    same(pairs(p), [(b, OUT)], "the owner again")
    a.close()
    b.close()


def case_service_defects():
    fresh()
    c, ci = connected()
    p = pl.poll()
    p.register(c, BOTH)
    bad = zs.stats()[S_BAD]
    for bits in (NVAL, 0x40, 0x02, 0xFFFFFFFF, 0x100):
        zs.force_ready(bits)
        raises_errno(EIO, p.poll, 0)
        bad += 1
        eq(zs.stats()[S_BAD], bad, "defect %#x counted" % bits)
    for code in (-E_AGAIN, -99, 5, -E_IO):
        zs.force("poll", code)
        raises_errno(EIO, p.poll, 0)
        bad += 1
        eq(zs.stats()[S_BAD], bad, "defect %d counted" % code)
    same(pairs(p), [(c, OUT)], "the next pass is normal")
    # A defect in one socket does not change what the others answer once it is gone.
    c.close()


def case_lifecycle():
    fresh()
    # The poller keeps its objects alive and closes none of them.
    def make():
        p = pl.poll()
        s = sk.socket()
        s.bind(("", 7100))
        p.register(s, IN)
        return p

    p = make()
    scrub()
    gc.collect()
    eq(zs.live(), 1, "the poller holds the socket")
    eq(zs.stats()[S_FINALISED], 0, "not finalised while registered")
    same(pairs(p), [], "quiet")
    del p
    scrub()
    gc.collect()
    eq(zs.live(), 0, "collected with its poller, the finaliser closed it")
    eq(zs.stats()[S_FINALISED], 1, "finalised")
    # Unregistering and dropping a poller leave the socket open.
    fresh()
    c, ci = connected()
    p = pl.poll()
    p.register(c, BOTH)
    p.unregister(c)
    del p
    scrub()
    gc.collect()
    eq(zs.live(), 1, "the socket stays")
    zs.peer_send(ci, b"k")
    eq(c.recv(4), b"k", "still usable")
    # Two pollers, two masks.
    p, q = pl.poll(), pl.poll()
    p.register(c, IN)
    q.register(c, OUT)
    zs.peer_send(ci, b"k")
    same(pairs(p), [(c, IN)], "first poller")
    same(pairs(q), [(c, OUT)], "second poller")
    # An accepted stream is independent of its listener.
    l = listener(7101)
    zs.peer_connect(7101, PEER, 4)
    conn, _ = l.accept()
    r = pl.poll()
    r.register(conn, OUT)
    r.register(l, IN)
    l.close()
    same(pairs(r), [(conn, OUT), (l, NVAL)], "the child stays, the listener is NVAL")
    conn.close()
    c.close()
    balanced()


def case_reentrancy():
    fresh()
    EBUSY = 16
    c, ci = connected()
    zs.peer_send(ci, b"x")
    d = dgram(7010)
    p = pl.poll()
    seen = []
    armed = [True]

    def probe(h, arg):
        # The object's own ioctl calls back into the poller that asks it.
        if armed[0]:
            armed[0] = False
            for name, call in (
                ("register", lambda: p.register(d, IN)),
                ("unregister", lambda: p.unregister(c)),
                ("modify", lambda: p.modify(c, 0)),
                ("poll", lambda: p.poll(0)),
            ):
                try:
                    call()
                except OSError as e:
                    seen.append((name, e.args[0]))
                else:
                    seen.append((name, 0))
        return IN

    h = Hook(probe)
    p.register(c, IN)
    p.register(h, IN)
    before = zs.poll_stats()[0]
    same(pairs(p), [(c, IN), (h, IN)], "the pass answers for what it started with")
    eq(seen, [("register", EBUSY), ("unregister", EBUSY), ("modify", EBUSY), ("poll", EBUSY)], "every call refused")
    eq(zs.poll_stats()[0], before + 1, "only the outer pass counted")
    # Nothing changed, and nothing stays busy: the poller takes calls again.
    same(pairs(p), [(c, IN), (h, IN)], "unchanged")
    p.modify(c, 0)
    p.register(d, IN)
    same(pairs(p), [(h, IN)], "a modify made after the pass holds")
    p.unregister(c)
    p.unregister(d)
    # An exception from the object leaves the poller usable.
    def boom(h, arg):
        raise ValueError("guest")

    b = Hook(boom)
    p.register(b, IN)
    raises(ValueError, p.poll, 0)
    p.unregister(b)
    same(pairs(p), [(h, IN)], "usable after an exception")
    # An error code from a Python ioctl is an exception too.
    def bad_errno(h, arg):
        raise OSError(EIO)

    e = Hook(bad_errno)
    p.register(e, IN)
    raises_errno(EIO, p.poll, 0)
    p.unregister(e)
    p.register(d, IN)
    same(pairs(p), [(h, IN)], "usable after an OSError")
    # Another poller from inside a pass is a separate pass.
    q = pl.poll()
    q.register(c, IN)
    inner = []

    def other(h, arg):
        inner.append(pairs(q))
        return IN

    o = Hook(other)
    p.register(o, IN)
    same(pairs(p), [(h, IN), (o, IN)], "outer pass")
    same(inner[0], [(c, IN)], "inner pass of another poller")
    c.close()
    d.close()


CASES = [
    ("module", case_module),
    ("object_results", case_object_results),
    ("zero_time", case_zero_time),
    ("blocking_waits", case_blocking_waits),
    ("masks", case_masks),
    ("states", case_states),
    ("error_and_hangup", case_error_and_hangup),
    ("no_idle_spin", case_no_idle_spin),
    ("stale_handles", case_stale_handles),
    ("service_defects", case_service_defects),
    ("lifecycle", case_lifecycle),
    ("reentrancy", case_reentrancy),
]

for name, fn in CASES:
    CASE[0] = name
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        print("FAIL %s" % name)
        print(e if isinstance(e, Fail) else "%s: %r" % (type(e).__name__, e))
        raise SystemExit(1)
    print("case_%s: ok" % name)
print("vendor poller compared on %d answers" % AGREED[0])
print("poll: ok")

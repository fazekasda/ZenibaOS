# SPDX-License-Identifier: Apache-2.0
# N57: the socket objects (firmware/runtime/znet_socket.c, module
# _znet_socket) on the unix port. _zstest plays the runtime (the bound
# instance) and a model of the service behind the sockets: the transport
# contracts of udp.h, tcp_listen.h, multicast.h (N53) and admission.rs (N56).
# Prints "case_<name>: ok" for each case and "socket: ok" last. A failing case
# prints "FAIL <name>" and the reason, then exits.
#
# What this proves: the object layer's behaviour against that model, with
# synthetic addresses only. What it does not prove: the transport rows' own
# code, a real lwIP stack and the badge. The model is checked against what the
# headers promise, not against their code.
import gc
import sys

import _znet_socket as sk
import _zstest as zs

if sys.implementation._build != "zeniba-netsocket":
    raise SystemExit("wrong port: " + sys.implementation._build)

# The unix port uses the host's errno numbers: Linux.
EIO, EBADF, EAGAIN, ENOMEM, ENODEV, EINVAL, EPIPE = 5, 9, 11, 12, 19, 22, 32
EOPNOTSUPP, EAFNOSUPPORT, EADDRINUSE, ECONNABORTED, ECONNRESET = 95, 97, 98, 103, 104
EISCONN, ENOTCONN, ETIMEDOUT, ECONNREFUSED, EHOSTUNREACH, EALREADY, EINPROGRESS = 106, 107, 110, 111, 113, 114, 115

# Service error codes, znet_socket.h.
(E_AGAIN, E_INPROGRESS, E_ALREADY, E_ISCONN, E_NOTCONN, E_INVAL, E_BADF, E_ADDRINUSE, E_NOMEM, E_CONNRESET,
 E_CONNREFUSED, E_CONNABORTED, E_TIMEDOUT, E_PIPE, E_MSGSIZE, E_NETDOWN, E_HOSTUNREACH, E_OPNOTSUPP,
 E_ADDRNOTAVAIL, E_IO) = range(1, 21)

# Indices of stats().
S_OPENED, S_ACCEPTED, S_REFUSED, S_CLOSED, S_FINALISED, S_BAD = range(6)
# Indices of info().
I_KIND, I_STATE, I_BACKLOG, I_REUSE, I_BCAST, I_TTL, I_PORT, I_OPTIN, I_ADMITTED = range(9)
ST_NEW, ST_LISTEN, ST_CONNECTING, ST_CONNECTED, ST_ENDED = range(5)

CASE = ["start"]
PEER = b"\x0a\x00\x00\x09"
MDNS = bytes([224, 0, 0, 251])
G2 = bytes([239, 1, 2, 3])
ANY = b"\x00\x00\x00\x00"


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
    # Sockets a case left open are collected, and finalised, before the model
    # is cleared, so no finaliser runs against a later case.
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


def mreq(group, iface=ANY):
    return bytes(group) + bytes(iface)


def balanced():
    """Every admission entry was released once and nothing is left."""
    a = zs.admission()
    eq(a[0], a[1], "admitted == released")
    eq(a[2], 0, "no admission entry left")
    eq(zs.live(), 0, "no resource left")


# ---- cases ---------------------------------------------------------------


def case_constructor():
    fresh()
    s = sk.socket()
    eq(s.getsockopt(sk.SOL_SOCKET, sk.SO_TYPE), sk.SOCK_STREAM, "default type")
    eq((sk.AF_INET, sk.SOCK_STREAM, sk.SOCK_DGRAM), (2, 1, 2), "constants")
    d = sk.socket(sk.AF_INET, sk.SOCK_DGRAM)
    eq(d.getsockopt(sk.SOL_SOCKET, sk.SO_TYPE), sk.SOCK_DGRAM, "datagram type")
    sk.socket(2, 1, sk.IPPROTO_TCP)
    sk.socket(2, 2, sk.IPPROTO_UDP)
    raises_errno(EINVAL, sk.socket, 2, 1, sk.IPPROTO_UDP)
    raises_errno(EINVAL, sk.socket, 2, 2, sk.IPPROTO_TCP)
    raises_errno(EAFNOSUPPORT, sk.socket, sk.AF_INET6)
    raises_errno(EOPNOTSUPP, sk.socket, 2, sk.SOCK_RAW)
    raises(TypeError, sk.socket, 2, 1, 0, 0)
    raises(TypeError, lambda: sk.socket(af=2))
    # System code has no owner.
    zs.instance(None)
    raises(ValueError, sk.socket)
    zs.instance(0, 1)
    # No service.
    zs.service(False)
    raises_errno(ENODEV, sk.socket)
    zs.service(True)
    # A full table: nothing is half created.
    fresh()
    socks = [sk.socket() for _ in range(8)]
    raises_errno(ENOMEM, sk.socket)
    eq(zs.live(), 8, "live after refusal")
    eq(zs.stats()[S_REFUSED], 1, "refused")
    socks[0].close()
    socks[0] = sk.socket()
    eq(zs.stats()[S_OPENED], 9, "opened")


def case_nonblocking_modes():
    fresh()
    s = sk.socket()
    raises_errno(EOPNOTSUPP, s.setblocking, True)
    raises_errno(EOPNOTSUPP, s.setblocking, 1)
    s.setblocking(False)
    s.setblocking(0)
    s.settimeout(0)
    eq(s.gettimeout(), 0, "gettimeout")
    raises_errno(EOPNOTSUPP, s.settimeout, None)
    raises_errno(EOPNOTSUPP, s.settimeout, 5)
    raises(ValueError, s.settimeout, -1)
    # Nothing waits: a call that cannot proceed answers at once.
    raises_errno(ENOTCONN, s.recv, 1)


def case_addresses():
    fresh()
    s = sk.socket()
    s.bind(("", 0))
    host, port = s.getsockname()
    eq(host, "0.0.0.0", "wildcard host")
    check(port >= 49152, "ephemeral port %d" % port)
    t = sk.socket()
    t.bind(("10.0.0.2", 80))
    eq(t.getsockname(), ("10.0.0.2", 80), "bound name")
    u = sk.socket()
    raises_errno(EADDRINUSE, u.bind, ("", 80))
    raises_errno(EINVAL, u.bind, ("1.2.3.4", 81))
    u.bind(("", 81))
    v = sk.socket()
    for bad in ("1.2.3", "1.2.3.4.5", "256.1.1.1", "a.b.c.d", "example.com", "1..2.3", "1.2.3.", "1234.1.1.1",
                " 1.2.3.4", "1.2.3.4 ", "-1.2.3.4", "0x1.2.3.4"):
        raises(ValueError, v.bind, (bad, 1))
    raises(ValueError, v.bind, ("1.2.3.4", -1))
    raises(ValueError, v.bind, ("1.2.3.4", 65536))
    raises(ValueError, v.bind, (1, 2, 3))
    raises(TypeError, v.bind, "10.0.0.2")
    raises(TypeError, v.bind, (1, 80))
    eq(zs.calls("bind"), 5, "the service saw only the accepted forms")
    # A refused bind leaves the socket usable.
    v.bind(("", 65535))
    eq(v.getsockname()[1], 65535, "highest port")
    w = sk.socket()
    eq(w.getsockname(), ("0.0.0.0", 0), "unbound name")


def case_listen_accept():
    fresh()
    l = sk.socket()
    l.bind(("", 8080))
    l.listen(2)
    eq(zs.info(l.resource[0])[I_BACKLOG], 2, "backlog")
    raises_errno(EAGAIN, l.accept)
    check(zs.peer_connect(8080, PEER, 5000), "first queued")
    check(zs.peer_connect(8080, PEER, 5001), "second queued")
    check(not zs.peer_connect(8080, PEER, 5002), "third waits in the peer")
    c, addr = l.accept()
    eq(addr, ("10.0.0.9", 5000), "peer address")
    eq(c.getpeername(), addr, "child peer name")
    eq(c.getsockopt(sk.SOL_SOCKET, sk.SO_TYPE), sk.SOCK_STREAM, "child type")
    check(c.resource != l.resource and c.resource[0] != l.resource[0], "child has its own resource")
    check(zs.info(c.resource[0])[I_ADMITTED], "child admitted")
    # The child does not depend on its listener; the queued connection does.
    l.close()
    eq(zs.admission()[3], 1, "the queued connection was aborted")
    zs.peer_send(c.resource[0], b"hi")
    eq(c.recv(10), b"hi", "child works after its listener closed")
    eq(c.send(b"ok"), 2, "child sends")
    c.close()
    balanced()
    eq(zs.stats()[S_OPENED], 2, "opened")
    eq(zs.stats()[S_ACCEPTED], 1, "accepted")
    eq(zs.stats()[S_CLOSED], 2, "closed")
    # The backlog is clamped to 1 .. 4.
    for ask, want in ((None, 1), (0, 1), (-5, 1), (3, 3), (4, 4), (99, 4)):
        s = sk.socket()
        s.bind(("", 0))
        if ask is None:
            s.listen()
        else:
            s.listen(ask)
        eq(zs.info(s.resource[0])[I_BACKLOG], want, "backlog %r" % ask)
    d = dgram()
    raises_errno(EOPNOTSUPP, d.accept)
    raises_errno(EOPNOTSUPP, d.listen, 1)
    raises_errno(EINVAL, sk.socket().accept)


def case_foreign_instance():
    fresh()
    s = sk.socket()
    s.bind(("", 7000))
    l = listener(7001)
    zs.instance(1, 1)
    for fn in (lambda: s.bind(("", 1)), lambda: s.recv(1), lambda: s.send(b"x"), lambda: s.getsockname(),
               lambda: s.setsockopt(sk.SOL_SOCKET, sk.SO_REUSEADDR, 1), lambda: s.close(), lambda: l.accept()):
        raises_errno(EBADF, fn)
    check(not s.closed, "still open")
    eq(zs.live(), 2, "nothing was freed")
    # The same slot, another generation, is another instance.
    zs.instance(0, 2)
    raises_errno(EBADF, s.getsockname)
    # System code may use and close what an instance made.
    zs.instance(None)
    eq(s.getsockname(), ("0.0.0.0", 7000), "system code reads")
    zs.instance(0, 1)
    # The accepted stream belongs to the listener's instance.
    zs.peer_connect(7001, PEER, 1)
    c, _ = l.accept()
    eq(zs.live(0, 1), 3, "the child is the instance's")
    zs.instance(1, 1)
    raises_errno(EBADF, c.recv, 1)
    zs.instance(0, 1)
    s.close()
    l.close()
    c.close()
    balanced()


def case_admission_fifth_peer():
    fresh()
    l = listener(80)
    kids = []
    for i in range(4):
        check(zs.peer_connect(80, PEER, 6000 + i), "queued %d" % i)
        kids.append(l.accept()[0])
    a = zs.admission()
    eq((a[0], a[1], a[2]), (4, 0, 4), "four durable peers")
    # The fifth is refused, aborted and consumed. Nothing is evicted.
    check(zs.peer_connect(80, PEER, 6004), "fifth queued")
    raises_errno(ENOMEM, l.accept)
    eq(zs.stats()[S_REFUSED], 1, "refused")
    eq(zs.admission()[3], 1, "refused connection aborted")
    raises_errno(EAGAIN, l.accept)
    for i, k in enumerate(kids):
        zs.peer_send(k.resource[0], b"x")
        eq(k.recv(1), b"x", "peer %d still receives" % i)
        eq(k.send(b"y"), 1, "peer %d still sends" % i)
    # An outbound connect is refused the same way and leaves the socket new.
    o = sk.socket()
    raises_errno(ENOMEM, o.connect, ("10.0.0.9", 80))
    eq(zs.info(o.resource[0])[I_STATE], ST_NEW, "refused connect leaves the socket new")
    check(not zs.info(o.resource[0])[I_ADMITTED], "no entry")
    # Closing one gives its place back.
    kids[0].close()
    zs.peer_connect(80, PEER, 6005)
    kids[0] = l.accept()[0]
    # The per-owner cap holds while another owner still has room.
    for k in kids:
        k.close()
    zs.set_caps(4, 2)
    for i in range(3):
        zs.peer_connect(80, PEER, 6100 + i)
    kids = [l.accept()[0], l.accept()[0]]
    raises_errno(ENOMEM, l.accept)
    zs.instance(1, 1)
    l2 = listener(81)
    zs.peer_connect(81, PEER, 6200)
    kids.append(l2.accept()[0])
    eq(zs.admission()[2], 3, "three entries across two owners")
    kids.pop().close()
    l2.close()
    zs.instance(0, 1)
    for k in kids:
        k.close()
    l.close()
    o.close()
    balanced()


def case_partial_write():
    fresh()
    c, idx = connected()
    zs.set_window(idx, 5)
    eq(c.send(b"0123456789"), 5, "short send")
    raises_errno(EAGAIN, c.send, b"x")
    eq(c.write(b"abc"), None, "write blocked")
    eq(zs.peer_read(idx), b"01234", "what went out")
    eq(c.write(b"0123456789"), 5, "write stops at the first block")
    eq(zs.peer_read(idx), b"01234", "write bytes")
    zs.set_window(idx, 1 << 20)
    eq(c.send(b"x" * 5000), 2048, "send moves one step")
    zs.peer_read(idx)
    eq(c.write(b"y" * 5000), 5000, "write repeats the step")
    zs.peer_read(idx)
    eq(c.send(b""), 0, "empty send")
    eq(c.write(b"abcdef", 3), 3, "write with a length")
    eq(zs.peer_read(idx), b"abc", "length bytes")
    eq(c.write(memoryview(b"0123456789")[2:6]), 4, "memoryview")
    eq(zs.peer_read(idx), b"2345", "memoryview bytes")
    # A service that takes nothing from a nonempty buffer has not progressed.
    zs.force("send", 0)
    raises_errno(EAGAIN, c.send, b"abc")
    zs.force("send", 0)
    eq(c.write(b"abc"), None, "zero taken is not progress")
    eq(zs.stats()[S_BAD], 0, "not a service defect")
    c.close()


def case_recv_and_eof():
    fresh()
    c, idx = connected()
    zs.peer_send(idx, b"0123456789")
    eq(c.recv(4), b"0123", "recv part")
    eq(c.recv(100), b"456789", "recv rest")
    raises_errno(EAGAIN, c.recv, 10)
    buf = bytearray(8)
    eq(c.readinto(buf), None, "readinto blocked")
    zs.peer_send(idx, b"abc")
    eq(c.readinto(buf), 3, "readinto")
    eq(bytes(buf[:3]), b"abc", "readinto bytes")
    zs.peer_send(idx, b"defgh")
    eq(c.readinto(buf, 2), 2, "readinto with a length")
    eq(c.recv(10), b"fgh", "the rest stays")
    # Bytes queued before the FIN come first; EOF repeats.
    zs.peer_send(idx, b"zz")
    zs.peer_fin(idx)
    eq(c.recv(10), b"zz", "bytes before EOF")
    eq(c.recv(10), b"", "EOF")
    eq(c.recv(10), b"", "EOF again")
    eq(c.readinto(buf), 0, "readinto EOF")
    eq(c.readinto(buf), 0, "readinto EOF again")
    eq(c.recv(0), b"", "recv(0)")
    raises(ValueError, c.recv, -1)
    c.close()
    d, idx = connected()
    zs.peer_send(idx, b"q" * 4000)
    eq(len(d.recv(100000)), 2048, "one step")
    eq(len(d.recv(100000)), 1952, "the remainder")
    d.close()
    e, idx = connected()
    zs.peer_send(idx, b"ab")
    raises_errno(EAGAIN, e.recv, 5, sk.MSG_DONTWAIT) if False else None
    eq(e.recv(5, sk.MSG_DONTWAIT), b"ab", "MSG_DONTWAIT")
    raises_errno(EAGAIN, e.recv, 5, sk.MSG_DONTWAIT)
    e.close()


def case_connect_flow():
    fresh()
    s = sk.socket()
    raises_errno(ENOTCONN, s.send, b"x")
    raises_errno(ENOTCONN, s.recv, 1)
    raises_errno(ENOTCONN, s.getpeername)
    raises_errno(EINPROGRESS, s.connect, ("10.0.0.9", 80))
    raises_errno(EALREADY, s.connect, ("10.0.0.9", 80))
    raises_errno(EAGAIN, s.send, b"x")
    raises_errno(EAGAIN, s.recv, 1)
    eq(s.getsockopt(sk.SOL_SOCKET, sk.SO_ERROR), 0, "no error yet")
    zs.connect_result(s.resource[0], 0)
    raises_errno(EISCONN, s.connect, ("10.0.0.9", 80))
    eq(s.getpeername(), ("10.0.0.9", 80), "peer")
    eq(s.send(b"x"), 1, "send after connect")
    # A failed connect: the outcome is the socket error, read once.
    f = sk.socket()
    raises_errno(EINPROGRESS, f.connect, ("10.0.0.9", 81))
    check(zs.info(f.resource[0])[I_ADMITTED], "admitted while connecting")
    zs.connect_result(f.resource[0], E_CONNREFUSED)
    eq(f.getsockopt(sk.SOL_SOCKET, sk.SO_ERROR), ECONNREFUSED, "socket error")
    eq(f.getsockopt(sk.SOL_SOCKET, sk.SO_ERROR), 0, "cleared by the read")
    check(not zs.info(f.resource[0])[I_ADMITTED], "entry released on failure")
    # A datagram connect fixes the peer and returns.
    d = dgram()
    eq(d.connect(("10.0.0.9", 53)), None, "datagram connect")
    eq(d.getpeername(), ("10.0.0.9", 53), "datagram peer")
    # Names are not resolved here, and the service never sees them.
    n = zs.calls("connect")
    raises(ValueError, sk.socket().connect, ("example.com", 80))
    eq(zs.calls("connect"), n, "no service call for a name")
    raises_errno(EINVAL, sk.socket().connect, ("0.0.0.0", 80))
    raises_errno(EINVAL, sk.socket().connect, ("10.0.0.9", 0))
    for x in (s, f, d):
        x.close()


# service error -> errno, one row each.
ERRNO_TABLE = {
    E_AGAIN: EAGAIN, E_INPROGRESS: EINPROGRESS, E_ALREADY: EALREADY, E_ISCONN: EISCONN, E_NOTCONN: ENOTCONN,
    E_INVAL: EINVAL, E_BADF: EBADF, E_ADDRINUSE: EADDRINUSE, E_NOMEM: ENOMEM, E_CONNRESET: ECONNRESET,
    E_CONNREFUSED: ECONNREFUSED, E_CONNABORTED: ECONNABORTED, E_TIMEDOUT: ETIMEDOUT, E_PIPE: EPIPE,
    E_MSGSIZE: EINVAL, E_NETDOWN: EHOSTUNREACH, E_HOSTUNREACH: EHOSTUNREACH, E_OPNOTSUPP: EOPNOTSUPP,
    E_ADDRNOTAVAIL: EINVAL, E_IO: EIO,
}


def case_error_table():
    fresh()
    c, idx = connected()
    buf = bytearray(4)
    for code, err in sorted(ERRNO_TABLE.items()):
        zs.force("recv", -code)
        raises_errno(err, c.recv, 10)
    zs.force("recv", -E_CONNRESET)
    raises_errno(ECONNRESET, c.readinto, buf)
    zs.force("recv", -E_AGAIN)
    eq(c.readinto(buf), None, "EAGAIN is None for readinto")
    zs.force("send", -E_PIPE)
    raises_errno(EPIPE, c.write, b"abc")
    zs.force("send", -E_AGAIN)
    eq(c.write(b"abc"), None, "EAGAIN is None for write")
    # A reset after queued bytes: the bytes first, then the error.
    zs.peer_send(idx, b"tail")
    zs.peer_reset(idx, E_CONNRESET)
    eq(c.recv(10), b"tail", "queued bytes before the error")
    raises_errno(ECONNRESET, c.recv, 10)
    raises_errno(ECONNRESET, c.send, b"x")
    eq(c.getsockopt(sk.SOL_SOCKET, sk.SO_ERROR), ECONNRESET, "SO_ERROR")
    eq(c.getsockopt(sk.SOL_SOCKET, sk.SO_ERROR), 0, "SO_ERROR cleared")
    c.close()
    # The explicit mapping of the internal statuses, for the adapters.
    GEN, BIND, CONN, SEND = 0, 1, 2, 3
    rows = [
        (GEN, 0, 0), (GEN, -1, -E_AGAIN), (CONN, -1, -E_INPROGRESS), (GEN, -2, -E_INVAL), (GEN, -3, -E_BADF),
        (GEN, -4, -E_AGAIN), (BIND, -4, -E_ADDRINUSE), (CONN, -4, -E_ALREADY), (SEND, -4, -E_AGAIN),
        (GEN, -5, -E_NOMEM), (GEN, -6, -E_NOTCONN), (SEND, -6, -E_PIPE), (BIND, -6, -E_NOTCONN),
        (GEN, -7, -E_IO), (GEN, -8, -E_CONNABORTED), (GEN, -99, -E_IO), (GEN, 5, -E_IO),
    ]
    for op, status, want in rows:
        eq(zs.status_error(op, status), want, "status %d op %d" % (status, op))


def case_service_defects():
    fresh()
    c, idx = connected()
    zs.peer_send(idx, b"hello")
    # A count above the buffer, a code that is not listed, a count where
    # none is allowed: each is a defect, counted, and reads as EIO.
    zs.force("recv", 77)
    raises_errno(EIO, c.recv, 10)
    eq(zs.stats()[S_BAD], 1, "count above the buffer")
    zs.force("recv", -77)
    raises_errno(EIO, c.recv, 10)
    zs.force("recv", -21)
    raises_errno(EIO, c.recv, 10)
    eq(zs.stats()[S_BAD], 3, "unlisted codes")
    zs.force("send", 99)
    raises_errno(EIO, c.send, b"abc")
    zs.force("bind", 5)
    raises_errno(EIO, sk.socket().bind, ("", 1))
    eq(zs.stats()[S_BAD], 5, "counts counted")
    eq(c.recv(10), b"hello", "the data was not touched")
    zs.force("open", 55)
    raises_errno(EIO, sk.socket)
    eq(zs.stats()[S_BAD], 6, "bad open")
    c.close()


def case_datagram_boundaries():
    fresh()
    d = dgram(5353)
    check(zs.inject(5353, PEER, 7000, b"one"), "one")
    check(zs.inject(5353, PEER, 7000, b"two"), "two")
    check(not zs.inject(5353, PEER, 7000, b"three"), "a full ring drops the new one")
    eq(d.recv(100), b"one", "one datagram")
    buf = bytearray(b"\xaa" * 100)
    eq(d.readinto(buf), 3, "readinto takes one datagram")
    eq(bytes(buf[:3]), b"two", "its bytes")
    eq(buf[3], 0xaa, "nothing of the next one")
    raises_errno(EAGAIN, d.recv, 10)
    eq(d.readinto(buf), None, "readinto blocked")
    zs.inject(5353, PEER, 1, b"aa")
    zs.inject(5353, PEER, 1, b"bb")
    eq(d.readinto(buf), 2, "readinto takes one datagram only")
    eq(d.recv(10), b"bb", "the next one stays queued")
    zs.inject(5353, bytes([10, 0, 0, 7]), 123, b"abc")
    eq(d.recvfrom(10), (b"abc", ("10.0.0.7", 123)), "recvfrom")
    raises_errno(EAGAIN, d.recvfrom, 10)
    zs.inject(5353, PEER, 1, b"x" * 10)
    zs.inject(5353, PEER, 1, b"y" * 10)
    eq(d.recv(100), b"x" * 10, "first boundary")
    eq(d.recv(100), b"y" * 10, "second boundary")
    d.close()


def case_datagram_empty_and_large():
    fresh()
    d = dgram()
    addr = ("10.0.0.9", 53)
    eq(d.sendto(b"", addr), 0, "empty sendto")
    eq(d.write(b""), 0, "empty write")
    eq(len(zs.sent(d.resource[0])), 1, "write sends nothing, sendto one datagram")
    eq(zs.sent(d.resource[0])[0], (PEER, 53, b""), "the empty datagram")
    port = d.getsockname()[1]
    check(port >= 49152, "sendto autobound")
    check(zs.inject(port, PEER, 5, b""), "empty datagram queued")
    eq(d.recv(10), b"", "empty datagram is data")
    check(not d.truncated, "not truncated")
    raises_errno(EAGAIN, d.recv, 10)
    eq(d.sendto(b"x" * 1200, addr), 1200, "largest datagram")
    # One datagram, never cut to the step size.
    n = len(zs.sent(d.resource[0]))
    raises_errno(EINVAL, d.sendto, b"x" * 1201, addr)
    raises_errno(EINVAL, d.sendto, b"x" * 3000, addr)
    eq(len(zs.sent(d.resource[0])), n, "oversize sent nothing")
    raises_errno(ENOTCONN, d.send, b"x")
    d.connect(addr)
    eq(d.send(b"yy"), 2, "send to the peer")
    eq(d.write(b"zz"), 2, "write to the peer")
    eq(d.send(b"x", sk.MSG_DONTWAIT), 1, "MSG_DONTWAIT")
    raises_errno(EINVAL, d.sendto, b"x", ("10.0.0.9", 0))
    d.close()


def case_datagram_truncation():
    fresh()
    d = dgram(6000)
    zs.inject(6000, PEER, 1, b"A" * 1500, ANY, 1500)
    data, _ = d.recvfrom(2048)
    eq(len(data), 1200, "the service keeps 1200 bytes")
    check(d.truncated, "longer than the endpoint keeps")
    zs.inject(6000, PEER, 1, b"B" * 100)
    eq(len(d.recv(2048)), 100, "whole datagram")
    check(not d.truncated, "not truncated")
    zs.inject(6000, PEER, 1, b"C" * 100)
    eq(d.recv(10), b"C" * 10, "prefix")
    check(d.truncated, "buffer shorter than the datagram")
    raises_errno(EAGAIN, d.recv, 10)
    zs.inject(6000, PEER, 1, b"123456")
    buf = bytearray(4)
    eq(d.readinto(buf), 4, "readinto prefix")
    check(d.truncated, "readinto truncated")
    raises_errno(EAGAIN, d.recv, 10)
    # recv(0) takes nothing.
    zs.inject(6000, PEER, 1, b"keep")
    eq(d.recvfrom(0)[0], b"", "recvfrom(0)")
    eq(d.recv(10), b"keep", "still queued")
    c, _ = connected()
    raises_errno(EOPNOTSUPP, c.recvfrom, 10)
    raises_errno(EOPNOTSUPP, c.sendto, b"x", ("10.0.0.9", 80))
    c.close()
    d.close()


def case_options():
    fresh()
    d = dgram(7000)
    di = d.resource[0]
    eq(d.getsockopt(sk.SOL_SOCKET, sk.SO_REUSEADDR), 0, "reuse default")
    d.setsockopt(sk.SOL_SOCKET, sk.SO_REUSEADDR, 1)
    eq(d.getsockopt(sk.SOL_SOCKET, sk.SO_REUSEADDR), 1, "reuse set")
    check(zs.info(di)[I_REUSE], "service saw reuse")
    d.setsockopt(sk.SOL_SOCKET, sk.SO_REUSEADDR, 0)
    eq(d.getsockopt(sk.SOL_SOCKET, sk.SO_REUSEADDR), 0, "reuse cleared")
    raises_errno(EINVAL, d.sendto, b"x", ("255.255.255.255", 9))
    check(not zs.inject(7000, PEER, 1, b"b", b"\xff\xff\xff\xff"), "broadcast needs the opt-in")
    d.setsockopt(sk.SOL_SOCKET, sk.SO_BROADCAST, 1)
    eq(d.getsockopt(sk.SOL_SOCKET, sk.SO_BROADCAST), 1, "broadcast set")
    eq(d.sendto(b"x", ("255.255.255.255", 9)), 1, "broadcast send")
    check(zs.inject(7000, PEER, 1, b"b", b"\xff\xff\xff\xff"), "broadcast received")
    c, idx = connected()
    raises_errno(EOPNOTSUPP, c.setsockopt, sk.SOL_SOCKET, sk.SO_BROADCAST, 1)
    raises_errno(EOPNOTSUPP, d.setsockopt, sk.SOL_SOCKET, 999, 1)
    raises_errno(EOPNOTSUPP, d.setsockopt, 77, sk.SO_REUSEADDR, 1)
    raises_errno(EOPNOTSUPP, c.setsockopt, sk.IPPROTO_TCP, 1, 1)
    raises_errno(EOPNOTSUPP, d.setsockopt, sk.IPPROTO_IP, 999, 1)
    raises_errno(EOPNOTSUPP, d.getsockopt, sk.SOL_SOCKET, 999)
    raises_errno(EOPNOTSUPP, d.getsockopt, sk.IPPROTO_IP, 1)
    c.close()
    d.close()


def case_multicast():
    fresh()
    eq(zs.mcast_uses(MDNS), 1, "mDNS holds its own use")
    a = dgram(5353)
    b = dgram(5354)
    a.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(MDNS))
    eq(zs.mcast_uses(MDNS), 2, "first join takes one lwIP use")
    b.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(MDNS))
    eq(zs.mcast_uses(MDNS), 2, "owners share the record")
    eq(zs.mcast()[:2], (2, 1), "two memberships, one record")
    a.setsockopt(sk.IPPROTO_IP, sk.IP_DROP_MEMBERSHIP, mreq(MDNS))
    eq(zs.mcast_uses(MDNS), 2, "the other owner keeps the group")
    b.setsockopt(sk.IPPROTO_IP, sk.IP_DROP_MEMBERSHIP, mreq(MDNS))
    eq(zs.mcast_uses(MDNS), 1, "the last leave keeps mDNS's own use")
    eq(zs.mcast()[2:], (1, 1), "one join and one leave in lwIP")
    # Close without a leave releases the memberships.
    a.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))
    eq(zs.mcast_uses(G2), 1, "joined")
    a.close()
    eq(zs.mcast_uses(G2), 0, "released by close")
    eq(zs.mcast()[0], 0, "no membership left")
    # Refusals leave nothing behind.
    d = dgram()
    raises_errno(EINVAL, d.setsockopt, sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))
    d.bind(("", 5400))
    raises_errno(EINVAL, d.setsockopt, sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(PEER))
    raises_errno(EINVAL, d.setsockopt, sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(bytes([224, 0, 0, 1])))
    d.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))
    raises_errno(EADDRINUSE, d.setsockopt, sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))
    raises_errno(EINVAL, d.setsockopt, sk.IPPROTO_IP, sk.IP_DROP_MEMBERSHIP, mreq(bytes([239, 9, 9, 9])))
    raises(ValueError, d.setsockopt, sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, G2)
    raises(TypeError, d.setsockopt, sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, 5)
    # The group is the first four bytes, the interface the last four.
    ifc = bytes([10, 0, 0, 2])
    d.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(bytes([239, 7, 7, 7]), ifc))
    eq(zs.mcast_uses(bytes([239, 7, 7, 7])), 1, "group in the first four bytes")
    eq(zs.mcast_uses(ifc), 0, "not the interface")
    # Four group records.
    d.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(bytes([239, 7, 7, 8])))
    d.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(bytes([239, 7, 7, 9])))
    before = zs.mcast()
    raises_errno(ENOMEM, d.setsockopt, sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(bytes([239, 7, 7, 10])))
    eq(zs.mcast(), before, "a refused join changes nothing")
    # A stream socket has no groups.
    c, _ = connected()
    raises_errno(EOPNOTSUPP, c.setsockopt, sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))
    c.close()
    d.close()
    eq(zs.mcast()[:2], (0, 0), "all released")
    # Receive: only groups the endpoint joined.
    r = dgram(5500)
    r.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))
    check(zs.inject(5500, PEER, 1, b"m", G2), "joined group received")
    eq(r.recv(10), b"m", "multicast payload")
    check(not zs.inject(5500, PEER, 1, b"m", bytes([239, 9, 9, 9])), "other group dropped")
    check(zs.inject(5500, PEER, 1, b"u"), "unicast still received")
    # A send to a group opts the endpoint in with TTL 1; TTL is bounded.
    s = dgram()
    s.sendto(b"x", ("239.1.2.3", 5000))
    info = zs.info(s.resource[0])
    check(info[I_OPTIN] and info[I_TTL] == 1, "first multicast send opts in")
    s.setsockopt(sk.IPPROTO_IP, sk.IP_MULTICAST_TTL, 7)
    eq(zs.info(s.resource[0])[I_TTL], 7, "ttl")
    s.setsockopt(sk.IPPROTO_IP, sk.IP_MULTICAST_TTL, 255)
    s.setsockopt(sk.IPPROTO_IP, sk.IP_MULTICAST_TTL, 0)
    raises(ValueError, s.setsockopt, sk.IPPROTO_IP, sk.IP_MULTICAST_TTL, 256)
    raises(ValueError, s.setsockopt, sk.IPPROTO_IP, sk.IP_MULTICAST_TTL, -1)
    s.close()
    r.close()
    b.close()
    balanced()


def case_multicast_lifetime():
    fresh()
    # An address change ends the memberships with the endpoint.
    a = dgram(5601)
    a.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))
    eq(zs.mcast_uses(G2), 1, "joined")
    zs.interface_change()
    eq(zs.mcast_uses(G2), 0, "left at the interface change")
    eq(zs.mcast()[0], 0, "no membership")
    raises_errno(ECONNABORTED, a.recv, 10)
    raises_errno(ECONNABORTED, a.sendto, b"x", ("10.0.0.9", 1))
    raises_errno(ECONNABORTED, a.setsockopt, sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))
    a.close()
    # Nothing migrates: a new socket joins the new epoch afresh.
    n = dgram(5601)
    n.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))
    eq(zs.mcast_uses(G2), 1, "joined in the new epoch")
    n.close()
    # An owner that stops loses its groups, whatever the guest still holds.
    zs.instance(1, 1)
    o = dgram(5602)
    o.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))
    o.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(MDNS))
    zs.owner_stopped(1, 1)
    eq(zs.mcast()[0], 0, "released by owner stop")
    eq(zs.mcast_uses(MDNS), 1, "mDNS keeps its own use")
    raises_errno(EBADF, o.recv, 1)
    o.close()
    balanced()


def case_close():
    fresh()
    s = sk.socket()
    idx = s.resource[0]
    s.close()
    check(s.closed, "closed")
    eq(s.resource, None, "no resource after close")
    s.close()
    eq(zs.calls("close"), 1, "the service closed it once")
    for fn in (lambda: s.bind(("", 1)), lambda: s.listen(1), lambda: s.accept(), lambda: s.connect(("1.2.3.4", 1)),
               lambda: s.send(b"x"), lambda: s.recv(1), lambda: s.write(b"x"), lambda: s.readinto(bytearray(1)),
               lambda: s.getsockname(), lambda: s.getpeername(), lambda: s.setblocking(False),
               lambda: s.gettimeout(), lambda: s.setsockopt(sk.SOL_SOCKET, sk.SO_REUSEADDR, 1),
               lambda: s.getsockopt(sk.SOL_SOCKET, sk.SO_TYPE)):
        raises_errno(EBADF, fn)
    with sk.socket() as w:
        check(not w.closed, "open inside")
    check(w.closed, "closed by the context manager")
    eq(zs.live(), 0, "nothing left")
    d = dgram()
    raises_errno(EBADF, d.sendto, b"x", ("1.2.3.4", 1)) if d.close() is None else None
    del idx


def case_finaliser():
    fresh()

    def leak():
        s = sk.socket()
        s.bind(("", 7100))
        d = dgram(7101)
        d.setsockopt(sk.IPPROTO_IP, sk.IP_ADD_MEMBERSHIP, mreq(G2))

    leak()
    scrub()
    gc.collect()
    eq(zs.live(), 0, "the finaliser closed both")
    eq(zs.stats()[S_FINALISED], 2, "finalised")
    eq(zs.mcast()[0], 0, "memberships released")
    # An accepted stream dropped by the guest gives its place back.
    l = listener(7102)
    zs.peer_connect(7102, PEER, 1)

    def take():
        l.accept()

    take()
    scrub()
    gc.collect()
    a = zs.admission()
    eq(a[2], 0, "admission entry released by the finaliser")
    eq(a[0], a[1], "released once")
    # A socket closed by the guest is not closed again.
    n = zs.calls("close")
    t = sk.socket()
    t.close()
    del t
    scrub()
    gc.collect()
    eq(zs.calls("close"), n + 1, "closed once")
    l.close()
    balanced()


def case_owner_stop_and_shutdown():
    fresh()
    a1 = sk.socket()
    l = listener(7200)
    zs.peer_connect(7200, PEER, 1)
    c, _ = l.accept()
    zs.instance(1, 1)
    b = sk.socket()
    b.bind(("", 7201))
    zs.owner_stopped(0, 1)
    eq(zs.live(), 1, "only the other owner's socket is left")
    a = zs.admission()
    eq((a[0], a[1], a[2]), (1, 1, 0), "admission released")
    zs.instance(0, 1)
    raises_errno(EBADF, a1.recv, 1)
    raises_errno(EBADF, c.send, b"x")
    n = zs.calls("close")
    a1.close()
    c.close()
    eq(zs.calls("close"), n + 2, "guest closes of lost sockets reach the service and do no harm")
    eq(zs.live(), 1, "unchanged")
    zs.instance(1, 1)
    eq(b.getsockname(), ("0.0.0.0", 7201), "the other owner is untouched")
    zs.shutdown()
    eq(zs.live(), 0, "shutdown frees all")
    raises_errno(EBADF, b.getsockname)
    eq((zs.calls("owner_stopped"), zs.calls("shutdown")), (1, 1), "service calls")
    zs.service(False)
    zs.owner_stopped(0, 1)
    zs.shutdown()
    eq((zs.calls("owner_stopped"), zs.calls("shutdown")), (1, 1), "no service, no call")
    zs.service(True)


def case_interface_epoch():
    fresh()
    l = listener(7300)
    c, idx = connected()
    d = dgram(7301)
    check(zs.info(idx)[I_ADMITTED], "admitted")
    zs.interface_change()
    eq(zs.admission()[2], 0, "admission released at the change")
    raises_errno(ECONNABORTED, c.send, b"x")
    raises_errno(ECONNABORTED, c.recv, 1)
    raises_errno(ECONNABORTED, d.recv, 1)
    raises_errno(ECONNABORTED, l.accept)
    eq(zs.live(), 3, "the guest still holds them")
    for s in (l, c, d):
        s.close()
    balanced()
    # The old listener's port is free in the new epoch.
    l2 = listener(7300)
    l2.close()
    n = sk.socket()
    n.bind(("", 7300))
    n.close()
    balanced()


def case_service_failures():
    fresh()
    zs.force("open", -E_NOMEM)
    raises_errno(ENOMEM, sk.socket)
    eq(zs.stats()[S_REFUSED], 1, "refused open")
    eq((zs.live(), zs.calls("close")), (0, 0), "nothing created, nothing closed")
    # A failed allocation after the service accepted: the child is closed at once.
    l = listener(7400)
    zs.peer_connect(7400, PEER, 1)
    zs.alloc_fail()
    raises(MemoryError, l.accept)
    eq(zs.live(), 1, "the child was closed")
    a = zs.admission()
    eq((a[0], a[1], a[2]), (1, 1, 0), "admission released")
    eq(zs.stats()[S_CLOSED], 1, "closed once")
    zs.peer_connect(7400, PEER, 2)
    c, _ = l.accept()
    c.close()
    # A child that names another owner is refused, and closed.
    zs.peer_connect(7400, PEER, 3)
    zs.child_owner(5, 9)
    raises_errno(EIO, l.accept)
    eq(zs.stats()[S_BAD], 1, "defect counted")
    eq(zs.live(), 1, "foreign child closed")
    # The same for a resource the service opened for another owner.
    zs.open_owner(5, 9)
    raises_errno(EIO, sk.socket)
    eq(zs.stats()[S_BAD], 2, "defect counted")
    eq(zs.live(), 1, "foreign resource closed")
    l.close()
    balanced()


def case_attributes():
    fresh()
    s = sk.socket()
    t = sk.socket()
    idx, seq = s.resource
    eq(idx, 0, "index")
    check(t.resource[0] != idx and t.resource[1] != seq, "distinct resources")
    check(not s.closed and not s.truncated, "defaults")
    for name in ("truncated", "closed", "resource"):
        try:
            setattr(s, name, 1)
        except AttributeError:
            continue
        raise Fail("%s: %s is writable" % (CASE[0], name))
    s.close()
    eq(s.resource, None, "closed")
    # Another socket reuses the index with a new sequence.
    u = sk.socket()
    eq(u.resource[0], idx, "index reused")
    check(u.resource[1] != seq, "sequence differs")


def case_bad_arguments():
    fresh()
    c, _ = connected()
    d = dgram()
    raises(TypeError, c.send, 5)
    raises_errno(EOPNOTSUPP, c.send, b"x", 1)
    raises_errno(EOPNOTSUPP, c.recv, 1, sk.MSG_DONTWAIT | 1)
    raises_errno(EOPNOTSUPP, d.recvfrom, 1, 4)
    raises(TypeError, d.sendto, b"x", "10.0.0.9")
    raises(TypeError, d.sendto, b"x", (1, 2))
    raises(TypeError, c.recv, "1")
    raises(TypeError, c.setsockopt, sk.SOL_SOCKET, sk.SO_REUSEADDR)
    c.close()
    d.close()


CASES = [
    ("constructor", case_constructor),
    ("nonblocking_modes", case_nonblocking_modes),
    ("addresses", case_addresses),
    ("listen_accept", case_listen_accept),
    ("foreign_instance", case_foreign_instance),
    ("admission_fifth_peer", case_admission_fifth_peer),
    ("partial_write", case_partial_write),
    ("recv_and_eof", case_recv_and_eof),
    ("connect_flow", case_connect_flow),
    ("error_table", case_error_table),
    ("service_defects", case_service_defects),
    ("datagram_boundaries", case_datagram_boundaries),
    ("datagram_empty_and_large", case_datagram_empty_and_large),
    ("datagram_truncation", case_datagram_truncation),
    ("options", case_options),
    ("multicast", case_multicast),
    ("multicast_lifetime", case_multicast_lifetime),
    ("close", case_close),
    ("finaliser", case_finaliser),
    ("owner_stop_and_shutdown", case_owner_stop_and_shutdown),
    ("interface_epoch", case_interface_epoch),
    ("service_failures", case_service_failures),
    ("attributes", case_attributes),
    ("bad_arguments", case_bad_arguments),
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
print("socket: ok")

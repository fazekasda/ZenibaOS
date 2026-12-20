# SPDX-License-Identifier: Apache-2.0
# N72: the znet WebSocket server binding (firmware/runtime/znet_ws.c and
# znet_http_server.c's Request.upgrade_websocket) on the zeniba-netws unix
# port, over the real N65 to N71 Rust modules through firmware/src/net/ffi/
# http_server.rs and ffi/ws.rs and the scripted transport model (_zhtest).
# Prints "case_<name>: ok" for each case and "ws: ok" last.
import gc
import sys

import _zhtest as zt

import znet

if sys.implementation._build != "zeniba-netws":
    raise SystemExit("wrong port: " + sys.implementation._build)

# Host errno numbers (Linux).
EIO, EBADF, EAGAIN, ENOMEM, ENODEV, EINVAL, EADDRINUSE = 5, 9, 11, 12, 19, 22, 98

# hstats() indices.
H_SRV_OPEN, H_SRV_CLOSED, H_PEERS_OPEN, H_ACCEPTED, H_REFUSED = 0, 1, 2, 3, 4
H_REQUESTS, H_REJECTED, H_PEERS_CLOSED, H_TRANSPORT_CLOSES, H_DROPPED, H_BAD = 5, 6, 7, 8, 9, 10

CASE = ["start"]

RFC_HEAD = (b"GET /chat HTTP/1.1\r\n"
            b"Host: server.example.com\r\n"
            b"Upgrade: websocket\r\n"
            b"Connection: Upgrade\r\n"
            b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            b"Origin: http://example.com\r\n"
            b"Sec-WebSocket-Protocol: chat, superchat\r\n"
            b"Sec-WebSocket-Version: 13\r\n\r\n")
RFC_ACCEPT = b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
RFC_101 = (b"HTTP/1.1 101 Switching Protocols\r\n"
           b"Upgrade: websocket\r\n"
           b"Connection: Upgrade\r\n"
           b"Sec-WebSocket-Accept: " + RFC_ACCEPT + b"\r\n"
           b"Sec-WebSocket-Protocol: chat\r\n\r\n")
PLAIN_101 = (b"HTTP/1.1 101 Switching Protocols\r\n"
             b"Upgrade: websocket\r\n"
             b"Connection: Upgrade\r\n"
             b"Sec-WebSocket-Accept: " + RFC_ACCEPT + b"\r\n\r\n")
# Hardcoded constants of znet_ws.h.
STALL_MS = 10000
CLOSE_MS = 5000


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
    def deep(n):
        pad = [0] * 8
        if n:
            return deep(n - 1) + len(pad)
        return 0

    deep(40)


def fresh(bound=True):
    global server
    scrub()
    gc.collect()
    zt.reset(bound)
    server = None


class Owner:
    def __init__(self, slot=0, gen=1):
        self.slot = slot
        self.gen = gen
        self.ctx = zt.launch(slot, gen)
        self.handle = None

    def start(self, handler, wake=None):
        self.handler = handler
        self.wake = wake

        def cb(ctx, handle):
            for event in znet.events(handle):
                self.handler(event)
            if self.wake is not None:
                self.wake()

        def starter(ctx):
            self.handle = znet.watch(cb)

        zt.call(self.slot, self.gen, starter)
        return self

    def run(self, fn):
        return zt.call(self.slot, self.gen, lambda ctx: fn())

    def dispatch(self):
        return zt.dispatch(self.slot)


def advance(owner, steps=1, ms=0):
    for _ in range(steps):
        zt.step(ms)
        for _ in range(4):
            if not owner.dispatch():
                break


def stats():
    return zt.hstats()


def client_frame(opcode, payload=b"", fin=True, mask=b"\x37\xfa\x21\x3d", masked=True, rsv=0):
    first = (0x80 if fin else 0) | rsv | opcode
    n = len(payload)
    mbit = 0x80 if masked else 0
    if n < 126:
        head = bytes([first, mbit | n])
    elif n < 65536:
        head = bytes([first, mbit | 126]) + n.to_bytes(2, "big")
    else:
        head = bytes([first, mbit | 127]) + n.to_bytes(8, "big")
    if masked:
        body = bytes(payload[i] ^ mask[i % 4] for i in range(n))
        return head + mask + body
    return head + payload


def decode_frames(data):
    frames = []
    i = 0
    while i < len(data):
        if i + 2 > len(data):
            raise Fail("%s: short frame header %r" % (CASE[0], data[i:]))
        b0, b1 = data[i], data[i + 1]
        i += 2
        eq(b0 & 0x70, 0, "server frame has no RSV bits")
        check(b0 & 0x80 != 0, "server frame has FIN")
        check(b1 & 0x80 == 0, "server frame is unmasked")
        n = b1 & 0x7f
        if n == 126:
            check(i + 2 <= len(data), "short 16-bit length")
            n = int.from_bytes(data[i:i + 2], "big")
            i += 2
        elif n == 127:
            check(i + 8 <= len(data), "short 64-bit length")
            n = int.from_bytes(data[i:i + 8], "big")
            i += 8
        check(i + n <= len(data), "short payload of %d" % n)
        payload = data[i:i + n]
        i += n
        frames.append((b0 & 0x0f, payload))
    return frames


def split_101(data, expect=PLAIN_101):
    check(data.startswith(expect), "101 response: %r" % (data[:len(expect) + 8],))
    return data[len(expect):]


def pump(owner, peer, steps=1, ms=0):
    out = b""
    for _ in range(steps):
        advance(owner, 1, ms)
        out += zt.output(peer)
    return out


def make_owner(upgrade=None, on_text=None, on_binary=None):
    st = {
        "owner": None, "srv": None, "requests": [], "upgrades": [],
        "text": [], "binary": [], "writable": [], "closed": [], "events": [],
        "peers": [],
    }

    def handler(e):
        st["events"].append(e)
        if e.kind == znet.REQUEST:
            req = e.value
            st["requests"].append(req)
            if upgrade is None:
                p = req.upgrade_websocket()
            else:
                p = upgrade(req, st)
            st["upgrades"].append(p)
            if p is not None:
                st["peers"].append(p)
        elif e.kind == znet.TEXT:
            st["text"].append(e)
            if on_text is not None:
                on_text(e, st)
        elif e.kind == znet.BINARY:
            st["binary"].append(e)
            if on_binary is not None:
                on_binary(e, st)
        elif e.kind == znet.WRITABLE:
            st["writable"].append(e)
        elif e.kind == znet.CLOSED:
            st["closed"].append(e)

    st["owner"] = Owner().start(handler)
    return st


def echo_text(e, st):
    e.source.send_text(e.value)


def echo_binary(e, st):
    e.source.send_bytes(e.value)


def start_server(st, port=8080, clients=4):
    srv = st["owner"].run(lambda: znet.http_listen(port=port, clients=clients))
    st["srv"] = srv
    return srv


def standard_head(path="/chat", method="GET", host="t", key="dGhlIHNhbXBsZSBub25jZQ==",
                  version="13", upgrade=True, connection=True, origin=None, protocols=None,
                  extra=""):
    h = "%s %s HTTP/1.1\r\nHost: %s\r\n" % (method, path, host)
    if upgrade:
        h += "Upgrade: websocket\r\n"
    if connection:
        h += "Connection: Upgrade\r\n"
    h += "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: %s\r\n" % (key, version)
    if origin is not None:
        h += "Origin: %s\r\n" % origin
    if protocols is not None:
        h += "Sec-WebSocket-Protocol: %s\r\n" % protocols
    return (h + extra + "\r\n").encode()


def upgrade_peer(st, path="/chat", head=None, port=8080, steps=4):
    peer = zt.connect(port)
    check(peer != 0, "connect queued")
    zt.send(peer, head if head is not None else standard_head(path))
    out = pump(st["owner"], peer, steps)
    rest = split_101(out)
    guest = st["upgrades"][-1]
    check(guest is not None, "upgrade returned a peer")
    return peer, guest, rest


def collect_outputs(owner, peers, steps=8, ms=0):
    outs = [b"" for _ in peers]
    for _ in range(steps):
        advance(owner, 1, ms)
        for i, p in enumerate(peers):
            outs[i] += zt.output(p)
    return outs


# ---- cases ---------------------------------------------------------------


def case_rfc6455_handshake():
    fresh()

    def upgrade(req, st):
        return req.upgrade_websocket(path="/chat", origin="http://example.com",
                                     protocols=["chat", "superchat"],
                                     hosts=["server.example.com"])

    st = make_owner(upgrade=upgrade)
    start_server(st)
    peer = zt.connect(8080)
    zt.send(peer, RFC_HEAD)
    out = pump(st["owner"], peer, 4)
    eq(out, RFC_101, "RFC 6455 handshake response")
    eq(len(st["upgrades"]), 1, "one upgrade")
    p = st["upgrades"][0]
    check(p is not None, "upgrade returned a peer")
    eq(p.protocol, "chat", "selected subprotocol")
    eq(p.closed, False, "peer open")
    writable = [e for e in st["writable"] if e.source is p]
    check(len(writable) >= 1, "initial WRITABLE event")
    eq(writable[0].value, None, "WRITABLE value is None")
    eq(writable[0].error, 0, "WRITABLE error 0")
    eq(zt.state(peer), 2, "transport still open")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_leftover_frame_bytes():
    fresh()
    st = make_owner(on_text=echo_text)
    start_server(st)
    peer = zt.connect(8080)
    # Head and the first masked frame arrive in the same transport segment.
    zt.send(peer, standard_head() + client_frame(1, b"leftover"))
    out = pump(st["owner"], peer, 8)
    frames = decode_frames(split_101(out))
    eq(frames, [(1, b"leftover")], "leftover frame decoded after the 101")
    eq([e.value for e in st["text"]], ["leftover"], "TEXT event carried the frame")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_four_peers_echo():
    fresh()
    st = make_owner(on_text=echo_text, on_binary=echo_binary)
    start_server(st, clients=4)
    peers = []
    guests = []
    for _ in range(4):
        p, gp, rest = upgrade_peer(st)
        eq(rest, b"", "no frame before sending")
        peers.append(p)
        guests.append(gp)
    eq(stats()[H_ACCEPTED], 4, "four peers accepted on the same listeners")
    eq(stats()[H_PEERS_OPEN], 4, "four peers open")
    eq(len({id(g) for g in guests}), 4, "four distinct Peer objects")

    for round_no, opcode in enumerate((1, 2)):
        sent = []
        for i, p in enumerate(peers):
            if opcode == 1:
                payload = ("text-%d-%d" % (round_no, i)).encode()
            else:
                payload = bytes([0x40 + i, round_no, 0x99])
            sent.append((opcode, payload))
            zt.send(p, client_frame(opcode, payload))
        outs = collect_outputs(st["owner"], peers, 8)
        for i, out in enumerate(outs):
            eq(decode_frames(out), [sent[i]], "peer %d round %d echo" % (i, round_no))
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_slow_reader_isolation():
    fresh()
    st = make_owner(on_text=echo_text)
    start_server(st)
    peers = []
    guests = []
    for _ in range(4):
        p, gp, rest = upgrade_peer(st)
        eq(rest, b"", "no frame before sending")
        peers.append(p)
        guests.append(gp)
    p0, p1, p2, p3 = peers
    g0 = guests[0]
    # Queue full on a paused reader raises EAGAIN, and WRITABLE returns with room.
    zt.pause(p0, True)
    zt.send(p0, client_frame(1, b"first"))
    advance(st["owner"], 2)
    raises_errno(EAGAIN, st["owner"].run, lambda: g0.send_text("second"))
    check(b"" == zt.output(p0), "paused transport took nothing")
    writable_before = len(st["writable"])
    zt.pause(p0, False)
    out = pump(st["owner"], p0, 6)
    eq(decode_frames(out), [(1, b"first")], "paused peer recovered its echo")
    check(len(st["writable"]) > writable_before, "WRITABLE fired when space returned")
    eq(st["owner"].run(lambda: g0.send_text("extra")), None, "send accepted after WRITABLE")
    out = pump(st["owner"], p0, 4)
    eq(decode_frames(out), [(1, b"extra")], "the accepted message went out")
    # Now stall this peer past the deadline; the other three keep echoing.
    zt.pause(p0, True)
    zt.send(p0, client_frame(1, b"stall"))
    advance(st["owner"], 2)
    now = zt.clock(0)
    closed_before = len(st["closed"])
    for i, p in enumerate((p1, p2, p3)):
        zt.send(p, client_frame(1, ("fast-%d" % i).encode()))
    outs = collect_outputs(st["owner"], [p1, p2, p3], 6, 1)
    for i, out in enumerate(outs):
        eq(decode_frames(out), [(1, ("fast-%d" % i).encode())],
           "other peer %d not delayed by the stalled reader" % i)
    eq(zt.state(p0), 2, "stalled peer open before its deadline")
    eq(len(st["closed"]), closed_before, "no CLOSED before the stall deadline")
    elapsed = zt.clock(0) - now
    remaining = STALL_MS - 1 - elapsed
    if remaining > 0:
        advance(st["owner"], 1, remaining)
    eq(zt.state(p0), 2, "stalled peer open just before the deadline")
    advance(st["owner"], 1, 1)
    eq(zt.state(p0), 3, "stalled peer disconnected at the stall deadline")
    check(g0.closed, "stalled peer object closed")
    closed = [e for e in st["closed"][closed_before:] if e.source is g0]
    eq(len(closed), 1, "one CLOSED event for the stalled peer")
    for i, p in enumerate((p1, p2, p3)):
        eq(zt.state(p), 2, "other peer %d still open" % i)
        zt.send(p, client_frame(1, ("after-%d" % i).encode()))
    outs = collect_outputs(st["owner"], [p1, p2, p3], 6)
    for i, out in enumerate(outs):
        eq(decode_frames(out), [(1, ("after-%d" % i).encode())],
           "other peer %d still echoes after the stall close" % i)
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_fragmented_utf8_and_invalid():
    fresh()
    st = make_owner(on_text=echo_text)
    start_server(st)
    p1, g1, rest = upgrade_peer(st)
    eq(rest, b"", "no frame before sending")
    # "héllo" split inside the two-byte UTF-8 sequence.
    zt.send(p1, client_frame(1, b"h\xc3", fin=False))
    zt.send(p1, client_frame(0, b"\xa9llo", fin=True))
    out = pump(st["owner"], p1, 8)
    eq(decode_frames(out), [(1, "héllo".encode())], "fragmented UTF-8 text echoed")
    eq([e.value for e in st["text"]], ["héllo"], "valid reassembled text event")
    p2, g2, rest = upgrade_peer(st)
    eq(rest, b"", "second peer clean")
    # Invalid continuation across fragments must close with 1007.
    zt.send(p2, client_frame(1, b"\xc3", fin=False))
    zt.send(p2, client_frame(0, b"\x28", fin=True))
    out = pump(st["owner"], p2, 8)
    frames = decode_frames(out)
    check(frames, "invalid UTF-8 got a close frame")
    eq(frames[0], (8, b"\x03\xef"), "close code 1007")
    eq(zt.state(p2), 3, "invalid UTF-8 peer closed")
    check(g2.closed, "invalid UTF-8 peer object closed")
    eq([e.value for e in st["text"]], ["héllo"], "no text event for invalid UTF-8")
    check(any(e.source is g2 for e in st["closed"]), "CLOSED event for invalid UTF-8 peer")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_unmasked_frame_closes_1002():
    fresh()
    st = make_owner(on_text=echo_text)
    start_server(st)
    p, gp, rest = upgrade_peer(st)
    eq(rest, b"", "no frame before sending")
    zt.send(p, client_frame(1, b"no-mask", masked=False))
    out = pump(st["owner"], p, 8)
    frames = decode_frames(out)
    check(frames, "unmasked frame got a close frame")
    eq(frames[0], (8, b"\x03\xea"), "close code 1002")
    eq(zt.state(p), 3, "unmasked peer closed")
    check(gp.closed, "unmasked peer object closed")
    eq(st["text"], [], "no text event for unmasked frame")
    check(any(e.source is gp for e in st["closed"]), "CLOSED event for unmasked peer")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_ping_pong_native():
    fresh()
    st = make_owner(on_text=echo_text)
    start_server(st)
    p, gp, rest = upgrade_peer(st)
    eq(rest, b"", "no frame before sending")
    zt.send(p, client_frame(9, b"hi-ping"))
    out = pump(st["owner"], p, 4)
    eq(decode_frames(out), [(10, b"hi-ping")], "ping answered with pong")
    eq(st["text"], [], "ping is not an app event")
    eq(zt.state(p), 2, "peer stays open after ping")
    # A ping interleaved between fragments is answered before the message.
    zt.send(p, client_frame(1, b"fra", fin=False))
    zt.send(p, client_frame(9, b"mid"))
    zt.send(p, client_frame(0, b"gmented", fin=True))
    out = pump(st["owner"], p, 8)
    frames = decode_frames(out)
    eq(frames[0], (10, b"mid"), "interleaved ping pong first")
    eq(frames[1], (1, b"fragmented"), "fragmented text follows the pong")
    # An unsolicited pong is ignored.
    zt.send(p, client_frame(10, b"unsolicited"))
    out = pump(st["owner"], p, 3)
    eq(out, b"", "unsolicited pong ignored")
    eq(zt.state(p), 2, "peer still open")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_close_handshake_and_deadline():
    fresh()
    st = make_owner()
    start_server(st)
    # Peer-initiated close: the server answers with its close frame and ends.
    p1, g1, rest = upgrade_peer(st)
    eq(rest, b"", "first peer clean")
    payload = (1000).to_bytes(2, "big") + b"bye"
    zt.send(p1, client_frame(8, payload))
    out = pump(st["owner"], p1, 8)
    frames = decode_frames(out)
    eq(frames[0], (8, (1000).to_bytes(2, "big")), "server echoes the close code")
    eq(zt.state(p1), 3, "peer closed after the close handshake")
    check(g1.closed, "peer object closed")
    check(any(e.source is g1 for e in st["closed"]), "CLOSED event after peer close")
    # Server-initiated close: deadline ends a silent peer.
    p2, g2, rest = upgrade_peer(st)
    eq(rest, b"", "second peer clean")
    st["owner"].run(lambda: g2.close())
    start = zt.clock(0)
    out = pump(st["owner"], p2, 1)
    eq(decode_frames(out), [(8, (1000).to_bytes(2, "big"))], "server close frame")
    eq(zt.state(p2), 2, "still open during the close deadline")
    advance(st["owner"], 1, CLOSE_MS - 1)
    eq(zt.state(p2), 2, "open just before the close deadline")
    eq(len([e for e in st["closed"] if e.source is g2]), 0, "no close event before deadline")
    elapsed = zt.clock(0) - start
    if elapsed < CLOSE_MS:
        advance(st["owner"], 1, CLOSE_MS - elapsed)
    eq(zt.state(p2), 3, "close deadline expired the peer")
    check(g2.closed, "peer object closed at deadline")
    eq(len([e for e in st["closed"] if e.source is g2]), 1, "one CLOSED event at deadline")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_failed_upgrades():
    fresh()

    def upgrade(req, st):
        return req.upgrade_websocket(path="/chat", origin="http://example.com",
                                     hosts=["server.example.com"])

    st = make_owner(upgrade=upgrade)
    start_server(st)
    cases = [
        ("bad version", standard_head(version="12"),
         b"HTTP/1.1 426 Upgrade Required\r\nSec-WebSocket-Version: 13\r\n"
         b"Content-Length: 0\r\nConnection: close\r\n\r\n"),
        ("bad key", standard_head(key="short"),
         b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
        ("bad Host", standard_head(host="other.example"),
         b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
        ("bad Origin", standard_head(origin="http://evil.example"),
         b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
        ("wrong route", standard_head(path="/wrong"),
         b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
        ("non-GET", standard_head(method="POST"),
         b"HTTP/1.1 405 Method Not Allowed\r\nAllow: GET\r\n"
         b"Content-Length: 0\r\nConnection: close\r\n\r\n"),
        ("missing Upgrade", standard_head(upgrade=False),
         b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
        ("missing Connection", standard_head(connection=False),
         b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
    ]
    peer_events_before = (len(st["text"]), len(st["binary"]), len(st["writable"]),
                          len(st["closed"]))
    for name, head, expected in cases:
        peer = zt.connect(8080)
        check(peer != 0, name + ": connect queued")
        n_before = len(st["upgrades"])
        zt.send(peer, head)
        out = pump(st["owner"], peer, 6)
        eq(out, expected, name + ": refusal reply")
        eq(len(st["upgrades"]), n_before + 1, name + ": request delivered once")
        eq(st["upgrades"][-1], None, name + ": no peer returned")
        eq(zt.state(peer), 3, name + ": connection closed after the refusal")
        eq(len(st["requests"]), n_before + 1, name + ": request recorded")
        eq((len(st["text"]), len(st["binary"]), len(st["writable"]), len(st["closed"])),
           peer_events_before, name + ": no WebSocket events")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_stale_sends():
    fresh()
    st = make_owner(on_text=echo_text)
    start_server(st)
    p1, g1, rest = upgrade_peer(st)
    eq(rest, b"", "first peer clean")
    zt.send(p1, client_frame(8, (1000).to_bytes(2, "big")))
    pump(st["owner"], p1, 8)
    check(g1.closed, "closed peer is stale")
    raises_errno(EBADF, st["owner"].run, lambda: g1.send_text("x"))
    raises_errno(EBADF, st["owner"].run, lambda: g1.send_bytes(b"x"))
    raises_errno(EBADF, st["owner"].run, lambda: g1.close())
    # A service restart makes every earlier Peer stale without touching new state.
    p2, g2, rest = upgrade_peer(st)
    eq(rest, b"", "second peer clean")
    zt.restart()
    check(g2.closed, "peer closed across service restart")
    raises_errno(EBADF, st["owner"].run, lambda: g2.send_text("x"))
    raises_errno(EBADF, st["owner"].run, lambda: g2.send_bytes(b"x"))
    eq(zt.state(p2), 3, "restarted service closed the transport")
    # Slot reuse: a new Peer in the same HTTP peer slot never sees stale sends.
    srv2 = st["owner"].run(lambda: znet.http_listen(port=8080, clients=4))
    st["srv"] = srv2
    p3, g3, rest = upgrade_peer(st, port=8080)
    eq(rest, b"", "third peer clean")
    raises_errno(EBADF, st["owner"].run, lambda: g2.send_text("stale"))
    raises_errno(EBADF, st["owner"].run, lambda: g1.send_bytes(b"stale"))
    eq(zt.output(p3), b"", "stale send wrote nothing to the new occupant")
    zt.send(p3, client_frame(1, b"fresh"))
    out = pump(st["owner"], p3, 6)
    eq(decode_frames(out), [(1, b"fresh")], "new occupant echoes")
    zt.close_peer(p3)
    advance(st["owner"], 2)
    check(g3.closed, "transport close staled the peer")
    raises_errno(EBADF, st["owner"].run, lambda: g3.send_text("x"))
    p4, g4, rest = upgrade_peer(st, port=8080)
    eq(rest, b"", "fourth peer clean")
    raises_errno(EBADF, st["owner"].run, lambda: g3.send_text("stale"))
    zt.send(p4, client_frame(1, b"again"))
    out = pump(st["owner"], p4, 6)
    eq(decode_frames(out), [(1, b"again")], "reused slot peer echoes")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_server_close_closed_events():
    fresh()
    st = make_owner()
    srv = start_server(st)
    p1, g1, rest = upgrade_peer(st)
    eq(rest, b"", "first peer clean")
    p2, g2, rest = upgrade_peer(st)
    eq(rest, b"", "second peer clean")
    st["owner"].run(lambda: srv.close())
    check(srv.closed, "server closed")
    check(g1.closed and g2.closed, "upgraded peers closed with the server")
    advance(st["owner"], 3)
    closed = st["closed"]
    for g in (g1, g2):
        evs = [e for e in closed if e.source is g]
        eq(len(evs), 1, "one peer CLOSED event")
        eq(evs[0].kind, znet.CLOSED, "peer CLOSED kind")
        eq(evs[0].value, None, "peer CLOSED value")
    # Server CLOSED event uses the Server as source.
    server_evs = [e for e in closed if e.source is srv]
    eq(len(server_evs), 1, "one server CLOSED event")
    eq(zt.state(p1), 3, "peer 1 transport closed")
    eq(zt.state(p2), 3, "peer 2 transport closed")
    eq(stats()[H_BAD], 0, "no service defects")


CASES = [
    case_rfc6455_handshake,
    case_leftover_frame_bytes,
    case_four_peers_echo,
    case_slow_reader_isolation,
    case_fragmented_utf8_and_invalid,
    case_unmasked_frame_closes_1002,
    case_ping_pong_native,
    case_close_handshake_and_deadline,
    case_failed_upgrades,
    case_stale_sends,
    case_server_close_closed_events,
]

for case in CASES:
    CASE[0] = case.__name__
    try:
        case()
    except Exception as e:  # noqa: BLE001
        print("FAIL %s" % CASE[0][5:])
        print("  %r" % (e,))
        if hasattr(sys, "print_exception"):
            sys.print_exception(e)
        sys.exit(1)
    print("case_%s: ok" % CASE[0][5:])
print("ws: ok")

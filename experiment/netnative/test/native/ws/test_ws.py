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
# tstats() indices.
T_LISTEN, T_LISTEN_CLOSE, T_ACCEPT, T_RECV, T_SEND, T_CLOSE = range(6)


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
    # The Request is stale as soon as the upgrade commits.
    req = st["requests"][0]
    raises_errno(EBADF, st["owner"].run, lambda: req.path)
    raises_errno(EBADF, st["owner"].run, lambda: req.method)
    raises_errno(EBADF, st["owner"].run, lambda: req.reply(200))
    raises_errno(EBADF, st["owner"].run, lambda: req.close())
    raises_errno(EBADF, st["owner"].run, lambda: req.readinto(bytearray(1)))
    raises_errno(EBADF, st["owner"].run, lambda: req.upgrade_websocket())
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_upgrade_reuses_slot():
    fresh()
    captures = {}

    def upgrade(req, st):
        captures["pre_ts"] = zt.tstats()
        captures["pre_hs"] = stats()
        p = req.upgrade_websocket()
        captures["post_ts"] = zt.tstats()
        captures["post_hs"] = stats()
        return p

    st = make_owner(upgrade=upgrade, on_text=echo_text, on_binary=echo_binary)
    start_server(st, clients=4)
    ts = zt.tstats()
    eq((ts[T_LISTEN], ts[T_ACCEPT], ts[T_CLOSE]), (1, 0, 0),
       "one listener before the upgrade")
    token = zt.connect(8080)
    check(token != 0, "connect queued")
    zt.send(token, standard_head())
    out = pump(st["owner"], token, 4)
    rest = split_101(out)
    eq(rest, b"", "no frame before sending")
    # The upgrade itself reuses the accepted peer slot and transport.
    eq(captures["pre_ts"][T_LISTEN], 1, "listener opened once before upgrade")
    eq(captures["pre_ts"][T_ACCEPT], 1, "connection accepted once before upgrade")
    eq(captures["post_ts"], captures["pre_ts"], "upgrade calls no transport")
    eq(captures["pre_hs"][H_ACCEPTED], 1, "one accepted peer before upgrade")
    eq(captures["pre_hs"][H_PEERS_OPEN], 1, "one peer slot before upgrade")
    eq(captures["post_hs"], captures["pre_hs"], "upgrade adds no PCB or slot")
    ts = zt.tstats()
    hs = stats()
    eq(ts[T_LISTEN], 1, "no new listener")
    eq(ts[T_ACCEPT], 1, "no extra accept")
    eq(ts[T_CLOSE], 0, "no transport close")
    eq(hs[H_ACCEPTED], 1, "no extra accepted peer")
    eq(hs[H_PEERS_OPEN], 1, "no extra peer slot")
    eq(zt.state(token), 2, "original transport token still open")
    guest = st["upgrades"][-1]
    check(guest is not None, "upgrade returned a peer")
    zt.send(token, client_frame(1, b"own-token"))
    out = pump(st["owner"], token, 6)
    eq(decode_frames(out), [(1, b"own-token")],
       "Peer echoes on its original token")
    zt.close_peer(token)
    advance(st["owner"], 2)
    check(guest.closed, "closing the original token staled its Peer")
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


def case_message_limit_2048():
    fresh()
    st = make_owner(on_text=echo_text, on_binary=echo_binary)
    start_server(st)
    token, guest, rest = upgrade_peer(st)
    eq(rest, b"", "first peer clean")
    text = "A" * 2048
    binary = bytes(range(256)) * 8
    eq(len(text), 2048, "text payload is 2048 bytes")
    eq(len(binary), 2048, "binary payload is 2048 bytes")
    # Outbound 2048-byte text and binary sends succeed and reach the wire.
    eq(st["owner"].run(lambda: guest.send_text(text)), None, "2048-byte text send")
    out = pump(st["owner"], token, 20)
    eq(decode_frames(out), [(1, text.encode())], "2048-byte text frame")
    eq(st["owner"].run(lambda: guest.send_bytes(binary)), None, "2048-byte binary send")
    out = pump(st["owner"], token, 20)
    eq(decode_frames(out), [(2, binary)], "2048-byte binary frame")
    # Inbound 2048-byte text and binary echo, and the event payload is exact.
    zt.send(token, client_frame(1, text.encode()))
    out = pump(st["owner"], token, 20)
    eq(decode_frames(out), [(1, text.encode())], "2048-byte text echoed")
    eq(len(st["text"]), 1, "one text event")
    eq(st["text"][-1].value, text, "text event payload exact")
    zt.send(token, client_frame(2, binary))
    out = pump(st["owner"], token, 20)
    eq(decode_frames(out), [(2, binary)], "2048-byte binary echoed")
    eq(len(st["binary"]), 1, "one binary event")
    eq(st["binary"][-1].value, binary, "binary event payload exact")
    # 2049-byte sends raise the documented ValueError.
    raises(ValueError, st["owner"].run, lambda: guest.send_text("A" * 2049))
    raises(ValueError, st["owner"].run, lambda: guest.send_bytes(b"A" * 2049))
    eq(zt.state(token), 2, "peer still open after rejected sends")
    eq(stats()[H_BAD], 0, "no service defects")
    # Inbound 2049-byte text and binary close with 1009.
    for opcode in (1, 2):
        p2, g2, rest = upgrade_peer(st)
        eq(rest, b"", "oversize peer clean")
        zt.send(p2, client_frame(opcode, b"B" * 2049))
        out = pump(st["owner"], p2, 12)
        frames = decode_frames(out)
        check(frames, "oversize message got a close frame")
        eq(frames[0], (8, b"\x03\xf1"), "oversize close code 1009")
        eq(zt.state(p2), 3, "oversize peer closed")
        check(g2.closed, "oversize peer object closed")
        check(any(e.source is g2 for e in st["closed"]),
              "CLOSED event for oversize peer")
    eq(stats()[H_BAD], 0, "no service defects after oversize messages")
    st["srv"].close()
    advance(st["owner"], 2)


def drain_events(owner, handle, limit=8):
    events = []
    while True:
        batch = owner.run(lambda: znet.events(handle, limit))
        if not batch:
            return events
        events += batch
        if len(events) > 64:
            raise Fail("%s: event drain did not terminate" % CASE[0])


def case_event_overflow_closed():
    fresh()
    st = make_owner()
    start_server(st)
    peer, guest, rest = upgrade_peer(st)
    eq(rest, b"", "first peer clean")
    handle = st["owner"].handle
    # Fill all 16 data entries with small inbound binary events, draining none.
    for i in range(16):
        zt.send(peer, client_frame(2, bytes([i])))
    for _ in range(6):
        zt.step()
    eq(stats()[H_BAD], 0, "full queue has no service defects")
    # A WRITABLE control event is not a queue entry: it is emitted after the
    # 16 data events and never evicts or gets lost under overflow.
    st["owner"].run(lambda: guest.send_text("writable-on-full"))
    zt.step()
    events = drain_events(st["owner"], handle)
    eq(len(events), 17, "overflow batch keeps all 16 data plus WRITABLE")
    eq(sum(1 for e in events if e.kind == znet.WRITABLE and e.source is guest), 1,
       "WRITABLE kept under overflow")
    eq(sum(1 for e in events if e.kind == znet.BINARY), 16,
       "all data events kept under WRITABLE")
    # Fill the data queue again, then close the peer through the transport
    # callback. CLOSED follows that peer's queued data and is kept.
    for i in range(16):
        zt.send(peer, client_frame(2, bytes([i])))
    for _ in range(6):
        zt.step()
    zt.close_peer(peer)
    check(guest.closed, "closed peer object stale")
    events = drain_events(st["owner"], handle)
    eq(len(events), 17, "closed overflow batch full")
    closed = [e for e in events if e.kind == znet.CLOSED and e.source is guest]
    eq(len(closed), 1, "CLOSED kept under overflow")
    eq(closed[0].value, None, "CLOSED value None")
    eq(len(events) - 1, 16, "all data events precede CLOSED")
    eq(events[-1].kind, znet.CLOSED, "CLOSED is last after queued data")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    zt.step()


def case_control_full_closed():
    # Reproducer: the 16-entry WS queue used to fill with stale WRITABLE and
    # CLOSED controls; after eight cycles CLOSED events were silently lost.
    fresh()
    owner = Owner(0, 1)
    calls = []
    handle = owner.run(lambda: znet.watch(lambda ctx, h: calls.append(1)))
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    guests = []
    for cycle in range(12):
        token = zt.connect(8080)
        check(token != 0, "cycle %d connect" % cycle)
        zt.send(token, standard_head())
        for _ in range(3):
            zt.step()
        evs = owner.run(lambda: znet.events(handle, 1))
        reqs = [e.value for e in evs if e.kind == znet.REQUEST]
        check(len(reqs) == 1, "cycle %d REQUEST delivered with limit 1" % cycle)
        guest = owner.run(lambda req=reqs[0]: req.upgrade_websocket())
        check(guest is not None, "cycle %d upgraded" % cycle)
        guests.append(guest)
        zt.close_peer(token)
        eq(zt.state(token), 4, "cycle %d transport closed" % cycle)
    eq(stats()[H_BAD], 0, "no service defects during control cycles")
    events = drain_events(owner, handle)
    closed = [e for e in events if e.kind == znet.CLOSED]
    writable = [e for e in events if e.kind == znet.WRITABLE]
    eq(len(closed), 12, "all 12 CLOSED events delivered")
    eq(writable, [], "stale WRITABLE controls never delivered")
    eq(len({id(e.source) for e in closed}), 12, "12 distinct peer sources")
    for g in guests:
        eq(sum(1 for e in closed if e.source is g), 1, "one CLOSED per peer")
    check(all(e.kind == znet.CLOSED for e in events), "only CLOSED events")
    eq(stats()[H_BAD], 0, "no service defects after drain")
    owner.run(lambda: srv.close())
    zt.step()


def case_append_fail_mixed():
    fresh()
    owner = Owner(0, 1)
    calls = []
    handle = owner.run(lambda: znet.watch(lambda ctx, h: calls.append(1)))
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    # One upgraded peer with two queued data events.
    p1 = zt.connect(8080)
    zt.send(p1, standard_head())
    for _ in range(3):
        zt.step()
    evs = owner.run(lambda: znet.events(handle, 8))
    req = [e.value for e in evs if e.kind == znet.REQUEST][0]
    guest = owner.run(lambda: req.upgrade_websocket())
    check(guest is not None, "upgrade returned a peer")
    for _ in range(2):
        zt.step()
    owner.run(lambda: znet.events(handle, 8))
    zt.send(p1, client_frame(1, b"alpha"))
    zt.send(p1, client_frame(2, b"beta"))
    for _ in range(8):
        zt.step()
    # One queued HTTP REQUEST in the same batch.
    p2 = zt.connect(8080)
    zt.send(p2, standard_head())
    for _ in range(4):
        zt.step()
    while zt.dispatch(0):
        pass
    calls.clear()
    # Forced MemoryError on the second WS record after the HTTP record and
    # the first WS record were already appended to the batch list.
    zt.append_fail(1)
    raises(MemoryError, owner.run, lambda: znet.events(handle, 8))
    eq(zt.dispatch(0), 1, "requeued batch re-signals the owner")
    eq(len(calls), 1, "one watch signal after rollback")
    events = owner.run(lambda: znet.events(handle, 8))
    kinds = [e.kind for e in events]
    eq(kinds, [znet.REQUEST, znet.TEXT, znet.BINARY],
       "HTTP and both WS events requeued in order")
    eq(events[0].value.path, "/chat", "HTTP Request rebuildable after rollback")
    eq(events[1].value, "alpha", "first WS payload retained")
    eq(events[2].value, b"beta", "second WS payload retained")
    eq(stats()[H_BAD], 0, "no service defects")
    owner.run(lambda: srv.close())
    zt.step()


def case_append_reentry():
    fresh()
    owner = Owner(0, 1)
    calls = []
    handle = owner.run(lambda: znet.watch(lambda ctx, h: calls.append(1)))
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    # Two upgraded peers: close the second while the first's record allocation
    # has the port lock dropped, queueing a control event in that gap.
    tokens = []
    guests = []
    for _ in range(2):
        token = zt.connect(8080)
        zt.send(token, standard_head())
        for _ in range(3):
            zt.step()
        evs = owner.run(lambda: znet.events(handle, 8))
        req = [e.value for e in evs if e.kind == znet.REQUEST][0]
        g = owner.run(lambda req=req: req.upgrade_websocket())
        check(g is not None, "peer upgraded")
        tokens.append(token)
        guests.append(g)
    for _ in range(2):
        zt.step()
    owner.run(lambda: znet.events(handle, 8))
    zt.send(tokens[0], client_frame(1, b"one"))
    zt.send(tokens[0], client_frame(2, b"two"))
    for _ in range(8):
        zt.step()
    while zt.dispatch(0):
        pass
    calls.clear()
    zt.alloc_hook(lambda ctx: zt.close_peer(tokens[1]))
    events = owner.run(lambda: znet.events(handle, 8))
    eq(zt.alloc_hook_state()[0], True, "unlocked allocation hook ran")
    eq(zt.alloc_hook_state()[1], 0, "hook ran without the port lock")
    eq([e.kind for e in events], [znet.TEXT, znet.BINARY, znet.CLOSED],
       "queued control in allocation gap delivered in order")
    eq(events[0].value, "one", "first event intact")
    eq(events[1].value, b"two", "second event intact")
    check(events[2].source is guests[1], "CLOSED source is the closed peer")
    eq(stats()[H_BAD], 0, "no service defects")
    owner.run(lambda: srv.close())
    zt.step()

    # A cross-core owner stop in the allocation gap clears the queue: the
    # popped event must be discarded without wrapping the queue count.
    fresh()
    owner = Owner(0, 1)
    calls = []
    handle = owner.run(lambda: znet.watch(lambda ctx, h: calls.append(1)))
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    token = zt.connect(8080)
    zt.send(token, standard_head())
    for _ in range(3):
        zt.step()
    evs = owner.run(lambda: znet.events(handle, 8))
    req = [e.value for e in evs if e.kind == znet.REQUEST][0]
    guest = owner.run(lambda: req.upgrade_websocket())
    check(guest is not None, "peer upgraded before stop")
    for _ in range(2):
        zt.step()
    owner.run(lambda: znet.events(handle, 8))
    zt.send(token, client_frame(1, b"stopped"))
    for _ in range(8):
        zt.step()
    zt.alloc_hook(lambda ctx: zt.owner_stopped(0, 1))
    events = owner.run(lambda: znet.events(handle, 8))
    eq(zt.alloc_hook_state()[0], True, "stop hook ran")
    eq(zt.alloc_hook_state()[1], 0, "stop hook ran without the port lock")
    eq([e for e in events if e.kind in (znet.TEXT, znet.BINARY)], [],
       "owner stop discards the in-flight event")
    check(guest.closed, "owner stop staled the peer")
    eq(owner.run(lambda: znet.events(handle, 8)), [], "queue empty, no wrapped count")
    eq(stats()[H_BAD], 0, "no service defects after stop in gap")
    zt.step()


def case_read_backpressure():
    fresh()
    st = make_owner()
    start_server(st)
    peer, guest, rest = upgrade_peer(st)
    eq(rest, b"", "first peer clean")
    handle = st["owner"].handle
    # A full 16-entry data queue stops reading from that peer without closing
    # it; bytes stay in the transport buffer and are delivered after draining.
    for i in range(16):
        zt.send(peer, client_frame(1, ("q%02d" % i).encode()))
    for _ in range(8):
        zt.step()
    zt.send(peer, client_frame(1, b"q16"))
    for _ in range(6):
        zt.step()
    eq(zt.state(peer), 2, "full queue backpressures without closing peer")
    eq(guest.closed, False, "peer object stays open under backpressure")
    eq(stats()[H_BAD], 0, "no service defects under queue backpressure")
    got = []
    for _ in range(6):
        got += drain_events(st["owner"], handle)
        zt.step()
    eq(len(got), 17, "all 17 messages eventually delivered")
    eq([e.value for e in got], ["q%02d" % i for i in range(16)] + ["q16"],
       "messages delivered in order after backpressure")
    zt.step()
    eq(zt.state(peer), 2, "peer still open after drain")
    zt.close_peer(peer)
    zt.step()
    # A full 8 KiB payload pool also backpressures instead of aborting.
    fresh()
    st = make_owner()
    start_server(st, clients=4)
    token, guest, rest = upgrade_peer(st)
    eq(rest, b"", "payload peer clean")
    handle = st["owner"].handle
    msgs = [bytes([0x40 + i]) * 2048 for i in range(5)]
    for msg in msgs[:4]:
        zt.send(token, client_frame(2, msg))
        for _ in range(10):
            zt.step()
    zt.send(token, client_frame(2, msgs[4]))
    for _ in range(8):
        zt.step()
    eq(zt.state(token), 2, "full payload pool backpressures without closing")
    eq(guest.closed, False, "payload backpressure keeps peer open")
    eq(stats()[H_BAD], 0, "no service defects under payload backpressure")
    got = []
    for _ in range(10):
        got += drain_events(st["owner"], handle)
        zt.step()
    eq(len(got), 5, "all five large messages delivered")
    eq([e.value for e in got], msgs, "large payloads exact after backpressure")
    eq(zt.state(token), 2, "peer open after payload drain")
    eq(stats()[H_BAD], 0, "no service defects after payload drain")
    zt.close_peer(token)
    st["srv"].close()
    zt.step()


def case_stale_event_resignal():
    fresh()
    calls1 = []
    owner = Owner(0, 1)
    owner.handle = owner.run(lambda: znet.watch(lambda ctx, h: calls1.append(1)))
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    peer = zt.connect(8080)
    zt.send(peer, standard_head())
    for _ in range(4):
        zt.step()
    evs = owner.run(lambda: znet.events(owner.handle, 8))
    req = [e.value for e in evs if e.kind == znet.REQUEST][0]
    zt.dispatch(0)
    calls1.clear()
    guest = owner.run(lambda: req.upgrade_websocket())
    check(guest is not None, "upgrade returned a peer")
    for _ in range(4):
        zt.step()
    evs = owner.run(lambda: znet.events(owner.handle, 8))
    found = False
    for ev in evs:
        if ev.kind == znet.WRITABLE and ev.source is guest:
            found = True
    check(found, "initial WRITABLE drained")
    # Queue a WRITABLE event for owner generation 1, then move the slot to a
    # new owner generation while the event stays queued and becomes stale.
    owner.run(lambda: guest.send_text("stale-writable"))
    zt.step()
    zt.dispatch(0)
    calls1.clear()
    calls2 = []
    owner2 = Owner(0, 2)
    handle2 = owner2.run(lambda: znet.watch(lambda ctx, h: calls2.append(1)))
    # The link record fills list(limit=1), so znws_append_events takes the
    # fast path; only a deliverable event may re-signal the watch.
    zt.publish(1, znet.PHASE_UP, 0, 1, 1, 0)
    zt.dispatch(0)
    calls2.clear()
    evs = owner2.run(lambda: znet.events(handle2, 1))
    eq([e.kind for e in evs], [znet.LINK_UP], "link record delivered")
    eq(zt.dispatch(0), 0, "stale queued event does not re-signal")
    eq(calls2, [], "no callback for stale event")
    eq(owner2.run(lambda: znet.events(handle2, 8)), [],
       "stale event discarded")
    eq(stats()[H_BAD], 0, "no service defects")
    owner.run(lambda: srv.close())
    zt.step()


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
                                     protocols=["chat", "superchat"],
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
        ("request body",
         standard_head(extra="Content-Length: 4\r\n") + b"body",
         b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
        ("no common subprotocol",
         standard_head(host="server.example.com", protocols="other"),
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
        # The refused Request is stale as well.
        req = st["requests"][-1]
        raises_errno(EBADF, st["owner"].run, lambda req=req: req.path)
        raises_errno(EBADF, st["owner"].run, lambda req=req: req.method)
        raises_errno(EBADF, st["owner"].run, lambda req=req: req.reply(200))
        raises_errno(EBADF, st["owner"].run, lambda req=req: req.close())
        raises_errno(EBADF, st["owner"].run, lambda req=req: req.readinto(bytearray(1)))
        raises_errno(EBADF, st["owner"].run, lambda req=req: req.upgrade_websocket())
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


def case_peer_finaliser():
    fresh()
    st = make_owner(on_text=echo_text)
    start_server(st, clients=4)
    opened = []
    for _ in range(5):
        token, guest, rest = upgrade_peer(st)
        eq(rest, b"", "five peers clean")
        opened.append((token, guest))
    eq(stats()[H_ACCEPTED], 5, "four durable plus transient accepted")
    eq(stats()[H_REFUSED], 0, "no peer refused")
    token, guest = opened[0]
    st["events"].clear()
    st["writable"].clear()
    st["text"].clear()
    st["binary"].clear()
    st["closed"].clear()
    st["peers"].clear()
    st["upgrades"].clear()
    st["requests"].clear()
    opened[0] = None
    guest = None
    ts_before = zt.tstats()
    gc.collect()
    gc.collect()
    zt.step()
    eq(zt.state(token), 3, "finaliser closed the transport")
    eq(zt.tstats()[T_CLOSE], ts_before[T_CLOSE] + 1, "one transport close sent")
    eq(stats()[H_PEERS_CLOSED], 1, "finaliser freed the peer slot")
    eq(st["owner"].run(lambda: znet.events(st["owner"].handle, 8)), [],
       "finaliser queues no CLOSED event")
    # All five slots were full; a sixth peer proves the slot was freed.
    p6, g6, rest = upgrade_peer(st)
    eq(rest, b"", "replacement peer clean")
    eq(stats()[H_ACCEPTED], 6, "new peer accepted after finaliser")
    eq(stats()[H_REFUSED], 0, "no refusal after finaliser")
    zt.send(p6, client_frame(1, b"alive"))
    out = pump(st["owner"], p6, 6)
    eq(decode_frames(out), [(1, b"alive")], "replacement peer works")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_blocked_101_stall_and_close():
    # A peer that stops reading before the 101 drains must still hit the stall
    # deadline and the close deadline, with exactly one CLOSED event.
    fresh()
    st = make_owner()
    start_server(st)
    token = zt.connect(8080)
    check(token != 0, "connect queued")
    zt.pause(token, True)
    zt.send(token, standard_head())
    pump(st["owner"], token, 4)
    guest = st["upgrades"][-1]
    check(guest is not None, "upgrade returned a peer while 101 is blocked")
    eq(zt.output(token), b"", "101 remains blocked in the peer buffer")
    eq(zt.state(token), 2, "peer open before the stall deadline")
    eq(guest.closed, False, "peer object live before the stall deadline")
    closed_before = len(st["closed"])
    advance(st["owner"], 1, STALL_MS - 1)
    eq(zt.state(token), 2, "blocked 101 peer open just before STALL_MS")
    advance(st["owner"], 1, 1)
    eq(zt.state(token), 3, "blocked 101 peer disconnected at STALL_MS")
    check(guest.closed, "blocked 101 peer object closed at STALL_MS")
    closed = [e for e in st["closed"][closed_before:] if e.source is guest]
    eq(len(closed), 1, "exactly one CLOSED event at STALL_MS")
    eq(stats()[H_BAD], 0, "no service defects on blocked 101 stall")

    fresh()
    st = make_owner()
    start_server(st)
    token = zt.connect(8080)
    check(token != 0, "second connect queued")
    zt.pause(token, True)
    zt.send(token, standard_head())
    pump(st["owner"], token, 4)
    guest = st["upgrades"][-1]
    check(guest is not None, "second peer upgraded while 101 is blocked")
    eq(zt.output(token), b"", "second 101 remains blocked")
    st["owner"].run(lambda: guest.close())
    closed_before = len(st["closed"])
    advance(st["owner"], 1, CLOSE_MS - 1)
    eq(zt.state(token), 2, "blocked 101 peer open just before close deadline")
    advance(st["owner"], 1, 1)
    eq(zt.state(token), 3, "blocked 101 peer disconnected at close deadline")
    check(guest.closed, "blocked 101 peer object closed at close deadline")
    closed = [e for e in st["closed"][closed_before:] if e.source is guest]
    eq(len(closed), 1, "exactly one CLOSED event at close deadline")
    eq(stats()[H_BAD], 0, "no service defects on blocked 101 close")
    st["srv"].close()
    advance(st["owner"], 2)


def case_upgrade_capacity_refusal():
    # Closed-ring saturation is refused before the 101 commits: HTTP 503 with
    # Connection: close, Request stale, OSError(EAGAIN), no 101.
    fresh()
    owner = Owner(0, 1)
    handle = owner.run(lambda: znet.watch(lambda ctx, h: None))
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    for cycle in range(32):
        token = zt.connect(8080)
        check(token != 0, "cycle %d connect" % cycle)
        zt.send(token, standard_head())
        for _ in range(3):
            zt.step()
        evs = owner.run(lambda: znet.events(handle, 1))
        reqs = [e.value for e in evs if e.kind == znet.REQUEST]
        check(len(reqs) == 1, "cycle %d REQUEST delivered alone" % cycle)
        guest = owner.run(lambda req=reqs[0]: req.upgrade_websocket())
        check(guest is not None, "cycle %d upgraded" % cycle)
        zt.close_peer(token)
        eq(zt.state(token), 4, "cycle %d transport closed by peer" % cycle)
    token = zt.connect(8080)
    check(token != 0, "refused connect queued")
    zt.send(token, standard_head())
    for _ in range(3):
        zt.step()
    evs = owner.run(lambda: znet.events(handle, 1))
    reqs = [e.value for e in evs if e.kind == znet.REQUEST]
    check(len(reqs) == 1, "33rd REQUEST delivered alone")
    req = reqs[0]
    raises_errno(EAGAIN, owner.run, lambda: req.upgrade_websocket())
    out = b""
    for _ in range(6):
        zt.step()
        out += zt.output(token)
    eq(out, b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n"
            b"Connection: close\r\n\r\n", "capacity refusal 503 reply")
    eq(zt.state(token), 3, "connection closed after capacity refusal")
    raises_errno(EBADF, owner.run, lambda: req.path)
    events = drain_events(owner, handle, 8)
    closed = [e for e in events if e.kind == znet.CLOSED]
    eq(len(closed), 32, "all 32 CLOSED events retained")
    eq(stats()[H_BAD], 0, "no service defects on closed-ring refusal")
    owner.run(lambda: srv.close())
    zt.step()

    # A full payload pool also refuses an upgrade before committing.
    fresh()
    owner = Owner(0, 1)
    handle = owner.run(lambda: znet.watch(lambda ctx, h: None))
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    token = zt.connect(8080)
    zt.send(token, standard_head())
    for _ in range(3):
        zt.step()
    evs = owner.run(lambda: znet.events(handle, 8))
    req = [e.value for e in evs if e.kind == znet.REQUEST][0]
    guest = owner.run(lambda: req.upgrade_websocket())
    check(guest is not None, "payload-fill peer upgraded")
    for _ in range(4):
        zt.step()
    for i in range(4):
        zt.send(token, client_frame(2, bytes([0x20 + i]) * 2048))
        for _ in range(10):
            zt.step()
    eq(zt.state(token), 2, "payload-fill peer open")
    token2 = zt.connect(8080)
    zt.send(token2, standard_head())
    for _ in range(3):
        zt.step()
    evs = owner.run(lambda: znet.events(handle, 1))
    req2s = [e.value for e in evs if e.kind == znet.REQUEST]
    check(len(req2s) == 1, "payload refusal REQUEST delivered alone")
    req2 = req2s[0]
    raises_errno(EAGAIN, owner.run, lambda: req2.upgrade_websocket())
    out = b""
    for _ in range(6):
        zt.step()
        out += zt.output(token2)
    eq(out, b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n"
            b"Connection: close\r\n\r\n", "payload pool refusal 503 reply")
    eq(zt.state(token2), 3, "connection closed after payload refusal")
    raises_errno(EBADF, owner.run, lambda: req2.path)
    eq(stats()[H_BAD], 0, "no service defects on payload refusal")
    owner.run(lambda: srv.close())
    zt.step()


def case_close_both_orders():
    fresh()
    st = make_owner()
    start_server(st)
    # Explicit close first, then a repeated close while closing, then remote.
    p1, g1, rest = upgrade_peer(st)
    eq(rest, b"", "first peer clean")
    eq(st["owner"].run(lambda: g1.close()), None, "explicit close starts handshake")
    eq(st["owner"].run(lambda: g1.close()), None, "repeated close is a no-op")
    out = pump(st["owner"], p1, 1)
    eq(decode_frames(out), [(8, (1000).to_bytes(2, "big"))], "server close frame")
    eq(zt.state(p1), 2, "open while awaiting the remote close")
    zt.send(p1, client_frame(8, (1000).to_bytes(2, "big")))
    out = pump(st["owner"], p1, 8)
    eq(out, b"", "no frame after the remote close reply")
    eq(zt.state(p1), 3, "closed after explicit then remote close")
    check(g1.closed, "first peer object closed")
    closed1 = [e for e in st["closed"] if e.source is g1]
    eq(len(closed1), 1, "one CLOSED event for explicit then remote close")
    raises_errno(EBADF, st["owner"].run, lambda: g1.close())
    # Remote close first (server answering), then explicit close while closing.
    p2, g2, rest = upgrade_peer(st)
    eq(rest, b"", "second peer clean")
    zt.send(p2, client_frame(8, (1000).to_bytes(2, "big")))
    out = pump(st["owner"], p2, 1)
    eq(out, b"", "no close reply before the next turn")
    eq(zt.state(p2), 2, "open while the remote close reply is pending")
    eq(st["owner"].run(lambda: g2.close()), None,
       "explicit close while remote close is in progress")
    out = pump(st["owner"], p2, 8)
    eq(decode_frames(out), [(8, (1000).to_bytes(2, "big"))],
       "server echoed the remote close once")
    eq(zt.state(p2), 3, "closed after remote then explicit close")
    check(g2.closed, "second peer object closed")
    closed2 = [e for e in st["closed"] if e.source is g2]
    eq(len(closed2), 1, "one CLOSED event for remote then explicit close")
    eq(stats()[H_BAD], 0, "no service defects")
    st["srv"].close()
    advance(st["owner"], 2)


def case_orphan_listener_fallback():
    fresh()
    owner = Owner().start(lambda e: None)
    # Fill the 32-entry deferred-close table and free every server entry.
    for i in range(32):
        port = 8000 + i
        s = owner.run(lambda p=port: znet.http_listen(port=p, clients=1))
        s.close()
        owner.dispatch()
    eq(zt.tstats()[T_LISTEN], 32, "32 listeners opened")
    eq(zt.tstats()[T_LISTEN_CLOSE], 0, "32 listener closes deferred")
    # Fill the 32-entry orphan table with listen_open shutdown orphans.
    for i in range(32):
        zt.hook(5, 0, 1, lambda ctx: zt.shutdown())
        raises_errno(EBADF, owner.run,
                     lambda p=9000 + i: znet.http_listen(port=p, clients=1))
        check(zt.hook_state()[0], "listen_open hook ran")
    eq(zt.tstats()[T_LISTEN], 64, "64 listeners opened")
    eq(zt.tstats()[T_LISTEN_CLOSE], 0, "closes still wait for the step")
    eq(stats()[H_BAD], 0, "no service defects while retaining orphans")
    # The 33rd orphan fills a free server entry (fallback branch).
    zt.hook(5, 0, 1, lambda ctx: zt.shutdown())
    raises_errno(EBADF, owner.run, lambda: znet.http_listen(port=9100, clients=1))
    eq(zt.tstats()[T_LISTEN], 65, "fallback listener opened")
    eq(stats()[H_BAD], 0, "fallback retain counted no defect")
    zt.step()
    eq(zt.tstats()[T_LISTEN_CLOSE], 65, "every listener closed without a leak")
    eq(stats()[H_BAD], 0, "no service defects after drain")


CASES = [
    case_rfc6455_handshake,
    case_upgrade_reuses_slot,
    case_leftover_frame_bytes,
    case_stale_event_resignal,
    case_four_peers_echo,
    case_slow_reader_isolation,
    case_message_limit_2048,
    case_event_overflow_closed,
    case_control_full_closed,
    case_append_fail_mixed,
    case_append_reentry,
    case_read_backpressure,
    case_fragmented_utf8_and_invalid,
    case_unmasked_frame_closes_1002,
    case_ping_pong_native,
    case_close_handshake_and_deadline,
    case_failed_upgrades,
    case_stale_sends,
    case_server_close_closed_events,
    case_peer_finaliser,
    case_blocked_101_stall_and_close,
    case_upgrade_capacity_refusal,
    case_close_both_orders,
    case_orphan_listener_fallback,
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

# SPDX-License-Identifier: Apache-2.0
# N73: the live WebSocket example app (experiment/netnative/examples/live/
# main.py) on the zeniba-netlive unix port, over the real znet HTTP server and
# WebSocket bindings, the real N65 to N71 Rust rules and the scripted TCP
# transport model (_zhtest). Prints "case_<name>: ok" for each case and
# "live: ok" last.
import gc
import sys

import _zhtest as zt
import znet

BASE = sys.argv[1]
FIXTURE = sys.argv[2]
sys.path.insert(0, FIXTURE)
sys.path.insert(0, BASE)

import _zeniba as _z  # noqa: E402
import main as app  # noqa: E402

if sys.implementation._build != "zeniba-netlive":
    raise SystemExit("wrong port: " + sys.implementation._build)

# Host errno numbers (Linux).
EAGAIN = 11

# hstats() indices.
H_SRV_OPEN, H_SRV_CLOSED, H_PEERS_OPEN, H_ACCEPTED, H_REFUSED = 0, 1, 2, 3, 4
H_REQUESTS, H_REJECTED, H_PEERS_CLOSED, H_TRANSPORT_CLOSES, H_DROPPED, H_BAD = (
    5, 6, 7, 8, 9, 10)
# Websocket protocol constants (znet_ws.h).
STALL_MS = 10000
RFC_KEY = "dGhlIHNhbXBsZSBub25jZQ=="
RFC_ACCEPT = b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
EXPECT_101 = (
    b"HTTP/1.1 101 Switching Protocols\r\n"
    b"Upgrade: websocket\r\n"
    b"Connection: Upgrade\r\n"
    b"Sec-WebSocket-Accept: " + RFC_ACCEPT + b"\r\n\r\n"
)

CASE = ["start"]


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail("%s: %s" % (CASE[0], what))


def eq(a, b, what):
    if a != b:
        raise Fail("%s: %s: %r != %r" % (CASE[0], what, a, b))


def scrub():
    def deep(n):
        pad = [0] * 8
        if n:
            return deep(n - 1) + len(pad)
        return 0

    deep(40)


def fresh():
    scrub()
    gc.collect()
    zt.reset(True)
    _z.reset()
    app.S["server"] = None
    app.S["peers"] = []
    app.S["timer"] = None
    app.S["ticks"] = 0


class Owner:
    def __init__(self, slot=0, gen=1):
        self.slot = slot
        self.gen = gen
        self.ctx = zt.launch(slot, gen)

    def start(self):
        zt.call(self.slot, self.gen, app.start)
        return self

    def run(self, fn):
        return zt.call(self.slot, self.gen, lambda ctx: fn())

    def dispatch(self):
        return zt.dispatch(self.slot)

    def stop(self):
        self.run(app.stop)


def fire_timers(owner, ms):
    for h, cb in _z.advance(ms):
        owner.run(lambda cb=cb, h=h: cb(owner.ctx, h))


def advance(owner, steps=1, ms=0):
    for _ in range(steps):
        if ms:
            fire_timers(owner, ms)
        zt.step(ms)
        for _ in range(12):
            if not owner.dispatch():
                break


def pump(owner, token, steps=1, ms=0):
    out = b""
    for _ in range(steps):
        advance(owner, 1, ms)
        out += zt.output(token)
    return out


def stop_owner(owner):
    owner.stop()
    advance(owner, 4)


def link_up(owner):
    zt.publish(1, 2, 0, 1, 1, 0)  # station, PHASE_UP, epoch 1, sequence 1
    owner.dispatch()
    check(app.S["server"] is not None, "server created on link up")


def stats():
    return zt.hstats()


def ws_head(path="/ws", host="badge:8080", origin="http://badge:8080",
            method="GET", key=RFC_KEY, version="13", extra=""):
    head = (
        "%s %s HTTP/1.1\r\n"
        "Host: %s\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: %s\r\n"
        % (method, path, host, key, version)
    )
    if origin is not None:
        head += "Origin: %s\r\n" % origin
    return (head + extra + "\r\n").encode()


def http_get(path="/", host="badge:8080"):
    return ("GET %s HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n"
            % (path, host)).encode()


def client_frame(opcode, payload=b"", fin=True, mask=b"\x37\xfa\x21\x3d",
                 masked=True):
    first = (0x80 if fin else 0) | opcode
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
        check(i + 2 <= len(data), "short frame header")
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
        frames.append((b0 & 0x0f, data[i:i + n]))
        i += n
    return frames


def read_until_closed(owner, token, limit=30):
    out = b""
    for _ in range(limit):
        out += pump(owner, token, 1)
        if zt.state(token) == 3 and out:
            break
    return out


def upgrade_peer(owner, token=None):
    if token is None:
        token = zt.connect(8080)
    check(token != 0, "connect queued")
    before = len(app.S["peers"])
    zt.send(token, ws_head())
    out = pump(owner, token, 8)
    eq(out, EXPECT_101, "101 switching protocols")
    eq(len(app.S["peers"]), before + 1, "peer registered")
    return token, app.S["peers"][-1]["peer"], out[len(EXPECT_101):]


# ---- cases ---------------------------------------------------------------


def case_page_fetch():
    fresh()
    owner = Owner().start()
    link_up(owner)
    token = zt.connect(8080)
    zt.send(token, http_get("/"))
    out = read_until_closed(owner, token)
    check(out.startswith(b"HTTP/1.1 200 OK\r\n"), "page status 200: %r" % (out[:32],))
    check(b"Content-Type: text/html" in out, "page is HTML")
    split = out.find(b"\r\n\r\n")
    check(split > 0, "page head terminator")
    body = out[split + 4:]
    check(b"ws://" in body and b"/ws" in body, "page has the ws URL path")
    low = body.lower()
    check(b"http://" not in low and b"https://" not in low,
          "page has no external http(s) reference")
    check(b"<script src" not in low, "page has no external script source")
    check(b"<link" not in low, "page has no link element")
    check(b"@import" not in low, "page has no CSS import")
    check(b"WebSocket" in body, "page opens WebSocket")
    check(b"binary" in body and b"onclick" in body, "page echoes text and binary")
    eq(stats()[H_BAD], 0, "no service defects")
    stop_owner(owner)


def case_text_binary_echo():
    fresh()
    owner = Owner().start()
    link_up(owner)
    token, guest, rest = upgrade_peer(owner)
    eq(rest, b"", "no frame before sending")
    zt.send(token, client_frame(1, b"hello"))
    out = pump(owner, token, 8)
    eq(decode_frames(out), [(1, b"hello")], "text echo")
    zt.send(token, client_frame(2, bytes(range(16))))
    out = pump(owner, token, 8)
    eq(decode_frames(out), [(2, bytes(range(16)))], "binary echo")
    check(not guest.closed, "peer stays open")
    eq(stats()[H_BAD], 0, "no service defects")
    stop_owner(owner)


def case_burst_ordered_echo():
    fresh()
    owner = Owner().start()
    link_up(owner)
    token, guest, rest = upgrade_peer(owner)
    eq(rest, b"", "peer clean")
    msgs = ["burst-%02d" % i for i in range(24)]
    burst = b""
    for raw in msgs:
        burst += client_frame(1, raw.encode())
    zt.send(token, burst)
    zt.limit(token, 3)
    expected = b""
    for raw in msgs:
        expected += bytes([0x81, len(raw)]) + raw.encode()
    out = b""
    for _ in range(2000):
        out += pump(owner, token, 1)
        if len(out) >= len(expected) and not app.S["peers"][0]["pending"]:
            break
    check(len(out) >= len(expected),
          "burst drained (%d of %d bytes)" % (len(out), len(expected)))
    eq(decode_frames(out[:len(expected)]),
       [(1, raw.encode()) for raw in msgs], "burst frames in order once")
    out += pump(owner, token, 4)
    eq(out[len(expected):], b"", "no duplicate frames after burst")
    eq(add_marker(owner, token), [(1, b"marker")], "peer usable after burst")
    eq(stats()[H_BAD], 0, "no service defects")
    stop_owner(owner)


def add_marker(owner, token):
    zt.limit(token, 0)
    zt.send(token, client_frame(1, b"marker"))
    out = b""
    for _ in range(10):
        out += pump(owner, token, 1)
        if out:
            break
    return decode_frames(out)


def case_eagain_backpressure():
    fresh()
    owner = Owner().start()
    link_up(owner)
    token, guest, rest = upgrade_peer(owner)
    eq(rest, b"", "peer clean")
    zt.pause(token, True)
    burst = (client_frame(1, b"first") + client_frame(1, b"second")
             + client_frame(1, b"third"))
    zt.send(token, burst)
    # The base step makes three attempts: the first echo leaves, the next two
    # hit EAGAIN. More than four attempts means a retry loop on EAGAIN.
    attempts = [0]
    real_send = app.send_frame

    def counted_send(peer, kind, data):
        attempts[0] += 1
        if attempts[0] > 4:
            raise Fail("eagain_backpressure: paused step send attempts exceeded 4")
        return real_send(peer, kind, data)

    app.send_frame = counted_send
    try:
        advance(owner, 1)
    finally:
        app.send_frame = real_send
    check(attempts[0] >= 1, "paused step attempted the first echo send")
    check(attempts[0] <= 4,
          "paused step send attempts bounded (%d)" % attempts[0])
    st = app.S["peers"][0]
    eq(len(st["pending"]), 2, "refused echoes kept pending")
    eq(st["pending"][0][1], "second", "first kept message is the second")
    eq(st["pending"][1][1], "third", "second kept message is the third")
    advance(owner, 1)
    eq(zt.output(token), b"", "paused transport took nothing")
    zt.pause(token, False)
    out = b""
    for _ in range(60):
        out += pump(owner, token, 1)
        if len(out) >= 22 and not st["pending"]:
            break
    eq(decode_frames(out),
       [(1, b"first"), (1, b"second"), (1, b"third")],
       "pending echoes drain in order after resume")
    eq(st["pending"], [], "pending drained")
    eq(stats()[H_BAD], 0, "no service defects")
    stop_owner(owner)


def case_reconnect_after_close():
    fresh()
    owner = Owner().start()
    link_up(owner)
    p1, g1, rest = upgrade_peer(owner)
    eq(rest, b"", "first peer clean")
    zt.send(p1, client_frame(1, b"one"))
    eq(decode_frames(pump(owner, p1, 8)), [(1, b"one")], "first echo")
    zt.send(p1, client_frame(8, (1000).to_bytes(2, "big")))
    out = pump(owner, p1, 10)
    frames = decode_frames(out)
    check(frames and frames[0] == (8, (1000).to_bytes(2, "big")),
          "close reply")
    eq(zt.state(p1), 3, "first transport closed")
    check(g1.closed, "first peer object stale")
    eq(len(app.S["peers"]), 0, "CLOSED removed the peer state")
    p2, g2, rest = upgrade_peer(owner)
    eq(rest, b"", "reconnected peer clean")
    zt.send(p2, client_frame(1, b"two"))
    eq(decode_frames(pump(owner, p2, 8)), [(1, b"two")], "reconnected echo")
    eq(len(app.S["peers"]), 1, "one live peer after reconnect")
    eq(stats()[H_BAD], 0, "no service defects")
    stop_owner(owner)


def case_fifth_peer_refused():
    fresh()
    owner = Owner().start()
    link_up(owner)
    tokens = []
    guests = []
    for i in range(4):
        token, guest, rest = upgrade_peer(owner)
        eq(rest, b"", "peer %d clean" % i)
        tokens.append(token)
        guests.append(guest)
    eq(len(app.S["peers"]), 4, "four durable peers registered")
    fifth = zt.connect(8080)
    check(fifth != 0, "fifth connect queued")
    zt.send(fifth, ws_head())
    out = read_until_closed(owner, fifth)
    check(out.startswith(b"HTTP/1.1 503 Service Unavailable\r\n"),
          "fifth refused 503: %r" % (out[:40],))
    check(b"Connection: close" in out, "fifth refusal closes")
    check(not out.startswith(b"HTTP/1.1 101"), "fifth not upgraded")
    eq(zt.state(fifth), 3, "fifth connection closed")
    eq(len(app.S["peers"]), 4, "existing four kept")
    for token in tokens:
        eq(zt.state(token), 2, "existing transport still open")
    for guest in guests:
        check(not guest.closed, "existing peer still live")
    for token, payload in ((tokens[0], b"a"), (tokens[3], b"d")):
        zt.send(token, client_frame(1, payload))
        eq(decode_frames(pump(owner, token, 8)), [(1, payload)],
           "existing peer still echoes")
    zt.close_peer(tokens[0])
    advance(owner, 2)
    eq(len(app.S["peers"]), 3, "departed peer freed its slot")
    token, guest, rest = upgrade_peer(owner)
    eq(rest, b"", "replacement peer clean")
    eq(len(app.S["peers"]), 4, "four peers again")
    eq(stats()[H_BAD], 0, "no service defects")
    stop_owner(owner)


def case_slow_reader_isolation():
    fresh()
    owner = Owner().start()
    link_up(owner)
    tokens = []
    guests = []
    for i in range(4):
        token, guest, rest = upgrade_peer(owner)
        eq(rest, b"", "peer %d clean" % i)
        tokens.append(token)
        guests.append(guest)
    p0 = tokens[0]
    g0 = guests[0]
    zt.pause(p0, True)
    zt.send(p0, client_frame(1, b"stall") + client_frame(1, b"stall2"))
    advance(owner, 2)
    eq(zt.output(p0), b"", "paused peer took nothing")
    eq(len(app.S["peers"][0]["pending"]), 1, "slow peer has app pending")
    start = zt.clock(0)
    fast = [b"", b"", b""]
    for i in (1, 2, 3):
        zt.send(tokens[i], client_frame(1, ("fast-%d" % i).encode()))
    for _ in range(6):
        advance(owner, 1)
        for j, idx in enumerate((1, 2, 3)):
            fast[j] += zt.output(tokens[idx])
    for j, idx in enumerate((1, 2, 3)):
        eq(decode_frames(fast[j]), [(1, ("fast-%d" % idx).encode())],
           "fast peer %d echoed while slow peer stalled" % idx)
    # First periodic tick: the slow peer is held in app pending, the rest see it.
    advance(owner, 1, 1000)
    for j, idx in enumerate((1, 2, 3)):
        ticks = decode_frames(zt.output(tokens[idx]))
        eq(ticks, [(1, b"tick 1")], "fast peer %d got tick 1" % idx)
    eq(zt.output(p0), b"", "paused peer got no bytes")
    eq(zt.state(p0), 2, "slow peer open before the stall deadline")
    check(not g0.closed, "slow peer object open before deadline")
    eq(len(app.S["peers"]), 4, "four peers still registered before deadline")
    zt.send(tokens[1], client_frame(1, b"still"))
    eq(decode_frames(pump(owner, tokens[1], 8)), [(1, b"still")],
       "fast peer keeps echoing while slow peer blocked")
    elapsed = zt.clock(0) - start
    remaining = STALL_MS - 1 - elapsed
    if remaining > 0:
        advance(owner, 1, remaining)
    eq(zt.state(p0), 2, "slow peer open just before the deadline")
    advance(owner, 1, 1)
    eq(zt.state(p0), 3, "slow peer closed at the stall deadline")
    check(g0.closed, "slow peer object closed at deadline")
    eq(len(app.S["peers"]), 3, "CLOSED removed the stalled peer")
    for idx in (1, 2, 3):
        zt.output(tokens[idx])
    advance(owner, 1, 2000)
    for j, idx in enumerate((1, 2, 3)):
        eq(decode_frames(zt.output(tokens[idx])), [(1, b"tick 3")],
           "remaining peer %d keeps getting ticks" % idx)
    eq(stats()[H_BAD], 0, "no service defects")
    stop_owner(owner)


def case_origin_route_refused():
    fresh()
    owner = Owner().start()
    link_up(owner)
    token = zt.connect(8080)
    zt.send(token, http_get("/nope"))
    out = read_until_closed(owner, token)
    check(out.startswith(b"HTTP/1.1 404 Not Found\r\n"),
          "unknown path 404: %r" % (out[:40],))
    eq(len(app.S["peers"]), 0, "no peer for unknown path")
    token = zt.connect(8080)
    zt.send(token, ws_head(origin="http://evil.example"))
    out = read_until_closed(owner, token)
    check(out.startswith(b"HTTP/1.1 403 Forbidden\r\n"),
          "bad origin refused: %r" % (out[:40],))
    check(b"Connection: close" in out, "bad origin refusal closes")
    eq(zt.state(token), 3, "bad origin connection closed")
    eq(len(app.S["peers"]), 0, "no peer for bad origin")
    token = zt.connect(8080)
    zt.send(token, ws_head(origin=None))
    out = read_until_closed(owner, token)
    check(out.startswith(b"HTTP/1.1 403 Forbidden\r\n"),
          "missing origin refused: %r" % (out[:40],))
    eq(len(app.S["peers"]), 0, "no peer for missing origin")
    token = zt.connect(8080)
    zt.send(token, ws_head(path="/chat"))
    out = read_until_closed(owner, token)
    check(out.startswith(b"HTTP/1.1 404 Not Found\r\n"),
          "wrong WS route 404: %r" % (out[:40],))
    eq(len(app.S["peers"]), 0, "no peer for wrong WS route")
    token, guest, rest = upgrade_peer(owner)
    eq(rest, b"", "valid same-origin upgrade still works")
    eq(stats()[H_BAD], 0, "no service defects")
    stop_owner(owner)


def case_clean_teardown_on_stop():
    fresh()
    owner = Owner().start()
    link_up(owner)
    tokens = []
    guests = []
    for i in range(2):
        token, guest, rest = upgrade_peer(owner)
        eq(rest, b"", "peer %d clean" % i)
        tokens.append(token)
        guests.append(guest)
    srv = app.S["server"]
    owner.stop()
    check(app.S["server"] is None, "server state cleared")
    eq(app.S["peers"], [], "peer state cleared")
    eq(_z.pending(), 0, "timer cancelled on stop")
    check(srv.closed, "server closed on stop")
    for guest in guests:
        check(guest.closed, "peer closed on stop")
    advance(owner, 4)
    for token in tokens:
        eq(zt.state(token), 3, "transport closed after stop")
    check(stats()[H_SRV_CLOSED] >= 1, "server close counted")
    check(stats()[H_PEERS_CLOSED] >= 2, "both peers counted closed")
    check(zt.tstats()[1] >= 1, "listener closed")
    advance(owner, 1, 5000)
    eq(_z.pending(), 0, "no timer after stop")
    eq(stats()[H_BAD], 0, "no service defects")


CASES = (
    ("page_fetch", case_page_fetch),
    ("text_binary_echo", case_text_binary_echo),
    ("burst_ordered_echo", case_burst_ordered_echo),
    ("eagain_backpressure", case_eagain_backpressure),
    ("reconnect_after_close", case_reconnect_after_close),
    ("fifth_peer_refused", case_fifth_peer_refused),
    ("slow_reader_isolation", case_slow_reader_isolation),
    ("origin_route_refused", case_origin_route_refused),
    ("clean_teardown_on_stop", case_clean_teardown_on_stop),
)

for name, fn in CASES:
    CASE[0] = name
    try:
        fn()
    except Fail as e:
        print("FAIL %s" % e)
        sys.exit(1)
    except Exception as e:  # noqa: BLE001
        print("FAIL %s: unexpected %r" % (name, e))
        if hasattr(sys, "print_exception"):
            sys.print_exception(e)
        sys.exit(1)
    print("case_%s: ok" % name)
print("live: ok")

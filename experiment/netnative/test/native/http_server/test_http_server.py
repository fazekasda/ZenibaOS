# SPDX-License-Identifier: Apache-2.0
# N68: the HTTP server binding (firmware/runtime/znet_http_server.c) on the
# zeniba-nethttp unix port, over the real N65 to N67 Rust modules through
# firmware/src/net/ffi/http_server.rs and a scripted transport model (_zhtest).
# Prints "case_<name>: ok" for each case and "http server: ok" last.
import gc
import sys

import _zhtest as zt

import znet

if sys.implementation._build != "zeniba-nethttp":
    raise SystemExit("wrong port: " + sys.implementation._build)

# The design example, copied verbatim from docs/network-design.md.
import znet

server = None

def start(ctx):
    znet.watch(ready)

def ready(ctx, handle):
    global server
    for event in znet.events(handle):
        if event.kind == znet.LINK_UP and server is None:
            server = znet.http_listen(port=8080, clients=4)
        elif event.kind == znet.REQUEST and event.source is server:
            req = event.value
            if req.method == "GET" and req.path == "/":
                req.reply(200, b"Hello from Tufty", content_type="text/plain")
            else:
                req.reply(404, b"Missing")
        elif event.kind == znet.CLOSED and event.source is server:
            server = None

# Host errno numbers (Linux).
EIO, EBADF, EAGAIN, ENOMEM, ENODEV, EINVAL, EADDRINUSE = 5, 9, 11, 12, 19, 22, 98

# hstats() indices.
H_SRV_OPEN, H_SRV_CLOSED, H_PEERS_OPEN, H_ACCEPTED, H_REFUSED = 0, 1, 2, 3, 4
H_REQUESTS, H_REJECTED, H_PEERS_CLOSED, H_TRANSPORT_CLOSES, H_DROPPED, H_BAD = 5, 6, 7, 8, 9, 10

CASE = ["start"]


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


def request_raw(method, path, headers="Host: t\r\n", body=b""):
    return ("%s %s HTTP/1.1\r\n%s\r\n" % (method, path, headers)).encode() + body


def output_of(peer):
    return zt.output(peer)


def stats():
    return zt.hstats()


def request_list(owner, store, reply=None):
    def on(e):
        if e.kind != znet.REQUEST:
            return
        r = e.value
        rec = {"req": r, "method": r.method, "path": r.path}
        store.append(rec)
        if reply is not None:
            reply(r, rec)

    return owner.start(on)


class BodyHarness:
    """Streams bodies with readinto() and replies once readinto() returns 0."""

    def __init__(self, buffer_size=7):
        self.buffer_size = buffer_size
        self.records = []
        self.pending = []
        self.buf = bytearray(buffer_size)

    def _pump(self, rec):
        req = rec["req"]
        while True:
            n = req.readinto(self.buf)
            if n is None:
                rec["none_seen"] = True
                return False
            if n == 0:
                rec["done"] = True
                rec["empty"] = req.readinto(bytearray(4))
                req.reply(200, b"ok")
                return True
            rec["body"] += bytes(self.buf[:n])

    def on(self, e):
        if e.kind != znet.REQUEST:
            return
        r = e.value
        rec = {
            "req": r,
            "method": r.method,
            "path": r.path,
            "body": bytearray(),
            "done": False,
            "none_seen": False,
        }
        self.records.append(rec)
        if r.path in ("/upload", "/len", "/large"):
            self.pending.append(rec)
            self._pump(rec)
        else:
            r.reply(200, b"ok")

    def wake(self):
        for rec in list(self.pending):
            if self._pump(rec):
                self.pending.remove(rec)


# ---- cases ---------------------------------------------------------------


def case_design_example():
    fresh()
    ctx = zt.launch(0, 1)
    zt.call(0, 1, start)
    zt.publish(1, znet.PHASE_UP, 0, 1, 1, 0)
    zt.dispatch(0)
    check(server is not None, "server created on LINK_UP")
    eq((server.port, server.clients, server.closed), (8080, 4, False), "server attributes")
    eq(server.port, 8080, "port")

    peer = zt.connect(8080)
    check(peer != 0, "connect queued")
    zt.send(peer, b"GET / HTTP/1.1\r\nHost: t\r\n\r\n")
    zt.step()
    zt.dispatch(0)
    zt.step()
    got = output_of(peer)
    want = (b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
            b"Content-Length: 16\r\nConnection: close\r\n\r\nHello from Tufty")
    eq(got, want, "Hello from Tufty response")
    eq(zt.state(peer), 3, "peer closed after reply")

    peer2 = zt.connect(8080)
    zt.send(peer2, b"GET /missing HTTP/1.1\r\nHost: t\r\n\r\n")
    zt.step()
    zt.dispatch(0)
    zt.step()
    eq(output_of(peer2),
       b"HTTP/1.1 404 Not Found\r\nContent-Length: 7\r\nConnection: close\r\n\r\nMissing",
       "404 response")

    server.close()
    check(server.closed, "server closed")
    zt.dispatch(0)
    check(server is None, "CLOSED event delivered and clears server")


def case_method_path_headers_and_body():
    fresh()
    values = []
    body = BodyHarness()

    def on(e):
        if e.kind != znet.REQUEST:
            return
        r = e.value
        rec = {
            "method": r.method,
            "path": r.path,
            "host": r.header("Host"),
            "x": r.header("x-test"),
            "missing": r.header("Nope"),
            "default": r.header("Nope", "fallback"),
            "req": r,
        }
        values.append(rec)
        if r.path in ("/upload", "/len"):
            rec.update({"body": bytearray(), "done": False, "none_seen": False})
            body.records.append(rec)
            body.pending.append(rec)
            body._pump(rec)
        else:
            r.reply(200, b"ok")

    owner = Owner().start(on, body.wake)
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    check(srv is not None, "listen")

    p1 = zt.connect(8080)
    zt.send(p1, b"GET /a/b?x=1 HTTP/1.1\r\nHost: example\r\nX-Test:  Value  \r\n\r\n")
    advance(owner, 2)
    eq(len(values), 1, "one request")
    v = values[0]
    eq((v["method"], v["path"]), ("GET", "/a/b"), "method and path")
    eq((v["host"], v["x"], v["missing"], v["default"]),
       ("example", "Value", None, "fallback"), "bounded header access")

    # Chunked body: REQUEST is delivered after the head, body bytes are
    # streamed through readinto(), and readiness wakes the owner.
    p2 = zt.connect(8080)
    zt.send(p2, b"POST /upload HTTP/1.1\r\nHost: t\r\nTransfer-Encoding: chunked\r\n\r\n")
    advance(owner, 2)
    eq(len(values), 2, "REQUEST delivered after the head")
    uv = values[1]
    eq(uv["method"], "POST", "POST method available at head")
    eq(uv["req"].readinto(bytearray(4)), None, "readinto returns None when no body byte is ready")
    uv["none_seen"] = True
    zt.send(p2, b"4\r\nabcd\r\n3\r\nxyz\r\n0\r\n\r\n")
    for _ in range(30):
        advance(owner, 1)
        if uv["done"]:
            break
    check(uv["done"], "chunked body completed after streaming")
    eq(uv["body"], b"abcdxyz", "chunked body decoded and read in pieces")
    eq(uv["empty"], 0, "readinto returns 0 at the end")

    # Content-Length body fed in pieces.
    p3 = zt.connect(8080)
    zt.send(p3, b"POST /len HTTP/1.1\r\nHost: t\r\nContent-Length: 9\r\n\r\n")
    advance(owner, 2)
    eq(len(values), 3, "Content-Length REQUEST delivered after head")
    lv = values[2]
    eq(lv["req"].readinto(bytearray(4)), None, "readinto None before Content-Length bytes")
    zt.send(p3, b"1234")
    for _ in range(10):
        advance(owner, 1)
        if len(lv["body"]) >= 4:
            break
    eq(bytes(lv["body"]), b"1234", "partial Content-Length body read")
    zt.send(p3, b"56789")
    for _ in range(30):
        advance(owner, 1)
        if lv["done"]:
            break
    check(lv["done"], "Content-Length body completed")
    eq(bytes(lv["body"]), b"123456789", "Content-Length body read in pieces")

    for p in (p1, p2, p3):
        out = b""
        for _ in range(20):
            advance(owner, 1)
            out += output_of(p)
            if b"HTTP/1.1 200 OK" in out:
                break
        check(b"HTTP/1.1 200 OK" in out, "reply sent")

    eq(stats()[H_REQUESTS], 3, "three requests counted")
    eq(stats()[H_BAD], 0, "no service defects")


def case_replies_head_and_bodyless():
    fresh()
    held = []

    def on(e):
        if e.kind != znet.REQUEST:
            return
        r = e.value
        path = r.path
        if path == "/small":
            r.reply(201, b"abc", content_type="text/plain; charset=utf-8")
            held.append(r)
        elif path == "/head":
            r.reply(200, b"hello")
        elif path == "/204":
            r.reply(204)
        elif path == "/304":
            r.reply(304)
        elif path == "/205":
            r.reply(205)
        elif path == "/hold":
            held.append(r)
        elif path == "/stream":
            r.reply(200, content_type="application/octet-stream", length=300)
            held.append(r)

    owner = Owner().start(on)
    owner.run(lambda: znet.http_listen(port=8080, clients=4))

    p = zt.connect(8080)
    zt.send(p, b"GET /small HTTP/1.1\r\nHost: t\r\n\r\n")
    zt.step()
    owner.dispatch()
    # The reply is queued but not sent yet: the request is already replied.
    raises_errno(EBADF, owner.run, lambda: held[0].reply(200, b"again"))
    raises_errno(EBADF, owner.run, lambda: held[0].header("Host"))
    zt.step()
    eq(output_of(p),
       b"HTTP/1.1 201 Created\r\nContent-Type: text/plain; charset=utf-8\r\n"
       b"Content-Length: 3\r\nConnection: close\r\n\r\nabc",
       "small reply")

    # HEAD declares the length but writes no body.
    p = zt.connect(8080)
    zt.send(p, b"HEAD /head HTTP/1.1\r\nHost: t\r\n\r\n")
    advance(owner, 2)
    eq(output_of(p),
       b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\n",
       "HEAD suppresses the body")

    # Bodyless statuses.
    for path, want in [
        ("/204", b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n"),
        ("/304", b"HTTP/1.1 304 Not Modified\r\nConnection: close\r\n\r\n"),
        ("/205", b"HTTP/1.1 205 Reset Content\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"),
    ]:
        p = zt.connect(8080)
        zt.send(p, request_raw("GET", path))
        advance(owner, 2)
        eq(output_of(p), want, "bodyless status " + path)

    # Invalid body on a bodyless status leaves the request awaiting a reply.
    p = zt.connect(8080)
    zt.send(p, request_raw("GET", "/hold"))
    advance(owner, 2)
    req = held[-1]
    raises(ValueError, owner.run, lambda: req.reply(204, b"x"))
    raises(ValueError, owner.run, lambda: req.reply(200, b"x", content_type=""))
    raises(ValueError, owner.run, lambda: req.reply(200, b"x", content_type=b""))
    owner.run(lambda: req.reply(200, b"ok"))
    advance(owner, 2)
    check(output_of(p).startswith(b"HTTP/1.1 200 OK"), "request still usable after invalid reply")

    # Declared-length streamed reply with short transport writes.
    p = zt.connect(8080)
    zt.send(p, request_raw("GET", "/stream"))
    advance(owner, 2)
    req = held[-1]
    payload = bytes((i * 7 + 3) & 0x7f for i in range(300))
    zt.limit(p, 7)
    raises_errno(EINVAL, owner.run, lambda: req.write(payload + b"x"))
    total = 0
    guard = 0
    while total < len(payload) and guard < 2000:
        guard += 1
        chunk = payload[total:total + 37]
        n = owner.run(lambda: req.write(chunk))
        total += n
        zt.step()
    eq(total, len(payload), "all declared bytes accepted")
    for _ in range(400):
        zt.step()
        if zt.state(p) == 3:
            break
    eq(zt.state(p), 3, "streamed peer closed after drain")
    eq(output_of(p),
       b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n"
       b"Content-Length: 300\r\nConnection: close\r\n\r\n" + payload,
       "streamed reply body")
    raises_errno(EBADF, owner.run, lambda: req.write(b"x"))
    raises_errno(EBADF, owner.run, lambda: req.reply(200))
    eq(stats()[H_BAD], 0, "no service defects")


def case_malformed_request():
    fresh()
    seen = []
    owner = request_list(Owner(), seen, lambda r, rec: r.reply(200, b"ok"))
    owner.run(lambda: znet.http_listen(port=8080, clients=4))

    p = zt.connect(8080)
    zt.send(p, b"GET / HTTP/1.1\r\nHost: t\r\nBad Header\r\n\r\n")
    advance(owner, 3)
    eq(len(seen), 0, "malformed request emits no REQUEST event")
    out = output_of(p)
    check(out.startswith(b"HTTP/1.1 400 Bad Request\r\n"), "error reply status")
    check(b"Connection: close\r\n" in out, "malformed reply closes")
    eq(zt.state(p), 3, "malformed peer closed")
    eq(stats()[H_REJECTED], 1, "one rejected request")
    eq(stats()[H_REQUESTS], 0, "no request counted")

    # Premature EOF on a partial head also rejects without a REQUEST event.
    p = zt.connect(8080)
    zt.send(p, b"GET / HTTP/1.1\r\nHost: t\r\n")
    advance(owner, 1)
    zt.eof(p)
    advance(owner, 3)
    eq(len(seen), 0, "truncated request emits no REQUEST event")
    check(output_of(p).startswith(b"HTTP/1.1 400 Bad Request\r\n"), "truncated error reply")
    eq(stats()[H_REJECTED], 2, "two rejected requests")
    eq(stats()[H_BAD], 0, "no service defects")


def case_concurrency_and_transient():
    fresh()
    held = {}
    seen = []

    def on(e):
        if e.kind != znet.REQUEST:
            return
        r = e.value
        seen.append(r.path)
        held[r.path] = r

    owner = Owner().start(on)
    owner.run(lambda: znet.http_listen(port=8080, clients=4))

    peers = []
    paths = ["/hold0", "/hold1", "/hold2", "/hold3"]
    for path in paths:
        p = zt.connect(8080)
        peers.append(p)
        zt.send(p, request_raw("GET", path))
    advance(owner, 2)
    eq(sorted(seen), sorted(paths), "four durable requests")
    eq(stats()[H_ACCEPTED], 4, "four durable peers accepted")

    extra = zt.connect(8080)
    zt.send(extra, request_raw("GET", "/transient"))
    advance(owner, 2)
    eq(sorted(seen), sorted(paths + ["/transient"]), "transient slot accepted fifth peer")
    eq(stats()[H_ACCEPTED], 5, "five peers accepted")

    refused = zt.connect(8080)
    zt.send(refused, request_raw("GET", "/sixth"))
    advance(owner, 2)
    eq(sorted(seen), sorted(paths + ["/transient"]), "sixth peer has no REQUEST event")
    eq(stats()[H_REFUSED], 1, "sixth peer refused")
    eq(zt.state(refused), 3, "refused connection closed")
    eq(stats()[H_PEERS_OPEN], 5, "no peer table leak")

    for p, path in zip(peers + [extra], paths + ["/transient"]):
        body = path.encode()
        owner.run(lambda path=path, body=body: held[path].reply(200, body))
    for _ in range(3):
        advance(owner, 1)
    for p, path in zip(peers + [extra], paths + ["/transient"]):
        out = output_of(p)
        check(out.endswith(path.encode()), "peer gets its own reply: " + path)
        check(out.startswith(b"HTTP/1.1 200 OK\r\n"), "status for " + path)
    eq(stats()[H_BAD], 0, "no service defects")


def case_stale_generations_and_peer_close():
    fresh()
    seen = []

    def on(e):
        if e.kind == znet.REQUEST:
            seen.append(e.value)

    owner = Owner().start(on)
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    p1 = zt.connect(8080)
    zt.send(p1, request_raw("GET", "/old"))
    advance(owner, 2)
    eq(len(seen), 1, "old request delivered")
    req1 = seen[0]
    eq(req1.path, "/old", "old path")

    # Service restart: every old request token is stale even if slots repeat.
    zt.restart()
    check(srv.closed, "old server closed by service restart")
    raises_errno(EBADF, owner.run, lambda: req1.reply(200, b"late"))
    raises_errno(EBADF, owner.run, lambda: req1.header("Host"))
    raises_errno(EBADF, owner.run, lambda: req1.readinto(bytearray(2)))
    eq(output_of(p1), b"", "stale reply wrote nothing")
    eq(stats()[H_BAD], 0, "no service defects")

    srv2 = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    check(not srv2.closed, "new server after restart")
    p2 = zt.connect(8080)
    zt.send(p2, request_raw("GET", "/new"))
    advance(owner, 2)
    eq(len(seen), 2, "new request delivered")
    req2 = seen[1]
    eq(req2.path, "/new", "new path")
    raises_errno(EBADF, owner.run, lambda: req1.reply(200, b"late2"))
    owner.run(lambda: req2.reply(200, b"new"))
    advance(owner, 2)
    eq(output_of(p2),
       b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nConnection: close\r\n\r\nnew",
       "only new peer got new reply")
    eq(output_of(p1), b"", "old peer still received nothing")

    # Reply after the peer's TCP close callback is rejected.
    p3 = zt.connect(8080)
    zt.send(p3, request_raw("GET", "/wait"))
    advance(owner, 2)
    eq(len(seen), 3, "third request delivered")
    req3 = seen[2]
    zt.close_peer(p3)
    raises_errno(EBADF, owner.run, lambda: req3.reply(200, b"nope"))
    raises_errno(EBADF, owner.run, lambda: req3.method)
    raises_errno(EBADF, owner.run, lambda: req3.close())
    eq(output_of(p3), b"", "nothing sent after peer close")

    # Request.close() aborts the peer and makes later calls EBADF.
    p4 = zt.connect(8080)
    zt.send(p4, request_raw("GET", "/close"))
    advance(owner, 2)
    eq(len(seen), 4, "fourth request delivered")
    req4 = seen[3]
    owner.run(lambda: req4.close())
    eq(zt.state(p4), 3, "request close closed the transport")
    raises_errno(EBADF, owner.run, lambda: req4.reply(200))
    raises_errno(EBADF, owner.run, lambda: req4.close())
    eq(stats()[H_BAD], 0, "no service defects")


def case_server_close_frees_peers():
    fresh()
    seen = []
    closed = []

    def on(e):
        if e.kind == znet.REQUEST:
            seen.append(e.value)
        elif e.kind == znet.CLOSED:
            closed.append(e)

    owner = Owner().start(on)
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    p1 = zt.connect(8080)
    p2 = zt.connect(8080)
    zt.send(p1, request_raw("GET", "/a"))
    zt.send(p2, request_raw("GET", "/b"))
    advance(owner, 2)
    eq(len(seen), 2, "two requests pending")
    eq(stats()[H_PEERS_OPEN], 2, "two peers open")

    srv.close()
    check(srv.closed, "server closed")
    eq(stats()[H_SRV_CLOSED], 1, "server close counted")
    eq(stats()[H_PEERS_CLOSED], stats()[H_PEERS_OPEN], "all peers freed")
    eq(zt.state(p1), 3, "first peer closed")
    eq(zt.state(p2), 3, "second peer closed")
    for req in seen:
        raises_errno(EBADF, owner.run, lambda req=req: req.reply(200))
    eq(stats()[H_BAD], 0, "no service defects")

    zt.dispatch(0)
    eq(len(closed), 1, "one CLOSED event")
    check(closed[0].source is srv and closed[0].value is None and closed[0].error == 0,
          "CLOSED event fields")
    srv.close()
    zt.dispatch(0)
    eq(len(closed), 1, "second close emits no event")

    srv2 = owner.run(lambda: znet.http_listen(port=8081, clients=2))
    eq((srv2.port, srv2.clients), (8081, 2), "new server after close")
    srv2.close()
    zt.dispatch(0)
    eq(len(closed), 2, "second server CLOSED event")
    check(closed[1].source is srv2, "second server source")
    eq(stats()[H_BAD], 0, "no service defects")


def case_arguments_and_lifecycle():
    fresh(False)
    owner = Owner().start(lambda e: None)
    raises_errno(ENODEV, owner.run, lambda: znet.http_listen(port=8080, clients=4))

    fresh()
    owner = Owner().start(lambda e: None)
    for bad in [lambda: znet.http_listen(port=0), lambda: znet.http_listen(port=65536),
                lambda: znet.http_listen(clients=0), lambda: znet.http_listen(clients=5)]:
        raises(ValueError, owner.run, bad)
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=1))
    eq((srv.port, srv.clients, srv.closed), (8080, 1, False), "attributes")
    raises_errno(EADDRINUSE, owner.run, lambda: znet.http_listen(port=8080))
    raises_errno(EBADF, Owner(1, 1).start(lambda e: None).run, lambda: srv.close())

    # Four server slots; a fifth is refused and nothing is leaked.
    extra = []
    for i in range(3):
        extra.append(owner.run(lambda p=8081 + i: znet.http_listen(port=p)))
    raises_errno(ENOMEM, owner.run, lambda: znet.http_listen(port=8084))
    for s in [srv] + extra:
        s.close()
    for _ in range(3):
        zt.dispatch(0)
    eq(stats()[H_SRV_OPEN], 4, "four servers opened")
    eq(stats()[H_SRV_CLOSED], 4, "four servers closed")
    eq(stats()[H_BAD], 0, "no service defects")


def case_keep_alive_and_pipelining():
    fresh()
    seen = []

    def on(e):
        if e.kind != znet.REQUEST:
            return
        r = e.value
        seen.append(r.path)
        r.reply(200, r.path.encode(), keep_alive=True)

    owner = Owner().start(on)
    owner.run(lambda: znet.http_listen(port=8080, clients=4))

    # Sequential keep-alive on one peer.
    p = zt.connect(8080)
    for path in (b"/one", b"/two"):
        zt.send(p, request_raw("GET", path.decode()))
        out = b""
        for _ in range(10):
            advance(owner, 1)
            out += output_of(p)
            if out:
                break
        eq(out,
           b"HTTP/1.1 200 OK\r\nContent-Length: " + b"%d" % len(path) +
           b"\r\n\r\n" + path,
           "keep-alive reply " + path.decode())
        eq(zt.state(p), 2, "peer stays open after keep-alive")

    # Pipelined requests: both are answered in order on the same peer.
    p2 = zt.connect(8080)
    zt.send(p2, request_raw("GET", "/a") + request_raw("GET", "/b"))
    got = b""
    for _ in range(20):
        advance(owner, 1)
        got += output_of(p2)
        if got.count(b"HTTP/1.1 200 OK") == 2:
            break
    eq(got,
       b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n/a"
       b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n/b",
       "two pipelined replies in order")
    eq(zt.state(p2), 2, "pipelined peer stays open")

    # Eighth request is forced to close even with keep_alive=True.
    p3 = zt.connect(8080)
    for i in range(1, 9):
        zt.send(p3, request_raw("GET", "/%d" % i))
        out = b""
        for _ in range(20):
            advance(owner, 1)
            out += output_of(p3)
            if out:
                break
        if i < 8:
            check(b"Connection: close\r\n" not in out, "request %d kept alive" % i)
            eq(zt.state(p3), 2, "peer open after request %d" % i)
        else:
            check(b"Connection: close\r\n" in out, "eighth reply closes")
            for _ in range(20):
                zt.step()
                if zt.state(p3) == 3:
                    break
            eq(zt.state(p3), 3, "peer closed after eighth reply")
    eq(stats()[H_BAD], 0, "no service defects")


def case_streamed_close_and_finalisers():
    fresh()
    seen = {}
    closed = []

    def on(e):
        if e.kind == znet.REQUEST:
            r = e.value
            seen[r.path] = r
            if r.path == "/stream":
                r.reply(200, length=100)
        elif e.kind == znet.CLOSED:
            closed.append(e)

    owner = Owner().start(on)
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))

    # reply(length=N) then close aborts the failed stream instead of EBADF.
    p = zt.connect(8080)
    zt.send(p, request_raw("GET", "/stream"))
    advance(owner, 2)
    req = seen["/stream"]
    owner.run(lambda: req.close())
    eq(zt.state(p), 3, "streamed request.close aborted the peer")
    raises_errno(EBADF, owner.run, lambda: req.write(b"x"))
    raises_errno(EBADF, owner.run, lambda: req.close())
    eq(stats()[H_BAD], 0, "no service defects")

    # Server finaliser closes listener and peers without a CLOSED event.
    srv2 = owner.run(lambda: znet.http_listen(port=8081, clients=1))
    p2 = zt.connect(8081)
    zt.send(p2, request_raw("GET", "/wait"))
    advance(owner, 2)
    owner.run(lambda: srv2.__del__())
    check(srv2.closed, "__del__ closed server")
    eq(zt.state(p2), 3, "__del__ closed peer")
    eq(stats()[H_SRV_CLOSED], 1, "finaliser counted server close")
    zt.dispatch(0)
    eq(len(closed), 0, "__del__ queues no CLOSED event")

    # Dropping an unreplied Request finalises it and frees the peer slot.
    drops = []

    def drop_on(e):
        if e.kind == znet.REQUEST:
            drops.append(1)

    owner2 = Owner(1, 1).start(drop_on)
    owner2.run(lambda: znet.http_listen(port=8082, clients=1))
    p3 = zt.connect(8082)
    zt.send(p3, request_raw("GET", "/drop"))
    advance(owner2, 2)
    eq(len(drops), 1, "request delivered before drop")
    gc.collect()
    gc.collect()
    eq(zt.state(p3), 3, "dropped Request finaliser closed its peer")
    eq(stats()[H_PEERS_CLOSED], stats()[H_PEERS_OPEN], "finaliser freed every peer slot")
    eq(stats()[H_BAD], 0, "no service defects")
    srv.close()


def case_body_size_and_413():
    fresh()
    body = BodyHarness(buffer_size=11)
    owner = Owner().start(body.on, body.wake)
    owner.run(lambda: znet.http_listen(port=8080, clients=4))

    # Over the 64 KiB limit is refused with 413 before any REQUEST event.
    p = zt.connect(8080)
    zt.send(p, b"POST /large HTTP/1.1\r\nHost: t\r\nContent-Length: 65537\r\n\r\n")
    advance(owner, 3)
    out = output_of(p)
    check(out.startswith(b"HTTP/1.1 413 "), "413 status for oversized Content-Length")
    check(b"Connection: close\r\n" in out, "413 closes the peer")
    eq(len(body.records), 0, "oversized request emits no REQUEST")
    eq(stats()[H_REJECTED], 1, "oversized request rejected")
    for _ in range(10):
        zt.step()
        if zt.state(p) == 3:
            break
    eq(zt.state(p), 3, "oversized peer closed")

    # Exactly 64 KiB streams through the bounded per-peer buffer.
    data = bytes((i * 13 + 7) & 0xff for i in range(65536))
    p2 = zt.connect(8080)
    zt.send(p2, b"POST /large HTTP/1.1\r\nHost: t\r\nContent-Length: 65536\r\n\r\n")
    advance(owner, 2)
    eq(len(body.records), 1, "64 KiB request delivered after head")
    rec = body.records[0]
    off = 0
    while off < len(data):
        chunk = data[off:off + 4096]
        zt.send(p2, chunk)
        off += len(chunk)
        for _ in range(12):
            advance(owner, 1)
            if rec["done"]:
                break
    for _ in range(40):
        advance(owner, 1)
        if rec["done"]:
            break
    check(rec["done"], "64 KiB body finished streaming")
    eq(len(rec["body"]), 65536, "64 KiB body length")
    eq(bytes(rec["body"][:16]), data[:16], "64 KiB body first bytes")
    eq(bytes(rec["body"][-16:]), data[-16:], "64 KiB body last bytes")
    out = b""
    for _ in range(20):
        advance(owner, 1)
        out += output_of(p2)
        if b"HTTP/1.1 200 OK" in out:
            break
    check(out.startswith(b"HTTP/1.1 200 OK"), "64 KiB reply sent")
    eq(stats()[H_BAD], 0, "no service defects")


def case_events_overflow_and_resignal():
    fresh()
    owner = Owner(0, 1)
    calls = []
    seen = []

    def cb(ctx, handle):
        evs = znet.events(handle, 1)
        calls.append([e.kind for e in evs])
        for e in evs:
            if e.kind == znet.REQUEST:
                seen.append(e.value)

    def starter(ctx):
        owner.handle = znet.watch(cb)

    zt.call(0, 1, starter)
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    zt.publish(1, znet.PHASE_UP, 0, 1, 1, 0)
    p = zt.connect(8080)
    zt.send(p, request_raw("GET", "/later"))
    zt.step()
    # limit=1 takes the link snapshot first; znht_append_events(...,0) must
    # re-signal so the queued REQUEST arrives on the next callback with no new
    # external signal.
    zt.dispatch(0)
    eq(len(calls), 2, "two callbacks without a new external signal")
    eq(calls[0], [znet.LINK_UP], "first callback took the link record")
    eq(calls[1], [znet.REQUEST], "second callback delivered the pending REQUEST")
    eq(len(seen), 1, "one request delivered")
    owner.run(lambda: seen[0].reply(200, b"ok"))
    advance(owner, 3)
    check(output_of(p).startswith(b"HTTP/1.1 200 OK"), "resignalled request replied")
    srv.close()
    zt.dispatch(0)

    # Event queue overflow is bounded, counts drops, and drains cleanly.
    fresh()
    owner = Owner().start(lambda e: None)
    eq(zt.fill_events(0, 1, 17), 16, "queue holds 16 events")
    eq(stats()[H_DROPPED], 1, "17th event dropped and counted")
    eq(owner.run(lambda: len(znet.events(owner.handle))), 0, "invalid fill events drain")
    eq(zt.fill_events(0, 1, 16), 16, "queue accepts again after drain")
    eq(owner.run(lambda: len(znet.events(owner.handle))), 0, "drained again")
    eq(stats()[H_BAD], 0, "no service defects")


def case_cross_core_interleave():
    fresh()
    seen = {}
    got = []

    def on(e):
        if e.kind == znet.REQUEST:
            seen[e.value.path] = e.value

    # Worker slot 1 owns the server; core 0 runs step and close.
    owner = Owner(1, 2).start(on)
    owner.run(lambda: znet.http_listen(port=8080, clients=4))
    p1 = zt.connect(8080)
    zt.send(p1, request_raw("GET", "/worker"))
    advance(owner, 2)
    eq(len(seen), 1, "worker request delivered")
    req = seen["/worker"]

    # Interleave a worker-slot reply inside a core-0 transport recv callback.
    def worker_reply(ctx):
        got.append(("reply", zt.lock_depth()))
        req.reply(200, b"from worker")

    p2 = zt.connect(8080)
    zt.send(p2, request_raw("GET", "/other"))
    zt.hook(1, 1, 2, worker_reply)
    zt.step()
    ran, depth = zt.hook_state()
    check(ran, "worker reply hook ran during core0 step")
    eq(depth, 0, "no port lock held across transport recv callback")
    out = b""
    for _ in range(10):
        zt.step()
        out += output_of(p1)
        if zt.state(p1) == 3:
            break
    eq(out,
       b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\nConnection: close\r\n\r\nfrom worker",
       "interleaved worker reply completed")

    # Interleave a worker call inside a core-0 transport close callback: the
    # peer is already detached, so close/reply fail cleanly with EBADF and the
    # synchronous znht_conn_closed() from t_close is idempotent.
    p3 = zt.connect(8080)
    zt.send(p3, request_raw("GET", "/closing"))
    advance(owner, 2)
    req3 = seen["/closing"]
    errors = []

    def worker_close(ctx):
        got.append(("close", zt.lock_depth()))
        try:
            req3.close()
        except OSError as e:
            errors.append(e.args[0])

    zt.hook(3, 1, 2, worker_close)
    zt.owner_stopped(1, 2)
    ran, depth = zt.hook_state()
    check(ran, "worker close hook ran during core0 close")
    eq(depth, 0, "no port lock held across transport close callback")
    eq(errors, [EBADF], "worker call during close sees stale peer")
    eq(stats()[H_BAD], 0, "no service defects")
    eq(zt.state(p3), 3, "peer closed")


def case_teardown_lifecycle():
    # znht_owner_stopped closes only the stopped owner's server and peers.
    fresh()
    seen = []
    closed = []

    def on(e):
        if e.kind == znet.REQUEST:
            seen.append(e.value)
        elif e.kind == znet.CLOSED:
            closed.append(e)

    owner = Owner(1, 1).start(on)
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    p = zt.connect(8080)
    zt.send(p, request_raw("GET", "/stop"))
    advance(owner, 2)
    eq(len(seen), 1, "owner request delivered")
    zt.owner_stopped(1, 1)
    check(srv.closed, "owner_stopped closed the server")
    eq(zt.state(p), 3, "owner_stopped closed the peer")
    raises_errno(EBADF, owner.run, lambda: seen[0].reply(200, b"late"))
    eq(stats()[H_SRV_CLOSED], 1, "owner_stopped counted server close")
    eq(stats()[H_PEERS_CLOSED], stats()[H_PEERS_OPEN], "owner_stopped freed peers")
    eq(len(closed), 0, "owner_stopped clears the event queue")

    # znht_shutdown closes everything, clears queues, then a new service works.
    fresh()
    seen = []
    closed = []
    owner = Owner().start(on)
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    p = zt.connect(8080)
    zt.send(p, request_raw("GET", "/shutdown"))
    advance(owner, 2)
    eq(len(seen), 1, "shutdown request delivered")
    zt.shutdown()
    check(srv.closed, "shutdown closed the server")
    eq(zt.state(p), 3, "shutdown closed the peer")
    raises_errno(EBADF, owner.run, lambda: seen[0].reply(200, b"late"))
    eq(len(closed), 0, "shutdown clears the event queue")
    srv2 = owner.run(lambda: znet.http_listen(port=8081, clients=2))
    p2 = zt.connect(8081)
    zt.send(p2, request_raw("GET", "/after"))
    advance(owner, 2)
    eq(len(seen), 2, "request delivered after shutdown")
    owner.run(lambda: seen[1].reply(200, b"after"))
    advance(owner, 2)
    out = output_of(p2)
    check(out.endswith(b"after"), "reply after shutdown")
    srv2.close()
    zt.dispatch(0)

    # znht_reset closes everything and clears statistics.
    fresh()
    seen = []
    owner = Owner().start(on)
    srv = owner.run(lambda: znet.http_listen(port=8080, clients=4))
    p = zt.connect(8080)
    zt.send(p, request_raw("GET", "/reset"))
    advance(owner, 2)
    eq(len(seen), 1, "reset request delivered")
    zt.restart()
    check(srv.closed, "reset closed the server")
    eq(zt.state(p), 3, "reset closed the peer")
    raises_errno(EBADF, owner.run, lambda: seen[0].reply(200, b"late"))
    eq(stats(), (0,) * 11, "reset cleared every statistic")
    srv2 = owner.run(lambda: znet.http_listen(port=8080, clients=2))
    p2 = zt.connect(8080)
    zt.send(p2, request_raw("GET", "/fresh"))
    advance(owner, 2)
    eq(len(seen), 2, "request delivered after reset")
    owner.run(lambda: seen[1].reply(200, b"fresh"))
    advance(owner, 2)
    check(output_of(p2).endswith(b"fresh"), "reply after reset")
    srv2.close()
    zt.dispatch(0)


CASES = [
    case_design_example,
    case_method_path_headers_and_body,
    case_replies_head_and_bodyless,
    case_malformed_request,
    case_concurrency_and_transient,
    case_stale_generations_and_peer_close,
    case_server_close_frees_peers,
    case_arguments_and_lifecycle,
    case_keep_alive_and_pipelining,
    case_streamed_close_and_finalisers,
    case_body_size_and_413,
    case_events_overflow_and_resignal,
    case_cross_core_interleave,
    case_teardown_lifecycle,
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
print("http server: ok")

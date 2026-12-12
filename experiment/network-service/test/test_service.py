# SPDX-License-Identifier: Apache-2.0
"""Unit tests of zeniba_net.Service with a scripted transport and a manual
clock. They cover the contract that does not need a real TLS server: event
delivery under a full queue, generation checks, ownership, bounds, HTTP
parsing, deadlines and resource release on every path."""

from __future__ import annotations

import hashlib
import sys
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import zeniba_net as zn  # noqa: E402
from host_rig import FakeSupervisor  # noqa: E402

WORKER = (1, 1)
HEAD_OK = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nX-Zeniba-Body-Sha256: abc\r\n\r\n"


class Conn:
    def __init__(self, script):
        self.script = list(script)
        self.sent = b""
        self.closed = False
        self.close_calls = 0
        self.reads = []
        self.pressure = False  # every send would block, as under lwIP queue pressure
        self.sends = 0


class Tls:
    """A TLS wrapper that behaves like the pinned modtls: close() closes the
    wrapped socket, unless a failed asynchronous handshake already dropped
    the reference (sock = None) before raising."""

    def __init__(self, conn):
        self.conn = conn
        self.sock = conn
        self.closed = False

    def fail_handshake(self, exc):
        self.sock = None
        raise exc


class ScriptPort:
    """Every connection replays `script`: bytes, None (would block), b""
    (end of stream) or an exception instance, one item per recv call."""

    def __init__(self, script=(), year=2026):
        self.now = 1000
        self.year = year
        self.script = script
        self.up = True
        self.conns = []
        self.dns = {}
        self.dns_result = (1, "10.0.0.2")
        self.dns_cancelled = 0
        self.connect_ok = True
        self.send_block = 0
        self.pressure = []  # per new connection: True puts it under send pressure
        self.wrap = False  # wrap_tls returns a Tls object instead of the Conn
        self.handshake_error = None  # with wrap: the first send fails like modtls

    def ticks_ms(self):
        return self.now

    def ticks_us(self):
        return self.now * 1000

    @staticmethod
    def ticks_add(t, d):
        return t + d

    @staticmethod
    def ticks_diff(a, b):
        return a - b

    ticks_diff_us = ticks_diff

    def utc_year(self):
        return self.year

    @staticmethod
    def allocate_lock():
        return threading.Lock()

    def join(self, config):
        pass

    def leave(self):
        self.up = False

    def link_up(self):
        return self.up

    def join_failed(self):
        return False

    def dns_start(self, host):
        token = len(self.dns) + 1
        self.dns[token] = host
        return token

    def dns_poll(self, token):
        return self.dns_result

    def dns_cancel(self, token):
        self.dns_cancelled += 1

    def connect(self, addr, port):
        c = Conn(self.script)
        if self.pressure:
            c.pressure = self.pressure.pop(0)
        self.conns.append(c)
        return c

    def connected(self, c):
        if not self.connect_ok:
            raise ConnectionRefusedError(111, "refused")
        return True

    def wrap_tls(self, c, host, ca):
        c.host = host
        return Tls(c) if self.wrap else c

    def send(self, c, data):
        if isinstance(c, Tls):
            if self.handshake_error is not None:
                c.fail_handshake(self.handshake_error)
            c = c.conn
        c.sends += 1
        if c.pressure:
            return None
        if self.send_block:
            self.send_block -= 1
            return None
        c.sent += data
        return len(data)

    def recv(self, c, n):
        if isinstance(c, Tls):
            c = c.conn
        if not c.script:
            return None
        item = c.script[0]
        if isinstance(item, BaseException):
            c.script.pop(0)
            raise item
        if item is None or item == b"":
            c.script.pop(0)
            return item
        out, rest = item[:n], item[n:]
        if rest:
            c.script[0] = rest
        else:
            c.script.pop(0)
        c.reads.append(n)
        return out

    def close(self, c):
        if isinstance(c, Tls):
            c.closed = True
            if c.sock is not None:
                c.sock = None
                self.close(c.conn)
            return
        c.closed = True
        c.close_calls += 1

    def classify(self, e, phase):
        if phase == zn.CONNECTING:
            return zn.ERR_CONNECT, 0
        if phase == zn.HANDSHAKE:
            return zn.ERR_TLS, 0
        return zn.ERR_IO, 0


class Sup(FakeSupervisor):
    """FakeSupervisor with the worker occupying slot 1, generation 1, and a
    configurable queue depth. Events stay queued until take()."""

    def __init__(self, depth=8):
        super().__init__()
        self.DEPTH = depth
        self.generation = [0, 1]
        self.instances = [None, object()]

    def take(self, slot=1):
        q, self.queues[slot] = self.queues[slot], []
        return [(k, a) for _g, k, a in q]

    def as_worker(self, fn, *args, **kw):
        self.local.ctx = WORKER
        try:
            return fn(*args, **kw)
        finally:
            self.local.ctx = None


def make(script=(), depth=8, **kw):
    port = ScriptPort(script, **kw)
    sv = Sup(depth)
    svc = zn.Service(port, sv)
    svc.configure({"ssid": "x"}, b"ca")
    svc.link = zn.LINK_UP
    return port, sv, svc


def body(n):
    return bytes((i * 7) & 0xFF for i in range(n))


def chunked(data, sizes):
    """Encodes data as chunked transfer-coding: chunks cycle through `sizes`,
    each as `<hex size>CRLF<piece>CRLF`, ending with the 0 chunk."""
    out = bytearray()
    i = 0
    k = 0
    while i < len(data):
        piece = data[i : i + sizes[k % len(sizes)]]
        out += b"%x\r\n" % len(piece) + piece + b"\r\n"
        i += len(piece)
        k += 1
    out += b"0\r\n\r\n"
    return bytes(out)


def run(port, svc, steps=50, ms=10):
    for _ in range(steps):
        svc.poll()
        port.now += ms


def ends(events):
    return [(zn.end_id(a), zn.end_code(a)) for k, a in events if k == zn.EV_END]


class ServiceTests(unittest.TestCase):
    def open(self, sv, svc, url="https://h.test:8443/paced/x", **kw):
        return sv.as_worker(svc.open, url, **kw)

    def read_all(self, sv, t, size=97):
        out = bytearray()
        buf = bytearray(size)
        while True:
            n = sv.as_worker(t.readinto, buf)
            if not n:
                return bytes(out)
            out += buf[:n]

    def test_good_transfer_ends_once_after_drain(self):
        data = body(5000)
        port, sv, svc = make([HEAD_OK % 5000 + data[:100], None, data[100:3000], data[3000:], b""])
        t = self.open(sv, svc, buffer=512)
        got = bytearray()
        events = []
        for _ in range(400):
            svc.poll()
            port.now += 10
            evs = sv.take()
            events += evs
            if any(k == zn.EV_READABLE for k, _ in evs):
                got += self.read_all(sv, t)
        self.assertEqual(bytes(got), data)
        self.assertEqual(ends(events), [(t.id, zn.OK)])
        self.assertEqual(t.result(), (zn.OK, 5000))
        self.assertEqual(t.header("X-Zeniba-Body-Sha256"), "abc")
        sent = port.conns[0].sent.decode()
        self.assertTrue(sent.startswith("GET /paced/x HTTP/1.1\r\nHost: h.test\r\n"))
        self.assertIn("Connection: close", sent)
        # Bounded reads: never more than the free ring space, the step or
        # what the body still needs.
        self.assertTrue(all(n <= 512 for n in port.conns[0].reads))
        self.assertLessEqual(svc.stats["buffer_peak"], 512)
        self.assertTrue(port.conns[0].closed)
        self.assertEqual(svc.stats["sockets_open"], 0)
        sv.as_worker(t.close)
        svc.poll()
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["double_end"], 0)

    CHUNKED_HEAD = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nX-Zeniba-Body-Sha256: abc\r\n\r\n"
    CHUNK_SIZES = [1, 7, 100, 511, 512, 513, 2000]

    def test_chunked_transfer(self):
        data = body(5000)
        resp = self.CHUNKED_HEAD + chunked(data, self.CHUNK_SIZES)
        script = [resp[i : i + 333] for i in range(0, len(resp), 333)] + [b""]
        port, sv, svc = make(script)
        t = self.open(sv, svc, buffer=512)
        got = bytearray()
        events = []
        for _ in range(400):
            svc.poll()
            port.now += 10
            evs = sv.take()
            events += evs
            if any(k == zn.EV_READABLE for k, _ in evs):
                got += self.read_all(sv, t)
        self.assertEqual(bytes(got), data)
        self.assertEqual(ends(events), [(t.id, zn.OK)])
        self.assertEqual(t.result(), (zn.OK, 5000))
        self.assertEqual(t.header("X-Zeniba-Body-Sha256"), "abc")
        self.assertTrue(all(n <= 512 for n in port.conns[0].reads))
        self.assertLessEqual(svc.stats["buffer_peak"], 512)
        self.assertTrue(port.conns[0].closed)
        self.assertEqual(svc.stats["sockets_open"], 0)
        self.assertEqual(svc.stats["double_end"], 0)

    def test_chunked_one_byte_reads(self):
        # The same response one byte per recv: every decoder state must
        # survive being entered and left a byte at a time.
        data = body(5000)
        resp = self.CHUNKED_HEAD + chunked(data, self.CHUNK_SIZES)
        script = [resp[i : i + 1] for i in range(len(resp))] + [b""]
        port, sv, svc = make(script)
        t = self.open(sv, svc, buffer=512)
        got = bytearray()
        for _ in range(len(script) + 20):
            svc.poll()
            port.now += 1
            got += self.read_all(sv, t)
            if t.ended:
                break
        self.assertEqual(bytes(got), data)
        self.assertEqual(t.result(), (zn.OK, 5000))

    def test_end_waits_for_drain_and_survives_full_queue(self):
        port, sv, svc = make([HEAD_OK % 10 + body(10), b""], depth=1)
        t = self.open(sv, svc)
        # Fill the worker's queue with something else.
        sv.post(1, 1, 1, 0)
        run(port, svc, 5)
        self.assertEqual(sv.take(), [(1, 0)])
        self.assertGreater(svc.stats["events_full"], 0)
        run(port, svc, 5)
        self.assertEqual(sv.take(), [(zn.EV_READABLE, t.id)])
        run(port, svc, 5)
        # Not drained: no END yet, and READABLE is not repeated.
        self.assertEqual(sv.take(), [])
        self.assertEqual(self.read_all(sv, t), body(10))
        sv.post(1, 1, 1, 0)
        run(port, svc, 3)
        self.assertEqual(sv.take(), [(1, 0)])
        run(port, svc, 3)
        self.assertEqual(sv.take(), [(zn.EV_END, t.id)])  # code OK is 0
        run(port, svc, 10)
        self.assertEqual(sv.take(), [])
        self.assertEqual(svc.stats["ended"][zn.OK], 1)

    def test_backpressure_stops_reading(self):
        data = body(4096)
        port, sv, svc = make([HEAD_OK % 4096 + data[:200], data[200:]])
        t = self.open(sv, svc, buffer=256)
        run(port, svc, 20)
        c = port.conns[0]
        self.assertEqual(t._fill, 256)
        taken = t.received
        run(port, svc, 20)
        self.assertEqual(t.received, taken)  # nothing more until the owner reads
        self.assertEqual(self.read_all(sv, t, 100), data[:256])
        run(port, svc, 1)
        self.assertEqual(t.received, 512)
        self.assertLessEqual(svc.stats["buffer_peak"], 256)
        self.assertTrue(c.script)

    def test_ring_wraparound(self):
        data = body(3001)
        port, sv, svc = make([HEAD_OK % 3001 + data[:7]] + [data[i : i + 13] for i in range(7, 3001, 13)] + [b""])
        t = self.open(sv, svc, buffer=256)
        got = bytearray()
        for _ in range(600):
            svc.poll()
            port.now += 1
            got += self.read_all(sv, t, 37)
        self.assertEqual(bytes(got), data)
        self.assertEqual(t.result(), (zn.OK, 3001))

    def test_truncated(self):
        port, sv, svc = make([HEAD_OK % 1000 + body(10), b""])
        t = self.open(sv, svc)
        run(port, svc, 10)
        self.read_all(sv, t)
        run(port, svc, 10)
        self.assertEqual(ends(sv.take()), [(t.id, zn.ERR_TRUNCATED)])
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 10))
        self.assertTrue(port.conns[0].closed)

    def test_io_error_mid_body(self):
        port, sv, svc = make([HEAD_OK % 1000 + body(10), ConnectionResetError(104, "reset")])
        t = self.open(sv, svc)
        run(port, svc, 10)
        self.assertEqual(ends(sv.take()), [(t.id, zn.ERR_IO)])
        self.assertEqual(svc.stats["sockets_open"], 0)

    def test_http_errors(self):
        cases = [
            (b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n", zn.ERR_HTTP, 404),
            (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked, identity\r\n\r\n", zn.ERR_PROTOCOL, 6),
            (b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nTransfer-Encoding: identity\r\n\r\n", zn.ERR_PROTOCOL, 6),
            (b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 1\r\n\r\n", zn.ERR_PROTOCOL, 7),
            (b"HTTP/1.1 200 OK\r\nX: y\r\n\r\n", zn.ERR_PROTOCOL, 8),
            (b"HTTP/1.1 200 OK\r\nContent-Length: ten\r\n\r\n", zn.ERR_PROTOCOL, 9),
            (b"ICY 200 OK\r\n\r\n", zn.ERR_PROTOCOL, 3),
            (b"HTTP/1.1 200 OK\r\nbroken\r\n\r\n", zn.ERR_PROTOCOL, 5),
            (b"HTTP/1.1 200 OK\r\nX: " + b"a" * 3000, zn.ERR_PROTOCOL, 1),
        ]
        for head, code, detail in cases:
            with self.subTest(head=head[:30]):
                port, sv, svc = make([head])
                t = self.open(sv, svc, buffer=8192)
                run(port, svc, 20)
                self.assertEqual(t.result(), (code, detail))
                self.assertEqual(ends(sv.take()), [(t.id, code)])
                self.assertEqual(svc.stats["sockets_open"], 0)

    def test_empty_body(self):
        port, sv, svc = make([b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"])
        t = self.open(sv, svc)
        run(port, svc, 5)
        self.assertEqual(ends(sv.take()), [(t.id, zn.OK)])

    def test_clock_unset_opens_nothing(self):
        port, sv, svc = make([], year=2021)
        t = self.open(sv, svc)
        run(port, svc, 5)
        self.assertEqual(t.result(), (zn.ERR_CLOCK, 2021))
        self.assertEqual(ends(sv.take()), [(t.id, zn.ERR_CLOCK)])
        self.assertEqual(port.conns, [])
        self.assertEqual(port.dns, {})

    def test_dns_and_connect_failures(self):
        port, sv, svc = make([])
        port.dns_result = (-100, None)
        t = self.open(sv, svc)
        run(port, svc, 5)
        self.assertEqual(t.result(), (zn.ERR_DNS, 100))
        self.assertEqual(svc.stats["dns_open"], 0)
        port, sv, svc = make([])
        port.connect_ok = False
        t = self.open(sv, svc)
        run(port, svc, 5)
        self.assertEqual(t.result()[0], zn.ERR_CONNECT)
        self.assertEqual(svc.stats["sockets_open"], 0)

    def test_deadlines(self):
        # Idle: nothing arrives for idle_ms.
        port, sv, svc = make([None] * 1000)
        t = self.open(sv, svc, idle_ms=500, deadline_ms=10000)
        run(port, svc, 60)
        self.assertEqual(t.result(), (zn.ERR_TIMEOUT, zn.HEAD))
        # Overall: a trickle that never goes idle still ends at the deadline.
        port, sv, svc = make([HEAD_OK % 100000] + [b"x", None] * 5000)
        t = self.open(sv, svc, idle_ms=500, deadline_ms=2000)
        got = 0
        events = []
        for _ in range(400):
            svc.poll()
            port.now += 10
            events += sv.take()
            got += len(self.read_all(sv, t))
        self.assertEqual(t.result(), (zn.ERR_TIMEOUT, zn.BODY))
        self.assertEqual(ends(events), [(t.id, zn.ERR_TIMEOUT)])
        self.assertGreater(got, 0)

    def test_full_buffer_is_not_idle(self):
        # The owner does not read: the ring fills, the idle deadline does not
        # fire, the overall deadline does.
        port, sv, svc = make([HEAD_OK % 100000 + body(600)] + [None] * 5000)
        t = self.open(sv, svc, buffer=256, idle_ms=300, deadline_ms=3000)
        run(port, svc, 100)
        self.assertIsNone(t.result())
        run(port, svc, 300)
        self.assertEqual(t.result(), (zn.ERR_TIMEOUT, zn.BODY))

    def test_wait_link_then_lost(self):
        port, sv, svc = make([None] * 1000)
        svc.link = zn.LINK_JOINING
        svc.join_deadline = port.now + 100000
        port.up = False
        t = self.open(sv, svc)
        run(port, svc, 10)
        self.assertIsNone(t.result())
        self.assertEqual(t.phase, zn.WAIT_LINK)
        port.up = True
        run(port, svc, 3)
        self.assertEqual(svc.link, zn.LINK_UP)
        self.assertEqual(t.phase, zn.HEAD)
        port.up = False
        run(port, svc, 3)
        self.assertEqual(svc.link, zn.LINK_LOST)
        self.assertEqual(t.result(), (zn.ERR_LINK, zn.LINK_LOST))
        self.assertEqual(ends(sv.take()), [(t.id, zn.ERR_LINK)])
        self.assertEqual(svc.stats["sockets_open"], 0)
        # A new transfer on a lost link fails at once. The first automatic
        # retry comes 5 s after the drop (LinkRecoveryTests).
        t2 = self.open(sv, svc)
        run(port, svc, 3)
        self.assertEqual(t2.result(), (zn.ERR_LINK, zn.LINK_LOST))
        self.assertEqual(len(port.conns), 1)

    def test_join_time_is_measured(self):
        # HF7: the time from join() to the poll that finds the link up, also
        # when a millisecond passes inside that poll.
        for tick in (0, 1):
            port, sv, svc = make()
            port.up = False
            svc.join(timeout_ms=10000)
            start = port.now
            port.now = start + 2100
            svc.poll()
            self.assertEqual(svc.link, zn.LINK_JOINING)
            port.now = start + 2340
            port.up = True
            ticks_ms = port.ticks_ms

            def late(ticks=ticks_ms, calls=[0]):
                calls[0] += 1
                return ticks() + (tick if calls[0] > 1 else 0)

            port.ticks_ms = late
            svc.poll()
            port.ticks_ms = ticks_ms
            self.assertEqual(svc.link, zn.LINK_UP)
            self.assertEqual(svc.join_ms, 2340)

    def test_join_timeout(self):
        port, sv, svc = make()
        port.up = False
        svc.join(timeout_ms=100)
        self.assertEqual(svc.link, zn.LINK_JOINING)
        run(port, svc, 20)
        self.assertEqual(svc.link, zn.LINK_FAILED)

    def test_stopped_owner_silent_and_released(self):
        port, sv, svc = make([None] * 1000)
        t = self.open(sv, svc)
        run(port, svc, 3)
        self.assertEqual(t.phase, zn.HEAD)
        sv.stop(1, 1)
        run(port, svc, 3)
        self.assertEqual(t.result(), (zn.ERR_STOPPED, 0))
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["sockets_open"], 0)
        # The replacement gets nothing.
        sv.generation[1] = 2
        run(port, svc, 10)
        self.assertEqual(sv.take(), [])
        self.assertEqual(sv.stale, 0)

    def test_stopped_during_dns_cancels_lookup(self):
        port, sv, svc = make()
        port.dns_result = (0, None)
        t = self.open(sv, svc)
        run(port, svc, 3)
        self.assertEqual(t.phase, zn.RESOLVING)
        svc.instance_stopped(1, 1)
        self.assertEqual(t.result(), (zn.ERR_STOPPED, 0))
        self.assertEqual(port.dns_cancelled, 1)
        self.assertEqual(svc.stats["dns_open"], 0)
        self.assertEqual(svc.active(), 0)

    def test_stale_post_ends_silently(self):
        # The supervisor rejects the post although occupant() still matched,
        # as during the stopping phase.
        port, sv, svc = make([HEAD_OK % 10 + body(10)])
        t = self.open(sv, svc)
        orig = sv.post
        sv.post = lambda *a: zn.SV_ERR_STOPPING
        run(port, svc, 5)
        self.assertEqual(t.result(), (zn.ERR_STOPPED, 0))
        self.assertEqual(svc.active(), 0)
        sv.post = orig

    def test_end_to_stopped_owner_forgets(self):
        port, sv, svc = make([HEAD_OK % 0])
        t = self.open(sv, svc)
        orig = sv.post
        sv.post = lambda *a: zn.SV_ERR_FULL
        run(port, svc, 5)
        self.assertEqual(t.result(), (zn.OK, 0))
        self.assertTrue(t._end_pending)
        sv.post = orig
        sv.stop(1, 1)
        run(port, svc, 2)
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["double_end"], 0)

    def test_cancel_is_silent_and_idempotent(self):
        port, sv, svc = make([HEAD_OK % 1000 + body(100)] + [None] * 100)
        t = self.open(sv, svc)
        run(port, svc, 5)
        sv.as_worker(t.close)
        sv.as_worker(t.close)
        with self.assertRaises(zn.NetError):
            sv.as_worker(t.readinto, bytearray(10))
        run(port, svc, 5)
        events = sv.take()
        self.assertEqual(ends(events), [])
        self.assertEqual(svc.stats["ended"][zn.ERR_CANCELLED], 1)
        self.assertEqual(svc.active(), 0)
        self.assertTrue(port.conns[0].closed)
        self.assertIsNone(svc.transfer(t.id))

    def test_close_after_end_frees_handle(self):
        port, sv, svc = make([b"HTTP/1.1 500 X\r\nContent-Length: 0\r\n\r\n"])
        t = self.open(sv, svc)
        run(port, svc, 3)
        self.assertEqual(t.result(), (zn.ERR_HTTP, 500))
        self.assertEqual(svc.active(), 1)  # kept so the owner can read it
        sv.as_worker(t.close)
        run(port, svc, 1)
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["ended"][zn.ERR_HTTP], 1)
        self.assertEqual(svc.stats["ended"][zn.ERR_CANCELLED], 0)

    def test_limits_and_arguments(self):
        port, sv, svc = make([None] * 100)
        a = self.open(sv, svc)
        self.open(sv, svc)
        with self.assertRaises(zn.NetError):
            self.open(sv, svc)
        self.assertEqual(svc.stats["refused"], 1)
        sv.as_worker(a.close)
        run(port, svc, 1)
        self.open(sv, svc)
        for url in ("http://h/", "https://", "https://h:0/", "https://h:x/", "https://H_t/", "https://[::1]/",
                    "https://h/a b", "https://" + "a" * 300, b"https://h/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                zn.parse_url(url)
        self.assertEqual(zn.parse_url("https://Zeniba-Fixture.test"), ("zeniba-fixture.test", 443, "/"))
        port, sv, svc = make()
        for kw in ({"buffer": 10}, {"buffer": 100000}, {"deadline_ms": 0}, {"idle_ms": 0},
                   {"idle_ms": 5000, "deadline_ms": 1000}, {"deadline_ms": 10**9}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                self.open(sv, svc, **kw)
        with self.assertRaises(ValueError):
            svc.open("https://h/")  # system code must name an owner
        with self.assertRaises(ValueError):
            self.open(sv, svc, owner=(0, 1))
        self.assertEqual(svc.active(), 0)

    def test_owner_checks(self):
        port, sv, svc = make([HEAD_OK % 10 + body(10)])
        t = self.open(sv, svc)
        run(port, svc, 3)
        sv.local.ctx = (0, 5)  # a foreground instance
        try:
            with self.assertRaises(zn.NetError):
                t.readinto(bytearray(4))
            with self.assertRaises(zn.NetError):
                t.close()
            self.assertIsNone(svc.transfer(t.id))
        finally:
            sv.local.ctx = None
        self.assertIs(sv.as_worker(svc.transfer, t.id), t)

    def test_ids_unique_while_live(self):
        port, sv, svc = make([None] * 10)
        svc._next_id = 0xFFFF
        a = self.open(sv, svc)
        b = self.open(sv, svc)
        self.assertEqual((a.id, b.id), (0xFFFF, 1))
        sv.as_worker(b.close)
        run(port, svc, 1)
        svc._next_id = 0xFFFF
        c = self.open(sv, svc)
        self.assertNotEqual(c.id, a.id)
        self.assertTrue(1 <= c.id <= 0xFFFF)

    def test_system_owned_transfer(self):
        port, sv, svc = make([HEAD_OK % 5 + b"hello"])
        t = svc.open("https://h/requests/x", owner=zn.SYSTEM)
        run(port, svc, 3)
        self.assertEqual(t.readinto(bytearray(10)), 5)
        run(port, svc, 3)
        self.assertEqual(t.result(), (zn.OK, 5))
        self.assertEqual(sv.take(), [])
        t.close()
        run(port, svc, 1)
        self.assertEqual(svc.active(), 0)

    def test_shutdown(self):
        port, sv, svc = make([None] * 100)
        t = self.open(sv, svc)
        run(port, svc, 3)
        svc.shutdown()
        self.assertEqual(t.result(), (zn.ERR_SHUTDOWN, 0))
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.link, zn.LINK_OFF)
        run(port, svc, 3)
        self.assertEqual(sv.take(), [])

    def test_handshake_blocking_then_failure(self):
        port, sv, svc = make([ValueError("cert")])
        port.send_block = 3
        t = self.open(sv, svc)
        run(port, svc, 2)
        self.assertEqual(t.phase, zn.HANDSHAKE)
        run(port, svc, 5)
        self.assertEqual(t.result(), (zn.ERR_IO, 0))  # ScriptPort maps HEAD errors to IO
        self.assertEqual(svc.stats["sockets_open"], 0)

    # -- send pressure (lwIP ERR_MEM on a non-blocking socket) ---------------

    def test_send_pressure_keeps_deadlines_and_peer(self):
        # The first connection's request write would block on every poll, as
        # the patched lwip_tcp_send reports EAGAIN under queue pressure. Each
        # poll tries it once and moves on: the peer transfer completes, and
        # the pressured one ends at its idle deadline with its socket closed.
        data = body(3000)
        port, sv, svc = make([HEAD_OK % 3000 + data, b""])
        port.pressure = [True, False]
        a = self.open(sv, svc, idle_ms=400, deadline_ms=5000)
        b = self.open(sv, svc)
        got = bytearray()
        events = []
        for step in range(100):
            svc.poll()
            events += sv.take()
            got += self.read_all(sv, b)
            if step < 30:
                # One send attempt per poll, never a retry loop inside it.
                self.assertLessEqual(port.conns[0].sends, step + 1)
            port.now += 10
        self.assertEqual(bytes(got), data)
        self.assertEqual(b.result(), (zn.OK, 3000))
        self.assertEqual(a.result(), (zn.ERR_TIMEOUT, zn.HANDSHAKE))
        self.assertEqual(sorted(ends(events)), sorted([(a.id, zn.ERR_TIMEOUT), (b.id, zn.OK)]))
        self.assertEqual(port.conns[0].sent, b"")
        self.assertTrue(port.conns[0].closed)
        # The pressured transfer started at 1000 ms with idle 400 ms.
        self.assertLessEqual(port.conns[0].sends, 42)
        self.assertEqual(svc.stats["sockets_open"], 0)
        self.assertEqual(svc.stats["double_end"], 0)

    def test_send_pressure_overall_deadline(self):
        # Pressure that lifts now and then keeps the idle deadline fed; the
        # overall deadline still ends the transfer.
        port, sv, svc = make([None] * 1000)
        port.pressure = [True]
        t = self.open(sv, svc, idle_ms=300, deadline_ms=1000)
        run(port, svc, 200)
        self.assertEqual(t.result(), (zn.ERR_TIMEOUT, zn.HANDSHAKE))
        self.assertTrue(port.conns[0].closed)
        self.assertEqual(svc.stats["sockets_open"], 0)

    # -- socket ownership after a failed asynchronous handshake ---------------

    def test_async_handshake_failure_closes_raw_socket(self):
        # modtls drops its socket reference before raising the verify error,
        # so closing the TLS object alone would leave the TCP socket open.
        port, sv, svc = make([None] * 10)
        port.wrap = True
        port.handshake_error = ValueError("The certificate Common Name (CN) does not match")
        t = self.open(sv, svc)
        run(port, svc, 5)
        self.assertEqual(t.result(), (zn.ERR_TLS, 0))  # ScriptPort maps HANDSHAKE errors to TLS
        c = port.conns[0]
        self.assertTrue(c.closed)
        self.assertEqual(c.close_calls, 1)
        self.assertEqual(svc.stats["sockets_open"], 0)
        self.assertEqual(svc.stats["close_errors"], 0)
        self.assertIsNone(t._sock)
        self.assertIsNone(t._tls)

    def test_normal_close_releases_socket_once(self):
        # TLS close already closed the socket; the second close is a no-op in
        # the ports and the count drops once.
        port, sv, svc = make([HEAD_OK % 5 + b"hello", b""])
        port.wrap = True
        t = self.open(sv, svc)
        run(port, svc, 5)
        self.read_all(sv, t)
        run(port, svc, 5)
        self.assertEqual(t.result(), (zn.OK, 5))
        self.assertTrue(port.conns[0].closed)
        self.assertEqual(svc.stats["sockets_open"], 0)
        self.assertEqual(svc.stats["sockets_peak"], 1)

    def test_failing_close_still_releases(self):
        port, sv, svc = make([None] * 10)

        def bad_close(c):
            c.closed = True
            raise OSError(9, "EBADF")

        port.close = bad_close
        t = self.open(sv, svc)
        run(port, svc, 3)
        svc.instance_stopped(1, 1)
        self.assertEqual(t.result(), (zn.ERR_STOPPED, 0))
        self.assertEqual(svc.stats["sockets_open"], 0)
        self.assertEqual(svc.stats["close_errors"], 2)  # the TLS object and the raw socket
        self.assertEqual(svc.active(), 0)

    # -- HTTP framing ----------------------------------------------------------

    def framing(self, head, chunks=(), steps=30):
        port, sv, svc = make([head] + list(chunks) + [b""])
        t = self.open(sv, svc, buffer=8192)
        events = []
        for _ in range(steps):
            svc.poll()
            port.now += 10
            events += sv.take()
            self.read_all(sv, t)
        self.assertEqual(svc.stats["sockets_open"], 0)
        self.assertEqual(len(ends(events)), 1)
        return t

    def test_conflicting_content_length_rejected(self):
        # The reviewed case: a 9 and a 3, then three body bytes. Either order
        # must fail instead of ending OK after three bytes.
        for first, second in ((9, 3), (3, 9)):
            with self.subTest(first=first, second=second):
                head = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nContent-Length: %d\r\n\r\nabc" % (first, second)
                t = self.framing(head)
                self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 10))
                self.assertEqual(t.delivered, 0)

    def test_repeated_equal_content_length_accepted(self):
        t = self.framing(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\ncontent-length:3\r\n\r\nabc")
        self.assertEqual(t.result(), (zn.OK, 3))

    def test_framing_beyond_header_storage_limit(self):
        filler = b"".join(b"X-F%d: v\r\n" % i for i in range(zn.MAX_HEADERS))
        # The 17th line carries the only Content-Length. It still frames the
        # body although header() does not keep it.
        t = self.framing(b"HTTP/1.1 200 OK\r\n" + filler + b"Content-Length: 9\r\n\r\nabc")
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 3))
        self.assertIsNone(t.header("content-length"))
        self.assertEqual(len(t.headers), zn.MAX_HEADERS)
        # A 3 stored as the 16th header and a conflicting 9 past the limit.
        filler15 = b"".join(b"X-F%d: v\r\n" % i for i in range(zn.MAX_HEADERS - 1))
        t = self.framing(b"HTTP/1.1 200 OK\r\n" + filler15 + b"Content-Length: 3\r\nContent-Length: 9\r\n\r\nabc")
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 10))
        # Exactly at the limit, a valid single length frames the body.
        t = self.framing(b"HTTP/1.1 200 OK\r\n" + filler15 + b"Content-Length: 3\r\n\r\nabc")
        self.assertEqual(t.result(), (zn.OK, 3))
        self.assertEqual(t.header("Content-Length"), "3")

    def test_framing_beyond_value_storage_limit(self):
        # Values longer than the stored prefix are judged in full: a 9 hidden
        # after 128 zeros is not read as 0.
        long_zeros = b"0" * zn.MAX_HEADER_VALUE + b"9"
        t = self.framing(b"HTTP/1.1 200 OK\r\nContent-Length: " + long_zeros + b"\r\n\r\nabc")
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 9))
        # Ten digits is the longest accepted value.
        t = self.framing(b"HTTP/1.1 200 OK\r\nContent-Length: 0000000003\r\n\r\nabc")
        self.assertEqual(t.result(), (zn.OK, 3))
        t = self.framing(b"HTTP/1.1 200 OK\r\nContent-Length: 00000000003\r\n\r\nabc")
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 9))

    def test_malformed_framing_rejected(self):
        cases = [
            (b"Content-Length: 3, 3", 9),
            (b"Content-Length: +3", 9),
            (b"Content-Length: -1", 9),
            (b"Content-Length: 3 3", 9),
            (b"Content-Length: ", 9),
            (b"Content-Length: 0x3", 9),
            (b"Content-Length : 3", 5),
            (b"Content-Length: 3\r\n  9", 5),  # folded continuation line
            (b"Content-Length: 3\r\n\tX: y", 5),
            (b"Content-Length: 3\r\nTransfer-Encoding: chunked", 11),
        ]
        for line, detail in cases:
            with self.subTest(line=line):
                t = self.framing(b"HTTP/1.1 200 OK\r\n" + line + b"\r\n\r\nabc")
                self.assertEqual(t.result(), (zn.ERR_PROTOCOL, detail))
                self.assertEqual(t.delivered, 0)

    def test_chunked_with_content_length_rejected(self):
        # RFC 9112 section 6.3: both headers is a protocol error, either order.
        for head in (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Length: 3\r\n\r\nabc",
            b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nTransfer-Encoding: chunked\r\n\r\nabc",
        ):
            with self.subTest(head=head[:40]):
                t = self.framing(head)
                self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 11))
                self.assertEqual(t.delivered, 0)

    def test_short_body_never_ok(self):
        t = self.framing(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nabc")
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 3))

    # -- chunked decoding -------------------------------------------------------

    def pump(self, port, sv, svc, t, steps):
        """Polls and reads like the runtime until the transfer ends or the
        steps run out, returning the bytes the owner read."""
        got = bytearray()
        events = []
        for _ in range(steps):
            svc.poll()
            port.now += 10
            events += sv.take()
            got += self.read_all(sv, t, 100)
            if t.ended:
                break
        return bytes(got), events

    def test_chunked_digest_matches(self):
        data = body(3000)
        digest = hashlib.sha256(data).hexdigest().encode()
        head = (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
                b"X-Zeniba-Body-Sha256: " + digest + b"\r\n\r\n")
        resp = head + chunked(data, [1, 999, 700])
        script = [resp[i : i + 600] for i in range(0, len(resp), 600)] + [b""]
        port, sv, svc = make(script)
        t = self.open(sv, svc, buffer=512)
        got, events = self.pump(port, sv, svc, t, len(script) + 20)
        self.assertEqual(bytes(got), data)
        self.assertEqual(hashlib.sha256(bytes(got)).hexdigest().encode(),
                         t.header("X-Zeniba-Body-Sha256").encode())
        self.assertEqual(t.result(), (zn.OK, 3000))
        self.assertEqual(ends(events), [(t.id, zn.OK)])

    def test_chunked_extensions_ignored(self):
        pieces = [b"12345", b"6789a", b"bcdef", b"1234567890", b"abcdefghij"]
        lines = [b"5;name=value", b"5 ;a", b'5\t;a="q x"', b"A", b"000a"]
        enc = b"".join(line + b"\r\n" + piece + b"\r\n" for line, piece in zip(lines, pieces))
        enc += b"0\r\n\r\n"
        port, sv, svc = make([self.CHUNKED_HEAD + enc, b""])
        t = self.open(sv, svc, buffer=256)
        got, _events = self.pump(port, sv, svc, t, 60)
        self.assertEqual(bytes(got), b"".join(pieces))
        self.assertEqual(t.result(), (zn.OK, 35))

    def test_chunked_trailer_accepted(self):
        data = body(120)
        # chunked() ends with the 0 chunk and its empty line; keep the 0
        # chunk and add trailer fields before the empty line.
        enc = chunked(data, [100])[:-2] + b"X-Foo: bar\r\nX-Baz: 1\r\n\r\n"
        port, sv, svc = make([self.CHUNKED_HEAD + enc, b""])
        t = self.open(sv, svc, buffer=256)
        got, _events = self.pump(port, sv, svc, t, 60)
        self.assertEqual(bytes(got), data)  # nothing from the trailer
        self.assertEqual(t.result(), (zn.OK, 120))

    def test_chunked_bad_size_lines(self):
        cases = [b"xyz\r\n", b"\r\n", b"5 5\r\n", b"-5\r\n", b"0x5\r\n",
                 b" 5\r\n", b"5\n", b"5\x00\r\n"]
        for bad in cases:
            with self.subTest(bad=bad):
                t = self.framing(self.CHUNKED_HEAD, (bad + b"abc",))
                self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 12))
                self.assertEqual(t.delivered, 0)

    def test_chunked_size_line_limit(self):
        # Exactly 64 bytes of size line with extensions is accepted.
        line = b"5;" + b"a" * 62
        t = self.framing(self.CHUNKED_HEAD, (line + b"\r\n12345\r\n0\r\n\r\n",))
        self.assertEqual(t.result(), (zn.OK, 5))
        # One byte more ends with protocol on the LF.
        t = self.framing(self.CHUNKED_HEAD, (line + b"a\r\n",))
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 13))
        # A long line with no LF at all ends at the 66th byte, without
        # waiting for the LF.
        t = self.framing(self.CHUNKED_HEAD, (b"5;" + b"a" * 198,))
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 13))
        # A partial line may reach MAX_CHUNK_LINE + 1 bytes, so a 65-byte
        # line with no LF yet is still waiting for more.
        t = self.framing(self.CHUNKED_HEAD, (b"5;" + b"a" * 63,))
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 0))
        # The same 65 bytes in one read, then one more byte in a second read: the
        # 66th byte ends the line, and the transfer with protocol 13.
        t = self.framing(self.CHUNKED_HEAD, (b"5;" + b"a" * 63, b"a"))
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 13))

    def test_chunked_missing_crlf_after_data(self):
        for bad in (b"3\r\nabcX\r\n0\r\n\r\n", b"3\r\nabc\n0\r\n\r\n"):
            with self.subTest(bad=bad):
                t = self.framing(self.CHUNKED_HEAD, (bad,))
                self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 14))

    def test_chunked_missing_final_chunk(self):
        # A complete data chunk, then EOF without the terminating chunk.
        t = self.framing(self.CHUNKED_HEAD, (b"3\r\nabc\r\n",))
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 3))
        # EOF in the middle of a size line, of chunk data and of a trailer.
        t = self.framing(self.CHUNKED_HEAD, (b"100",))
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 0))
        t = self.framing(self.CHUNKED_HEAD, (b"5\r\nabc",))
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 3))
        t = self.framing(self.CHUNKED_HEAD, (b"5\r\nabcde\r\n0\r\n",))
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 5))
        t = self.framing(self.CHUNKED_HEAD, (b"5\r\nabcde\r\n0\r\nX-Foo",))
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 5))

    def test_chunked_trailer_limit(self):
        # The trailer section counts every CRLF: 508 bytes of one field plus
        # its CRLF and the 2 bytes of the empty line is exactly 512.
        fields = b"X: " + b"a" * 505
        t = self.framing(self.CHUNKED_HEAD, (b"5\r\nabcde\r\n0\r\n" + fields + b"\r\n\r\n",))
        self.assertEqual(t.result(), (zn.OK, 5))
        # One byte more is over the limit.
        over = b"X: " + b"a" * 506
        t = self.framing(self.CHUNKED_HEAD, (b"5\r\nabcde\r\n0\r\n" + over + b"\r\n\r\n",))
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 15))
        # A trailer line ending in a bare LF.
        t = self.framing(self.CHUNKED_HEAD, (b"5\r\nabcde\r\n0\r\nX-Foo: bar\n0\r\n\r\n",))
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 15))
        # A partial trailer line with no LF at all is cut at the limit
        # instead of being buffered until the connection ends.
        t = self.framing(self.CHUNKED_HEAD, (b"5\r\nabcde\r\n0\r\n" + b"X: " + b"a" * 597,))
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 15))

    def test_chunked_total_limit(self):
        # 0x40000000 is over the decoded limit; the size line decides before
        # any data could arrive.
        t = self.framing(self.CHUNKED_HEAD, (b"40000000\r\n",))
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 16))
        self.assertEqual(t.delivered, 0)
        # A size line at exactly the cap is accepted; the transfer waits
        # for data and ends at EOF.
        t = self.framing(self.CHUNKED_HEAD, (b"3FFFFFFF\r\n",))
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 0))
        # The cap counts the bytes already received: a 5-byte chunk plus a
        # 0x3FFFFFFB size line totals 0x40000000, one over the cap. The
        # None step lets the owner read the five bytes before the next
        # line ends the transfer.
        t = self.framing(self.CHUNKED_HEAD, (b"5\r\nabcde\r\n", None, b"3FFFFFFB\r\n"))
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 16))
        self.assertEqual(t.delivered, 5)
        # With 0x3FFFFFFA the total is exactly the cap, so the line is
        # accepted and the transfer ends at EOF after the five bytes.
        t = self.framing(self.CHUNKED_HEAD, (b"5\r\nabcde\r\n3FFFFFFA\r\n",))
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 5))

    def test_chunked_transfer_codings(self):
        for line in (b"Transfer-Encoding: gzip",
                     b"Transfer-Encoding: gzip, chunked",
                     b"Transfer-Encoding: chunked, gzip",
                     b"Transfer-Encoding: identity"):
            with self.subTest(line=line):
                head = b"HTTP/1.1 200 OK\r\n" + line + b"\r\n\r\n"
                t = self.framing(head, (b"abc",))
                self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 6))
                self.assertEqual(t.delivered, 0)
        # Two Transfer-Encoding headers, however equal.
        head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nTransfer-Encoding: chunked\r\n\r\n"
        t = self.framing(head, (chunked(b"abc", [3]),))
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 6))
        # An HTTP/1.0 message with Transfer-Encoding has faulty framing.
        head = b"HTTP/1.0 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        t = self.framing(head, (chunked(b"abc", [3]),))
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 6))
        # The coding name is case-insensitive.
        head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: Chunked\r\n\r\n"
        t = self.framing(head, (chunked(b"abc", [3]),))
        self.assertEqual(t.result(), (zn.OK, 3))

    def test_chunked_backpressure(self):
        data = body(4096)
        resp = self.CHUNKED_HEAD + chunked(data, [1000, 2000, 500])
        script = [resp[i : i + 1500] for i in range(0, len(resp), 1500)]
        port, sv, svc = make(script)
        t = self.open(sv, svc, buffer=256)
        for _ in range(20):
            svc.poll()
            port.now += 10
        self.assertEqual(t._fill, 256)
        taken = t.received
        run(port, svc, 20)
        self.assertEqual(t.received, taken)  # nothing more until the owner reads
        self.assertLessEqual(svc.stats["buffer_peak"], 256)
        got, _events = self.pump(port, sv, svc, t, 200)
        self.assertEqual(bytes(got), data)
        self.assertEqual(t.result(), (zn.OK, 4096))

    def test_chunked_ends_once_and_releases(self):
        # A protocol error in the first data that arrives with the head.
        port, sv, svc = make([self.CHUNKED_HEAD + b"xyz\r\n", b""])
        t = self.open(sv, svc, buffer=256)
        got, events = self.pump(port, sv, svc, t, 20)
        self.assertEqual(bytes(got), b"")
        self.assertEqual(ends(events), [(t.id, zn.ERR_PROTOCOL)])
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, 12))
        self.assertEqual(t.delivered, 0)
        self.assertEqual(svc.stats["sockets_open"], 0)
        self.assertTrue(port.conns[0].closed)
        # EOF before the terminating chunk; the owner reads the chunk data
        # before the last poll sees the end of stream.
        port, sv, svc = make([self.CHUNKED_HEAD + b"3\r\nabc\r\n", None, b""])
        t = self.open(sv, svc, buffer=256)
        got, events = self.pump(port, sv, svc, t, 20)
        self.assertEqual(bytes(got), b"abc")
        self.assertEqual(ends(events), [(t.id, zn.ERR_TRUNCATED)])
        self.assertEqual(t.result(), (zn.ERR_TRUNCATED, 3))
        self.assertEqual(svc.stats["sockets_open"], 0)
        self.assertTrue(port.conns[0].closed)
        self.assertEqual(svc.stats["double_end"], 0)

    # -- head octets and status line -------------------------------------------

    def protocol_failure(self, head, detail, split=None):
        """Runs `head` plus a three-byte body through open()/poll() and the
        owner's reads. Exactly one protocol END, no bytes for the owner, no
        READABLE, nothing stored, everything released. `split` feeds the
        response in pieces of that size with would-block gaps."""
        data = head + b"abc"
        if split:
            script = []
            for i in range(0, len(data), split):
                script += [data[i : i + split], None]
        else:
            script = [data]
        port, sv, svc = make(script + [b""])
        t = self.open(sv, svc, buffer=256)
        events = []
        for _ in range(4 * len(script) + 20):
            svc.poll()
            port.now += 10
            events += sv.take()
            self.assertEqual(self.read_all(sv, t), b"")
        self.assertEqual(t.result(), (zn.ERR_PROTOCOL, detail))
        self.assertEqual(ends(events), [(t.id, zn.ERR_PROTOCOL)])
        self.assertEqual([k for k, _ in events if k == zn.EV_READABLE], [])
        self.assertEqual((t.delivered, t.received, t.length, t.headers), (0, 0, -1, {}))
        self.assertEqual(len(t._ring), 0)
        self.assertTrue(port.conns[0].closed)
        self.assertTrue(all(n <= zn.MAX_HEAD + 1 for n in port.conns[0].reads))
        self.assertEqual(svc.stats["sockets_open"], 0)
        self.assertEqual(svc.stats["ended"][zn.OK], 0)
        self.assertEqual(svc.stats["ended"][zn.ERR_PROTOCOL], 1)
        sv.as_worker(t.close)
        svc.poll()
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["double_end"], 0)
        return t

    def test_bare_cr_or_lf_cannot_hide_framing(self):
        # Each head ends OK after three bytes for a parser that splits only
        # on CRLF, while a parser that also splits on a bare CR or LF sees a
        # second Content-Length or a Transfer-Encoding.
        ok = b"HTTP/1.1 200 OK\r\n"
        cases = [
            ok + b"Content-Length: 3\r\nX-A: a\nContent-Length: 9\r\n\r\n",
            ok + b"Content-Length: 3\r\nX-A: a\rContent-Length: 9\r\n\r\n",
            ok + b"Content-Length: 3\r\nX-A: a\nTransfer-Encoding: chunked\r\n\r\n",
            ok + b"Content-Length: 3\r\nX-A: a\rTransfer-Encoding: chunked\r\n\r\n",
            ok + b"X-A: a\nContent-Length: 9\r\nContent-Length: 3\r\n\r\n",
            ok + b"Content-Length: 3\nTransfer-Encoding: chunked\r\n\r\n",
            ok + b"Content-Length: 3\r\nX-A: a\n\r\n\r\n",  # LF before the final CRLF CRLF
            b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\r\nContent-Length: 3\r\n\r\n",
            b"HTTP/1.1 200 OK\rContent-Length: 9\r\nContent-Length: 3\r\n\r\n",
            b"HTTP/1.1 200 \nContent-Length: 3\r\n\r\n",
            # Other controls and non-ASCII are rejected the same way.
            ok + b"Content-Length: 3\r\nX-A: a\x00b\r\n\r\n",
            ok + b"Content-Length: 3\r\nX-A: a\x7fb\r\n\r\n",
            ok + b"Content-Length: 3\r\nX-A: caf\xc3\xa9\r\n\r\n",
            ok + b"Content-Length: 3\r\nX-A: \xff\r\n\r\n",
            b"HTTP/1.1 200 \xc3\x96K\r\nContent-Length: 3\r\n\r\n",
        ]
        for head in cases:
            for split in (None, 1, 7):
                with self.subTest(head=head, split=split):
                    self.protocol_failure(head, 2, split)

    def test_status_line_is_strict(self):
        tail = b"\r\nContent-Length: 3\r\n\r\n"
        cases = [
            (b"HTTP/1.abc +200 OK", 3),
            (b"HTTP/1.2 200 OK", 3),
            (b"HTTP/2 200 OK", 3),
            (b"http/1.1 200 OK", 3),
            (b" HTTP/1.1 200 OK", 3),
            (b"HTTP/1.1  200 OK", 4),
            (b"HTTP/1.1 +200 OK", 4),
            (b"HTTP/1.1 -200 OK", 4),
            (b"HTTP/1.1 2000 OK", 4),
            (b"HTTP/1.1 20 OK", 4),
            (b"HTTP/1.1 200OK", 4),
            (b"HTTP/1.1 200\tOK", 4),
            (b"HTTP/1.1 0x2 OK", 4),
            (b"HTTP/1.1", 3),
        ]
        for line, detail in cases:
            for split in (None, 3):
                with self.subTest(line=line, split=split):
                    t = self.protocol_failure(line + tail, detail, split)
                    self.assertEqual(t.status, 0)

    def test_supported_heads_accepted(self):
        # Valid heads, fed one byte at a time with would-block gaps, then a
        # body larger than the ring so reading stops on backpressure.
        data = body(1000)
        heads = [
            b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nX-A: a\tb \r\n\r\n",
            b"HTTP/1.0 200 OK\r\nContent-Length: 1000\r\n\r\n",
            b"HTTP/1.1 200\r\nContent-Length:1000\r\n\r\n",
            b"HTTP/1.1 200 \r\nContent-Length: 1000\r\n\r\n",
            b"HTTP/1.1 200 All\tgood ~!\r\ncontent-length: \t1000\t\r\nContent-Encoding: identity\r\n\r\n",
        ]
        for head in heads:
            with self.subTest(head=head):
                script = []
                for i in range(len(head)):
                    script += [head[i : i + 1], None]
                script += [data[:300], None, data[300:], b""]
                port, sv, svc = make(script)
                t = self.open(sv, svc, buffer=256)
                for _ in range(2 * len(head) + 5):
                    svc.poll()
                    port.now += 10
                self.assertEqual(t.phase, zn.BODY)
                self.assertEqual(t._fill, 256)  # ring full, reading stopped
                taken = t.received
                run(port, svc, 5)
                self.assertEqual(t.received, taken)
                got = bytearray()
                events = []
                for _ in range(100):
                    svc.poll()
                    port.now += 10
                    events += sv.take()
                    got += self.read_all(sv, t, 61)
                self.assertEqual(bytes(got), data)
                self.assertEqual(t.result(), (zn.OK, 1000))
                self.assertEqual(ends(events), [(t.id, zn.OK)])
                self.assertEqual(t.status, 200)
                self.assertEqual(t.header("content-length"), "1000")
                self.assertLessEqual(svc.stats["buffer_peak"], 256)
                self.assertEqual(svc.stats["sockets_open"], 0)
                self.assertEqual(svc.stats["double_end"], 0)
        port, sv, svc = make([b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nX-A: a\tb \r\n\r\nabc", b""])
        t = self.open(sv, svc)
        run(port, svc, 5)
        self.assertEqual(self.read_all(sv, t), b"abc")
        run(port, svc, 5)
        self.assertEqual(t.result(), (zn.OK, 3))
        self.assertEqual(t.header("X-A"), "a\tb")

    def test_http_status_after_octet_check(self):
        # A 404 is reported as http only when its head is clean.
        t = self.protocol_failure(b"HTTP/1.1 404 Not Found\r\nX: a\nB: c\r\n\r\n", 2)
        self.assertEqual(t.status, 0)
        port, sv, svc = make([b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"])
        t = self.open(sv, svc)
        run(port, svc, 5)
        self.assertEqual(t.result(), (zn.ERR_HTTP, 404))

    # -- close: idempotent and bounded ----------------------------------------

    def test_repeated_close_is_bounded(self):
        port, sv, svc = make([None] * 100)
        a = self.open(sv, svc)
        b = self.open(sv, svc)
        run(port, svc, 3)
        for _ in range(1000):
            sv.as_worker(a.close)
            sv.as_worker(b.close)
        self.assertEqual(len(svc._closing), 2)
        run(port, svc, 1)
        self.assertEqual(svc._closing, [])
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["ended"][zn.ERR_CANCELLED], 2)
        for _ in range(100):
            sv.as_worker(a.close)
        self.assertEqual(svc._closing, [])
        # Capacity is back: two new handles open.
        self.open(sv, svc)
        self.open(sv, svc)
        self.assertEqual(svc.active(), 2)

    def test_close_after_removal_queues_nothing(self):
        port, sv, svc = make([None] * 100)
        t = self.open(sv, svc)
        run(port, svc, 3)
        svc.instance_stopped(1, 1)  # removed by core 0 first
        sv.as_worker(t.close)
        sv.as_worker(t.close)
        self.assertEqual(svc._closing, [])
        self.assertEqual(svc.stats["ended"][zn.ERR_CANCELLED], 0)

    def test_removal_after_close_unqueues(self):
        # Worker closes, then core 0 removes the handle before its next poll.
        # The stale queue entry goes with it, so new handles cannot push the
        # queue past the transfer limit.
        port, sv, svc = make([None] * 100)
        sv.generation[1] = 1
        a = self.open(sv, svc)
        self.open(sv, svc)
        sv.as_worker(a.close)
        svc.instance_stopped(1, 1)
        self.assertEqual(svc._closing, [])
        c = self.open(sv, svc)
        d = self.open(sv, svc)
        sv.as_worker(c.close)
        sv.as_worker(d.close)
        self.assertLessEqual(len(svc._closing), zn.MAX_TRANSFERS)
        run(port, svc, 1)
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["double_end"], 0)

    def test_concurrent_close_and_poll(self):
        # A worker thread opens, reads and closes (repeatedly) while core 0
        # polls, stops and restarts. The queue stays within the transfer
        # limit and every socket is released.
        port, sv, svc = make([HEAD_OK % 2000 + body(2000), b""])
        stop = threading.Event()
        errors = []
        peak = [0]

        def worker():
            sv.local.ctx = WORKER
            buf = bytearray(64)
            try:
                while not stop.is_set():
                    try:
                        t = svc.open("https://h.test/x", buffer=256)
                    except zn.NetError:
                        continue
                    for _ in range(3):
                        try:
                            t.readinto(buf)
                        except zn.NetError:
                            break
                    for _ in range(5):
                        t.close()
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        th = threading.Thread(target=worker)
        th.start()
        try:
            for i in range(3000):
                svc.poll()
                with svc.lock:
                    peak[0] = max(peak[0], len(svc._closing))
                    assert set(svc._closing) <= set(svc._transfers)
                if i % 500 == 250:
                    svc.instance_stopped(1, 1)
                port.now += 1
        finally:
            stop.set()
            th.join(5)
        self.assertFalse(errors)
        self.assertLessEqual(peak[0], zn.MAX_TRANSFERS)
        for _ in range(3):
            svc.poll()
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["sockets_open"], 0)
        self.assertTrue(all(c.closed for c in port.conns))
        self.assertEqual(svc.stats["double_end"], 0)


class OperationDeliveryTests(unittest.TestCase):
    """P08: transfers opened with a callback complete a P05 operation handle
    of the owner instead of posting READABLE and END events."""

    def setUp(self):
        self.calls = []

    def callback(self, ctx, handle):
        self.calls.append((ctx, handle))

    def open(self, sv, svc, url="https://h.test:8443/paced/x", **kw):
        return sv.as_worker(svc.open, url, callback=self.callback, **kw)

    def pump(self, port, sv, svc, t, steps=400):
        """Polls and delivers completions the way the runtime does. The
        callback reads what is waiting; returns the bytes."""
        got = bytearray()
        buf = bytearray(97)
        for _ in range(steps):
            svc.poll()
            port.now += 10
            before = len(self.calls)
            while sv._dispatch_one(1):
                pass
            for _ctx, _h in self.calls[before:]:
                while True:
                    n = sv.as_worker(t.readinto, buf)
                    if not n:
                        break
                    got += buf[:n]
            if t.ended and not sv.queues[1]:
                break
        return bytes(got)

    def test_completions_replace_events_and_merge(self):
        data = body(3000)
        port, sv, svc = make([HEAD_OK % 3000 + data[:100], None, data[100:], b""])
        t = self.open(sv, svc, buffer=512)
        self.assertIsNotNone(t.op)
        self.assertEqual(sv.operations(1), 1)
        got = self.pump(port, sv, svc, t)
        self.assertEqual(got, data)
        self.assertEqual(t.result(), (zn.OK, 3000))
        # Every delivery was an operation completion with the transfer's handle.
        self.assertTrue(self.calls)
        self.assertTrue(all(c == (WORKER, t.op) for c in self.calls))
        kinds = {k for _s, _g, k, _a in sv.delivered_to}
        self.assertEqual(kinds, {sv.EVENT_OPERATION})
        self.assertEqual(svc.stats["signals"], svc.stats["events_posted"])
        self.assertEqual(svc.stats["signals_stale"], 0)
        # READABLE is signalled again only after the owner has read.
        self.assertLessEqual(svc.stats["readable_posts"], len(self.calls) + 1)
        self.assertEqual(svc.stats["end_posts"], 1)
        sv.as_worker(t.close)
        self.assertEqual(sv.operations(1), 0)
        svc.poll()
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["double_end"], 0)

    def test_close_cancels_the_handle_and_drops_a_queued_completion(self):
        data = body(2000)
        port, sv, svc = make([HEAD_OK % 2000 + data[:500], None, None, None])
        t = self.open(sv, svc, buffer=1024)
        for _ in range(10):
            svc.poll()
            port.now += 10
        self.assertEqual(svc.stats["signals"], 1)
        self.assertEqual(len(sv.queues[1]), 1)  # queued, not yet delivered
        sv.as_worker(t.close)
        self.assertEqual(sv.operations(1), 0)
        while sv._dispatch_one(1):
            pass
        self.assertEqual(self.calls, [])  # the stale completion reached no guest code
        svc.poll()
        self.assertEqual(svc.stats["ended"][zn.ERR_CANCELLED], 1)
        self.assertTrue(port.conns[0].closed)
        self.assertEqual(svc.active(), 0)

    def test_stale_handle_ends_the_transfer_silently(self):
        """A handle that went stale while its instance still occupies the
        slot (the runtime cancelled it, or the stop is still in flight) ends
        the transfer with stopped at the next completion, releasing its
        socket. Nothing reaches guest code."""
        data = body(2000)
        port, sv, svc = make([HEAD_OK % 2000 + data[:500], None, None])
        t = self.open(sv, svc, buffer=1024)
        del sv.ops[t.op]
        for _ in range(10):
            svc.poll()
            port.now += 10
        self.assertEqual(svc.stats["signals_stale"], 1)
        self.assertEqual(svc.stats["ended"][zn.ERR_STOPPED], 1)
        self.assertEqual(t.result(), (zn.ERR_STOPPED, 0))
        self.assertTrue(port.conns[0].closed)
        self.assertEqual(svc.active(), 0)
        self.assertEqual(self.calls, [])

    def test_owner_stop_releases_handle_and_socket(self):
        data = body(4000)
        port, sv, svc = make([HEAD_OK % 4000 + data[:500], None, None, None])
        t = self.open(sv, svc, buffer=1024)
        for _ in range(5):
            svc.poll()
            port.now += 10
        sv.stop(1, 1)
        self.assertEqual(sv.operations(1), 0)
        svc.poll()
        self.assertEqual(t.result(), (zn.ERR_STOPPED, 0))
        self.assertTrue(port.conns[0].closed)
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["sockets_open"], 0)

    def test_refusals_leave_no_handle_behind(self):
        port, sv, svc = make()
        with self.assertRaises(ValueError):
            svc.open("https://h.test/x", owner=WORKER, callback=self.callback)
        first = [self.open(sv, svc) for _ in range(zn.MAX_PER_OWNER)]
        self.assertEqual(sv.operations(1), zn.MAX_PER_OWNER)
        with self.assertRaises(zn.NetError):
            self.open(sv, svc)
        self.assertEqual(sv.operations(1), zn.MAX_PER_OWNER)
        for t in first:
            sv.as_worker(t.close)
        svc.poll()
        # A full operation table refuses before any transfer exists.
        sv.OPS_PER_SLOT = 0
        refused = svc.stats["refused"]
        with self.assertRaises(zn.NetError):
            self.open(sv, svc)
        self.assertEqual(svc.stats["refused"], refused + 1)
        self.assertEqual(svc.active(), 0)
        self.assertEqual(sv.operations(1), 0)

    def test_failed_open_unwinds_before_publication(self):
        """Every exception between listen() and publishing the transfer,
        including MemoryError, gives back the handle and its callback and
        leaves no transfer or ID behind. The faults repeat more often than
        an owner has handles, so a leak would show as a refusal, and a
        transfer opened afterwards runs to the end."""

        class FlakyList(list):
            def __init__(self, fail):
                super().__init__()
                self.fail = fail

            def append(self, item):
                if self.fail:
                    self.fail -= 1
                    raise MemoryError("list growth")
                super().append(item)

        real_transfer = zn.Transfer
        real_allocate = zn.Service._allocate_id

        def boom(exc):
            def raiser(*_a, **_k):
                raise exc

            return raiser

        faults = [
            ("transfer", MemoryError("ring")),
            ("transfer", KeyError("odd")),
            ("allocate", MemoryError("id")),
            ("append", None),
        ]
        data = body(700)
        port, sv, svc = make([HEAD_OK % 700 + data, b""])
        for _round in range(zn.MAX_PER_OWNER + 1):
            for where, exc in faults:
                try:
                    if where == "transfer":
                        zn.Transfer = boom(exc)
                    elif where == "allocate":
                        svc._allocate_id = boom(exc)
                    else:
                        svc._transfers = FlakyList(1)
                    with self.assertRaises((MemoryError, KeyError)):
                        self.open(sv, svc)
                finally:
                    zn.Transfer = real_transfer
                    svc.__dict__.pop("_allocate_id", None)
                    svc._transfers = list(svc._transfers)
                self.assertEqual(sv.operations(1), 0, where)
                self.assertEqual(sv.ops, {}, where)
                self.assertEqual(svc._transfers, [], where)
                self.assertEqual(svc.active(), 0, where)
        self.assertIs(zn.Service._allocate_id, real_allocate)
        self.assertEqual(svc.stats["opened"], 0)
        self.assertEqual(svc.stats["sockets_open"], 0)
        t = self.open(sv, svc, buffer=1024)
        self.assertEqual(self.pump(port, sv, svc, t), data)
        self.assertEqual(t.result(), (zn.OK, 700))
        sv.as_worker(t.close)
        svc.poll()
        self.assertEqual(sv.operations(1), 0)
        self.assertEqual(svc.active(), 0)
        self.assertEqual(svc.stats["double_end"], 0)

    def test_event_and_callback_transfers_coexist(self):
        data = body(600)
        port, sv, svc = make([HEAD_OK % 600 + data, b""])
        legacy = sv.as_worker(svc.open, "https://h.test/a", buffer=1024)
        t = self.open(sv, svc, url="https://h.test/b", buffer=1024)
        for _ in range(20):
            svc.poll()
            port.now += 10
        kinds = sorted({k for _g, k, _a in sv.queues[1]})
        self.assertEqual(kinds, [zn.EV_READABLE, sv.EVENT_OPERATION])
        self.assertIsNone(legacy.op)
        self.assertIsNotNone(t.op)


class RadioPort(ScriptPort):
    """ScriptPort that records join and leave calls with their virtual time.
    A join brings the link up only while `answer` is set; `raise_in` names a
    call ("join" or "leave") whose next invocation raises OSError."""

    def __init__(self, script=(), **kw):
        super().__init__(script, **kw)
        self.calls = []
        self.answer = False
        self.raise_in = None

    def _call(self, name):
        self.calls.append((name, self.now))
        if self.raise_in == name:
            self.raise_in = None
            raise OSError(5, "radio")

    def join(self, config):
        self._call("join")
        if self.answer:
            self.up = True

    def leave(self):
        self._call("leave")
        self.up = False


def radio(script=()):
    port = RadioPort(script)
    sv = Sup()
    svc = zn.Service(port, sv)
    svc.configure({"ssid": "x"}, b"ca")
    port.up = False
    return port, sv, svc


# HF11: pauses before each automatic retry, counted from the end of the
# previous attempt (the moment the link entered lost or failed).
PAUSES = (5000, 15000, 30000, 60000, 60000, 60000)
JOIN_MS = 30000


class LinkRecoveryTests(unittest.TestCase):
    """HF11: the service leaves `lost` and `failed` by itself."""

    def open(self, sv, svc, url="https://h.test:8443/paced/x", **kw):
        return sv.as_worker(svc.open, url, **kw)

    def drain(self, port, sv, svc, t, steps=200):
        for _ in range(steps):
            svc.poll()
            port.now += 10
            buf = bytearray(256)
            while sv.as_worker(t.readinto, buf):
                pass
            if t.result() is not None:
                return t.result()
        return t.result()

    def up_and_drop(self, port, svc):
        port.answer = True
        svc.join()
        run(port, svc, 2)
        self.assertEqual(svc.link, zn.LINK_UP)
        port.answer = False
        port.calls.clear()
        port.up = False
        svc.poll()
        self.assertEqual(svc.link, zn.LINK_LOST)
        t0 = port.now
        port.now += 10
        return t0

    def joins_at(self, port):
        return [t for name, t in port.calls if name == "join"]

    def test_link_returns_by_itself(self):
        data = body(300)
        port, sv, svc = radio([HEAD_OK % 300 + data, b""])
        self.up_and_drop(port, svc)
        joins = svc.stats["joins"]
        run(port, svc, 100)
        self.assertEqual(svc.link, zn.LINK_LOST)
        port.up = True  # the driver joined again on its own
        svc.poll()
        self.assertEqual(svc.link, zn.LINK_UP)
        self.assertEqual(port.calls, [])
        self.assertEqual(svc.stats["joins"], joins)
        self.assertEqual(svc.stats["link_lost"], 1)
        self.assertEqual(svc.stats["retries"], 0)
        t = self.open(sv, svc, buffer=512)
        self.assertEqual(self.drain(port, sv, svc, t), (zn.OK, 300))
        self.assertEqual(len(port.conns), 1)

    def test_failed_link_returns_by_itself(self):
        port, sv, svc = radio()
        svc.join(timeout_ms=1000)
        run(port, svc, 101)
        self.assertEqual(svc.link, zn.LINK_FAILED)
        port.up = True
        svc.poll()
        self.assertEqual(svc.link, zn.LINK_UP)
        self.assertEqual(svc.stats["joins"], 1)

    def test_retry_schedule(self):
        port, sv, svc = radio()
        t0 = self.up_and_drop(port, svc)
        joins = svc.stats["joins"]
        run(port, svc, 499)
        self.assertEqual(port.calls, [], "no join before 5 s")
        run(port, svc, 1)
        self.assertEqual(port.calls, [("leave", t0 + 5000), ("join", t0 + 5000)])
        self.assertEqual(svc.link, zn.LINK_JOINING)
        run(port, svc, 33000, ms=10)  # 330 s
        expected = []
        t = t0
        for pause in PAUSES:
            t += pause
            if t > port.now:
                break
            expected += [("leave", t), ("join", t)]
            t += JOIN_MS
        # A retry that times out does not call leave(): only the leave right
        # before each join appears.
        self.assertEqual(port.calls, expected)
        self.assertGreaterEqual(len(expected), 10)
        self.assertEqual(svc.stats["joins"] - joins, len(expected) // 2)
        self.assertEqual(svc.stats["retries"], len(expected) // 2)
        self.assertEqual(svc.stats["link_lost"], 1)

    def test_no_retry_after_leave(self):
        for when in (0, 2000, 6000):  # lost, lost, during a retry join
            port, sv, svc = radio()
            self.up_and_drop(port, svc)
            run(port, svc, when // 10)
            svc.leave()
            port.calls.clear()
            run(port, svc, 30000)  # 300 s
            self.assertEqual(self.joins_at(port), [], when)

    def test_no_retry_after_shutdown(self):
        port, sv, svc = radio()
        self.up_and_drop(port, svc)
        svc.shutdown()
        port.calls.clear()
        run(port, svc, 30000)
        self.assertEqual(port.calls, [])
        self.assertEqual(svc.link, zn.LINK_OFF)

    def test_no_retry_from_off_or_unconfigured(self):
        port, sv, svc = radio()
        run(port, svc, 30000)
        self.assertEqual(port.calls, [])
        port, sv, svc = radio()
        svc._config = None
        svc.link = zn.LINK_LOST
        run(port, svc, 30000)
        self.assertEqual(port.calls, [])

    def test_first_join_failure_is_retried(self):
        port, sv, svc = radio()
        svc.join()
        states = []
        for _ in range(3600):  # 36 s
            svc.poll()
            states.append(svc.link)
            port.now += 10
        # The first join keeps leave-on-timeout; the retry follows 5 s later.
        self.assertEqual(port.calls, [("join", 1000), ("leave", 31000), ("leave", 36000), ("join", 36000)])
        self.assertIn(zn.LINK_FAILED, states)
        self.assertEqual(states[states.index(zn.LINK_FAILED) - 1], zn.LINK_JOINING)
        self.assertGreaterEqual(states.count(zn.LINK_FAILED), 2)
        # The retry times out at 66 s without leaving.
        run(port, svc, 3100)
        self.assertEqual(port.calls[4:], [])
        self.assertEqual(svc.link, zn.LINK_FAILED)
        # It joins in the next attempt, 15 s later.
        port.answer = True
        run(port, svc, 1500)
        self.assertEqual(port.calls[4:], [("leave", 81000), ("join", 81000)])
        self.assertEqual(svc.link, zn.LINK_UP)
        self.assertEqual(svc.stats["retries"], 2)
        self.assertEqual(svc.stats["joins"], 3)

    def test_retry_that_raises(self):
        for where in ("join", "leave"):
            port, sv, svc = radio([None] * 100)
            t0 = self.up_and_drop(port, svc)
            run(port, svc, 499)
            t = self.open(sv, svc)
            port.raise_in = where
            svc.poll()  # the retry raises inside this poll
            self.assertEqual(svc.link, zn.LINK_FAILED, where)
            # The same poll still stepped the new transfer.
            self.assertEqual(t.result(), (zn.ERR_LINK, zn.LINK_FAILED), where)
            self.assertEqual(svc.stats["retries"], 1)
            port.now += 10
            # The next attempt follows after the second pause.
            port.answer = True
            run(port, svc, 1499)
            self.assertEqual(self.joins_at(port)[1:], [], where)
            run(port, svc, 1)
            self.assertEqual(self.joins_at(port)[-1], t0 + 5000 + 15000, where)
            run(port, svc, 1)
            self.assertEqual(svc.link, zn.LINK_UP, where)
            self.assertEqual(svc.stats["retries"], 2)

    def test_success_resets_the_schedule(self):
        port, sv, svc = radio()
        t0 = self.up_and_drop(port, svc)
        run(port, svc, 3500)  # first retry at 5 s times out at 35 s
        port.answer = True
        run(port, svc, 1501)  # second retry at 50 s joins
        self.assertEqual(self.joins_at(port), [t0 + 5000, t0 + 50000])
        self.assertEqual(svc.link, zn.LINK_UP)
        port.answer = False
        port.calls.clear()
        port.up = False
        svc.poll()
        t1 = port.now
        self.assertEqual(svc.stats["link_lost"], 2)
        run(port, svc, 501)
        self.assertEqual(self.joins_at(port), [t1 + 5000])

    def test_transfers_during_a_retry(self):
        data = body(300)
        port, sv, svc = radio([HEAD_OK % 300 + data, b""])
        self.up_and_drop(port, svc)
        run(port, svc, 500)
        self.assertEqual(svc.link, zn.LINK_JOINING)
        # One waits for the retry and completes once the link is up.
        t = self.open(sv, svc, buffer=512)
        run(port, svc, 300)
        self.assertIsNone(t.result())
        self.assertEqual(t.phase, zn.WAIT_LINK)
        port.up = True
        self.assertEqual(self.drain(port, sv, svc, t), (zn.OK, 300))
        self.assertEqual(len(port.conns), 1)
        self.assertEqual(port.conns[0].sent.count(b"GET "), 1)
        # One that outlasts its deadline while the retry runs ends ERR_TIMEOUT.
        port, sv, svc = radio()
        self.up_and_drop(port, svc)
        run(port, svc, 500)
        t2 = self.open(sv, svc, deadline_ms=2000, idle_ms=2000)
        run(port, svc, 201)
        self.assertEqual(t2.result(), (zn.ERR_TIMEOUT, zn.WAIT_LINK))
        self.assertEqual(port.conns, [])
        self.assertEqual(svc.stats["double_end"], 0)

    def test_running_transfer_ends_once_at_the_drop(self):
        port, sv, svc = radio([None] * 10000)
        port.answer = True
        svc.join()
        run(port, svc, 2)
        t = self.open(sv, svc)
        run(port, svc, 3)
        self.assertEqual(t.phase, zn.HEAD)
        port.answer = False
        port.up = False
        svc.poll()
        self.assertEqual(t.result(), (zn.ERR_LINK, zn.LINK_LOST))
        port.answer = True
        run(port, svc, 600)
        self.assertEqual(svc.link, zn.LINK_UP)
        self.assertEqual(ends(sv.take()), [(t.id, zn.ERR_LINK)])
        self.assertEqual(len(port.conns), 1)
        self.assertEqual(svc.stats["double_end"], 0)


class StatusPort(RadioPort):
    """RadioPort with the device port's optional reports: the driver's
    status, signal, address and power saving. `stale` keeps the link up
    after leave(), as CYW43 does until its link-down event arrives."""

    def __init__(self, script=(), **kw):
        super().__init__(script, **kw)
        self.status = 0
        self.stale = False
        self.pm = []

    def leave(self):
        self._call("leave")
        if not self.stale:
            self.up = False

    def join_failed(self):
        return self.status in (-1, -2, -3)

    def join_status(self):
        return self.status

    def rssi(self):
        return -61

    def ip(self):
        return "192.0.2.7"

    def set_power_save(self, on):
        self.pm.append(on)


def status_radio(script=()):
    port = StatusPort(script)
    sv = Sup()
    svc = zn.Service(port, sv)
    svc.configure({"ssid": "x"}, b"ca")
    port.up = False
    return port, sv, svc


class SingleAttemptTests(unittest.TestCase):
    """SET03: join(once=True), the stale-link guard, failure reasons and the
    reports the settings UI reads."""

    def joins(self, port):
        return [t for name, t in port.calls if name == "join"]

    def test_failed_single_attempt_is_not_retried(self):
        for status, failure in ((-3, zn.FAIL_REJECTED), (-2, zn.FAIL_NOT_FOUND), (-1, zn.FAIL_JOIN)):
            port, sv, svc = status_radio()
            svc.join(once=True)
            run(port, svc, 5)
            port.status = status
            svc.poll()
            self.assertEqual(svc.link, zn.LINK_FAILED, status)
            self.assertEqual(svc.failure, failure, status)
            self.assertEqual(port.calls[-1][0], "leave", status)
            port.status = 0
            run(port, svc, 30000)  # 300 s
            self.assertEqual(len(self.joins(port)), 1, status)
            self.assertEqual(svc.stats["retries"], 0, status)
            self.assertEqual(svc.link, zn.LINK_FAILED, status)

    def test_single_attempt_timeout(self):
        for status, failure in ((1, zn.FAIL_TIMEOUT), (2, zn.FAIL_NO_ADDRESS)):
            port, sv, svc = status_radio()
            port.status = status
            svc.join(timeout_ms=1000, once=True)
            run(port, svc, 99)
            self.assertEqual(svc.link, zn.LINK_JOINING)
            run(port, svc, 2)
            self.assertEqual((svc.link, svc.failure), (zn.LINK_FAILED, failure))
            run(port, svc, 30000)
            self.assertEqual(len(self.joins(port)), 1)
        # Without a status report a timeout is a timeout.
        port, sv, svc = radio()
        svc.join(timeout_ms=1000, once=True)
        run(port, svc, 101)
        self.assertEqual(svc.failure, zn.FAIL_TIMEOUT)

    def test_ordinary_join_failure_still_retried(self):
        port, sv, svc = status_radio()
        svc.join()
        run(port, svc, 2)
        port.status = -3
        svc.poll()
        self.assertEqual(svc.failure, zn.FAIL_REJECTED)
        port.status = 0
        run(port, svc, 600)
        self.assertEqual(len(self.joins(port)), 2)
        self.assertIsNone(svc.failure, "a new attempt clears the reason")

    def test_successful_single_attempt_retries_after_loss(self):
        port, sv, svc = status_radio()
        port.answer = True
        svc.join(once=True)
        run(port, svc, 2)
        self.assertEqual(svc.link, zn.LINK_UP)
        port.answer = False
        port.up = False
        svc.poll()
        self.assertEqual(svc.link, zn.LINK_LOST)
        run(port, svc, 501)
        self.assertEqual(len(self.joins(port)), 2, "the same network is joined again after 5 s")
        self.assertEqual(svc.stats["retries"], 1)

    def test_stale_link_after_leave_is_not_the_new_join(self):
        port, sv, svc = status_radio()
        port.answer = True
        svc.join()
        run(port, svc, 2)
        self.assertEqual(svc.link, zn.LINK_UP)
        # leave() returns while the driver still reports the old link.
        port.stale = True
        port.answer = False
        svc.leave()
        svc.configure({"ssid": "y"}, b"ca")
        svc.join(timeout_ms=2000, once=True)
        run(port, svc, 100)
        self.assertEqual(svc.link, zn.LINK_JOINING, "the old network's link does not count")
        port.up = False  # the driver's link-down event
        svc.poll()
        self.assertEqual(svc.link, zn.LINK_JOINING)
        port.up = True  # the new association
        svc.poll()
        self.assertEqual(svc.link, zn.LINK_UP)
        # A stale link that never drops ends the attempt at its deadline.
        port, sv, svc = status_radio()
        port.answer = True
        svc.join()
        run(port, svc, 2)
        port.stale = True
        port.answer = False
        svc.leave()
        svc.join(timeout_ms=1000, once=True)
        run(port, svc, 101)
        self.assertEqual((svc.link, svc.failure), (zn.LINK_FAILED, zn.FAIL_TIMEOUT))
        run(port, svc, 30000)
        self.assertEqual(len(self.joins(port)), 2)

    def test_first_join_without_leave_accepts_an_up_link(self):
        # A join that follows no leave() keeps the old behaviour: a port
        # that reads up is up (boot after a soft reset with the radio on).
        port, sv, svc = status_radio()
        port.up = True
        svc.join()
        svc.poll()
        self.assertEqual(svc.link, zn.LINK_UP)

    def test_reports(self):
        port, sv, svc = status_radio([None] * 100)
        self.assertEqual(svc.details(), {"rssi": None, "ip": None})
        self.assertEqual(svc.network(), "x")
        port.answer = True
        svc.join()
        run(port, svc, 2)
        self.assertEqual(svc.details(), {"rssi": -61, "ip": "192.0.2.7"})
        self.assertEqual(svc.live_transfers(), 0)
        t1 = sv.as_worker(svc.open, "https://h.test/a")
        t2 = sv.as_worker(svc.open, "https://h.test/b")
        self.assertEqual(svc.live_transfers(), 2)
        sv.as_worker(t1.close)
        self.assertEqual(svc.live_transfers(), 1)
        svc._finish(t2, zn.ERR_LINK, 0)
        self.assertEqual(svc.live_transfers(), 0)
        svc.configure(None, b"ca")
        self.assertIsNone(svc.network())
        # A port without the optional reports.
        port, sv, svc = radio()
        port.answer = True
        svc.join()
        run(port, svc, 2)
        self.assertEqual(svc.details(), {"rssi": None, "ip": None})

    def test_power_save_is_reversible_and_off_by_default(self):
        port, sv, svc = status_radio()
        self.assertFalse(svc.power_save)
        self.assertTrue(svc.set_power_save(True))
        self.assertFalse(svc.set_power_save(False))
        self.assertEqual(port.pm, [True, False])
        port, sv, svc = radio()  # no set_power_save in the port
        self.assertTrue(svc.set_power_save(True))
        self.assertTrue(svc.power_save)

    def test_raising_retry_reports_radio(self):
        port, sv, svc = status_radio()
        port.answer = True
        svc.join()
        run(port, svc, 2)
        port.answer = False
        port.up = False
        svc.poll()
        port.raise_in = "join"
        run(port, svc, 501)
        self.assertEqual((svc.link, svc.failure), (zn.LINK_FAILED, zn.FAIL_RADIO))


if __name__ == "__main__":
    unittest.main()

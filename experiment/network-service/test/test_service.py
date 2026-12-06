# SPDX-License-Identifier: Apache-2.0
"""Unit tests of zeniba_net.Service with a scripted transport and a manual
clock. They cover the contract that does not need a real TLS server: event
delivery under a full queue, generation checks, ownership, bounds, HTTP
parsing, deadlines and resource release on every path."""

from __future__ import annotations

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
        self.reads = []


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
        self.conns.append(c)
        return c

    def connected(self, c):
        if not self.connect_ok:
            raise ConnectionRefusedError(111, "refused")
        return True

    def wrap_tls(self, c, host, ca):
        c.host = host
        return c

    def send(self, c, data):
        if self.send_block:
            self.send_block -= 1
            return None
        c.sent += data
        return len(data)

    def recv(self, c, n):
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
        c.closed = True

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
            (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n", zn.ERR_PROTOCOL, 6),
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
        # A new transfer on a lost link fails at once; nothing reconnects.
        t2 = self.open(sv, svc)
        run(port, svc, 3)
        self.assertEqual(t2.result(), (zn.ERR_LINK, zn.LINK_LOST))
        self.assertEqual(len(port.conns), 1)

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


if __name__ == "__main__":
    unittest.main()

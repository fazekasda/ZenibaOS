# SPDX-License-Identifier: Apache-2.0
"""Tests of the SNTP query (SET09A). Packets are synthetic and the service
runs on a scripted port with a manual clock. MicroPythonTime runs the badge's
device port under the MicroPython unix port against a UDP server on loopback.
Nothing here contacts another host."""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import zeniba_net as zn  # noqa: E402
from host_rig import FIXTURE_HOST, Fixture  # noqa: E402
from test_service import HEAD_OK, WORKER, StatusPort, Sup, body, ends, run  # noqa: E402

NTP_UNIX = 2208988800
UTC_2026 = 1797120000  # 2026-12-13T00:00:00Z
ERA_1 = 2085978496  # 2036-02-07T06:28:16Z, NTP seconds 0 again
COOKIE = bytes(range(1, 9))


def reply(cookie=COOKIE, utc=UTC_2026, fraction=0x80000000, leap=0, version=4, mode=4, stratum=2, seconds=None):
    """A 48-byte server message with the request's cookie as its originate."""
    if seconds is None:
        seconds = (utc + NTP_UNIX) & 0xFFFFFFFF
    out = bytearray(48)
    out[0] = leap << 6 | version << 3 | mode
    out[1] = stratum
    out[24:32] = cookie
    out[40:44] = seconds.to_bytes(4, "big")
    out[44:48] = fraction.to_bytes(4, "big")
    return bytes(out)


class UdpSock:
    def __init__(self, addr, port):
        self.peer = (addr, port)
        self.sent = []
        self.inbox = []  # (data, from_server) or an exception
        self.close_calls = 0


class TimePort(StatusPort):
    """StatusPort with the device port's UDP calls. `cookies` counts up, so
    every query has its own. `fail` names calls that raise."""

    def __init__(self, script=(), **kw):
        super().__init__(script, **kw)
        self.udp = []
        self.fail = {}
        self.cookies = 0
        self.dns_open = set()
        self.reads = 0
        self.short_send = False

    def _maybe(self, name):
        if name in self.fail:
            raise self.fail[name]

    def dns_start(self, host):
        self._maybe("dns_start")
        token = super().dns_start(host)
        self.dns_open.add(token)
        return token

    def dns_poll(self, token):
        self._maybe("dns_poll")
        r = super().dns_poll(token)
        if r[0]:
            self.dns_open.remove(token)
        return r

    def dns_cancel(self, token):
        super().dns_cancel(token)
        self.dns_open.discard(token)
        self._maybe("dns_cancel")

    def random(self, n):
        self._maybe("random")
        self.cookies += 1
        return bytes([self.cookies]) * n

    def udp_open(self, addr, port):
        self._maybe("udp_open")
        s = UdpSock(addr, port)
        self.udp.append(s)
        return s

    def udp_send(self, s, data):
        self._maybe("udp_send")
        s.sent.append(data)
        return 10 if self.short_send else len(data)

    def udp_recv(self, s, n):
        assert not s.close_calls, "read after close"
        self.reads += 1
        if not s.inbox:
            return None
        item = s.inbox.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item[0][:n], item[1]

    def close(self, s):
        if isinstance(s, UdpSock):
            s.close_calls += 1
            self._maybe("close")
            return
        super().close(s)


class ParseTests(unittest.TestCase):
    def parse(self, **kw):
        return zn.parse_time(reply(**kw), COOKIE)

    def test_valid(self):
        self.assertEqual(self.parse(), (zn.TIME_OK, UTC_2026, 500))
        self.assertEqual(self.parse(fraction=0xFFFFFFFF), (zn.TIME_OK, UTC_2026, 999))
        for kw in ({"stratum": 1}, {"stratum": 15}, {"leap": 1}, {"leap": 2}):
            self.assertEqual(self.parse(**kw)[0], zn.TIME_OK, kw)

    def test_foreign(self):
        good = reply()
        for data in (b"", good[:47], good + b"\0", good + bytes(20)):
            self.assertEqual(zn.parse_time(data, COOKIE)[0], zn.TIME_FOREIGN, len(data))
        for i in range(8):
            wrong = bytearray(COOKIE)
            wrong[i] ^= 1
            self.assertEqual(zn.parse_time(good, bytes(wrong))[0], zn.TIME_FOREIGN)

    def test_refused_fields(self):
        for mode in (0, 1, 2, 3, 5, 6, 7):
            self.assertEqual(self.parse(mode=mode)[0], zn.TIME_MODE, mode)
        for version in (0, 1, 2, 3, 5, 6, 7):
            self.assertEqual(self.parse(version=version)[0], zn.TIME_VERSION, version)
        self.assertEqual(self.parse(stratum=0)[0], zn.TIME_KISS)
        self.assertEqual(self.parse(stratum=0, leap=3)[0], zn.TIME_KISS)
        self.assertEqual(self.parse(leap=3)[0], zn.TIME_LEAP)
        for stratum in (16, 17, 255):
            self.assertEqual(self.parse(stratum=stratum)[0], zn.TIME_STRATUM, stratum)
        self.assertEqual(self.parse(seconds=0, fraction=0)[0], zn.TIME_ZERO)

    def test_range_and_2036(self):
        for utc in (zn.MIN_UTC, ERA_1 - 1, ERA_1, ERA_1 + 1, zn.MAX_UTC):
            self.assertEqual(self.parse(utc=utc), (zn.TIME_OK, utc, 500), utc)
        # The first wire second of era 1 is 0, valid with a fraction.
        self.assertEqual(self.parse(seconds=0, fraction=1), (zn.TIME_OK, ERA_1, 0))
        self.assertEqual(self.parse(utc=ERA_1 - 1)[0:2], self.parse(seconds=0xFFFFFFFF)[0:2])
        self.assertEqual(self.parse(utc=zn.MIN_UTC - 1)[0], zn.TIME_RANGE)
        self.assertEqual(self.parse(utc=zn.MAX_UTC + 1)[0], zn.TIME_RANGE)

    def test_bounds_are_the_documented_dates(self):
        import datetime

        utc = datetime.timezone.utc
        self.assertEqual(zn.MIN_UTC, datetime.datetime(zn.MIN_UTC_YEAR, 1, 1, tzinfo=utc).timestamp())
        self.assertEqual(zn.MAX_UTC, datetime.datetime(2099, 12, 31, 23, 59, 59, tzinfo=utc).timestamp())


class QueryTests(unittest.TestCase):
    def make(self, script=(), **kw):
        port = TimePort(script, **kw)
        svc = zn.Service(port, Sup())
        svc.configure({"ssid": "x"}, b"ca")
        svc.link = zn.LINK_UP
        return port, svc.sv, svc

    def ask(self, svc, polls=1):
        q = svc.query_time("ntp.test")
        for _ in range(polls):
            svc.poll()
        return q

    def answer(self, port, **kw):
        s = port.udp[-1]
        s.inbox.append((reply(s.sent[0][40:48], **kw), True))

    def released(self, port, svc):
        self.assertEqual(port.dns_open, set())
        self.assertEqual([s.close_calls for s in port.udp], [1] * len(port.udp))
        self.assertEqual((svc.stats["sockets_open"], svc.stats["dns_open"]), (0, 0))

    def test_good_query(self):
        # The clock is unset: that is when network time is needed.
        port, sv, svc = self.make(year=2021)
        q = self.ask(svc)
        self.assertIsNone(q.result())
        self.assertIsNone(q.utc())
        s = port.udp[0]
        self.assertEqual(s.peer, ("10.0.0.2", 123))
        self.assertEqual(s.sent, [b"\x23" + bytes(39) + b"\x01" * 8])
        port.now += 40
        self.answer(port)
        svc.poll()
        self.assertEqual(q.result(), (zn.OK, 0))
        self.assertEqual((q.utc(), q.rtt_ms, q.ignored), (UTC_2026, 40, 0))
        self.released(port, svc)
        run(port, svc, 100)
        self.assertEqual(len(s.sent), 1)
        self.assertEqual(svc.stats["time_ended"][zn.OK], 1)
        self.assertEqual(svc.stats["ended"], [0] * zn.CODES)

    def test_utc_advances_and_expires(self):
        port, sv, svc = self.make()
        q = self.ask(svc)
        self.answer(port)  # .5 s
        svc.poll()
        port.now += 499
        self.assertEqual(q.utc(), UTC_2026)
        port.now += 1
        self.assertEqual(q.utc(), UTC_2026 + 1)
        port.now += zn.TIME_MAX_AGE_MS - 500
        self.assertEqual(q.utc(), UTC_2026 + 60)
        port.now += 1
        self.assertIsNone(q.utc())
        svc.poll()
        # Ticks that wrapped back near the reading do not revive it.
        port.now -= 1000
        self.assertIsNone(q.utc())
        self.assertEqual(q.result(), (zn.OK, 0))

    def test_utc_after_new_query_or_shutdown(self):
        port, sv, svc = self.make()
        q = self.ask(svc)
        self.answer(port)
        svc.poll()
        port.now += zn.TIME_INTERVAL_MS
        self.assertEqual(q.utc(), UTC_2026 + 15)
        q2 = self.ask(svc)
        self.assertIsNone(q.utc())
        self.answer(port)
        svc.poll()
        self.assertEqual(q2.utc(), UTC_2026)
        svc.shutdown()
        self.assertIsNone(q2.utc())

    def test_bad_replies_end_the_query(self):
        for kw, reason in (
            ({"mode": 3}, zn.TIME_MODE), ({"version": 3}, zn.TIME_VERSION), ({"stratum": 0}, zn.TIME_KISS),
            ({"leap": 3}, zn.TIME_LEAP), ({"stratum": 16}, zn.TIME_STRATUM),
            ({"seconds": 0, "fraction": 0}, zn.TIME_ZERO), ({"utc": zn.MIN_UTC - 1}, zn.TIME_RANGE),
        ):
            port, sv, svc = self.make()
            q = self.ask(svc)
            self.answer(port, **kw)
            self.answer(port)  # a good one behind it is not read
            svc.poll()
            self.assertEqual(q.result(), (zn.ERR_PROTOCOL, reason))
            self.assertIsNone(q.utc())
            self.released(port, svc)

    def test_foreign_datagrams_are_ignored(self):
        port, sv, svc = self.make()
        q = self.ask(svc)
        s = port.udp[0]
        good = reply(s.sent[0][40:48])
        s.inbox += [(good, False), (good[:47], True), (good + b"\0", True), (reply(b"\x02" * 8), True)]
        svc.poll()
        self.assertIsNone(q.result())
        self.assertEqual(q.ignored, 4)
        s.inbox.append((good, True))
        svc.poll()
        self.assertEqual(q.result(), (zn.OK, 0))

    def test_flood_is_bounded_per_poll_and_by_the_deadline(self):
        port, sv, svc = self.make()
        q = self.ask(svc)
        s = port.udp[0]
        for _ in range(499):
            s.inbox = [(b"junk", True)] * 50
            port.reads = 0
            port.now += 10
            svc.poll()
            self.assertEqual(port.reads, zn.TIME_READS)
        self.assertIsNone(q.result())
        port.now += 10
        svc.poll()
        self.assertEqual(q.result(), (zn.ERR_TIMEOUT, zn.HEAD))
        self.released(port, svc)

    def test_deadline_covers_the_lookup(self):
        port, sv, svc = self.make()
        port.dns_result = (0, None)
        q = self.ask(svc)
        port.now += zn.TIME_DEADLINE_MS - 1
        svc.poll()
        self.assertIsNone(q.result())
        port.now += 1
        svc.poll()
        self.assertEqual(q.result(), (zn.ERR_TIMEOUT, zn.RESOLVING))
        self.assertEqual((port.dns_cancelled, port.udp), (1, []))
        self.released(port, svc)
        # One deadline for both steps, and no answer is taken after it.
        port, sv, svc = self.make()
        port.dns_result = (0, None)
        q = self.ask(svc)
        port.now += 4000
        port.dns_result = (1, "10.0.0.2")
        svc.poll()
        self.answer(port)
        port.now += 1000
        svc.poll()
        self.assertEqual(q.result(), (zn.ERR_TIMEOUT, zn.HEAD))
        self.released(port, svc)

    def test_lookup_failure(self):
        port, sv, svc = self.make()
        port.dns_result = (-100, None)
        self.assertEqual(self.ask(svc).result(), (zn.ERR_DNS, 100))
        self.released(port, svc)

    def test_port_exceptions_release_everything(self):
        for name, exc, want in (
            ("dns_start", OSError(16), (zn.ERR_DNS, 16)),
            ("dns_start", ValueError("host"), (zn.ERR_DNS, 0)),
            ("dns_poll", OSError(-3), (zn.ERR_DNS, 3)),
            ("udp_open", OSError(12), (zn.ERR_IO, 12)),
            ("udp_open", MemoryError(), (zn.ERR_IO, 0xFFFF)),
            ("random", OSError(5), (zn.ERR_IO, 5)),
            ("udp_send", OSError(113), (zn.ERR_IO, 113)),
        ):
            port, sv, svc = self.make()
            port.fail[name] = exc
            self.assertEqual(self.ask(svc).result(), want, name)
            self.released(port, svc)
        port, sv, svc = self.make()
        port.short_send = True
        self.assertEqual(self.ask(svc).result(), (zn.ERR_IO, 0))
        self.released(port, svc)
        port, sv, svc = self.make()
        q = self.ask(svc)
        port.udp[0].inbox.append(OSError(104))
        svc.poll()
        self.assertEqual(q.result(), (zn.ERR_IO, 104))
        self.released(port, svc)

    def phases(self):
        """(port, svc, query) in each phase a query can be ended in."""
        for polls, pending in ((0, False), (1, True), (1, False)):
            port, sv, svc = self.make()
            if pending:
                port.dns_result = (0, None)
            q = self.ask(svc, polls)
            yield port, svc, q

    def test_cancel(self):
        for port, svc, q in self.phases():
            q.cancel()
            self.assertEqual(q.result(), (zn.ERR_CANCELLED, 0))
            self.released(port, svc)
            q.cancel()
            run(port, svc, 10)
            self.assertEqual(svc.stats["time_ended"][zn.ERR_CANCELLED], 1)
            self.released(port, svc)

    def test_cancel_after_the_answer_keeps_it(self):
        port, sv, svc = self.make()
        q = self.ask(svc)
        self.answer(port)
        svc.poll()
        q.cancel()
        self.assertEqual((q.result(), q.utc()), ((zn.OK, 0), UTC_2026))

    def test_link_loss(self):
        for port, svc, q in self.phases():
            port.up = False
            svc.poll()
            self.assertEqual(q.result(), (zn.ERR_LINK, zn.LINK_LOST))
            self.released(port, svc)

    def test_leave_join_and_shutdown_end_it_at_once(self):
        for end, code in (("leave", zn.ERR_LINK), ("join", zn.ERR_LINK), ("shutdown", zn.ERR_SHUTDOWN)):
            for port, svc, q in self.phases():
                port.answer = True  # a join is up before the next poll()
                getattr(svc, end)()
                self.assertEqual(q.result()[0], code, end)
                self.released(port, svc)

    def test_failing_release_does_not_stop_leave_or_shutdown(self):
        for end in ("leave", "shutdown"):
            for name in ("close", "dns_cancel"):
                port, sv, svc = self.make()
                if name == "dns_cancel":
                    port.dns_result = (0, None)
                q = self.ask(svc)
                port.fail[name] = OSError(5)
                getattr(svc, end)()
                self.assertIsNotNone(q.result())
                self.assertFalse(port.up)
                self.assertEqual(svc.stats["close_errors"], 1)
                self.released(port, svc)

    def test_link_not_up_sends_nothing(self):
        for state in (zn.LINK_OFF, zn.LINK_JOINING, zn.LINK_FAILED):
            port, sv, svc = self.make()
            port.up = False
            svc.link = state
            svc.join_deadline = port.now + 1000
            q = self.ask(svc)
            self.assertEqual(q.result(), (zn.ERR_LINK, state))
            self.assertEqual((port.dns, port.udp), ({}, []))
            # It cost no lookup, so the next query need not wait.
            self.assertEqual(svc.time_wait_ms(), 0)
        # After leave() the driver can report the link up for a while.
        port, sv, svc = self.make()
        port.stale = True
        svc.leave()
        self.assertEqual(self.ask(svc).result()[0], zn.ERR_LINK)
        self.assertEqual(port.dns, {})

    def test_trial_join_around_a_query(self):
        # The calls zeniba_wifi.join_network() makes.
        port, sv, svc = self.make()
        q = self.ask(svc)
        old = port.udp[0]
        svc.leave()
        svc.configure({"ssid": "y"}, b"ca")
        svc.join(once=True)
        self.assertEqual(q.result(), (zn.ERR_LINK, zn.LINK_UP))
        self.assertEqual(old.close_calls, 1)
        svc.poll()
        self.assertEqual(svc.link, zn.LINK_JOINING)
        port.up = True
        svc.poll()
        self.assertEqual((svc.link, svc.network(), svc.stats["joins"]), (zn.LINK_UP, "y", 1))
        port.now += svc.time_wait_ms()
        q = self.ask(svc)
        self.answer(port)
        svc.poll()
        self.assertEqual(q.result(), (zn.OK, 0))
        # A query never touches the association.
        self.assertEqual((svc.link, svc.stats["joins"]), (zn.LINK_UP, 1))

    def test_one_at_a_time_and_interval(self):
        port, sv, svc = self.make()
        q = svc.query_time("ntp.test")
        for _ in range(2):  # before its lookup, when no interval runs, and after
            with self.assertRaisesRegex(zn.NetError, "running"):
                svc.query_time("ntp.test")
            svc.poll()
        q.cancel()
        self.assertEqual(svc.time_wait_ms(), zn.TIME_INTERVAL_MS)
        port.now += zn.TIME_INTERVAL_MS - 1
        with self.assertRaises(zn.NetError):
            svc.query_time("ntp.test")
        self.assertEqual((len(port.dns), svc.stats["time_queries"]), (1, 1))
        port.now += 1
        svc.query_time("ntp.test")
        svc.poll()
        self.assertEqual(len(port.dns), 2)

    def test_interval_survives_tick_wrap(self):
        port, sv, svc = self.make()
        self.ask(svc).cancel()
        port.now += zn.TIME_INTERVAL_MS
        svc.poll()
        port.now -= 10000  # as after a wrap
        self.assertEqual(svc.time_wait_ms(), 0)

    def test_arguments(self):
        port, sv, svc = self.make()
        for host in ("", "a b", "a/b", "h\n", None, b"ntp.test", "x" * 254, "caf\xe9"):
            with self.assertRaises(ValueError, msg=repr(host)):
                svc.query_time(host)
        for p in (0, -1, 65536):
            with self.assertRaises(ValueError):
                svc.query_time("ntp.test", p)
        self.assertIsNone(svc._time)
        self.assertEqual(svc.query_time("NTP.Test").host, "ntp.test")

    def test_guests_are_refused(self):
        port, sv, svc = self.make()
        with self.assertRaises(zn.NetError):
            sv.as_worker(svc.query_time, "ntp.test")
        self.assertIsNone(svc._time)
        q = self.ask(svc)
        with self.assertRaises(zn.NetError):
            sv.as_worker(q.cancel)
        self.assertIsNone(q.result())
        self.assertEqual(svc.active(), 0)
        self.assertEqual(sv.take(), [])

    def test_nothing_starts_by_itself(self):
        port, sv, svc = self.make()
        port.answer = True
        svc.join()
        run(port, svc, 3000)
        self.assertEqual((port.dns, port.udp, svc.stats["time_queries"]), ({}, [], 0))

    def test_stopped_worker_leaves_the_query_alone(self):
        port, sv, svc = self.make()
        t = sv.as_worker(svc.open, "https://h.test/x")
        q = self.ask(svc)
        sv.generation[1] = 0
        svc.instance_stopped(*WORKER)
        svc.poll()
        self.assertEqual(t.result(), (zn.ERR_STOPPED, 0))
        self.answer(port)
        svc.poll()
        self.assertEqual(q.result(), (zn.OK, 0))

    def test_two_transfers_run_beside_a_query(self):
        """The transfers take the same number of polls, and end the same way,
        with and without a flooded query beside them."""
        data = body(3000)

        def transfers(with_query):
            port, sv, svc = self.make([HEAD_OK % 3000] + [data[i:i + 100] for i in range(0, 3000, 100)] + [b""])
            ts = [sv.as_worker(svc.open, "https://h.test/%d" % i, buffer=512) for i in range(2)]
            q = svc.query_time("ntp.test") if with_query else None
            got = [bytearray(), bytearray()]
            events = []
            polls = 0
            while len(ends(events)) < 2:
                polls += 1
                self.assertLess(polls, 200)
                svc.poll()
                port.now += 10
                if q and q.result() is None:
                    port.udp[0].inbox = [(b"junk", True)] * 4
                events += sv.take()
                for t, out in zip(ts, got):
                    buf = bytearray(64)
                    n = sv.as_worker(t.readinto, buf)
                    out += buf[:n]
            self.assertEqual([bytes(g) for g in got], [data, data])
            self.assertEqual([t.result() for t in ts], [(zn.OK, 3000)] * 2)
            if q:
                self.assertIsNone(q.result())
                self.assertEqual(svc.stats["sockets_peak"], 3)
                port.udp[0].inbox = []
                self.answer(port)
                svc.poll()
                self.assertEqual(q.result(), (zn.OK, 0))
                self.released(port, svc)
            self.assertTrue(all(c.closed for c in port.conns))
            return polls

        self.assertEqual(transfers(True), transfers(False))

    def test_query_ends_beside_a_stalled_transfer(self):
        port, sv, svc = self.make()
        port.pressure = [True]
        t = sv.as_worker(svc.open, "https://h.test/x")
        q = self.ask(svc)
        self.answer(port)
        svc.poll()
        self.assertEqual((q.result(), t.result()), ((zn.OK, 0), None))
        self.assertFalse(port.conns[0].closed)


MICROPYTHON = shutil.which("micropython")


@unittest.skipIf(MICROPYTHON is None, "no micropython binary on PATH")
class MicroPythonTime(unittest.TestCase):
    """mpy_time.py: the device port's UDP calls and the parser under
    MicroPython, beside a real TLS transfer from the P06 fixture."""

    def serve(self, sock, stray):
        """Sends a stray copy from another port, then a wrong cookie, then
        the answer. Stops when the socket closes."""
        while True:
            try:
                request, client = sock.recvfrom(100)
            except OSError:
                return
            if request == b"stop":
                return
            self.requests.append(request)
            good = reply(request[40:48], utc=ERA_1 + 5)
            stray.sendto(reply(request[40:48], utc=UTC_2026), client)
            sock.sendto(reply(bytes(8)), client)
            sock.sendto(good, client)

    def test_device_port(self):
        self.requests = []
        fixture = Fixture().start()
        self.addCleanup(fixture.stop)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as stray, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as silent:
            for s in (sock, stray, silent):
                s.bind(("127.0.0.1", 0))
            thread = threading.Thread(target=self.serve, args=(sock, stray), daemon=True)
            thread.start()
            try:
                out = subprocess.run(
                    [MICROPYTHON, str(HERE / "mpy_time.py"), str(HERE.parent), FIXTURE_HOST,
                     str(fixture.ports["good"]), str(fixture.state / "ca.der"),
                     str(sock.getsockname()[1]), str(silent.getsockname()[1])],
                    capture_output=True, text=True, timeout=120,
                )
            finally:
                stray.sendto(b"stop", sock.getsockname())
                thread.join(5)
        log = out.stdout + out.stderr
        print(log)
        self.assertEqual(out.returncode, 0, log)
        self.assertIn("TIME RESULT PASS 13/13", log)
        # One datagram per query, each with its own cookie.
        self.assertEqual(len(self.requests), 2, log)
        self.assertEqual([r[:40] for r in self.requests], [b"\x23" + bytes(39)] * 2)
        self.assertNotEqual(self.requests[0][40:], self.requests[1][40:])


if __name__ == "__main__":
    unittest.main()

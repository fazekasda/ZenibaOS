# SPDX-License-Identifier: Apache-2.0
"""Tests for wsbench.py. Host only: an in-process fake endpoint on loopback.

The fake speaks the N73 contract (RFC 6455 echo on /ws, four durable peers,
HTTP 503 for a fifth, close on a stalled send) and has modes that corrupt,
reorder or drop echoes so each failing check has a case. No badge, no network
beyond 127.0.0.1. Timings are short; the full run is ten minutes by default.
"""

import contextlib
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import wsbench

RFC_KEY = "dGhlIHNhbXBsZSBub25jZQ=="


class FakeBadge:
    """A loopback endpoint with the N73 echo contract and a stall-close deadline."""

    def __init__(self, capacity=4, stall_deadline=0.8, mode="echo", lag_s=0.15):
        self.capacity = capacity
        self.stall_deadline = stall_deadline
        self.mode = mode
        self.lag_s = lag_s
        self.active = 0
        self.refused = 0
        self.lock = threading.Lock()
        self.freed = threading.Condition(self.lock)
        self.lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.lsock.bind(("127.0.0.1", 0))
        self.lsock.listen(32)
        self.port = self.lsock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def url(self, path="/ws"):
        return "ws://127.0.0.1:%d%s" % (self.port, path)

    def close(self):
        self.lsock.close()

    def wait_until_free(self, limit_s=30.0):
        """Wait until every connection that has ended has given its place back.

        A connection keeps its place until its own thread sees that the client
        is gone. On a busy computer that can be after the client's next connect.
        """
        with self.lock:
            if not self.freed.wait_for(lambda: self.active == 0, limit_s):
                raise AssertionError("%d connections still active after %g s"
                                     % (self.active, limit_s))

    def _accept(self):
        while True:
            try:
                conn, _addr = self.lsock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            conn.settimeout(5)
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk or len(buf) > 8192:
                    return
                buf.extend(chunk)
            end = buf.index(b"\r\n\r\n") + 4
            lines = bytes(buf[:end]).decode("latin-1").split("\r\n")
            method, path, _ver = lines[0].split(" ", 2)
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    name, value = line.split(":", 1)
                    headers[name.strip().lower()] = value.strip()
            del buf[:end]
            if method != "GET" or path != "/ws":
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                return
            if (headers.get("sec-websocket-version") != "13"
                    or headers.get("origin") != "http://" + headers.get("host", "")):
                conn.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                return
            with self.lock:
                full = self.active >= self.capacity
                if full:
                    self.refused += 1
                else:
                    self.active += 1
            if full:
                conn.sendall(b"HTTP/1.1 503 Service Unavailable\r\n"
                             b"Connection: close\r\nContent-Length: 0\r\n\r\n")
                return
            try:
                accept = wsbench.accept_key(headers["sec-websocket-key"])
                conn.sendall(("HTTP/1.1 101 Switching Protocols\r\n"
                              "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                              "Sec-WebSocket-Accept: %s\r\n\r\n" % accept).encode("ascii"))
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
                self._loop(conn, buf)
            finally:
                with self.lock:
                    self.active -= 1
                    self.freed.notify_all()
        except OSError:
            return
        finally:
            with contextlib.suppress(OSError):
                conn.close()

    def _send(self, conn, opcode, payload):
        conn.settimeout(self.stall_deadline)
        try:
            conn.sendall(wsbench.encode_frame(opcode, payload))
        finally:
            conn.settimeout(None)

    def _loop(self, conn, buf):
        echoes = 0
        held = None
        conn.settimeout(None)
        while True:
            parsed = wsbench.parse_frame(buf)
            if parsed is None:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf.extend(chunk)
                continue
            _fin, op, masked, payload, used = parsed
            del buf[:used]
            if not masked:
                conn.sendall(wsbench.encode_frame(wsbench.OP_CLOSE, (1002).to_bytes(2, "big")))
                return
            if op == wsbench.OP_CLOSE:
                self._send(conn, wsbench.OP_CLOSE, payload[:2])
                return
            if op == wsbench.OP_PING:
                self._send(conn, wsbench.OP_PONG, payload)
                continue
            if op not in (wsbench.OP_TEXT, wsbench.OP_BIN):
                continue
            echoes += 1
            if self.mode == "lag" and echoes % 10 == 0:
                time.sleep(self.lag_s)
            if self.mode == "drop" and echoes % 7 == 0:
                continue
            out = payload
            if self.mode == "corrupt" and echoes % 5 == 0 and out:
                out = bytes([out[0] ^ 0x01]) + out[1:]
            if self.mode == "reorder":
                if held is None:
                    held = (op, out)
                    continue
                self._send(conn, op, out)
                self._send(conn, held[0], held[1])
                held = None
                continue
            self._send(conn, op, out)


def cfg_for(**overrides):
    """A short run's settings, parsed the way main() parses them."""
    args = ["ws://127.0.0.1:1/ws", "--soak-seconds", "2.5", "--cycles", "4", "--bursts", "2",
            "--stall-at", "0.6", "--stall-hold", "1.2", "--fifth-offset", "0.2",
            "--drain", "0.5", "--health-limit", "1.5", "--rate-bps", "32768",
            "--frame-bytes", "512", "--connect-timeout", "5", "--io-timeout", "1.5"]
    cfg = wsbench._parser().parse_args(args)
    cfg.url = None
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def run_against(fake, **overrides):
    cfg = cfg_for(**overrides)
    ep = wsbench.parse_endpoint(fake.url())
    run_soak = wsbench.run_soak

    def soak_when_free(*args):
        # The soak needs all four places, also that of the last connect cycle.
        fake.wait_until_free()
        return run_soak(*args)

    with mock.patch.object(wsbench, "run_soak", soak_when_free):
        return wsbench.run_bench(ep, cfg), cfg


def check_map(report):
    return {c["name"]: c for c in report["checks"]}


class FrameTests(unittest.TestCase):
    def test_accept_key_matches_rfc_example(self):
        self.assertEqual(wsbench.accept_key(RFC_KEY), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_rfc_unmasked_and_masked_hello(self):
        # RFC 6455 section 5.7: single unmasked text "Hello", and the masked form.
        self.assertEqual(wsbench.encode_frame(wsbench.OP_TEXT, b"Hello"),
                         bytes.fromhex("810548656c6c6f"))
        masked = wsbench.encode_frame(wsbench.OP_TEXT, b"Hello",
                                      mask_key=bytes.fromhex("37fa213d"))
        self.assertEqual(masked, bytes.fromhex("818537fa213d7f9f4d5158"))
        fin, op, is_masked, payload, used = wsbench.parse_frame(bytearray(masked))
        self.assertEqual((fin, op, is_masked, payload, used), (True, 1, True, b"Hello", 11))

    def test_extended_lengths_round_trip(self):
        for size in (125, 126, 1000, 2048, 65535):
            data = bytes(i & 0xFF for i in range(size))
            frame = wsbench.encode_frame(wsbench.OP_BIN, data, mask_key=b"\x01\x02\x03\x04")
            _fin, op, masked, payload, used = wsbench.parse_frame(bytearray(frame))
            self.assertEqual((op, masked, used, payload), (2, True, len(frame), data))

    def test_partial_frame_is_incomplete(self):
        frame = wsbench.encode_frame(wsbench.OP_TEXT, b"abcdef")
        for cut in range(len(frame)):
            self.assertIsNone(wsbench.parse_frame(bytearray(frame[:cut])))

    def test_malformed_headers_are_refused(self):
        bad = {
            "reserved bit": bytes([0xC1, 0x00]),
            "reserved opcode": bytes([0x83, 0x00]),
            "fragmented control": bytes([0x09, 0x00]),
            "long control": bytes([0x89, 0x7E, 0x00, 0x80]) + b"x" * 128,
            "frame over limit": bytes([0x82, 0x7F]) + (wsbench.MAX_RECV + 1).to_bytes(8, "big"),
        }
        for name, data in bad.items():
            with self.subTest(name):
                with self.assertRaises(wsbench.ProtocolError):
                    wsbench.parse_frame(bytearray(data))

    def test_server_masked_frame_is_refused(self):
        left, right = socket.socketpair()
        try:
            right.sendall(wsbench.encode_frame(wsbench.OP_TEXT, b"hi", mask_key=b"abcd"))
            sess = wsbench.Session(left)
            with self.assertRaises(wsbench.ProtocolError):
                sess.read_message()
        finally:
            left.close()
            right.close()


class ContractTests(unittest.TestCase):
    def test_messages_are_identified_and_exact(self):
        text = wsbench.make_message(wsbench.OP_TEXT, 2, 41, 64)
        binary = wsbench.make_message(wsbench.OP_BIN, 2, 42, 64)
        self.assertEqual(len(text), 64)
        self.assertEqual(len(binary), 64)
        self.assertEqual(wsbench.classify(wsbench.OP_TEXT, text), (2, 41))
        self.assertEqual(wsbench.classify(wsbench.OP_BIN, binary), (2, 42))
        self.assertIsNone(wsbench.classify(wsbench.OP_TEXT, b"tick 12"))
        self.assertIsNone(wsbench.classify(wsbench.OP_BIN, b"ZB"))

    def test_header_must_fit(self):
        with self.assertRaises(ValueError):
            wsbench.make_message(wsbench.OP_TEXT, 0, 0, 10)
        with self.assertRaises(ValueError):
            wsbench.make_message(wsbench.OP_BIN, 0, 0, 4)

    def test_schedule_paces_and_bursts(self):
        sched = wsbench.build_schedule(600, 256, 256, 5, 2048)
        paced = [s for s in sched if s[4] is False]
        bursts = [s for s in sched if s[4] is True]
        self.assertEqual(len(paced), 600)  # 600 s x 256 B/s / 256 B: one per second
        self.assertEqual(len(bursts), 5)
        self.assertTrue(all(s[3] == 2048 for s in bursts))
        self.assertEqual([s[1] for s in sched], list(range(len(sched))))
        self.assertEqual([s[2] for s in sched[:4]], [wsbench.OP_TEXT, wsbench.OP_BIN,
                                                    wsbench.OP_TEXT, wsbench.OP_BIN])
        self.assertAlmostEqual(paced[1][0] - paced[0][0], 1.0)
        self.assertTrue(all(abs(b[0] - round(b[0]) - 0.5) < 1e-9 for b in bursts))

    def test_summary_and_gaps(self):
        self.assertEqual(wsbench.summarize([]), {"n": 0})
        stats = wsbench.summarize([1.0, 2.0, 3.0, 4.0])
        self.assertEqual((stats["p50"], stats["max"], stats["n"]), (2.0, 4.0, 4))
        self.assertEqual(wsbench.summarize([0.5, 1.0])["max"], 1.0)

    def test_endpoint_parsing(self):
        ep = wsbench.parse_endpoint("ws://badge.local:8080")
        self.assertEqual(ep, ("badge.local", 8080, "/ws"))
        self.assertEqual(wsbench._host_header(ep), "badge.local:8080")
        with self.assertRaises(ValueError):
            wsbench.parse_endpoint("wss://badge.local/ws")


class FakeRunTests(unittest.TestCase):
    def test_full_short_run_passes(self):
        fake = FakeBadge(capacity=4, stall_deadline=0.8)
        try:
            # The drain is longer than the progress limit: silence during the
            # drain must not count against the endpoint.
            report, _cfg = run_against(fake, drain=2.0)
        finally:
            fake.close()
        checks = check_map(report)
        failed = [c for c in report["checks"] if not c["ok"]]
        self.assertEqual(report["verdict"], "pass", failed)
        self.assertEqual(checks["connect_cycles"]["ok"], True)
        self.assertEqual(report["logical_connections"]["connect_cycles"]["passed"], 4)
        self.assertEqual(report["logical_connections"]["fifth_probe"]["status"], 503)
        self.assertTrue(report["logical_connections"]["fifth_probe"]["connection_close"])
        healthy = [p for p in report["logical_connections"]["soak_peers"] if p["role"] == "healthy"]
        self.assertEqual(len(healthy), 3)
        for peer in healthy:
            self.assertEqual(peer["missing_at_end"], 0)
            self.assertEqual(peer["burst_echoed"], 2)
            self.assertTrue(peer["close_frame_after_stop"])
        stalled = [p for p in report["logical_connections"]["soak_peers"] if p["role"] == "stalled"]
        self.assertEqual(len(stalled), 1)
        self.assertTrue(stalled[0]["closed_before_stop"])
        self.assertEqual(report["physical_associations"]["observed"], False)
        self.assertEqual(report["physical_associations"]["distinct_local_addresses"], 1)
        self.assertEqual(report["bursts"]["count"], 2)

    def test_fifth_connection_accepted_fails(self):
        fake = FakeBadge(capacity=5, stall_deadline=0.5)
        try:
            report, _cfg = run_against(fake)
        finally:
            fake.close()
        self.assertEqual(report["verdict"], "fail")
        self.assertFalse(check_map(report)["fifth_refused"]["ok"])

    def test_stalled_peer_kept_open_fails(self):
        fake = FakeBadge(capacity=4, stall_deadline=60.0)
        try:
            report, _cfg = run_against(fake, stall_hold=1.2, drain=0.5)
        finally:
            fake.close()
        self.assertEqual(report["verdict"], "fail")
        self.assertFalse(check_map(report)["stalled_peer_closed"]["ok"])

    def test_corrupted_echo_fails_bytes_check(self):
        fake = FakeBadge(capacity=4, stall_deadline=0.5, mode="corrupt")
        try:
            report, _cfg = run_against(fake, stall_hold=0)
        finally:
            fake.close()
        self.assertFalse(check_map(report)["healthy_bytes_ordered"]["ok"])
        self.assertEqual(report["verdict"], "fail")

    def test_reordered_echo_fails_order_check(self):
        fake = FakeBadge(capacity=4, stall_deadline=0.5, mode="reorder")
        try:
            report, _cfg = run_against(fake, stall_hold=0)
        finally:
            fake.close()
        self.assertFalse(check_map(report)["healthy_bytes_ordered"]["ok"])
        peers = report["logical_connections"]["soak_peers"]
        self.assertTrue(any(p["order_errors"] or p["gaps"] for p in peers))

    def test_dropped_echo_fails_completeness(self):
        fake = FakeBadge(capacity=4, stall_deadline=0.5, mode="drop")
        try:
            report, _cfg = run_against(fake, stall_hold=0)
        finally:
            fake.close()
        self.assertFalse(check_map(report)["healthy_complete"]["ok"])

    def test_handshake_refusal_is_reported_not_raised(self):
        fake = FakeBadge(capacity=0, stall_deadline=0.5)
        try:
            report, _cfg = run_against(fake)
        finally:
            fake.close()
        self.assertEqual(report["verdict"], "fail")
        self.assertIn("soak_error", report)
        self.assertEqual(report["checks"][0]["name"], "soak_handshakes")


class ContractDefaultsTests(unittest.TestCase):
    def test_defaults_are_the_n85_contract(self):
        cfg = wsbench._parser().parse_args(["ws://h/ws"])
        self.assertEqual((cfg.frame_bytes, cfg.rate_bps), (256, 256))
        self.assertEqual((cfg.soak, cfg.cycles, cfg.bursts, cfg.burst_bytes),
                         (600.0, 100, 5, 2048))
        self.assertEqual((cfg.stall_hold, cfg.fifth_offset), (60.0, 1.0))
        self.assertEqual((cfg.health_limit, cfg.investigate_ms), (5.0, 100.0))

    def test_loopback_scope_is_labelled(self):
        self.assertTrue(wsbench.is_loopback("127.0.0.1"))
        self.assertTrue(wsbench.is_loopback("localhost"))
        self.assertFalse(wsbench.is_loopback("10.42.0.153"))
        self.assertFalse(wsbench.is_loopback("badge.example"))


class InvestigationTests(unittest.TestCase):
    def test_flags_do_not_change_the_verdict(self):
        # Every 10th echo waits 150 ms: above the 100 ms flag, far under the
        # 1.5 s health limit, so the run passes and reports flags.
        fake = FakeBadge(capacity=4, stall_deadline=0.8, mode="lag", lag_s=0.15)
        try:
            report, _cfg = run_against(fake, stall_hold=0, drain=2.0)
        finally:
            fake.close()
        self.assertEqual(report["verdict"], "pass", [c for c in report["checks"] if not c["ok"]])
        flags = report["investigation"]
        self.assertEqual(flags["verdict_effect"], "none")
        self.assertGreater(flags["healthy_send_to_echo_over"], 0)
        self.assertEqual(report["evidence_scope"]["kind"], "loopback-client-validation")
        self.assertFalse(report["backpressure"]["verified"])

    def test_health_limit_fails_independently_of_flags(self):
        fake = FakeBadge(capacity=4, stall_deadline=0.8, mode="lag", lag_s=0.15)
        try:
            report, _cfg = run_against(fake, stall_hold=0, drain=0.5, health_limit=0.05)
        finally:
            fake.close()
        self.assertEqual(report["verdict"], "fail")
        self.assertFalse(check_map(report)["healthy_send_to_echo_within_health_limit"]["ok"])
        self.assertGreater(report["investigation"]["healthy_send_to_echo_over"], 0)

    def test_off_contract_run_is_labelled(self):
        fake = FakeBadge(capacity=4, stall_deadline=0.8)
        try:
            report, _cfg = run_against(fake, stall_hold=0, drain=0.5)
        finally:
            fake.close()
        self.assertFalse(report["contract"]["n85_settings"])
        self.assertTrue(any("frame_bytes" in item for item in report["contract"]["off_contract"]))


class LateCountTests(unittest.TestCase):
    """Counts must come from every late echo, not from the capped example list."""

    def _peer(self, pid, late_paced, late_bursts, t0=100.0):
        peer = wsbench.Logical(pid, "healthy")
        seq = 0
        for burst, count in ((False, late_paced), (True, late_bursts)):
            for _ in range(count):
                t_sent = t0 + seq
                peer.sent[seq] = (wsbench.OP_TEXT, 256, t_sent, burst)
                peer.echo_log.append((seq, t_sent, t_sent + 0.15, burst))  # 150 ms
                peer.echoed += 1
                peer.burst_echoed += 1 if burst else 0
                seq += 1
        peer.next_expected = seq
        return peer

    def test_all_late_bursts_are_counted_beyond_the_example_cap(self):
        self.assertLess(wsbench.REPORT_LIMIT, 8)
        t0 = 100.0
        soak = {"t0": t0, "stall_window": None, "stop_at": t0 + 20}
        cfg = SimpleNamespace(investigate_ms=100.0, soak=10.0)
        peer = self._peer(0, late_paced=0, late_bursts=8, t0=t0)
        rep = wsbench._peer_report(peer, cfg, soak)
        self.assertEqual(rep["investigate_send_to_echo_over"], 8)
        self.assertEqual(rep["investigate_burst_send_to_echo_over"], 8)
        self.assertEqual(len(rep["investigate_examples"]), wsbench.REPORT_LIMIT)
        flags = wsbench._investigation([rep], cfg)
        self.assertEqual(flags["healthy_send_to_echo_over"], 8)
        self.assertEqual(flags["burst_send_to_echo_over"], 8)
        self.assertEqual(flags["verdict_effect"], "none")

    def test_mixed_late_echoes_split_correctly_across_peers(self):
        t0 = 100.0
        soak = {"t0": t0, "stall_window": None, "stop_at": t0 + 20}
        cfg = SimpleNamespace(investigate_ms=100.0, soak=10.0)
        reports = [
            wsbench._peer_report(self._peer(0, late_paced=7, late_bursts=6, t0=t0), cfg, soak),
            wsbench._peer_report(self._peer(1, late_paced=0, late_bursts=2, t0=t0), cfg, soak),
        ]
        flags = wsbench._investigation(reports, cfg)
        self.assertEqual(flags["healthy_send_to_echo_over"], 7 + 6 + 0 + 2)
        self.assertEqual(flags["burst_send_to_echo_over"], 6 + 2)
        self.assertLessEqual(len(flags["examples"]), wsbench.REPORT_LIMIT)


class CommandLineTests(unittest.TestCase):
    def test_rejects_wss_and_bad_timings(self):
        for argv in (["wss://h/ws"],
                     ["ws://h/ws", "--soak-seconds", "5", "--stall-at", "9"],
                     ["ws://h/ws", "--burst-bytes", "4096"],
                     ["ws://h/ws", "--soak-seconds", "5", "--stall-at", "4.5", "--fifth-offset", "1"]):
            with self.subTest(argv=argv):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as ctx:
                        wsbench.main(argv)
                self.assertEqual(ctx.exception.code, 2)

    def test_report_is_redacted_and_private(self):
        fake = FakeBadge(capacity=4, stall_deadline=0.5)
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "report.json")
            redact = os.path.join(tmp, "redact.txt")
            with open(redact, "w", encoding="utf-8") as handle:
                handle.write("nomatch-secret-value\n")
            argv = [fake.url(), "--soak-seconds", "2.5", "--cycles", "2", "--bursts", "1",
                    "--stall-at", "0.6", "--stall-hold", "1.2", "--fifth-offset", "0.2",
                    "--drain", "0.5", "--health-limit", "1.5", "--rate-bps", "32768",
                    "--frame-bytes", "512", "--out", out, "--redact-file", redact]
            with contextlib.redirect_stderr(io.StringIO()):
                code = wsbench.main(argv)
            fake.close()
            mode = os.stat(out).st_mode & 0o777
            with open(out, encoding="utf-8") as handle:
                text = handle.read()
        self.assertEqual(mode, 0o600)
        self.assertNotIn("127.0.0.1", text)
        self.assertIn("[redacted]", text)
        self.assertEqual(json.loads(text)["endpoint"]["host"], "[redacted]")
        self.assertIn(code, (0, 1))


if __name__ == "__main__":
    unittest.main()

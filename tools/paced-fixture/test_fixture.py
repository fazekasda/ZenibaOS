# SPDX-License-Identifier: Apache-2.0
"""Host verification for the paced HTTPS fixture.

Run inside the development shell:

    python3 -m unittest discover -s tools/paced-fixture -v

The tests generate throwaway certificates in a temporary directory, start the
server on a loopback port and fetch from it with certificate verification.
"""

from __future__ import annotations

import hashlib
import socket
import ssl
import tempfile
import threading
import time
import unittest
from pathlib import Path

import fixture

HOST = "zeniba-fixture.test"
PAUSE_MS = 400
SIZE = 10_000
CHUNK = 1024


class FixtureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.state = Path(cls._tmp.name) / "state"
        fixture.generate_certs(cls.state, [HOST], ["127.0.0.1"], days=1, force=False)
        cls.servers = {}
        for variant in fixture.VARIANTS:
            log = fixture.EventLog()
            server = fixture.make_server(cls.state, variant, "127.0.0.1", 0, log)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            cls.servers[variant] = (server, log)

    @classmethod
    def tearDownClass(cls):
        for server, log in cls.servers.values():
            server.shutdown()
            server.server_close()
            log.close()
        cls._tmp.cleanup()

    def fetcher(self, variant="good", ca=None, hostname=HOST):
        server, _ = self.servers[variant]
        return fixture.Fetcher(ca or self.state / "ca.crt", hostname, server.server_address[1], connect="127.0.0.1")

    def events(self, variant, request_id, name=None):
        _, log = self.servers[variant]
        return [e for e in log.events if e.get("request_id") == request_id and (name is None or e["event"] == name)]

    def wait_for_event(self, variant, request_id, name, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = self.events(variant, request_id, name)
            if found:
                return found
            time.sleep(0.02)
        self.fail(f"no {name} event for {request_id}")

    def params(self, **overrides):
        params = {"size": SIZE, "chunk": CHUNK, "first_pause_ms": PAUSE_MS, "interval_ms": 0}
        params.update(overrides)
        return params

    def test_body_is_deterministic_and_chunking_preserves_digest(self):
        expected = fixture.manifest(SIZE, "zenibaos")
        for chunk in (1, 7, 32, 1000, SIZE, fixture.MAX_CHUNK):
            data = b"".join(fixture.body_chunks(SIZE, "zenibaos", chunk))
            self.assertEqual(len(data), SIZE)
            self.assertEqual(hashlib.sha256(data).hexdigest(), expected["sha256"])
        self.assertNotEqual(fixture.manifest(SIZE, "other")["sha256"], expected["sha256"])
        self.assertEqual(fixture.manifest(0, "zenibaos")["sha256"], hashlib.sha256(b"").hexdigest())

    def test_known_size_and_digest_with_pause_after_first_chunk(self):
        result = self.fetcher().fetch("good-1", self.params(), read_size=256)
        expected = fixture.manifest(SIZE, "zenibaos")
        self.assertEqual(result["bytes"], SIZE)
        self.assertEqual(result["content_length"], SIZE)
        self.assertEqual(result["transfer_encoding"], "")
        self.assertEqual(result["sha256"], expected["sha256"])
        self.assertEqual(result["expected_sha256"], expected["sha256"])
        self.assertEqual(result["server_request_id"], "good-1")
        self.assertEqual(result["server_count"], 1)

        # The client sees the first chunk, then waits at least the pause for the rest.
        times = {e["event"]: e for e in result["timeline"]}
        self.assertLessEqual(times["first_bytes"]["bytes"], CHUNK)
        self.assertGreaterEqual(times["final_bytes"]["t_ms"] - times["first_bytes"]["t_ms"], PAUSE_MS * 0.9)

        # The server logged the same request ID, its count and the digest it sent.
        complete = self.wait_for_event("good", "good-1", "complete")[0]
        self.assertEqual(complete["sha256"], expected["sha256"])
        self.assertEqual(complete["bytes"], SIZE)
        names = [e["event"] for e in self.events("good", "good-1")]
        self.assertEqual(names, ["request", "first_chunk", "pause", "complete"])

    def test_chunk_records_cover_the_body_in_order(self):
        """With log_chunks, one `chunk` record per body chunk: offsets cover
        the body without gaps, and each write started (start_ms) no later
        than its record and after the previous chunk's record."""
        server, _ = self.servers["good"]
        server.log_chunks = True
        try:
            self.fetcher().fetch("chunks-1", self.params(first_pause_ms=50, interval_ms=5))
            self.wait_for_event("good", "chunks-1", "complete")
        finally:
            server.log_chunks = False
        chunks = self.events("good", "chunks-1", "chunk")
        self.assertEqual([c["index"] for c in chunks], list(range(len(chunks))))
        self.assertEqual(sum(c["bytes"] for c in chunks), SIZE)
        offset = 0
        previous = None
        for c in chunks:
            self.assertEqual(c["offset"], offset)
            offset += c["bytes"]
            self.assertLessEqual(c["start_ms"], c["t_ms"])
            if previous is not None:
                self.assertGreaterEqual(c["start_ms"], previous["t_ms"] - 0.1)
            previous = c
        pause = self.events("good", "chunks-1", "pause")[0]
        # The pause comes between chunk 0 and chunk 1.
        self.assertGreaterEqual(chunks[1]["start_ms"] - chunks[0]["t_ms"], 50 * 0.9)
        self.assertLessEqual(chunks[0]["t_ms"], pause["t_ms"])
        # Without the option there are none.
        self.fetcher().fetch("chunks-2", self.params(first_pause_ms=0))
        self.wait_for_event("good", "chunks-2", "complete")
        self.assertEqual(self.events("good", "chunks-2", "chunk"), [])

    def test_chunked_framing_delivers_the_same_body(self):
        """framing=chunked decodes (client-side) to the manifest body; the
        result reports Transfer-Encoding: chunked and no Content-Length."""
        result = self.fetcher().fetch("chunked-1", self.params(framing="chunked"), read_size=256)
        expected = fixture.manifest(SIZE, "zenibaos")
        self.assertEqual(result["bytes"], SIZE)
        self.assertEqual(result["sha256"], expected["sha256"])
        self.assertEqual(result["expected_sha256"], expected["sha256"])
        self.assertEqual(result["transfer_encoding"], "chunked")
        self.assertEqual(result["content_length"], -1)
        complete = self.wait_for_event("good", "chunked-1", "complete")[0]
        self.assertEqual(complete["bytes"], SIZE)
        self.assertEqual(complete["sha256"], expected["sha256"])

    def test_chunked_framing_on_the_wire(self):
        """The raw response carries Transfer-Encoding: chunked and no
        Content-Length; the chunk framing parsed by hand is one piece per
        `chunk` bytes plus a terminator, and ends with 0\\r\\n\\r\\n."""
        size, chunk = 350, 100
        expected = fixture.manifest(size, "zenibaos")
        server, _ = self.servers["good"]
        context = ssl.create_default_context(cafile=str(self.state / "ca.crt"))
        with socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=10) as raw:
            with context.wrap_socket(raw, server_hostname=HOST) as tls:
                tls.sendall(("GET /paced/raw-chunked?size=%d&chunk=%d&first_pause_ms=0&interval_ms=0"
                             "&framing=chunked HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n"
                             % (size, chunk, HOST)).encode())
                data = b""
                while True:
                    piece = tls.recv(4096)
                    if not piece:
                        break
                    data += piece
        head, _, body = data.partition(b"\r\n\r\n")
        head_l = head.lower()
        self.assertIn(b"transfer-encoding: chunked", head_l)
        self.assertNotIn(b"content-length", head_l)
        self.assertIn(("x-zeniba-body-sha256: " + expected["sha256"]).encode(), head.lower())
        # Hand-parsed chunk framing: sizes, data and CRLFs, then the terminator.
        sizes = []
        rest = body
        while True:
            line, _, rest = rest.partition(b"\r\n")
            n = int(line, 16)
            if n == 0:
                break
            sizes.append(n)
            self.assertEqual(rest[n:n + 2], b"\r\n")
            rest = rest[n + 2:]
        self.assertEqual(sizes, [100, 100, 100, 50])
        # What remains after the "0" size line is the empty trailer section.
        self.assertEqual(rest, b"\r\n")
        self.assertTrue(body.endswith(b"0\r\n\r\n"))
        decoded = b"".join(fixture.body_chunks(size, "zenibaos", chunk))
        self.assertEqual(hashlib.sha256(decoded).hexdigest(), expected["sha256"])
        # The framing bytes on the wire are only the size lines and CRLFs.
        framed = sum(len("%x" % n) + 2 + n + 2 for n in sizes) + len(b"0\r\n\r\n")
        self.assertEqual(len(body), framed)

    def test_chunked_framing_pauses_between_chunks(self):
        """With log_chunks, the pause falls between the first and second
        chunk events for chunked framing too, so a chunk boundary lands
        inside the pause."""
        server, _ = self.servers["good"]
        server.log_chunks = True
        try:
            self.fetcher().fetch("chunked-pause", self.params(framing="chunked", first_pause_ms=50, interval_ms=5))
            self.wait_for_event("good", "chunked-pause", "complete")
        finally:
            server.log_chunks = False
        chunks = self.events("good", "chunked-pause", "chunk")
        self.assertEqual(sum(c["bytes"] for c in chunks), SIZE)
        pause = self.events("good", "chunked-pause", "pause")[0]
        self.assertLessEqual(chunks[0]["t_ms"], pause["t_ms"])
        self.assertLessEqual(pause["t_ms"], chunks[1]["start_ms"])
        self.assertGreaterEqual(chunks[1]["start_ms"] - chunks[0]["t_ms"], 50 * 0.9)

    def test_records_carry_one_session_and_ordered_times(self):
        """Every record of one log names the log's session, and the times
        never go backwards in the order the lines were written. Two logs
        get different sessions, so records appended to one file from two
        server runs stay apart."""
        self.fetcher().fetch("session-1", self.params(first_pause_ms=0))
        self.wait_for_event("good", "session-1", "complete")
        _, log = self.servers["good"]
        self.assertRegex(log.session, r"^[0-9a-f]{16}$")
        self.assertTrue(all(e["session"] == log.session for e in log.events))
        times = [e["t_ms"] for e in log.events]
        self.assertEqual(times, sorted(times))
        sessions = {log.session for _, log in self.servers.values()}
        self.assertEqual(len(sessions), len(self.servers))

    def test_repeated_request_is_detected(self):
        fetcher = self.fetcher()
        first = fetcher.fetch("repeat-1", self.params(first_pause_ms=0))
        second = fetcher.fetch("repeat-1", self.params(first_pause_ms=0))
        other = fetcher.fetch("repeat-2", self.params(first_pause_ms=0))
        self.assertEqual(first["server_count"], 1)
        self.assertEqual(second["server_count"], 2)
        self.assertEqual(other["server_count"], 1)
        self.assertEqual(first["sha256"], second["sha256"])

        requests = self.events("good", "repeat-1", "request")
        self.assertEqual([(r["count"], r["repeat"]) for r in requests], [(1, False), (2, True)])
        self.assertEqual(len(self.events("good", "repeat-1", "repeat_detected")), 1)
        self.assertEqual(self.events("good", "repeat-2", "repeat_detected"), [])
        self.assertEqual(fetcher.get_json("/requests/repeat-1"), {"request_id": "repeat-1", "count": 2})
        self.assertEqual(fetcher.get_json("/requests/never-sent")["count"], 0)

    def test_client_abort_during_pause_is_logged(self):
        result = self.fetcher().fetch("abort-1", self.params(first_pause_ms=300), stop_after=1)
        self.assertLess(result["bytes"], SIZE)
        aborted = self.wait_for_event("good", "abort-1", "aborted")[0]
        self.assertLess(aborted["bytes"], SIZE)
        self.assertEqual(self.events("good", "abort-1", "complete"), [])

    def test_manifest_endpoint_matches_local_manifest(self):
        got = self.fetcher().get_json(f"/manifest?size={SIZE}&seed=abc")
        self.assertEqual(got, fixture.manifest(SIZE, "abc"))

    def test_bad_parameters_rejected(self):
        fetcher = self.fetcher()
        for query in (f"size={fixture.MAX_SIZE + 1}", "chunk=0", "first_pause_ms=-1", "seed=bad/seed",
                      "size=x", "framing=bogus"):
            with self.subTest(query=query), self.assertRaisesRegex(RuntimeError, "HTTP 400"):
                fetcher.get_json(f"/paced/bad-param?{query}")
        with self.assertRaisesRegex(RuntimeError, "HTTP 400"):
            fetcher.get_json("/paced/bad%20id")
        self.assertEqual(self.events("good", "bad-param"), [])

    def test_untrusted_certificate_rejected_and_logged(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.fetcher("untrusted").fetch("untrusted-1", self.params())
        self.wait_for_event_any("untrusted", "tls_error")
        self.assertEqual(self.servers["untrusted"][0].counter.snapshot(), {})

    def test_wrong_hostname_rejected(self):
        with self.assertRaises(ssl.SSLCertVerificationError) as ctx:
            self.fetcher("wrong-host").fetch("wrong-host-1", self.params())
        self.assertIn("hostname", str(ctx.exception).lower())
        self.assertEqual(self.servers["wrong-host"][0].counter.snapshot(), {})

    def test_system_trust_does_not_accept_test_ca(self):
        server, _ = self.servers["good"]
        fetcher = fixture.Fetcher(None, HOST, server.server_address[1], connect="127.0.0.1")
        with self.assertRaises(ssl.SSLCertVerificationError):
            fetcher.fetch("no-ca-1", self.params())

    def test_state_dir_inside_checkout_refused(self):
        repo = Path(fixture.__file__).resolve().parent
        if fixture.find_git_root(repo) is None:
            self.skipTest("not running from a Git checkout")
        with self.assertRaisesRegex(SystemExit, "inside the Git checkout"):
            fixture.check_state_dir(repo / "state")

    def test_certificate_validity_window(self):
        not_before = ssl.cert_time_to_seconds(fixture.cert_field(self.state / "good.crt", "-startdate"))
        now = time.time()
        self.assertLessEqual(not_before, now - fixture.BACKDATE_SECONDS + 60)
        self.assertGreater(not_before, now - fixture.BACKDATE_SECONDS - 600)

    def wait_for_event_any(self, variant, name, timeout=5.0):
        _, log = self.servers[variant]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(e["event"] == name for e in log.events):
                return
            time.sleep(0.02)
        self.fail(f"no {name} event on {variant}")


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: Apache-2.0
"""The P07 acceptance cases (zeniba_net_cases.py) against the P06 fixture on
loopback, with CPython TLS and the simulated supervisor. The same case code
runs on the badge. Extra host-only cases cover a server that dies
mid-transfer, a refused connection, a failed lookup and an HTTP error."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import zeniba_net as zn  # noqa: E402
import zeniba_net_cases as cases  # noqa: E402
from host_rig import Fixture, HostRig  # noqa: E402

VERBOSE = bool(os.environ.get("ZN_VERBOSE"))


class FixtureCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = Fixture().start()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.stop()

    def rig(self, threaded=False):
        rig = HostRig(self.fixture, threaded=threaded, verbose=VERBOSE)
        cases.register(rig.sv)
        rig.svc.join()
        self.addCleanup(rig.sv.close)
        return rig

    CHUNKED_CHECKS = ("chunked-transfer", "chunked-backpressure", "chunked-released", "chunked-one-request")

    def assert_passed(self, rig):
        failed = rig.failures()
        self.assertEqual(failed, [], "\n".join("%s: %s" % (n, d) for n, _ok, d in failed))
        self.assertGreater(len(rig.results), 20)
        # The chunked-framing case ran and every one of its checks was reached.
        names = [name for name, _ok, _d in rig.results]
        for name in self.CHUNKED_CHECKS:
            self.assertIn(name, names)

    def server_requests(self, variant, request_id):
        return [e for e in self.fixture.events(variant) if e.get("request_id") == request_id and e["event"] == "request"]

    def test_cases_synchronous(self):
        rig = self.rig()
        cases.Cases(rig).run()
        self.assert_passed(rig)
        self.assertEqual(rig.port.open_sockets, set())
        self.assertEqual(rig.port.dns_pending(), 0)
        # The server log agrees: one request for each case that reached HTTP,
        # none for the certificate and clock cases, never a repeat.
        for name, want in (("good", 1), ("chunked", 1), ("link", 1), ("stopped", 1), ("cancel", 1), ("idle", 1),
                           ("clock", 0)):
            self.assertEqual(len(self.server_requests("good", "%s-%s" % (rig.run_id, name))), want, name)
        self.assertFalse([e for e in self.fixture.events("good") if e["event"] == "repeat_detected"])
        for variant in ("wrong-host", "untrusted"):
            self.assertFalse([e for e in self.fixture.events(variant) if e["event"] == "request"])
            self.assertTrue([e for e in self.fixture.events(variant) if e["event"] == "tls_error"])
        complete = [e for e in self.fixture.events("good")
                    if e["event"] == "complete" and e["request_id"] == "%s-good" % rig.run_id]
        self.assertEqual(len(complete), 1)
        self.assertEqual(complete[0]["sha256"], cases.BODY_SHA256)

    def test_cases_worker_thread(self):
        """Worker callbacks on a second thread, as on core 1: the service lock
        is the only thing between readinto() and the pump."""
        rig = self.rig(threaded=True)
        cases.Cases(rig).run()
        self.assert_passed(rig)
        self.assertEqual(rig.port.open_sockets, set())

    def one(self, rig, url, ms=20000, **kw):
        c = cases.Cases(rig)
        cases.PLAN[0] = (url, kw.get("buffer", 1024), 256, "read", kw.get("idle_ms", 15000), True)
        g = rig.sv.spawn_worker(cases.APP_NET)
        self.assertGreater(g, 0)
        c.pump(ms, c.finished)
        ends = c.quiet_ends(300)
        rig.sv.stop(1, g)
        c.pump(100)
        return c, ends

    def test_server_dies_mid_transfer(self):
        rig = self.rig()
        port = self.fixture.ports["good"]
        c = cases.Cases(rig)
        cases.PLAN[0] = (c.url("good", "dies", pause=5000), 1024, 256, "read", 15000, True)
        g = rig.sv.spawn_worker(cases.APP_NET)
        self.assertTrue(c.pump(10000, lambda: cases.R[cases.R_FIRST_BYTES] == 1))
        try:
            self.fixture.kill("good")
            c.pump(10000, c.finished)
            ends = c.quiet_ends(500)
            self.assertEqual(ends, 1)
            self.assertEqual(cases.R[cases.R_CODE], zn.ERR_TRUNCATED)
            rig.sv.stop(1, g)
            c.pump(100)
            self.assertTrue(c.released())
            self.assertEqual(rig.port.open_sockets, set())
            self.assertEqual(len(self.server_requests("good", "%s-dies" % rig.run_id)), 1)
        finally:
            self.fixture.start_variant("good", port)

    def test_refused_connection(self):
        rig = self.rig()
        import socket

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
        c, ends = self.one(rig, "https://%s:%d/paced/x" % (cases_host(), closed))
        self.assertEqual((ends, cases.R[cases.R_CODE]), (1, zn.ERR_CONNECT))
        self.assertTrue(c.released())

    def test_dns_failure(self):
        rig = self.rig()
        c, ends = self.one(rig, "https://nx.zeniba.test/paced/x")
        self.assertEqual((ends, cases.R[cases.R_CODE]), (1, zn.ERR_DNS))
        self.assertTrue(c.released())

    def test_http_error(self):
        rig = self.rig()
        c, ends = self.one(rig, "https://%s:%d/nope" % (cases_host(), self.fixture.ports["good"]))
        self.assertEqual((ends, cases.R[cases.R_CODE], cases.R[cases.R_STATUS]), (1, zn.ERR_HTTP, 404))
        self.assertTrue(c.released())

    def test_join_failure(self):
        rig = HostRig(self.fixture)
        rig.port.fail_join = True
        rig.svc.join()
        c = cases.Cases(rig)
        c.pump(500, lambda: rig.svc.link == zn.LINK_FAILED)
        self.assertEqual(rig.svc.link, zn.LINK_FAILED)
        cases.register(rig.sv)
        c2, ends = self.one(rig, c.url("good", "nolink"))
        self.assertEqual((ends, cases.R[cases.R_CODE]), (1, zn.ERR_LINK))


def cases_host():
    from host_rig import FIXTURE_HOST

    return FIXTURE_HOST


if __name__ == "__main__":
    unittest.main()

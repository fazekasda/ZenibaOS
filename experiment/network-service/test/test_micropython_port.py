# SPDX-License-Identifier: Apache-2.0
"""Runs the P07 cases under the MicroPython unix port with the badge's device
port and real mbedTLS (test/mpy_cases.py). Skipped when no `micropython`
binary is on PATH; the network-service-tests check provides one."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from host_rig import FIXTURE_HOST, Fixture  # noqa: E402

MICROPYTHON = shutil.which("micropython")


@unittest.skipIf(MICROPYTHON is None, "no micropython binary on PATH")
class MicroPythonPort(unittest.TestCase):
    def test_head_parser(self):
        out = subprocess.run(
            [MICROPYTHON, str(HERE / "mpy_head.py"), str(HERE.parent)],
            capture_output=True, text=True, timeout=60,
        )
        log = out.stdout + out.stderr
        print(log)
        self.assertEqual(out.returncode, 0, log)
        self.assertIn("HEAD RESULT PASS 14/14", log)

    def test_cases_with_device_port(self):
        fixture = Fixture().start()
        self.addCleanup(fixture.stop)
        run_id = "m%x" % (time.monotonic_ns() & 0xFFFFFFF)
        p = fixture.ports
        out = subprocess.run(
            [MICROPYTHON, str(HERE / "mpy_cases.py"), str(HERE.parent), FIXTURE_HOST,
             str(p["good"]), str(p["wrong-host"]), str(p["untrusted"]), str(fixture.state / "ca.der"), run_id],
            capture_output=True, text=True, timeout=600,
        )
        log = out.stdout + out.stderr
        print(log)
        self.assertEqual(out.returncode, 0, log)
        result = [line for line in log.splitlines() if line.startswith("P07 RESULT")]
        self.assertEqual(len(result), 1, log)
        self.assertTrue(result[0].startswith("P07 RESULT PASS"), result[0])
        checks = [line for line in log.splitlines() if line.startswith("P07 CHECK")]
        # The chunked-framing case ran and every one of its checks passed:
        # 35 checks in total, four more than before the chunked case existed.
        self.assertGreater(len(checks), 30)
        for name in ("chunked-transfer", "chunked-backpressure", "chunked-released", "chunked-one-request"):
            self.assertIn("P07 CHECK PASS " + name, log)
        # The certificate failures went through mbedTLS's verify path.
        self.assertIn("cert-wrong-host code=cert-name", log)
        self.assertIn("cert-untrusted code=cert-chain", log)
        self.assertFalse([e for e in fixture.events("good") if e["event"] == "repeat_detected"])
        # The bad-certificate servers saw a failed handshake and no request.
        for variant in ("wrong-host", "untrusted"):
            events = fixture.events(variant)
            self.assertFalse([e for e in events if e["event"] == "request"], variant)
            self.assertTrue([e for e in events if e["event"] == "tls_error"], variant)


if __name__ == "__main__":
    unittest.main()

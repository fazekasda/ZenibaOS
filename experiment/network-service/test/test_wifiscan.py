# SPDX-License-Identifier: Apache-2.0
"""Runs wifiscan_cases.py (zeniba_wifiscan.Scanner against scripted
stand-ins) under CPython, and under the MicroPython unix port when a
`micropython` binary is on PATH; the network-service-tests check provides
one. The MicroPython run matters for display_name(): its bytes.decode() is
what rejects SSIDs that are not UTF-8 on the badge."""

from __future__ import annotations

import io
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import wifiscan_cases  # noqa: E402

MICROPYTHON = shutil.which("micropython")


class WifiScanCPython(unittest.TestCase):
    def test_cases(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            ok = wifiscan_cases.main()
        log = buf.getvalue()
        print(log)
        self.assertTrue(ok, log)
        self.assertIn("WIFISCAN RESULT PASS", log)
        self.assertGreaterEqual(len(wifiscan_cases.passed), 45)


@unittest.skipIf(MICROPYTHON is None, "no micropython binary on PATH")
class WifiScanMicroPython(unittest.TestCase):
    def test_cases(self):
        out = subprocess.run(
            [MICROPYTHON, str(HERE / "wifiscan_cases.py"), str(HERE.parent)],
            capture_output=True, text=True, timeout=60,
        )
        log = out.stdout + out.stderr
        print(log)
        self.assertEqual(out.returncode, 0, log)
        self.assertIn("WIFISCAN RESULT PASS", log)


if __name__ == "__main__":
    unittest.main()

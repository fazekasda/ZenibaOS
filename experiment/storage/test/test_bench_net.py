# SPDX-License-Identifier: Apache-2.0
"""The S02 bench over the real P07 service and the P06 fixture on loopback,
correlated with correlate_s02.py (task S02).

bench_net.py runs zeniba_s02.main() under the MicroPython unix port with
zeniba_net.Service, the badge's port, real sockets and mbedTLS, against a
fixture started with --log-chunks. The service buffers what it reads in its
ring and the bench polls it only between saves, as on the badge, while the
fixture paces the body on its own clock.

Real runs:
  overlap        a paced body across the saves: PASS, with at least one
                 proven window, and the bench itself says INCONCLUSIVE.
  initial pause  the fixture's pause after the first chunk covers every
                 save: never PASS, no window proven, the later windows
                 refuted. The bench had read bytes before the saves and the
                 transfer was still open after them, which a check on drain
                 timing would have taken as overlap.

Negative controls, on the overlap run's own logs: digest mismatch at either
end, a repeated request, the badge's FAIL, contradictory clocks, missing
WINDOW, READS, NET or chunk records, windows moved after the transfer,
windows with no local load, a loose clock bound and a large drift allowance.
Each must give the stated verdict, never PASS.

MICROPYTHON names the binary (default: `micropython` on PATH). It needs the
tls, _thread and VfsLfs2 modules; the storage-bench-net check passes one.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
STORAGE = HERE.parent
ROOT = STORAGE.parent.parent
FIXTURE = ROOT / "tools" / "paced-fixture" / "fixture.py"
SERVICE = ROOT / "experiment" / "network-service"
LAYOUT_H = ROOT / "firmware" / "storage" / "zeniba_layout.h"
HOST = "zeniba-fixture.test"

sys.path.insert(0, str(STORAGE))
import correlate_s02 as cs  # noqa: E402

MICROPYTHON = os.environ.get("MICROPYTHON") or shutil.which("micropython")

OVERLAP = {"saves": 4, "long_saves": 2, "long_bytes": 32768, "op_us": 1000,
           "net": {"size": 262144, "interval_ms": 30, "first_pause_ms": 0, "chunk": 1024}}
PAUSE = {"saves": 4, "long_saves": 1, "long_bytes": 16384, "op_us": 1000,
         "net": {"size": 16384, "interval_ms": 0, "first_pause_ms": 15000, "chunk": 1024}}


class Run:
    def __init__(self, work, scenario):
        self.work = work
        port = _free_port()
        self.fixture_log = work / ("fixture-%d.jsonl" % port)
        self.fixture_log.write_text("")
        proc = subprocess.Popen(
            [sys.executable, str(FIXTURE), "serve", "--state-dir", str(work / "state"), "--bind", "127.0.0.1",
             "--port", str(port), "--log", str(self.fixture_log), "--log-chunks"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 15
            while '"listening"' not in self.fixture_log.read_text():
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("fixture did not start")
                time.sleep(0.05)
            out = subprocess.run(
                [MICROPYTHON, "-X", "heapsize=64M", str(HERE / "bench_net.py"), str(STORAGE), str(work / "fakes"),
                 str(SERVICE), HOST, str(port), str(work / "state" / "ca.der"), json.dumps(scenario)],
                capture_output=True, text=True, timeout=600,
            )
        finally:
            proc.terminate()
            proc.wait(10)
        self.badge = out.stdout + out.stderr
        self.rc = out.returncode
        self.fixture = [json.loads(line) for line in self.fixture_log.read_text().splitlines() if line.strip()]

    def correlate(self, badge=None, fixture=None, drift_ppm=200.0):
        verdict, report, reason = cs.correlate(self.badge if badge is None else badge,
                                               self.fixture if fixture is None else fixture, drift_ppm)
        print("\n".join(report + ["RESULT %s %s" % (verdict, reason)]))
        return verdict, report, reason


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _sub(pattern, repl, text, count=0):
    new, n = re.subn(pattern, repl, text, count=count, flags=re.M)
    assert n, pattern
    return new


@unittest.skipIf(MICROPYTHON is None, "no micropython binary (set MICROPYTHON)")
class BenchOverRealService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="s02-net-")
        work = Path(cls.tmp.name)
        subprocess.run([sys.executable, str(FIXTURE), "certs", "--state-dir", str(work / "state"),
                        "--hostname", HOST], check=True, capture_output=True)
        fakes = work / "fakes"
        fakes.mkdir()
        subprocess.run([sys.executable, "-I", str(HERE / "gen_layout.py"), str(LAYOUT_H),
                        str(fakes / "_zeniba_flash.py")], check=True)
        for name in ("rp2.py", "s02_board.py"):
            shutil.copy(HERE / "fake" / name, fakes / name)
        cls.overlap = Run(work, OVERLAP)
        print(cls.overlap.badge)
        cls.pause = Run(work, PAUSE)
        print(cls.pause.badge)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    # -- real runs -------------------------------------------------------------

    def test_overlap_run_passes_through_the_production_service(self):
        r = self.overlap
        self.assertEqual(r.rc, 0, r.badge)
        self.assertIn("BENCH_NET verdict=INCONCLUSIVE", r.badge)
        self.assertRegex(r.badge, r"S02 NET .* match=1 ")
        # The service's ring filled: the bench polled it only between saves.
        stats = json.loads(re.search(r"service_stats=(\{.*\})", r.badge).group(1))
        self.assertEqual(stats["opened"], 2)
        self.assertEqual(stats["buffer_peak"], 2048)
        self.assertEqual(stats["double_end"], 0)
        verdict, report, _ = r.correlate()
        self.assertEqual(verdict, "PASS")
        self.assertTrue([line for line in report if line.startswith("proven")])
        self.assertTrue([line for line in report if line.startswith("not measured: when bytes arrived")])

    def test_initial_pause_is_not_overlap(self):
        r = self.pause
        self.assertEqual(r.rc, 0, r.badge)
        self.assertIn("BENCH_NET verdict=INCONCLUSIVE", r.badge)
        self.assertTrue([e for e in r.fixture if e["event"] == "pause"])
        verdict, report, _ = r.correlate()
        self.assertIn(verdict, ("FAIL", "INCONCLUSIVE"))
        self.assertFalse([line for line in report if line.startswith("proven")])
        refuted = [line for line in report if line.startswith("refuted")]
        self.assertTrue(refuted, report)
        # What a drain-timing check would have seen: bytes read before a
        # save, and the transfer still running after it.
        windows, reads, _, _ = cs.parse_badge(r.badge)
        end = max(t for t, _ in reads)
        self.assertTrue([w for w in windows if reads[0][0] < w["t0_us"] and w["t1_us"] < end])

    # -- negative controls on the overlap run's logs ------------------------------

    def verdict(self, badge=None, fixture=None, drift_ppm=200.0):
        return self.overlap.correlate(badge, fixture, drift_ppm)[0]

    def test_digest_mismatch_on_the_badge_fails(self):
        badge = _sub(r"(S02 NET .* sha256=)([0-9a-f])", lambda m: m.group(1) + ("0" if m.group(2) != "0" else "1"),
                     self.overlap.badge)
        self.assertEqual(self.verdict(badge=badge), "FAIL")

    def test_digest_mismatch_at_the_fixture_fails(self):
        fixture = [dict(e, sha256="0" * 64) if e["event"] == "complete" else e for e in self.overlap.fixture]
        self.assertEqual(self.verdict(fixture=fixture), "FAIL")

    def test_repeated_request_fails(self):
        rid = [e for e in self.overlap.fixture if e["event"] == "complete"][0]["request_id"]
        extra = dict(self.overlap.fixture[-1], event="repeat_detected", request_id=rid, count=2)
        self.assertEqual(self.verdict(fixture=self.overlap.fixture + [extra]), "FAIL")

    def test_badge_failure_fails(self):
        badge = _sub(r"S02 RESULT INCONCLUSIVE", "S02 RESULT FAIL", self.overlap.badge)
        self.assertEqual(self.verdict(badge=badge), "FAIL")

    def test_reads_before_the_request_contradict_the_clocks(self):
        # Every read 10 s earlier: before the fixture could have sent it.
        def shift(line):
            if "S02 READS" not in line:
                return line
            return re.sub(r"(\d+):(\d+)", lambda m: "%d:%s" % (int(m.group(1)) - 10_000_000, m.group(2)), line)

        badge = "\n".join(shift(line) for line in self.overlap.badge.splitlines())
        verdict, _, reason = self.overlap.correlate(badge=badge)
        self.assertEqual(verdict, "INCONCLUSIVE")
        self.assertIn("contradict", reason)

    def test_missing_records_are_inconclusive(self):
        b = self.overlap.badge
        for name, badge, fixture in (
            ("WINDOW", _sub(r"^.*S02 WINDOW.*\n", "", b), None),
            ("READS", _sub(r"^.*S02 READS.*\n", "", b), None),
            ("NET", _sub(r"^.*S02 NET.*\n", "", b), None),
            ("RESULT", _sub(r"^.*S02 RESULT.*\n", "", b), None),
            ("chunk", None, [e for e in self.overlap.fixture if e["event"] != "chunk"]),
            ("request id", _sub(r"(S02 NET request_id=)\S+", r"\1other-1", b), None),
        ):
            with self.subTest(missing=name):
                self.assertEqual(self.verdict(badge=badge, fixture=fixture), "INCONCLUSIVE")

    def test_windows_after_the_transfer_fail(self):
        _, reads, _, _ = cs.parse_badge(self.overlap.badge)
        shift = max(t for t, _ in reads) + 1_000_000

        def move(m):
            return "t0_us=%d t1_us=%d" % (int(m.group(1)) + shift, int(m.group(2)) + shift)

        badge = _sub(r"t0_us=(\d+) t1_us=(\d+)", move, self.overlap.badge)
        self.assertEqual(self.verdict(badge=badge), "FAIL")

    def test_windows_without_local_load_do_not_count(self):
        badge = _sub(r"frames_done=\d+", "frames_done=0", self.overlap.badge)
        self.assertEqual(self.verdict(badge=badge), "INCONCLUSIVE")

    def test_loose_clock_bound_is_inconclusive(self):
        # open() a minute earlier: still a valid bound, too loose to place a
        # chunk inside any window.
        badge = _sub(r"open_us=(\d+)", lambda m: "open_us=%d" % (int(m.group(1)) - 60_000_000), self.overlap.badge)
        self.assertEqual(self.verdict(badge=badge), "INCONCLUSIVE")

    def test_large_drift_allowance_is_inconclusive(self):
        self.assertEqual(self.verdict(drift_ppm=200_000), "INCONCLUSIVE")


if __name__ == "__main__":
    unittest.main()

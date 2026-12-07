# SPDX-License-Identifier: Apache-2.0
#
# Host test of the S02 bench's local verdict: runs zeniba_s02.main() as
# frozen into the image, on the private littlefs mounted at "/" by
# zeniba_storage over the fake flash, with a thread for core 1 and
# stand-ins for the board, the flash service statistics and the P07 network
# service. Frames finish on wall time, as on the badge, so the measured save
# windows see only what really happened inside them.
#
# The bench never returns PASS: whether the transfer overlapped a save is
# decided by correlate_s02.py from the fixture's log
# (test/test_bench_net.py runs that over the real service and fixture).
# Here the network stand-in only checks the digest path; transfers that end
# before the saves or stall through them stay INCONCLUSIVE on the badge.
#
#   micropython -X heapsize=96M bench.py <storage dir> <fakes dir>
import hashlib
import json
import sys
import time

import _thread
import vfs

src, fakes = sys.argv[1], sys.argv[2]
sys.path.insert(0, fakes)
sys.path.insert(0, src)

import rp2  # noqa: E402
import zeniba_s02  # noqa: E402
from s02_board import Board, Flash  # noqa: E402
import zeniba_storage as zs  # noqa: E402

failures = []
checks = [0]


def check(cond, msg):
    checks[0] += 1
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def body(size):
    out = bytearray(size)
    for i in range(size):
        out[i] = (i * 7 + 3) & 0xFF
    return bytes(out)


class Transfer:
    """Bytes become readable at `rate` bytes per ms from the open on, like a
    paced fixture response landing in the socket buffer. With gap_after,
    that many bytes are there at once, then nothing for gap_ms: a transfer
    that sits in BODY state with old bytes while the saves run."""

    def __init__(self, data, rate, gap_after=None, gap_ms=0):
        self.data = data
        self.rate = rate
        self.t0 = time.ticks_ms()
        self.gap_after = gap_after
        self.gap_ms = gap_ms
        self.pos = 0
        self.ended = False

    def arrived(self):
        ms = time.ticks_diff(time.ticks_ms(), self.t0)
        n = ms * self.rate
        if self.gap_after is not None:
            n = self.gap_after + max(0, ms - self.gap_ms) * self.rate
        return min(len(self.data), n)

    def readinto(self, buf):
        n = min(len(buf), self.arrived() - self.pos)
        if n <= 0:
            return 0
        buf[:n] = self.data[self.pos:self.pos + n]
        self.pos += n
        if self.pos == len(self.data):
            self.ended = True
        return n

    def result(self):
        return (0, None)

    def close(self):
        pass


class Net:
    def __init__(self, size, rate, corrupt=False, gap_after=None, gap_ms=0):
        self.polls = 0
        self.data = body(size)
        self.digest = hashlib.sha256(self.data).digest()
        if corrupt:
            self.data = self.data[:-1] + bytes([self.data[-1] ^ 1])
        self.rate = rate
        self.gap_after = gap_after
        self.gap_ms = gap_ms

    def poll(self):
        self.polls += 1

    def link_up(self):
        return self.polls > 3

    def link_failed(self):
        return False

    def open(self, path):
        if path.startswith("/manifest"):
            doc = json.dumps({"size": len(self.data), "sha256": "".join("%02x" % b for b in self.digest)})
            return Transfer(doc.encode(), 1 << 20)
        return Transfer(self.data, self.rate, self.gap_after, self.gap_ms)

    def ok(self, result):
        return result[0] == 0


class NoThread:
    def start_new_thread(self, fn, args):
        pass


def run(name, **kw):
    print("-- " + name)
    rp2.reset()
    vfs.umount("/")
    zs.mount_boot(root="/", log=lambda s: None)
    kw.setdefault("board", Board())
    kw.setdefault("thread", _thread)
    kw.setdefault("net_config", {"size": SIZE, "interval_ms": 0})
    try:
        return zeniba_s02.main(saves=6, flash=Flash(), pump_ms=8000, long_saves=1, long_bytes=16384, **kw)
    finally:
        vfs.umount("/")
        vfs.mount(vfs.VfsPosix(), "/")


SIZE = 96 * 1024
RATE = 24          # bytes per ms: the transfer lasts about 4 s, across all six saves
check(run("everything overlaps the saves", net=Net(SIZE, RATE)) == "INCONCLUSIVE",
      "local checks pass: INCONCLUSIVE, never PASS, until correlate_s02.py decides the overlap")
check(run("digest mismatch", net=Net(SIZE, RATE, corrupt=True)) == "FAIL",
      "a download whose bytes differ fails")
check(run("download over before the saves", net=Net(SIZE, 1 << 20)) == "INCONCLUSIVE",
      "a transfer that ended before the saves is not judged on the badge (no PASS)")
check(run("transfer stalled through the saves", net=Net(SIZE, RATE, gap_after=4096, gap_ms=3000)) == "INCONCLUSIVE",
      "a transfer that stalled through the saves is not judged on the badge (no PASS)")
check(run("frames finish only outside the windows", net=Net(SIZE, RATE), board=Board(sync=True)) == "FAIL",
      "frames counted when presented, never finishing inside a save, fail")
check(run("core 1 idle", net=Net(SIZE, RATE), thread=NoThread()) == "FAIL",
      "no core 1 progress inside the windows fails")
check(run("core 1 never collects", net=Net(SIZE, RATE), gc_every=0) == "FAIL",
      "no collection inside any window fails")
check(run("no provisioning", net=None) == "INCOMPLETE",
      "without provisioning the result is INCOMPLETE, never PASS")

if failures:
    print("%d of %d checks failed" % (len(failures), checks[0]))
    sys.exit(1)
print("%d checks" % checks[0])
print("bench: ok")

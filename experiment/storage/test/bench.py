# SPDX-License-Identifier: Apache-2.0
#
# Host test of the S02 bench verdict: runs zeniba_s02.main() as frozen into
# the image, on the private littlefs mounted at "/" by zeniba_storage over
# the fake flash, with a thread for core 1 and stand-ins for the board, the
# flash service statistics and the P07 network service. Frames and network
# bytes arrive on wall time, as on the badge, so the measured save windows
# see only what really happened inside them.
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
import zeniba_storage as zs  # noqa: E402

failures = []
checks = [0]


def check(cond, msg):
    checks[0] += 1
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


class Board:
    """A frame finishes frame_us after present(), whatever the CPU does, like
    the DMA and its interrupt. sync=True counts it at present(): no frame
    can finish inside a save window then."""
    WIDTH, HEIGHT = 160, 120

    def __init__(self, frame_us=300, sync=False):
        self.frame_us = frame_us
        self.sync = sync
        self.started = []

    def init(self):
        return 0, 0

    def fill(self, *a):
        pass

    def text(self, *a):
        pass

    def rgb(self, r, g, b):
        return (r << 16) | (g << 8) | b

    def present(self):
        self.started.append(time.ticks_add(time.ticks_us(), 0 if self.sync else self.frame_us))
        return 0

    def ready(self):
        return True

    def stats(self):
        now = time.ticks_us()
        return {"frames": sum(1 for t in self.started if time.ticks_diff(now, t) >= 0), "frame_us_max": 30000}


class Flash:
    """The service statistics; units are the fake flash's erases and programs."""

    def partitions(self):
        return (("private", 0xF00000, 0xFE000, True),)

    def reset_stats(self):
        pass

    def stats(self):
        return {"critical_sections": rp2.counts["erase"] + rp2.counts["program"], "err_EVERIFY": 0,
                "stall_max_us": 1000}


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
        return zeniba_s02.main(saves=6, flash=Flash(), pump_ms=8000, **kw)
    finally:
        vfs.umount("/")
        vfs.mount(vfs.VfsPosix(), "/")


SIZE = 96 * 1024
RATE = 24          # bytes per ms: the transfer lasts about 4 s, across all six saves
check(run("everything overlaps the saves", net=Net(SIZE, RATE)) == "PASS",
      "PASS: every window has flash units, core 1 progress, a finished frame and new network bytes")
check(run("digest mismatch", net=Net(SIZE, RATE, corrupt=True)) == "FAIL",
      "a download whose bytes differ fails")
check(run("download over before the saves", net=Net(SIZE, 1 << 20)) == "FAIL",
      "a transfer that ended before the saves (BODY state seen, no bytes inside a window) fails")
check(run("transfer stalled through the saves", net=Net(SIZE, RATE, gap_after=4096, gap_ms=3000)) == "FAIL",
      "a transfer in BODY state that delivers nothing while the saves run fails")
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

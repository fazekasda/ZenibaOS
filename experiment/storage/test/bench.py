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
    kw.setdefault("flash", Flash())
    # The fake flash waits for this core 1 stand-in to iterate (fake/rp2.py).
    kw["alloc"] = rp2.core1 = zeniba_s02.Alloc(kw.pop("gc_every", 200))
    try:
        return zeniba_s02.main(saves=6, pump_ms=8000, long_saves=1, long_bytes=16384, **kw)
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
check(run("DMA ownership guard missing", net=Net(SIZE, RATE), flash=Flash(guarded=False)) == "FAIL",
      "an image without the DMA ownership guard fails")
check(run("no provisioning", net=None) == "INCOMPLETE",
      "without provisioning the result is INCOMPLETE, never PASS")

# ---- window boundaries, on a logical clock ----
#
# Every clock read and every counter read advances time by STEP us, and a
# core 1 iteration and a finished frame happen between every two reads
# (every third one is also a collection), so there is an event just before
# t0, just after t1 and between any two reads inside a window. The stand-ins
# record when each counter was sampled. For every WINDOW line:
#   - each counter was sampled exactly twice inside (t0, t1), once before
#     the save call (save_t0) and once after it (save_t1);
#   - the count is exactly the number of events between those two samples:
#     nothing from before t0 or after t1, and everything during the save.
# The same harness run on the previous sampling order (counters read
# before t0 and after t1) must find violations.
STEP = 10


class Logical:
    def __init__(self):
        self.t = 0
        self.samples = []   # (kind, time)

    def sample(self, kind):
        self.t += STEP
        self.samples.append((kind, self.t))
        return self.t

    @staticmethod
    def events(a, b, every=1):
        # Events at k*STEP + STEP/2 with k % every == 0, strictly inside (a, b).
        return sum(1 for k in range(a // STEP, b // STEP + 1) if k % every == 0 and a < k * STEP + STEP // 2 < b)

    @staticmethod
    def before(t, every=1):
        return Logical.events(0, t, every)


class LClock:
    def __init__(self, lt):
        self.lt = lt

    def now(self):
        return self.lt.sample("clock")


class LBoard(Board):
    def __init__(self, lt):
        super().__init__()
        self.lt = lt

    def stats(self):
        return {"frames": Logical.before(self.lt.sample("frames")), "frame_us_max": 30000}


class LAlloc:
    started = True
    done = True
    gap_max_us = 0

    def __init__(self, lt):
        self.lt = lt
        self.stop = False

    def run(self):
        pass

    @property
    def loops(self):
        return Logical.before(self.lt.sample("loops"))

    @property
    def collections(self):
        return Logical.before(self.lt.sample("gc"), 3)


def boundary_run(g):
    # g: the bench module's globals, so its log() can be captured.
    lt = Logical()
    lines = []
    old_log = g["log"]
    g["log"] = lambda text: lines.append(text)
    rp2.reset()
    vfs.umount("/")
    zs.mount_boot(root="/", log=lambda s: None)
    try:
        verdict = g["main"](saves=4, flash=Flash(), net=None, board=LBoard(lt), thread=NoThread(), long_saves=1,
                              long_bytes=8192, clock=LClock(lt), alloc=LAlloc(lt))
    finally:
        g["log"] = old_log
        vfs.umount("/")
        vfs.mount(vfs.VfsPosix(), "/")
    problems = []
    windows = 0
    for line in lines:
        if not line.startswith("WINDOW "):
            continue
        windows += 1
        f = dict(kv.split("=") for kv in line.split()[1:])
        t0, t1, ts, te = (int(f[k]) for k in ("t0_us", "t1_us", "save_t0_us", "save_t1_us"))
        if not t0 < ts <= te < t1:
            problems.append("save %s: save interval outside the window" % f["save"])
        for kind, key, every in (("loops", "core1_loops", 1), ("gc", "core1_gc", 3), ("frames", "frames_done", 1)):
            inside = [t for k, t in lt.samples if k == kind and t0 < t < t1]
            if len(inside) != 2 or not (inside[0] < ts and inside[1] > te):
                problems.append("save %s: %s sampled %d times inside the window, not once before and once after "
                                "the save" % (f["save"], kind, len(inside)))
                continue
            want = Logical.events(inside[0], inside[1], every)
            if int(f[key]) != want:
                problems.append("save %s: %s=%s, but %d events happened between its samples"
                                % (f["save"], key, f[key], want))
            if Logical.events(ts, te, every) > int(f[key]):
                problems.append("save %s: %s misses events during the save" % (f["save"], key))
    return verdict, windows, problems


verdict, windows, problems = boundary_run(zeniba_s02.__dict__)
for p in problems:
    print("     " + p)
check(verdict == "INCOMPLETE" and windows == 5 and not problems,
      "every window counts exactly the events between samples taken inside [t0, t1], none from outside")

# The order before the review of dedd8f2: baselines read before t0, the
# end samples after t1. Rebuilt from the bench's own source.
with open(src + "/zeniba_s02.py") as f:
    source = f.read()
new_pre = '''            t0 = clock.now()
            f0 = board.stats()["frames"]
            l0, c0 = alloc.loops, alloc.collections
            u0 = flash.stats()["critical_sections"]
            ts = clock.now()
'''
old_pre = '''            f0 = board.stats()["frames"]
            l0, c0 = alloc.loops, alloc.collections
            u0 = flash.stats()["critical_sections"]
            t0 = clock.now()
            ts = clock.now()
'''
new_post = '''            te = clock.now()
            u1 = flash.stats()["critical_sections"]
            l1, c1 = alloc.loops, alloc.collections
            f1 = board.stats()["frames"]
            t1 = clock.now()
'''
old_post = '''            te = clock.now()
            t1 = clock.now()
            u1 = flash.stats()["critical_sections"]
            l1, c1 = alloc.loops, alloc.collections
            f1 = board.stats()["frames"]
'''
check(new_pre in source and new_post in source, "the bench's sampling block is where this test expects it")
ns = {"__name__": "zeniba_s02_old"}
exec(source.replace(new_pre, old_pre).replace(new_post, old_post), ns)
verdict, windows, problems = boundary_run(ns)
check(windows == 5 and len(problems) >= 5,
      "the old order (baselines before t0, samples after t1) is caught: %d violations" % len(problems))

if failures:
    print("%d of %d checks failed" % (len(failures), checks[0]))
    sys.exit(1)
print("%d checks" % checks[0])
print("bench: ok")

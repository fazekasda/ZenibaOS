# SPDX-License-Identifier: Apache-2.0
#
# Host test of the S02 bench verdict: runs zeniba_s02.main() as frozen into
# the image, on the private littlefs mounted at "/" by zeniba_storage over
# the fake flash, with a thread for core 1 and stand-ins for the board, the
# flash service statistics and the P07 network service.
#
#   micropython -X heapsize=96M bench.py <storage dir> <fakes dir>
import hashlib
import json
import sys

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
    WIDTH, HEIGHT = 160, 120

    def __init__(self, presents=True):
        self.frames = 0
        self.presents = presents

    def init(self):
        return 0, 0

    def fill(self, *a):
        pass

    def text(self, *a):
        pass

    def rgb(self, r, g, b):
        return (r << 16) | (g << 8) | b

    def present(self):
        if self.presents:
            self.frames += 1
        return 0

    def ready(self):
        return True

    def stats(self):
        return {"frames": self.frames, "frame_us_max": 30000}


class Flash:
    def partitions(self):
        return (("private", 0xF00000, 0xFE000, True),)

    def reset_stats(self):
        pass

    def stats(self):
        return {"calls": 1, "err_EVERIFY": 0, "stall_max_us": 1000}


def body(size):
    out = bytearray(size)
    for i in range(size):
        out[i] = (i * 7 + 3) & 0xFF
    return bytes(out)


class Transfer:
    """Delivers at most `chunk` bytes per poll, like a paced response."""

    def __init__(self, data, chunk):
        self.data = data
        self.chunk = chunk
        self.pos = 0
        self.ended = False
        self.budget = chunk

    def readinto(self, buf):
        n = min(len(buf), self.budget, len(self.data) - self.pos)
        buf[:n] = self.data[self.pos:self.pos + n]
        self.pos += n
        self.budget -= n
        if self.pos == len(self.data):
            self.ended = True
        return n

    def result(self):
        return (0, None)

    def close(self):
        pass


class Net:
    def __init__(self, size, corrupt=False, chunk=512):
        self.polls = 0
        self.data = body(size)
        self.digest = hashlib.sha256(self.data).digest()
        if corrupt:
            self.data = self.data[:-1] + bytes([self.data[-1] ^ 1])
        self.chunk = chunk
        self.t = None

    def poll(self):
        self.polls += 1
        if self.t is not None:
            self.t.budget = self.t.chunk

    def link_up(self):
        return self.polls > 3

    def link_failed(self):
        return False

    def open(self, path):
        if path.startswith("/manifest"):
            doc = json.dumps({"size": len(self.data), "sha256": "".join("%02x" % b for b in self.digest)})
            self.t = Transfer(doc.encode(), 4096)
        else:
            self.t = Transfer(self.data, self.chunk)
        return self.t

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
    try:
        return zeniba_s02.main(saves=6, flash=Flash(), pump_ms=5000, **kw)
    finally:
        vfs.umount("/")
        vfs.mount(vfs.VfsPosix(), "/")


SIZE = 6 * 512 * 21  # outlasts the six saves at one chunk per poll
check(run("everything runs", board=Board(), net=Net(SIZE), net_config={"size": SIZE}, thread=_thread) == "PASS",
      "PASS with frames, core 1 progress and a matching overlapping download")
check(run("digest mismatch", board=Board(), net=Net(SIZE, corrupt=True), net_config={"size": SIZE},
          thread=_thread) == "FAIL", "a download whose bytes differ fails")
check(run("download over before the saves", board=Board(), net=Net(SIZE, chunk=SIZE), net_config={"size": SIZE},
          thread=_thread) == "FAIL", "a download that did not overlap a save fails")
check(run("no frames", board=Board(presents=False), net=Net(SIZE), net_config={"size": SIZE},
          thread=_thread) == "FAIL", "no frames presented fails")
check(run("core 1 idle", board=Board(), net=Net(SIZE), net_config={"size": SIZE}, thread=NoThread()) == "FAIL",
      "no core 1 allocation fails")
check(run("no provisioning", board=Board(), net=None, thread=_thread) == "INCOMPLETE",
      "without provisioning the result is INCOMPLETE, never PASS")

if failures:
    print("%d of %d checks failed" % (len(failures), checks[0]))
    sys.exit(1)
print("%d checks" % checks[0])
print("bench: ok")

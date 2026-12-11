# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for the rp2 module of the S02 image: rp2.Flash over a
# bytearray holding flash from the public partition to the end of flash,
# reserved tail included. Flash() covers STORAGE_BYTES of it, as the patched
# rp2_flash.c does. Every erase and program is counted, and reads of chosen
# blocks can be made to fail.
import time

from _zeniba_flash import STORAGE_OFFSET, STORAGE_BYTES

# Flash operations take time, during which the other core keeps running.
# Sleeping also releases the unix port's GIL, so a thread standing in for
# core 1 runs inside a save as it would on the badge.
OP_US = 300
# The thread standing in for core 1 (zeniba_s02.Alloc: started, done, stop,
# loops), or None. A busy host can leave that thread unscheduled for longer
# than a whole save, which the badge's core 1 never is. After each operation
# the fake waits, at most CORE1_WAIT_US, until a running stand-in has made
# one more iteration. It never adds iterations: a thread that never started
# or stopped is not waited for, and one that stalls still shows none.
core1 = None
CORE1_WAIT_US = 50000


def _op_time():
    c = core1
    l0 = c.loops if c is not None else 0
    time.sleep_us(OP_US)
    if c is None:
        return
    end = time.ticks_add(time.ticks_us(), CORE1_WAIT_US)
    while (c.started and not c.done and not c.stop and c.loops == l0
           and time.ticks_diff(end, time.ticks_us()) > 0):
        time.sleep_us(50)

SECTOR = 4096
FLASH_BYTES = 0x1000000
TOTAL = FLASH_BYTES - STORAGE_OFFSET

# MicroPython builds b"\xff" * n and runs `FLASH[i] &= b` one byte at a time,
# which took a third of the fixtures' time. _erase() and _program() do the
# same to FLASH with block copies.
_ERASED = memoryview(b"\xff" * SECTOR)
# The temporary leaves as much free heap below FLASH, and the fixtures'
# objects go there. With FLASH at the bottom, every allocation of more than
# one block searches past it, which made the bench's saves several times
# slower.
FLASH = bytearray(bytearray(TOTAL))


def _erase(a, n):
    for o in range(a, a + n, SECTOR):
        k = min(SECTOR, a + n - o)
        FLASH[o:o + k] = _ERASED[:k]


def _program(a, buf):
    """Clears the bits buf has clear, as NOR flash does: over erased bytes
    that is a copy. With a stand-in for core 1 it always takes the byte loop:
    the bench fixtures measure saves in real time, and test_bench_net.py
    needs them to last longer than its clock bounds are wide."""
    n = len(buf)
    if core1 is None and n <= SECTOR and memoryview(FLASH)[a:a + n] == _ERASED[:n]:
        FLASH[a:a + n] = buf
    else:
        for i in range(n):
            FLASH[a + i] &= buf[i]


_erase(0, TOTAL)
counts = {"erase": 0, "program": 0, "read": 0, "refused": 0}
fail_reads = set()  # absolute storage block numbers whose reads raise EIO
# Blocks whose reads report -EIO through the block protocol, as the patched
# rp2_flash.c does, and leave the buffer untouched.
fail_status = set()
# An exception the next Flash() constructions raise, e.g. MemoryError.
ctor_fail = {"exc": None, "times": 0}
# Faults by read count: after `after` more successful reads, the next
# `times` reads raise `exc` (MemoryError models an allocation failure).
inject = {"after": -1, "times": 0, "exc": None}
# Refused mutations, as the patched rp2_flash.c reports them: after `after`
# more accepted erases or programs, the next `count` return -EBUSY (16).
# With partial, a refused program first writes half of its pages, as a
# zf_program that could not park the other core for a later page does.
refuse = {"after": 0, "count": 0, "partial": False}
# S03: the next `reads` block reads that touch absolute storage blocks
# first..last (None: any block) report -EIO, as a transient read failure
# through the patched rp2_flash.c would.
flaky = {"reads": 0, "hits": 0, "first": None, "last": None}
# S03: power loss. After `after` more accepted erases or programs, power is
# lost: that operation and every later one write nothing and report -EIO.
# With partial, the operation the cut lands on is left half done (half of an
# erase, or half of a program's bytes), as an interrupted NOR operation can
# be. `hits` counts the operations refused after the cut. after -1: off.
cut = {"after": -1, "partial": False, "hits": 0}
# S03: an exception such as KeyboardInterrupt (Ctrl-C) raised from inside the
# block device, once, after `after` more accepted erases or programs, as an
# interrupt arriving in the middle of a filesystem operation would.
interrupt = {"after": -1, "exc": None, "hits": 0}


def reset():
    global core1
    core1 = None
    _erase(0, TOTAL)
    for k in counts:
        counts[k] = 0
    fail_reads.clear()
    fail_status.clear()
    ctor_fail["exc"], ctor_fail["times"] = None, 0
    inject["after"], inject["times"], inject["exc"] = -1, 0, None
    refuse["after"], refuse["count"], refuse["partial"] = 0, 0, False
    flaky["reads"], flaky["hits"], flaky["first"], flaky["last"] = 0, 0, None, None
    cut["after"], cut["partial"], cut["hits"] = -1, False, 0
    interrupt["after"], interrupt["exc"], interrupt["hits"] = -1, None, 0


def _interrupt():
    if interrupt["after"] < 0:
        return
    if interrupt["after"] > 0:
        interrupt["after"] -= 1
        return
    interrupt["after"] = -1
    interrupt["hits"] += 1
    raise interrupt["exc"]


def _cut():
    """True if power is off for this mutation (S03 power-loss model)."""
    if cut["after"] < 0:
        return False
    if cut["after"] > 0:
        cut["after"] -= 1
        return False
    cut["hits"] += 1
    return True


def _refused():
    if refuse["count"] <= 0:
        return False
    if refuse["after"] > 0:
        refuse["after"] -= 1
        return False
    refuse["count"] -= 1
    return True


class Flash:
    def __init__(self, start=-1, len=-1):
        if ctor_fail["times"] > 0:
            ctor_fail["times"] -= 1
            raise ctor_fail["exc"]
        if start == -1 and len == -1:
            start, len = 0, STORAGE_BYTES
        if start == -1:
            start = 0
        if len == -1:
            len = STORAGE_BYTES - start
        if not (0 <= start and start % SECTOR == 0 and 0 < len and len % SECTOR == 0
                and start + len <= STORAGE_BYTES):
            raise ValueError
        self.base = start
        self.size = len

    def _range(self, block, n, offset=0):
        off = block * SECTOR + offset
        if block < 0 or offset < 0 or off + n > self.size:
            raise OSError(22)
        return self.base + off

    # Errors come back as negative errno values, never as exceptions: the
    # VFS calls these from inside littlefs (zeniba_blockdev.h, zf_errno).
    def readblocks(self, block, buf, offset=0):
        if block < 0 or offset < 0 or block * SECTOR + offset + len(buf) > self.size:
            return -22
        a = self._range(block, len(buf), offset)
        first, last = a // SECTOR, (a + len(buf) - 1) // SECTOR
        for b in range(first, last + 1):
            if b in fail_status:
                return -5
            if b in fail_reads:
                raise OSError(5)
        if flaky["reads"] > 0 and (flaky["first"] is None or (first <= flaky["last"] and last >= flaky["first"])):
            flaky["reads"] -= 1
            flaky["hits"] += 1
            return -5
        if inject["after"] == 0 and inject["times"] > 0:
            inject["times"] -= 1
            raise inject["exc"]
        if inject["after"] > 0:
            inject["after"] -= 1
        counts["read"] += 1
        buf[:] = FLASH[a:a + len(buf)]

    def writeblocks(self, block, buf, offset=None):
        if block < 0 or (offset or 0) < 0 or block * SECTOR + (offset or 0) + len(buf) > self.size:
            return -22
        a = self._range(block, len(buf), offset or 0)
        _interrupt()
        if _cut():
            if cut["partial"] and cut["hits"] == 1:
                half = len(buf) // 2
                if offset is None:
                    _erase(a, half)
                else:
                    _program(a, memoryview(buf)[:half])
            return -5
        if _refused():
            if refuse["partial"] and offset is not None and len(buf) >= 512:
                half = (len(buf) // 512) * 256
                _program(a, memoryview(buf)[:half])
            counts["refused"] += 1
            return -16
        _op_time()
        if offset is None:
            if a % SECTOR or len(buf) % SECTOR:
                raise OSError(22)
            _erase(a, len(buf))
            counts["erase"] += len(buf) // SECTOR
        _program(a, buf)
        counts["program"] += 1

    def ioctl(self, op, arg):
        if op == 4:
            return self.size // SECTOR
        if op == 5:
            return SECTOR
        if op == 6:
            if arg < 0 or (arg + 1) * SECTOR > self.size:
                return -22
            a = self._range(arg, SECTOR)
            _interrupt()
            if _cut():
                if cut["partial"] and cut["hits"] == 1:
                    _erase(a, SECTOR // 2)
                return -5
            if _refused():
                counts["refused"] += 1
                return -16
            _op_time()
            _erase(a, SECTOR)
            counts["erase"] += 1
            return 0
        if op in (1, 2, 3):
            return 0
        return None


class Raw:
    """A block device over any byte range of FLASH, outside the service and
    the layout: what a stock 3.1.1 badge's 1 MiB LittleFS or a host-made FAT
    image looks like."""

    def __init__(self, offset, size):
        self.base = offset
        self.size = size

    def readblocks(self, block, buf, offset=0):
        a = self.base + block * SECTOR + offset
        buf[:] = FLASH[a:a + len(buf)]

    def writeblocks(self, block, buf, offset=None):
        a = self.base + block * SECTOR + (offset or 0)
        if offset is None:
            _erase(a, len(buf))
        _program(a, buf)

    def ioctl(self, op, arg):
        if op == 4:
            return self.size // SECTOR
        if op == 5:
            return SECTOR
        if op == 6:
            a = self.base + arg * SECTOR
            _erase(a, SECTOR)
            return 0
        return 0

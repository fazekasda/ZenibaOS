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


def _op_time():
    time.sleep_us(OP_US)

SECTOR = 4096
FLASH_BYTES = 0x1000000
TOTAL = FLASH_BYTES - STORAGE_OFFSET

FLASH = bytearray(b"\xff" * TOTAL)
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


def reset():
    FLASH[:] = b"\xff" * TOTAL
    for k in counts:
        counts[k] = 0
    fail_reads.clear()
    fail_status.clear()
    ctor_fail["exc"], ctor_fail["times"] = None, 0
    inject["after"], inject["times"], inject["exc"] = -1, 0, None
    refuse["after"], refuse["count"], refuse["partial"] = 0, 0, False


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
        if _refused():
            if refuse["partial"] and offset is not None and len(buf) >= 512:
                half = (len(buf) // 512) * 256
                for i in range(half):
                    FLASH[a + i] &= buf[i]
            counts["refused"] += 1
            return -16
        _op_time()
        if offset is None:
            if a % SECTOR or len(buf) % SECTOR:
                raise OSError(22)
            FLASH[a:a + len(buf)] = b"\xff" * len(buf)
            counts["erase"] += len(buf) // SECTOR
        for i in range(len(buf)):
            FLASH[a + i] &= buf[i]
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
            if _refused():
                counts["refused"] += 1
                return -16
            _op_time()
            FLASH[a:a + SECTOR] = b"\xff" * SECTOR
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
            FLASH[a:a + len(buf)] = b"\xff" * len(buf)
        for i in range(len(buf)):
            FLASH[a + i] &= buf[i]

    def ioctl(self, op, arg):
        if op == 4:
            return self.size // SECTOR
        if op == 5:
            return SECTOR
        if op == 6:
            a = self.base + arg * SECTOR
            FLASH[a:a + SECTOR] = b"\xff" * SECTOR
            return 0
        return 0

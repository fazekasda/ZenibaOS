# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for the rp2 module of the S05 image: the S02 fake (installed
# beside this file as rp2_s02.py) with the gate the S05 patch adds to
# rp2_flash.c. Every read, write and erase that touches the public partition
# asks the real zeniba_disk.c (through _zeniba_disk.firmware_access) and
# reports -EBUSY while the USB host owns it, after the S02 bounds checks, as
# the patched C does. public_reads counts reads that reached the public
# partition, so a fixture can show that a disk-mode boot never read it.
import _zeniba_disk
from _zeniba_flash import PUBLIC_BYTES, STORAGE_OFFSET

import rp2_s02 as _s02
from rp2_s02 import *  # noqa: F401,F403  FLASH, counts, reset(), Raw, cut, ...

EBUSY = 16
gate = {"refused": 0, "public_reads": 0}


def _public(addr, n):
    return addr < PUBLIC_BYTES and n > 0


class Flash(_s02.Flash):
    def _ok(self, block, n, offset):
        if block < 0 or offset < 0 or block * _s02.SECTOR + offset + n > self.size:
            return True  # the S02 bounds check answers first
        a = self.base + block * _s02.SECTOR + offset
        if not _zeniba_disk.firmware_access(STORAGE_OFFSET + a, n):
            gate["refused"] += 1
            return False
        return True

    def readblocks(self, block, buf, offset=0):
        if not self._ok(block, len(buf), offset):
            return -EBUSY
        if block >= 0 and _public(self.base + block * _s02.SECTOR + offset, len(buf)):
            gate["public_reads"] += 1
        return super().readblocks(block, buf, offset)

    def writeblocks(self, block, buf, offset=None):
        if not self._ok(block, len(buf), offset or 0):
            return -EBUSY
        return super().writeblocks(block, buf, offset)

    def ioctl(self, op, arg):
        if op == 6 and not self._ok(arg, _s02.SECTOR, 0):
            return -EBUSY
        return super().ioctl(op, arg)


def reset():
    _s02.reset()
    gate["refused"] = 0
    gate["public_reads"] = 0

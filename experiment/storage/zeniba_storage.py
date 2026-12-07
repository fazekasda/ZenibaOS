# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S02: boot-time mount of the private littlefs partition, frozen
# into the S02 image and called from _boot_fat.py.
#
# The vendor _boot_fat.py formatted "/" whenever it failed to mount, which
# erased a vendor 1 MiB LittleFS (a different block count), a volume this
# firmware cannot read, or one it failed to read once. This module formats
# only an erased partition, every byte 0xFF. Anything else that does not
# mount is left exactly as it is: nothing is written, "/" stays unmounted,
# the state says why, and the console explains the way out. Formatting such
# a volume needs the explicit call format_private(CONFIRM).
#
# State, for the launcher and recovery screen (S03, U01):
#   private_state()  one of MOUNTED, FORMATTED (was blank, formatted now),
#                    UNMOUNTED (left untouched), plus a reason string
#   format_private(CONFIRM)  erase and format the private partition, then
#                    mount it; any other argument raises ValueError
#
# docs/storage.md, "Boot mount", describes the behaviour and its tests.
import os
import vfs

import rp2
from _zeniba_flash import PRIVATE_BYTES, SECTOR_BYTES, STORAGE_BYTES

MOUNTED = "mounted"
FORMATTED = "formatted"
UNMOUNTED = "unmounted"
CONFIRM = "ERASE PRIVATE"
PROGSIZE = 256

_state = [UNMOUNTED, "not attempted"]
_root = ["/"]

RECOVERY = (
    "ZenibaOS: the private partition (flash 0xF00000, %d KiB) does not hold a "
    "volume this firmware can mount (%s). It was left unchanged and / is not "
    "mounted. A stock 3.x badge keeps a 1 MiB LittleFS there: to keep its files, "
    "flash the previous firmware and copy them off, for example with "
    "`mpremote cp -r :/ backup/`. To start an empty private volume instead, run "
    "`import zeniba_storage; zeniba_storage.format_private(%r)`."
)


def private_state():
    return tuple(_state)


def _bdev():
    # rp2.Flash() covers the public and private partitions; the private one
    # is the last PRIVATE_BYTES of it.
    return rp2.Flash(start=STORAGE_BYTES - PRIVATE_BYTES, len=PRIVATE_BYTES)


def _blank(bdev):
    buf = bytearray(SECTOR_BYTES)
    erased = b"\xff" * SECTOR_BYTES
    for block in range(PRIVATE_BYTES // SECTOR_BYTES):
        bdev.readblocks(block, buf)
        if buf != erased:
            return False
    return True


def _mount(bdev, root):
    fs = vfs.VfsLfs2(bdev, progsize=PROGSIZE)
    vfs.mount(fs, root)
    try:
        # A volume that mounts but cannot be listed is not usable either.
        os.listdir(root)
    except Exception:
        vfs.umount(root)
        raise


def mount_boot(root="/", log=print):
    """Mount the private partition at root, formatting it only if it is
    erased. Returns private_state()."""
    _root[0] = root
    bdev = _bdev()
    try:
        _mount(bdev, root)
        _state[:] = [MOUNTED, ""]
        return private_state()
    except Exception as e:
        failure = repr(e)
    try:
        blank = _blank(bdev)
    except Exception as e:
        blank = False
        failure += "; blank check failed: " + repr(e)
    if blank:
        vfs.VfsLfs2.mkfs(bdev, progsize=PROGSIZE)
        _mount(bdev, root)
        _state[:] = [FORMATTED, "partition was erased"]
        return private_state()
    _state[:] = [UNMOUNTED, failure]
    log(RECOVERY % (PRIVATE_BYTES // 1024, failure, CONFIRM))
    return private_state()


def format_private(confirm):
    """Erase and format the private partition, then mount it. Destroys
    everything stored there; confirm must be CONFIRM."""
    if confirm != CONFIRM:
        raise ValueError("format_private needs %r" % CONFIRM)
    root = _root[0]
    if _state[0] != UNMOUNTED:
        vfs.umount(root)
    bdev = _bdev()
    vfs.VfsLfs2.mkfs(bdev, progsize=PROGSIZE)
    _mount(bdev, root)
    _state[:] = [FORMATTED, "format_private"]
    return private_state()

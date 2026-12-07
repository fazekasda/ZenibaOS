# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S02: boot-time mount of the private littlefs partition, frozen
# into the S02 image and called from _boot_fat.py.
#
# The vendor _boot_fat.py formatted "/" whenever it failed to mount, which
# erased a vendor 1 MiB LittleFS (a different block count), a volume this
# firmware cannot read, or one it failed to read once. This module formats
# only an erased partition, every byte 0xFF, read back without error.
# Anything else that does not mount is left as it is: nothing is written,
# "/" stays unmounted, the state says why, and the console explains the way
# out. Formatting such a volume needs the explicit call format_private().
#
# Nothing here raises out of mount_boot(): whatever fails, the boot goes on
# to mount the public FAT and start the recovery path.
#
# State, for the launcher and recovery screen (S03, U01):
#   private_state()  (state, reason): MOUNTED, FORMATTED (was blank and is
#                    now formatted and mounted), UNMOUNTED (not mounted;
#                    nothing written unless the reason says a format failed)
#   format_private(CONFIRM)  erase and format the private partition, then
#                    mount it. Any other argument raises ValueError. On a
#                    failure the state is UNMOUNTED and the call raises; it
#                    can be called again.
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


def _set(state, reason):
    _state[0] = state
    _state[1] = reason


def _mounted(root):
    try:
        return any(point == root for _fs, point in vfs.mount())
    except Exception:
        return False


def _bdev():
    # rp2.Flash() covers the public and private partitions; the private one
    # is the last PRIVATE_BYTES of it.
    return rp2.Flash(start=STORAGE_BYTES - PRIVATE_BYTES, len=PRIVATE_BYTES)


def _blank(bdev):
    """True only if every block reads back, without error, as 0xFF. A read
    that reports an error (a negative return, as the block protocol does, or
    an exception) or leaves the buffer unchanged cannot prove anything, so it
    counts as not blank."""
    buf = bytearray(SECTOR_BYTES)
    erased = b"\xff" * SECTOR_BYTES
    for block in range(PRIVATE_BYTES // SECTOR_BYTES):
        # A failed read must not leave the previous block's 0xFF behind.
        for i in range(SECTOR_BYTES):
            buf[i] = 0
        ret = bdev.readblocks(block, buf)
        if ret is not None and ret != 0:
            return False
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
        try:
            vfs.umount(root)
        except Exception:
            pass
        raise


def mount_boot(root="/", log=print):
    """Mount the private partition at root, formatting it only if it is
    erased. Never raises. Returns private_state()."""
    _root[0] = root
    try:
        return _mount_boot(root, log)
    except Exception as e:
        # Anything unexpected, an allocation failure included: report it and
        # let the boot continue to the public volume and recovery.
        _set(UNMOUNTED, "boot mount failed: %r" % (e,))
        try:
            log(RECOVERY % (PRIVATE_BYTES // 1024, _state[1], CONFIRM))
        except Exception:
            pass
        return private_state()


def _mount_boot(root, log):
    if _mounted(root):
        _set(UNMOUNTED, "%s is already in use" % root)
        return private_state()
    bdev = _bdev()
    try:
        _mount(bdev, root)
        _set(MOUNTED, "")
        return private_state()
    except Exception as e:
        failure = repr(e)
    try:
        blank = _blank(bdev)
    except Exception as e:
        blank = False
        failure += "; blank check failed: " + repr(e)
    if blank:
        try:
            vfs.VfsLfs2.mkfs(bdev, progsize=PROGSIZE)
        except Exception as e:
            # The partition is no longer erased: the next boot will not
            # format it again on its own. format_private() can.
            _set(UNMOUNTED, "format of the erased partition failed: %r" % (e,))
            log(RECOVERY % (PRIVATE_BYTES // 1024, _state[1], CONFIRM))
            return private_state()
        try:
            _mount(bdev, root)
        except Exception as e:
            _set(UNMOUNTED, "formatted, but the new volume did not mount: %r" % (e,))
            log(RECOVERY % (PRIVATE_BYTES // 1024, _state[1], CONFIRM))
            return private_state()
        _set(FORMATTED, "partition was erased")
        return private_state()
    _set(UNMOUNTED, failure)
    log(RECOVERY % (PRIVATE_BYTES // 1024, failure, CONFIRM))
    return private_state()


def format_private(confirm):
    """Erase and format the private partition, then mount it. Destroys
    everything stored there; confirm must be CONFIRM. Raises on failure,
    with the state UNMOUNTED; safe to call again."""
    if confirm != CONFIRM:
        raise ValueError("format_private needs %r" % CONFIRM)
    root = _root[0]
    if _mounted(root):
        vfs.umount(root)
    # From here / is not mounted, whatever happens next.
    _set(UNMOUNTED, "format_private in progress")
    try:
        bdev = _bdev()
        vfs.VfsLfs2.mkfs(bdev, progsize=PROGSIZE)
        _mount(bdev, root)
    except Exception as e:
        _set(UNMOUNTED, "format_private failed: %r" % (e,))
        raise
    _set(FORMATTED, "format_private")
    return private_state()

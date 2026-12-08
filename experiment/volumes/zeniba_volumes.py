# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S03: the public FAT volume, frozen into the S03 image and called
# from _boot_fat.py after zeniba_storage has handled the private littlefs.
#
# The public partition (flash 0x300000, 12 MiB) holds the wearer's files:
# apps/, assets/ and the USB-editable Wi-Fi file. It is mounted read-write at
# PUBLIC_ROOT. This module never formats it on its own. A volume that does
# not mount, or mounts but cannot be listed, stays unmounted, the state says
# why, and the firmware-resident recovery (zeniba_recovery) takes over.
# Formatting needs format_public(CONFIRM), which leaves the private
# partition alone.
#
# While the public volume is not mounted, a placeholder that refuses every
# operation with ENODEV is mounted at PUBLIC_ROOT. Without it a path under
# PUBLIC_ROOT would fall through to the private littlefs on "/", and a write
# meant for the public volume would land in private storage.
#
# Shared interface (docs/volumes.md):
#   PUBLIC_ROOT, APPS_DIR, ASSETS_DIR, WIFI_FILE   canonical locations
#   mount_boot(log)        boot mount with retries; never raises
#   public_state()         (state, reason)
#   report()               dict for the launcher and recovery screen
#   needs_recovery()       True when the public volume is unusable
#   retry_public(log)      mount again after a failure; never raises
#   release_public()       unmount for exclusive USB disk mode (S05)
#   format_public(CONFIRM) erase the public volume after confirmation
#   public_available(), require_public()     guards before a public write
#   private_available(), require_private()   guards before a private write
#   public_path(rel)       PUBLIC_ROOT-relative path, escapes rejected
import os
import vfs

import rp2
from _zeniba_flash import PUBLIC_BYTES, PUBLIC_OFFSET, STORAGE_OFFSET, SECTOR_BYTES

import zeniba_storage

PUBLIC_ROOT = "/system"
APPS_DIR = PUBLIC_ROOT + "/apps"
ASSETS_DIR = PUBLIC_ROOT + "/assets"
# The wearer's Wi-Fi configuration. S06 owns its contents and the API that
# saves it; this module only guarantees where it lives and never writes it.
WIFI_FILE = PUBLIC_ROOT + "/wifi.json"
# Created on a mounted volume when missing. Existing entries of any kind are
# never changed.
LAYOUT_DIRS = ("apps", "assets")
PRIVATE_ROOT = "/"

MOUNTED = "mounted"
UNREADABLE = "unreadable"  # I/O errors on every attempt: may be transient
CORRUPT = "corrupt"  # no FAT volume, or one this firmware cannot read
RELEASED = "released"  # unmounted on purpose for USB disk mode
UNMOUNTED = "unmounted"  # not attempted yet, or a format is in progress

CONFIRM = "ERASE PUBLIC"
MOUNT_ATTEMPTS = 3

ENOENT = 2
EIO = 5
ENODEV = 19
EINVAL = 22

_s = {"state": UNMOUNTED, "reason": "not attempted", "attempts": 0, "created": [], "issues": [], "fs": None}

RECOVERY = (
    "ZenibaOS: the public volume (flash 0x%x, %d KiB) is %s: %s. Apps, assets "
    "and the Wi-Fi file are unavailable; nothing was written to it. Private "
    "settings are separate and unaffected. Recovery: `import zeniba_recovery; "
    "zeniba_recovery.menu()`. To repair from a computer, copy the files off "
    "in USB disk mode and back on. Formatting erases every file on the public "
    "volume and needs `zeniba_volumes.format_public(%r)`."
)


class _Absent:
    """Mounted at PUBLIC_ROOT while the public volume is not: every file
    operation fails with ENODEV instead of reaching the private volume."""

    def __init__(self, why):
        self.why = why

    def mount(self, readonly, mkfs):
        pass

    def umount(self):
        pass

    def _refuse(self, *args):
        raise OSError(ENODEV)

    open = _refuse
    ilistdir = _refuse
    stat = _refuse
    mkdir = _refuse
    remove = _refuse
    rename = _refuse
    rmdir = _refuse
    chdir = _refuse
    statvfs = _refuse

    def getcwd(self):
        return ""


def _set(state, reason):
    _s["state"] = state
    _s["reason"] = reason


def _at(point):
    try:
        for fs, p in vfs.mount():
            if p == point:
                return fs
    except Exception:
        pass
    return None


def _bdev():
    # rp2.Flash() starts at the public partition (S02 layout).
    return rp2.Flash(start=PUBLIC_OFFSET - STORAGE_OFFSET, len=PUBLIC_BYTES)


def _unmount():
    if _at(PUBLIC_ROOT) is not None:
        vfs.umount(PUBLIC_ROOT)
    _s["fs"] = None


def _absent():
    """Puts the placeholder at PUBLIC_ROOT if nothing is mounted there."""
    try:
        if _at(PUBLIC_ROOT) is None:
            vfs.mount(_Absent(_s["state"]), PUBLIC_ROOT)
    except Exception:
        pass


def _errno(e):
    return e.errno if isinstance(e, OSError) else None


def _classify(e):
    """CORRUPT for media that will read the same next time, UNREADABLE for
    I/O and allocation failures that may clear."""
    if isinstance(e, MemoryError):
        return UNREADABLE
    if isinstance(e, OSError) and e.errno in (EIO, 16, 12):  # EIO, EBUSY, ENOMEM
        return UNREADABLE
    return CORRUPT


class _BootSectorLast:
    """Wraps the public block device for mkfs and holds back block 0, the
    boot sector, until commit(). Until then block 0 holds no valid volume,
    so a format interrupted at any point leaves a partition that does not
    mount, never a new boot sector over old tables."""

    def __init__(self, bdev):
        self.bdev = bdev
        self.boot = None

    def readblocks(self, block, buf):
        if block == 0 and self.boot is not None:
            n = min(len(buf), SECTOR_BYTES)
            buf[:n] = self.boot[:n]
            if len(buf) > n:
                return self.bdev.readblocks(1, memoryview(buf)[n:])
            return 0
        return self.bdev.readblocks(block, buf)

    def writeblocks(self, block, buf):
        if block == 0:
            self.boot = bytearray(buf[:SECTOR_BYTES])
            if len(buf) > SECTOR_BYTES:
                return self.bdev.writeblocks(1, memoryview(buf)[SECTOR_BYTES:])
            return 0
        return self.bdev.writeblocks(block, buf)

    def ioctl(self, op, arg):
        return self.bdev.ioctl(op, arg)

    def commit(self):
        if self.boot is None:
            raise OSError(EIO)
        return self.bdev.writeblocks(0, self.boot)


def _check(ret):
    if ret is not None and ret != 0:
        raise OSError(-ret if ret < 0 else EIO)


def _boot_sector(bdev):
    """Block 0 if it reads without error, else None."""
    buf = bytearray(SECTOR_BYTES)
    try:
        ret = bdev.readblocks(0, buf)
    except Exception:
        return None
    return buf if ret is None or ret == 0 else None


def _mount_once():
    """Mounts and lists the volume. On failure leaves nothing mounted and
    raises. Reads only."""
    bdev = _bdev()
    fs = vfs.VfsFat(bdev)
    vfs.mount(fs, PUBLIC_ROOT)
    try:
        names = os.listdir(PUBLIC_ROOT)
        # The FAT listing stops without an error when a directory sector
        # cannot be read, so an unreadable root lists as empty. A lookup
        # does report the error: stat every layout entry, present or not.
        kinds = {}
        for name in LAYOUT_DIRS:
            try:
                kinds[name] = os.stat(PUBLIC_ROOT + "/" + name)[0] & 0x4000
            except OSError as e:
                if e.errno != ENOENT:
                    raise
                continue
            if name not in names:
                # Found by lookup but missing from the listing.
                raise OSError(EIO)
    except BaseException:
        try:
            vfs.umount(PUBLIC_ROOT)
        except Exception:
            pass
        raise
    _s["fs"] = fs
    return bdev, names, kinds


def _layout(names, kinds):
    """Creates the missing layout directories. Leaves every existing entry
    as it is, including a file where a directory is expected."""
    created, issues = [], []
    for name in LAYOUT_DIRS:
        path = PUBLIC_ROOT + "/" + name
        if name in names:
            if not kinds.get(name):
                issues.append("%s is a file, not a directory; left unchanged" % path)
            continue
        try:
            os.mkdir(path)
            created.append(path)
        except Exception as e:
            issues.append("could not create %s: %r" % (path, e))
    _s["created"] = created
    _s["issues"] = issues


def _attempt(attempts):
    last = None
    _s["attempts"] = 0
    for _ in range(max(1, attempts)):
        _s["attempts"] += 1
        try:
            _unmount()
            bdev, names, kinds = _mount_once()
        except BaseException as e:
            if isinstance(e, KeyboardInterrupt):
                raise
            kind = _classify(e)
            last = (kind, e)
            if kind == CORRUPT:
                break
            continue
        _set(MOUNTED, "" if _s["attempts"] == 1 else "mounted on attempt %d" % _s["attempts"])
        _layout(names, kinds)
        return True
    kind, e = last
    reason = repr(e)
    if kind == CORRUPT and _errno(e) == ENODEV:
        reason = "no FAT volume this firmware can read (%r)" % (e,)
        try:
            bs = _boot_sector(_bdev())
            if bs == b"\xff" * SECTOR_BYTES:
                reason = "the partition is erased, no FAT volume"
            elif bs == bytes(SECTOR_BYTES):
                reason = "the boot sector is blank, as an interrupted format_public leaves it"
        except Exception:
            pass
    elif kind == UNREADABLE:
        reason = "I/O error on %d attempts (%r)" % (_s["attempts"], e)
    _set(kind, reason)
    return False


def _recovery_text():
    return RECOVERY % (PUBLIC_OFFSET, PUBLIC_BYTES // 1024, _s["state"], _s["reason"], CONFIRM)


def mount_boot(log=print, attempts=MOUNT_ATTEMPTS):
    """Mounts the public volume at PUBLIC_ROOT. Retries I/O failures up to
    `attempts` times, never formats, never raises. Returns public_state()."""
    _s["created"], _s["issues"] = [], []
    try:
        ok = _attempt(attempts)
    except Exception as e:
        _set(UNREADABLE, "boot mount failed: %r" % (e,))
        ok = False
    if not ok:
        _absent()
        try:
            log(_recovery_text())
        except Exception:
            pass
    return public_state()


def retry_public(log=print, attempts=MOUNT_ATTEMPTS):
    """Mounts again after a failure, e.g. from the recovery screen. A
    mounted volume is left as it is. Never raises."""
    if public_available():
        return public_state()
    try:
        _unmount()
    except Exception:
        pass
    return mount_boot(log=log, attempts=attempts)


def release_public():
    """Unmounts the public volume so USB disk mode can export the partition
    exclusively (S05). The caller stops every guest and closes every file
    first: FAT has no journal, and an open file's unflushed data is lost.
    Afterwards public writes fail with ENODEV until the next boot or
    retry_public(). Returns public_state()."""
    _unmount()
    _set(RELEASED, "released for USB disk mode")
    _absent()
    return public_state()


def format_public(confirm, log=print):
    """Erases the public volume and creates an empty FAT with the layout
    directories. Destroys every file on it; confirm must be CONFIRM. Touches
    only the public partition. Raises on failure with the state CORRUPT and
    the placeholder mounted; safe to call again."""
    if confirm != CONFIRM:
        raise ValueError("format_public needs %r" % CONFIRM)
    _unmount()
    _set(UNMOUNTED, "format_public in progress")
    # Nothing may write under PUBLIC_ROOT while the format runs.
    _absent()
    try:
        bdev = _bdev()
        # Invalidate the old volume first, then build the new one with its
        # boot sector written last.
        _check(bdev.writeblocks(0, bytearray(SECTOR_BYTES)))
        held = _BootSectorLast(bdev)
        vfs.VfsFat.mkfs(held)
        _check(held.commit())
        _unmount()
        bdev, names, kinds = _mount_once()
    except Exception as e:
        _s["fs"] = None
        _set(CORRUPT, "format_public failed: %r" % (e,))
        _absent()
        raise
    _set(MOUNTED, "formatted by format_public")
    _layout(names, kinds)
    return public_state()


def public_state():
    return (_s["state"], _s["reason"])


def public_available():
    fs = _s["fs"]
    return _s["state"] == MOUNTED and fs is not None and _at(PUBLIC_ROOT) is fs


def require_public():
    if not public_available():
        raise OSError(ENODEV)


def private_available():
    if zeniba_storage.private_state()[0] not in (zeniba_storage.MOUNTED, zeniba_storage.FORMATTED):
        return False
    return isinstance(_at(PRIVATE_ROOT), vfs.VfsLfs2)


def require_private():
    if not private_available():
        raise OSError(ENODEV)


def needs_recovery():
    return _s["state"] not in (MOUNTED, RELEASED)


def public_path(rel):
    """PUBLIC_ROOT + "/" + rel for a relative path whose components are
    plain names: no empty, "." or ".." component, no backslash or NUL."""
    if not isinstance(rel, str) or not rel or rel[0] == "/":
        raise ValueError("not a relative public path: %r" % (rel,))
    for part in rel.split("/"):
        if part in ("", ".", "..") or "\\" in part or "\0" in part:
            raise ValueError("not a relative public path: %r" % (rel,))
    return PUBLIC_ROOT + "/" + rel


def wifi_file_state():
    if not public_available():
        return "unavailable"
    try:
        os.stat(WIFI_FILE)
        return "present"
    except OSError:
        return "absent"


def report():
    p = zeniba_storage.private_state()
    return {
        "public": _s["state"],
        "public_reason": _s["reason"],
        "public_attempts": _s["attempts"],
        "public_created": list(_s["created"]),
        "public_issues": list(_s["issues"]),
        "private": p[0],
        "private_reason": p[1],
        "wifi_file": wifi_file_state(),
    }

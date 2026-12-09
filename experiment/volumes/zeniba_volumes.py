# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S03: the public FAT volume, frozen into the S03 image and called
# from _boot_fat.py after zeniba_storage has handled the private littlefs.
#
# The public partition (flash 0x300000, 12 MiB) holds the wearer's files:
# apps/, assets/ and the USB-editable Wi-Fi file. It is mounted read-write at
# PUBLIC_ROOT. This module never formats it on its own. A volume that does
# not mount, or mounts but cannot be read, stays unmounted, the state says
# why, and the firmware-resident recovery (zeniba_recovery) takes over.
# Formatting needs format_public(CONFIRM), which leaves the private
# partition alone.
#
# PUBLIC_ROOT always holds either the public FAT or a placeholder that
# refuses every operation with ENODEV. Without the placeholder a path under
# PUBLIC_ROOT would fall through to the private littlefs on "/", and a write
# meant for the public volume would land in private storage. Every call that
# mounts, unmounts or formats restores this in a finally clause before any
# exception, KeyboardInterrupt included, leaves it. While it runs, Ctrl-C is
# not an interrupt (micropython.kbd_intr(-1)): the pinned port puts a Ctrl-C
# byte received over USB CDC or UART meanwhile in stdin as an ordinary byte
# (0x03), and does not raise it later.
#
# USB disk mode (S05) owns the public partition for a whole disk-mode boot.
# In such a boot (_zeniba_disk.disk_boot(), only in images that link S05)
# mount_boot() releases the volume instead of mounting it, and retry_public()
# and format_public() refuse, so no firmware mount overlaps the host's.
#
# Names on the volume are handled as bytes. FatFs returns long names in code
# page 437, which is not UTF-8: a host-written "café.txt" comes back as
# b"caf\x82.txt", and a text listing raises UnicodeError on it. Such names
# are owner files, not corruption.
#
# Shared interface (docs/volumes.md):
#   PUBLIC_ROOT, APPS_DIR, ASSETS_DIR, WIFI_FILE   canonical locations
#   mount_boot(log)        boot mount with retries; never raises an Exception
#   public_state()         (state, reason)
#   report()               dict for the launcher and recovery screen
#   needs_recovery()       True when the public volume is unusable
#   layout_ok()            mounted, and apps/ and assets/ are directories
#   retry_public(log)      mount again after a failure
#   release_public()       unmount for exclusive USB disk mode (S05); also
#                          valid before any mount
#   disk_owned()           True in an S05 disk-mode boot
#   format_public(CONFIRM) erase the public volume after confirmation
#   public_available(), require_public()     guards before a public write
#   private_available(), require_private()   guards before a private write
#   public_path(rel)       PUBLIC_ROOT-relative path, escapes rejected
import gc
import os
import vfs

import rp2
from _zeniba_flash import PUBLIC_BYTES, PUBLIC_OFFSET, STORAGE_OFFSET, SECTOR_BYTES

import zeniba_storage

try:
    from micropython import kbd_intr as _kbd_intr
except ImportError:  # pragma: no cover
    _kbd_intr = None

# The S05 ownership module, a C built-in that no file can shadow. Images
# without S05 do not have it, and nothing below changes for them.
try:
    import _zeniba_disk
except ImportError:
    _zeniba_disk = None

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
UNMOUNTED = "unmounted"  # not attempted yet, interrupted, or formatting

CONFIRM = "ERASE PUBLIC"
MOUNT_ATTEMPTS = 3

ENOENT = 2
EIO = 5
EBUSY = 16
ENODEV = 19
EINVAL = 22
S_IFDIR = 0x4000

_s = {"state": UNMOUNTED, "reason": "not attempted", "attempts": 0, "created": [], "issues": [], "fs": None}

RECOVERY = (
    "ZenibaOS: the public volume (flash 0x%x, %d KiB) is %s: %s. Apps, assets "
    "and the Wi-Fi file are unavailable, and this boot wrote nothing to the "
    "volume. Private settings are separate and unaffected. Recovery: `import "
    "zeniba_recovery; zeniba_recovery.menu()`. Formatting erases every file "
    "on the public volume and needs `zeniba_volumes.format_public(%r)`."
)


class _Absent:
    """Mounted at PUBLIC_ROOT while the public volume is not: every file
    operation fails with ENODEV instead of reaching the private volume."""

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


# Allocated once, so restoring it needs no new object.
_PLACEHOLDER = _Absent()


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
    """Unmounts whatever is at PUBLIC_ROOT. Only the guarded calls below use
    it; their finally clause puts the placeholder back."""
    _s["fs"] = None
    if _at(PUBLIC_ROOT) is not None:
        vfs.umount(PUBLIC_ROOT)


def _guard():
    """Leaves the FAT or the placeholder at PUBLIC_ROOT. Called from the
    finally clause of every transition."""
    fs = _at(PUBLIC_ROOT)
    if fs is not None and (fs is _PLACEHOLDER or fs is _s["fs"]):
        return
    if fs is not None:
        # Not ours: a half-finished mount of a FAT that was never recorded.
        try:
            vfs.umount(PUBLIC_ROOT)
        except Exception:
            pass
    _s["fs"] = None
    if _s["state"] == MOUNTED:
        _set(UNMOUNTED, "a mount or unmount was interrupted")
    for _ in range(3):
        try:
            vfs.mount(_PLACEHOLDER, PUBLIC_ROOT)
            return
        except OSError:
            if _at(PUBLIC_ROOT) is not None:
                return
        except Exception:
            pass
        gc.collect()


# The interrupt character to restore after a transition: Ctrl-C at the REPL,
# none while _boot_fat.py runs (pyexec runs the frozen boot files with
# interrupts off, and a transition must not turn them back on).
_restore = [3]


def boot_context(on):
    """Called by _boot_fat.py around the boot mounts: transitions then leave
    the interrupt character off instead of restoring Ctrl-C."""
    _restore[0] = -1 if on else 3


def cover():
    """Puts the placeholder at PUBLIC_ROOT if nothing is mounted there.
    _boot_fat.py calls it before mounting the private volume, so /system is
    covered from the moment "/" is."""
    _guard()


def _guarded(fn, *args):
    """Runs a transition and always ends with the FAT or the placeholder at
    PUBLIC_ROOT before any exception leaves. Everything after entry is inside
    the try, so an interrupt already pending when the call starts is raised
    where the finally clause covers it; before that, nothing has changed and
    PUBLIC_ROOT is covered as the caller left it. While the transition runs,
    Ctrl-C is not an interrupt: a Ctrl-C byte received over USB CDC or UART
    meanwhile goes to stdin as an ordinary byte (0x03)."""
    held = False
    try:
        if _kbd_intr is not None:
            _kbd_intr(-1)
            held = True
        return fn(*args)
    finally:
        _guard()
        if held:
            _kbd_intr(_restore[0])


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


# Bytes the FAT specification forbids in a long name, besides the control
# characters below 0x20. DEL (0x7f) is allowed in long names (Windows writes
# it), so it is not listed, although FatFs itself refuses to create it.
_FORBIDDEN = b'"*/:<>?\\|'


class _Corrupt(Exception):
    pass


def _sane(entry):
    """Rejects a root entry that no FAT implementation could have written:
    a name with a control or forbidden byte, or a file larger than the
    partition. Code page 437 bytes 0x80-0xFF are valid owner names."""
    name = entry[0]
    if not name or name in (b".", b".."):
        raise _Corrupt("invalid root entry %r" % (name,))
    for c in name:
        if c < 0x20 or c in _FORBIDDEN:
            raise _Corrupt("invalid root entry name %r" % (name,))
    if len(entry) > 3 and entry[3] > PUBLIC_BYTES:
        raise _Corrupt("root entry %r larger than the partition (%d bytes)" % (name, entry[3]))


def _fold(name):
    """ASCII case folding, as FAT compares the canonical names: FatFs looks
    names up without regard to case, so "Apps" or "APPS" is apps/."""
    return bytes(c + 32 if 65 <= c <= 90 else c for c in name)


def _mount_once():
    """Mounts the volume, reads the whole root directory as bytes and looks
    up the layout entries. Returns {layout name: (name on the volume, mode)}
    for the layout entries present. On failure leaves nothing of its own
    mounted and raises. Reads only."""
    bdev = _bdev()
    fs = vfs.VfsFat(bdev)
    vfs.mount(fs, PUBLIC_ROOT)
    try:
        # Bytes, so code page 437 names are returned as they are. The
        # entries whose names fold to a layout name, as stored.
        listed = {}
        for entry in os.ilistdir(PUBLIC_ROOT.encode()):
            _sane(entry)
            key = _fold(entry[0])
            if key in listed:
                # Two entries that differ only in case: FAT cannot hold them.
                raise _Corrupt("root entries %r and %r differ only in case" % (listed[key], entry[0]))
            listed[key] = entry[0]
        # The FAT listing stops without an error when a directory sector
        # cannot be read, so an unreadable root lists as short or empty. A
        # lookup does report the error: stat every layout entry, present or
        # not. The lookup is case-insensitive, like the folded listing.
        kinds = {}
        for name in LAYOUT_DIRS:
            stored = listed.get(name.encode())
            try:
                mode = os.stat(PUBLIC_ROOT + "/" + name)[0]
            except OSError as e:
                if e.errno != ENOENT:
                    raise
                if stored is not None:
                    raise OSError(EIO)
                continue
            if stored is None:
                # Found by lookup but missing from the listing.
                raise OSError(EIO)
            kinds[name] = (stored, mode)
    except BaseException:
        try:
            vfs.umount(PUBLIC_ROOT)
        except Exception:
            pass
        raise
    _s["fs"] = fs
    return kinds


def _layout(kinds):
    """Creates the missing layout directories. Leaves every existing entry
    as it is, including a file where a directory is expected."""
    created, issues = [], []
    for name in LAYOUT_DIRS:
        path = PUBLIC_ROOT + "/" + name
        found = kinds.get(name)
        if found is not None:
            stored, mode = found
            if not mode & S_IFDIR:
                issues.append("%s (stored as %r) is a file, not a directory; left unchanged" % (path, stored))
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
            kinds = _mount_once()
        except Exception as e:
            kind = _classify(e)
            last = (kind, e)
            if kind == CORRUPT:
                break
            continue
        _set(MOUNTED, "" if _s["attempts"] == 1 else "mounted on attempt %d" % _s["attempts"])
        _layout(kinds)
        return True
    kind, e = last
    reason = repr(e)
    if kind == CORRUPT and _errno(e) == ENODEV:
        reason = "no FAT volume this firmware can read (%r)" % (e,)
        try:
            bs = _boot_sector(_bdev())
            if bs == b"\xff" * SECTOR_BYTES:
                reason = "no FAT volume: the boot sector is erased (0xFF), as on a blank partition"
            elif bs == bytes(SECTOR_BYTES):
                reason = "no FAT volume: the boot sector is zero, as an interrupted format_public leaves it"
        except Exception:
            pass
    elif kind == UNREADABLE:
        reason = "I/O error on %d attempts (%r)" % (_s["attempts"], e)
    _set(kind, reason)
    return False


def _recovery_text():
    return RECOVERY % (PUBLIC_OFFSET, PUBLIC_BYTES // 1024, _s["state"], _s["reason"], CONFIRM)


DISK_REASON = "USB disk mode owns the public volume in this boot"


def disk_owned():
    """True in an S05 disk-mode boot: the USB host owns the public partition
    from the start of the boot until the reset after eject, so nothing here
    mounts or formats it. Fails closed if the S05 module cannot answer."""
    if _zeniba_disk is None:
        return False
    try:
        return bool(_zeniba_disk.disk_boot() or _zeniba_disk.host_owns())
    except Exception:
        return True


def _mount_boot(log, attempts):
    _s["created"], _s["issues"] = [], []
    if disk_owned():
        _unmount()
        _set(RELEASED, DISK_REASON)
        return public_state()
    try:
        ok = _attempt(attempts)
    except Exception as e:
        _set(UNREADABLE, "boot mount failed: %r" % (e,))
        ok = False
    if not ok:
        try:
            log(_recovery_text())
        except Exception:
            pass
    return public_state()


def mount_boot(log=print, attempts=MOUNT_ATTEMPTS):
    """Mounts the public volume at PUBLIC_ROOT. Retries I/O failures up to
    `attempts` times and never formats. Raises nothing but an interrupt.
    In an S05 disk-mode boot it releases the volume instead (state RELEASED,
    reason DISK_REASON) and reads nothing. Returns public_state()."""
    return _guarded(_mount_boot, log, attempts)


def retry_public(log=print, attempts=MOUNT_ATTEMPTS):
    """Mounts again after a failure or a release, e.g. from the recovery
    screen. A mounted volume is left as it is. In an S05 disk-mode boot it
    reads and writes nothing and returns the RELEASED state."""
    if public_available():
        return public_state()
    if disk_owned():
        return public_state()
    return _guarded(_mount_boot, log, attempts)


def _release():
    _unmount()
    _set(RELEASED, "released for USB disk mode")
    return public_state()


def release_public():
    """Unmounts the public volume, or confirms it was never mounted, and
    leaves the placeholder at PUBLIC_ROOT, so USB disk mode can export the
    partition exclusively (S05). Valid from any state, including before
    mount_boot(). The caller stops every guest and closes every public file
    first: FAT has no journal, and an open file's unflushed data is lost.
    Afterwards public writes fail with ENODEV until the next boot or
    retry_public(). Returns public_state()."""
    return _guarded(_release)


def _format():
    _unmount()
    _set(UNMOUNTED, "format_public in progress")
    try:
        # Nothing may write under PUBLIC_ROOT while the format runs.
        vfs.mount(_PLACEHOLDER, PUBLIC_ROOT)
        bdev = _bdev()
        # Invalidate the old volume first, then build the new one with its
        # boot sector written last.
        _check(bdev.writeblocks(0, bytearray(SECTOR_BYTES)))
        held = _BootSectorLast(bdev)
        vfs.VfsFat.mkfs(held)
        _check(held.commit())
        _unmount()
        kinds = _mount_once()
    except BaseException as e:
        _s["fs"] = None
        if isinstance(e, Exception):
            _set(CORRUPT, "format_public failed: %r" % (e,))
        else:
            _set(UNMOUNTED, "format_public interrupted: %r" % (e,))
        raise
    _set(MOUNTED, "formatted by format_public")
    _layout(kinds)
    return public_state()


def format_public(confirm, log=print):
    """Erases the public volume and creates an empty FAT with the layout
    directories. Destroys every file on it; confirm must be CONFIRM. Touches
    only the public partition. Raises on failure with the state CORRUPT (or
    UNMOUNTED if interrupted) and the placeholder mounted; safe to call
    again."""
    if confirm != CONFIRM:
        raise ValueError("format_public needs %r" % CONFIRM)
    if disk_owned():
        # S05: the USB host owns the partition; it can format it itself.
        raise OSError(EBUSY)
    return _guarded(_format)


def public_state():
    return (_s["state"], _s["reason"])


def public_available():
    fs = _s["fs"]
    return _s["state"] == MOUNTED and fs is not None and _at(PUBLIC_ROOT) is fs


def layout_ok():
    """True when the volume is available and apps/ and assets/ exist as
    directories. A mounted volume with a layout issue still serves the
    Wi-Fi file and owner files; S04 finds no apps in it."""
    return public_available() and not _s["issues"]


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
        "public_layout_ok": layout_ok(),
        "private": p[0],
        "private_reason": p[1],
        "wifi_file": wifi_file_state(),
    }

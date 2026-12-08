# SPDX-License-Identifier: Apache-2.0
#
# Host fixture for the S02 boot mount, run by the MicroPython unix port:
#
#   micropython -X heapsize=96M boot_mount.py <dir with _boot_fat.py and
#       zeniba_storage.py> <dir with fake rp2.py and generated _zeniba_flash.py>
#
# Executes the exact _boot_fat.py frozen into the S02 image against a fake
# rp2.Flash and the port's real littlefs and FAT drivers, with "/" mounted
# as on the badge. For each kind of media it boots, records every flash
# write, boots again (the retry) and compares all flash bytes, reserved tail
# included. docs/storage.md, "Boot mount", lists the cases.
import hashlib
import os
import sys

import vfs

src, fakes = sys.argv[1], sys.argv[2]
sys.path.insert(0, fakes)
sys.path.insert(0, src)

import _zeniba_flash as zf  # noqa: E402
import rp2  # noqa: E402
import zeniba_storage as zs  # noqa: E402

with open(src + "/_boot_fat.py") as f:
    BOOT = f.read()

SECTOR = 4096
PRIV = zf.PRIVATE_OFFSET - zf.STORAGE_OFFSET  # private partition in rp2.FLASH
PUB_BYTES = zf.PUBLIC_BYTES
TAIL = zf.STORAGE_BYTES                       # reserved tail in rp2.FLASH
LEGACY_BYTES = 1024 * 1024                    # stock 3.1.1 LittleFS

failures = []
checks = [0]


def check(cond, msg):
    checks[0] += 1
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def digest():
    return hashlib.sha256(rp2.FLASH).digest()


def writes():
    return rp2.counts["erase"] + rp2.counts["program"]


def mounted():
    return [point for _fs, point in vfs.mount()]


def unmount_all():
    for point in ("/system", "/"):
        if point in mounted():
            vfs.umount(point)
    # The unix port's own root comes back when the badge's "/" goes.
    vfs.mount(vfs.VfsPosix(), "/")


def boot():
    """Runs the image's _boot_fat.py with nothing mounted, as main.c does,
    and returns (state, flash writes, files under / or None)."""
    for point in mounted():
        vfs.umount(point)
    before = writes()
    try:
        exec(BOOT, {"__name__": "__main__"})
        state = zs.private_state()
        # Only what the private volume holds: listing "/" also shows the
        # /system mount point.
        files = sorted(n for n in os.listdir("/") if n != "system") if "/" in mounted() else None
        system = None
        try:
            system = sorted(os.listdir("/system"))
        except OSError:
            pass
    finally:
        unmount_all()
    return state, writes() - before, files, system


def lfs_files(bdev, names):
    """Reads files from a littlefs volume through a temporary mount."""
    fs = vfs.VfsLfs2(bdev, progsize=256)
    vfs.mount(fs, "/check")
    try:
        out = {}
        for n in names:
            with open("/check/" + n, "rb") as f:
                out[n] = f.read()
        return out
    finally:
        vfs.umount("/check")


PROVISIONING = {
    "zeniba-net.json": b'{"ssid": "bench", "key": "secret", "host": "10.0.0.2"}',
    "zeniba-ca.der": bytes(range(256)) * 3,
    ".fsbackup": b"\x5a" * 16384,
}


def make_lfs(offset, size, files):
    bdev = rp2.Raw(offset, size)
    vfs.VfsLfs2.mkfs(bdev, progsize=256)
    fs = vfs.VfsLfs2(bdev, progsize=256)
    vfs.mount(fs, "/make")
    for name, data in files.items():
        with open("/make/" + name, "wb") as f:
            f.write(data)
    vfs.umount("/make")
    return bdev


def make_fat():
    bdev = rp2.Raw(0, PUB_BYTES)
    vfs.VfsFat.mkfs(bdev)
    fs = vfs.VfsFat(bdev)
    vfs.mount(fs, "/make")
    os.mkdir("/make/apps")
    with open("/make/apps/clock.py", "w") as f:
        f.write("print('clock')\n")
    vfs.umount("/make")


def case(name):
    print("-- " + name)
    rp2.reset()


def untouched_twice(label):
    """Boot, then boot again: no writes, every byte the same, / unmounted."""
    d0 = digest()
    for attempt in ("boot", "retry"):
        state, w, files, _ = boot()
        check(state[0] == zs.UNMOUNTED, "%s %s: / left unmounted (%s)" % (label, attempt, state[1]))
        check(w == 0, "%s %s: no erase or program (%d)" % (label, attempt, w))
        check(files is None, "%s %s: nothing mounted at /" % (label, attempt))
        check(digest() == d0, "%s %s: all flash bytes unchanged, reserved tail included" % (label, attempt))


# ---- blank media ----
case("erased private partition")
make_fat()
state, w, files, system = boot()
check(state[0] == zs.FORMATTED, "blank: formatted (%r)" % (state,))
check(w > 0, "blank: the format wrote flash (%d)" % w)
check(files == [], "blank: an empty / is mounted")
check(system == ["apps"], "blank: the public FAT is mounted at /system (%r)" % (system,))
check(rp2.FLASH[TAIL:] == b"\xff" * (len(rp2.FLASH) - TAIL), "blank: reserved tail still erased")
d0 = digest()
state, w, files, _ = boot()
check(state[0] == zs.MOUNTED and w == 0 and digest() == d0,
      "blank, second boot: mounts the new volume without writing (%r, %d)" % (state, w))

# ---- a populated private volume this firmware wrote ----
case("populated S02 private volume")
make_fat()
priv = make_lfs(PRIV, zf.PRIVATE_BYTES, PROVISIONING)
d0 = digest()
fat0 = bytes(rp2.FLASH[:PUB_BYTES])
for attempt in ("boot", "retry"):
    state, w, files, system = boot()
    check(state[0] == zs.MOUNTED, "populated %s: mounted (%r)" % (attempt, state))
    check(files == sorted(PROVISIONING), "populated %s: provisioning listed (%r)" % (attempt, files))
    check(w == 0 and digest() == d0, "populated %s: mount and listing wrote nothing (%d)" % (attempt, w))
check(bytes(rp2.FLASH[:PUB_BYTES]) == fat0, "populated: public FAT bytes unchanged by the read-only mount")
check(lfs_files(priv, PROVISIONING) == PROVISIONING, "populated: provisioning files byte-identical")

# ---- stock 3.1.1 LittleFS: 256 blocks over private + reserved tail ----
case("legacy 1 MiB LittleFS from stock firmware")
make_fat()
# Nearly full, as a long-used badge may be, so its last two blocks, which lie
# in the reserved tail, hold data.
BULK = {"bulk%02d" % i: bytes([i]) * 32768 for i in range(24)}
legacy_files = dict(PROVISIONING)
legacy_files.update(BULK)
legacy = make_lfs(PRIV, LEGACY_BYTES, legacy_files)
tail_used = sum(1 for b in range(2) if rp2.FLASH[TAIL + b * SECTOR:TAIL + (b + 1) * SECTOR] != b"\xff" * SECTOR)
check(tail_used == 2, "legacy: both blocks in the reserved tail hold volume data (%d of 2)" % tail_used)
untouched_twice("legacy")
check(lfs_files(legacy, legacy_files) == legacy_files,
      "legacy: still mounts with its own 256-block geometry, every file byte-identical")
logged = []
zs.mount_boot(root="/probe", log=logged.append)
check(len(logged) == 1 and "left unchanged" in logged[0] and "format_private('ERASE PRIVATE')" in logged[0]
      and "mpremote cp -r :/ backup/" in logged[0], "legacy: the console explains backup and explicit format")
check(zs.private_state()[0] == zs.UNMOUNTED, "legacy: state reports unmounted")

# ---- the explicit format ----
d0 = digest()
for wrong in ("", "yes", "erase private", None):
    try:
        zs.format_private(wrong)
        check(False, "format_private(%r) refused" % (wrong,))
    except ValueError:
        check(digest() == d0, "format_private(%r) refused, nothing written" % (wrong,))
tail0 = bytes(rp2.FLASH[TAIL:])
fat0 = bytes(rp2.FLASH[:PUB_BYTES])
check(zs.format_private(zs.CONFIRM)[0] == zs.FORMATTED and os.listdir("/probe") == [],
      "format_private(CONFIRM) formats and mounts an empty volume")
vfs.umount("/probe")
check(bytes(rp2.FLASH[TAIL:]) == tail0 and bytes(rp2.FLASH[:PUB_BYTES]) == fat0,
      "format_private touches neither the reserved tail nor the public FAT")
state, w, files, _ = boot()
check(state[0] == zs.MOUNTED and files == [], "after format_private: the next boot mounts it")

# ---- a read failure on a good volume ----
case("read failure on a populated volume")
priv = make_lfs(PRIV, zf.PRIVATE_BYTES, PROVISIONING)
rp2.fail_reads.update((PRIV // SECTOR, PRIV // SECTOR + 1))
untouched_twice("read failure")
rp2.fail_reads.clear()
d0 = digest()
state, w, files, _ = boot()
check(state[0] == zs.MOUNTED and files == sorted(PROVISIONING) and w == 0 and digest() == d0,
      "read failure cleared: the volume mounts with its files and nothing was written (%r)" % (state,))

# ---- unknown contents ----
case("allocation failure while mounting a populated volume")
priv = make_lfs(PRIV, zf.PRIVATE_BYTES, PROVISIONING)
rp2.inject.update(after=0, times=1, exc=MemoryError())
d0 = digest()
state, w, files, _ = boot()
check(state[0] == zs.UNMOUNTED and "MemoryError" in state[1] and w == 0 and files is None and digest() == d0,
      "allocation failure: / left unmounted, nothing written (%r)" % (state,))
state, w, files, _ = boot()
check(state[0] == zs.MOUNTED and files == sorted(PROVISIONING) and w == 0 and digest() == d0,
      "allocation failure, retry: the volume mounts with its files (%r)" % (state,))

case("directory read failure after a successful mount")
priv = make_lfs(PRIV, zf.PRIVATE_BYTES, PROVISIONING)
# Count the reads a bare mount needs, then fail the first read after them:
# the listing of / that follows.
probe = vfs.VfsLfs2(rp2.Flash(start=PRIV, len=zf.PRIVATE_BYTES), progsize=256)
r0 = rp2.counts["read"]
vfs.mount(probe, "/probe")
mount_reads = rp2.counts["read"] - r0
os.listdir("/probe")
list_reads = rp2.counts["read"] - r0 - mount_reads
vfs.umount("/probe")
check(list_reads > 0, "directory read: listing / reads flash after the mount (%d reads)" % list_reads)
rp2.inject.update(after=mount_reads, times=1000, exc=OSError(5))
d0 = digest()
state, w, files, _ = boot()
check(state[0] == zs.UNMOUNTED and w == 0 and files is None and digest() == d0,
      "directory read failure: unmounted again, nothing written (%r)" % (state,))
rp2.inject.update(after=-1, times=0)
state, w, files, _ = boot()
check(state[0] == zs.MOUNTED and files == sorted(PROVISIONING) and w == 0 and digest() == d0,
      "directory read failure, retry: the volume mounts with its files (%r)" % (state,))

case("unknown data in the private partition")
for i in range(0, zf.PRIVATE_BYTES, 97):
    rp2.FLASH[PRIV + i] = (i * 31) & 0xFF
untouched_twice("unknown")

case("erased except one byte in the last block")
rp2.FLASH[PRIV + zf.PRIVATE_BYTES - 1] = 0x00
untouched_twice("one byte")

# ---- failures inside the policy itself ----


def blank_case(name):
    case(name)
    make_fat()


blank_case("erased, but a block read reports -EIO and leaves the buffer as it was")
# The buffer of the block before was 0xFF: a check that ignored the status
# would call the partition erased and format it.
rp2.fail_status.add(PRIV // SECTOR + 5)
untouched_twice("negative read status")
rp2.fail_status.clear()
state, w, files, _ = boot()
check(state[0] == zs.FORMATTED, "negative read status cleared: the erased partition is formatted (%r)" % (state,))

blank_case("erased, but a block read raises")
rp2.fail_reads.add(PRIV // SECTOR + 7)
untouched_twice("raising read")

blank_case("the block device cannot be allocated")
rp2.ctor_fail["exc"], rp2.ctor_fail["times"] = MemoryError(), 1
d0 = digest()
state, w, files, system = boot()
check(state[0] == zs.UNMOUNTED and "MemoryError" in state[1] and w == 0 and digest() == d0,
      "allocation failure: unmounted, nothing written (%r)" % (state,))
check(system == ["apps"], "allocation failure: the public FAT still mounts for recovery (%r)" % (system,))
state, w, files, _ = boot()
check(state[0] == zs.FORMATTED, "allocation failure, retry: the erased partition is formatted (%r)" % (state,))

blank_case("formatting the erased partition is refused at once")
rp2.refuse["after"], rp2.refuse["count"] = 0, 100000
state, w, files, system = boot()
check(state[0] == zs.UNMOUNTED and "format of the erased partition failed" in state[1] and files is None,
      "format refused: unmounted, reason given (%r)" % (state,))
check(system == ["apps"], "format refused: the public FAT still mounts (%r)" % (system,))
rp2.refuse["count"] = 0
state, w, files, _ = boot()
check(state[0] == zs.FORMATTED, "format refused, retry: still erased, so formatted now (%r)" % (state,))

blank_case("formatting the erased partition fails part-way")
rp2.refuse["after"], rp2.refuse["count"] = 3, 100000
state, w, files, system = boot()
check(state[0] == zs.UNMOUNTED and "format of the erased partition failed" in state[1],
      "format part-way: unmounted (%r)" % (state,))
rp2.refuse["count"] = 0
# No longer erased: the next boot never formats it again on its own. What
# littlefs committed before the refusal may or may not mount; either way the
# boot writes nothing.
d0 = digest()
for attempt in ("boot", "retry"):
    state, w, files, _ = boot()
    check(state[0] in (zs.MOUNTED, zs.UNMOUNTED) and w == 0 and digest() == d0,
          "after a part-way format, %s: no format, nothing written (%r)" % (attempt, state))
check(zs.format_private(zs.CONFIRM)[0] == zs.FORMATTED, "after a part-way format: format_private recovers")
vfs.umount("/")
vfs.mount(vfs.VfsPosix(), "/")


class LfsAfterMkfs:
    """vfs.VfsLfs2 whose mkfs succeeds and then makes the superblocks
    unreadable, so the mount of the new volume fails."""

    def __init__(self, real):
        self.real = real

    def __call__(self, *a, **k):
        return self.real(*a, **k)

    def mkfs(self, *a, **k):
        self.real.mkfs(*a, **k)
        rp2.fail_reads.update((PRIV // SECTOR, PRIV // SECTOR + 1))


class VfsProxy:
    def __init__(self):
        self.VfsLfs2 = LfsAfterMkfs(vfs.VfsLfs2)

    def __getattr__(self, name):
        return getattr(vfs, name)


blank_case("the new volume does not mount after the format")
zs.vfs = VfsProxy()
try:
    state, w, files, system = boot()
finally:
    zs.vfs = vfs
check(state[0] == zs.UNMOUNTED and "did not mount" in state[1] and files is None,
      "remount failure: unmounted, reason given (%r)" % (state,))
check(system == ["apps"], "remount failure: the public FAT still mounts (%r)" % (system,))
rp2.fail_reads.clear()
state, w, files, _ = boot()
check(state[0] == zs.MOUNTED and files == [], "remount failure cleared: the formatted volume mounts (%r)" % (state,))

case("an explicit format that fails after unmounting")
make_lfs(PRIV, zf.PRIVATE_BYTES, PROVISIONING)
check(zs.mount_boot(root="/probe", log=lambda s: None)[0] == zs.MOUNTED, "explicit format: volume mounted")
rp2.refuse["after"], rp2.refuse["count"] = 2, 100000
try:
    zs.format_private(zs.CONFIRM)
    check(False, "explicit format: the refused format raises")
except OSError:
    pass
check(zs.private_state()[0] == zs.UNMOUNTED and "/probe" not in [p for _f, p in vfs.mount()],
      "explicit format failed: state unmounted and nothing mounted (%r)" % (zs.private_state(),))
rp2.refuse["count"] = 0
try:
    again = zs.format_private(zs.CONFIRM)
except OSError as e:
    again = ("raised", repr(e))
check(again[0] == zs.FORMATTED and os.listdir("/probe") == [],
      "explicit format, second call: no double unmount, formats and mounts (%r)" % (again,))
vfs.umount("/probe")

if failures:
    print("%d of %d checks failed" % (len(failures), checks[0]))
    sys.exit(1)
print("%d checks" % checks[0])
print("boot_mount: ok")

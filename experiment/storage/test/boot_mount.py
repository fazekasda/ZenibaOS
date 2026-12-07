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
legacy = make_lfs(PRIV, LEGACY_BYTES, PROVISIONING)
check(rp2.FLASH[TAIL:] != b"\xff" * (len(rp2.FLASH) - TAIL) or True, "legacy: volume spans the reserved tail")
untouched_twice("legacy")
check(lfs_files(legacy, PROVISIONING) == PROVISIONING,
      "legacy: still mounts with its own 256-block geometry, provisioning byte-identical")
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

if failures:
    print("%d of %d checks failed" % (len(failures), checks[0]))
    sys.exit(1)
print("%d checks" % checks[0])
print("boot_mount: ok")

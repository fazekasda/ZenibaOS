# SPDX-License-Identifier: Apache-2.0
#
# Shared harness for the S03 host fixtures, run by the pinned MicroPython
# unix port with the real VFS, FAT and littlefs drivers:
#
#   micropython -X heapsize=96M <fixture>.py <dir with the S03 and S02
#       boot modules> <dir with fake rp2.py and generated _zeniba_flash.py>
#
# boot() models a power-on or soft reset: fresh module state, nothing
# mounted, then the exact _boot_fat.py the S03 image freezes. The fake
# rp2.Flash (experiment/storage/test/fake/rp2.py) holds flash from the
# public partition to the end of flash and counts every erase and program.
import hashlib
import os
import sys

import vfs

SRC, FAKES = sys.argv[1], sys.argv[2]
sys.path.insert(0, FAKES)
sys.path.insert(0, SRC)

import _zeniba_flash as zf  # noqa: E402
import rp2  # noqa: E402

with open(SRC + "/_boot_fat.py") as _f:
    BOOT = _f.read()
with open(SRC + "/main.py") as _f:
    MAIN = _f.read()

SECTOR = 4096
# Regions as offsets into rp2.FLASH.
PUBLIC = (0, zf.PUBLIC_BYTES)
PRIVATE = (zf.PRIVATE_OFFSET - zf.STORAGE_OFFSET, zf.PRIVATE_BYTES)
TAIL = (zf.STORAGE_BYTES, len(rp2.FLASH) - zf.STORAGE_BYTES)
LEGACY_BYTES = 1024 * 1024
MODULES = ("zeniba_storage", "zeniba_volumes", "zeniba_settings", "zeniba_recovery")
ENODEV = 19

failures = []
checks = [0]


def check(cond, msg):
    checks[0] += 1
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def finish(name):
    down()
    if failures:
        print("%d of %d checks failed" % (len(failures), checks[0]))
        sys.exit(1)
    print("%d checks" % checks[0])
    print(name + ": ok")


_ERASED = b"\xff" * SECTOR


def digest(region):
    """Equal for two contents of a region exactly when the bytes are equal.
    Hashes the address and content of each sector that is not erased: the
    partitions are mostly erased, and hashing all of it took more than half
    of the fixtures' time."""
    a, n = region
    mv = memoryview(rp2.FLASH)
    h = hashlib.sha256()
    for o in range(a, a + n, SECTOR):
        sector = mv[o:min(o + SECTOR, a + n)]
        if sector != _ERASED:
            h.update(b"%08x" % o)
            h.update(sector)
    return h.digest()


def digests():
    return (digest(PUBLIC), digest(PRIVATE), digest(TAIL))


def writes():
    return rp2.counts["erase"] + rp2.counts["program"]


def points():
    return [p for _fs, p in vfs.mount()]


def down():
    """Unmounts everything and gives the unix port its own root back."""
    for p in sorted(points(), key=len, reverse=True):
        vfs.umount(p)
    vfs.mount(vfs.VfsPosix(), "/")


class Boot:
    pass


last = [None]


def fresh():
    """Re-imports the boot modules, as a soft reset does on the badge."""
    for m in MODULES:
        if m in sys.modules:
            del sys.modules[m]
    b = Boot()
    b.zs = __import__("zeniba_storage")
    b.zv = __import__("zeniba_volumes")
    b.st = __import__("zeniba_settings")
    b.rc = __import__("zeniba_recovery")
    return b


def boot(prepare=None):
    """Runs the image's _boot_fat.py with nothing mounted. Leaves the
    volumes mounted as the badge would; call down() afterwards. prepare(b),
    if given, runs on the freshly imported modules before the boot, e.g. to
    patch in an interrupt. If the boot raises, the exception propagates and
    harness.last holds the modules."""
    down()
    b = fresh()
    last[0] = b
    if prepare is not None:
        prepare(b)
    for p in sorted(points(), key=len, reverse=True):
        vfs.umount(p)
    w0 = writes()
    exec(BOOT, {"__name__": "__main__"})
    b.writes = writes() - w0
    b.public = b.zv.public_state()
    b.private = b.zs.private_state()
    return b


def raw_files(dev_fs_type, offset, size, files, dirs=()):
    """Builds a volume outside the service, as a host or stock firmware
    would have written it."""
    bdev = rp2.Raw(offset, size)
    if dev_fs_type == "fat":
        vfs.VfsFat.mkfs(bdev)
        fs = vfs.VfsFat(bdev)
    else:
        vfs.VfsLfs2.mkfs(bdev, progsize=256)
        fs = vfs.VfsLfs2(bdev, progsize=256)
    vfs.mount(fs, "/make")

    def at(name):
        # Bytes names are written as they are (code page 437 on FAT).
        return (b"/make/" if isinstance(name, bytes) else "/make/") + name

    for d in dirs:
        os.mkdir(at(d))
    for name, data in files.items():
        with open(at(name), "wb") as f:
            f.write(data)
    vfs.umount("/make")
    return bdev


VENDOR_FILES = {
    "main.py": b"import launcher\n",
    "secrets.py": b'WIFI_SSID = "home"\nWIFI_PASSWORD = "hunter2"\n',
    "apps/clock/__init__.py": b"print('clock')\n" * 40,
    "apps/clock/icon.png": bytes(range(256)) * 20,
    "assets/font.af": b"\x01\x02\x03" * 3000,
}
VENDOR_DIRS = ("apps", "apps/clock", "assets")


def make_vendor_fat(files=None, dirs=None):
    raw_files("fat", PUBLIC[0], PUBLIC[1], VENDOR_FILES if files is None else files,
              VENDOR_DIRS if dirs is None else dirs)


def make_legacy_private():
    """A stock 3.1.1 LittleFS: 256 blocks over the private partition and the
    reserved tail."""
    return raw_files("lfs", PRIVATE[0], LEGACY_BYTES, {"zeniba-net.json": b'{"ssid": "bench"}'})


def read(path):
    with open(path, "rb") as f:
        return f.read()


def public_files(files):
    """Reads the given files through the mounted public volume."""
    out = {}
    for name in files:
        try:
            out[name] = read("/system/" + name)
        except OSError as e:
            out[name] = e
    return out


def errno_of(fn):
    try:
        fn()
    except OSError as e:
        return e.errno
    except Exception as e:  # noqa: BLE001
        return repr(e)
    return None


def fat_root_block():
    """The first block of the FAT root directory, from the boot sector."""
    bs = rp2.FLASH[PUBLIC[0]:PUBLIC[0] + 64]
    rsvd = bs[14] | bs[15] << 8
    nfats = bs[16]
    fatsz = bs[22] | bs[23] << 8
    return (PUBLIC[0] // SECTOR) + rsvd + nfats * fatsz


def make_private(files=None):
    """A private volume as S02 formats it, optionally with files."""
    return raw_files("lfs", PRIVATE[0], PRIVATE[1], files or {})


def private_names():
    """The private volume's own root entries, read through a second,
    read-only mount (listing "/" would also show the /system mount point)."""
    fs = vfs.VfsLfs2(rp2.Raw(PRIVATE[0], PRIVATE[1]), progsize=256)
    vfs.mount(fs, "/peek", readonly=True)
    try:
        return sorted(os.listdir("/peek"))
    finally:
        vfs.umount("/peek")


def flaky_public(reads):
    """The next `reads` reads of public blocks report -EIO."""
    rp2.flaky["reads"] = reads
    rp2.flaky["first"] = PUBLIC[0] // SECTOR
    rp2.flaky["last"] = (PUBLIC[0] + PUBLIC[1]) // SECTOR - 1


def case(name, private=True):
    """Starts a case on erased flash; private=True first gives it an empty
    private volume, so a boot has nothing to format there."""
    print("-- " + name)
    down()
    rp2.reset()
    if private:
        make_private()


def at_system(b):
    """What is mounted at /system: "fat" (the volume zeniba_volumes
    mounted), "placeholder", "none" (writes would reach the private volume)
    or "other"."""
    fs = None
    for f, p in vfs.mount():
        if p == "/system":
            fs = f
    if fs is None:
        return "none"
    if fs is b.zv._PLACEHOLDER:
        return "placeholder"
    if b.zv.public_available():
        return "fat"
    return "other"


def owner_names(path=b"/system"):
    """Every entry under a mounted directory tree, as bytes, with sizes."""
    out = []
    for entry in os.ilistdir(path):
        name, kind = entry[0], entry[1]
        full = path + b"/" + name
        if kind == 0x4000:
            out.append((full, "dir"))
            out.extend(owner_names(full))
        else:
            out.append((full, read(full)))
    return sorted(out)

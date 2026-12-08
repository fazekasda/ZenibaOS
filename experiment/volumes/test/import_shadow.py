# SPDX-License-Identifier: Apache-2.0
#
# S03 host fixture: firmware code is not shadowed by owner files. Run by a
# unix-port build of the pinned tree with the S03 boot modules and the fakes
# frozen in (build_frozen.sh), as the image freezes them:
#
#   <frozen micropython> -X heapsize=96M import_shadow.py <modules dir>
#
# The private volume holds same-name modules for every firmware module the
# boot, main.py and recovery import, and for the extensible built-ins they
# use. The boot runs as the rp2 port runs it: sys.path as mp_init() leaves it
# (["", ".frozen", "/lib"]), nothing mounted, the frozen _boot_fat.py, then
# main.py's code as pyexec runs the frozen main.py. None of the owner modules
# may run, the owner files must stay byte-identical, and an owner module
# with a name the firmware does not use must still import. A control on the
# same port shows the hazard is real: with the default path and the private
# volume mounted, a plain import picks the owner's file.
import hashlib
import os
import sys

import vfs

SRC = sys.argv[1]
with open(SRC + "/main.py") as _f:
    MAIN = _f.read()

sys.path[:] = [".frozen"]
import _zeniba_flash as zf  # noqa: E402
import rp2  # noqa: E402
import shadowlog  # noqa: E402

failures = []
checks = [0]


def check(cond, msg):
    checks[0] += 1
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


SECTOR = 4096
PRIVATE = (zf.PRIVATE_OFFSET - zf.STORAGE_OFFSET, zf.PRIVATE_BYTES)
FIRMWARE = ("zeniba_volumes", "zeniba_settings", "zeniba_recovery", "zeniba_storage", "zeniba_p08",
            "main", "boot", "_boot_fat")
BUILTINS = ("json", "os", "time", "struct", "errno", "io", "binascii", "hashlib", "random", "re",
            "select", "collections", "array", "heapq", "platform")
# Kept loaded by this script: the fake flash holds the simulated chip.
KEEP = ("rp2", "_zeniba_flash", "shadowlog", "sys", "vfs", "hashlib")
DEFAULT_PATH = ["", ".frozen", "/lib"]


def shadow(name):
    return ("import shadowlog\nshadowlog.hits.append(%r)\n" % name).encode()


def points():
    return [p for _fs, p in vfs.mount()]


def unmount_all():
    for p in sorted(points(), key=len, reverse=True):
        vfs.umount(p)


def make(kind, offset, size, files, dirs=()):
    bdev = rp2.Raw(offset, size)
    if kind == "fat":
        vfs.VfsFat.mkfs(bdev)
        fs = vfs.VfsFat(bdev)
    else:
        vfs.VfsLfs2.mkfs(bdev, progsize=256)
        fs = vfs.VfsLfs2(bdev, progsize=256)
    vfs.mount(fs, "/make")
    for d in dirs:
        os.mkdir("/make/" + d)
    for name, data in files.items():
        with open("/make/" + name, "wb") as f:
            f.write(data)
    vfs.umount("/make")


def owner_files():
    files = {}
    for name in FIRMWARE + BUILTINS:
        files[name + ".py"] = shadow(name)
        files["lib/" + name + ".py"] = shadow("lib/" + name)
    files["ownerlib.py"] = b"VALUE = 'owner module'\n"
    return files


def priv_digest():
    a, n = PRIVATE
    return hashlib.sha256(rp2.FLASH[a:a + n]).digest()


def soft_reset():
    """What mp_init() leaves: no modules beyond those the script needs,
    nothing mounted, the default search path."""
    for m in list(sys.modules):
        if m not in KEEP:
            del sys.modules[m]
    unmount_all()
    sys.path[:] = DEFAULT_PATH


def boot_and_main():
    """The frozen _boot_fat.py, then main.py as pyexec runs the frozen copy.
    Returns the exception either raised, if any."""
    soft_reset()
    try:
        __import__("_boot_fat")
        del sys.modules["_boot_fat"]
        exec(MAIN, {"__name__": "__main__"})
    except Exception as e:  # noqa: BLE001
        return e
    return None


def setup(public_ok=True):
    unmount_all()
    vfs.mount(vfs.VfsPosix(), "/")
    rp2.reset()
    files = owner_files()
    if public_ok:
        make("fat", 0, zf.PUBLIC_BYTES, {"secrets.py": b"WIFI_SSID = 'x'\n"}, ("apps", "assets"))
    make("lfs", PRIVATE[0], PRIVATE[1], files, ("lib",))
    return files


# ---- the boot path resolves only firmware code ----
print("-- owner modules on the private volume, healthy public volume")
files = setup()
del shadowlog.hits[:]
d0 = priv_digest()
err = boot_and_main()
check(err is None, "boot and main.py ran (%r)" % (err,))
check(shadowlog.hits == [], "no owner module ran (%r)" % (shadowlog.hits,))
check(sys.path[0] == ".frozen", "the boot put .frozen first in sys.path (%r)" % (sys.path,))
p08 = sys.modules.get("zeniba_p08")
check(p08 is not None and getattr(p08, "ran", [0])[0] == 1, "main.py ran the frozen app path")
for name in ("zeniba_volumes", "zeniba_settings", "zeniba_recovery", "zeniba_storage", "zeniba_p08"):
    mod = sys.modules.get(name)
    where = getattr(mod, "__file__", "?") if mod else None
    check(mod is not None and not where.startswith("/"), "%s is the frozen module (%s)" % (name, where))
for name in ("json", "os"):
    mod = sys.modules.get(name)
    check(mod is not None and not hasattr(mod, "__file__"), "%s is the built-in module" % name)
zv = sys.modules["zeniba_volumes"]
check(zv.public_available() and zv.private_available(), "both volumes mounted")
check(priv_digest() == d0, "the owner files on the private volume are byte-identical")
listed = sorted(n for n in os.listdir("/") if n != "system")
expected = sorted([n for n in files if "/" not in n] + ["lib"])
check(listed == expected, "every owner file is still listed on / (%r)" % ([n for n in listed if n not in expected]
                                                                     + [n for n in expected if n not in listed],))
# Later imports, as the real P08 gate and apps make them after the boot.
for name in BUILTINS + ("zeniba_volumes", "zeniba_settings", "zeniba_recovery", "zeniba_storage"):
    try:
        __import__(name)
    except ImportError:
        pass
check(shadowlog.hits == [], "imports after the boot still find firmware code (%r)" % (shadowlog.hits,))
import ownerlib  # noqa: E402
check(ownerlib.VALUE == "owner module", "an owner module with its own name still imports from /")

print("-- the same with a corrupt public volume: recovery")
setup(public_ok=False)
del shadowlog.hits[:]
for i in range(0, 4 * SECTOR, 7):
    rp2.FLASH[i] = 0xA5
d0 = priv_digest()
err = boot_and_main()
zv = sys.modules["zeniba_volumes"]
check(err is None and zv.needs_recovery(), "recovery path ran (%r, %r)" % (err, zv.public_state()))
check(shadowlog.hits == [], "no owner module ran on the recovery path (%r)" % (shadowlog.hits,))
check("zeniba_recovery" in sys.modules and not sys.modules["zeniba_recovery"].__file__.startswith("/"),
      "the recovery module is the frozen one")
check(priv_digest() == d0, "recovery left the owner files byte-identical")

print("-- a second soft reset")
del shadowlog.hits[:]
err = boot_and_main()
check(err is None and shadowlog.hits == [], "soft reset: still no owner module (%r)" % (shadowlog.hits,))

# ---- control: the hazard on the pinned resolution ----
print("-- control: default path with the private volume mounted")
setup()
del shadowlog.hits[:]
soft_reset()
fs = vfs.VfsLfs2(rp2.Flash(start=PRIVATE[0], len=PRIVATE[1]), progsize=256)
vfs.mount(fs, "/")
try:
    __import__("zeniba_settings")
except Exception:  # noqa: BLE001
    pass
try:
    __import__("json")
except Exception:  # noqa: BLE001
    pass
check("zeniba_settings" in shadowlog.hits and "json" in shadowlog.hits,
      "control: without the boot's ordering an owner file shadows a frozen module and json (%r)"
      % (shadowlog.hits,))
unmount_all()
vfs.mount(vfs.VfsPosix(), "/")

if failures:
    print("%d of %d checks failed" % (len(failures), checks[0]))
    sys.exit(1)
print("%d checks" % checks[0])
print("import_shadow: ok")

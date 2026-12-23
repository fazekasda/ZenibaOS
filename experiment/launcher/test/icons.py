# SPDX-License-Identifier: Apache-2.0
#
# GH01 fixture: zeniba_icons on the pinned unix port, against real packages
# on the public FAT volume, discovered by zeniba_packages.
#
#   micropython -X heapsize=96M icons.py <src> <fakes> <volumes test dir>
#
# <src> holds what the U01 image freezes, zeniba_icons.py among it, and
# <src>/apps a copy of the repository's apps/, installed here as a wearer
# installs them: the whole folder. Prints "icons: ok".
import os
import sys

import shellkit
from shellkit import boot, check, h, volume  # noqa: F401
import rp2  # noqa: E402

SRC = sys.argv[1]
APPS = ("citizen", "clock", "ctf", "minutely")
H = b"ZICN\x01\x18\x18\x04"
BODY = 288
# Each boot imports it with the frozen modules, while the host files are mounted.
shellkit.EXTRA = shellkit.EXTRA + ("zeniba_icons",)


def slurp(path):
    with open(path, "rb") as f:
        return f.read()


def tree(base, prefix):
    out = {}
    for entry in os.ilistdir(base):
        name, kind = entry[0], entry[1]
        if kind == 0x4000:
            out.update(tree(base + "/" + name, prefix + name + "/"))
        else:
            out[prefix + name] = slurp(base + "/" + name)
    return out


def installed():
    out = {}
    for app in APPS:
        out.update(tree(SRC + "/apps/" + app, "apps/%s/" % app))
    return out


def pixels(data):
    out = []
    for b in data:
        out.append(b >> 4)
        out.append(b & 15)
    return out


class Screen:
    def __init__(self):
        self.calls = []

    def fill(self, x, y, w, h_, color):
        self.calls.append((x, y, w, h_, color))


def raster(icons, icon, x=0, y=0):
    """The 24 x 24 colours draw() put down, None where it drew nothing, and
    whether every rectangle stayed inside the cell."""
    sh = Screen()
    icons.draw(sh, icon, x, y)
    grid = [None] * 576
    inside = True
    for cx, cy, w, hh, color in sh.calls:
        for j in range(cy - y, cy - y + hh):
            for i in range(cx - x, cx - x + w):
                if 0 <= i < 24 and 0 <= j < 24:
                    grid[j * 24 + i] = color
                else:
                    inside = False
    return grid, inside


def expected(icons, data):
    return [icons.PALETTE[c] if c else None for c in pixels(data)]


def modules():
    import zeniba_icons
    import zeniba_packages

    return zeniba_icons, zeniba_packages


def safe(fn):
    """fn(), or the exception it raised, so a check reports it."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        return e


print("-- install: the whole app folder carries its icon")
FILES = installed()
for app in APPS:
    check("apps/%s/assets/icon.bin" % app in FILES, "install: apps/%s ships assets/icon.bin" % app)
FILES["apps/solo/main.py"] = FILES["apps/clock/main.py"]  # the old single-file Clock install
FILES["apps/wk/app.json"] = b'{"worker": "w.py"}'
FILES["apps/wk/w.py"] = b""
FILES["apps/both/app.json"] = b'{"worker": "w.py"}'
FILES["apps/both/w.py"] = b""
FILES["apps/both/main.py"] = b""
FILES["apps/broken/app.json"] = b"{nope"
FILES["apps/broken/assets/icon.bin"] = H + bytes(BODY)
RED = H + b"\x77" * BODY
BAD = (
    ("short", H + bytes(BODY - 1)),
    ("long", H + b"\x22" * (BODY + 1)),
    ("huge", H + b"\x22" * 200000),
    ("empty", b""),
    ("magic", b"XICN\x01\x18\x18\x04" + b"\x22" * BODY),
    ("version", b"ZICN\x02\x18\x18\x04" + b"\x22" * BODY),
    ("width", b"ZICN\x01\x20\x18\x04" + b"\x22" * BODY),
    ("height", b"ZICN\x01\x18\x20\x04" + b"\x22" * BODY),
    ("depth", b"ZICN\x01\x18\x18\x08" + b"\x22" * BODY),
)
for name, data in BAD:
    FILES["apps/%s/main.py" % name] = b""
    FILES["apps/%s/assets/icon.bin" % name] = data
FILES["apps/isdir/main.py"] = b""
FILES["apps/isdir/assets/icon.bin/x"] = b"x"
FILES["apps/plain/main.py"] = b""
FILES["apps/plain/assets"] = b"not a folder"
FILES["apps/red/main.py"] = b""
FILES["apps/red/assets/icon.bin"] = RED
volume(FILES)
boot()
icons, zp = modules()
cat = zp.scan()


def pkg(name):
    return cat.get(name)


print("-- package art")
check(safe(lambda: icons.decode(H + bytes(BODY - 1))) is None and safe(lambda: icons.decode(H + bytes(BODY + 1))) is None
      and icons.decode(H + bytes(BODY)) is not None, "decode: only the exact length is an icon")
check(icons.FILE == "assets/icon.bin" and icons.FILE_BYTES == 296 and icons.HEADER == H, "format: names and sizes")
for app in APPS:
    p = pkg(app)
    data = FILES["apps/%s/assets/icon.bin" % app]
    icon = icons.package(p)
    check(p.status() == "ok" and icon.source == "package", "package art: %s uses its own icon" % app)
    grid, inside = raster(icons, icon, 16, 20)
    check(inside and grid == expected(icons, data[8:]), "package art: %s is drawn pixel for pixel" % app)
grid, inside = raster(icons, icons.package(pkg("red")), 0, 0)
check(inside and grid == [icons.PALETTE[7]] * 576, "package art: a full icon covers the cell and no more")

print("-- fallbacks")


def same(a, b):
    return a.runs == b.runs and a.source == b.source


for name, kind in (("solo", "foreground"), ("wk", "worker"), ("both", "combined")):
    p = pkg(name)
    icon = safe(lambda: icons.package(p))
    check(p.status() == "ok" and p.kind() == kind and isinstance(icon, icons.Icon) and same(icon, icons.generic(kind)),
          "fallback: %s has the generic %s icon and stays usable" % (name, kind))
for name, _data in BAD + (("isdir", b""), ("plain", b"")):
    p = pkg(name)
    check(safe(lambda: icons.load(p)) is None, "bad file: %s is not loaded" % name)
    got = safe(lambda: icons.package(p))
    check(isinstance(got, icons.Icon) and same(got, icons.generic("foreground")) and p.status() == "ok",
          "bad file: %s falls back and the package stays usable" % name)
reads = rp2.counts["read"]
icons.load(pkg("huge"))
check(rp2.counts["read"] - reads <= 12, "bounded: an oversized file is refused without reading it")
check(icons.load(pkg("broken")) is None and pkg("broken").status() == "invalid"
      and same(icons.package(pkg("broken")), icons.generic("foreground")),
      "fallback: an unusable package gets a generic icon and load() reads nothing of it")
check(icons.load(None) is None and same(icons.package(None), icons.generic(None)), "fallback: no package at all")
check(len({icons.generic(k).runs for k in icons.KINDS}) == 3 and same(icons.generic("x"), icons.generic("foreground")),
      "fallback: three kinds differ and an unknown one is a foreground app")

print("-- firmware art")
orders = sorted(icons.SYSTEM)
check(orders == [100, 200, 220, 300, 310, 900, 910], "system: the seven rows")
seen = [icons.system(n) for n in orders]
check(len({i.runs for i in seen}) == 7 and all(i.source == "frozen" for i in seen), "system: seven different icons")
got = safe(lambda: icons.system(5))
check(isinstance(got, icons.Icon) and same(got, icons.generic("foreground")), "system: an unknown row is the generic icon")
for icon in seen + [icons.generic(k) for k in icons.KINDS] + [icons.warning()]:
    grid, inside = raster(icons, icon, 40, 40)
    check(inside and any(c is not None for c in grid), "system: art stays in its cell")
grid, _ = raster(icons, icons.warning())
check(all(c is None for i, c in enumerate(grid) if i % 24 < 13 or i // 24 < 13),
      "warning: a corner mark that leaves the art visible")

print("-- errors")
ok = pkg("red")
real = zp.read_asset_into


def boom(exc):
    def raiser(*a):
        raise exc

    return raiser


for label, exc in (("I/O error", OSError(5)), ("no memory", MemoryError()), ("odd error", RuntimeError("x"))):
    zp.read_asset_into = boom(exc)
    check(icons.load(ok) is None and same(icons.package(ok), icons.generic("foreground")),
          "read error: %s falls back" % label)
zp.read_asset_into = boom(KeyboardInterrupt())
try:
    icons.load(ok)
    caught = False
except KeyboardInterrupt:
    caught = True
check(caught, "read error: an interrupt propagates")
zp.read_asset_into = real

writes = h.writes()
rp2.fail_reads.update(range(0, 4096))
check(icons.load(ok) is None and same(icons.package(ok), icons.generic("foreground")),
      "read error: an unreadable volume falls back")
rp2.fail_reads.clear()
check(h.writes() == writes, "read only: nothing was written")

print("-- removal during a rescan")
held = icons.package(ok)
os.remove("/system/apps/red/assets/icon.bin")
check(icons.load(ok) is None and same(icons.package(ok), icons.generic("foreground")),
      "removal: a deleted icon falls back")
check(held.source == "package" and raster(icons, held)[0] == [icons.PALETTE[7]] * 576,
      "removal: a loaded icon draws without the file")
os.remove("/system/apps/red/main.py")
os.rmdir("/system/apps/red/assets")
os.rmdir("/system/apps/red")
check(icons.load(ok) is None, "removal: a deleted package falls back")
h.down()
check(raster(icons, held)[0] == [icons.PALETTE[7]] * 576 and icons.system(100).runs,
      "removal: drawing and firmware art need no volume")
check(icons.load(pkg("clock")) is None, "removal: without the volume nothing loads")

h.finish("icons")

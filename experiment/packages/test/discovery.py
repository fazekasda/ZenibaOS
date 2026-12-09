# SPDX-License-Identifier: Apache-2.0
#
# S04 host fixture: package discovery, assets and loader launches on the
# pinned unix port's FAT, littlefs and VFS, with every import routed through
# the P05 loader (firmware/runtime/zeniba_loader.c) as on the badge.
#
#   micropython -X heapsize=96M discovery.py <src> <fakes> <s03 test dir>
#
# <src> holds the S03 boot modules, zeniba_storage and zeniba_packages, as
# the S04 image freezes them. <fakes> holds the S02 fake rp2.Flash and the
# generated _zeniba_flash. The S03 harness boots the exact _boot_fat.py, so
# discovery runs on the public volume S03 mounted. Prints "discovery: ok".
import os
import sys

sys.path.insert(0, sys.argv[3])
import s03_harness as h  # noqa: E402
import _zltest as zl  # noqa: E402
import rp2  # noqa: E402

check = h.check

FG, WK = 0, 1  # loader slots: foreground, worker
LONG = "n" * 51  # the longest folder name the loader's 64-byte root takes
TOO_LONG = "n" * 52
CAFE = b"caf\x82"  # "café" as a host writes it and the pinned FatFs returns it


def src(who):
    return ("WHO = %r\ndef start(ctx):\n    return WHO\n" % who).encode()


def manifest(text):
    return text.encode() if isinstance(text, str) else text


ICON = bytes(range(256)) * 4
FILES = {
    # A lone main.py: a foreground app.
    "apps/clock/main.py": src("clock/main"),
    "apps/clock/digits.bin": b"0123456789",
    # Worker only, folder name in mixed case.
    "apps/Weather/app.json": manifest('{"worker": "worker.py", "service": "weather"}'),
    "apps/Weather/worker.py": src("Weather/worker"),
    # Both programs, a label, a service and two display layouts.
    "apps/dash/app.json": manifest(
        '{"v": 1, "name": "Dashboard", "foreground": "ui.py", "worker": "bg.py", "service": "dash.feed",'
        ' "display": [{"width": 296, "height": 128, "format": "mono1"},'
        ' {"width": 160, "height": 120, "format": "rgb565"}]}'),
    "apps/dash/ui.py": src("dash/ui"),
    "apps/dash/bg.py": src("dash/bg"),
    "apps/dash/assets/icon.bin": ICON,
    "apps/dash/assets/exact.bin": b"\xa5" * 65536,
    "apps/dash/assets/over.bin": b"\x5a" * 65537,
    "apps/dash/assets/grow.bin": bytes(range(256)) * 274,  # 70,144 bytes
    "apps/dash/assets/small.bin": b"\x33" * 2000,
    "apps/dash/tiny.bin": b"0123456789",
    "assets/tiny.bin": b"9876543210",
    # 8.3 names in upper case, as some hosts store them.
    "apps/LOUD/MAIN.PY": src("LOUD/MAIN"),
    # A UTF-8 byte-order mark, as Notepad writes it.
    "apps/bom/app.json": b"\xef\xbb\xbf" + manifest('{"worker": "w.py"}'),
    "apps/bom/w.py": src("bom/w"),
    # The longest name that fits.
    "apps/" + LONG + "/main.py": src("long/main"),
    # Malformed packages.
    "apps/badjson/app.json": b"{not json",
    "apps/badjson/main.py": src("badjson"),
    "apps/escape/app.json": manifest('{"foreground": "../clock/main.py"}'),
    "apps/abs/app.json": manifest('{"foreground": "/system/apps/clock/main.py"}'),
    "apps/sub/app.json": manifest('{"foreground": "lib/main.py"}'),
    "apps/sub/lib/main.py": src("sub"),
    "apps/backslash/app.json": manifest('{"worker": "..\\\\clock\\\\main.py"}'),
    "apps/notpy/app.json": manifest('{"foreground": "main.txt"}'),
    "apps/notpy/main.txt": b"x",
    "apps/big/app.json": b'{"worker": "w.py"}' + b" " * 200000,
    "apps/big/w.py": src("big"),
    "apps/edge/app.json": b'{"worker": "w.py"}' + b" " * (1024 - 18),
    "apps/edge/w.py": src("edge"),
    "apps/over/app.json": b'{"worker": "w.py"}' + b" " * (1025 - 18),
    "apps/over/w.py": src("over"),
    "apps/deep/app.json": manifest('{"display": ' + "[" * 400 + "]" * 400 + "}"),
    "apps/deep/main.py": src("deep"),
    "apps/v2/app.json": manifest('{"v": 2}'),
    "apps/v2/main.py": src("v2"),
    "apps/vtrue/app.json": manifest('{"v": true}'),
    "apps/vtrue/main.py": src("vtrue"),
    "apps/typo/app.json": manifest('{"foregound": "main.py"}'),
    "apps/typo/main.py": src("typo"),
    "apps/svcbad/app.json": manifest('{"worker": "w.py", "service": "Bad Name"}'),
    "apps/svcbad/w.py": src("svcbad"),
    "apps/svcnow/app.json": manifest('{"service": "lonely"}'),
    "apps/svcnow/main.py": src("svcnow"),
    "apps/notutf8/app.json": b'{"name": "caf\xe9"}',
    "apps/notutf8/main.py": src("notutf8"),
    "apps/nullfg/app.json": manifest('{"foreground": null}'),
    "apps/nullfg/main.py": src("nullfg"),
    "apps/badlayout/app.json": manifest('{"display": {"width": "160", "height": 120, "format": "rgb565"}}'),
    "apps/badlayout/main.py": src("badlayout"),
    # Well formed, but this badge lacks what they need.
    "apps/eink/app.json": manifest('{"display": {"width": 296, "height": 128, "format": "mono1"}}'),
    "apps/eink/main.py": src("eink"),
    "apps/touch/app.json": manifest('{"display": {"width": 160, "height": 120, "format": "rgb565", "touch": true}}'),
    "apps/touch/main.py": src("touch"),
    "apps/huge/main.py": b"#" * 65537,
    "apps/" + TOO_LONG + "/main.py": src("too long"),
    "apps/" + "x" * 51 + "/app.json": b"{}",
    # A worker that is missing next to a good foreground.
    "apps/halfbad/app.json": manifest('{"worker": "gone.py"}'),
    "apps/halfbad/main.py": src("halfbad/main"),
    # A display layout this firmware matches, with the worker unaffected by it.
    "apps/eboth/app.json": manifest('{"worker": "w.py", "display": {"width": 8, "height": 8, "format": "led"}}'),
    "apps/eboth/main.py": src("eboth/main"),
    "apps/eboth/w.py": src("eboth/w"),
    # A stock Badgeware app: no main.py, no manifest.
    "apps/stock/__init__.py": b"print('stock')\n",
    "apps/manifestdir/main.py": src("manifestdir"),
    "apps/manifestdir/app.json/x": b"",
    "apps/dirmain/main.py/x": b"",
    # Not packages.
    "apps/readme.txt": b"owner notes\n",
    "apps/._clock": b"\x00\x05\x16\x07",
    "apps/.Trashes/x": b"",
    "assets/font.bin": b"\x01\x02\x03" * 100,
    "assets/Big.BIN": b"\x00" * 70000,
    "secrets.py": b'WIFI_SSID = "home"\n',
}
DIRS = ["apps", "assets"]
for _name in FILES:
    _parts = _name.split("/")[:-1]
    for _i in range(1, len(_parts) + 1):
        _d = "/".join(_parts[:_i])
        if _d not in DIRS:
            DIRS.append(_d)
# Code page 437 names, written as bytes so FatFs stores them as a host does.
BYTES_FILES = {
    b"apps/" + CAFE + b"/main.py": src("cafe"),
    b"apps/" + CAFE + b"/r\x82sum\x82.bin": b"owner",
}
BYTES_DIRS = [b"apps/" + CAFE]

# id -> (status, kind, foreground entry, worker entry, reason fragment)
EXPECT = {
    "clock": ("ok", "foreground", "main.py", None, ""),
    "Weather": ("ok", "worker", None, "worker.py", ""),
    "dash": ("ok", "combined", "ui.py", "bg.py", ""),
    "LOUD": ("ok", "foreground", "main.py", None, ""),
    "bom": ("ok", "worker", None, "w.py", ""),
    LONG: ("ok", "foreground", "main.py", None, ""),
    "edge": ("ok", "worker", None, "w.py", ""),
    "badjson": ("invalid", None, None, None, "not valid JSON"),
    "escape": ("invalid", None, None, None, "not a file directly in the package folder"),
    "abs": ("invalid", None, None, None, "not a file directly in the package folder"),
    "sub": ("invalid", None, None, None, "not a file directly in the package folder"),
    "backslash": ("invalid", None, None, None, "not a file directly in the package folder"),
    "notpy": ("invalid", None, None, None, "identifier followed by .py"),
    "big": ("invalid", None, None, None, "larger than 1024 bytes"),
    "over": ("invalid", None, None, None, "larger than 1024 bytes"),
    "deep": ("invalid", None, None, None, "layout must be an object"),
    "v2": ("invalid", None, None, None, "version 2"),
    "vtrue": ("invalid", None, None, None, "version True"),
    "typo": ("invalid", None, None, None, "unknown field 'foregound'"),
    "svcbad": ("invalid", None, None, None, "service 'Bad Name'"),
    "svcnow": ("invalid", None, None, None, "needs a worker entry"),
    "notutf8": ("invalid", None, None, None, "not UTF-8"),
    "nullfg": ("invalid", None, None, None, "declares no entry"),
    "badlayout": ("invalid", None, None, None, "display width"),
    "stock": ("invalid", None, None, None, "no main.py or app.json"),
    "manifestdir": ("invalid", None, None, None, "app.json is a folder"),
    "x" * 51: ("invalid", None, None, None, "declares no entry"),
    "dirmain": ("invalid", "foreground", "main.py", None, "is a folder"),
    "eink": ("incompatible", "foreground", "main.py", None, "needs a 296x128 mono1 display; this badge has 160x120 rgb565"),
    "touch": ("incompatible", "foreground", "main.py", None, "160x120 rgb565 with touch"),
    "huge": ("incompatible", "foreground", "main.py", None, "has 65537 bytes; the loader reads at most 65536"),
    TOO_LONG: ("incompatible", None, None, None, "at most 51 fit the loader"),
    "halfbad": ("partial", "combined", "main.py", "gone.py", "worker entry gone.py is missing"),
    "eboth": ("partial", "combined", "main.py", "w.py", "needs a 8x8 led display"),
}
FOREGROUND = sorted(["clock", "dash", "LOUD", LONG, "halfbad"])
WORKERS = sorted(["Weather", "dash", "bom", "edge", "eboth"])


def make_volume():
    h.raw_files("fat", h.PUBLIC[0], h.PUBLIC[1], FILES, DIRS)
    # Add the code page 437 entries through a second mount, as bytes.
    import vfs
    fs = vfs.VfsFat(rp2.Raw(h.PUBLIC[0], h.PUBLIC[1]))
    vfs.mount(fs, "/make")
    for d in BYTES_DIRS:
        os.mkdir(b"/make/" + d)
    for name, data in BYTES_FILES.items():
        with open(b"/make/" + name, "wb") as f:
            f.write(data)
    vfs.umount("/make")


def load():
    """Boots, then imports zeniba_packages against the fresh S03 modules."""
    def prepare(b):
        # While the host root is still mounted, as the boot modules are.
        if "zeniba_packages" in sys.modules:
            del sys.modules["zeniba_packages"]
        b.zp = __import__("zeniba_packages")

    return h.boot(prepare)


def raises(exc, fn, *args):
    try:
        fn(*args)
    except exc as e:
        return e
    except Exception as e:  # noqa: BLE001
        return "unexpected %r" % (e,)
    return None


def errno_of(fn, *args):
    try:
        fn(*args)
    except OSError as e:
        return e.errno
    except Exception as e:  # noqa: BLE001
        return repr(e)
    return None


def reads():
    return rp2.counts["read"]


def by_id(cat):
    return dict((p.id, p) for p in cat.packages if p.id is not None)


# ---------------------------------------------------------------------------
h.case("mixed volume: every kind of package together")
make_volume()
b = load()
zp = b.zp
check(b.public[0] == "mounted" and b.zv.layout_ok(), "S03 mounted the public volume with its layout")
before = h.owner_names()
w0 = h.writes()
cat = zp.scan()
check(cat.state == "scanned" and cat.reason == "", "scan state %r %r" % (cat.state, cat.reason))
pk = by_id(cat)
check(sorted(pk) == sorted(EXPECT), "every package folder is in the catalog (extra %r, missing %r)"
      % (sorted(set(pk) - set(EXPECT)), sorted(set(EXPECT) - set(pk))))
for name, (status, kind, fg, wk, why) in sorted(EXPECT.items()):
    p = pk.get(name)
    if p is None:
        check(False, "%s is in the catalog" % name)
        continue
    got = (p.status(), p.kind(), p.foreground, p.worker)
    check(got == (status, kind, fg, wk), "%s: status/kind/entries %r, expected %r" % (name[:12], got, (status, kind, fg, wk)))
    r = p.reason()
    check((why in r) if why else r == "", "%s: reason %r contains %r" % (name[:12], r, why))
    check(p.root == (None if name == TOO_LONG else "/system/apps/" + name), "%s: root %r" % (name[:12], p.root))
check(sorted(p.id for p in cat.foreground()) == FOREGROUND, "foreground choices %r" % sorted(p.id for p in cat.foreground()))
check(sorted(p.id for p in cat.workers()) == WORKERS, "worker choices %r" % sorted(p.id for p in cat.workers()))
cafe = [p for p in cat.packages if p.name == CAFE]
check(len(cafe) == 1 and cafe[0].id is None and cafe[0].root is None and cafe[0].label == "café"
      and cafe[0].status() == "incompatible" and "not UTF-8" in cafe[0].reason() and "café" in cafe[0].reason(),
      "code page 437 folder: kept as bytes, labelled 'café', incompatible with a rename hint (%r)"
      % ([(p.label, p.status(), p.reason()) for p in cafe],))
skipped = dict(cat.skipped)
check(skipped == {b"readme.txt": "not a folder", b"._clock": "hidden", b".Trashes": "hidden"},
      "non-packages skipped with reasons: %r" % (cat.skipped,))
check(pk["dash"].label == "Dashboard" and pk["dash"].service == "dash.feed" and pk["Weather"].service == "weather"
      and pk["clock"].label == "clock" and pk["dash"].manifest and not pk["clock"].manifest,
      "labels, manifests and service names")
check(pk["dash"].display == [{"width": 296, "height": 128, "format": "mono1"},
                             {"width": 160, "height": 120, "format": "rgb565"}] and pk["clock"].display is None,
      "declared display layouts kept for U01")
check(pk["Weather"].launch("worker") == ("/system/apps/Weather", "worker.py")
      and pk["dash"].launch("foreground") == ("/system/apps/dash", "ui.py")
      and pk["dash"].launch("worker") == ("/system/apps/dash", "bg.py")
      and pk["LOUD"].launch("foreground") == ("/system/apps/LOUD", "main.py"),
      "launch() gives the loader's (root, entry)")
e = raises(ValueError, pk["eink"].launch, "foreground")
check(isinstance(e, ValueError) and "296x128" in str(e), "launch() refuses an incompatible role with its reason: %r" % (e,))
e = raises(ValueError, pk["clock"].launch, "worker")
check(isinstance(e, ValueError) and "no worker entry" in str(e), "launch() refuses an undeclared role: %r" % (e,))
check(pk["halfbad"].can_foreground() and not pk["halfbad"].can_worker()
      and pk["halfbad"].reason("foreground") == "" and "gone.py" in pk["halfbad"].reason("worker"),
      "partial package: the good role stays launchable")
check(pk["eboth"].can_worker() and not pk["eboth"].can_foreground(), "a display requirement limits the foreground only")
check(cat.get("CLOCK") is pk["clock"] and cat.get(b"weather") is pk["Weather"] and cat.get("nothere") is None,
      "Catalog.get matches names as FAT does")
check(h.writes() == w0, "scan wrote nothing (%d writes)" % (h.writes() - w0))
check(h.owner_names() == before, "every owner file and name is byte-identical after the scan")
check([n for n, _k in before if CAFE in n] == [b"/system/apps/caf\x82", b"/system/apps/caf\x82/main.py",
                                              b"/system/apps/caf\x82/r\x82sum\x82.bin"],
      "code page 437 names are stored and kept as bytes")

# ---- find(): U01's checked lookup of a boot selection ----
for name in ("clock", "Clock", "CLOCK"):
    p = zp.find(name)
    check(p.name == b"clock" and p.id == "clock" and p.status() == "ok" and p.launch("foreground")[0] == "/system/apps/clock",
          "find(%r) resolves the stored folder 'clock'" % name)
p = zp.find("weather")
check(p.id == "Weather" and p.can_worker() and p.launch("worker") == ("/system/apps/Weather", "worker.py"),
      "find('weather') resolves the mixed-case folder 'Weather'")
p = zp.find("loud")
check(p.id == "LOUD" and p.launch("foreground") == ("/system/apps/LOUD", "main.py"), "find('loud') resolves 'LOUD'")
for name, kind in (("nothere", "missing"), ("../clock", "invalid"), (None, "invalid"), ("", "invalid"),
                   ("eink", "incompatible"), ("badjson", "invalid"), (TOO_LONG, "incompatible")):
    p = zp.find(name)
    check(p.status() == kind and p.reason() != "" and not p.can_foreground() and not p.can_worker(),
          "find(%r): %s (%s)" % (name if name is None else name[:12], p.status(), p.reason()))
check(zp.find("café").status() == "missing", "find('café'): the UTF-8 spelling is not the code page 437 folder")
r0 = reads()
p = zp.find("big")
check(p.status() == "invalid" and reads() - r0 < 40,
      "a 200 KB app.json is refused from its size, without reading it (%d block reads)" % (reads() - r0))
check(h.writes() == w0 and h.owner_names() == before, "find() wrote nothing")

# ---- assets ----
dash = pk["dash"]
check(zp.read_asset(dash, "assets/icon.bin") == ICON, "read_asset returns the package file")
check(zp.read_asset(dash, "ASSETS/ICON.BIN") == ICON, "asset names are matched as FAT matches them")
check(zp.read_asset(dash, "assets/exact.bin") == b"\xa5" * 65536, "an asset of exactly 64 KiB is read")
r0 = reads()
check(errno_of(zp.read_asset, dash, "assets/over.bin") == 27 and reads() - r0 < 8,
      "an asset over 64 KiB is refused with EFBIG from its size (%d block reads)" % (reads() - r0))
check(errno_of(zp.read_asset, dash, "assets/icon.bin", 1023) == 27, "a caller's smaller limit is enforced")
check(zp.read_asset(dash, "assets/icon.bin", 1024) == ICON, "a limit equal to the size is accepted")
check(isinstance(raises(ValueError, zp.read_asset, dash, "x", 65537), ValueError), "a limit above 64 KiB is refused")
check(errno_of(zp.read_asset, dash, "missing.bin") == 2, "a missing asset is ENOENT")
check(errno_of(zp.read_asset, dash, "assets") == 21, "a folder is EISDIR")
buf = bytearray(2048)
check(zp.read_asset_into(dash, "assets/icon.bin", buf) == 1024 and buf[:1024] == ICON,
      "read_asset_into fills a preallocated buffer")
check(errno_of(zp.read_asset_into, dash, "assets/icon.bin", bytearray(1023)) == 27, "read_asset_into refuses a file larger than the buffer")
check(zp.read_asset_into(dash, "assets/icon.bin", bytearray(1024)) == 1024, "read_asset_into with a buffer of exactly the size")
check(zp.read_shared("font.bin") == b"\x01\x02\x03" * 100 and zp.read_shared("FONT.BIN") == b"\x01\x02\x03" * 100,
      "read_shared reads /system/assets in any case")
check(errno_of(zp.read_shared, "big.bin") == 27 and errno_of(zp.read_shared_into, "big.bin", bytearray(80000)) == 27,
      "shared assets over 64 KiB are refused")
r0 = reads()
bad = ("../clock/main.py", "/system/apps/clock/main.py", "a//b", "./x", "a\\b", "", "x\0y", "assets/../../clock/main.py",
       "a" * 97, "a/" * 49 + "b", None, b"assets/icon.bin")
for rel in bad:
    e = raises(ValueError, zp.read_asset, dash, rel)
    check(isinstance(e, ValueError), "escaping or malformed asset path %r refused: %r" % (rel if not isinstance(rel, str) else rel[:20], e))
    e = raises(ValueError, zp.read_shared, rel)
    check(isinstance(e, ValueError), "escaping or malformed shared path %r refused" % (rel if not isinstance(rel, str) else rel[:20],))
check(reads() == r0, "refused paths touch nothing on the volume (%d reads)" % (reads() - r0))
check(zp.asset_path(dash, "assets/icon.bin") == "/system/apps/dash/assets/icon.bin"
      and zp.shared_path("font.bin") == "/system/assets/font.bin", "asset_path and shared_path")
long_pkg = pk[LONG]
check(isinstance(raises(ValueError, zp.asset_path, long_pkg, "a" * 59), ValueError)
      and zp.asset_path(long_pkg, "a" * 58) == "/system/apps/" + LONG + "/" + "a" * 58,
      "asset paths stay within the rp2 port's 128-byte path buffer")
check(isinstance(raises(ValueError, zp.read_asset, pk["eink"], "main.py"), type(None))
      and isinstance(raises(ValueError, zp.read_asset, cafe[0], "main.py"), ValueError)
      and isinstance(raises(ValueError, zp.read_asset, pk[TOO_LONG], "main.py"), ValueError),
      "assets of a readable package are available; a package without a usable root has none")


class StaleOs:
    """os for zeniba_packages whose stat reports a smaller size for chosen
    files, as when a file grows between the size check and the read."""

    def __init__(self, sizes):
        self.sizes = sizes

    def stat(self, path):
        st = real_os.stat(path)
        for frag, size in self.sizes:
            if frag in path:
                return st[:6] + (size,) + st[7:]
        return st

    def ilistdir(self, path):
        return real_os.ilistdir(path)


class Short:
    """A file whose readinto and read return at most `step` bytes per call,
    counting the calls."""

    calls = [0]

    def __init__(self, f, step):
        self.f, self.step = f, step

    def readinto(self, mv):
        Short.calls[0] += 1
        return self.f.readinto(mv[:self.step])

    def read(self, n):
        Short.calls[0] += 1
        return self.f.read(min(n, self.step))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()


real_open, real_os = open, zp.os
zp.os = StaleOs((("grow.bin", 100), ("small.bin", 500), ("assets/big.bin", 10)))
buf = bytearray(b"\xee" * 80000)
check(errno_of(zp.read_asset_into, dash, "assets/grow.bin", buf) == 27 and buf[65536:] == b"\xee" * (80000 - 65536)
      and buf[:65536] == FILES["apps/dash/assets/grow.bin"][:65536],
      "a file that grew past 64 KiB is refused, and an 80,000-byte buffer is written only up to 64 KiB")
buf = bytearray(b"\xee" * 80000)
check(errno_of(zp.read_shared_into, "big.bin", buf) == 27 and buf[65536:] == b"\xee" * (80000 - 65536),
      "the same bound for a shared asset")
check(errno_of(zp.read_asset_into, dash, "assets/small.bin", bytearray(1024)) == 27,
      "a file that grew past the buffer is refused by the end check")
check(errno_of(zp.read_asset, dash, "assets/grow.bin") == 11 and errno_of(zp.read_shared, "big.bin") == 11,
      "read_asset and read_shared refuse a file that grew after its size check with EAGAIN")
zp.os = real_os
zp.open = lambda path, *a: Short(real_open(path, *a), 333)
buf = bytearray(80000)
check(zp.read_asset_into(dash, "assets/exact.bin", buf) == 65536 and buf[:65536] == b"\xa5" * 65536
      and buf[65536:] == bytes(80000 - 65536),
      "short reads are continued: 64 KiB in 333-byte reads into an oversized buffer")
zp.open = lambda path, *a: Short(real_open(path, *a), 64)
Short.calls[0] = 0
buf = bytearray(400)
check(zp.read_shared_into("font.bin", buf) == 300 and buf[:300] == b"\x01\x02\x03" * 100 and Short.calls[0] >= 6,
      "a shared asset read into a buffer in 64-byte short reads (%d calls)" % Short.calls[0])
Short.calls[0] = 0
check(zp.read_asset(dash, "assets/icon.bin") == ICON and Short.calls[0] >= 17,
      "read_asset continues 64-byte short reads (%d calls)" % Short.calls[0])
Short.calls[0] = 0
check(zp.read_shared("font.bin") == b"\x01\x02\x03" * 100 and Short.calls[0] >= 5,
      "read_shared continues 64-byte short reads (%d calls)" % Short.calls[0])
check(zp.find("dash").status() == "ok", "app.json read in short reads")
zp.open = real_open
# The file holds fewer bytes than the size check saw: what is there is returned.
zp.os = StaleOs((("small.bin", 3000), ("font.bin", 1000)))
check(zp.read_asset(dash, "assets/small.bin") == b"\x33" * 2000 and zp.read_shared("font.bin") == b"\x01\x02\x03" * 100,
      "a file that shrank after the size check returns its current bytes")
# Grew, but still under the limit: refused, since the bytes read no longer
# match the size checked.
zp.os = StaleOs((("small.bin", 1999), ("font.bin", 299), ("/dash/app.json", 10)))
check(errno_of(zp.read_asset, dash, "assets/small.bin") == 11 and errno_of(zp.read_shared, "font.bin") == 11,
      "a file one byte longer than its size check is refused with EAGAIN")
p = zp.find("dash")
check(p.status() == "unreadable" and "OSError(11" in p.reason(), "a manifest that changed after its size check is unreadable, not invalid (%s)" % p.reason())
zp.os = real_os
check(zp.read_asset(dash, "assets/small.bin", 2000) == b"\x33" * 2000 and errno_of(zp.read_asset, dash, "assets/small.bin", 1999) == 27,
      "the limit is exact: 2,000 bytes with limit 2000, EFBIG with 1999")

# Default reads of tiny files with little heap left. The previous read
# reserved limit + 1 (65,537) bytes up front, which cannot fit here.
import gc  # noqa: E402

HEAP_FREE = 48 * 1024


def squeeze():
    """Fills the whole heap except one contiguous HEAP_FREE-byte hole:
    the hole is reserved first, everything else is filled down to 16-byte
    blocks, then the hole is released."""
    gc.collect()
    hole = bytearray(HEAP_FREE)
    hold = [None] * 200000
    n = 0
    for size in (1 << 20, 1 << 16, 1 << 12, 1 << 8, 1 << 4):
        while n < len(hold):
            try:
                hold[n] = bytearray(size)
            except MemoryError:
                break
            n += 1
    del hole
    gc.collect()
    return hold


hold = squeeze()
free = gc.mem_free()
try:
    bytearray(65538)
    control = False
except MemoryError:
    control = True
got = []
try:
    got.append(zp.read_asset(dash, "tiny.bin"))
    got.append(zp.read_shared("tiny.bin"))
    got.append(zp.read_shared("TINY.BIN"))
    got.append(zp.find("dash").status())
    small = bytearray(16)
    got.append(zp.read_shared_into("tiny.bin", small))
except MemoryError as e:
    got.append(e)
free_after = gc.mem_free()
del hold
gc.collect()
check(control and free < 65538, "heap squeezed to %d bytes free; a 65,538-byte allocation fails" % free)
check(got == [b"0123456789", b"9876543210", b"9876543210", "ok", 10],
      "with %d bytes free, default reads of 10-byte package and shared files and app.json succeed (%r)" % (free, got))
check(free_after < 65538, "the reads ran with the heap still squeezed (%d free after)" % free_after)
import array  # noqa: E402
a8 = array.array("B", bytes(1024))
check(zp.read_asset_into(dash, "assets/icon.bin", a8) == 1024 and bytes(a8) == ICON, "an array of typecode B is a byte buffer")
region = bytearray(b"\xee" * 2048)
check(zp.read_asset_into(dash, "assets/icon.bin", memoryview(region)[100:1124]) == 1024 and region[100:1124] == ICON
      and region[:100] == b"\xee" * 100 and region[1124:] == b"\xee" * 924,
      "a memoryview slice receives the file and nothing outside it is written")
r0 = reads()
for label, bad_buf in (("array H", array.array("H", [0] * 1024)), ("bytes", bytes(1024)),
                       ("read-only memoryview", memoryview(bytes(1024))), ("str", "x" * 1024), ("None", None)):
    e = raises(TypeError, zp.read_asset_into, dash, "assets/icon.bin", bad_buf)
    check(isinstance(e, TypeError), "%s refused as a buffer: %r" % (label, e))
    check(isinstance(raises(TypeError, zp.read_shared_into, "font.bin", bad_buf), TypeError), "%s refused for a shared asset" % label)
check(reads() == r0, "refused buffers touch nothing on the volume")
check(h.writes() == w0, "asset reads wrote nothing")

# Spellings no stored FAT folder can have are invalid, not read errors.
for name, frag in (("clock.", "ends in a dot"), ("clock ", "ends in a dot or space"), (" clock", "starts with a space"),
                   ("cl*ck", "no FAT name can hold"), ('cl"ock', "no FAT name can hold"),
                   ("NNNNNN~1", "short-name alias")):
    p = zp.find(name)
    check(p.status() == "invalid" and frag in p.reason() and "read error" not in p.reason(),
          "find(%r): invalid, %s" % (name, p.reason()))
check(zp.find("Weather").id == "Weather" and zp.find(TOO_LONG).status() == "incompatible"
      and zp.find(LONG).status() == "ok", "valid saved names keep their results")

# ---- launches through the P05 loader ----
zl.reset()


def launch(p, role, slot):
    root, entry = p.launch(role)
    zl.new(slot, root)
    return zl.entry(slot, entry)


ok = []
for p in cat.packages:
    for role in ("worker", "foreground"):
        if not p.can(role):
            continue
        slot = WK if role == "worker" else FG
        try:
            m = launch(p, role, slot)
            who = m.start(None)
        except Exception as e:  # noqa: BLE001
            who = repr(e)
        exp = {"clock": "clock/main", "Weather": "Weather/worker", "LOUD": "LOUD/MAIN", "bom": "bom/w",
               LONG: "long/main", "edge": "edge", "halfbad": "halfbad/main", "eboth": "eboth/w"}.get(p.id)
        if p.id == "dash":
            exp = "dash/ui" if role == "foreground" else "dash/bg"
        check(who == exp, "loader launches %s %s from %s: %r" % (p.id[:12], role, p.launch(role), who))
        ok.append((p.id, role))
        zl.teardown(slot)
check(len(ok) == len(FOREGROUND) + len(WORKERS), "every launchable role was launched (%d)" % len(ok))
# The combined package in both slots at once, each reading its own assets.
fg = launch(dash, "foreground", FG)
wk = launch(dash, "worker", WK)
zl.bind(FG)
a = zl.read("assets/icon.bin")
zl.bind(WK)
b2 = zl.read("assets/icon.bin")
zl.bind(None)
check(fg.WHO == "dash/ui" and wk.WHO == "dash/bg" and fg is not wk and a == ICON and b2 == ICON,
      "dash runs as foreground and worker together; the loader reads what read_asset reads")
zl.teardown(FG)
zl.teardown(WK)
# The limits discovery reports are the loader's.
e = raises(ValueError, zl.new, FG, "/system/apps/" + TOO_LONG)
check(isinstance(e, ValueError), "the loader refuses the 65-byte root discovery called incompatible: %r" % (e,))
zl.reset()
zl.new(FG, "/system/apps/huge")
e = raises(ValueError, zl.entry, FG, "main.py")
check(isinstance(e, ValueError) and "too large" in str(e), "the loader refuses the 64 KiB + 1 entry discovery called incompatible: %r" % (e,))
zl.teardown(FG)
check(zl.lock_errors() == 0 and not zl.files_locked(), "loader files lock balanced")
check(h.writes() == w0 and h.owner_names() == before, "launches wrote nothing; owner files byte-identical")

# ---------------------------------------------------------------------------
h.case("isolation: I/O and memory errors in single packages")
make_volume()
b = load()
zp = b.zp
real_open, real_os = open, zp.os


class FlakyOs:
    """os for zeniba_packages, failing chosen calls."""

    def __init__(self, stat_fail=(), list_fail_after=None, list_names=None, list_drop=()):
        self.stat_fail = stat_fail
        self.list_fail_after = list_fail_after
        self.list_names = list_names
        self.list_drop = list_drop

    def stat(self, path):
        for frag, exc in self.stat_fail:
            if frag in path:
                raise exc
        return real_os.stat(path)

    def ilistdir(self, path):
        n = 0
        names = self.list_names
        it = iter(names) if names is not None else real_os.ilistdir(path)
        for e in it:
            if self.list_fail_after is not None and n >= self.list_fail_after:
                raise OSError(5)
            if e[0] in self.list_drop:
                continue
            n += 1
            yield e


def flaky_open(frag, exc):
    def o(path, *args):
        if frag in path:
            raise exc
        return real_open(path, *args)
    return o


zp.open = flaky_open("/dash/app.json", OSError(5))
zp.os = FlakyOs(stat_fail=(("/clock/main.py", OSError(5)), ("/bom", MemoryError()), ("/Weather/worker.py", OSError(16))))
cat = zp.scan()
pk = by_id(cat)
check(cat.state == "scanned" and len(cat.packages) == len(EXPECT) + 1, "scan completes with failing packages (%s, %d)"
      % (cat.state, len(cat.packages)))
check(pk["dash"].status() == "unreadable" and "read error" in pk["dash"].reason(), "EIO on one manifest: dash unreadable (%s)" % pk["dash"].reason())
check(pk["clock"].status() == "invalid" or pk["clock"].status() == "unreadable", "EIO on clock's main.py lookup: %s" % pk["clock"].status())
check(pk["clock"].status() == "unreadable", "a failed main.py lookup is a read error, not 'missing' (%s: %s)"
      % (pk["clock"].status(), pk["clock"].reason()))
check(pk["bom"].status() == "unreadable" and "out of memory" in pk["bom"].reason(), "MemoryError isolated to bom (%s)" % pk["bom"].reason())
check(pk["Weather"].status() == "unreadable" and not pk["Weather"].can_worker(), "EBUSY on the worker entry: Weather unreadable")
check(sorted(p.id for p in cat.foreground()) == sorted(["LOUD", LONG, "halfbad"])
      and sorted(p.id for p in cat.workers()) == sorted(["eboth", "edge"]),
      "the other packages stay launchable (%r, %r)" % (sorted(p.id for p in cat.foreground()), sorted(p.id for p in cat.workers())))
zp.open, zp.os = real_open, real_os
cat = zp.scan()
check(sorted(p.id for p in cat.foreground()) == FOREGROUND and sorted(p.id for p in cat.workers()) == WORKERS,
      "with the errors gone, a rescan finds every package again")

# A listing that fails part way keeps what it found and says so.
zp.os = FlakyOs(list_fail_after=3)
cat = zp.scan()
check(cat.state == "unreadable" and "listing /system/apps failed" in cat.reason and len(cat.packages) + len(cat.skipped) == 3,
      "a listing error mid-way: catalog unreadable, the %d entries before it kept (%s)" % (len(cat.packages), cat.reason))
# Two names that differ only in case (FAT cannot hold them).
zp.os = FlakyOs(list_names=[(b"clock", 0x4000, 0, 0), (b"CLOCK", 0x4000, 0, 0), (b"dash", 0x4000, 0, 0)])
cat = zp.scan()
check([p.status() for p in cat.packages] == ["unreadable", "unreadable", "ok"] and "differ only in case" in cat.packages[0].reason(),
      "folders differing only in case are both refused; the neighbour is unaffected")
# A listing cut short by a read error does not make a selected package
# disappear: find() decides by lookup.
zp.os = FlakyOs(list_drop=(b"Weather",))
cat = zp.scan()
p = zp.find("weather")
check(cat.get("weather") is None and p.status() == "unreadable" and "does not list 'weather'" in p.reason(),
      "find(): found by lookup but absent from a short listing is unreadable, not missing (%s)" % p.reason())
zp.os = real_os

# Real read errors on the whole public partition after the mount.
h.flaky_public(10 ** 6)
w0 = h.writes()
try:
    cat = zp.scan()
    p = zp.find("clock")
    raised = None
except Exception as e:  # noqa: BLE001
    raised = e
rp2.flaky["reads"] = 0
check(raised is None, "persistent media read errors raise nothing from scan() or find() (%r)" % (raised,))
if raised is None:
    check(cat.state in ("unreadable", "scanned") and not cat.foreground() and not cat.workers()
          and p.status() == "unreadable",
          "with every read failing, nothing is offered for launch (%s %s; find %s)" % (cat.state, cat.reason, p.status()))
check(h.writes() == w0, "nothing written under read errors")

# ---------------------------------------------------------------------------
h.case("public volume unusable")
make_volume()
rp2.FLASH[0:h.SECTOR] = b"\xff" * h.SECTOR  # erased boot sector
b = load()
cat = b.zp.scan()
p = b.zp.find("clock")
check(b.public[0] == "corrupt" and cat.state == "unavailable" and "corrupt" in cat.reason and not cat.packages,
      "corrupt public volume: catalog unavailable (%s)" % cat.reason)
check(p.status() == "unavailable", "find() on a corrupt volume: unavailable")
check(isinstance(raises(ValueError, b.zp.read_asset, p, "x"), ValueError) and errno_of(b.zp.read_shared, "font.bin") == 19,
      "assets refused without the public volume (shared: ENODEV)")

h.case("apps is a file")
h.raw_files("fat", h.PUBLIC[0], h.PUBLIC[1], {"apps": b"not a folder", "assets/x": b"1"}, ("assets",))
b = load()
cat = b.zp.scan()
check(b.public[0] == "mounted" and not b.zv.layout_ok() and cat.state == "unavailable" and "is a file" in cat.reason,
      "a file named apps: catalog unavailable (%s)" % cat.reason)
check(b.zp.find("clock").status() == "unavailable", "find() with no apps folder: unavailable")

h.case("released for USB disk mode")
make_volume()
b = load()
b.zv.release_public()
cat = b.zp.scan()
check(cat.state == "unavailable" and "released" in cat.reason, "released volume: catalog unavailable (%s)" % cat.reason)
b.zv.retry_public(log=lambda *_: None)
check(sorted(p.id for p in b.zp.scan().foreground()) == FOREGROUND, "after retry_public the packages are back")

h.case("S05 disk-mode boot: the public volume belongs to the USB host")
make_volume()


class DiskBoot:
    """Stands in for S05's _zeniba_disk in a disk-mode boot."""

    def disk_boot(self):
        return True

    def host_owns(self):
        return True


sys.modules["_zeniba_disk"] = DiskBoot()
try:
    b = load()
    zp = b.zp
    r0, w0 = reads(), h.writes()
    cat = zp.scan()
    p = zp.find("clock")
    shared = errno_of(zp.read_shared, "font.bin")
    shared_into = errno_of(zp.read_shared_into, "font.bin", bytearray(400))
    retried = b.zv.retry_public(log=lambda *_: None)
finally:
    del sys.modules["_zeniba_disk"]
check(b.public == ("released", b.zv.DISK_REASON) and b.zv.disk_owned(), "S05 released the volume at boot (%r)" % (b.public,))
check(cat.state == "unavailable" and "released" in cat.reason and not cat.packages and not cat.foreground() and not cat.workers(),
      "scan() offers nothing while the host owns the volume (%s)" % cat.reason)
check(p.status() == "unavailable" and not p.can_foreground(), "find() is unavailable, not missing (%s)" % p.reason())
check(shared == 19 and shared_into == 19, "shared reads fail with ENODEV")
check(isinstance(raises(ValueError, zp.read_asset, p, "main.py"), ValueError), "package reads refused")
check(reads() == r0 and h.writes() == w0, "discovery read and wrote nothing on the partition (%d reads, %d writes)" % (reads() - r0, h.writes() - w0))
check(retried[0] == "released" and not b.zv.public_available(), "the volume stays released; S04 never remounts it")


def build(order):
    """A public FAT whose apps folder holds entries in exactly this order:
    ("d", name) a folder, ("p", name) a package folder with main.py,
    ("f", name) a plain file."""
    h.raw_files("fat", h.PUBLIC[0], h.PUBLIC[1], {}, ("apps", "assets"))
    import vfs
    vfs.mount(vfs.VfsFat(rp2.Raw(h.PUBLIC[0], h.PUBLIC[1])), "/make")
    for kind, name in order:
        path = "/make/apps/" + name
        if kind == "f":
            with open(path, "wb") as f:
                f.write(b"owner")
        else:
            os.mkdir(path)
            if kind == "p":
                with open(path + "/main.py", "wb") as f:
                    f.write(src(name))
    vfs.umount("/make")


def noise(tag, n):
    out = []
    for i in range(n):
        out.append(("d", ".%s%d" % (tag, i)))
        out.append(("f", "%s%d.txt" % (tag, i)))
    return out


def interleaved(count, names=None):
    """Packages p00.. with hidden folders and plain files before, between
    and after them: 10 + 5 + 5 of each."""
    names = names or ["p%02d" % i for i in range(count)]
    half = len(names) // 2
    return (noise("a", 10) + [("p", n) for n in names[:half]] + noise("b", 5)
            + [("p", n) for n in names[half:]] + noise("c", 5))


def agrees(b, cat, names):
    bad = []
    for n in names:
        p, c = b.zp.find(n), cat.get(n)
        if p.status() != "ok" or p.launch("foreground") != ("/system/apps/" + p.id, "main.py") \
                or (c is not None and (c.name != p.name or c.status() != p.status())):
            bad.append(n)
    return bad


h.case("60 packages among hidden folders and plain files")
names = ["p%02d" % i for i in range(59)] + ["MiXed"]
build(interleaved(60, names))
b = load()
cat = b.zp.scan()
check(cat.state == "scanned" and cat.reason == "" and len(cat.packages) == 60
      and sorted(p.id for p in cat.foreground()) == sorted(names),
      "all 60 packages inspected past 40 unrelated entries (%s, %d)" % (cat.state, len(cat.packages)))
check(cat.counts == {"hidden": 20, "files": 20, "uninspected": 0} and cat.entries == 100 and len(cat.skipped) == 32,
      "skipped entries counted exactly, the first 32 named (%r, %d, %d)" % (cat.counts, cat.entries, len(cat.skipped)))
check(cat.skipped[0] == (b".a0", "hidden") and cat.skipped[1] == (b"a0.txt", "not a folder"), "skipped names as stored, in order")
check(cat.get("mixed").name == b"MiXed" and b.zp.find("mixed").id == "MiXed", "stored spelling kept by scan and find")
check(agrees(b, cat, names) == [], "find() agrees with the catalog for every package")
check(h.writes() == 0, "nothing written")
real_os = b.zp.os
b.zp.os = FlakyOs(list_fail_after=50)
cat = b.zp.scan()
b.zp.os = real_os
check(cat.state == "unreadable" and "after 50 entries" in cat.reason and cat.entries == 50
      and len(cat.packages) + cat.counts["hidden"] + cat.counts["files"] == 50
      and all(p.status() == "ok" for p in cat.packages),
      "a listing error after 50 entries keeps the packages it returned and says so (%s)" % cat.reason)

h.case("exactly 64 packages among other entries")
names = ["p%02d" % i for i in range(64)]
build(interleaved(64))
b = load()
cat = b.zp.scan()
check(cat.state == "scanned" and len(cat.packages) == 64 and cat.counts["uninspected"] == 0,
      "64 packages: complete (%s, %d)" % (cat.state, len(cat.packages)))
check(agrees(b, cat, names) == [], "find() agrees with the catalog for all 64")

h.case("65 packages among other entries")
names = ["p%02d" % i for i in range(65)]
build(interleaved(65))
b = load()
cat = b.zp.scan()
check(cat.state == "truncated" and "1 package folders beyond the first 64" in cat.reason and len(cat.packages) == 64
      and cat.counts == {"hidden": 20, "files": 20, "uninspected": 1} and cat.entries == 105,
      "65 packages: truncated, 64 inspected, 1 counted, the walk continues to the end (%s; %r)" % (cat.reason, cat.counts))
missing = [n for n in names if cat.get(n) is None]
check(len(missing) == 1 and b.zp.find(missing[0]).status() == "ok", "find() launches the uninspected package %r" % missing)
check(agrees(b, cat, names) == [], "find() agrees with the catalog")
# A folder differing only in case from an inspected one, past the limit.
listed = [(n.encode(), 0x4000, 0, 0) for n in names[:64]] + [(b"P00", 0x4000, 0, 0)]
b.zp.os = FlakyOs(list_names=listed)
cat = b.zp.scan()
b.zp.os = real_os
check(cat.state == "truncated" and cat.get("p00").status() == "unreadable" and "differ only in case" in cat.get("p00").reason()
      and cat.get("p01").status() == "ok",
      "a case twin beyond the limit still disqualifies the inspected folder")

h.case("more packages than the scan inspects, nothing else")
files = {}
for i in range(70):
    files["apps/p%02d/main.py" % i] = b"WHO = %d\n" % i
h.raw_files("fat", h.PUBLIC[0], h.PUBLIC[1], files, ["apps", "assets"] + ["apps/p%02d" % i for i in range(70)])
b = load()
cat = b.zp.scan()
check(cat.state == "truncated" and len(cat.packages) == 64 and cat.counts["uninspected"] == 6 and len(cat.skipped) == 6
      and all("more than 64" in r for _n, r in cat.skipped),
      "64 packages inspected, the other 6 named in skipped (%d, %r)" % (len(cat.packages), cat.skipped[:1]))
check(b.zp.find("p69").status() == "ok", "find() reaches a package beyond the scan limit")

h.finish("discovery")

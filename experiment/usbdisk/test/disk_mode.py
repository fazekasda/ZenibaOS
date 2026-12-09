# SPDX-License-Identifier: Apache-2.0
#
# S05 host fixture: the disk-mode boot and the ownership transitions, run by
# the pinned unix port with the real VFS, FAT and littlefs drivers, the
# image's _boot_fat.py, main.py, zeniba_volumes, zeniba_recovery and
# zeniba_disk, and the badge's zeniba_disk.c and modzeniba_disk.c built into
# the port (hardware hooks simulated through _zeniba_disk._sim). The fake
# rp2.Flash consults zeniba_disk.c as the patched rp2_flash.c does.
#
#   micropython disk_mode.py <src> <fakes> <volumes test dir>
#
# docs/usb-disk.md, "Host tests", lists the cases.
import os
import sys

sys.path.insert(0, sys.argv[3])

import s03_harness as harness  # noqa: E402
from s03_harness import (  # noqa: E402
    ENODEV, MAIN, PRIVATE, PUBLIC, TAIL, VENDOR_FILES, boot, case, check, digest, down, errno_of,
    finish, make_vendor_fat, private_names, public_files, read, writes, at_system,
)
import _zeniba_disk as zdc  # noqa: E402
import rp2  # noqa: E402
import vfs  # noqa: E402
import zeniba_p08  # noqa: E402

harness.MODULES = harness.MODULES + ("zeniba_disk",)
EPERM, EBUSY = 1, 16
FW, EXP, EJ = zdc.FIRMWARE, zdc.EXPORTED, zdc.EJECTED


def new_boot(disk=False, guests_idle=True, radio_off=True):
    """A reset: the C state returns to FIRMWARE and the boot kind is set."""
    zdc._sim(disk, guests_idle, radio_off)


class Stop(Exception):
    pass


def run_main(rounds=3):
    """Runs the image's main.py. The disk-mode loop is ended after `rounds`
    sleeps by raising Stop from time.sleep_ms. Returns (P08 ran, sleeps)."""
    import zeniba_disk

    n = [0]

    def sleep_ms(ms):
        n[0] += 1
        if n[0] >= rounds:
            raise Stop()

    zeniba_disk._sleep = sleep_ms
    before = zeniba_p08.ran[0]
    try:
        exec(MAIN, {"__name__": "__main__"})
    except Stop:
        pass
    finally:
        zeniba_disk._sleep = __import__("time").sleep_ms
    return zeniba_p08.ran[0] > before, n[0]


def public_digest():
    return digest(PUBLIC)


def provision():
    """Vendor public volume, empty private volume, a saved selection."""
    make_vendor_fat()
    harness.make_private()
    new_boot()
    b = boot()
    b.st.save("clock", "ticker")
    down()


class logger:
    """A log= callable that keeps its lines."""

    def __init__(self):
        self.lines = []

    def __call__(self, *a):
        self.lines.append(" ".join(str(x) for x in a))


def script(*answers):
    queue = list(answers)

    def read_(prompt=""):
        if not queue:
            raise EOFError
        return queue.pop(0)

    return read_


# ---- a normal boot: firmware owns the partition, a cable changes nothing ----
case("normal boot: the firmware owns the public volume", private=False)
provision()
new_boot(disk=False)
b = boot()
check(b.public[0] == "mounted", "normal boot: public mounted (%r)" % (b.public,))
check(zdc.state() == FW and not zdc.host_owns(), "normal boot: state FIRMWARE")
check(zdc.export() == -1 and zdc.state() == FW, "normal boot: export refused, not a disk-mode boot")
check(errno_of(lambda: b.zv.require_public()) is None, "normal boot: public writes allowed")
check(public_files(["main.py"])["main.py"] == VENDOR_FILES["main.py"], "normal boot: files readable")
log = logger()
zd = __import__("zeniba_disk")
try:
    zd.enter(log)
    refused = None
except OSError as e:
    refused = e.args
check(refused is not None and refused[0] == EPERM, "normal boot: zeniba_disk.enter() raises EPERM (%r)" % (refused,))
check(zdc._sim_log() == (0, 0, 0, 0), "normal boot: no USB start, reboot or disk request (%r)" % (zdc._sim_log(),))
ran, _ = run_main()
check(ran, "normal boot: main.py runs the app path (P08 gate), guests keep running")
check(zdc.state() == FW, "normal boot: still FIRMWARE after main.py")
try:
    zdc._sim_enable_msc()
    msc = "returned"
except OSError as e:
    msc = str(e)
check("refused" in msc and zdc.state() == FW, "normal boot: rp2.enable_msc() raises (%s)" % msc)
down()

# ---- the launcher's request ----
case("launcher request: stop, release, reset with the disk flag", private=False)
provision()
new_boot(disk=False)
b = boot()
calls = []


def stop():
    calls.append(("stop", b.zv.public_state()[0]))


pd = digest(PRIVATE)
try:
    __import__("zeniba_disk").request(stop=stop, log=logger())
    left = "returned"
except SystemExit as e:
    left = "SystemExit"
check(left == "SystemExit", "request: does not return (%s)" % left)
check(calls == [("stop", "mounted")], "request: stop() ran first, with the volume still mounted (%r)" % (calls,))
check(b.zv.public_state()[0] == "released" and at_system(b) == "placeholder",
      "request: public released before the reset, placeholder at /system")
check(zdc._sim_log()[3] == 1, "request: one reset into disk mode (%r)" % (zdc._sim_log(),))
check(digest(PRIVATE) == pd, "request: private partition unchanged")
down()

# ---- the disk-mode boot ----
case("disk-mode boot: private mounted, public released, nothing read", private=False)
provision()
pub0, priv0, tail0 = digest(PUBLIC), digest(PRIVATE), digest(TAIL)
new_boot(disk=True)
rp2.gate["public_reads"] = 0
b = boot()
check(b.private[0] in ("mounted", "formatted"), "disk boot: private mounted (%r)" % (b.private,))
check(b.public == ("released", b.zv.DISK_REASON), "disk boot: public released, not mounted (%r)" % (b.public,))
check(at_system(b) == "placeholder", "disk boot: the placeholder is at /system")
check(rp2.gate["public_reads"] == 0, "disk boot: the boot read nothing of the public partition (%d)"
      % rp2.gate["public_reads"])
check(b.writes == 0, "disk boot: the boot wrote nothing (%d)" % b.writes)
check(errno_of(lambda: open("/system/wifi.json", "w")) == ENODEV, "disk boot: /system refuses writes with ENODEV")
check("system" not in private_names(), "disk boot: the private volume gained no system entry")
check(not b.zv.needs_recovery(), "disk boot: no recovery needed")
check(b.st.load()["foreground"] == "clock", "disk boot: the private selection loads")
ran, sleeps = run_main(rounds=4)
check(not ran, "disk boot: main.py starts no app (P08 gate not run)")
check(zdc.state() == EXP, "disk boot: main.py exported the disk (state %d)" % zdc.state())
check(zdc._sim_log()[0] == 1, "disk boot: USB started once (%r)" % (zdc._sim_log(),))
check(sleeps == 4, "disk boot: main.py idles in the disk-mode loop (%d sleeps)" % sleeps)
check(zdc.disk_boot() and zdc.host_owns(), "disk boot: host owns the partition")

print("-- while the host owns the partition")
w0 = writes()
log = logger()
st = b.zv.retry_public(log=log)
check(st[0] == "released" and rp2.gate["public_reads"] == 0,
      "exported: retry_public() reads nothing and stays released (%r, %d reads)" % (st, rp2.gate["public_reads"]))
g0 = rp2.gate["refused"]
check(errno_of(lambda: b.zv.format_public(b.zv.CONFIRM)) == EBUSY and rp2.gate["refused"] == g0
      and b.zv.public_state()[0] == "released",
      "exported: format_public() raises EBUSY before touching flash, volume stays released")
b.zv.mount_boot(log=log)
check(b.zv.public_state()[0] == "released" and at_system(b) == "placeholder",
      "exported: a second mount_boot() (soft reset) releases again")
ret = b.rc.format_public(script("ERASE PUBLIC"), log)
check(ret == b.rc.REFUSED, "exported: recovery 'p' refused before asking (%r)" % (ret,))
menu_log = logger()
b.rc.menu(script("r", "p", "ERASE PUBLIC", "d", "q"), menu_log)
check(sum(1 for l in menu_log.lines if l == b.rc.REFUSED) >= 3, "exported: recovery menu refuses r, p and d")
check(not any(l.startswith("r: ") or l.startswith("p: ") or l.startswith("d: ") for l in menu_log.lines),
      "exported: recovery menu does not offer r, p or d")
# A FAT mount made by any other code cannot read the partition either.
try:
    vfs.mount(vfs.VfsFat(rp2.Flash(start=0, len=PUBLIC[1])), "/rogue")
    rogue = "mounted"
    vfs.umount("/rogue")
except OSError as e:
    rogue = e.errno
check(rogue != "mounted", "exported: a rogue FAT mount of the partition fails (%r)" % (rogue,))
buf = bytearray(4096)
dev = rp2.Flash()
check(dev.readblocks(0, buf) == -EBUSY and dev.writeblocks(0, buf) == -EBUSY and dev.ioctl(6, 0) == -EBUSY,
      "exported: rp2.Flash read, write and erase of block 0 return -EBUSY")
check(dev.readblocks(PUBLIC[1] // 4096 - 1, buf) == -EBUSY, "exported: the last public block too")
check(dev.readblocks(PRIVATE[0] // 4096, buf) is None, "exported: the private partition stays readable")
check(writes() == w0 and digest(PUBLIC) == pub0, "exported: firmware wrote nothing to the public partition")
check(zdc.stats()["firmware_refused"] >= 4, "exported: refusals counted (%r)" % (zdc.stats(),))
try:
    __import__("zeniba_disk").request(log=logger())
    again = None
except OSError as e:
    again = e.errno
check(again == EBUSY, "exported: request() raises EBUSY")
check(zdc._sim_enable_msc() is None, "exported: rp2.enable_msc() returns None (already exported)")

print("-- soft reset while exported")
b = boot()
check(b.public[0] == "released" and zdc.state() == EXP, "soft reset: still released and exported")
ran, _ = run_main()
check(not ran and zdc.state() == EXP, "soft reset: main.py stays in disk mode")

print("-- eject")
zdc._sim_eject()
check(zdc.state() == EJ, "eject: state EJECTED")
check(zdc._sim_log()[1:3] == (1, zdc.EJECT_REBOOT_MS), "eject: one reset after %d ms (%r)"
      % (zdc.EJECT_REBOOT_MS, zdc._sim_log()))
check(zdc.export() == -5, "eject: a new export is refused")
check(dev.readblocks(0, buf) == -EBUSY, "eject: the firmware still may not read the partition before the reset")
down()
check(digest(PUBLIC) == pub0 and digest(PRIVATE) == priv0 and digest(TAIL) == tail0,
      "disk session without host writes: every partition byte-identical")

print("-- the normal boot after the eject")
new_boot(disk=False)
b = boot()
check(b.public[0] == "mounted" and zdc.state() == FW, "after eject: public mounted again, FIRMWARE")
check(public_files(["apps/clock/icon.png"])["apps/clock/icon.png"] == VENDOR_FILES["apps/clock/icon.png"],
      "after eject: files intact")
down()

# ---- export refusals in a disk-mode boot ----
for label, kw, rogue_mount, text in (
        ("guest slot occupied", {"guests_idle": False}, False, "guest"),
        ("radio powered", {"radio_off": False}, False, "radio"),
        ("a FAT still mounted", {}, True, "FAT")):
    case("disk boot refused: " + label, private=False)
    provision()
    new_boot(disk=True, **kw)
    b = boot()
    pd = digest(PUBLIC)
    if rogue_mount:
        vfs.mount(vfs.VfsFat(rp2.Raw(0, PUBLIC[1])), "/rogue")
    log = logger()
    import zeniba_disk as zd

    ok = zd.run(log=log, sleep_ms=lambda ms: None, rounds=1)
    if rogue_mount:
        vfs.umount("/rogue")
    check(ok is False and zdc.state() == FW, "%s: run() refuses, state FIRMWARE" % label)
    check(any(text in l for l in log.lines), "%s: the reason is printed (%r)" % (label, log.lines[-1:]))
    check(zdc._sim_log()[0] == 0, "%s: USB never started" % label)
    check(b.zv.public_state()[0] == "released" and digest(PUBLIC) == pd,
          "%s: public stays released and untouched" % label)
    down()

case("cold disk boot: /system covered before the private volume mounts", private=False)
make_vendor_fat()
harness.raw_files("lfs", PRIVATE[0], PRIVATE[1], {"system/wifi.json": b'{"ssid": "private"}'}, ("system",))
pd = digest(PRIVATE)
new_boot(disk=True)
b = boot()
check(at_system(b) == "placeholder" and b.public[0] == "released", "cold disk boot: placeholder at /system")
check(errno_of(lambda: read("/system/wifi.json")) == ENODEV and errno_of(lambda: os.listdir("/system")) == ENODEV,
      "cold disk boot: the private system/ directory is unreachable through /system")
check(errno_of(lambda: open("/system/new.txt", "w")) == ENODEV, "cold disk boot: writes under /system refused")
down()
check(digest(PRIVATE) == pd, "cold disk boot: private volume byte-identical")

# A FAT file object that outlives its mount into the host's ownership: the
# S06 review's case of a writer FatFs still holds after a failed close, or a
# finaliser the P04 collector deferred. The disk-mode boot never mounts the
# volume, so such an object can only come from code that mounts it before
# the export and leaks the file. Its pending sentinel data must not reach
# flash once the host owns the partition, whether it is closed explicitly or
# by the collector.
case("stale FAT writer across the export", private=False)
provision()
new_boot(disk=True)
b = boot()
SENTINEL = b"S05-STALE-WRITER-SENTINEL" * 64
vfs.mount(vfs.VfsFat(rp2.Flash(start=0, len=PUBLIC[1])), "/stale")
stale = open("/stale/sentinel.bin", "wb")
stale.write(SENTINEL)  # buffered in FatFs, not yet on flash
vfs.umount("/stale")
pub = digest(PUBLIC)
check(zdc.export() == 0 and zdc.state() == EXP, "stale writer: export succeeds once nothing is mounted")
g0, w0 = rp2.gate["refused"], writes()
closed = errno_of(stale.close)
check(closed is not None, "stale writer: close() fails (%r)" % (closed,))
check(rp2.gate["refused"] > g0, "stale writer: its flush was refused by the rp2.Flash gate (%d refusals)"
      % (rp2.gate["refused"] - g0))
check(writes() == w0 and digest(PUBLIC) == pub, "stale writer: no erase or program, public byte-identical")
check(SENTINEL[:32] not in bytes(rp2.FLASH[PUBLIC[0]:PUBLIC[0] + PUBLIC[1]]),
      "stale writer: the sentinel is nowhere in the public partition")
# The same through the collector: a second leaked writer, dropped.
new_boot(disk=True)
b = boot()
vfs.mount(vfs.VfsFat(rp2.Flash(start=0, len=PUBLIC[1])), "/stale")
leak = open("/stale/sentinel2.bin", "wb")
leak.write(SENTINEL)
vfs.umount("/stale")
check(zdc.export() == 0, "leaked writer: exported")
g0, w0 = rp2.gate["refused"], writes()
pub = digest(PUBLIC)
leak = None
import gc  # noqa: E402

for _ in range(3):
    gc.collect()
check(writes() == w0 and digest(PUBLIC) == pub and rp2.gate["refused"] > g0,
      "leaked writer: the collector's close is refused, nothing written (%d refusals)" % (rp2.gate["refused"] - g0))
check(SENTINEL[:32] not in bytes(rp2.FLASH[PUBLIC[0]:PUBLIC[0] + PUBLIC[1]]),
      "leaked writer: the sentinel is nowhere in the public partition")
down()

case("disk boot refused: core 1 running", private=False)
provision()
new_boot(disk=True)
b = boot()


class Core1Busy:
    def core1_state(self):
        return 2


sys.modules["_zeniba"] = Core1Busy()
log = logger()
ok = __import__("zeniba_disk").run(log=log, sleep_ms=lambda ms: None, rounds=1)
del sys.modules["_zeniba"]
check(ok is False and zdc.state() == FW and any("core 1" in l for l in log.lines),
      "core 1 running: run() refuses before the export (%r)" % (log.lines[-1:],))
down()

case("disk boot refused: main.py shows recovery", private=False)
provision()
new_boot(disk=True, guests_idle=False)
b = boot()
import zeniba_recovery  # noqa: E402,F401

ran, _ = run_main()
check(not ran and zdc.state() == FW, "refused disk boot: main.py runs no app and exports nothing")
down()

# ---- recovery in a normal boot offers disk mode ----
case("corrupt public: recovery offers disk mode", private=False)
provision()
for i in range(0, 4 * 4096, 7):
    rp2.FLASH[PUBLIC[0] + i] = 0xA5
new_boot(disk=False)
b = boot()
check(b.zv.needs_recovery(), "corrupt: recovery needed (%r)" % (b.public,))
lines = b.rc.lines()
check(any("USB disk mode" in l for l in lines), "corrupt: the report points to USB disk mode")
menu_log = logger()
try:
    b.rc.menu(script("d"), menu_log)
    left = "returned"
except SystemExit:
    left = "SystemExit"
check(any(l.startswith("d: ") for l in menu_log.lines), "corrupt: the menu offers d")
check(left == "SystemExit" and zdc._sim_log()[3] == 1, "corrupt: d resets into disk mode (%s, %r)"
      % (left, zdc._sim_log()))
down()
new_boot(disk=True)
b = boot()
check(b.public[0] == "released", "corrupt, disk boot: public released without a mount attempt")
ran, _ = run_main()
check(not ran and zdc.state() == EXP, "corrupt, disk boot: exported for the host to repair")
down()

finish("disk_mode")

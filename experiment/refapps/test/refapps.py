# SPDX-License-Identifier: Apache-2.0
#
# U04 fixture: the reference apps, the network facade, screen off and sleep
# (docs/reference-apps.md).
#
#   micropython -X heapsize=96M refapps.py <src> <fakes> <volumes test dir>
#
# <src>/apps holds the repository's apps/clock and apps/minutely. Prints
# "refapps: ok".
import sys

import shellkit
import zeniba_ipc as ipc
from shellkit import (A, B, BASE, DOWN, FG, HELD, HOME, RUNNING, UP, WIFI, WK, board, check,  # noqa: F401
                      clock_seconds, dev, disk_boot, h, last_shell_text, press, rp2, run, select, shell, stuck,
                      volume, z, zdc)

# The boot unmounts the host root, so the shell cannot import a module from
# <src> later: shellkit.boot() imports the names in EXTRA fresh, before that.
TASK_MODULES = ("zeniba_netapi", "zeniba_power")
shellkit.EXTRA = shellkit.EXTRA + TASK_MODULES

SRC = sys.argv[1]


def _read(rel):
    with open(SRC + "/" + rel, "rb") as f:
        return f.read()


# Read now, while the host root is still mounted.
REF = {
    "apps/clock/main.py": _read("apps/clock/main.py"),
    "apps/minutely/app.json": _read("apps/minutely/app.json"),
    "apps/minutely/worker.py": _read("apps/minutely/worker.py"),
}


def case_attach():
    h.case("attach: zeniba_netapi and zeniba_power attach; rows 300 and 310")
    volume(BASE, selection=("clock", None))
    sh = shell()
    check("zeniba_netapi" in sh.extensions and "zeniba_power" in sh.extensions,
          "both extensions attached (%r)" % (sh.extensions,))
    labels = [r[2] for r in sh.rows]
    check(labels == ["Screen off", "Sleep", "USB disk mode", "Storage and recovery"], "rows in order (%r)" % (labels,))


def host_write(files):
    """The USB host writes files to the exported public volume: a FAT
    mount of the raw partition bytes, outside the firmware's gate."""
    import os
    import vfs

    bdev = rp2.Raw(h.PUBLIC[0], h.PUBLIC[1])
    vfs.mount(vfs.VfsFat(bdev), "/host")
    try:
        for name, data in files.items():
            parts = name.split("/")
            for i in range(1, len(parts)):
                try:
                    os.mkdir("/host/" + "/".join(parts[:i]))
                except OSError:
                    pass
            with open("/host/" + name, "wb") as f:
                f.write(data)
    finally:
        vfs.umount("/host")


def case_install():
    h.case("install: the reference apps copied in USB disk mode, then eject and an ordinary boot")
    base = dict((k, v) for k, v in BASE.items() if not k.startswith("apps/clock/"))
    volume(base)
    sh = shell()
    check(sh.mode == "launcher" and sh.catalog.get("clock") is None, "no clock before the install")
    check(select(sh, "USB disk mode"), "USB disk mode listed")
    try:
        press(sh, A)
        check(False, "disk mode did not reset")
    except SystemExit:
        pass
    check(zdc._sim_log()[3] == 1, "one disk-mode reset requested (%r)" % (zdc._sim_log(),))
    h.down()
    d = disk_boot()
    check(d is not None and zdc.state() == zdc.EXPORTED, "the disk-mode boot exports the public volume")
    host_write(REF)
    zdc._sim_eject()
    check(zdc.state() == zdc.EJECTED, "the host ejected the drive")
    sh = shell()
    clock = sh.catalog.get("clock")
    mn = sh.catalog.get("minutely")
    check(clock is not None and clock.can_foreground(), "clock is installed as a foreground app")
    check(mn is not None and mn.can_worker() and mn.service == "minutely",
          "minutely is installed as a worker with service minutely (%r)" % (mn,))
    with open("/system/apps/minutely/worker.py", "rb") as f:
        check(f.read() == REF["apps/minutely/worker.py"], "the installed worker is byte-identical")


def case_offline():
    h.case("clock-only boot offline: no wifi.json, worker None")
    files = dict(BASE)
    files.update(REF)
    volume(files, selection=("clock", None))
    sh = shell()
    t0 = z._ticks_ms()
    run(sh, 3200)
    check(len(clock_seconds(since=t0)) >= 3, "the reference clock draws the RTC time (%r)" % (clock_seconds(since=t0),))
    check(z.occupant(WK) == 0, "the worker slot stays free")
    check(not any(e[0] == "join" for e in dev.log), "no Wi-Fi join")
    check(sh.svc is None or sh.svc.link == 0, "the link stays off")


case_attach()
case_install()
case_offline()
h.finish("refapps")

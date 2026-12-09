# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S05: exclusive USB disk mode. Frozen into the S05 image.
#
# Disk mode is a boot of its own. Two gestures lead to it, and both reset
# the badge first, so every guest and the radio are stopped by the reset:
#
#   * request() from the launcher or recovery: stops guests through the
#     caller's stop(), releases the public volume (S03 unmounts it, which
#     writes back FatFs's cached sectors) and resets with the disk-boot flag
#     set (the vendor powman_reset_into_msc());
#   * double-tap RESET: the vendor powman constructor sees two resets within
#     one second and sets the same flag.
#
# In that boot _boot_fat.py runs as in S03: the refusing placeholder goes to
# /system before the private volume is mounted at "/", and the public mount
# releases the volume instead of mounting it (zeniba_volumes.disk_owned()).
# main.py then calls run(), which exports the public partition to the USB
# host through _zeniba_disk.export() and waits. No guest, no board service
# and no radio is started in this boot. Ejecting the drive on the computer
# restarts the badge normally after the eject's status has gone out.
#
# A cable plugged in during a normal boot changes nothing: the disk stays
# NOT READY and the apps keep running. HOME/BOOT held while tapping RESET
# enters the RP2350 boot ROM before any firmware runs, as before.
#
# Interface (docs/usb-disk.md):
#   disk_boot()       this boot is a disk-mode boot
#   state()           "firmware", "exported" or "ejected"
#   host_owns()       the USB host owns (or owned) the public partition
#   request(stop, log)   launcher/recovery entry; does not return
#   enter(log)        disk boot: export, raising OSError on refusal
#   run(log, ...)     disk boot main loop for main.py
#   status()          dict for a launcher or recovery screen
import time

import _zeniba_disk as _d
import zeniba_volumes as zv

EPERM = 1
EBUSY = 16

# The disk-mode loop's sleep; the host fixtures replace it to end the loop.
_sleep = time.sleep_ms

_NAMES = {_d.FIRMWARE: "firmware", _d.EXPORTED: "exported", _d.EJECTED: "ejected"}

INSTRUCTIONS = (
    "ZenibaOS: USB disk mode. The computer now owns the public volume "
    "(apps, assets, wifi.json). Copy files to it, then eject the drive: the "
    "badge restarts with its saved apps. Apps and Wi-Fi stay off until then."
)


def disk_boot():
    return _d.disk_boot()


def state():
    return _NAMES.get(_d.state(), "unknown")


def host_owns():
    return _d.host_owns()


def status():
    s = _d.stats()
    s["state"] = state()
    s["disk_boot"] = _d.disk_boot()
    s["public"] = zv.public_state()
    return s


def _core1_idle():
    # The P04 runtime's core 1 dispatcher: 0 while off. Images without it
    # have nothing on core 1 to stop.
    try:
        import _zeniba
    except ImportError:
        return True
    try:
        return _zeniba.core1_state() == 0
    except Exception:
        return False


def request(stop=None, log=print):
    """Restarts the badge into USB disk mode. stop(), if given, runs first
    and must stop every guest and close every public file (U01 passes the
    supervisor's stop of both slots). Then the public volume is released,
    so FatFs writes back what it cached, and the badge resets with the
    disk-boot flag set. Does not return; raises OSError(EBUSY) without
    changing anything if the host already owns the volume."""
    if _d.host_owns():
        raise OSError(EBUSY)
    if stop is not None:
        stop()
    zv.release_public()
    try:
        log("ZenibaOS: restarting into USB disk mode")
    except Exception:
        pass
    _d.request()


def enter(log=print):
    """In a disk-mode boot, hands the public partition to the USB host.
    Checks again that the volume is released and nothing runs on core 1;
    _zeniba_disk.export() then checks the disk-boot flag, that no FAT is
    mounted, that both guest slots are free and that the radio was never
    powered. Raises OSError(EPERM) with the reason on refusal and leaves the
    disk NOT READY."""
    if not _d.disk_boot():
        raise OSError(EPERM, "not a disk-mode boot")
    zv.release_public()
    if zv.public_state()[0] != zv.RELEASED:
        raise OSError(EPERM, "the public volume is not released")
    if not _core1_idle():
        raise OSError(EPERM, "core 1 is running")
    st = _d.export()
    if st != 0:
        raise OSError(EPERM, _d.status_text(st))
    return state()


def run(log=print, sleep_ms=None, rounds=-1):
    """main.py's disk-mode boot. Exports the disk and then idles while the
    USB task serves it; the eject resets the badge from C. Returns False if
    the export was refused, after printing why, so main.py can show
    recovery; otherwise runs until the reset (rounds bounds the loop for
    tests)."""
    if sleep_ms is None:
        sleep_ms = _sleep
    try:
        enter(log)
    except OSError as e:
        log("ZenibaOS: USB disk mode refused: %s. Press RESET to restart normally." % (
            e.args[1] if len(e.args) > 1 else e,))
        return False
    log(INSTRUCTIONS)
    announced = False
    while rounds != 0:
        if rounds > 0:
            rounds -= 1
        if _d.state() == _d.EJECTED and not announced:
            announced = True
            log("ZenibaOS: drive ejected; restarting")
        # Sleeping runs the USB task through the port's event hook.
        sleep_ms(100)
    return True

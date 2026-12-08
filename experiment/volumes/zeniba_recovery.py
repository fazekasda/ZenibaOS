# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S03: firmware-resident storage recovery. Frozen into the image,
# so it runs whatever the public and private volumes hold, including right
# after either has been formatted. main.py calls show() when the public
# volume is unusable; a wearer at the console runs menu().
#
# Every destructive action asks for its confirmation phrase; any other input
# cancels and writes nothing. U01 builds the on-screen recovery on report(),
# retry(), format_public(), format_private() and disk_mode().
#
# In an image with S05 the menu also offers USB disk mode, which restarts the
# badge so a computer can repair or format the public volume. In a disk-mode
# boot the USB host owns the public volume, so retrying the mount and
# formatting it are refused here as well as in zeniba_volumes.
import zeniba_storage as zs
import zeniba_volumes as zv

# zeniba_disk is frozen into images with S05 (and _boot_fat.py imports this
# module before anything is mounted, so no file can stand in for it).
try:
    import zeniba_disk as zd
except ImportError:
    zd = None

CANCELLED = "cancelled"
REFUSED = "refused: USB disk mode owns the public volume"


def lines(rep=None):
    """The recovery report as text lines."""
    r = rep if rep is not None else zv.report()
    out = ["ZenibaOS storage recovery"]
    out.append("public volume (%s): %s%s" % (zv.PUBLIC_ROOT, r["public"],
                                              ", " + r["public_reason"] if r["public_reason"] else ""))
    out.append("private volume (/): %s%s" % (r["private"],
                                             ", " + r["private_reason"] if r["private_reason"] else ""))
    if r["public"] == zv.MOUNTED and not r["public_layout_ok"]:
        out.append("The public volume is usable, but its layout needs attention:")
    for issue in r["public_issues"]:
        out.append("  " + issue)
    if r["public"] not in (zv.MOUNTED, zv.RELEASED):
        out.append("Apps, assets and the Wi-Fi file are unavailable until the public volume mounts.")
        if zd is not None:
            out.append("To keep or repair its files, restart into USB disk mode (d) and copy them "
                       "from a computer; formatting there leaves private settings alone.")
        out.append("To keep its files before formatting, save the partition from a computer: in "
                   "BOOTSEL mode, `picotool save -r 0x10300000 0x10F00000 public.img`.")
    return out


def show(log=print):
    for line in lines():
        log(line)
    log("Console: import zeniba_recovery; zeniba_recovery.menu()")


def retry(log=print):
    if zv.disk_owned():
        log(REFUSED)
        return zv.public_state()
    return zv.retry_public(log=log)


def disk_mode(log=print):
    """Restarts the badge into USB disk mode (S05). Returns False, having
    changed nothing, when this image has no disk mode or the host already
    owns the volume; otherwise does not return."""
    if zd is None:
        log("USB disk mode is not available in this firmware.")
        return False
    if zv.disk_owned():
        log("Already in USB disk mode.")
        return False
    log("Restarting into USB disk mode. Eject the drive on the computer to restart normally.")
    zd.request(log=log)
    return False


def _confirm(read, log, what, phrase):
    log("This erases every file on the %s. Type %s to continue; anything else cancels." % (what, phrase))
    try:
        answer = read("confirm> ")
    except (EOFError, KeyboardInterrupt):
        answer = None
    if answer is None or answer.strip() != phrase:
        log("Cancelled; nothing was written.")
        return False
    return True


def format_public(read=input, log=print):
    """Asks for zeniba_volumes.CONFIRM, then formats the public volume.
    Private settings are kept. Returns the public state or CANCELLED."""
    if zv.disk_owned():
        log(REFUSED)
        return REFUSED
    if not _confirm(read, log, "public volume (apps, assets, Wi-Fi file)", zv.CONFIRM):
        return CANCELLED
    try:
        state = zv.format_public(zv.CONFIRM, log=log)
    except Exception as e:
        log("Format failed: %r. Retry it, or flash the firmware again." % (e,))
        return zv.public_state()
    log("Public volume formatted and mounted; private settings kept.")
    return state


def format_private(read=input, log=print):
    """Asks for zeniba_storage.CONFIRM, then formats the private volume.
    Boot selections are lost; the public volume is kept."""
    if not _confirm(read, log, "private volume (boot selections, OS state)", zs.CONFIRM):
        return CANCELLED
    try:
        return zs.format_private(zs.CONFIRM)
    except Exception as e:
        log("Format failed: %r." % (e,))
        return zs.private_state()


def menu(read=input, log=print):
    """Console recovery loop. Returns when the wearer quits."""
    while True:
        for line in lines():
            log(line)
        owned = zv.disk_owned()
        if not owned:
            log("r: retry mounting the public volume")
            log("p: format the public volume (keeps private settings)")
            if zd is not None:
                log("d: restart into USB disk mode to repair files from a computer")
        if zs.private_state()[0] == zs.UNMOUNTED:
            log("s: format the private volume (keeps public files)")
        log("q: leave recovery")
        try:
            choice = read("recovery> ")
        except (EOFError, KeyboardInterrupt):
            return
        choice = (choice or "").strip()
        if choice == "q":
            return
        if choice in ("r", "p", "d") and zv.disk_owned():
            log(REFUSED)
        elif choice == "r":
            log("public volume: %s %s" % retry(log=log))
        elif choice == "p":
            format_public(read, log)
        elif choice == "d" and zd is not None:
            disk_mode(log)
        elif choice == "s" and zs.private_state()[0] == zs.UNMOUNTED:
            format_private(read, log)
        else:
            log("Unknown choice %r" % choice)

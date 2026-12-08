# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS S03: firmware-resident storage recovery. Frozen into the image,
# so it runs whatever the public and private volumes hold, including right
# after either has been formatted. main.py calls show() when the public
# volume is unusable; a wearer at the console runs menu().
#
# Every destructive action asks for its confirmation phrase; any other input
# cancels and writes nothing. U01 builds the on-screen recovery on report(),
# retry(), format_public() and format_private().
import zeniba_storage as zs
import zeniba_volumes as zv

CANCELLED = "cancelled"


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
        out.append("To keep its files before formatting, save the partition from a computer: in "
                   "BOOTSEL mode, `picotool save -r 0x10300000 0x10F00000 public.img`.")
    return out


def show(log=print):
    for line in lines():
        log(line)
    log("Console: import zeniba_recovery; zeniba_recovery.menu()")


def retry(log=print):
    return zv.retry_public(log=log)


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
        log("r: retry mounting the public volume")
        log("p: format the public volume (keeps private settings)")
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
        if choice == "r":
            log("public volume: %s %s" % retry(log=log))
        elif choice == "p":
            format_public(read, log)
        elif choice == "s" and zs.private_state()[0] == zs.UNMOUNTED:
            format_private(read, log)
        else:
            log("Unknown choice %r" % choice)

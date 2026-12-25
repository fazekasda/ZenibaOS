# SPDX-License-Identifier: Apache-2.0
#
# The screens the emulator's workflow check expects (emulator task E13b),
# drawn by our own shell on the unix port, like smoke_screens.py. smoke.nix
# puts workflow_walks.py in front of this file.
#
#   micropython -X heapsize=96M workflow_screens.py <src> <fakes> <volumes test dir> <apps>
#
# <apps> holds clock and minutely, as mkflash.py copies them to the badge. Each
# boot here starts from the state that the badge is in at the same point, and
# what a walk changes (the selection, a package) is checked here too.
import os
import sys
from collections import OrderedDict

import shellkit
from shellkit import A, B, C, DOWN, HOME, UP, board, check, h, press, run, shell, z

shellkit.EXTRA = shellkit.EXTRA + (
    "zeniba_wifiscan", "zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power",
    "zeniba_wifi_page", "zeniba_keyboard", "zeniba_display", "zeniba_device", "zeniba_power_page",
    "zeniba_time_page", "zeniba_profile", "zeniba_system")

BUTTONS = {"a": A, "b": B, "c": C, "up": UP, "down": DOWN, "home": HOME}


def files_of(folder, name):
    out = OrderedDict()
    for entry in sorted(os.listdir(folder)):
        path = folder + "/" + entry
        if entry == "__pycache__":
            continue
        if os.stat(path)[0] & 0x4000:
            out.update(files_of(path, name + "/" + entry))
        else:
            with open(path, "rb") as f:
                out[name + "/" + entry] = f.read()
    return out


FILES = files_of(sys.argv[4], "apps")
CLOCK = FILES["apps/clock/main.py"]
# The clock cut in half, as hwbench's H5.09 does.
BROKEN = OrderedDict((k, v) for k, v in FILES.items())
BROKEN["apps/clock/main.py"] = CLOCK[: len(CLOCK) // 2]


def without_minutely(files):
    return OrderedDict((k, v) for k, v in files.items() if "minutely" not in k)


def texts():
    return [o[3] for o in board._state["shown"] if o[0] == "text"]


def shot(name):
    for o in board._state["shown"]:
        if o[0] == "fill":
            print("SHOT F %d %d %d %d %d" % o[1:])
        else:
            print("SHOT T %d %d %d %d %s" % (o[1], o[2], o[4], o[5], o[3]))
    print("SHOT P " + name)


def drive(files, selection):
    """The public volume with the folders in the order of mkflash.py, which is
    the order that the launcher lists, and the saved selection."""
    dirs = [b"apps"]
    for path in files:
        parts = path.split("/")
        for i in range(2, len(parts)):
            folder = "/".join(parts[:i]).encode()
            if folder not in dirs:
                dirs.append(folder)
    dirs.append(b"assets")
    h.make_vendor_fat(OrderedDict((k.encode(), v) for k, v in files.items()), dirs)
    if selection is not None:
        b = shellkit.boot()
        b.st.save(*selection)
        h.down()


def boot(files=FILES, selection=None, held=0, private=None):
    """A boot with USB power and an unset clock, as the emulated badge has."""
    drive(files, selection)
    if private is not None:
        private()
    sh = shell(held=held, rtc_status=1)
    board._state["usb"] = True
    run(sh, 1500)
    return sh


def walk(sh, name, expected={}):
    """Presses the buttons and draws each screen. expected is {step: a text
    that the screen shows}."""
    for i, button in enumerate(WALKS[name].split(), 1):
        press(sh, BUTTONS[button.lstrip("~")])
        run(sh, 1500)
        if i in expected:
            check([t for t in texts() if expected[i] in t], "%s-%d shows %r: %r" % (name, i, expected[i], texts()))
        if not button.startswith("~"):
            shot("%s-%d" % (name, i))


def junk_private():
    """A private partition that is not erased and does not mount."""
    import zeniba_storage as zs

    bd = zs._bdev()
    bd.writeblocks(0, b"\x5a" * 8192)


h.case("H4.02: a settings volume that does not mount")
sh = boot(private=junk_private)
check(sh.mode == "launcher", "the launcher")
shot("unmounted")
walk(sh, "keep")
h.down()

h.case("H4.02: format it")
sh = boot(private=junk_private)
walk(sh, "format")
check("Boot apps and preferences" in " ".join(texts()), "formatted: %r" % texts())
h.down()

h.case("H5.02: choose the boot apps")
sh = boot()
shot("fresh")
walk(sh, "boot")
check([t for t in texts() if "Saved; applies" in t], "saved: %r" % texts())
h.down()

BOTH = ("clock", "minutely")

h.case("H5.05 to H5.07: both start, HOME, stop the worker, delete it")
sh = boot(selection=BOTH)
check(sh.mode == "app" and z.occupant(0) and z.occupant(1), "both start")
shot("both")
walk(sh, "wear")
check("Deleted minutely" in " ".join(texts()) and not z.occupant(1), "deleted: %r" % texts())
h.down()

h.case("H5.07: delete the package while its worker runs")
sh = boot(selection=BOTH)
walk(sh, "busy")
check("Deleted minutely" in " ".join(texts()) and not z.occupant(1), "deleted: %r" % texts())
h.down()

h.case("H5.11: C held with both saved")
sh = boot(selection=BOTH, held=C)
check(sh.mode == "recovery" and not sh.runtime, "recovery, no runtime")
shot("held")
h.down()

h.case("H5.10: a broken clock")
sh = boot(without_minutely(BROKEN), selection=("clock", None))
check(sh.mode == "launcher" and "failed to start" in sh.reason, "the reason: %r" % sh.reason)
# The unix port's stand-in for the runtime reports a line number of its own for
# this failure. The badge reports none, and the screens leave it out then. The
# check reads the badge's console line, which names the exception.
check(" at line " in sh.reason, "the stand-in's line number: %r" % sh.reason)
sh.reason = sh.reason.split(" at line ")[0]
sh.dirty = True
run(sh, 100)
shot("broken")
# The launcher names only the selected row, so each press is checked.
walk(sh, "broken", {1: "Storage and recovery", 2: "USB disk mode"})
h.down()

h.case("H5.13: the repaired clock shows the time")
sh = boot(without_minutely(FILES), selection=("clock", None))
check(sh.mode == "app", "the clock is in front")
board.rtc_set(CLOCK_SET)
for i in range(CLOCK_FRAMES):
    run(sh, 1000)
    shot("running" if i == 0 else "running.%02d" % i)
h.down()
h.finish("workflow_screens")

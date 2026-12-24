# SPDX-License-Identifier: Apache-2.0
#
# The screens the emulator smoke check expects (emulator task E05), drawn by
# our own shell on the unix port and never by the emulator. A shell fixture like
# experiment/candidate/test/console.py:
#
#   micropython -X heapsize=96M smoke_screens.py <src> <fakes> <volumes test dir> <apps>
#
# <apps> is the folder that mkflash.py copies into the image's apps/, so the
# launcher lists the same packages here and there. Prints the draw calls of
# each screen as SHOT lines for experiment/candidate/preview/replay.c.
import os
import sys

import shellkit
from shellkit import A, C, HOME, board, check, h, press, run, shell, volume

shellkit.EXTRA = shellkit.EXTRA + (
    "zeniba_wifiscan", "zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power",
    "zeniba_wifi_page", "zeniba_keyboard", "zeniba_display", "zeniba_device", "zeniba_power_page",
    "zeniba_time_page", "zeniba_profile", "zeniba_system")


def files_of(folder, name):
    out = {}
    for entry in os.listdir(folder):
        path = folder + "/" + entry
        if entry == "__pycache__":
            continue
        if os.stat(path)[0] & 0x4000:
            out.update(files_of(path, name + "/" + entry))
        else:
            with open(path, "rb") as f:
                out[name + "/" + entry] = f.read()
    return out


def shot(name):
    for o in board._state["shown"]:
        if o[0] == "fill":
            print("SHOT F %d %d %d %d %d" % o[1:])
        else:
            print("SHOT T %d %d %d %d %s" % (o[1], o[2], o[4], o[5], o[3]))
    print("SHOT P " + name)


h.case("first boot, the clock and HOME")
volume(files_of(sys.argv[4], "apps"))
# The emulated badge has USB power and a clock whose oscillator stopped.
sh = shell(rtc_status=1)
board._state["usb"] = True
run(sh, 500)
check(sh.mode == "launcher" and sh.items[sh.sel].label == "clock", "the launcher, clock selected")
shot("launcher")
press(sh, A)
run(sh, 1500)
check("clock not set" in [o[3] for o in board._state["shown"] if o[0] == "text"], "the clock says it is unset")
shot("clock-unset")
press(sh, HOME)
run(sh, 500)
check(sh.mode == "launcher", "HOME opens the launcher")
shot("launcher-home")
h.down()

h.case("recovery on a flash that was booted before")
# A volume with a saved selection, as the first emulator run leaves it: the
# boot shows both volumes as mounted.
volume(files_of(sys.argv[4], "apps"), selection=(None, None))
sh = shell(held=C, rtc_status=1)
run(sh, 500)
check(sh.mode == "recovery", "C held opens recovery")
shot("recovery")
h.down()
h.finish("smoke_screens")

# SPDX-License-Identifier: Apache-2.0
#
# The screens the emulator's disk mode test expects (emulator task E12), drawn
# by our own shell on the unix port, like smoke_screens.py:
#
#   micropython -X heapsize=96M disk_screens.py <src> <fakes> <volumes test dir> <apps>
#
# <apps> holds clock and the test app, as the badge's drive does after the copy.
# The test app draws its screen here from the same files.
import os
import sys
from collections import OrderedDict

import shellkit
from shellkit import A, DOWN, board, check, h, press, run, shell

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


h.case("the launcher with the copied app, and the app")
# The launcher lists apps as they were made on the drive: the clock came with the
# flash file, and the test app was copied later.
found = files_of(sys.argv[4], "apps")
files = OrderedDict((path, found[path]) for path in sorted(found))
h.make_vendor_fat(files, shellkit.dirs_of(files))
sh = shell(rtc_status=1)
board._state["usb"] = True
run(sh, 500)
check(sh.mode == "launcher" and sh.items[sh.sel].label == "clock", "the launcher, clock selected")
shot("disk-launcher")
press(sh, DOWN)
run(sh, 500)
check(sh.items[sh.sel].label == "Disk test", "the test app is next to the clock")
shot("disk-selected")
press(sh, A)
run(sh, 1500)
check("DISK TEST" in [o[3] for o in board._state["shown"] if o[0] == "text"], "the test app draws")
shot("disk-app")
h.down()
h.finish("disk_screens")

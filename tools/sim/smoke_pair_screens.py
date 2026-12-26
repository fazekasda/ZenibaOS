# SPDX-License-Identifier: Apache-2.0
#
# The shell's screens of the smoke check's pair-boot run, drawn by our own
# shell on the unix port like smoke_screens.py, with the same arguments. <apps>
# holds Citizen and the CTF app as ctf-drive has them, and both are in the boot
# slots. Citizen's own name card comes from smoke_ctf_screens.py.
import os
import sys

import shellkit
from shellkit import A, DOWN, HOME, FG, WK, board, check, h, press, run, shell, z

shellkit.EXTRA = shellkit.EXTRA + (
    "zeniba_wifiscan", "zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power",
    "zeniba_wifi_page", "zeniba_keyboard", "zeniba_display", "zeniba_device", "zeniba_power_page",
    "zeniba_time_page", "zeniba_profile", "zeniba_system")


def files_of(folder, name):
    out = {}
    for entry in os.listdir(folder):
        path = folder + "/" + entry
        if os.stat(path)[0] & 0x4000:
            out.update(files_of(path, name + "/" + entry))
        else:
            with open(path, "rb") as f:
                out[name + "/" + entry] = f.read()
    return out


def texts():
    return " ".join([o[3] for o in board._state["shown"] if o[0] == "text"])


def shot(name, *parts):
    check(all([p in texts() for p in parts]), "%s: %s" % (name, texts()))
    for o in board._state["shown"]:
        if o[0] == "fill":
            print("SHOT F %d %d %d %d %d" % o[1:])
        else:
            print("SHOT T %d %d %d %d %s" % (o[1], o[2], o[4], o[5], o[3]))
    print("SHOT P " + name)


def page(sh, name, *parts):
    """The Processes page. It shows how many events wait for the held Citizen
    (at most 8, or none), which depends on the moment of HOME. Each number is
    another frame."""
    queued = z.queued
    for n in range(9):
        z.queued = lambda slot: n
        sh.dirty = True
        run(sh, 100)
        shot(name + ".%d" % n if n else name, "held q%d" % n if n else "held", *parts)
    z.queued = queued


h.case("Citizen and the CTF worker in the boot slots")
h.make_private()
files = files_of(sys.argv[4], "apps")
h.make_vendor_fat(files, sorted(shellkit.dirs_of(files)))
shellkit.boot().st.save("citizen", "ctf")
h.down()
sh = shell(rtc_status=1)
board._state["usb"] = True
run(sh, 1000)
check(z.occupant(FG) and z.occupant(WK), "both slots run")
press(sh, HOME)
run(sh, 500)
check(sh.mode == "launcher", "HOME opens the launcher")
shot("pair-launcher", "Model Citizens")
# The presses of smoke.py.
for _ in range(2):
    press(sh, DOWN)
    run(sh, 500)
shot("pair-launcher-processes", "Processes")
check(sh.items[sh.sel].label == "Processes", "Processes is selected: %r" % ([i.label for i in sh.items],))
press(sh, A)
run(sh, 500)
page(sh, "pair-processes", "WK CTF Controls", "running independent")
# The same page while the worker loads. smoke.py waits for what differs.
phase = z.phase
queued = z.queued
z.phase = lambda slot: 1 if slot == WK else phase(slot)
z.queued = lambda slot: 0  # as in the first frame above
sh.dirty = True
run(sh, 100)
shot("pair-processes-starting", "WK CTF Controls", "starting independent")
z.phase = phase
z.queued = queued
press(sh, DOWN)
run(sh, 500)
page(sh, "pair-processes-worker", "WK CTF Controls", "running independent")
h.down()
h.finish("smoke_pair_screens")

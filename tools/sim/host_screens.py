# SPDX-License-Identifier: Apache-2.0
#
# The screens the emulator's host tests expect (emulator task E13a), drawn by
# our own shell on the unix port, like smoke_screens.py. usbipcheck.nix puts
# host_walks.py in front of this file.
#
#   micropython -X heapsize=96M host_screens.py <src> <fakes> <volumes test dir> <apps>
#
# <apps> holds clock and the test app, as the badge's drive does after the
# format test. The drive is built here as Linux leaves it: the folder Café in
# code page 437, then CLOCK, then the test app.
import os
import sys
from collections import OrderedDict

import shellkit
from shellkit import A, C, DOWN, HOME, UP, board, check, h, press, run, shell

shellkit.EXTRA = shellkit.EXTRA + (
    "zeniba_wifiscan", "zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power",
    "zeniba_wifi_page", "zeniba_keyboard", "zeniba_display", "zeniba_device", "zeniba_power_page",
    "zeniba_time_page", "zeniba_profile", "zeniba_system")

CAFE = b"Caf\x82"
BUTTONS = {"a": A, "c": C, "up": UP, "down": DOWN, "home": HOME}


def files_of(folder, prefix):
    out = []
    for entry in sorted(os.listdir(folder)):
        path = folder + "/" + entry
        if entry == "__pycache__":
            continue
        if os.stat(path)[0] & 0x4000:
            out += files_of(path, prefix + b"/" + entry.encode())
        else:
            with open(path, "rb") as f:
                out.append((prefix + b"/" + entry.encode(), f.read()))
    return out


def drive(wifi=None):
    """Writes the public volume and saves the boot selection "clock"."""
    apps = sys.argv[4]
    files = OrderedDict()
    dirs = [b"apps"]
    for source, name in (("clock", CAFE), ("clock", b"CLOCK"), ("disktest", b"disktest")):
        for path, data in files_of(apps + "/" + source, b"apps/" + name):
            files[path] = data
            parts = path.split(b"/")
            for i in range(2, len(parts)):
                folder = b"/".join(parts[:i])
                if folder not in dirs:
                    dirs.append(folder)
    dirs.append(b"assets")
    if wifi is not None:
        files[b"wifi.json"] = wifi
    h.make_vendor_fat(files, dirs)
    save()


def save():
    b = shellkit.boot()
    b.st.save("clock", None)
    h.down()


def shot(name):
    for o in board._state["shown"]:
        if o[0] == "fill":
            print("SHOT F %d %d %d %d %d" % o[1:])
        else:
            print("SHOT T %d %d %d %d %s" % (o[1], o[2], o[4], o[5], o[3]))
    print("SHOT P " + name)


def texts():
    return [o[3] for o in board._state["shown"] if o[0] == "text"]


def boot():
    sh = shell(rtc_status=1)
    board._state["usb"] = True
    run(sh, 500)
    return sh


def walk(sh, name, buttons, expected):
    """Presses the buttons and draws each screen. expected is {step: a text
    that the screen shows}."""
    for i, button in enumerate(buttons.split(), 1):
        before = list(board._state["shown"])
        press(sh, BUTTONS[button])
        run(sh, 1500)
        check(board._state["shown"] != before, "%s-%d: %s changes the screen" % (name, i, button))
        if i in expected:
            check([t for t in texts() if expected[i] in t], "%s-%d shows %r: %r" % (name, i, expected[i], texts()))
        shot("%s-%d" % (name, i))


h.case("after a host format: an empty drive and the saved selection")
h.make_vendor_fat({}, [])
save()
sh = boot()
check(sh.mode == "launcher" and "foreground 'clock' is missing" in sh.reason, "the launcher says why: %r" % sh.reason)
check(not [i for i in sh.items if i.pkg is not None], "no packages")
shot("host-formatted")
h.down()

h.case("the folders CLOCK and Caf\\x82, and the first broken wifi.json")
label, data, reason = BROKEN_WIFI[0]
drive(data.encode())
sh = boot()
check(sh.mode == "app" and "clock not set" in texts(), "the saved selection starts CLOCK: %r" % texts())
check(reason in sh.wifi.current()["reason"], "the reason: %r" % (sh.wifi.current()["reason"],))
shot("host-clock")
walk(sh, "names", NAMES_WALK, {
    1: ">Caf?", 2: "Rename this folder", 3: ">CLOCK", 5: "DISK TEST", 10: "Saved file malformed",
    11: ">Saved file", 13: ">Files", 14: "wifi.json", 15: "CLOCK", 16: ">Caf?", 17: "Name not readable"})
h.down()

for label, data, reason in BROKEN_WIFI[1:]:
    h.case("wifi.json: " + label)
    drive(data.encode())
    sh = boot()
    check(sh.mode == "app" and "clock not set" in texts(), "the clock starts: %r" % texts())
    check(reason in sh.wifi.current()["reason"], "the reason: %r" % (sh.wifi.current()["reason"],))
    walk(sh, label, WIFI_WALK, {7: "Saved file malformed", 8: ">Saved file", 11: "wifi.json"})
    h.down()

h.finish("host_screens")

# SPDX-License-Identifier: Apache-2.0
#
# The screens the emulator smoke check expects of the CTF image (task CTF32),
# drawn by our own shell and apps on the unix port and never by the emulator.
# The radio is tests/ctf/fake_znet.py, which the screens of a game that is off
# do not show.
#
#   micropython -X heapsize=96M smoke_ctf_screens.py <src> <fakes> <volumes test dir> <drive apps>
#
# <src> holds the shell as tufty2350-ctf has it, <drive apps> is the apps/
# folder of ctf-drive, which mkflash.py copies into the emulated drive. The
# button presses are those of smoke.py. Prints the draw calls of each screen as
# SHOT lines for experiment/candidate/preview/replay.c. A name with a number
# after a dot is another frame of the same moving screen.
import os
import sys

import fake_znet
import shellkit
from shellkit import A, B, DOWN, HOME, UP, FG, WK, board, check, h, press, run, shell, z

shellkit.EXTRA = shellkit.EXTRA + (
    "zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_power", "zeniba_wifi_page", "zeniba_keyboard",
    "zeniba_display", "zeniba_device", "zeniba_power_page", "zeniba_time_page", "zeniba_profile",
    "zeniba_system", "zeniba_ctfstore", "zeniba_mailbox")
NET = fake_znet.install(z, WK)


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


def clocked(files):
    """The CTF app's modules on the virtual clock, as in test_image.py. Without
    this a retry of Controls waits for the clock of the host."""
    for name in ("live.py", "main.py", "web.py", "worker.py"):
        raw = files["apps/ctf/" + name]
        check(raw.count(b"\n_ticks = time.ticks_ms\n") == 1, "no _ticks in " + name)
        files["apps/ctf/" + name] = raw.replace(b"\n_ticks = time.ticks_ms\n", b"\n_ticks = z._ticks_ms\n")
    return files


class Clock:
    """Citizen on the virtual clock, so that its name card moves."""

    def ticks_ms(self):
        return z._ticks_ms()

    def ticks_add(self, t, ms):
        return t + ms

    def ticks_diff(self, a, b):
        return a - b


_launch = z._launch


def launch(slot, gen, app):
    r = _launch(slot, gen, app)
    mods = z.modules(slot)
    if slot == FG and hasattr(mods.get("main"), "APP"):
        mods["main"].time = Clock()
    return r


z._launch = launch


def texts():
    return [o[3] for o in board._state["shown"] if o[0] == "text"]


def shot(name):
    for o in board._state["shown"]:
        if o[0] == "fill":
            print("SHOT F %d %d %d %d %d" % o[1:])
        elif o[0] == "text":
            print("SHOT T %d %d %d %d %s" % (o[1], o[2], o[4], o[5], o[3]))
        else:
            check(False, "a draw call that replay.c does not know: %r" % (o[0],))
    print("SHOT P " + name)


def tap(sh, mask):
    press(sh, mask)
    run(sh, 1000)


def expect(sh, name, *parts):
    t = " ".join(texts())
    check(all([p in t for p in parts]), "%s: %s" % (name, t))
    shot(name)


h.case("the CTF drive, with Citizen and the CTF worker in the boot slots")
h.make_private()
# The folders in the order in which mkflash.py makes them: it is the order of
# the launcher.
files = clocked(files_of(sys.argv[4], "apps"))
h.make_vendor_fat(files, sorted(shellkit.dirs_of(files)))
shellkit.boot().st.save("citizen", "ctf")
h.down()
NET[0] = fake_znet.shell_net(z)
sh = shell(rtc_status=1)
board._state["usb"] = True
run(sh, 1000)
check(z.occupant(FG) and z.occupant(WK), "both slots run")
# One loop of the name card's artwork.
seen = []
for _ in range(120):
    run(sh, 50)
    frame = repr(board._state["shown"])
    if frame not in seen:
        seen.append(frame)
        expect(sh, "name" if len(seen) == 1 else "name.%d" % (len(seen) - 1), "A TOPIC")
check(len(seen) > 1, "the name card moves (%d frames)" % len(seen))
tap(sh, B)
expect(sh, "games", "GAMES")
tap(sh, UP)
tap(sh, UP)
expect(sh, "games-ctf", "GAMES", "B PLAY")
tap(sh, B)
# The worker's answer to "hello": there is no game yet.
expect(sh, "ctf-off", "NO GAME YET")
tap(sh, HOME)
check(sh.mode == "launcher", "HOME opens the launcher")
labels = [i.label for i in sh.items]
check(labels[sh.sel] == "Model Citizens" and labels[sh.sel + 1] == "CTF Controls", "Citizen, then Controls (%r)" % (labels,))
tap(sh, DOWN)
expect(sh, "launcher-controls", "CTF Controls")
tap(sh, A)
run(sh, 2000)
expect(sh, "controls", "Start game")
tap(sh, UP)
tap(sh, UP)
expect(sh, "controls-rounds", ">Rounds", "6 of 6")
h.down()
h.finish("smoke_ctf_screens")

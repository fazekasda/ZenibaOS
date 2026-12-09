# SPDX-License-Identifier: Apache-2.0
#
# U03 fixture: boot selectors, clock setting and file browser
# (docs/settings-files.md).
#
#   micropython -X heapsize=96M setup.py <src> <fakes> <volumes test dir>
#
# Prints "setup: ok".
import os

import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HELD, HOME, UP, WK, board, check, clock_seconds, h,  # noqa: F401
                      last_shell_text, press, run, select, shell, volume, z)

# The boot unmounts the host root, so the shell cannot import a module from
# <src> later: shellkit.boot() imports the names in EXTRA fresh, before that.
TASK_MODULES = ("zeniba_prefs", "zeniba_files")
shellkit.EXTRA = shellkit.EXTRA + TASK_MODULES


def case_attach():
    h.case("attach: both modules attach and add rows 200, 210 and 220")
    volume(BASE, selection=("clock", None))
    sh = shell()
    check("zeniba_prefs" in sh.extensions and "zeniba_files" in sh.extensions,
          "both extensions attached (%r)" % (sh.extensions,))
    labels = [r[2] for r in sh.rows]
    check(labels == ["Boot apps", "Set clock", "Files", "USB disk mode", "Storage and recovery"],
          "rows in order (%r)" % (labels,))


def open_row(sh, label):
    """From anywhere: the launcher, then A on the row called label."""
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")
    check(select(sh, label), "launcher lists %r" % label)
    press(sh, A)


def choose(sh, field, value):
    """Steps the Boot apps selector field (0 FG, 1 WK) with A until it shows value."""
    scr = sh.screens["bootapps"][0]
    while scr.row != field:
        press(sh, DOWN)
    for _ in range(len(scr.opts[field])):
        if scr.values()[field] == value:
            return True
        press(sh, A)
    return scr.values()[field] == value


def save_boot(sh):
    scr = sh.screens["bootapps"][0]
    while scr.row != 2:
        press(sh, DOWN)
    press(sh, A)


def case_boot_selectors():
    h.case("boot apps: FG and WK chosen independently, None included, saved and booted")
    volume(BASE, selection=("clock", None))
    sh = shell()
    open_row(sh, "Boot apps")
    check(sh.mode == "bootapps", "Boot apps opens its screen (%r)" % sh.mode)
    scr = sh.screens["bootapps"][0]
    check(None in scr.opts[0] and None in scr.opts[1], "both selectors offer None")
    check(choose(sh, 0, "clock") and choose(sh, 1, "ticker"), "FG clock and WK ticker chosen")
    save_boot(sh)
    sh = shell()
    check(sh.logged.has("boot selection foreground='clock' worker='ticker'"), "the boot log shows the saved pair")
    check(z.occupant(FG) != 0 and z.occupant(WK) != 0, "both slots run after the reboot")
    open_row(sh, "Boot apps")
    check(choose(sh, 1, None), "WK None chosen")
    save_boot(sh)
    sh = shell()
    check(sh.logged.has("boot selection foreground='clock' worker=None"), "the boot log shows worker None")
    check(z.occupant(FG) != 0 and z.occupant(WK) == 0, "worker None leaves the slot free")


def case_clock():
    h.case("set clock: the clock app draws the new time; an invalid time is refused")
    volume(BASE, selection=("clock", None))
    sh = shell()
    calls = []
    real = board.rtc_set

    def spy(text):
        calls.append(text)
        return real(text)

    board.rtc_set = spy
    try:
        open_row(sh, "Set clock")
        check(sh.mode == "setclock", "Set clock opens its screen")
        scr = sh.screens["setclock"][0]
        scr.t = [2026, 2, 30, 12, 0, 0]
        scr.cur = 5
        press(sh, A)
        check(calls == [], "an invalid time never reaches rtc_set (%r)" % (calls,))
        check(board.rtc()[1][:3] == (2026, 12, 9), "the RTC keeps its date")
        scr.t = [2030, 1, 2, 3, 4, 5]
        scr.cur = 5
        press(sh, A)
        check(calls == ["2030-01-02 03:04:05"], "rtc_set called once with the new time (%r)" % (calls,))
    finally:
        board.rtc_set = real
    t0 = z._ticks_ms()
    check(sh.resume(), "the held clock resumes")
    run(sh, 2500)
    seen = clock_seconds(since=t0)
    check(any(s.startswith("03:04:0") for s in seen), "the clock draws the new time (%r)" % (seen[:3],))


case_attach()
case_boot_selectors()
case_clock()
h.finish("setup")

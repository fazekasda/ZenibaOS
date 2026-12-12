# SPDX-License-Identifier: Apache-2.0
#
# SET00 fixture: the settings shell contract in zeniba_shell.py
# (docs/launcher.md, "Input, idle and the backlight") on the pinned unix
# port: opted-in navigation repeat, idle time, the mode-preserving auto
# blank and its wake press, the backlight of recovery and disk mode and
# the wearer's level.
#
#   micropython -X heapsize=96M settings_shell.py <src> <fakes> <volumes test dir>
#
# shellkit.py describes the arguments and the helpers. Extensions are
# objects with an attach() put into sys.modules under the names in
# zeniba_shell.EXTENSIONS, as in seams.py. Holds come from
# _zeniba_board._hold(), which reports a press with its button held and
# the release at a later poll, as the input service does. Prints
# "settings_shell: ok".
import sys

from shellkit import (A, B, BASE, C, DOWN, FG, HELD, HOME, RUNNING, UP, WIFI, WK, board, check, clock_seconds,  # noqa: F401
                      dev, ev, h, press, run, select, shell, shell_frames, stuck, volume, worker_out, z)

EXT_NAMES = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")
BOOT_LEVEL = 230


class Ext:
    def __init__(self, attach):
        self.attach = attach


def install(**exts):
    for name in EXT_NAMES:
        sys.modules.pop(name, None)
    for name, attach in exts.items():
        sys.modules[name] = Ext(attach)


class Page:
    """A settings page stand-in: UP and DOWN change a pending value, A
    opens `next_mode` if set, HOME returns to the launcher. Records every
    key with Shell.repeating."""

    def __init__(self, repeat=0, awake=False):
        self.repeat = repeat
        self.awake = awake
        self.keys = []
        self.value = 0
        self.draws = 0
        self.next_mode = None

    def draw(self, sh):
        self.draws += 1
        sh.clear()
        sh.text(2, 1, "PAGE %d" % self.value)
        sh.present()

    def key(self, sh, keys):
        self.keys.append((keys, sh.repeating, z._ticks_ms()))
        if keys & UP:
            self.value += 1
        elif keys & DOWN:
            self.value -= 1
        elif keys & A and self.next_mode:
            sh.open_screen(self.next_mode)
        elif keys & HOME:
            sh.open_launcher("")


PAGES = {}
HOOKS = {"blank": 0, "wake": []}


def settings(sh):
    PAGES.clear()
    PAGES.update(plain=Page(), rep=Page(repeat=UP | DOWN | A | C | B | HOME), rep2=Page(repeat=UP | DOWN),
                 live=Page(awake=True), maybe=Page(awake=lambda s: PAGES["maybe"].value > 0),
                 blank=Page(), sleep=Page())
    for mode, page in PAGES.items():
        sh.add_screen(mode, page)
    sh.add_row(250, "Settings", lambda s, k: s.open_screen("rep"), "Settings")
    HOOKS["blank"] = 0
    HOOKS["wake"] = []

    def on_blank():
        HOOKS["blank"] += 1

    def on_wake(why):
        HOOKS["wake"].append(why)

    sh.on("blank", on_blank)
    sh.on("wake", on_wake)


def levels():
    """Backlight levels set from now on, in order."""
    out = []
    real = board.backlight

    def spy(level):
        out.append(level)
        real(level)

    board.backlight = spy
    return out


def boot(files=BASE, selection=("clock", "ticker"), wifi=None, **board_state):
    install(zeniba_prefs=settings)
    volume(files, selection, wifi=wifi)
    sh = shell(**board_state)
    check("zeniba_prefs" in sh.extensions, "the test settings extension attached")
    return sh


def hold(sh, mask, ms, extra=10):
    board._hold(mask, ms)
    run(sh, ms + extra)


def keys_of(page):
    return [k[0] for k in page.keys]


# ---- cases ----


def case_inert():
    h.case("inert: no repeat, no blank and no backlight change without a consumer")
    install()
    volume(BASE, ("clock", "ticker"))
    sh = shell()
    check("blank" in sh.hooks and "wake" in sh.hooks, "the blank and wake events exist")
    check(sh.auto_blank_ms == 0 and sh.level is None and not sh.blanked, "auto blank off, no wearer level")
    lv = levels()
    run(sh, 60000)
    check(not sh.blanked and lv == [] and board._state["backlight"] == BOOT_LEVEL,
          "a minute idle: the panel stays at the board's level (%r)" % (lv,))
    out = z.modules(FG)["main"].OUT[2]
    hold(sh, A, 1500)
    check(out == [A], "an app gets one event for a held button: no global repeat (%r)" % (out,))
    press(sh, HOME)
    sel = sh.sel
    hold(sh, DOWN, 1500)
    check(sh.sel == (sel + 1) % len(sh.items), "the launcher moves one row for a held DOWN (%d -> %d)" % (sel, sh.sel))
    h.down()


def case_repeat():
    h.case("repeat: only an opted-in screen, only A, C, UP and DOWN, after the delay")
    sh = boot()
    press(sh, HOME)
    sh.open_screen("plain")
    hold(sh, UP, 1500)
    check(keys_of(PAGES["plain"]) == [UP], "a screen without a repeat mask gets one key (%r)" % (PAGES["plain"].keys,))
    sh.open_screen("rep")
    page = PAGES["rep"]
    t0 = z._ticks_ms()
    hold(sh, UP, 1000)
    got = page.keys
    reps = [k for k in got if k[1]]
    check(got and got[0][0] == UP and not got[0][1], "the press itself is not marked repeating")
    check(reps and all(k[0] == UP for k in reps), "UP repeats on an opted-in screen (%d)" % len(reps))
    check(reps and reps[0][2] - t0 >= 400, "the first repeat comes after 400 ms (%r)"
          % ([k[2] - t0 for k in reps[:1]],))
    check(5 <= len(reps) <= 6, "then every 120 ms while held (%d in 1000 ms)" % len(reps))
    check(page.value == 1 + len(reps), "each repeat is a key (%d)" % page.value)
    n = len(page.keys)
    run(sh, 1000)
    check(len(page.keys) == n, "the repeat stops at the release (%d -> %d)" % (n, len(page.keys)))
    check(not sh.repeating, "repeating is only set inside a repeated key()")
    for mask, name in ((B, "B"), (HOME, "HOME")):
        page.keys = []
        if mask == HOME:
            sh.open_screen("rep")
        hold(sh, mask, 1000)
        check(keys_of(page) == [mask], "%s never repeats, even when the mask names it (%r)" % (name, page.keys))
        sh.open_screen("rep")
    page.keys = []
    hold(sh, UP | DOWN, 1000)
    check(keys_of(page) == [UP | DOWN], "two buttons pressed together do not repeat (%r)" % (page.keys,))
    h.down()

    h.case("repeat: never on a screen entered by the held press")
    sh = boot()
    press(sh, HOME)
    check(select(sh, "Settings"), "Settings listed")
    hold(sh, A, 1500)
    check(sh.mode == "rep" and PAGES["rep"].keys == [],
          "A held on the launcher opens the page, which gets no key from it (%r)" % (PAGES["rep"].keys,))
    page = PAGES["rep"]
    page.next_mode = "rep2"
    hold(sh, A, 1500)
    check(sh.mode == "rep2" and keys_of(page) == [A] and PAGES["rep2"].keys == [],
          "no repeat on a screen entered by the held press (%r %r)" % (page.keys, PAGES["rep2"].keys))
    page.next_mode = "rep"
    sh.open_screen("rep")
    page.keys = []
    hold(sh, A, 1500)
    check(keys_of(page) == [A], "no repeat on a screen entered by the held press, same mode reopened (%r)"
          % (page.keys,))
    h.down()


def case_idle():
    h.case("idle: button edges and touch() are activity")
    sh = boot()
    run(sh, 500)
    check(sh.idle_ms() >= 500, "idle grows (%d)" % sh.idle_ms())
    press(sh, A)
    check(sh.idle_ms() <= 10, "a press resets it (%d)" % sh.idle_ms())
    run(sh, 300)
    sh.touch()
    check(sh.idle_ms() == 0, "touch() resets it")
    for bad in (-1, "x", 1.5):
        try:
            sh.set_auto_blank(bad)
            check(False, "set_auto_blank accepted %r" % (bad,))
        except ValueError:
            pass
    for bad in (0, 256, "x", None):
        try:
            sh.set_level(bad)
            check(False, "set_level accepted %r" % (bad,))
        except ValueError:
            pass
    check(sh.level is None, "a refused level changes nothing")
    h.down()


def case_blank_app():
    h.case("auto blank over a running app: nothing stops, the wake press is consumed")
    sh = boot(wifi=WIFI)
    run(sh, 1500)
    check(sh.mode == "app" and z.phase(FG) == RUNNING and z.occupant(WK) and sh.svc is not None,
          "clock, ticker and the network run")
    fg, wk, net = z.occupant(FG), z.occupant(WK), sh.net_note
    out = z.modules(FG)["main"].OUT[2]
    shell_n = len(shell_frames())
    lv = levels()
    sh.set_auto_blank(2000)
    run(sh, 1900)
    check(not sh.blanked, "not before auto_blank_ms")
    ticks = worker_out()[0]
    t_blank = z._ticks_ms()
    run(sh, 1100)
    check(sh.blanked and lv == [0] and board._state["backlight"] == 0, "the backlight goes off (%r)" % (lv,))
    check(HOOKS["blank"] == 1 and ev(sh, "auto_blank") is not None, "the blank hook and event")
    check(sh.mode == "app" and len(shell_frames()) == shell_n, "the mode stays app and the shell draws nothing")
    run(sh, 3000)
    check(z.occupant(FG) == fg and z.phase(FG) == RUNNING and clock_seconds(since=t_blank),
          "the foreground keeps running and drawing")
    check(z.occupant(WK) == wk and worker_out()[0] > ticks, "the worker keeps running")
    check(sh.svc is not None and sh.net_note == net and not any(e[0] == "leave" for e in dev.log),
          "the network is left alone (%r)" % (sh.net_note,))
    press(sh, A)
    check(not sh.blanked and lv[-1] == BOOT_LEVEL, "a press lights the panel at the board's level (%r)" % (lv,))
    check(out == [], "the wake press is consumed: the app gets nothing (%r)" % (out,))
    check(HOOKS["wake"] == ["press"], "the wake hook (%r)" % (HOOKS["wake"],))
    press(sh, A)
    check(out == [A], "the next press reaches the app (%r)" % (out,))
    sh.set_level(100)
    check(lv[-1] == 100, "set_level applies the level at once")
    run(sh, 2100)
    check(sh.blanked, "blank again")
    press(sh, HOME)
    check(not sh.blanked and lv[-1] == 100, "wake restores the wearer's level (%r)" % (lv,))
    run(sh, 50)
    check(sh.mode == "app" and z.phase(FG) == RUNNING, "a HOME wake press is consumed too: the app is not held")
    h.down()

    h.case("auto blank over a held app and the launcher: the hold and the row stay")
    sh = boot()
    press(sh, HOME)
    check(sh.mode == "launcher" and z.phase(FG) == HELD, "the clock is held")
    press(sh, DOWN)
    sel = sh.sel
    sh.set_auto_blank(1000)
    hold(sh, UP, 2000)
    check(not sh.blanked, "no blank while a button is held")
    sel = sh.sel
    run(sh, 1100)
    check(sh.blanked, "blank once released and idle")
    press(sh, DOWN)
    check(not sh.blanked and sh.sel == sel and sh.mode == "launcher" and z.phase(FG) == HELD,
          "the wake press moves nothing and the clock stays held (%d %d)" % (sel, sh.sel))
    h.down()


def case_blank_screen():
    h.case("auto blank on a settings page: pending edits and the frame stay")
    sh = boot()
    press(sh, HOME)
    sh.open_screen("rep")
    page = PAGES["rep"]
    press(sh, UP)
    press(sh, UP)
    sh.set_auto_blank(1000)
    draws, n = page.draws, len(shell_frames())
    run(sh, 1100)
    check(sh.blanked and sh.mode == "rep", "the page blanks in place")
    check(page.draws == draws and len(shell_frames()) == n, "no frame drawn for the blank")
    hold(sh, UP, 1500)
    check(not sh.blanked and page.value == 2 and len(page.keys) == 2,
          "the wake press is consumed and does not repeat (%d %r)" % (page.value, page.keys))
    check(sh.mode == "rep", "the same page is back")
    h.down()

    h.case("auto blank: awake pages, keep_awake(), a deletion and U04's screens stay lit")
    sh = boot()
    press(sh, HOME)
    sh.set_auto_blank(1000)
    for mode, why in (("live", "an awake page"), ("blank", "U04's blank mode"), ("sleep", "U04's sleep mode")):
        sh.open_screen(mode)
        run(sh, 2000)
        check(not sh.blanked, "%s never blanks" % why)
    sh.open_screen("maybe")
    PAGES["maybe"].value = 1
    run(sh, 2000)
    check(not sh.blanked, "an awake page never blanks while awake(shell) is true")
    PAGES["maybe"].value = 0
    run(sh, 1100)
    check(sh.blanked, "and blanks once it is false")
    PAGES["maybe"].value = 1
    run(sh, 10)
    check(not sh.blanked and HOOKS["wake"][-1] == "screen", "an awake page lights a blanked panel again")
    PAGES["maybe"].value = 0
    sh.keep_awake("preview")
    run(sh, 2000)
    check(not sh.blanked, "keep_awake() holds the panel lit")
    sh.keep_awake("preview", False)
    run(sh, 1100)
    check(sh.blanked, "released, it blanks")
    sh.keep_awake("preview")
    run(sh, 10)
    check(not sh.blanked, "keep_awake() lights a blanked panel")
    sh.keep_awake("preview", False)
    sh.busy_begin()
    run(sh, 2000)
    check(not sh.blanked, "no blank while a deletion is open")
    sh.busy_end()
    h.down()


def case_bright():
    h.case("backlight: recovery and its confirmation at 230, the wearer's level back after")
    sh = boot()
    sh.set_level(90)
    sh.set_auto_blank(1000)
    lv = levels()
    press(sh, HOME)
    check(select(sh, "Storage and recovery"), "recovery listed")
    press(sh, A)
    check(sh.mode == "recovery" and lv and lv[-1] == BOOT_LEVEL, "recovery at 230 (%r)" % (lv,))
    run(sh, 3000)
    check(not sh.blanked, "recovery never blanks")
    labels = [i[0] for i in sh.recovery_items]
    for _ in range(labels.index("Format the app volume")):
        press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "confirm" and board._state["backlight"] == BOOT_LEVEL, "the erase confirmation at 230")
    run(sh, 3000)
    check(not sh.blanked, "the erase confirmation never blanks")
    press(sh, A)
    check(sh.mode == "recovery", "cancelled")
    labels = [i[0] for i in sh.recovery_items]
    for _ in range((labels.index("Open the launcher") - sh.sel) % len(labels)):
        press(sh, DOWN)
    press(sh, A)
    run(sh, 10)
    check(sh.mode == "launcher" and lv[-1] == 90, "leaving recovery restores the wearer's level (%r)" % (lv,))
    h.down()

    h.case("backlight: USB disk mode at 230, refused, then the wearer's level")
    sh = boot()
    sh.set_level(90)
    lv = levels()
    undo = stuck(WK)
    try:
        press(sh, HOME)
        check(select(sh, "USB disk mode"), "disk mode listed")
        press(sh, A)
    finally:
        undo()
    run(sh, 10)
    check(BOOT_LEVEL in lv, "disk mode at 230 (%r)" % (lv,))
    check(sh.mode == "launcher" and lv[-1] == 90, "after the refusal the wearer's level is back (%r)" % (lv,))
    h.down()

    h.case("backlight: recovery at boot at 230")
    install(zeniba_prefs=settings)
    volume(BASE, ("clock", "ticker"))
    board._reset()
    lv = levels()
    sh = shell(held=board.C)
    check(sh.mode == "recovery" and lv and lv[-1] == BOOT_LEVEL, "gesture recovery at 230 (%r)" % (lv,))
    h.down()


REAL_BACKLIGHT = board.backlight
for case in (case_inert, case_repeat, case_idle, case_blank_app, case_blank_screen, case_bright):
    try:
        case()
    finally:
        board.backlight = REAL_BACKLIGHT
install()
h.finish("settings_shell")

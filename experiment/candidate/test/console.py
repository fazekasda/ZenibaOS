# SPDX-License-Identifier: Apache-2.0
#
# UI01 fixture: what the firmware screens and apps/clock draw
# (docs/console-design.md). Every screen is reached through the shell with
# button presses, or drawn by the shell after its state is set to a worst
# case, and the fill() and text() calls of the presented frame are checked:
#
#   micropython -X heapsize=96M console.py <src> <fakes> <volumes test dir>
#
# Prints "console: ok". With ZENIBA_SHOTS set it also prints those calls,
# one "SHOT" line each, which preview/ replays through the badge's C font.
import os
import sys

import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HOME, UP, WIFI, WK, board, check, dev, disk_boot, h,  # noqa: F401
                      last_shell_text, press, rp2, run, select, shell, stuck, to_recovery, volume, z)

TASK_MODULES = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")
shellkit.EXTRA = shellkit.EXTRA + TASK_MODULES
with open(sys.argv[1] + "/apps/clock/main.py", "rb") as _f:
    CLOCK_APP = _f.read()
SHOTS = os.getenv("ZENIBA_SHOTS")

W, H = 160, 120
NAVY, RAIL, FOCUS, KEY, DANGER = 0x0064, 0x116C, 0x47BD, 0xFE8B, 0xFBAD
LONG = "conference-badge-companion-with-a-very-long-name-01"  # 51 bytes, the limit
FILES = dict(BASE)
FILES["apps/clock/main.py"] = CLOCK_APP
FILES["apps/%s/main.py" % LONG] = CLOCK_APP
FILES["apps/%s/data-with-an-equally-long-file-name.bin" % LONG] = b"x" * 5000
FILES["apps/%s/app.json" % LONG] = b'{"foreground": "main.py", "worker": "bg.py"}'
FILES["apps/%s/bg.py" % LONG] = shellkit.TICKER

SEEN = []


# ---- reading a frame ----

def box(op):
    """(x0, y0, x1, y1) of the pixels an operation can touch."""
    if op[0] == "fill":
        return op[1], op[2], op[1] + op[3], op[2] + op[4]
    return op[1], op[2], op[1] + (len(op[3]) * 6 - 1) * op[4], op[2] + 7 * op[4]


def meets(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def inside(a, b):
    return b[0] <= a[0] and b[1] <= a[1] and a[2] <= b[2] and a[3] <= b[3]


def luminance(c):
    total = 0
    for value, top, weight in ((c >> 11, 31, 0.2126), (c >> 5 & 63, 63, 0.7152), (c & 31, 31, 0.0722)):
        v = value / top
        total += weight * (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4)
    return total


def contrast(a, b):
    a, b = luminance(a), luminance(b)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def faults(ops):
    """What is wrong with a frame whatever screen it shows: drawing outside
    the panel, text over text or across the edge of its background, text
    painted over, low contrast, and characters the font does not have."""
    out = []
    if not ops or ops[0][:5] != ("fill", 0, 0, W, H):
        return ["the frame does not start with a full clear"]
    texts = []
    for i, op in enumerate(ops):
        b = box(op)
        if not inside(b, (0, 0, W, H)):
            out.append("outside the panel: %r" % (op,))
        if op[0] == "fill":
            out += ["painted over: %r" % (t,) for t in texts if meets(box(t), b)]
            continue
        s = op[3]
        if not s or [c for c in s if not " " <= c <= "~"]:
            out.append("not printable: %r" % (s,))
        out += ["overlap: %r %r" % (t[3], s) for t in texts if meets(box(t), b)]
        under = [f for f in ops[:i] if f[0] == "fill" and meets(box(f), b)][-1]
        if not inside(b, box(under)):
            out.append("across an edge: %r" % (op,))
        elif contrast(op[5], under[5]) < 4.5:
            out.append("contrast %.1f: %r" % (contrast(op[5], under[5]), op))
        texts.append(op)
    return out


def shown():
    return board._state["shown"]


def texts():
    return [o[3] for o in shown() if o[0] == "text"]


def strip(y=109):
    """The key strip as (cap, action, cap colour)."""
    t = [o for o in shown() if o[0] == "text" and o[2] == y + 2]
    caps = [o for o in shown() if o[0] == "fill" and o[2] == y + 1 and o[4] == 9]
    return [(t[i][3], t[i + 1][3], caps[i // 2][5]) for i in range(0, len(t), 2)]


def labels(y=109):
    return [s[:2] for s in strip(y)]


def focus():
    """The texts on the one full-width focus bar."""
    bars = [o for o in shown() if o[0] == "fill" and o[5] == FOCUS and o[1] == 0 and o[3] == W]
    if len(bars) != 1:
        return None
    return [o[3] for o in shown() if o[0] == "text" and inside(box(o), box(bars[0]))]


def band(color):
    """The text of the message band in color, "" without one."""
    bars = [o for o in shown() if o[0] == "fill" and o[5] == color and o[1] == 0 and o[3] == W and 11 < o[2] < 109]
    return " ".join(o[3] for o in shown() if o[0] == "text" and bars and inside(box(o), box(bars[-1])))


def shot(name):
    ops = shown()
    bad = faults(ops)
    check(not bad, "%s: inside the panel, no overlap, readable (%r)" % (name, bad[:2]))
    SEEN.append(name)
    if SHOTS:
        for o in ops:
            if o[0] == "fill":
                print("SHOT F %d %d %d %d %d" % o[1:])
            else:
                print("SHOT T %d %d %d %d %s" % (o[1], o[2], o[4], o[5], o[3]))
        print("SHOT P " + name)


def list_screen(name):
    """shot() of a screen with one selected row."""
    shot(name)
    f = focus()
    check(f is not None and f[0][:1] == ">" and len([s for s in texts() if s[:1] == ">"]) == 1,
          "%s: one full-width focus bar, and its row alone starts with > (%r)" % (name, f))


def open_row(sh, label):
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")
    check(select(sh, label), "launcher lists %r" % label)
    press(sh, A)


def redraw(sh):
    sh.dirty = True
    run(sh, 5)


# ---- cases ----

def case_launcher():
    h.case("launcher: rows, roles, position, keys that follow the worker slot")
    volume(FILES, wifi=WIFI)
    dev.RADIO["up_after"] = 0
    sh = shell()
    run(sh, 100)
    n = len(sh.items)
    list_screen("launcher-first-boot")
    check(select(sh, "clock"), "clock listed")
    list_screen("launcher")
    check(focus() == [">clock", "FG"], "the row shows its name and role (%r)" % (focus(),))
    check("%d/%d" % (sh.sel + 1, n) in texts(), "the masthead shows the position in the list (%r)" % (texts()[:2],))
    check("W:-" in texts() and "N:up" in texts(), "the status line shows the worker and the link (%r)" % (texts(),))
    check(labels() == [("A", "OPEN"), ("C", "RESCAN")], "keys of a foreground app (%r)" % (labels(),))
    check(select(sh, "Ticker"), "Ticker listed")
    check(labels() == [("B", "WORKER"), ("C", "RESCAN")], "keys of a worker with the slot free (%r)" % (labels(),))
    press(sh, B)
    list_screen("launcher-worker-started")
    check(band(RAIL) == "Worker Ticker running" and not band(DANGER), "a started worker is reported as a result, "
          "not as an error (%r)" % (texts(),))
    check("W:Ticker" in texts(), "the status line names the worker")
    check(labels() == [("B", "BUSY"), ("C", "RESCAN")] and strip()[0][2] != KEY,
          "B is dim and says BUSY while a worker holds the slot (%r)" % (strip(),))
    check(select(sh, "Combo"), "Combo listed")
    check(labels() == [("A", "OPEN"), ("B", "BUSY"), ("C", "RESCAN")], "keys of a combined package (%r)" % (labels(),))
    press(sh, B)
    list_screen("launcher-busy")
    check(band(DANGER) == "Worker slot busy: Ticker", "the refusal is an error band (%r)" % (texts(),))
    check(select(sh, "eink"), "eink listed")
    list_screen("launcher-incompatible")
    check(labels() == [("C", "RESCAN")], "no key offers to open an incompatible package (%r)" % (labels(),))
    check(select(sh, LONG), "the long name is listed")
    list_screen("launcher-long-name")
    f = focus()
    check(f[0] == ">" + LONG[:17] + ".." and f[1] == "FG+WK", "a long name is cut with .. before its role (%r)" % (f,))
    check(LONG in "".join(texts()).replace("apps/", ""), "the detail line has the whole name (%r)" % (texts(),))
    check(select(sh, "Storage and recovery"), "the last row")
    list_screen("launcher-last-row")
    check("%d/%d" % (n, n) in texts(), "an off-screen list still tells the position")
    check(labels() == [("A", "SELECT"), ("C", "RESCAN")], "keys of a system row (%r)" % (labels(),))
    h.case("launcher: the longest notices and message together")
    sh.reason = "An app did not stop; USB disk mode was refused." + " And more." * 9
    sh.worker_note = LONG + " failed to start: RuntimeError at line 1234"
    sh.wk_gen = 0
    sh.net_note = "network unavailable (RuntimeError)"
    sh.message = "cannot register: OSError(19, 'a driver message that goes on and on and on')"
    for i in range(n):
        press(sh, DOWN, 1)
        if faults(shown()) or not focus():
            break
    list_screen("launcher-crowded")
    check([s for s in texts() if s.endswith("..")], "text that was cut says so")
    h.down()


def case_failures():
    h.case("launcher: a worker and an app that failed say where")
    volume(FILES, ("raiser", "badworker"))
    sh = shell()
    list_screen("launcher-both-failed")
    t = last_shell_text()
    check("raiser failed to start: ValueError at line 5" in t, "the app's line is readable (%r)" % t)
    check("badworker failed to start: RuntimeError at line 6" in t, "the worker's line is readable (%r)" % t)
    h.down()


def case_processes():
    h.case("processes: both slots, the keys that apply, results and refusals")
    volume(FILES, ("clock", "ticker"))
    sh = shell()
    open_row(sh, "Processes")
    list_screen("processes")
    check(labels() == [("A", "RESUME"), ("B", "STOP"), ("C", "BACK")], "a held app can resume or stop (%r)" % (labels(),))
    press(sh, DOWN)
    check(labels()[0] == ("B", "STOP"), "a worker can only be stopped (%r)" % (labels(),))
    undo = stuck(WK)
    try:
        press(sh, B)
    finally:
        undo()
    list_screen("processes-refused")
    check("did not stop" in band(DANGER), "a refused stop is an error band (%r)" % (texts(),))
    press(sh, B)
    list_screen("processes-stopped")
    check(band(RAIL).startswith("Stopped #"), "a stop is reported as a result (%r)" % (texts(),))
    check(labels() == [("C", "BACK"), ("HOME", "BACK")], "nothing to stop in a free slot (%r)" % (labels(),))
    h.down()
    h.case("processes: the longest names and generations")
    volume(FILES, (LONG, None))
    sh = shell()
    open_row(sh, "Processes")
    fg = sh.procs[FG]
    gen = fg.gen
    sh.procs[WK] = type(fg)(gen, LONG, LONG, "worker", gen)
    real = z.occupant, z.phase, z.queued
    z.occupant, z.phase, z.queued = (lambda s: gen), (lambda s: 3 if s == FG else 2), (lambda s: 8)
    try:
        redraw(sh)
        list_screen("processes-long-names")
        check(focus()[1] == "#%d" % gen, "a long name does not push the instance number out (%r)" % (focus(),))
        check("held q8" in texts(), "the queued events are shown (%r)" % (texts(),))
    finally:
        z.occupant, z.phase, z.queued = real
        sh.procs[WK] = None
    h.down()


def case_settings():
    h.case("boot apps and set clock")
    volume(FILES, ("clock", "ticker"))
    sh = shell()
    open_row(sh, "Boot apps")
    list_screen("boot-apps")
    check(focus() == [">FG: clock"] and labels()[:2] == [("A", "NEXT"), ("B", "PREV")], "A and B step the choice (%r %r)"
          % (focus(), labels()))
    scr = sh.screens["bootapps"][0]
    while scr.values()[0] != LONG:
        press(sh, A)
    press(sh, DOWN)
    press(sh, DOWN)
    check(labels()[:2] == [("A", "SAVE"), ("B", "SAVE")], "both save on the Save row (%r)" % (labels(),))
    press(sh, A)
    list_screen("boot-apps-saved")
    check(band(RAIL) == "Saved; applies at the next boot.", "the save is confirmed (%r)" % (texts(),))
    scr.message = "Not saved: OSError(28, 'No space left on device, and the reason goes on')"
    redraw(sh)
    list_screen("boot-apps-error")
    check(band(DANGER).startswith("Not saved"), "a failed save is an error band")
    open_row(sh, "Set clock")
    scr = sh.screens["setclock"][0]
    names = []
    for i in range(6):
        shot("set-clock-%d" % (i + 1))
        cursor = [o for o in shown() if o[0] == "fill" and o[5] == FOCUS and o[4] == 18]
        on = [o[3] for o in shown() if o[0] == "text" and cursor and inside(box(o), box(cursor[0]))]
        want = ("%04d" if i == 0 else "%02d") % scr.t[i]
        check(len(cursor) == 1 and on == [want], "the cursor is on field %d (%r, %r)" % (i + 1, on, want))
        names.append(labels()[:2])
        if i < 5:
            press(sh, A)
    check(names[0] == [("A", "NEXT"), ("B", "BACK")] and names[1] == [("A", "NEXT"), ("B", "PREV")]
          and names[5] == [("A", "SET"), ("B", "PREV")], "A and B name what they do on each field (%r)" % (names,))
    press(sh, A)
    shot("set-clock-done")
    check(band(RAIL).startswith("Clock set to"), "the set is confirmed (%r)" % (texts(),))
    scr.t = [2026, 2, 30, 12, 0, 0]
    press(sh, A)
    shot("set-clock-refused")
    check(band(DANGER).endswith("the clock was not set."), "a refusal is a whole error band (%r)" % (texts(),))
    h.down()


def case_files():
    h.case("files: path, page, sizes, long names and the delete confirmation")
    volume(FILES, ("clock", "ticker"))
    sh = shell()
    open_row(sh, "Files")
    list_screen("files-root")
    scr = sh.screens["files"][0]

    def goto(name):
        for _ in range(len(scr.entries)):
            if scr.entries[scr.sel][0] == name:
                return True
            press(sh, DOWN)
        return False

    check(goto(b"apps"), "apps listed")
    check(labels()[0] == ("A", "OPEN") and ("B", "DELETE") not in labels(), "apps itself offers no delete")
    press(sh, A)
    check(labels()[0] == ("A", "UP"), "A on .. goes up (%r)" % (labels(),))
    check(goto(b"clock"), "clock listed")
    list_screen("files-apps")
    check(labels() == [("A", "OPEN"), ("B", "DELETE"), ("C", "UP")], "an app folder can be deleted (%r)" % (labels(),))
    check(goto(LONG.encode()), "long folder listed")
    list_screen("files-long-name")
    check(LONG in "".join(texts()), "the detail lines hold the whole name (%r)" % (texts(),))
    press(sh, A)
    check(goto(b"data-with-an-equally-long-file-name.bin"), "long file listed")
    list_screen("files-file")
    check(focus()[0].endswith(".. 5K") and len(focus()[0]) == 26, "the size stays beside a cut name (%r)" % (focus(),))
    check([s for s in texts() if s.startswith("..") and s.endswith("e-01")], "a long path keeps its end (%r)" % (texts(),))
    check(("A", "OPEN") not in labels(), "a file offers no open")
    press(sh, A)
    list_screen("files-refused")
    check(band(DANGER) == "Read-only", "the refusal is an error band")
    press(sh, C)
    check(goto(b"clock"), "clock listed")
    press(sh, B)
    shot("delete")
    t = texts()
    check(shown()[1][5] == DANGER and "DELETE?" in t and "clock" in t, "a coral masthead and the target (%r)" % (t,))
    check(strip()[0] == ("A", "DELETE", DANGER) and strip()[1] == ("B", "KEEP", KEY), "A deletes, B keeps (%r)" % (strip(),))
    sh.screens["filesdel"][0].message = "An app did not stop; nothing was deleted."
    redraw(sh)
    shot("delete-refused")
    check(band(DANGER) == "An app did not stop; nothing was deleted.", "the refusal is whole (%r)" % (texts(),))
    press(sh, B)
    list_screen("files-kept")
    check(band(RAIL) == "Kept" and scr.path == "/system/apps", "keeping is confirmed")
    check(goto(LONG.encode()), "long folder listed")
    press(sh, B)
    d = sh.screens["filesdel"][0]
    d.affected = [(FG, 1234, "held foreground"), (WK, 1235, "worker owned by " + LONG[:32])]
    redraw(sh)
    shot("delete-long-name")
    t = "".join(texts())
    check(LONG in t and "#1234" in t and "#1235" in t, "the whole target and both instances (%r)" % (texts(),))
    d.message = "An app did not stop; nothing was deleted."
    redraw(sh)
    shot("delete-long-name-refused")
    h.down()


def case_recovery():
    h.case("recovery and the format confirmation")
    volume(FILES, ("clock", None))
    sh = shell(held=C)
    list_screen("recovery-gesture")
    check(shown()[1][5] == KEY and "RECOVERY" in texts(), "recovery has its own masthead colour")
    check("C was held at start: saved apps were not started." in last_shell_text(), "the boot reason is whole")
    check("App volume: mounted" in texts() and [s for s in texts() if s.startswith("Settings: ")],
          "both volumes' states are shown (%r)" % (texts(),))
    to_confirm(sh, "Format the app volume")
    shot("confirm-apps")
    t = last_shell_text()
    check(shown()[1][5] == DANGER and "ERASE?" in t and "APP VOLUME" in t and "Wi-Fi file" in t,
          "a coral masthead, the target and what it holds (%r)" % t)
    for i in range(3):
        blocks = [o for o in shown() if o[0] == "fill" and o[2] == 69 and o[5] == DANGER]
        check(len(blocks) == i and "%d/3" % i in texts(), "%d presses fill %d blocks" % (i, len(blocks)))
        check(strip() == [("A", "CANCEL", KEY), ("B", "ERASE %d/3" % (i + 1), DANGER)], "the keys (%r)" % (strip(),))
        if i < 2:
            press(sh, B)
    shot("confirm-apps-2-of-3")
    press(sh, C)
    list_screen("recovery-cancelled")
    check(band(RAIL) == "Cancelled; nothing was written.", "the cancel is confirmed in full (%r)" % (texts(),))
    sh.confirm, sh.presses, sh.mode = "format_private", 0, "confirm"
    redraw(sh)
    shot("confirm-settings")
    check("SETTINGS" in texts() and "boot selections" in last_shell_text(), "the settings volume is named")
    sh.open_recovery("")
    h.down()
    h.case("recovery: both volumes unusable, every item reachable")
    volume(FILES, ("clock", None))
    rp2.FLASH[h.PUBLIC[0]:h.PUBLIC[0] + 4096] = b"\xff" * 4096
    rp2.FLASH[h.PRIVATE[0]:h.PRIVATE[0] + 8192] = b"\x00" * 8192
    sh = shell()
    n = len(sh.recovery_items)
    check(n == 5, "all five items (%d)" % n)
    seen = []
    sh.message = "app volume: corrupt"
    for i in range(n):
        redraw(sh)
        list_screen("recovery-broken-%d" % (i + 1))
        seen += focus() or []
        press(sh, DOWN)
    check(seen == [">" + i[0] for i in sh.recovery_items], "each item gets the focus bar (%r)" % (seen,))
    h.down()


def to_confirm(sh, item):
    names = [i[0] for i in sh.recovery_items]
    while sh.sel != names.index(item):
        press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "confirm", "%s asks first" % item)


def case_disk():
    h.case("USB disk mode: its own screen")
    volume(FILES)
    sh = disk_boot()
    shot("usb-disk")
    t = last_shell_text()
    check("USB DISK MODE" in t and "eject it to restart." in t and shown()[1][5] == KEY, "the state and what to do (%r)" % t)
    check(labels() == [("RESET", "RESTART")] and labels(97) == [("HOME+RESET", "FIRMWARE")], "both RESET gestures (%r)" % t)
    sh.draw_disk("Stopping apps and restarting as a USB drive...")
    shot("usb-disk-entering")
    sh.draw_disk("Drive ejected; restarting.")
    shot("usb-disk-ejected")
    h.down()


def case_clock():
    h.case("the clock app: HH:MM, seconds, date, and an unset RTC")
    volume(FILES, ("clock", None))
    sh = shell()
    run(sh, 7100)
    shot("clock")
    big = [o for o in shown() if o[0] == "text" and o[4] == 5]
    check([o[3] for o in big] == ["12:00"], "HH:MM fills the panel (%r)" % (big,))
    x0, _y0, x1, _y1 = box(big[0])
    check(abs(x0 - (W - x1)) <= 1, "and is centred (%d, %d)" % (x0, W - x1))
    check(":07" in texts() and "Wed 2026-12-09" in texts(), "seconds and date (%r)" % (texts(),))
    sh.board._state["rtc_status"] = 1
    run(sh, 1000)
    shot("clock-unset")
    check("clock not set" in texts(), "an unset RTC is said in words (%r)" % (texts(),))
    h.down()
    for when, name in (((2026, 12, 9, 23, 59, 58), "clock-last-second"), ((2026, 12, 9, 0, 0, 0), "clock-midnight")):
        sh = shell(base=when)
        run(sh, 1100)
        shot(name)
        h.down()


def case_dark():
    h.case("screen off and sleep stay black")
    volume(FILES, ("clock", None))
    sh = shell()
    for row in ("Screen off", "Sleep"):
        open_row(sh, row)
        check(sh.mode in ("blank", "sleep") and board._state["backlight"] == 0, "%s: backlight off" % row)
        redraw(sh)
        check(shown() == [("fill", 0, 0, W, H, 0)], "%s: the frame is one black fill (%r)" % (row, shown()[:2]))
        press(sh, A)
    h.down()


def case_no_display():
    h.case("a display that failed to start")
    volume(FILES, ("clock", None))
    sh = shell(display_status=2)
    press(sh, HOME)
    del board._state["ops"][:]
    sh.draw()
    check(sh.mode == "launcher" and not board._state["ops"], "the shell draws nothing on a display that failed (%r)"
          % (board._state["ops"][:2],))
    h.down()


def case_parts():
    h.case("zeniba_ui: cutting and folding")
    sh = shell()
    import zeniba_ui as ui

    check(ui.clip("abcdef", 6) == "abcdef" and ui.clip("abcdefg", 6) == "abcd..", "clip marks a cut")
    check(ui.clip("abc", 2) == "ab" and ui.clip("abc", 0) == "", "clip with no room for the mark")
    check(ui.tail("/system/apps/clock", 10) == "..ps/clock", "tail keeps the end (%r)" % ui.tail("/system/apps/clock", 10))
    long = ui.fold("word " * 30 + "x" * 60, 2)
    check(len(long) == 2 and max(len(s) for s in long) <= 26 and long[1].endswith(".."), "fold marks a cut (%r)" % (long,))
    check(ui.fold("one line", 2) == ["one line"], "and leaves short text alone")
    check([ui.window(s, 0, 10, 3) for s in (0, 2, 3, 9)] == [0, 0, 1, 7] and ui.window(1, 5, 10, 3) == 1
          and ui.window(0, 5, 2, 7) == 0, "window follows the selection and stays inside the list")
    ui.screen(sh, "café\n" * 9, "1234567890123456")
    ui.keys(sh, (("A", "OPEN"), ("B", "BUSY", False)))
    sh.present()
    check(not faults(shown()), "untrusted text in a masthead is cut and replaced (%r)" % (faults(shown())[:2],))
    h.down()


case_launcher()
case_failures()
case_processes()
case_settings()
case_files()
case_recovery()
case_disk()
case_clock()
case_dark()
case_no_display()
case_parts()
check(len(SEEN) == len(set(SEEN)), "every shot has its own name")
h.finish("console")

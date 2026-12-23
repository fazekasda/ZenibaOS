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

TASK_MODULES = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power",
                "zeniba_wifi_page", "zeniba_keyboard", "zeniba_display", "zeniba_device", "zeniba_power_page",
                "zeniba_time_page", "zeniba_profile", "zeniba_system")
# rows of the Settings menu (SET01, SET06, SET07, SET09B, SET08, SET10)
SETTINGS = ("Wi-Fi", "Display", "Power", "Date & time", "Profile", "Boot apps", "System")
shellkit.EXTRA = shellkit.EXTRA + ("zeniba_wifiscan",) + TASK_MODULES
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
# A package of that name whose foreground starts its own worker on A. With no
# name in app.json the shell falls back to the folder for its label.
OWNER = b"""import _zeniba as z


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == 0x4201 and arg & 0x10:
        z.spawn_worker(3)
"""
OWNED = dict(FILES)
OWNED["apps/%s/main.py" % LONG] = OWNER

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


def picked():
    """The name and role under the launcher grid, None without exactly one
    selection frame."""
    frames = [o for o in shown() if o[0] == "fill" and o[5] == FOCUS and o[3:5] == (30, 28)]
    if len(frames) != 1:
        return None
    return [o[3] for o in shown() if o[0] == "text" and o[2] == 74]


def grid_screen(name):
    """shot() of the launcher grid."""
    shot(name)
    f = picked()
    check(f is not None and f[0][:1] == ">" and len([s for s in texts() if s[:1] == ">"]) == 1,
          "%s: one selection frame, and its name alone starts with > (%r)" % (name, f))


def panel_texts(sh):
    """The texts of the status panel: Home on the grid, and Home back."""
    press(sh, HOME)
    t = texts()
    press(sh, HOME)
    return t


def open_row(sh, label):
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")
    if label in SETTINGS:
        return check(shellkit.open_setting(sh, label), "Settings lists %r" % label)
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
    grid_screen("launcher-first-boot")
    check(select(sh, "clock"), "clock listed")
    grid_screen("launcher")
    check(picked() == [">clock", "FG"], "the grid names the selection and its role (%r)" % (picked(),))
    check("No default app set." in texts(), "the routine reason takes one line (%r)" % (texts(),))
    pages = (n + 5) // 6
    check("PAGE %d/%d" % (sh.sel // 6 + 1, pages) in texts(), "the masthead shows the page (%r)" % (texts()[:2],))
    t = panel_texts(sh)
    check("Worker:-" in t and "Net:up" in t, "the panel shows the worker and the link (%r)" % (t,))
    check(labels() == [("A", "OPEN"), ("C", "RESCAN")], "keys of a foreground app (%r)" % (labels(),))
    check(select(sh, "Ticker"), "Ticker listed")
    check(labels() == [("B", "WORKER"), ("C", "RESCAN")], "keys of a worker with the slot free (%r)" % (labels(),))
    press(sh, B)
    grid_screen("launcher-worker-started")
    check(band(RAIL) == "Worker Ticker running" and not band(DANGER), "a started worker is reported as a result, "
          "not as an error (%r)" % (texts(),))
    check("Worker:Ticker" in panel_texts(sh), "the panel names the worker")
    check(labels() == [("B", "BUSY"), ("C", "RESCAN")] and strip()[0][2] != KEY,
          "B is dim and says BUSY while a worker holds the slot (%r)" % (strip(),))
    check(select(sh, "Combo"), "Combo listed")
    check(labels() == [("A", "OPEN"), ("B", "BUSY"), ("C", "RESCAN")], "keys of a combined package (%r)" % (labels(),))
    press(sh, B)
    grid_screen("launcher-busy")
    check(band(DANGER) == "Worker slot busy: Ticker", "the refusal is an error band (%r)" % (texts(),))
    check(select(sh, "eink"), "eink listed")
    grid_screen("launcher-incompatible")
    check(labels() == [("C", "RESCAN")], "no key offers to open an incompatible package (%r)" % (labels(),))
    check(select(sh, LONG), "the long name is listed")
    grid_screen("launcher-long-name")
    f = picked()
    check(f[0] == ">" + LONG[:17] + ".." and f[1] == "FG+WK", "a long name is cut with .. before its role (%r)" % (f,))
    t = panel_texts(sh)
    check(LONG in "".join(t).replace("apps/", ""), "the panel detail has the whole name (%r)" % (t,))
    check(select(sh, "Storage and recovery"), "the last row")
    grid_screen("launcher-last-row")
    check("PAGE %d/%d" % (pages, pages) in texts(), "the last page says so")
    check(labels() == [("A", "SELECT"), ("C", "RESCAN")], "keys of a system row (%r)" % (labels(),))
    h.case("launcher: the longest notices and message together")
    sh.reason = "An app did not stop; USB disk mode was refused." + " And more." * 9
    sh.worker_note = LONG + " failed to start: RuntimeError at line 1234"
    sh.wk_gen = 0
    sh.net_note = "network unavailable (RuntimeError)"
    sh.message = "cannot register: OSError(19, 'a driver message that goes on and on and on')"
    for i in range(n):
        press(sh, DOWN, 1)
        if faults(shown()) or not picked():
            break
    # Moving put the message away; a new one shows beside the notices.
    sh.say("cannot register: OSError(19, 'a driver message that goes on and on and on')")
    redraw(sh)
    grid_screen("launcher-crowded")
    check([s for s in texts() if s.endswith("..")], "text that was cut says so")
    press(sh, HOME)
    shot("launcher-crowded-panel")
    h.down()
    h.case("launcher: the status line's names, and a routine Home press")
    volume(FILES, ("clock", "ticker"))
    sh = shell()
    press(sh, HOME)
    # An entry that cannot run says why where a reason would stand.
    check(select(sh, "clock"), "clock listed")
    run(sh, 200)
    grid_screen("launcher-home")
    check(sh.reason == "Home" and "ZenibaOS Home" in texts() and len([s for s in texts() if "Home" in s]) == 1,
          "Home is said in the masthead and takes no row (%r %r)" % (sh.reason, texts()))
    check(picked() is not None, "a selection on the grid (%r)" % (texts(),))
    press(sh, HOME)
    for wk, net, want in (("Minutely", "up", ["Net:up", "Worker:Minutely"]),
                          ("Minutely", "joining", ["N:joining", "Worker:Minutely"]),
                          (LONG[:20], "up", ["N:up", "W:" + LONG[:17] + ".."])):
        sh.wk_label, sh.net_note = wk, net
        sh.draw()
        line = sorted(o[3] for o in shown() if o[0] == "text" and o[2] == 14)
        check(line == want and not faults(shown()), "the longest names that fit (%r)" % (line,))
    h.down()


def case_failures():
    h.case("launcher: a worker and an app that failed say where")
    volume(FILES, ("raiser", "badworker"))
    sh = shell()
    grid_screen("launcher-both-failed")
    press(sh, HOME)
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


def case_display():
    h.case("settings and display: the menu, each choice, the preview, results and failures (SET01)")
    volume(FILES, ("clock", "ticker"))
    sh = shell()
    press(sh, HOME)
    check(select(sh, "Settings"), "Settings listed")
    # Two lines of detail, a short name for each of the seven pages.
    check("Wi-Fi, display, power," in texts() and "time, profile, boot, info" in texts(),
          "the launcher names the pages uncut (%r)" % (texts(),))
    press(sh, A)
    list_screen("settings")
    check([s[1:] for s in texts() if s[:1] in "> "] == list(SETTINGS),
          "the pages there are and no other (%r)" % (texts(),))
    check(labels() == [("A", "OPEN"), ("C", "BACK")], "keys of the menu (%r)" % (labels(),))
    press(sh, DOWN)
    press(sh, A)
    list_screen("display")
    check(focus() == [">Brightness", "3/5"] and labels() == [("A", "CHANGE"), ("C", "BACK")],
          "the level in use (%r %r)" % (focus(), labels()))
    press(sh, A)
    shot("brightness")
    check("Keep this level?" not in texts() and "Saved: 3/5" in texts(), "nothing to keep yet (%r)" % (texts(),))
    press(sh, UP)
    shot("brightness-preview")
    check("4/5" in texts() and "Goes back in 10 s." in texts(), "the shown level and the time left (%r)" % (texts(),))
    check(labels() == [("A", "KEEP"), ("B", "CANCEL"), ("C", "BACK")], "keep or cancel (%r)" % (labels(),))
    run(sh, 4000)
    check("Goes back in 6 s." in texts(), "the seconds count down (%r)" % (texts(),))
    for i in range(4):
        press(sh, UP if i == 0 else DOWN)
        check(not faults(shown()), "level %s is drawn whole (%r)" % (texts()[1:2], faults(shown())[:2]))
    run(sh, 11000)
    list_screen("display-timed-out")
    check(band(RAIL) == "Not kept after 10 s.", "the time-out says why (%r)" % (texts(),))
    press(sh, DOWN)
    press(sh, A)
    list_screen("dim-after")
    check(focus() == [">Never", "saved"], "the saved time is selected (%r)" % (focus(),))
    press(sh, UP)
    press(sh, A)
    list_screen("display-saved")
    check(band(RAIL) == "Saved." and focus() == [">Dim after", "5 min"], "the choice is saved (%r)" % (texts(),))
    press(sh, DOWN)
    press(sh, A)
    list_screen("screen-off-after")
    press(sh, DOWN)
    press(sh, A)
    press(sh, UP)
    list_screen("display-no-dim")
    check("Never dims: the screen is" in texts(), "a dim that cannot happen says so (%r)" % (texts(),))
    press(sh, DOWN)
    press(sh, DOWN)
    board._state["usb"] = True
    run(sh, 20)
    list_screen("display-usb")
    check("USB power" in texts() and labels()[0] == ("A", "SWITCH"), "USB power shows at once (%r)" % (texts(),))
    import zeniba_device

    real = zeniba_device._write

    def full(rec):
        raise OSError(28, "No space left on device, and the reason goes on")

    zeniba_device._write = full
    try:
        press(sh, A)
    finally:
        zeniba_device._write = real
    list_screen("display-error")
    check(band(DANGER).startswith("Not saved") and focus() == [">Awake on USB", "On"],
          "a failed save is an error band and changes nothing (%r)" % (texts(),))
    press(sh, DOWN)
    list_screen("display-auto-row")
    check(focus() == [">Auto brightness", "Off"] and "Reset display" not in texts() and "5/7" in texts(),
          "the fifth of seven rows, the last still below (%r)" % (texts(),))
    press(sh, DOWN)
    list_screen("display-motion-row")
    check(focus() == [">Home motion", "On"] and labels()[0] == ("A", "SWITCH") and "Icon motion on Home. Off" in texts() and "keeps it still." in texts(),
          "Home motion is the next row (%r)" % (texts(),))
    press(sh, DOWN)
    check(">Reset display" in texts() and "Brightness" not in " ".join(texts()), "and the last one (%r)" % (texts(),))
    press(sh, A)
    shot("display-reset")
    check(shown()[1][5] == DANGER and strip() == [("A", "RESET", DANGER), ("B", "KEEP", KEY), ("C", "KEEP", KEY)],
          "a coral masthead, A resets (%r)" % (strip(),))
    press(sh, A)
    list_screen("display-after-reset")
    check(band(RAIL) == "Display settings reset.", "the reset is confirmed (%r)" % (texts(),))
    press(sh, C)
    check(focus() == [">Display"], "C goes back to the menu, on the same row (%r)" % (focus(),))
    import zeniba_prefs

    for i in range(9):
        zeniba_prefs.add_page(sh, 100 + i, "A page with a name too long %d" % i, lambda s, k: 1 // 0, "Detail")
    press(sh, UP)
    press(sh, UP)  # past Wi-Fi, the first row, to the last
    press(sh, A)
    list_screen("settings-crowded")
    check(band(DANGER).startswith("A page with a name too"), "a page that raises leaves its name (%r)" % (texts(),))
    h.down()


def case_profile():
    h.case("profile: the fields, a long name, the sharing question (SET08)")
    volume(FILES, ("clock", "ticker"))
    shell()
    import zeniba_profile as zpr

    zpr.PREFS.save(n="Ada Example", c="ada@" + "x" * 31 + ".inv")
    sh = shell()
    open_row(sh, "Profile")
    list_screen("profile")
    check(focus() == [">Name", "Ada Example"] and labels() == [("A", "EDIT"), ("B", "CLEAR"), ("C", "BACK")],
          "the name first; A edits, B clears (%r %r)" % (focus(), labels()))
    check(" Share with apps" in texts() and "Off" in texts(), "sharing is off (%r)" % (texts(),))
    for _ in range(4):
        press(sh, DOWN)
    press(sh, A)
    shot("profile-share")
    check(labels() == [("A", "SHARE"), ("B", "KEEP OFF")] and "trust." in " ".join(texts()),
          "the question and its keys (%r)" % (labels(),))
    h.down()


def case_system():
    h.case("system: the facts, the reset questions and a partial result (SET10)")
    volume(FILES, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    run(sh, 1500)
    import zeniba_system as zs

    zs.uname = lambda: ("rp2", "rp2", "1.29.0", "bw-1.29.0-gc-zenibaos-v1-candidate on 2026-09-23",
                        "Pimoroni Tufty 2350 (ZenibaOS V1 candidate) with RP2350")
    open_row(sh, "System")
    list_screen("system")
    check(focus() == [">Device", "Tufty 2350"] and labels() == [("A", "SHOW"), ("C", "BACK")],
          "the board on the first row; A shows (%r %r)" % (focus(), labels()))
    press(sh, DOWN)
    press(sh, DOWN)
    press(sh, A)
    shot("system-network")
    check("Link: up" in texts() and "On lab-net (saved)" in texts() and labels() == [("C", "BACK")],
          "the live network and its source (%r)" % (texts(),))
    press(sh, C)
    press(sh, DOWN)
    press(sh, DOWN)
    press(sh, A)
    shot("system-reset-all")
    check(shown()[1][5] == DANGER and strip() == [("A", "RESET", DANGER), ("B", "KEEP", KEY), ("C", "KEEP", KEY)],
          "a coral masthead, A resets (%r)" % (strip(),))
    press(sh, B)
    press(sh, DOWN)
    press(sh, A)
    shot("system-forget")
    check(strip()[0] == ("A", "FORGET", DANGER) and "Leaves lab-net." in " ".join(texts()),
          "A forgets; the link it leaves (%r)" % (texts(),))
    h.down()


def case_power():
    h.case("power and auto brightness: readings, choices, the wearer's readings and refusals (SET07)")
    volume(FILES, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    board._state["battery_mv"] = 3812
    open_row(sh, "Power")
    list_screen("power")
    check(focus() == [">USB power", "No"] and labels() == [("A", "READ"), ("C", "BACK")],
          "USB power first, A reads again (%r %r)" % (focus(), labels()))
    check("3812 mV" in texts() and [s for s in texts() if s[:1] == "~" and s[-1:] == "%"],
          "millivolts and a percentage marked approximate (%r)" % (texts(),))
    board._state["usb"] = True
    press(sh, A)
    press(sh, DOWN)
    list_screen("power-usb")
    check("USB power" in texts() and "Reads high while on USB." in texts(), "on USB it says so (%r)" % (texts(),))
    press(sh, DOWN)
    press(sh, DOWN)
    press(sh, A)
    list_screen("power-saved")
    check(band(RAIL) == "Saved." and focus() == [">Wi-Fi saving", "On"], "power saving on (%r)" % (texts(),))
    press(sh, DOWN)
    press(sh, A)
    check(focus() == [">Rear lights", "Low"], "rear lights Low (%r)" % (focus(),))
    sh.wifi, wifi = None, sh.wifi
    press(sh, UP)
    press(sh, A)
    list_screen("power-no-wifi")
    check(focus() == [">Wi-Fi saving", "N/A"] and band(DANGER) == "Wi-Fi power saving is not available.",
          "without the network module it says so (%r)" % (texts(),))
    sh.wifi = wifi
    open_row(sh, "Display")
    for _ in range(4):
        press(sh, DOWN)
    press(sh, A)
    list_screen("auto-brightness")
    check(focus() == [">Auto brightness", "Off"] and "1000" in texts() and labels() == [("A", "SWITCH"), ("C", "BACK")],
          "off, with the sensor's raw reading (%r)" % (texts(),))
    press(sh, A)
    list_screen("auto-brightness-refused")
    check(band(DANGER) == "Take both readings first.", "it needs the wearer's readings (%r)" % (texts(),))
    board._state["light"] = 150
    press(sh, DOWN)
    press(sh, A)
    board._state["light"] = 2800
    press(sh, DOWN)
    press(sh, A)
    press(sh, UP)
    press(sh, UP)
    press(sh, A)
    list_screen("auto-brightness-on")
    check(focus() == [">Auto brightness", "On"] and "150" in texts() and "2800" in texts() and band(RAIL) == "Saved.",
          "on, with both readings (%r)" % (texts(),))
    press(sh, C)
    list_screen("display-auto-on")
    check(focus() == [">Auto brightness", "On"], "Display shows it (%r)" % (focus(),))
    h.down()


def case_settings():
    h.case("boot apps and set clock")
    volume(FILES, ("clock", "ticker"))
    sh = shell()
    open_row(sh, "Boot apps")
    list_screen("boot-apps")
    t = texts()
    check("Saved FG: clock" in t and "Saved WK: ticker" in t, "the saved pair, one line each (%r)" % (t,))
    check("Up/Down: move to Save" in t and "C/HOME: exit without Save" in t, "what the keys do not say (%r)" % (t,))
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
    press(sh, A)
    check(band(RAIL) == "Unchanged; nothing written.", "an unchanged save is no error (%r)" % (texts(),))
    import zeniba_settings

    press(sh, UP)
    press(sh, A)
    press(sh, DOWN)
    real = zeniba_settings.save

    def full(fg, wk):
        raise OSError(28, "No space left on device, and the reason goes on")

    zeniba_settings.save = full
    try:
        press(sh, A)
    finally:
        zeniba_settings.save = real
    list_screen("boot-apps-error")
    check(band(DANGER).startswith("Not saved") and not band(RAIL), "a failed save is an error band (%r)" % (texts(),))
    press(sh, A)
    check(band(RAIL).startswith("Saved;") and not band(DANGER), "and the next one that works is a result")
    open_row(sh, "Date & time")
    press(sh, A)
    scr = sh.screens["setclock"][0]
    names = []
    for i in range(6):
        shot("set-clock-%d" % (i + 1))
        cursor = [o for o in shown() if o[0] == "fill" and o[5] == FOCUS and o[4] == 18]
        on = [o[3] for o in shown() if o[0] == "text" and cursor and inside(box(o), box(cursor[0]))]
        want = ("%04d" if i == 0 else "%02d") % scr.t[i]
        check(len(cursor) == 1 and on == [want], "the cursor is on field %d (%r, %r)" % (i + 1, on, want))
        names.append(labels()[:2])
        check(labels()[2] == ("HOME", "EXIT"), "HOME leaves from every field")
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
    scr.t = [2026, 12, 9, 12, 0, 0]
    # The RTC's own failures, whose words do not say "not".
    board._state["set_status"] = 3
    press(sh, A)
    shot("set-clock-rtc-status")
    check(band(DANGER).startswith("The RTC reports status 3") and not band(RAIL),
          "an RTC status is an error, not a result (%r)" % (texts(),))
    board._state["set_status"] = 0
    real = board.rtc_set

    def broken(_text):
        raise OSError(5)

    board.rtc_set = broken
    try:
        press(sh, A)
    finally:
        board.rtc_set = real
    shot("set-clock-rtc-error")
    check(band(DANGER).startswith("The RTC refused") and not band(RAIL),
          "an RTC that raises is an error, not a result (%r)" % (texts(),))
    press(sh, A)
    check(band(RAIL).startswith("Clock set to") and not band(DANGER), "a set that works after them is a result")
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
    h.down()
    h.case("files: a delete that stops a long-named app and the worker it owns")
    volume(OWNED, (LONG, None))
    sh = shell()
    press(sh, A)
    run(sh, 200)
    gens = z.occupant(FG), z.occupant(WK)
    press(sh, HOME)
    open_row(sh, "Files")
    scr = sh.screens["files"][0]
    check(goto(b"apps"), "apps listed")
    press(sh, A)
    check(goto(LONG.encode()), "long folder listed")
    press(sh, B)
    d = sh.screens["filesdel"][0]
    check(d.affected == [(FG, gens[0], "held foreground"), (WK, gens[1], "worker owned by " + LONG)],
          "the shell names the folder as the owner (%r)" % (d.affected,))

    def whole(name, g):
        shot(name)
        t = texts()
        check("".join(t).count(LONG) == 2 and t.count("#%d" % g[0]) + t.count("#%d" % g[1]) == (2 if g[0] != g[1] else 4),
              "%s: the whole target, the whole owner and both instances (%r)" % (name, t))

    whole("delete-long-name", gens)
    undo = stuck(FG)
    try:
        press(sh, A)
    finally:
        undo()
    check(band(DANGER) == "An app did not stop; nothing was deleted.", "the refusal is whole (%r)" % (texts(),))
    whole("delete-long-name-refused", gens)
    top = (1 << 32) - 2, (1 << 32) - 1
    d.affected = [(FG, top[0], "held foreground"), (WK, top[1], "worker owned by " + LONG)]
    redraw(sh)
    whole("delete-largest-instances", top)
    h.case("files: names longer than a package may have")
    faces = []
    for end in ("-for-visitors", "-for-speakers"):
        name = "badge " + "x" * 230 + end
        d.pkg_id, d.message = name, ""
        d.affected = [(FG, 1234, "held foreground"), (WK, 1235, "worker owned by " + name)]
        redraw(sh)
        shot("delete-elided" + end)
        t = texts()
        lines = [o[3] for o in shown() if o[0] == "text" and o[5] == DANGER]
        check(len(lines) == 3 and lines[0].startswith("apps/badge x") and lines[1].endswith("<...>")
              and lines[2].endswith(end), "the target keeps its start and its end around a mark (%r)" % (lines,))
        check("#1234" in t and "#1235" in t and [s for s in t if s.endswith("<...>") and s not in lines],
              "both instances, and the owner cut the same way (%r)" % (t,))
        faces.append(lines)
    check(faces[0] != faces[1], "two names that differ at the end look different")
    h.down()
    h.case("files: the launcher reports a delete as a result")
    volume(FILES, ("clock", None))
    sh = shell()
    open_row(sh, "Files")
    scr = sh.screens["files"][0]
    goto(b"apps")
    press(sh, A)
    goto(b"combo")
    press(sh, B)
    press(sh, A)
    grid_screen("launcher-deleted")
    check(band(RAIL) == "Deleted combo" and not band(DANGER), "deleted (%r)" % (texts(),))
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
    check("SETTINGS" in texts() and "boot apps, device preferences" in last_shell_text(), "the settings volume is named")
    check([o[3] for o in shown() if o[0] == "text" and 37 <= o[2] < 69] ==
          ["This erases every file on", "the settings volume (boot", "apps, device preferences)."],
          "the settings confirmation names what it erases in three whole lines (%r)" % (texts(),))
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


def erase(sh, item):
    to_confirm(sh, item)
    for _ in range(3):
        press(sh, B)


def case_format():
    def fails(*_a, **_k):
        raise OSError(5, "flash write failed")

    def settings_broken():
        rp2.FLASH[h.PRIVATE[0]:h.PRIVATE[0] + 8192] = b"\x00" * 8192

    def apps_broken():
        rp2.FLASH[h.PUBLIC[0]:h.PUBLIC[0] + 4096] = b"\xff" * 4096

    h.case("format results: the app volume")
    volume(FILES, ("clock", None))
    apps_broken()
    sh = shell()
    import zeniba_volumes as zv  # each boot imports its modules afresh

    real = zv._format
    zv._format = fails
    try:
        erase(sh, "Format the app volume")
    finally:
        zv._format = real
    list_screen("format-apps-failed")
    check(sh.mode == "recovery" and band(DANGER).startswith("App volume format failed:") and not band(RAIL),
          "a failed app volume format is an error in recovery (%r %r)" % (sh.mode, texts()))
    erase(sh, "Format the app volume")
    grid_screen("format-apps-done")
    check(sh.mode == "launcher" and band(RAIL).startswith("Formatted.") and not band(DANGER),
          "a good one is a result on the launcher, with no error left (%r %r)" % (sh.mode, texts()))
    press(sh, DOWN)
    check(band(RAIL).startswith("Formatted.") and not band(DANGER), "also after the next key")
    sh.stop_guests = lambda: False
    press(sh, UP)
    check(select(sh, "USB disk mode"), "USB disk mode listed")
    press(sh, A)
    check(band(DANGER) == "USB disk mode refused" and not band(RAIL),
          "a refusal after it does not inherit the result's colour (%r)" % (texts(),))
    h.down()

    h.case("format results: the settings volume")
    volume(FILES)
    settings_broken()
    sh = shell()
    to_recovery(sh, "Format settings volume")
    import zeniba_storage as zs

    good, zs.format_private = zs.format_private, fails
    try:
        erase(sh, "Format settings volume")
    finally:
        zs.format_private = good
    list_screen("format-settings-failed")
    check(sh.mode == "recovery" and band(DANGER).startswith("Settings format failed:") and not band(RAIL),
          "a failed settings format is an error and claims nothing (%r %r)" % (sh.mode, texts()))
    erase(sh, "Format settings volume")
    grid_screen("format-settings-done")
    check(sh.mode == "launcher" and band(RAIL) == "Boot apps and preferences erased. Apps kept." and not band(DANGER),
          "a good one is a result on the launcher that names the preferences (%r %r)" % (sh.mode, texts()))
    h.down()

    h.case("format results: the settings volume while the app volume is unusable")
    volume(FILES)
    settings_broken()
    apps_broken()
    sh = shell()
    erase(sh, "Format settings volume")
    list_screen("format-settings-in-recovery")
    check(sh.mode == "recovery" and band(RAIL) == "Boot apps and preferences erased." and not band(DANGER),
          "the result stays a result in recovery and names the preferences (%r %r)" % (sh.mode, texts()))
    to = [i[0] for i in sh.recovery_items].index("Retry the app volume")
    for _ in range((to - sh.sel) % len(sh.recovery_items)):
        press(sh, DOWN)
    press(sh, A)
    check(band(DANGER).startswith("app volume:") and not band(RAIL), "a retry that fails is an error (%r)" % (texts(),))
    h.down()


def to_confirm(sh, item):
    names = [i[0] for i in sh.recovery_items]
    for _ in range((names.index(item) - sh.sel) % len(names)):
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


def case_datetime():
    h.case("date & time: the page, the offset, Sync now and the local clock (SET09B)")
    volume(FILES, ("clock", None), wifi=WIFI)
    sh = shell()
    run(sh, 100)
    tp = sys.modules["zeniba_time_page"]
    open_row(sh, "Date & time")
    list_screen("date-time")
    check(focus() == [">Set manually", "12:00"] and "UTC+00:00" in texts() and labels() == [("A", "OPEN"), ("C", "BACK")],
          "local time and the offset (%r %r)" % (focus(), labels()))
    press(sh, DOWN)
    press(sh, A)
    for _ in range(22):
        press(sh, UP, 1)
    list_screen("date-time-offset")
    check(focus() == [">UTC offset", "+05:30"] and labels() == [("A", "SAVE"), ("B", "CANCEL")],
          "the offset being chosen (%r %r)" % (focus(), labels()))
    press(sh, A)
    press(sh, DOWN)
    press(sh, A)
    list_screen("date-time-12h")
    check(focus() == [">Clock format", "12h"] and band(RAIL) == "Saved." and "5:30 PM" in texts(),
          "12h saved, the time in 12h (%r)" % (texts(),))
    press(sh, DOWN)
    press(sh, DOWN)
    press(sh, A)
    list_screen("date-time-auto")
    check(focus() == [">Auto sync", "On"] and band(RAIL).startswith("On. Set or sync"),
          "auto on says the clock needs confirming (%r)" % (texts(),))
    press(sh, UP)

    class Q:
        rtt_ms = 38

        def __init__(self, skew):
            self.skew, self.at = skew, z._ticks_ms()

        def result(self):
            return (0, 0) if z._ticks_ms() - self.at >= 200 else None

        def utc(self):
            st, t = board.rtc()
            return sys.modules["zeniba_prefs"].seconds(t) + self.skew + 946684800

        def cancel(self):
            pass

    asks = []

    def query(host, port=123):
        asks.append(host)
        return Q(asks and SKEW[0])

    SKEW = [42]
    sh.svc.query_time = query
    sh.svc.time_wait_ms = lambda: 0
    press(sh, A)
    shot("time-sync-asking")
    check("Asking on lab-net..." in texts() and labels() == [("B", "CANCEL")], "asking (%r)" % (texts(),))
    run(sh, 1000)
    shot("time-sync-answer")
    check("Change: +42 s" in texts() and labels() == [("A", "SET"), ("B", "CANCEL")], "the answer (%r)" % (texts(),))
    press(sh, A)
    shot("time-sync-done")
    check(band(RAIL) == "Clock set from the network.", "set (%r)" % (texts(),))
    press(sh, B)
    SKEW[0] = -5 * 3600
    press(sh, A)
    run(sh, 1000)
    shot("time-sync-large")
    check([o for o in shown() if o[0] == "text" and o[3].startswith("Large change") and o[5] == KEY],
          "a large change is marked (%r)" % (texts(),))
    press(sh, B)
    sh.svc.time_wait_ms = lambda: 9000
    press(sh, A)
    list_screen("date-time-wait")
    check(band(DANGER) == "Wait 9 s, then ask again.", "the 15 s between queries (%r)" % (texts(),))
    sh.svc.time_wait_ms = lambda: 0

    def failed(host, port=123):
        q = Q(0)
        q.result = lambda: (3, 0)
        return q

    sh.svc.query_time = failed
    press(sh, A)
    run(sh, 100)
    shot("time-sync-failed")
    check(band(DANGER) == "No time: DNS failed." and labels() == [("A", "ASK"), ("B", "BACK")],
          "a failure, with another try (%r)" % (texts(),))
    del tp
    h.down()
    for h24, name, want in ((True, "clock-local", "17:30"), (False, "clock-local-12h", " 5:30")):
        volume(FILES, ("clock", None))
        shell()
        sys.modules["zeniba_time_page"].PREFS.save(off=330, h24=h24)
        sh = shell()
        run(sh, 1100)
        shot(name)
        big = [o[3] for o in shown() if o[0] == "text" and o[4] == 5]
        check(big == [want] and "UTC+05:30" in texts() and ("PM" in texts()) == (not h24),
              "%s: local time and its offset (%r)" % (name, texts()))
        h.down()


def case_time_and_wifi():
    h.case("date & time with the Wi-Fi page: a reconnect during an automatic sync (SET06, SET09B)")
    for reconnect in (False, True):
        volume(FILES, ("clock", None), wifi=WIFI)
        sh = shell()
        tp = sys.modules["zeniba_time_page"]
        zp = sys.modules["zeniba_prefs"]
        tp.PREFS.save(auto=True, conf=zp.seconds(board.rtc()[1]), last=0)
        asks = []

        class Q:
            rtt_ms = 40

            def __init__(self):
                self.at = z._ticks_ms()

            def result(self):
                return (0, 0) if z._ticks_ms() - self.at >= 20000 else None

            def utc(self):
                return zp.seconds(board.rtc()[1]) + 30 + 946684800

            def cancel(self):
                pass

        def query(host, port=123):
            asks.append(host)
            return Q()

        sh.svc.query_time = query
        sh.svc.time_wait_ms = lambda: 0
        run(sh, 6000)
        check(len(asks) == 1 and tp.SYNC.q is not None, "an automatic query on the saved network (%r)" % (asks,))
        before = zp.seconds(board.rtc()[1])
        if reconnect:
            open_row(sh, "Wi-Fi")
            while focus()[0] != ">lab-net":
                press(sh, DOWN)
            press(sh, A)
            check(focus() is not None and focus()[0] == ">Reconnect", "Reconnect offered (%r)" % (focus(),))
            press(sh, A)
            check("CONNECT?" in texts(), "Reconnect asks first (%r)" % (texts(),))
            press(sh, A)
            check(sh.wifi.status()["ssid"] == "lab-net", "joined lab-net again (%r)" % (sh.wifi.status(),))
        run(sh, 21000)
        moved = zp.seconds(board.rtc()[1]) - before
        if reconnect:
            # 21 s pass either way; +30 s on top would make it about 51.
            check(moved <= 23 and "link changed" in tp.SYNC.note and tp.SYNC.q is None,
                  "a reconnect during the query: nothing written (%r %d)" % (tp.SYNC.note, moved))
        else:
            check(moved >= 49 and "+30 s" in tp.SYNC.note, "left alone it applies +30 s (%r %d)" % (tp.SYNC.note, moved))
        h.down()


def case_wifi():
    h.case("wifi: the page, a saved network and the name keyboard (SET06)")
    volume(FILES, ("clock", None), wifi=WIFI)
    sh = shell()
    run(sh, 1000)
    open_row(sh, "Wi-Fi")
    list_screen("wifi")
    check(focus() is not None and focus()[0] == ">Status" and "On lab-net" in texts(),
          "the status row first, the live network named (%r %r)" % (focus(), texts()))
    check(labels() == [("C", "BACK")] and "Saved choice: lab-net" in texts(),
          "the status row only reads; the saved choice apart (%r %r)" % (labels(), texts()))
    press(sh, DOWN)
    check(focus() is not None and focus()[0] == ">lab-net", "the saved network next (%r)" % (focus(),))
    press(sh, A)
    list_screen("wifi-network")
    check([s[1:] for s in texts() if s[:1] in "> "] == ["Reconnect", "Change password", "Forget"],
          "a saved network's actions (%r)" % (texts(),))
    press(sh, C)
    while focus()[0] != ">Hidden network":
        press(sh, DOWN)
    press(sh, A)
    shot("wifi-hidden-name")
    check(sh.mode == "wifikb", "Hidden network: the name keyboard (%r)" % (sh.mode,))
    press(sh, HOME)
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
    check(ui.name_lines("a b" * 8, 2) == ["a b" * 8] and ui.name_lines("x" * 52, 2) == ["x" * 26] * 2,
          "a name that fits is whole")
    for rows in (1, 2, 3):
        out = ui.name_lines("start" + "x" * 250 + "end", rows)
        check(len(out) == rows and max(len(s) for s in out) <= 26 and out[0].startswith("start")
              and out[-1].endswith("end") and len([s for s in out if "<...>" in s]) == 1,
              "a longer one keeps both ends in %d lines (%r)" % (rows, out))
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
case_display()
case_wifi()
case_power()
case_profile()
case_system()
case_settings()
case_files()
case_recovery()
case_format()
case_disk()
case_clock()
case_datetime()
case_time_and_wifi()
case_dark()
case_no_display()
case_parts()
check(len(SEEN) == len(set(SEEN)), "every shot has its own name")
h.finish("console")

# SPDX-License-Identifier: Apache-2.0
#
# SET01 fixture: the Settings menu, the Display page, the preference file
# and the idle dim and screen off (docs/display-settings.md). The U03 image's
# modules, without U04's; the candidate fixture has both.
#
#   micropython -X heapsize=96M display.py <src> <fakes> <volumes test dir>
#
# Prints "display: ok".
import json
import os
import sys

import shellkit
from shellkit import (A, B, BASE, C, DOWN, FG, HELD, HOME, RUNNING, UP, WIFI, WK, board, check, clock_seconds,  # noqa: F401
                      dev, h, last_shell_text, press, rp2, run, select, shell, shell_frames, volume, worker_out, z)

shellkit.EXTRA = shellkit.EXTRA + ("zeniba_prefs", "zeniba_files", "zeniba_display", "zeniba_device", "zeniba_power_page")
FILE = "/zeniba/device.json"
DEFAULTS = {"level": 128, "dim": 0, "off": 0, "usb": True, "auto": False, "cal": None, "motion": True}


def lit():
    return board._state["backlight"]


def boot(selection=("clock", "ticker"), wifi=None, saved=None, **state):
    """A badge with apps and, with saved, that display section in the file."""
    volume(BASE, selection, wifi=wifi)
    if saved is not None:
        shellkit.boot()
        store({"v": 1, "display": saved})
        h.down()
    return shell(**state)


def store(rec):
    try:
        os.mkdir("/zeniba")
    except OSError:
        pass
    with open(FILE, "wb") as f:
        f.write(rec if isinstance(rec, bytes) else json.dumps(rec).encode())


def stored():
    try:
        return json.loads(h.read(FILE))
    except OSError:
        return None


def prefs():
    return sys.modules["zeniba_display"].PREFS


def page(sh, row=0):
    """The Display page with row selected."""
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")
    check(shellkit.open_setting(sh, "Display") and sh.mode == "display", "Display opens from Settings (%r)" % sh.mode)
    for _ in range(row):
        press(sh, DOWN)
    return sh.screens["display"][0]


def menu_labels(sh):
    return [i.label for i in sh.screens["settings"][0].items(sh)]


# ---- the menu ----

class FakePage:
    """A settings page as a later task adds it: a frozen module."""

    def __init__(self, order, label, broken=False):
        self.order, self.label, self.broken = order, label, broken
        self.keys = []

    def draw(self, sh):
        sh.clear()
        sh.present()

    def key(self, sh, keys):
        self.keys.append(keys)
        sys.modules["zeniba_prefs"].back(sh)

    def attach(self, sh):
        mode = "test" + self.label
        sh.add_screen(mode, self)
        sys.modules["zeniba_prefs"].add_page(sh, self.order, self.label, lambda s, k: s.open_screen(mode),
                                             lambda s: "About " + self.label)
        if self.broken:
            raise RuntimeError("no such luck")


def case_menu():
    h.case("menu: one launcher row, the pages there are, back with C, HOME to the launcher")
    sh = boot()
    check([r[2] for r in sh.rows] == ["Settings", "Files", "USB disk mode", "Storage and recovery"],
          "one Settings row (%r)" % ([r[2] for r in sh.rows],))
    check([r[0] for r in sh.rows][0] == 200, "in U03's range")
    check("zeniba_display" in sh.extensions and "zeniba_prefs" in sh.extensions, "both attached (%r)" % (sh.extensions,))
    press(sh, HOME)
    check(select(sh, "Settings"), "Settings listed")
    press(sh, A)
    check(sh.mode == "settings" and menu_labels(sh) == ["Display", "Power", "Set clock", "Boot apps"],
          "the pages in the image and no placeholder (%r)" % (menu_labels(sh),))
    check(not any("failed to import" in s for s in sh.logged.lines), "an absent page leaves no log line")
    for label, mode in (("Display", "display"), ("Power", "power"), ("Set clock", "setclock"), ("Boot apps", "bootapps")):
        press(sh, A)
        check(sh.mode == mode, "%s opens (%r)" % (label, sh.mode))
        press(sh, B if mode == "setclock" else C)
        check(sh.mode == "settings" and (">" + label) in last_shell_text(),
              "back on its row (%r)" % (last_shell_text(),))
        press(sh, DOWN)
    press(sh, C)
    check(sh.mode == "launcher" and z.phase(FG) == HELD, "C leaves the menu; the clock is still held")
    press(sh, A)
    press(sh, A)
    press(sh, HOME)
    check(sh.mode == "launcher", "HOME from a page goes to the launcher")
    press(sh, HOME)
    h.down()

    h.case("menu: later pages register by themselves, in order; a broken one is dropped alone")
    wifi, system = FakePage(10, "Wi-Fi"), FakePage(90, "System", broken=True)
    sys.modules["zeniba_wifi_page"], sys.modules["zeniba_system"] = wifi, system
    try:
        sh = boot()
    finally:
        del sys.modules["zeniba_wifi_page"]
        del sys.modules["zeniba_system"]
    press(sh, HOME)
    check(select(sh, "Settings"), "Settings listed")
    press(sh, A)
    check(menu_labels(sh) == ["Wi-Fi", "Display", "Power", "Set clock", "Boot apps"],
          "a page whose attach() raised has no row (%r)" % (menu_labels(sh),))
    check("testSystem" not in sh.screens and sh.logged.has("extension zeniba_system attach() raised"),
          "nor a screen, and the log says why")
    check("About Wi-Fi" in last_shell_text(), "the page's own detail (%r)" % last_shell_text())
    press(sh, A)
    check(sh.mode == "testWi-Fi", "A opens the page")
    press(sh, UP)
    check(wifi.keys == [UP] and sh.mode == "settings", "the page gets its keys and goes back")
    sys.modules["zeniba_prefs"].add_page(sh, 95, "Late", lambda s, k: 1 // 0, lambda s: 1 // 0)
    press(sh, UP)
    check("detail failed" in last_shell_text(), "a detail that raises is contained (%r)" % last_shell_text())
    press(sh, A)
    check(sh.mode == "settings" and "Late failed" in last_shell_text(), "so is a page that does not open")
    h.down()

    h.case("menu: a file on the private volume never runs as a settings page")
    volume(BASE, ("clock", None))
    shellkit.boot()
    with open("/zeniba_wifi_page.py", "w") as f:
        f.write("import sys\nsys.modules['shadowed'] = 1\n\n\ndef attach(sh):\n    pass\n")
    h.down()
    # As on the badge, where "" is on the path and the private volume is "/".
    path = list(sys.path)
    sys.path.append("/")
    sh = shell()
    after = list(sys.path)
    sys.path[:] = path
    check("shadowed" not in sys.modules and "zeniba_wifi_page" not in sh.extensions,
          "the owner's zeniba_wifi_page.py did not run (%r)" % (sh.extensions,))
    sys.modules.pop("shadowed", None)
    sys.modules.pop("zeniba_wifi_page", None)
    check(after == path + ["/"], "the path is as the boot set it (%r)" % (after,))
    h.down()


# ---- the file ----

def case_file():
    h.case("preferences: defaults without a file, one write for a change, kept over a reboot")
    sh = boot(wifi=WIFI)
    check(prefs().values == DEFAULTS and prefs().reason == "no saved preferences" and stored() is None,
          "no file: the defaults, and none is made (%r %r)" % (prefs().values, prefs().reason))
    check(lit() == 128 and sh.auto_blank_ms == 0, "128 and no screen off")
    sel, wifi = h.read("/zeniba/selection.json"), h.read("/system/wifi.json")
    public = h.digest(h.PUBLIC)
    scr = page(sh, 2)
    press(sh, A)
    press(sh, DOWN)
    press(sh, A)
    check(sh.mode == "display" and scr.message == "Saved." and stored() == {"v": 1, "display": dict(DEFAULTS, off=30)},
          "Screen off 30 s is in the file (%r)" % (stored(),))
    check(sh.auto_blank_ms == 30000, "and in use at once (%r)" % (sh.auto_blank_ms,))
    w0 = h.writes()
    press(sh, A)
    press(sh, A)
    check(h.writes() == w0 and scr.message == "Unchanged; nothing written.", "the same choice writes nothing")
    press(sh, A)
    press(sh, DOWN)
    press(sh, C)
    check(h.writes() == w0 and prefs().get("off") == 30, "C leaves the choice as it was")
    press(sh, DOWN)
    press(sh, A)
    check(stored()["display"]["usb"] is False, "Awake on USB switches off (%r)" % (stored(),))
    check(h.read("/zeniba/selection.json") == sel and h.read("/system/wifi.json") == wifi
          and h.digest(h.PUBLIC) == public, "the boot selection and the Wi-Fi file are untouched")
    check(sorted(os.listdir("/zeniba")) == ["device.json", "selection.json"], "no temporary file is left")
    sh = shell()
    check(prefs().values == dict(DEFAULTS, off=30, usb=False) and prefs().reason == "" and sh.auto_blank_ms == 30000,
          "a reboot loads them (%r)" % (prefs().values,))
    h.down()


def case_bad_files():
    h.case("preferences: a bad file or field reads as the default and is not rewritten")
    volume(BASE, ("clock", None))
    for data, want, why in (
            (b"not json", {}, "not JSON"),
            (b"\xff\xfe\x00", {}, "not JSON"),
            (b"[1]", {}, "not a JSON object"),
            (b'{"display": {"level": 48}}', {}, "unsupported version None"),
            (b'{"v": 2, "display": {"level": 48}}', {}, "unsupported version 2"),
            (b'{"v": true, "display": {"level": 48}}', {}, "unsupported version True"),
            (b'{"v": 1, "display": {"level": 48, "pad": "' + b"x" * 3000 + b'"}}', {}, "larger than 2048"),
            (b'{"v": 1, "display": 7}', {}, "not a section"),
            (b'{"v": 1, "display": {"level": 0, "dim": 15}}', {"dim": 15}, "level"),
            (b'{"v": 1, "display": {"level": 129, "off": "30", "dim": false, "usb": 0}}', {}, "dim, level, off, usb"),
            (b'{"v": 1, "display": {"level": 48}}', {"level": 48}, "")):
        shellkit.boot()
        store(data)
        h.down()
        sh = shell()
        check(prefs().values == dict(DEFAULTS, **want) and why in prefs().reason and (why or not prefs().reason),
              "a bad file (%s): %r (%r)" % (why, want, prefs().reason))
        check(h.read(FILE) == data and lit() == want.get("level", 128) and sh.mode == "app",
              "the file stays, the badge boots at a level it has (%r)" % (lit(),))
        h.down()
    h.case("preferences: a save keeps sections and fields it does not know")
    volume(BASE, ("clock", None))
    shellkit.boot()
    store({"v": 1, "clock": {"zone": "Europe/Budapest"}, "display": {"level": 48, "new": [1, 2]}})
    h.down()
    shell()
    p = prefs()
    check(p.save(level=96) is True and stored() == {"v": 1, "clock": {"zone": "Europe/Budapest"},
                                                  "display": dict(DEFAULTS, level=96, new=[1, 2])},
          "another page's section and a newer field stay (%r)" % (stored(),))
    check(p.reset() is True and stored() == {"v": 1, "clock": {"zone": "Europe/Budapest"}, "display": {"new": [1, 2]}},
          "a reset removes this page's fields only (%r)" % (stored(),))
    w0 = h.writes()
    for bad in ({"level": 0}, {"level": 129}, {"usb": 1}, {"dim": True}, {"nothing": 1}):
        try:
            p.save(**bad)
            check(False, "save(%r) refused" % (bad,))
        except ValueError:
            check(h.writes() == w0 and p.values == DEFAULTS, "save(%r) refused, nothing written" % (bad,))
    zd = sys.modules["zeniba_device"]
    name = zd.Section("profile", {"name": ("", lambda v: isinstance(v, str) and len(v) < 3000)})
    check(name.save(name="Ada") and name.load() == {"name": "Ada"}, "a field can check its own value")
    before = h.read(FILE)
    try:
        name.save(name="x" * 2500)
        check(False, "a file over the limit is refused")
    except ValueError:
        check(h.read(FILE) == before and name.get("name") == "Ada", "a file over the limit is refused, the old one stays")
    h.down()


def case_save_fails():
    h.case("preferences: a save that fails changes nothing, in the file or on the panel")
    sh = boot(saved=dict(DEFAULTS, level=96))
    zd = sys.modules["zeniba_device"]
    before = h.read(FILE)
    scr = page(sh)
    rp2.refuse["after"], rp2.refuse["count"] = 0, 10 ** 6
    press(sh, A)
    press(sh, UP)
    press(sh, UP)
    check(lit() == 176, "two levels up in the preview (%r)" % (lit(),))
    press(sh, A)
    check(sh.mode == "display" and scr.message.startswith("Not saved") and not scr.good,
          "a refused write is an error (%r)" % (scr.message,))
    check(lit() == 96 and sh.level == 96 and prefs().get("level") == 96 and h.read(FILE) == before,
          "the old level is back on the panel, in use and in the file (%r %r)" % (lit(), sh.level))
    press(sh, DOWN)
    press(sh, DOWN)
    press(sh, A)
    press(sh, DOWN)
    press(sh, A)
    check(scr.message.startswith("Not saved") and sh.auto_blank_ms == 0, "a refused time is not in use")
    press(sh, UP)
    press(sh, UP)
    press(sh, UP)
    press(sh, A)
    press(sh, A)
    check(scr.message.startswith("Not reset") and lit() == 96 and prefs().get("level") == 96,
          "a refused reset keeps the settings (%r)" % (scr.message,))
    rp2.refuse["count"] = 0
    check(prefs().save(level=176) is True, "the retry works")
    real = zd._read

    def unreadable():
        raise OSError(5)

    zd._read = unreadable
    w0 = h.writes()
    try:
        check(prefs().load() == DEFAULTS and "unreadable" in prefs().reason, "a file that cannot be read: the defaults")
        try:
            prefs().save(level=48)
            check(False, "a save over a file that cannot be read is refused")
        except OSError:
            check(h.writes() == w0, "a save over a file that cannot be read is refused: other settings may be in it")
    finally:
        zd._read = real
    tries = []

    def broken(path, mode="r"):
        if mode == "rb":
            tries.append(path)
            raise OSError(5)
        return open(path, mode)

    zd.open = broken
    try:
        prefs().save(level=48)
        check(False, "a file whose reads fail is not replaced")
    except OSError:
        check(h.writes() == w0 and len(tries) == 3, "a file whose reads fail is not replaced (%r)" % (tries,))
    finally:
        del zd.open
    zv = sys.modules["zeniba_volumes"]
    real = zv.private_available
    zv.private_available = lambda: False
    try:
        check(prefs().load() == DEFAULTS and prefs().reason == "private volume not mounted", "no private volume: the defaults")
        try:
            prefs().save(level=48)
            check(False, "no private volume: a save raises")
        except OSError:
            check(h.writes() == w0, "no private volume: a save raises and writes nothing")
    finally:
        zv.private_available = real
    h.down()

    h.case("preferences: power lost at every operation of a save")
    volume(BASE, ("clock", None))
    shellkit.boot()
    import zeniba_device

    old, new = dict(DEFAULTS, level=96), dict(DEFAULTS, level=230)
    fields = dict((k, (v, (v, 96, 230) if k == "level" else (v,))) for k, v in DEFAULTS.items())
    zeniba_device.Section("display", fields).save(level=96)
    h.down()
    start = bytes(rp2.FLASH)
    got, cuts = [], 0
    for partial in (False, True):
        for k in range(100):
            rp2.FLASH[:] = start
            shellkit.boot()
            s = sys.modules["zeniba_device"].Section("display", fields)
            s.load()
            rp2.cut["after"], rp2.cut["partial"], rp2.cut["hits"] = k, partial, 0
            try:
                s.save(level=230)
                done = True
            except OSError:
                done = False
            hit = rp2.cut["hits"] > 0
            rp2.cut["after"] = -1
            h.down()
            shellkit.boot()
            s = sys.modules["zeniba_device"].Section("display", fields)
            v = s.load()
            got.append((v == new or (v == old and not done)) and s.reason == "")
            cuts += hit
            h.down()
            if not hit:
                break
    check(all(got) and cuts >= 4, "a reboot reads the old or the new settings, whole (%d cuts, %r)" % (cuts, got))


# ---- the Display page ----

def case_preview():
    h.case("brightness: five levels shown at once, kept only with A")
    sh = boot()
    zd = sys.modules["zeniba_display"]
    check(len(zd.LEVELS) == 5 and min(zd.LEVELS) > 0 and zd.LEVELS[2] == 128 and list(zd.LEVELS) == sorted(zd.LEVELS),
          "five levels, none dark, 128 in the middle (%r)" % (zd.LEVELS,))
    page(sh)
    press(sh, A)
    check(sh.mode == "displevel" and lit() == 128, "the preview opens at the saved level")
    w0, seen = h.writes(), []
    for key in (UP, UP, UP, DOWN, DOWN, DOWN, DOWN, DOWN):
        press(sh, key)
        seen.append(lit())
    check(seen == [176, 230, 230, 176, 128, 96, 48, 48], "each press shows its level, the ends do not wrap (%r)" % (seen,))
    check(h.writes() == w0 and sh.level == 128 and stored() is None, "nothing is saved yet")
    for key, name in ((B, "B"), (C, "C"), (HOME, "HOME")):
        if sh.mode != "displevel":
            page(sh)
            press(sh, A)
            press(sh, UP)
        press(sh, key)
        check(sh.mode == ("launcher" if key == HOME else "display") and lit() == 128 and stored() is None,
              "%s puts the saved level back (%r %r)" % (name, lit(), sh.mode))
    page(sh)
    press(sh, A)
    board._hold(DOWN, 1500)
    run(sh, 1600)
    check(lit() == 48, "a held button goes on to the end (%r)" % (lit(),))
    press(sh, UP)
    press(sh, A)
    check(sh.mode == "display" and lit() == 96 and sh.level == 96 and stored()["display"]["level"] == 96,
          "A keeps the level shown (%r)" % (stored(),))
    sh = shell()
    check(lit() == 96, "a reboot lights it before the apps start (%r)" % (lit(),))
    h.down()

    h.case("brightness: ten seconds without a press put the saved level back")
    sh = boot(saved=dict(DEFAULTS, dim=15, off=30))
    scr = page(sh)
    press(sh, A)
    press(sh, UP)
    run(sh, 9000)
    check(lit() == 176 and sh.mode == "displevel", "nine seconds: still shown")
    check(not sh.can_blank(), "the preview may not go dark")
    press(sh, UP)
    run(sh, 9800)
    check(lit() == 230, "each press starts the ten seconds again (%r)" % (lit(),))
    run(sh, 300)
    check(sh.mode == "display" and lit() == 128 and "Not kept" in scr.message and prefs().get("level") == 128,
          "then the saved level is back, on the Display page (%r %r)" % (lit(), scr.message))
    run(sh, 14000)
    check(lit() == 128, "the idle time starts after the preview, not before (%r)" % (lit(),))
    run(sh, 1200)
    check(lit() == 48, "and the dim follows")
    press(sh, HOME)
    page(sh)
    press(sh, A)
    press(sh, UP)
    sh.open_launcher("something else came up")
    run(sh, 20)
    check(lit() == 128 and not sh.screens["displevel"][0].trying, "any way out of the screen ends the preview (%r)" % (lit(),))
    h.down()


def case_reset():
    h.case("reset: asks first, then only the display settings go")
    sh = boot(saved=dict(DEFAULTS, level=230, dim=15, off=30, usb=False, motion=False))
    sel = h.read("/zeniba/selection.json")
    scr = page(sh, 6)
    before = h.read(FILE)
    for key in (B, C, UP, A | B):
        press(sh, A)
        check(sh.mode == "dispreset", "Reset display asks first")
        press(sh, key)
        check(sh.mode == "display" and h.read(FILE) == before and lit() == 230, "button %d keeps the settings" % key)
    press(sh, A)
    run(sh, 60000)
    check(lit() == 230 and not sh.blanked, "the question stays lit")
    press(sh, A)
    check(scr.message == "Display settings reset." and prefs().values == DEFAULTS and stored() == {"v": 1},
          "A resets the settings and the file (%r)" % (stored(),))
    check(lit() == 128 and sh.level == 128 and sh.auto_blank_ms == 0, "in use at once (%r)" % (lit(),))
    check(motion() is True, "Home motion is on again")
    run(sh, 60000)
    check(lit() == 128, "no dim and no screen off after it")
    check(h.read("/zeniba/selection.json") == sel, "the boot selection stays")
    h.down()


# ---- Home motion (GH02) ----

# Everything another choice or page keeps, none of it at its default.
OTHERS = {"level": 96, "dim": 60, "off": 300, "usb": False, "auto": False, "cal": [100, 9000]}
REST = {"profile": {"n": "Ada", "s": False}, "future": {"x": 1}}


def motion():
    return sys.modules["zeniba_display"].home_motion()


def saved_file(display):
    """A badge whose file has that display section and other pages' ones."""
    volume(BASE, ("clock", None), wifi=WIFI)
    shellkit.boot()
    store(dict(REST, v=1, display=display))
    h.down()
    return shell()


def case_motion():
    h.case("home motion: on by default, switched on the page, kept over a reboot")
    sh = boot(wifi=WIFI)
    check(motion() is True and stored() is None, "on without a file, and none is made")
    sel, wifi, public = h.read("/zeniba/selection.json"), h.read("/system/wifi.json"), h.digest(h.PUBLIC)
    scr = page(sh, 5)
    check(">Home motion On" in last_shell_text(), "the row says On (%r)" % last_shell_text())
    for want, word in ((False, "Off"), (True, "On"), (False, "Off")):
        press(sh, A)
        check(scr.message == "Saved." and motion() is want and stored()["display"]["motion"] is want
              and (">Home motion " + word) in last_shell_text(),
              "A switches Home motion %s (%r)" % (word, stored()))
        sh = shell()
        check(motion() is want and prefs().reason == "", "a reboot keeps Home motion %s" % word)
        scr = page(sh, 5)
    check(h.read("/zeniba/selection.json") == sel and h.read("/system/wifi.json") == wifi
          and h.digest(h.PUBLIC) == public, "the boot selection, Wi-Fi file and apps are untouched")
    h.down()

    h.case("home motion: a file from before it reads as on; a switch keeps every other preference")
    sh = saved_file(dict(OTHERS, newer=[1]))
    before = h.read(FILE)
    check(motion() is True and prefs().reason == "" and prefs().values == dict(DEFAULTS, **OTHERS),
          "a legacy file: on, its choices loaded (%r %r)" % (prefs().values, prefs().reason))
    check(h.read(FILE) == before, "and not rewritten")
    page(sh, 5)
    press(sh, A)
    check(stored() == dict(REST, v=1, display=dict(OTHERS, newer=[1], motion=False)),
          "only motion changes (%r)" % (stored(),))
    check(prefs().save(level=128) is True and stored()["display"]["motion"] is False,
          "another choice keeps Home motion off")
    h.down()

    h.case("home motion: an invalid value reads as on and is not rewritten")
    for bad in (0, 1, "false", None, [], {}):
        sh = saved_file(dict(OTHERS, motion=bad))
        before = h.read(FILE)
        check(motion() is True and "motion" in prefs().reason and prefs().values == dict(DEFAULTS, **OTHERS),
              "invalid %r: on, the rest loaded (%r %r)" % (bad, prefs().values, prefs().reason))
        check(h.read(FILE) == before, "invalid %r: the file stays" % (bad,))
        h.down()
    sh = saved_file(dict(OTHERS, motion="off"))
    page(sh, 5)
    press(sh, A)
    check(stored() == dict(REST, v=1, display=dict(OTHERS, motion=False)),
          "a switch replaces the invalid value (%r)" % (stored(),))
    h.down()

    h.case("home motion: a failed save keeps the choice; recovery and a settings format")
    sh = saved_file(dict(OTHERS, motion=False))
    before = h.read(FILE)
    scr = page(sh, 5)
    rp2.refuse["after"], rp2.refuse["count"] = 0, 10 ** 6
    press(sh, A)
    rp2.refuse["count"] = 0
    check(scr.message.startswith("Not saved") and motion() is False and h.read(FILE) == before,
          "a refused write changes nothing (%r)" % (scr.message,))
    sh = shell(held=C)
    check(sh.mode == "recovery" and "zeniba_display" not in sh.extensions and h.read(FILE) == before,
          "a recovery boot runs no settings code and leaves the file")
    sh = shell()
    check(motion() is False, "the next ordinary boot reads it again")
    h.down()
    # Both littlefs superblocks zeroed: the settings volume cannot be mounted.
    rp2.FLASH[h.PRIVATE[0]:h.PRIVATE[0] + 8192] = b"\x00" * 8192
    sh = shell()
    check(motion() is True and prefs().reason == "private volume not mounted", "an unusable settings volume: on")
    shellkit.to_recovery(sh, "Format settings volume")
    press(sh, A)
    for _ in range(3):
        press(sh, B)
    sh = shell()
    check(stored() is None and motion() is True, "after a settings format: on")
    h.down()


# ---- idle ----

def case_idle():
    h.case("idle: dim, then off, over a running app; only the dark panel eats the press")
    sh = boot(wifi=WIFI, saved=dict(DEFAULTS, level=176, dim=15, off=30))
    run(sh, 1500)
    out = z.modules(FG)["main"].OUT[2]
    fg, wk = z.occupant(FG), z.occupant(WK)
    press(sh, A)
    out[:] = []
    frames = len(shell_frames())
    run(sh, 14900)
    check(lit() == 176, "not before 15 s")
    run(sh, 200)
    check(lit() == 48 and not sh.blanked, "dim at 15 s (%r)" % (lit(),))
    press(sh, UP)
    check(lit() == 176 and out == [UP], "a press on a dim panel lights it and reaches the app (%r %r)" % (lit(), out))
    run(sh, 15100)
    ticks, t0 = worker_out()[0], z._ticks_ms()
    run(sh, 15000)
    check(lit() == 0 and sh.blanked, "off at 30 s (%r)" % (lit(),))
    run(sh, 20000)
    check(lit() == 0, "the dim does not light a dark panel (%r)" % (lit(),))
    check(sh.mode == "app" and len(shell_frames()) == frames, "the shell drew nothing")
    check(z.occupant(FG) == fg and z.phase(FG) == RUNNING and clock_seconds(since=t0), "the clock kept running")
    check(z.occupant(WK) == wk and worker_out()[0] > ticks and not any(e[0] == "leave" for e in dev.log),
          "so did the worker and the network")
    press(sh, HOME)
    check(lit() == 176 and sh.mode == "app" and z.phase(FG) == RUNNING and out == [UP],
          "the press on a dark panel only lights it, at the saved level (%r)" % (lit(),))
    h.down()

    h.case("idle: a held app, an edit in progress and the frame stay as they were")
    sh = boot(saved=dict(DEFAULTS, dim=15, off=30))
    press(sh, HOME)
    shellkit.open_setting(sh, "Set clock")
    press(sh, UP)
    scr = sh.screens["setclock"][0]
    t, frame = list(scr.t), len(shell_frames())
    run(sh, 60000)
    check(sh.blanked and len(shell_frames()) == frame, "dark, and no frame drawn for it")
    press(sh, UP)
    check(scr.t == t and sh.mode == "setclock" and z.phase(FG) == HELD and lit() == 128,
          "the edit is still open and the clock app still held (%r)" % (scr.t,))
    h.down()

    h.case("idle: dim never brightens, and off wins")
    sh = boot(saved=dict(DEFAULTS, level=48, dim=15))
    lights = []
    real = board.backlight

    def spy(level):
        lights.append(level)
        real(level)

    board.backlight = spy
    try:
        run(sh, 60000)
        press(sh, A)
        check(not [v for v in lights if v != 48], "at the lowest level a dim changes nothing (%r)" % (lights,))
        sys.modules["zeniba_display"].LEVELS = (20, 96, 128, 176, 230)
        sh.set_level(20)
        del lights[:]
        run(sh, 60000)
        check(lights == [], "a level under the dim is never raised to it (%r)" % (lights,))
        h.down()
        sh = boot(saved=dict(DEFAULTS, dim=60, off=30))
        del lights[:]
        run(sh, 120000)
        check(lights == [0], "screen off before the dim: no dim at all (%r)" % (lights,))
        h.down()
        sh = boot(saved=dict(DEFAULTS, dim=30, off=30))
        del lights[:]
        run(sh, 60000)
        check(lights == [0], "both at once: off (%r)" % (lights,))
    finally:
        board.backlight = real
    h.down()


def case_awake():
    h.case("idle: USB power keeps the panel lit, unless switched off")
    sh = boot(saved=dict(DEFAULTS, dim=15, off=30))
    board._state["usb"] = True
    run(sh, 120000)
    check(lit() == 128 and not sh.blanked, "two minutes on USB: lit")
    board._state["usb"] = False
    run(sh, 14900)
    check(lit() == 128, "unplugged, the idle time starts from there")
    run(sh, 200)
    check(lit() == 48, "then dim")
    run(sh, 15100)
    check(sh.blanked, "then off")
    board._state["usb"] = True
    run(sh, 20)
    check(not sh.blanked and lit() == 128, "plugging USB in lights the panel (%r)" % (lit(),))
    page(sh, 3)
    press(sh, A)
    check(prefs().get("usb") is False, "Awake on USB off")
    run(sh, 15100)
    check(lit() == 48, "the panel dims on USB too")
    run(sh, 15100)
    check(sh.blanked, "and goes off")
    h.down()

    h.case("idle: recovery, a preview, a deletion and busy pages are never dimmed or dark")
    sh = boot(saved=dict(DEFAULTS, dim=15, off=30))
    press(sh, HOME)
    sh.busy_begin()
    run(sh, 60000)
    check(lit() == 128, "a deletion stays lit (%r)" % (lit(),))
    sh.busy_end()
    run(sh, 14900)
    check(lit() == 128, "and the idle time starts when it ends")
    sh.keep_awake("test")
    run(sh, 60000)
    check(lit() == 128 and not sh.blanked, "so does a page that calls keep_awake()")
    sh.keep_awake("test", False)
    run(sh, 15100)
    check(lit() == 48, "released, it dims")
    sh.keep_awake("test")
    run(sh, 20)
    check(lit() == 128, "keep_awake() ends a dim (%r)" % (lit(),))
    sh.keep_awake("test", False)
    check(select(sh, "Storage and recovery"), "recovery listed")
    press(sh, A)
    run(sh, 60000)
    check(sh.mode == "recovery" and lit() == 230, "recovery stays at 230 (%r)" % (lit(),))
    h.down()

    h.case("idle: starting an app from a dimmed launcher lights the panel first")
    sh = boot(selection=(None, "ticker"), saved=dict(DEFAULTS, dim=15))
    check(select(sh, "clock"), "clock listed")
    run(sh, 15100)
    check(lit() == 48, "the launcher dims")
    seen = []
    sh.on("started", lambda slot, gen, proc: seen.append(lit()))
    press(sh, A)
    check(seen == [128], "lit before the app has started (%r)" % (seen,))
    h.down()

    h.case("boot: recovery and a display that failed")
    sh = boot(saved=dict(DEFAULTS, level=48, off=30), held=C)
    run(sh, 60000)
    check(sh.mode == "recovery" and lit() == 230 and "zeniba_display" not in sh.extensions,
          "a gesture boot runs no settings code and stays at 230 (%r)" % (lit(),))
    sh = shell(display_status=1)
    run(sh, 60000)
    check(lit() is None and "zeniba_display" in sh.extensions, "a failed display gets no backlight call (%r)" % (lit(),))
    h.down()


case_menu()
case_file()
case_bad_files()
case_save_fails()
case_preview()
case_reset()
case_motion()
case_idle()
case_awake()
h.finish("display")

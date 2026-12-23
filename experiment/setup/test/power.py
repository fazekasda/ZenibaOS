# SPDX-License-Identifier: Apache-2.0
#
# SET07 fixture: the Power page, the rear lights, Wi-Fi power saving and
# the automatic brightness (docs/power-settings.md), on the U03 image's
# modules. U04's Screen off and Sleep are in the candidate fixture.
#
#   micropython -X heapsize=96M power.py <src> <fakes> <volumes test dir>
#
# Prints "power: ok".
import json
import os
import sys

import shellkit
from shellkit import (A, B, BASE, C, DOWN, HOME, UP, WIFI, board, check, h, last_shell_text, press, rp2,  # noqa: F401
                      run, select, shell, shell_frames, volume)

shellkit.EXTRA = shellkit.EXTRA + ("zeniba_prefs", "zeniba_files", "zeniba_display", "zeniba_device",
                                   "zeniba_power_page")
FILE = "/zeniba/device.json"
POWER = {"psave": False, "rear": 0}


def lit():
    return board._state["backlight"]


def rear():
    return board._state["lights"]


def pp():
    return sys.modules["zeniba_power_page"]


def zd():
    return sys.modules["zeniba_display"]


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


def boot(selection=("clock", "ticker"), wifi=None, display=None, power=None, **state):
    """A badge with apps and, if given, those sections in the file."""
    volume(BASE, selection, wifi=wifi)
    if display is not None or power is not None:
        rec = {"v": 1}
        if display is not None:
            rec["display"] = display
        if power is not None:
            rec["power"] = power
        shellkit.boot()
        store(rec)
        h.down()
    return shell(**state)


def to_launcher(sh):
    if sh.mode == "app":
        press(sh, HOME)
    elif sh.mode != "launcher":
        sh.open_launcher("")


def power_page(sh, row=0):
    to_launcher(sh)
    check(shellkit.open_setting(sh, "Power") and sh.mode == "power", "Power opens from Settings (%r)" % sh.mode)
    for _ in range(row):
        press(sh, DOWN)
    return sh.screens["power"][0]


def auto_screen(sh, row=0):
    to_launcher(sh)
    check(shellkit.open_setting(sh, "Display") and sh.mode == "display", "Display opens (%r)" % sh.mode)
    for _ in range(4):
        press(sh, DOWN)
    check("Auto brightness" in last_shell_text(), "the Display page has Auto brightness (%r)" % last_shell_text())
    press(sh, A)
    check(sh.mode == "autolight", "A opens it (%r)" % sh.mode)
    for _ in range(row):
        press(sh, DOWN)
    return sh.screens["autolight"][0]


class Spy:
    """Counts calls of a board function, and can make it raise."""

    def __init__(self, name):
        self.name, self.calls, self.fail = name, [], None
        self.real = getattr(board, name)
        setattr(board, name, self)

    def __call__(self, *args):
        self.calls.append(args)
        if self.fail is not None:
            raise self.fail
        return self.real(*args)

    def undo(self):
        setattr(board, self.name, self.real)


def calibrate(sh, dark=200, bright=3000, on=True):
    """Takes both readings on the auto screen and turns it on."""
    scr = auto_screen(sh, 1)
    board._state["light"] = dark
    press(sh, A)
    check(scr.good and zd().PREFS.get("cal")[0] == dark, "the dark reading is kept (%r)" % (scr.message,))
    press(sh, DOWN)
    board._state["light"] = bright
    press(sh, A)
    check(scr.good and zd().PREFS.get("cal") == [dark, bright], "the bright reading is kept (%r)" % (scr.message,))
    if on:
        press(sh, UP)
        press(sh, UP)
        press(sh, A)
        check(zd().PREFS.get("auto") is True, "auto brightness on (%r)" % (scr.message,))
    return scr


# ---- the page ----

def case_page():
    h.case("power: the page between Display and Set clock; readings without a write; extras off")
    lights = Spy("lights")
    try:
        sh = boot(wifi=WIFI)
        to_launcher(sh)
        check(select(sh, "Settings"), "Settings listed")
        press(sh, A)
        labels = [i.label for i in sh.screens["settings"][0].items(sh)]
        check(labels == ["Display", "Power", "Set clock", "Boot apps"], "Power is page 30 (%r)" % (labels,))
        check(pp().PREFS.values == POWER and stored() is None, "no file: both off, and none is made")
        check(lights.calls == [] and rear() == [0, 0, 0, 0], "the rear lights are not touched (%r)" % (lights.calls,))
        check(sh.wifi.power_save() is False and sh.svc.power_save is False, "the radio keeps PM_NONE")
        w0 = h.writes()
        board._state["battery_mv"] = 3700
        mv, pct = board.battery()
        scr = power_page(sh)
        text = last_shell_text()
        check("USB power" in text and "No" in text and "3700 mV" in text and ("~%d%%" % pct) in text,
              "USB, millivolts and an approximate percentage (%r)" % (text,))
        check("Rough readings" in text, "the page says the readings are approximate")
        board._state["usb"] = True
        board._state["battery_mv"] = 4100
        press(sh, A)
        text = last_shell_text()
        check("Yes" in text and "4100 mV" in text, "A reads again (%r)" % (text,))
        press(sh, DOWN)
        check("Reads high while on USB." in last_shell_text(), "on USB the battery is said to read high (%r)"
              % last_shell_text())
        everything = " ".join(" ".join(f) for f in shell_frames())
        check("Charging" not in everything and everything.count("charging") == everything.count("not be charging"),
              "nothing says the badge is charging")
        check(h.writes() == w0, "reading writes nothing")
        battery = Spy("battery")
        try:
            run(sh, 30000)
            n = len(battery.calls)
            check(5 <= n <= 7, "the page reads every 5 s while it shows (%d)" % n)
            to_launcher(sh)
            del battery.calls[:]
            run(sh, 30000)
            check(battery.calls == [], "no battery readings off the page (%d)" % len(battery.calls))
            power_page(sh, 1)
            for err, word in ((16, "Busy"), (5, "Error")):
                battery.fail = OSError(err)
                press(sh, A)
                check(word in last_shell_text() and sh.mode == "power", "a reading that raises %d shows %s (%r)"
                      % (err, word, last_shell_text()))
            battery.fail = None
        finally:
            battery.undo()
        press(sh, C)
        check(sh.mode == "settings" and ">Power" in last_shell_text(), "C goes back to its row")
        press(sh, A)
        press(sh, HOME)
        check(sh.mode == "launcher", "HOME goes to the launcher")
    finally:
        lights.undo()
    h.down()

    h.case("power: a bad section reads as the defaults")
    for sec, want in (({"psave": 1, "rear": 3}, POWER), ({"rear": True}, POWER), ({"rear": 2}, dict(POWER, rear=2)),
                      (7, POWER)):
        sh = boot(power=sec)
        run(sh, 20)
        check(pp().PREFS.values == want, "%r reads as %r (%r)" % (sec, want, pp().PREFS.values))
        check(rear() == ([128] * 4 if want["rear"] else [0] * 4), "and lights the rear (%r)" % (rear(),))
        h.down()


def case_psave():
    h.case("power: Wi-Fi power saving switches, persists and is applied again")
    sh = boot(wifi=WIFI)
    scr = power_page(sh, 3)
    press(sh, A)
    check(scr.good and stored() == {"v": 1, "power": dict(POWER, psave=True)}, "saved on (%r)" % (stored(),))
    check(sh.wifi.power_save() is True and sh.svc.power_save is True, "the radio has it now")
    check("On" in last_shell_text(), "the row says On")
    sh = shell()
    check(sh.wifi.power_save() is True and sh.svc.power_save is True,
          "reapplied after a reboot (%r)" % (sh.wifi.power_save(),))
    scr = power_page(sh, 3)
    rp2.refuse["after"], rp2.refuse["count"] = 0, 10 ** 6
    press(sh, A)
    rp2.refuse["count"] = 0
    check(not scr.good and scr.message.startswith("Not saved"), "a refused write is an error (%r)" % (scr.message,))
    check(sh.wifi.power_save() is True and pp().PREFS.get("psave") is True,
          "a failed save puts the radio back (%r)" % (sh.wifi.power_save(),))
    real = sh.wifi.set_power_save

    def refuses(on):
        raise RuntimeError("radio")

    sh.wifi.set_power_save = refuses
    w0 = h.writes()
    try:
        press(sh, A)
    finally:
        sh.wifi.set_power_save = real
    check(not scr.good and "did not take" in scr.message and h.writes() == w0 and pp().PREFS.get("psave"),
          "a radio that refuses: nothing saved (%r)" % (scr.message,))
    wifi = sh.wifi
    sh.wifi = None
    try:
        press(sh, UP)
        press(sh, DOWN)
        check("N/A" in last_shell_text() and "Not available" in last_shell_text(),
              "without the network module the row says so (%r)" % last_shell_text())
        press(sh, A)
        check(not scr.good and "not available" in scr.message and h.writes() == w0, "and A changes nothing")
    finally:
        sh.wifi = wifi
    h.down()
    sh = boot(power={"psave": True})
    check(sh.wifi.power_save() is True,
          "saved on without a network: set for the next join (%r)" % (sh.wifi.power_save(),))
    h.down()


def case_rear():
    h.case("power: rear lights Off, Low, High; dark with the panel, back with it")
    lights = Spy("lights")
    try:
        sh = boot(display={"off": 30})
        scr = power_page(sh, 4)
        press(sh, A)
        check(scr.good and rear() == [48] * 4 and stored()["power"]["rear"] == 1, "Low (%r)" % (rear(),))
        press(sh, A)
        check(rear() == [128] * 4 and "High" in last_shell_text(), "High (%r)" % (rear(),))
        press(sh, A)
        check(rear() == [0] * 4 and stored()["power"]["rear"] == 0, "Off again (%r)" % (rear(),))
        press(sh, A)
        n = len(lights.calls)
        run(sh, 10000)
        check(len(lights.calls) == n, "one lights() call per change (%d)" % (len(lights.calls) - n))
        run(sh, 25000)
        check(sh.blanked and lit() == 0 and rear() == [0] * 4, "the auto blank turns the rear lights off (%r)"
              % (rear(),))
        press(sh, A)
        check(not sh.blanked and rear() == [48] * 4, "the wake lights them again (%r)" % (rear(),))
        to_launcher(sh)
        check(select(sh, "Storage and recovery"), "recovery listed")
        press(sh, A)
        check(sh.mode == "recovery" and rear() == [0] * 4, "recovery turns them off (%r)" % (rear(),))
        sh.open_launcher("")
        run(sh, 20)
        check(rear() == [48] * 4, "the launcher lights them again")
        sh.bright_screen()
        sh.emit("notice", (0, 0, 0, 0, 0))
        check(rear() == [0] * 4, "a stop notice while the disk screen shows turns them off (%r)" % (rear(),))
        sh.bright = False
        run(sh, 20)
        sh = shell()
        run(sh, 20)
        check(rear() == [48] * 4, "a reboot lights the saved level (%r)" % (rear(),))
        sh = shell(held=C)
        run(sh, 1000)
        check(sh.mode == "recovery" and rear() == [0] * 4 and "zeniba_power_page" not in sh.extensions,
              "a gesture boot runs no settings code: off (%r)" % (rear(),))
        sh = shell()
        lights.fail = OSError(5)
        sh.open_launcher("")
        power_page(sh, 4)
        press(sh, A)
        run(sh, 1000)
        check(sh.mode == "power" and len([s for s in sh.logged.lines if "rear lights(" in s]) == 1,
              "lights() that raises is logged once and the page carries on")
        lights.fail = None
        run(sh, 20)
        check(rear() == [128] * 4, "and tried again (%r)" % (rear(),))
    finally:
        lights.undo()
    h.down()


# ---- automatic brightness ----

def case_auto():
    h.case("auto: off by default; needs two readings; follows the light a level at a time")
    light = Spy("light")
    try:
        sh = boot()
        run(sh, 10000)
        check(light.calls == [] and lit() == 128, "off by default: no sensor reading (%d)" % len(light.calls))
        scr = auto_screen(sh)
        check("Auto brightness Off" in last_shell_text() and "not factory calibrated" in last_shell_text(),
              "Off, and the readings are the wearer's own (%r)" % last_shell_text())
        w0 = h.writes()
        press(sh, A)
        check(not scr.good and "both readings" in scr.message and h.writes() == w0,
              "needs both readings (%r)" % (scr.message,))
        light.fail = OSError(16)
        press(sh, DOWN)
        press(sh, A)
        check(not scr.good and "Busy" in scr.message and h.writes() == w0, "a busy sensor saves nothing (%r)"
              % (scr.message,))
        light.fail = None
        h.down()

        sh = boot(display={"off": 30})
        scr = calibrate(sh)
        run(sh, 60000)
        check(sh.mode == "autolight" and not sh.blanked, "the auto screen stays lit")
        check(lit() == 128, "nothing moves while its own screen shows (%r)" % (lit(),))
        zd().PREFS.save(off=0)
        sh.set_auto_blank(0)
        board._state["light"] = 1600
        press(sh, C)
        check(sh.mode == "display" and ">Auto brightness On" in last_shell_text(), "back on Display, which says On")
        run(sh, 100)
        check(lit() == 128 and sh.level == 128, "1600 of 200-3000 is the middle level (%r)" % (lit(),))
        del light.calls[:]
        run(sh, 20000)
        n = len(light.calls)
        check(9 <= n <= 11, "one reading per 2 s (%d)" % n)
        board._state["light"] = 3000
        run(sh, 2000)
        check(lit() == 128, "one noisy reading does not move the level at once (%r)" % (lit(),))
        board._state["light"] = 1600
        run(sh, 10000)
        check(lit() == 128, "one noisy reading does not move the level (%r)" % (lit(),))
        board._state["light"] = 1977
        run(sh, 30000)
        check(lit() == 128, "a reading just past a midpoint does not move it (%r)" % (lit(),))
        seen = []
        real = board.backlight

        def spy(v):
            seen.append(v)
            real(v)

        board.backlight = spy
        try:
            board._state["light"] = 3000
            run(sh, 30000)
        finally:
            board.backlight = real
        check(seen == [176, 230] and sh.level == 230, "bright light: up one level at a time (%r)" % (seen,))
        board._state["light"] = 0
        run(sh, 40000)
        check(lit() == 48, "darkness: the lowest level, never 0 (%r)" % (lit(),))
        h.down()

        h.case("auto: the readings in either direction, too close, kept over a reboot")
        sh = boot()
        calibrate(sh, dark=3000, bright=200)
        press(sh, C)
        board._state["light"] = 200
        run(sh, 100)
        check(lit() == 230, "a sensor that falls with light works too (%r)" % (lit(),))
        sh = shell()
        board._state["light"] = 3000
        run(sh, 100)
        check(lit() == 48 and zd().PREFS.get("cal") == [3000, 200] and sh.logged.has("auto brightness: level 48"),
              "a reboot starts from the sensor (%r)" % (lit(),))
        scr = auto_screen(sh, 2)
        board._state["light"] = 3200
        press(sh, A)
        check(zd().PREFS.get("auto") is False and "too close" in scr.message, "readings too close: auto goes off (%r)"
              % (scr.message,))
        press(sh, UP)
        press(sh, UP)
        press(sh, A)
        check(not scr.good and "too close" in scr.message, "and cannot be turned on (%r)" % (scr.message,))
        h.down()
    finally:
        light.undo()


def case_auto_owners():
    h.case("auto: a preview, a dim, a dark and a bright screen keep their own level")
    light = Spy("light")
    try:
        sh = boot(display={"off": 60})
        calibrate(sh)
        board._state["light"] = 3000
        press(sh, C)
        run(sh, 100)
        check(lit() == 230, "bright: 230 (%r)" % (lit(),))
        for _ in range(4):
            press(sh, UP)
        press(sh, A)
        check(sh.mode == "displevel", "the preview opens (%r)" % sh.mode)
        press(sh, DOWN)
        check(lit() == 96, "the preview shows 2/5 (%r)" % (lit(),))
        board._state["light"] = 200
        run(sh, 6000)
        check(lit() == 96, "the preview keeps its level (%r)" % (lit(),))
        board._state["light"] = 3000
        press(sh, A)
        run(sh, 100)
        check(zd().PREFS.get("level") == 96 and lit() == 230 and sh.level == 230,
              "a kept level is the fallback; auto takes over again (%r %r)" % (lit(), sh.level))
        board._state["light"] = 3000
        run(sh, 40000)
        check(lit() == 230, "back at 230")
        press(sh, DOWN)
        zd().PREFS.save(dim=15)
        run(sh, 15100)
        check(lit() == 48 and not sh.blanked, "the dim (%r)" % (lit(),))
        board._state["light"] = 1600
        run(sh, 10000)
        check(lit() == 48, "the dim stays while the light changes (%r)" % (lit(),))
        press(sh, DOWN)
        check(lit() == 128, "a press ends it at the level the light gives (%r)" % (lit(),))
        run(sh, 60100)
        check(sh.blanked and lit() == 0, "screen off")
        del light.calls[:]
        board._state["light"] = 200
        run(sh, 20000)
        check(light.calls == [] and lit() == 0, "no readings while dark, and it stays dark (%d)" % len(light.calls))
        press(sh, DOWN)
        run(sh, 100)
        check(lit() == 48, "the wake lights it, then the light decides (%r)" % (lit(),))
        to_launcher(sh)
        check(select(sh, "Storage and recovery"), "recovery listed")
        press(sh, A)
        board._state["light"] = 3000
        del light.calls[:]
        run(sh, 20000)
        check(sh.mode == "recovery" and lit() == 230 and light.calls == [], "recovery stays at 230 and reads nothing")
        board._state["light"] = 200
        sh.open_launcher("")
        run(sh, 100)
        check(lit() == 48, "leaving it, the light decides (%r)" % (lit(),))
        board._state["usb"] = True
        run(sh, 120000)
        check(lit() == 48 and not sh.blanked, "Awake on USB still holds (%r)" % (lit(),))
        board._state["usb"] = False
        h.down()

        h.case("auto: a failing sensor falls back to the saved level and recovers")
        sh = boot(display={"level": 176})
        calibrate(sh)
        board._state["light"] = 200
        press(sh, C)
        run(sh, 100)
        check(lit() == 48, "dark: 48")
        light.fail = OSError(16)
        run(sh, 3000)
        check(lit() == 48, "one failed reading changes nothing (%r)" % (lit(),))
        run(sh, 3600)
        check(lit() == 176 and sh.level == 176 and sh.logged.has("light sensor failed 3 times"),
              "the saved level after three failed readings (%r)" % (lit(),))
        to_launcher(sh)
        shellkit.open_setting(sh, "Display")
        for _ in range(4):
            press(sh, DOWN)
        check("Saved lvl" in last_shell_text(), "Display says so (%r)" % last_shell_text())
        del light.calls[:]
        run(sh, 30000)
        check(3 <= len(light.calls) <= 4, "it tries again every 10 s (%d)" % len(light.calls))
        light.fail = None
        run(sh, 10100)
        check(lit() == 48 and sh.logged.has("light sensor reads again"), "and follows the light again (%r)" % (lit(),))
        h.down()

        h.case("auto: off and Reset display bring the saved level back and clear it")
        sh = boot(display={"level": 96})
        calibrate(sh)
        board._state["light"] = 3000
        press(sh, C)
        run(sh, 100)
        check(lit() == 230, "auto: 230")
        auto_screen(sh)
        press(sh, A)
        check(zd().PREFS.get("auto") is False and lit() == 96 and sh.level == 96,
              "turning auto off brings the saved level back (%r)" % (lit(),))
        press(sh, A)
        press(sh, C)
        run(sh, 100)
        check(lit() == 230, "on again")
        press(sh, DOWN)
        press(sh, DOWN)
        press(sh, A)
        check(sh.mode == "dispreset", "Reset display asks (%r)" % sh.mode)
        press(sh, A)
        run(sh, 5000)
        check(stored() is not None and "display" not in stored(), "Reset display clears auto brightness (%r)"
              % (stored(),))
        check(zd().PREFS.get("auto") is False and zd().PREFS.get("cal") is None and lit() == 128,
              "auto off, the readings gone, 3/5 in use (%r)" % (lit(),))
        h.down()
    finally:
        light.undo()


def case_reset_api():
    h.case("power: reset() for later tasks puts both choices back off")
    sh = boot(wifi=WIFI, power={"psave": True, "rear": 2}, display={"level": 48})
    run(sh, 20)
    check(rear() == [128] * 4 and sh.wifi.power_save() is True, "both on from the file")
    pp().reset(sh)
    run(sh, 20)
    check(stored() == {"v": 1, "display": {"level": 48}}, "the power section goes, Display's stays (%r)" % (stored(),))
    check(rear() == [0] * 4 and sh.wifi.power_save() is False and sh.svc.power_save is False, "both off in use")
    h.down()


case_page()
case_psave()
case_rear()
case_auto()
case_auto_owners()
case_reset_api()
h.finish("power")

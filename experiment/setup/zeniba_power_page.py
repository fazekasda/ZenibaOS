# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS SET07: the Power page of Settings, the rear lights and the
# automatic brightness (docs/power-settings.md). zeniba_prefs has the shell
# attach this module on an ordinary boot, after zeniba_display. Recovery and
# USB disk mode never run it.
#
#   Power page    USB power and the battery in millivolts, with a rough
#                 percentage that reads high on USB. Nothing here says the
#                 badge is charging: the board cannot tell. Wi-Fi power
#                 saving and the rear lights are saved choices, both off
#                 until the wearer turns them on.
#   Rear lights   Off, Low or High. Dark whenever the panel is: the auto
#                 blank, U04's Screen off and Sleep, recovery, its erase
#                 question and USB disk mode. Lit again when the panel is.
#   Auto          Under Display. Off until the wearer turns it on, and only
#                 with two light readings the wearer took: the board's raw
#                 sensor has no known direction or scale. It reads the
#                 sensor every POLL_MS on the shell's loop, smooths the
#                 readings and moves one of Display's five levels at a
#                 time, with hysteresis. It never sets 0. It stops while
#                 anything else owns the backlight (a preview, a dim, a
#                 dark or a bright screen, its own screen). After FAIL_MAX
#                 failed readings in a row the saved Display level is used
#                 until a reading works again.
#
# The settings: the "power" section of /zeniba/device.json for this page,
# and two fields of Display's own section for the automatic brightness, so
# that Reset display clears them too (zeniba_display.PREFS).
import time

import zeniba_device
import zeniba_display as zd
import zeniba_prefs
import zeniba_shell
import zeniba_ui as ui

ORDER = 30  # the page's place in Settings
MODE_POWER = "power"
MODE_AUTO = zd.MODE_AUTO

PREFS = zeniba_device.Section("power", {
    "psave": (False, (True, False)),  # Wi-Fi power saving
    "rear": (0, (0, 1, 2)),           # index into REAR
})

# The rear lights: name and level 0-255 of all four LEDs. The board squares
# the level, so Low is under 4% of the duty and High a quarter.
REAR = (("Off", 0), ("Low", 48), ("High", 128))

BATTERY_MS = 5000  # how often the page reads USB and the battery

# Automatic brightness. Readings are 0-65535, read_u16() scale.
POLL_MS = 2000      # one sensor reading per this, while it runs
RETRY_MS = 10000    # the pace while it has given up and uses the saved level
FAIL_MAX = 3        # failed readings in a row before that
SMOOTH = 2          # each reading moves the average by 1/4 of the difference
HYST = 64           # of 256 per level: how far past a midpoint before a move
MIN_SPAN = 512      # the least difference between the dark and bright readings
LIVE_MS = 1000      # the reading on the auto screen

A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01
HOME = 0x20

_diff = time.ticks_diff


def _ticks():
    return zeniba_shell._ticks()  # the shell's clock, which fixtures replace


def save(sh, prefs, **changes):
    """(good, message), as zeniba_display.save()."""
    try:
        written = prefs.save(**changes)
    except (OSError, ValueError, MemoryError) as e:
        sh.log("power settings not saved: %r" % (e,))
        return False, "Not saved: %r" % (e,)
    if not written:
        return True, "Unchanged; nothing written."
    sh.log("power settings saved: " + ", ".join("%s=%r" % c for c in sorted(changes.items())))
    return True, "Saved."


def calibrated(cal):
    """The wearer's two readings, far enough apart to tell light from dark."""
    return (isinstance(cal, list) and len(cal) == 2 and type(cal[0]) is int and type(cal[1]) is int
            and abs(cal[1] - cal[0]) >= MIN_SPAN)


# ---- Wi-Fi power saving ----

def wifi_api(sh):
    """zeniba_wifi with the SET03 calls, or None."""
    w = sh.wifi
    if w is None or not hasattr(w, "set_power_save") or not hasattr(w, "power_save"):
        return None
    return w


def apply_psave(sh, on):
    """Sets the radio's power saving. False when there is no way to."""
    w = wifi_api(sh)
    if w is None:
        return False
    try:
        w.set_power_save(on)
    except Exception as e:  # noqa: BLE001 - a radio that refuses keeps its setting
        sh.log("Wi-Fi power saving not set: %r" % (e,))
        return False
    return True


# ---- rear lights ----

class Rear:
    """Lights the rear LEDs at the saved level while the panel is lit."""

    def __init__(self):
        self.on = 0  # the level last set; 0 at boot, as the board leaves them
        self.err = False

    def want(self, sh):
        if sh.blanked or sh.bright or sh.mode is None or sh.mode in zeniba_shell.AWAKE_MODES:
            return 0
        return REAR[PREFS.get("rear")][1]

    def apply(self, sh):
        w = self.want(sh)
        if w == self.on:
            return
        try:
            sh.board.lights(w)
        except Exception as e:  # noqa: BLE001 - tried again on the next pass
            if not self.err:
                sh.log("rear lights(%d) raised %r" % (w, e))
            self.err = True
            return
        self.err = False
        self.on = w


# ---- automatic brightness ----

class Auto:
    """Moves the wearer's level with the light. The saved Display level is
    the fallback: with auto off, without readings and after FAIL_MAX
    failures."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.avg = None    # the smoothed reading; None until the next one
        self.idx = 0       # the LEVELS index in use
        self.level = None  # the level set; None while not running
        self.next_at = 0
        self.fails = 0
        self.fallback = False
        self.last = None   # the last reading, or the error it raised

    def wanted(self):
        return zd.PREFS.get("auto") and calibrated(zd.PREFS.get("cal"))

    def paused(self, sh):
        """Someone else has the backlight now."""
        return (sh.blanked or sh.bright or not sh.display_ok or sh.mode in zeniba_shell.AWAKE_MODES
                or sh.mode == MODE_AUTO or zd.LEVEL.trying or zd.IDLE.dimmed)

    def stop(self, sh):
        """Back to the saved level."""
        if self.level is not None or self.fallback:
            saved = zd.PREFS.get("level")
            if sh.level != saved:
                sh.set_level(saved)
            sh.log("auto brightness off; level %d" % saved)
        self.reset()

    def position(self, avg):
        """Where avg lies between the readings, 0 to (levels - 1) * 256."""
        dark, bright = zd.PREFS.get("cal")
        span, x = bright - dark, avg - dark
        if span < 0:
            span, x = -span, -x
        top = (len(zd.LEVELS) - 1) * 256
        return max(0, min(top, x * top // span))

    def step(self, sh):
        if not self.wanted():
            if self.level is not None or self.fallback:
                self.stop(sh)
            return
        now = _ticks()
        if self.paused(sh):
            # Afterwards it reads at once and starts the average again.
            self.avg = None
            self.next_at = now
            return
        if _diff(now, self.next_at) < 0:
            if self.level is not None and sh.level != self.level:
                # A kept preview or another page set the level: auto wins.
                sh.set_level(self.level)
            return
        try:
            r = sh.board.light()
        except Exception as e:  # noqa: BLE001 - EBUSY from a machine.ADC user, EIO, no sensor
            self.last = e
            self.fails += 1
            self.next_at = time.ticks_add(now, RETRY_MS if self.fallback else POLL_MS)
            if self.fails >= FAIL_MAX and not self.fallback:
                self.fallback = True
                self.level = None
                saved = zd.PREFS.get("level")
                sh.set_level(saved)
                sh.log("auto brightness: light sensor failed %d times (%r); level %d" % (self.fails, e, saved))
            return
        self.last = r
        self.next_at = time.ticks_add(now, POLL_MS)
        if self.fallback:
            sh.log("auto brightness: light sensor reads again")
            self.fallback = False
            self.avg = None
        self.fails = 0
        n = len(zd.LEVELS)
        if self.avg is None or self.level is None:
            self.avg = r
            idx = min(n - 1, (self.position(r) + 128) // 256)
        else:
            self.avg += (r - self.avg) >> SMOOTH
            p, idx = self.position(self.avg), min(self.idx, n - 1)
            if p >= idx * 256 + 128 + HYST and idx < n - 1:
                idx += 1
            elif p <= idx * 256 - 128 - HYST and idx > 0:
                idx -= 1
        level = zd.LEVELS[idx]
        self.idx = idx
        if level != self.level:
            sh.log("auto brightness: level %d (light %d)" % (level, self.avg))
        self.level = level
        if sh.level != level:
            sh.set_level(level)

    def text(self):
        """The Display row's value."""
        if not zd.PREFS.get("auto"):
            return "Off"
        if not calibrated(zd.PREFS.get("cal")):
            return "Setup"
        return "Saved lvl" if self.fallback else "On"


# ---- screens ----

def reading_text(r):
    if isinstance(r, int):
        return "%d" % r
    if isinstance(r, OSError) and r.args and r.args[0] == 16:
        return "Busy"
    return "--" if r is None else "Error"


class Page:
    """Power readings and the two choices."""

    repeat = UP | DOWN

    def __init__(self):
        self.sel = 0
        self.message = ""
        self.good = False
        self.usb = False
        self.battery = None  # (mV, %) or the error
        self.read_at = 0

    def open(self, sh):
        self.message = ""
        self.read(sh)
        sh.open_screen(MODE_POWER)

    def read(self, sh):
        self.read_at = time.ticks_add(_ticks(), BATTERY_MS)
        try:
            self.usb = bool(sh.board.usb())
        except Exception as e:  # noqa: BLE001
            sh.log("usb() raised %r" % (e,))
            self.usb = False
        try:
            self.battery = tuple(sh.board.battery())
        except Exception as e:  # noqa: BLE001 - EBUSY from a machine.ADC user, EIO
            self.battery = e
        sh.dirty = True

    def step(self, sh):
        if sh.mode == MODE_POWER and _diff(_ticks(), self.read_at) >= 0:
            self.read(sh)

    def psave_text(self, sh):
        w = wifi_api(sh)
        if w is None:
            return "N/A"
        return "On" if w.power_save() else "Off"

    def rows(self, sh):
        """(label, value, key action, detail)"""
        bat = self.battery
        ok = isinstance(bat, tuple)
        return (
            ("USB power", "Yes" if self.usb else "No", "READ", "Power on the USB port. It may not be charging."),
            ("Battery", "%d mV" % bat[0] if ok else reading_text(bat), "READ",
             "Reads high while on USB." if self.usb else "The cell's voltage, read now."),
            ("Charge", "~%d%%" % bat[1] if ok else reading_text(bat), "READ",
             "A rough guess. High on USB." if self.usb else "A rough guess from the voltage."),
            ("Wi-Fi saving", self.psave_text(sh), "SWITCH", "Less power; replies can be slower."
             if wifi_api(sh) is not None else "Not available in this image."),
            ("Rear lights", REAR[PREFS.get("rear")][0], "CHANGE", "Off while the screen is off."),
        )

    def draw(self, sh):
        rows = self.rows(sh)
        ui.screen(sh, "POWER", ui.position(self.sel, len(rows)))
        ui.status(sh, "Rough readings", "USB power" if self.usb else "")
        for i, r in enumerate(rows):
            ui.row(sh, ui.BODY_Y + i * ui.ROW, r[0], r[1], i == self.sel)
        ui.message(sh, self.message, self.good)
        ui.paragraph(sh, ui.DETAIL_Y, rows[self.sel][3])
        ui.keys(sh, (("A", rows[self.sel][2]), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & C:
            return zeniba_prefs.back(sh)
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % 5
            self.message = ""
        elif keys & A:
            if self.sel < 3:
                self.read(sh)
                self.message = ""
            elif self.sel == 3:
                self.good, self.message = switch_psave(sh)
            else:
                rear = (PREFS.get("rear") + 1) % len(REAR)
                self.good, self.message = save(sh, PREFS, rear=rear)
                REAR_LIGHTS.apply(sh)


def switch_psave(sh):
    """Turns Wi-Fi power saving over: on the radio first, then in the file.
    A save that fails puts the radio back."""
    if wifi_api(sh) is None:
        return False, "Wi-Fi power saving is not available."
    new = not PREFS.get("psave")
    if not apply_psave(sh, new):
        return False, "The radio did not take it."
    good, message = save(sh, PREFS, psave=new)
    if not good:
        apply_psave(sh, not new)
    return good, message


class AutoScreen:
    """Automatic brightness: on or off, and the wearer's two readings."""

    repeat = UP | DOWN
    awake = True  # stays lit while the wearer takes a reading

    def __init__(self):
        self.sel = 0
        self.message = ""
        self.good = False
        self.reading = None  # the live reading, or the error it raised
        self.read_at = 0

    def value(self, sh):
        """For the Display row."""
        return AUTO.text()

    def open(self, sh):
        self.message = ""
        self.read(sh)
        sh.open_screen(MODE_AUTO)

    def read(self, sh):
        self.read_at = time.ticks_add(_ticks(), LIVE_MS)
        try:
            self.reading = sh.board.light()
        except Exception as e:  # noqa: BLE001
            self.reading = e
        sh.dirty = True

    def step(self, sh):
        if sh.mode == MODE_AUTO and _diff(_ticks(), self.read_at) >= 0:
            self.read(sh)

    def rows(self):
        cal = zd.PREFS.get("cal") or [None, None]
        return (
            ("Auto brightness", "On" if zd.PREFS.get("auto") else "Off", "SWITCH",
             "Uses your readings. Else the Display level."),
            ("Dark reading", reading_text(cal[0]), "SET", "Cover the sensor or go somewhere dark, then A."),
            ("Bright reading", reading_text(cal[1]), "SET", "In the brightest light you use, then A."),
        )

    def draw(self, sh):
        rows = self.rows()
        ui.screen(sh, "AUTO BRIGHTNESS", ui.position(self.sel, len(rows)))
        ui.status(sh, "Light sensor now", reading_text(self.reading))
        for i, r in enumerate(rows):
            ui.row(sh, ui.BODY_Y + i * ui.ROW, r[0], r[1], i == self.sel)
        ui.paragraph(sh, ui.BODY_Y + 3 * ui.ROW + 2, "Your own raw readings; not factory calibrated.",
                     rows=2)
        ui.message(sh, self.message, self.good)
        ui.paragraph(sh, ui.DETAIL_Y, rows[self.sel][3])
        ui.keys(sh, (("A", rows[self.sel][2]), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & (B | C):
            return zd.PAGE.open(sh)
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % 3
            self.message = ""
        elif keys & A:
            if self.sel == 0:
                self.good, self.message = self.switch(sh)
            else:
                self.good, self.message = self.take(sh, self.sel - 1)

    def switch(self, sh):
        on = not zd.PREFS.get("auto")
        cal = zd.PREFS.get("cal")
        if on and not calibrated(cal):
            if cal is None or None in cal:
                return False, "Take both readings first."
            return False, "Readings too close. Take them again."
        return zd.save(sh, auto=on)

    def take(self, sh, which):
        self.read(sh)
        r = self.reading
        if not isinstance(r, int):
            return False, "No reading: %s. Try again." % reading_text(r)
        cal = list(zd.PREFS.get("cal") or [None, None])
        cal[which] = r
        changes = {"cal": cal}
        off = zd.PREFS.get("auto") and not calibrated(cal)
        if off:
            changes["auto"] = False
        good, message = zd.save(sh, **changes)
        if good and off:
            message = "Readings too close: auto is off."
        return good, message


# ---- the API for later tasks (SET10) ----

def reset(sh):
    """The power page's defaults: Wi-Fi power saving and the rear lights off.
    Removes the "power" section's fields from the file. Raises OSError or
    ValueError like zeniba_device.Section.reset(), with nothing changed.
    zeniba_display.reset() clears the automatic brightness."""
    PREFS.reset()
    apply_psave(sh, False)
    REAR_LIGHTS.apply(sh)
    sh.log("power settings reset")


AUTO = Auto()
REAR_LIGHTS = Rear()
PAGE = Page()
AUTO_SCREEN = AutoScreen()


def _open(sh, keys):
    PAGE.sel = 0
    PAGE.open(sh)


def _detail(sh):
    return "Wi-Fi saving %s, rear lights %s" % ("on" if PREFS.get("psave") else "off",
                                                 REAR[PREFS.get("rear")][0].lower())


def _step(sh):
    AUTO.step(sh)
    REAR_LIGHTS.apply(sh)
    PAGE.step(sh)
    AUTO_SCREEN.step(sh)


def attach(sh):
    PREFS.load()
    AUTO.reset()
    sh.log("power settings %s (%s)" % (_detail(sh), PREFS.reason or "saved"))
    sh.add_screen(MODE_POWER, PAGE)
    sh.add_screen(MODE_AUTO, AUTO_SCREEN)
    zeniba_prefs.add_page(sh, ORDER, "Power", _open, _detail)
    sh.on("step", lambda: _step(sh))
    # Off at once when the panel goes dark, before the next loop pass.
    sh.on("blank", lambda: REAR_LIGHTS.apply(sh))
    sh.on("wake", lambda why: REAR_LIGHTS.apply(sh))
    # USB disk mode stops the apps before it resets: their stop notices
    # come while the disk screen shows.
    sh.on("notice", lambda n: REAR_LIGHTS.apply(sh))
    if PREFS.get("psave"):
        boot_psave(sh)


def boot_psave(sh):
    """The saved Wi-Fi power saving, before the boot's first join. The shell
    attaches extensions before it imports zeniba_wifi, which then keeps the
    setting for every service it is given (wake from Sleep included)."""
    try:
        import zeniba_wifi

        zeniba_wifi.set_power_save(True)
    except Exception as e:  # noqa: BLE001 - no network module: the page says N/A
        sh.log("Wi-Fi power saving is saved on but not available: %r" % (e,))

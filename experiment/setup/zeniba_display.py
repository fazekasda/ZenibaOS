# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS SET01: the Display page of Settings, and the idle dim and screen
# off it sets (docs/display-settings.md). zeniba_prefs imports this module
# on an ordinary boot and has the shell call attach(shell). Recovery and USB
# disk mode never run it and stay at the shell's 230.
#
#   Brightness    five levels. UP and DOWN show one at once; A keeps it, B or
#                 C puts the saved one back, and so do PREVIEW_MS without a
#                 press and any way out of the screen.
#   Dim after     the panel goes to the lowest level, never to a brighter
#                 one. The frame stays readable, and the press that ends it
#                 also acts.
#   Screen off    the shell's auto blank (SET00): the panel goes dark and the
#                 first press only lights it.
#   Awake on USB  with USB power neither of the two runs.
#   Auto brightness  SET07's screen in zeniba_power_page, if the image has
#                 it. Its two fields are in this section, so Reset display
#                 clears them; Brightness is its fallback level.
#   Home motion   on or off, on unless switched off. The graphical Home
#                 reads it with home_motion(); this module moves nothing.
#   Reset display the defaults, after a confirmation.
#
# The shell owns the wearer's level (set_level()) and the auto blank. This
# module adds the dim and the USB rule on the "step" hook. Both leave the
# mode, the screen, the frame and the apps alone. While the shell may not
# blank (can_blank(): recovery, a preview, a deletion, a page that is busy,
# U04's dark screens) nothing dims either, and idle time starts again when
# that ends.
import time

import zeniba_device
import zeniba_prefs
import zeniba_shell
import zeniba_ui as ui

ORDER = 20  # the page's place in Settings
MODE_PAGE = "display"
MODE_LEVEL = "displevel"
MODE_PICK = "disppick"
MODE_RESET = "dispreset"
MODE_AUTO = "autolight"  # SET07's automatic brightness screen
OWNER = "display-usb"  # the keep_awake() owner
SHOWN = 5  # list rows on the page at once

# The middle one is U04's 128 and the top one the board's boot level. The
# PWM has a floor of an eighth of the duty, so a level under the lowest
# would look the same.
LEVELS = (48, 96, 128, 176, 230)
DIM_LEVEL = LEVELS[0]
PREVIEW_MS = 10000

# Choices in seconds; 0 is never.
DIM_S = (0, 15, 30, 60, 300)
OFF_S = (0, 30, 60, 120, 300, 900)


def _reading(v):
    return v is None or (type(v) is int and 0 <= v <= 65535)


PREFS = zeniba_device.Section("display", {
    "level": (128, LEVELS),
    "dim": (0, DIM_S),
    "off": (0, OFF_S),
    "usb": (True, (True, False)),
    # SET07: automatic brightness, and the wearer's dark and bright light
    # readings, [dark, bright] with None for one not taken.
    "auto": (False, (True, False)),
    "cal": (None, lambda v: v is None or (isinstance(v, list) and len(v) == 2 and _reading(v[0])
                                          and _reading(v[1]))),
    "motion": (True, (True, False)),  # GH02: the Home screen may move
})

A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01
HOME = 0x20

_diff = time.ticks_diff


def _ticks():
    return zeniba_shell._ticks()  # the shell's clock, which fixtures replace


def seconds_text(s):
    if not s:
        return "Never"
    return "%d s" % s if s < 60 else "%d min" % (s // 60)


def level_text(level):
    return "%d/%d" % (LEVELS.index(level) + 1, len(LEVELS))


def save(sh, **changes):
    """(good, message). On a failure nothing changed, in the file or in
    use."""
    try:
        written = PREFS.save(**changes)
    except (OSError, ValueError, MemoryError) as e:
        sh.log("display settings not saved: %r" % (e,))
        return False, "Not saved: %r" % (e,)
    if not written:
        return True, "Unchanged; nothing written."
    sh.log("display settings saved: " + ", ".join("%s=%r" % c for c in sorted(changes.items())))
    return True, "Saved."


def home_motion():
    """True unless the wearer switched Home motion off. The value in use:
    no file read, so it is safe in a redraw."""
    return PREFS.get("motion")


def apply(sh):
    sh.set_level(PREFS.get("level"))
    sh.set_auto_blank(PREFS.get("off") * 1000)


def reset(sh):
    """The display defaults, automatic brightness off and its readings gone,
    in the file and in use. Raises OSError or ValueError like
    zeniba_device.Section.reset(), with nothing changed. For Reset display
    and a later reset of every setting (SET10)."""
    PREFS.reset()
    apply(sh)
    sh.log("display settings reset")


# ---- idle ----

class Idle:
    def __init__(self):
        self.dimmed = False
        self.power = False  # USB power at the last look

    def relight(self, sh):
        """Ends a dim. A dark or a bright screen keeps its own level, and a
        preview the one it shows."""
        if not self.dimmed:
            return
        self.dimmed = False
        if sh.blanked or sh.mode in zeniba_shell.AWAKE_MODES:
            return
        if LEVEL.trying:
            sh.light(LEVELS[LEVEL.idx])
        else:
            sh.restore_level()

    def step(self, sh):
        LEVEL.step(sh)
        power = bool(sh.board.usb())
        if power != self.power:
            self.power = power
            if sh.mode == MODE_PAGE:
                sh.dirty = True
        sh.keep_awake(OWNER, power and PREFS.get("usb"))
        if not sh.can_blank():
            # Idle time does not add up while the panel must stay lit:
            # otherwise it would go dark the moment that ends.
            sh.touch()
            return self.relight(sh)
        dim = PREFS.get("dim") * 1000
        if not dim or sh.blanked or sh.held or sh.idle_ms() < dim:
            return self.relight(sh)
        if not self.dimmed:
            self.dimmed = True
            if DIM_LEVEL < sh.wearer_level():
                sh.light(DIM_LEVEL)
            sh.note("dim")


# ---- screens ----

class Page:
    """The list. Every choice is saved when it is made."""

    repeat = UP | DOWN

    def __init__(self):
        self.sel = 0
        self.top = 0
        self.message = ""
        self.good = False

    def open(self, sh, message="", good=False):
        self.message, self.good = message, good
        sh.open_screen(MODE_PAGE)

    def rows(self, sh):
        """(label, value, key action, detail)"""
        dim, off = PREFS.get("dim"), PREFS.get("off")
        auto = sh.screens.get(MODE_AUTO)
        return (
            ("Brightness", level_text(PREFS.get("level")), "CHANGE",
             "With auto on: when it cannot read." if PREFS.get("auto") and auto
             else "Shows each level before you keep it."),
            ("Dim after", seconds_text(dim), "CHANGE",
             "Never dims: the screen is off by then." if off and dim >= off
             else "Lowest level. The next press also acts."),
            ("Screen off", seconds_text(off), "CHANGE", "Apps keep running. The next press only wakes."),
            ("Awake on USB", "On" if PREFS.get("usb") else "Off", "SWITCH",
             "On USB power the screen does not dim or go off."),
            ("Auto brightness", auto[0].value(sh) if auto else "N/A", "OPEN",
             "Follows the light sensor. Off unless you turn it on." if auto else "Not in this image."),
            ("Home motion", "On" if home_motion() else "Off", "SWITCH",
             "Icon motion on Home. Off keeps it still."),
            ("Reset display", "", "SELECT", "Back to the defaults. Asks first."),
        )

    def draw(self, sh):
        rows = self.rows(sh)
        ui.screen(sh, "DISPLAY", ui.position(self.sel, len(rows)))
        ui.status(sh, "Saved settings", "USB power" if IDLE.power else "")
        self.top = ui.window(self.sel, self.top, len(rows), SHOWN)
        for i in range(self.top, min(len(rows), self.top + SHOWN)):
            ui.row(sh, ui.BODY_Y + (i - self.top) * ui.ROW, rows[i][0], rows[i][1], i == self.sel)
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
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % 7
            self.message = ""
        elif keys & A:
            if self.sel == 0:
                LEVEL.open(sh)
            elif self.sel == 1:
                PICK.open(sh, "dim", "DIM AFTER", DIM_S)
            elif self.sel == 2:
                PICK.open(sh, "off", "SCREEN OFF AFTER", OFF_S)
            elif self.sel == 3:
                self.good, self.message = save(sh, usb=not PREFS.get("usb"))
            elif self.sel == 4:
                auto = sh.screens.get(MODE_AUTO)
                if auto:
                    auto[0].open(sh)
                else:
                    self.good, self.message = False, "Not in this image."
            elif self.sel == 5:
                self.good, self.message = save(sh, motion=not home_motion())
            else:
                sh.open_screen(MODE_RESET)


class Level:
    """The brightness preview. Until A nothing is saved and the shell's own
    level is still the saved one, so restore_level() is the way back."""

    repeat = UP | DOWN

    def __init__(self):
        self.idx = 0
        self.trying = False
        self.until = 0
        self.left = 0  # the seconds last drawn

    def awake(self, sh):
        return self.trying

    def open(self, sh):
        self.idx = LEVELS.index(PREFS.get("level"))
        self.trying = False
        sh.open_screen(MODE_LEVEL)

    def seconds(self):
        return max(0, (_diff(self.until, _ticks()) + 999) // 1000)

    def revert(self, sh):
        """Ends the preview. A dark or a bright screen that came up over it
        keeps its own level."""
        if self.trying:
            self.trying = False
            if sh.mode not in zeniba_shell.AWAKE_MODES:
                sh.restore_level()

    def step(self, sh):
        if not self.trying:
            return
        if sh.mode != MODE_LEVEL:
            return self.revert(sh)
        left = self.seconds()
        if not left:
            self.revert(sh)
            sh.touch()
            sh.log("brightness preview timed out")
            return PAGE.open(sh, "Not kept after %d s." % (PREVIEW_MS // 1000), True)
        if left != self.left:
            sh.dirty = True

    def draw(self, sh):
        ui.screen(sh, "BRIGHTNESS", "%d/%d" % (self.idx + 1, len(LEVELS)))
        ui.status(sh, "Saved: " + level_text(PREFS.get("level")))
        for i in range(len(LEVELS)):
            hgt = 12 + i * 9
            x = 17 + i * 26
            sh.fill(x, 76 - hgt, 22, hgt, ui.FOCUS if i <= self.idx else ui.RULE)
            if i > self.idx:
                sh.fill(x + 1, 77 - hgt, 20, hgt - 2, ui.CANVAS)
        if self.trying:
            self.left = self.seconds()
            ui.paragraph(sh, 82, "Keep this level?\nGoes back in %d s." % self.left, ui.KEY)
        ui.paragraph(sh, 99, "Up: brighter. Down: darker", rows=1)
        ui.keys(sh, (("A", "KEEP"), ("B", "CANCEL"), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            self.revert(sh)
            return sh.open_launcher("")
        if keys & (B | C):
            self.revert(sh)
            return PAGE.open(sh)
        if keys & (UP | DOWN):
            self.idx = max(0, min(len(LEVELS) - 1, self.idx + (1 if keys & UP else -1)))
            self.trying = True
            self.until = time.ticks_add(_ticks(), PREVIEW_MS)
            sh.light(LEVELS[self.idx])
        elif keys & A:
            good, message = save(sh, level=LEVELS[self.idx])
            if good:
                self.trying = False
                sh.set_level(LEVELS[self.idx])
            else:
                self.revert(sh)
            PAGE.open(sh, message, good)


class Pick:
    """One time from a list. A saves it, C or B leaves it as it was."""

    repeat = UP | DOWN

    def __init__(self):
        self.field = "dim"
        self.title = ""
        self.choices = DIM_S
        self.sel = 0

    def open(self, sh, field, title, choices):
        self.field, self.title, self.choices = field, title, choices
        self.sel = choices.index(PREFS.get(field))
        sh.open_screen(MODE_PICK)

    def draw(self, sh):
        n = len(self.choices)
        ui.screen(sh, self.title, ui.position(self.sel, n))
        ui.status(sh, "Time since the last press")
        saved = PREFS.get(self.field)
        for i, s in enumerate(self.choices):
            ui.row(sh, ui.BODY_Y + i * ui.ROW, seconds_text(s), "saved" if s == saved else "", i == self.sel)
        if PREFS.get("usb"):
            ui.paragraph(sh, ui.DETAIL_Y, "Not on USB power: Awake on USB is on.")
        ui.keys(sh, (("A", "SAVE"), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & (B | C):
            return PAGE.open(sh)
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % len(self.choices)
        elif keys & A:
            good, message = save(sh, **{self.field: self.choices[self.sel]})
            if good:
                sh.set_auto_blank(PREFS.get("off") * 1000)
            PAGE.open(sh, message, good)


class Reset:
    """A resets, every other button keeps the settings."""

    awake = True

    def draw(self, sh):
        ui.screen(sh, "RESET?", rail=ui.DANGER)
        sh.text(ui.X, 18, "DISPLAY", ui.DANGER, 2)
        ui.paragraph(sh, 40, "Brightness 3/5, auto off, no dim, no screen off, awake on USB, motion on.", ui.TEXT, 3, 9)
        ui.paragraph(sh, 72, "Boot apps, Wi-Fi and the clock are kept.", rows=2)
        ui.keys(sh, (("A", "RESET"), ("B", "KEEP"), ("C", "KEEP")), danger="A")
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys != A:
            return PAGE.open(sh, "Kept", True)
        try:
            reset(sh)
        except (OSError, ValueError, MemoryError) as e:
            sh.log("display settings not reset: %r" % (e,))
            return PAGE.open(sh, "Not reset: %r" % (e,))
        PAGE.open(sh, "Display settings reset.", True)


IDLE = Idle()
PAGE = Page()
LEVEL = Level()
PICK = Pick()
RESET = Reset()


def _open(sh, keys):
    PAGE.sel = 0
    PAGE.open(sh)


def _detail(sh):
    level = "auto" if PREFS.get("auto") and MODE_AUTO in sh.screens else level_text(PREFS.get("level"))
    return "Brightness %s, dim %s, off %s" % (level, seconds_text(PREFS.get("dim")), seconds_text(PREFS.get("off")))


def attach(sh):
    PREFS.load()
    sh.log("display settings %s (%s)" % (_detail(sh), PREFS.reason or "saved"))
    sh.add_screen(MODE_PAGE, PAGE)
    sh.add_screen(MODE_LEVEL, LEVEL)
    sh.add_screen(MODE_PICK, PICK)
    sh.add_screen(MODE_RESET, RESET)
    zeniba_prefs.add_page(sh, ORDER, "Display", _open, _detail)
    sh.on("step", lambda: IDLE.step(sh))
    # A launch waits for the app to start before the next step.
    sh.on("before_launch", lambda role, pkg: IDLE.relight(sh))
    # Last, so a failed attach leaves the level to zeniba_power.
    apply(sh)

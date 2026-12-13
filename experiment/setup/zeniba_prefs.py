# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U03 and SET01: the Settings menu, the boot selectors and the
# clock setting, a shell extension frozen into the U03 image
# (docs/settings-files.md). zeniba_shell imports it on an ordinary boot and
# calls attach(shell), which adds one launcher row, 200 "Settings", and
# these pages behind it:
#
#   "Boot apps"  the foreground and the worker a boot starts, chosen
#                independently from catalog.foreground() and
#                catalog.workers(), None for either. Saved with
#                zeniba_settings.save(), the selection's only writer, as
#                Package.id. An unchanged choice writes nothing.
#   "Set clock"  year, month, day, hour, minute and second, checked here
#                and then set with _zeniba_board.rtc_set(). An impossible
#                date or time never reaches the RTC. SET09B's Date & time
#                page (zeniba_time_page) replaces the row and opens the same
#                editor in local time; the row stays only in an image
#                without that page or when the page fails to attach.
#
# Every other page is a frozen module of its own that calls add_page() from
# its attach(shell): the modules named in PAGES, which attach() below has the
# shell attach if the image has them, or any later shell extension. The menu
# lists what registered and nothing else. docs/settings-files.md, "Adding a
# settings page", is the contract.
#
# Everything runs on the shell's loop between run() calls. Nothing here
# launches or stops an app: a new selection applies at the next boot or
# start_defaults().
import sys

import zeniba_settings
import zeniba_shell
import zeniba_ui as ui

ROW_SETTINGS = 200
MODE_MENU = "settings"
# Modules with settings pages, attached in this order. One the image does
# not freeze is skipped without a trace: no row, no placeholder. SET10's
# System page is the last.
PAGES = ("zeniba_display", "zeniba_wifi_page", "zeniba_power_page", "zeniba_time_page", "zeniba_profile",
         "zeniba_system")
# Where this module's own pages go in the menu.
ORDER_CLOCK = 40
ORDER_BOOT = 60
MODE_BOOT = "bootapps"
MODE_CLOCK = "setclock"

FIELD_FG = 0
FIELD_WK = 1
FIELD_SAVE = 2

# (low, high) of each clock field: year, month, day, hour, minute, second.
# The day goes to 31 in every month; valid_time() refuses what the month
# does not have.
RANGES = ((2000, 2099), (1, 12), (1, 31), (0, 23), (0, 59), (0, 59))
FIELD_NAMES = ("Year", "Month", "Day", "Hour", "Minute", "Second")
# Where each field is drawn at twice the font size: the date above the time.
FIELD_XY = ((20, 27), (80, 27), (116, 27), (32, 53), (68, 53), (104, 53))

A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01
HOME = 0x20


# ---- the menu ----

class Menu:
    """The pages by order. A opens one, C and HOME leave for the launcher."""

    repeat = UP | DOWN

    def __init__(self):
        self.pages = []  # (order, seq, label, action, detail, owner)
        self.sel = 0
        self.top = 0

    def items(self, sh):
        """The launcher's own row type, so Shell.detail() and run_row()
        contain a page that raises. A page whose module failed to attach is
        left out, like its screens."""
        return [zeniba_shell.Item(p[2], action=p[3], detail=p[4]) for p in self.pages
                if p[5] in (None, __name__) or p[5] in sh.extensions]

    def draw(self, sh):
        items = self.items(sh)
        n = len(items)
        self.sel = min(self.sel, n - 1)
        ui.screen(sh, "SETTINGS", ui.position(self.sel, n))
        rows = (ui.message(sh, sh.message, sh.good) - ui.BODY_Y) // ui.ROW
        self.top = ui.window(self.sel, self.top, n, rows)
        for i in range(self.top, min(n, self.top + rows)):
            ui.row(sh, ui.BODY_Y + (i - self.top) * ui.ROW, items[i].label, selected=i == self.sel)
        ui.paragraph(sh, ui.DETAIL_Y, sh.detail(items[self.sel]))
        ui.keys(sh, (("A", "OPEN"), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        items = self.items(sh)
        if keys & (HOME | C):
            return sh.open_launcher("")
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % len(items)
            sh.say("")
        elif keys & A:
            sh.run_row(items[self.sel], keys)


def add_page(sh, order, label, action, detail=""):
    """Adds a row to Settings, sorted by order, then by registration. The
    arguments are those of Shell.add_row(): A calls action(shell, keys),
    which opens the page's screen, and detail is a str or detail(shell) ->
    str. Call it from attach(shell)."""
    if not callable(action):
        raise TypeError("action(shell, keys)")
    _MENU.pages.append((order, len(_MENU.pages), label, action, detail, sh._owner))
    _MENU.pages.sort(key=lambda p: (p[0], p[1]))


def back(sh):
    """Returns from a page to Settings, with that page's row selected."""
    sh.open_screen(MODE_MENU)


# ---- boot selection ----

def _fold(name):
    return None if name is None else name.lower()


def _start(opts, saved):
    """The index of the saved name in opts, matched case-insensitively, so
    a saved default in different case still shows as saved and saving
    another field keeps it. None and names the scan does not offer start
    at 0."""
    fold = _fold(saved)
    for i, o in enumerate(opts):
        if _fold(o) == fold:
            return i
    return 0


def options(catalog, role, saved):
    """[None, Package.id, ...] for role from the scan, and the saved name
    at the end if the scan does not offer it (missing or broken), so the
    screen shows what is saved and keeping it writes nothing."""
    pkgs = catalog.foreground() if role == "foreground" else catalog.workers()
    out = [None]
    for p in pkgs:
        if p.id is not None and p.id not in out:
            out.append(p.id)
    if saved is not None and _fold(saved) not in [_fold(o) for o in out]:
        out.append(saved)
    return out


def unchanged(sel, fg, wk):
    """True when saving (fg, wk) would not change what a boot reads."""
    if sel["foreground"] != fg or sel["worker"] != wk:
        return False
    if sel["source"] == zeniba_settings.SAVED:
        return True
    # No record at all reads as (None, None): saving that adds nothing.
    return fg is None and wk is None and sel["reason"] == "no saved selection"


def save_selection(fg, wk):
    """Saves the boot selection through zeniba_settings.save() unless it is
    unchanged. Returns (written, selection). Raises ValueError for an
    invalid name and OSError if the private volume cannot be written; the
    previous selection then stays in place."""
    cur = zeniba_settings.load()
    if unchanged(cur, fg, wk):
        return False, cur
    return True, zeniba_settings.save(fg, wk)


def _name(v, none):
    return none if v is None else v


class BootScreen:
    """Two independent selectors and Save. UP/DOWN move, A and B step the
    choice forward and back, A or B on Save saves. C goes back to Settings
    and HOME to the launcher, both without saving."""

    def __init__(self):
        self.open(None)

    def open(self, catalog):
        import zeniba_packages as zp

        self.sel = zeniba_settings.load()
        cat = catalog if catalog is not None else zp.Catalog()
        self.opts = (options(cat, "foreground", self.sel["foreground"]),
                     options(cat, "worker", self.sel["worker"]))
        self.idx = [_start(self.opts[0], self.sel["foreground"]),
                    _start(self.opts[1], self.sel["worker"])]
        self.row = FIELD_FG
        self.message = ""
        self.good = False  # message reports a success

    def values(self):
        return self.opts[0][self.idx[0]], self.opts[1][self.idx[1]]

    def draw(self, sh):
        ui.screen(sh, "BOOT APPS", ui.position(self.row, 3))
        ui.status(sh, "Started at each boot")
        fg, wk = self.values()
        y = ui.BODY_Y + 1
        for i, label in enumerate(("FG: " + _name(fg, "none"), "WK: " + _name(wk, "none (slot free)"), "Save")):
            ui.row(sh, y, label, selected=i == self.row)
            y += ui.ROW
        s = self.sel
        # One line each, two for a long name while no message needs the room.
        y += 4
        for tag, key in (("FG", "foreground"), ("WK", "worker")):
            v = _name(s[key], "none")
            if self.message:
                v = ui.name_lines(v, 1, ui.COLS - 10)[0]
            y = ui.name(sh, y, "Saved %s: %s" % (tag, v))
        if self.message:
            ui.message(sh, self.message, self.good, 3, ui.KEYS_Y - 1)
        else:
            # What the key strip does not say.
            ui.paragraph(sh, ui.DETAIL_Y, "Up/Down: move to Save\nC/HOME: exit without Save")
        ui.keys(sh, (("A", "SAVE"), ("B", "SAVE"), ("C", "BACK")) if self.row == FIELD_SAVE
                else (("A", "NEXT"), ("B", "PREV"), ("C", "BACK")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if keys & C:
            return back(sh)
        if keys & UP:
            self.row = (self.row - 1) % 3
        elif keys & DOWN:
            self.row = (self.row + 1) % 3
        elif keys & (A | B):
            if self.row == FIELD_SAVE:
                return self.save(sh)
            n = len(self.opts[self.row])
            self.idx[self.row] = (self.idx[self.row] + (1 if keys & A else -1)) % n
            self.message = ""

    def save(self, sh):
        fg, wk = self.values()
        try:
            written, self.sel = save_selection(fg, wk)
        except (OSError, ValueError) as e:
            self.message, self.good = "Not saved: %r" % (e,), False
            sh.log("boot apps not saved: %r" % (e,))
            return False
        if written:
            self.message, self.good = "Saved; applies at the next boot.", True
            sh.log("boot apps saved foreground=%r worker=%r" % (fg, wk))
        else:
            self.message, self.good = "Unchanged; nothing written.", True
        return written


# ---- clock ----

def _leap(y):
    return y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)


def month_days(y, m):
    return 29 if m == 2 and _leap(y) else (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[m - 1]


def valid_time(t):
    """True for (year, month, day, hour, minute, second) that names a real
    moment the RTC holds: 2000-2099, a day the month has."""
    if len(t) != 6:
        return False
    for v, (lo, hi) in zip(t, RANGES):
        if not isinstance(v, int) or not lo <= v <= hi:
            return False
    return t[2] <= month_days(t[0], t[1])


def time_text(t):
    return "%04d-%02d-%02d %02d:%02d:%02d" % tuple(t[:6])


# Time helpers (SET09B). The RTC holds UTC. These move between a time tuple
# and seconds since 2000-01-01 00:00:00, so an offset is plain arithmetic
# and rolls over days, months and years.

def days(y, m, d):
    """Days from 2000-01-01 to y-m-d, for y in 2000-2099."""
    n = (y - 2000) * 365 + (y - 1997) // 4 + d - 1
    for i in range(1, m):
        n += month_days(y, i)
    return n


def seconds(t):
    """(year, month, day, hour, minute, second, ...) to seconds since 2000."""
    return days(t[0], t[1], t[2]) * 86400 + t[3] * 3600 + t[4] * 60 + t[5]


def civil(s):
    """Seconds since 2000 to (year, month, day, hour, minute, second,
    weekday), weekday 0 = Sunday as rtc() gives it. s may be negative."""
    d, r = divmod(s, 86400)
    wd = (d + 6) % 7  # 2000-01-01 was a Saturday
    y = 2000
    while d < 0:
        y -= 1
        d += 366 if _leap(y) else 365
    while d >= (366 if _leap(y) else 365):
        d -= 366 if _leap(y) else 365
        y += 1
    m = 1
    while d >= month_days(y, m):
        d -= month_days(y, m)
        m += 1
    return (y, m, d + 1, r // 3600, r // 60 % 60, r % 60, wd)


def shift(t, minutes):
    """The time tuple t moved by minutes, across any rollover."""
    return civil(seconds(t) + minutes * 60)


def set_clock(board, t):
    """Sets the RTC to t (year, month, day, hour, minute, second) with
    rtc_set("YYYY-MM-DD HH:MM:SS"). Returns None, or why nothing was set.
    An invalid time is refused here, before the RTC is asked."""
    if not valid_time(t):
        return "%s is not a valid date and time; the clock was not set." % "-".join(str(v) for v in t[:3])
    try:
        st = board.rtc_set(time_text(t))
    except (ValueError, OSError) as e:
        return "The RTC refused %s (%r)." % (time_text(t), e)
    if st != 0:
        return "The RTC reports status %d after the set." % st
    return None


class ClockScreen:
    """The six fields of the RTC time. UP/DOWN change the field under the
    cursor, A moves right and on the seconds sets the clock, B moves left
    and on the year goes back to Settings. HOME leaves without setting.
    With an offset (SET09B) the fields are local time, off minutes ahead of
    the UTC the RTC holds; B on the year calls leave(sh), and done(sh) runs
    after a successful set."""

    def __init__(self):
        self.t = [2026, 1, 1, 0, 0, 0]
        self.cur = 0
        self.message = ""
        self.good = False  # message reports a success
        self.off = 0
        self.leave = back
        self.done = None

    def open(self, board, off=0, leave=back, done=None):
        self.off, self.leave, self.done = off, leave, done
        try:
            st, now = board.rtc()
            ok = st == 0 and valid_time(tuple(now[:6]))
            self.t = list(shift(now, off)[:6]) if ok else [2026, 1, 1, 0, 0, 0]
        except Exception:  # noqa: BLE001 - a fresh default is fine to edit
            self.t = [2026, 1, 1, 0, 0, 0]
        self.cur = 0
        self.message = ""
        self.good = False  # message reports a success

    def draw(self, sh):
        ui.screen(sh, "SET CLOCK", ui.position(self.cur, 6))
        ui.status(sh, FIELD_NAMES[self.cur], "%d-%d" % RANGES[self.cur])
        for x, y, s in ((68, 27, "-"), (104, 27, "-"), (56, 53, ":"), (92, 53, ":")):
            sh.text(x, y, s, ui.SOFT, 2)
        for i, v in enumerate(self.t):
            s = "%04d" % v if i == 0 else "%02d" % v
            x, y = FIELD_XY[i]
            if i == self.cur:
                # The bar and the rule under it: the cursor without colour.
                sh.fill(x - 2, y - 2, len(s) * 12 + 2, 18, ui.FOCUS)
                sh.fill(x - 2, y + 17, len(s) * 12 + 2, 2, ui.KEY)
            sh.text(x, y, s, ui.INK if i == self.cur else ui.TEXT, 2)
        if self.message:
            ui.message(sh, self.message, self.good, 3, ui.KEYS_Y - 1)
        else:
            # What the key strip does not say.
            ui.paragraph(sh, ui.DETAIL_Y, "Up/Down: change the value\n" + (
                "HOME: exit without setting" if self.cur == 5 else "A on Second sets the clock"))
        ui.keys(sh, (("A", "SET" if self.cur == 5 else "NEXT"), ("B", "PREV" if self.cur else "BACK"),
                     ("HOME", "EXIT")))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        lo, hi = RANGES[self.cur]
        if keys & UP:
            self.t[self.cur] = lo + (self.t[self.cur] - lo + 1) % (hi - lo + 1)
        elif keys & DOWN:
            self.t[self.cur] = lo + (self.t[self.cur] - lo - 1) % (hi - lo + 1)
        elif keys & A:
            if self.cur < 5:
                self.cur += 1
                return
            t = tuple(self.t)
            if self.off and valid_time(t):
                # Local to UTC; a result outside 2000-2099 is refused below.
                t = shift(t, -self.off)[:6]
            why = set_clock(sh.board, t)
            self.good = why is None
            if self.good:
                self.message = "Clock set to %s." % time_text(self.t)
                sh.log("clock set to %s UTC" % time_text(t))
                if self.done is not None:
                    self.done(sh)
            else:
                self.message = why
                sh.log("clock not set: " + why)
        elif keys & B:
            if self.cur == 0:
                return self.leave(sh)
            self.cur -= 1


# ---- attach ----

_MENU = Menu()
_BOOT = BootScreen()
_CLOCK = ClockScreen()


def _open_boot(sh, keys):
    sh.scan()
    _BOOT.open(sh.catalog)
    sh.open_screen(MODE_BOOT)


def _open_clock(sh, keys):
    _CLOCK.open(sh.board)
    sh.open_screen(MODE_CLOCK)


def _boot_detail(sh):
    s = zeniba_settings.current()
    return "Starts FG %s, WK %s" % (_name(s["foreground"], "none"), _name(s["worker"], "none"))


def _clock_detail(sh):
    try:
        st, t = sh.board.rtc()
    except Exception:  # noqa: BLE001
        return "RTC unavailable"
    return ("Now " + time_text(t)) if st == 0 else "The clock is not set"


def _open_menu(sh, keys):
    _MENU.sel = 0
    sh.open_screen(MODE_MENU)


# What the launcher's Settings row says for each page, short enough that all
# seven fit its two detail lines: "Wi-Fi, display, power, time, profile,
# boot, info".
SHORT = {"Wi-Fi": "Wi-Fi", "Date & time": "time", "Set clock": "clock", "Boot apps": "boot", "System": "info"}


def _menu_detail(sh):
    return ", ".join(SHORT.get(i.label, i.label.lower()) for i in _MENU.items(sh))


def attach_pages(sh):
    """Has the shell attach the PAGES modules as it attaches extensions: a
    missing one is skipped, and one that fails is dropped alone. Only the
    frozen modules are searched, so a file on the private volume with the
    name of a page this image does not have never runs."""
    path = list(sys.path)
    sys.path[:] = [".frozen"]
    try:
        sh.attach_extensions(PAGES)
    finally:
        sys.path[:] = path


def attach(sh):
    sh.add_screen(MODE_MENU, _MENU)
    sh.add_screen(MODE_BOOT, _BOOT)
    sh.add_screen(MODE_CLOCK, _CLOCK)
    sh.add_row(ROW_SETTINGS, "Settings", _open_menu, _menu_detail)
    add_page(sh, ORDER_BOOT, "Boot apps", _open_boot, _boot_detail)
    # Last: the shell forgets that this module is attaching.
    attach_pages(sh)
    if "zeniba_time_page" not in sh.extensions:
        # No Date & time page: the UTC editor keeps the clock settable.
        add_page(sh, ORDER_CLOCK, "Set clock", _open_clock, _clock_detail)

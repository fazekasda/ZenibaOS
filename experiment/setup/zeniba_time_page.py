# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS SET09B: the Date & time page of Settings (docs/date-time.md).
# zeniba_prefs has the shell attach it on an ordinary boot; it takes the
# place of U03's Set clock row at order 40.
#
#   Set manually  zeniba_prefs' six-field editor, in local time. The RTC,
#                 the always-on timer and TLS keep UTC.
#   UTC offset    -12:00 to +14:00 in 15 minute steps, 0 by default. No
#                 daylight saving rules: the wearer changes it.
#   Clock format  24h (default) or 12h, for apps.
#   Sync now      one SNTP query (SET09A) on the Wi-Fi link that is up. The
#                 answer is shown as a claim and set only on A.
#   Auto sync     off by default. At most once a day, only on the saved
#                 network, never during a trial join, and only small
#                 corrections of a clock the wearer confirmed. Anything
#                 else waits for Sync now.
#
# Nothing here turns Wi-Fi on. Apps get a read-only LocalTime as
# "zeniba_time" in the foreground's module cache, then EV_LOCALTIME, and a
# new copy after every change.
import time

import zeniba_device
import zeniba_prefs as zp
import zeniba_shell
import zeniba_ui as ui

ORDER = zp.ORDER_CLOCK
MODE = "datetime"
MODE_SYNC = "timesync"
SERVER = "pool.ntp.org"
UNIX_2000 = 946684800  # Unix seconds at 2000-01-01, where zp.seconds() starts

OFF_MIN, OFF_MAX, OFF_STEP = -720, 840, 15
DAY_S = 86400
DAY_MS = DAY_S * 1000
CHECK_MS = 5000     # how often auto sync looks whether it is due
RTT_MAX_MS = 1000   # unattended: the reply's round trip
STEP_MAX_S = 120    # unattended: one correction
SUM_MAX_S = 300     # unattended: corrections added up since the wearer confirmed
KEEP_S = 2          # the RTC read back after a set may differ by this much

# The network service's codes (zeniba_net), as numbers to keep this module
# importable without it.
OK, ERR_PROTOCOL, TIME_KISS = 0, 10, 4
CODES = {2: "no link", 3: "DNS failed", 9: "no reply", 10: "bad reply", 13: "I/O error", 14: "cancelled",
         16: "network stopped"}

FG = zeniba_shell.FG
EV_LOCALTIME = 0x4210
LIVE = (zeniba_shell.PHASE_RUNNING, zeniba_shell.PHASE_HELD)

A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01
HOME = 0x20


def _nat(v):
    return type(v) is int and v >= 0


def _off_ok(v):
    return type(v) is int and OFF_MIN <= v <= OFF_MAX and v % OFF_STEP == 0


# conf: seconds since 2000 when the wearer last set or confirmed the clock,
# 0 never. sum: absolute seconds auto sync moved it since. last: when auto
# sync last asked.
PREFS = zeniba_device.Section("time", {
    "off": (0, _off_ok),
    "h24": (True, (True, False)),
    "auto": (False, (True, False)),
    "conf": (0, _nat),
    "sum": (0, _nat),
    "last": (0, _nat),
})

_diff = time.ticks_diff


def _ticks():
    return zeniba_shell._ticks()


def off_text(m):
    a = abs(m)
    return "%s%02d:%02d" % ("-" if m < 0 else "+", a // 60, a % 60)


def hm_text(t, h24):
    if h24:
        return "%02d:%02d" % (t[3], t[4])
    return "%d:%02d %s" % (t[3] % 12 or 12, t[4], "PM" if t[3] >= 12 else "AM")


def delta_text(d):
    a = abs(d)
    if a < 120:
        return "%+d s" % d
    return "%s%dh%02dm" % ("-" if d < 0 else "+", a // 3600, a // 60 % 60)


def rtc_now(board):
    """The RTC as seconds since 2000, or None while it is not set."""
    try:
        st, t = board.rtc()
    except Exception:  # noqa: BLE001
        return None
    return zp.seconds(t) if st == 0 and zp.valid_time(tuple(t[:6])) else None


def write_utc(board, s):
    """Sets the RTC to s (seconds since 2000) and reads it back. None, or
    why the clock does not hold s."""
    why = zp.set_clock(board, zp.civil(s)[:6])
    if why:
        return why
    now = rtc_now(board)
    if now is None or abs(now - s) > KEEP_S:
        return "The RTC did not keep the new time."
    return None


def save(sh, **changes):
    try:
        written = PREFS.save(**changes)
    except (OSError, ValueError, MemoryError) as e:
        sh.log("time settings not saved: %r" % (e,))
        return False, "Not saved: %r" % (e,)
    if "off" in changes or "h24" in changes:
        VER[0] += 1
    return True, "Saved." if written else "Unchanged; nothing written."


HOLD_CONF = "Auto sync paused: the confirmation was not saved."
HOLD_OFF = "Auto sync paused: Off was not saved."


def confirm(sh, now=None):
    """The wearer set or accepted the clock: small automatic fixes may
    follow, counted from here. None, or why it was not saved; auto sync
    then waits until a confirmation is saved or the next boot."""
    if now is None:
        now = rtc_now(sh.board)
    good, msg = save(sh, conf=now or 0, sum=0)
    if not good:
        SYNC.hold = SYNC.note = HOLD_CONF
        return msg
    if SYNC.hold == HOLD_CONF:
        SYNC.hold = ""
    return None


# ---- what apps see ----

class LocalTime:
    """The wearer's offset and clock format, for an app. A copy: changing it
    changes nothing else, and a new one comes after every change."""

    def __init__(self, off, h24):
        self._off = off
        self._h24 = h24

    def offset(self):
        """Minutes ahead of UTC."""
        return self._off

    def h24(self):
        return self._h24

    def label(self):
        return "UTC" + off_text(self._off)

    def local(self, t):
        """The RTC's UTC tuple as local (year, ..., second, weekday)."""
        return zp.shift(t, self._off)


VER = [0]  # bumped when the offset or format changes, so apps get a new copy
HAND = {"gen": 0, "ver": -1}


def hand_over(sh):
    """The step hook: the foreground gets LocalTime once per generation and
    settings change, then EV_LOCALTIME to redraw with it."""
    p = sh.procs[FG]
    if p is None or not sh.runtime or (HAND["gen"] == p.gen and HAND["ver"] == VER[0]):
        return
    if sh.z.occupant(FG) != p.gen or sh.z.phase(FG) not in LIVE:
        return
    mods = sh.z.modules(FG)
    if mods is None:
        return
    mods["zeniba_time"] = LocalTime(PREFS.get("off"), PREFS.get("h24"))
    rc = sh.z.post(FG, p.gen, EV_LOCALTIME, 0)
    HAND["gen"], HAND["ver"] = p.gen, VER[0]
    sh.log("time: zeniba_time handed to foreground %d (post %d)" % (p.gen, rc))


# ---- network time ----

def link(sh):
    """zeniba_wifi.status(), or None without the network."""
    if sh.svc is None or sh.wifi is None or not hasattr(sh.wifi, "status"):
        return None
    try:
        return sh.wifi.status()
    except Exception:  # noqa: BLE001
        return None


class Sync:
    """One query at a time, for Sync now or for auto sync."""

    def __init__(self):
        self.q = None
        self.auto_at = None  # ticks of this boot's last automatic query
        self.check_at = 0
        self.kiss = False
        self.hold = ""       # why auto sync waits for this boot, after a failed save
        self.note = ""       # what auto sync did last
        self.reset()

    def reset(self):
        if self.q is not None:
            self.q.cancel()
        self.q = None
        self.svc = None
        self.net = None
        self.auto = False
        self.dropped = False
        self.phase = ""      # manual: asking, answer, failed, done
        self.message = ""
        self.good = False

    def start(self, sh, auto):
        """Starts a query on the link that is up. None, or why not."""
        st = link(sh)
        if st is None or st["link"] != "up":
            return "Not connected to Wi-Fi."
        if self.q is not None:
            return "A sync is running."
        wait = sh.svc.time_wait_ms()
        if wait > 0:
            return "Wait %d s, then ask again." % ((wait + 999) // 1000)
        try:
            q = sh.svc.query_time(SERVER)
        except Exception as e:  # noqa: BLE001 - NetError, ValueError
            return "Not asked: %r" % (e,)
        self.reset()
        self.q, self.svc, self.net, self.auto, self.phase = q, sh.svc, st["ssid"], auto, "asking"
        # The source, never the network name: the log is diagnostics, the name stays on the screen.
        sh.log("time: asking %s on the %s network%s" % (SERVER, st.get("source"), " (auto)" if auto else ""))
        return None

    def same_link(self, sh):
        st = link(sh)
        return (not self.dropped and sh.svc is self.svc and st is not None and st["link"] == "up"
                and st["ssid"] == self.net), st

    def step(self, sh):
        q = self.q
        if q is None:
            self.auto_check(sh)
            return
        if not self.auto and sh.mode != MODE_SYNC:
            # The wearer left: a running query ends, an answer is dropped.
            self.reset()
            return
        ok, _st = self.same_link(sh)
        if not ok:
            self.dropped = True
        if not self.auto and self.phase != "asking":
            return
        if sh.svc is not self.svc:
            # Sleep, USB disk mode or a new service: the old one ended it.
            r = (16, 0)
        else:
            r = q.result()
        if r is None:
            if self.auto and (not PREFS.get("auto") or self.hold):
                self.fail(sh, "Auto sync: cancelled.")
            return
        if self.auto:
            self.auto_done(sh, r)
        elif r[0] == OK:
            self.phase = "answer"
        else:
            self.fail(sh, "No time: %s." % CODES.get(r[0], "code %d" % r[0]))
            if r == (ERR_PROTOCOL, TIME_KISS):
                self.refused(sh)
        sh.dirty = True

    def fail(self, sh, why):
        auto = self.auto
        self.reset()
        if auto:
            self.note = why
        else:
            self.phase, self.message = "failed", why
        sh.log("time: " + why)

    def refused(self, sh):
        self.kiss = True
        good = True
        if PREFS.get("auto"):
            good, _msg = save(sh, auto=False)
        # Not saved: kiss holds it off until the next boot.
        self.note = "The server refused; auto sync off." + ("" if good else " Not saved.")

    # -- Sync now --

    def answer(self, sh):
        """(network seconds since 2000 or None, clock seconds or None)."""
        u = self.q.utc() if self.q is not None else None
        return (None if u is None else u - UNIX_2000), rtc_now(sh.board)

    def apply(self, sh):
        """A on the answer: the wearer accepts it. Uses utc() now."""
        ok, _st = self.same_link(sh)
        u, _now = self.answer(sh)
        self.reset()
        if not ok:
            self.phase, self.message = "failed", "The Wi-Fi link changed. Ask again."
        elif u is None:
            self.phase, self.message = "failed", "The answer is too old. Ask again."
        else:
            why = write_utc(sh.board, u)
            if why:
                self.phase, self.message = "failed", why
            else:
                why = confirm(sh, u)
                self.phase, self.message, self.good = "done", "Clock set from the network.", why is None
                if why:
                    self.message += " " + HOLD_CONF
        sh.log("time: sync now %s" % (self.message,))

    # -- auto sync --

    def due(self, sh):
        if not PREFS.get("auto") or self.kiss or self.hold or sh.svc is None:
            return False
        now_ms = _ticks()
        if self.auto_at is not None and _diff(now_ms, self.auto_at) < DAY_MS:
            return False
        if _diff(now_ms, self.check_at) < 0:
            return False
        self.check_at = time.ticks_add(now_ms, CHECK_MS)
        now = rtc_now(sh.board)
        last = PREFS.get("last")
        if now is None or not PREFS.get("conf") or (last and 0 <= now - last < DAY_S):
            return False
        st = link(sh)
        return (st is not None and st["link"] == "up" and st["source"] == "saved" and st["ssid"] == st["selected"]
                and not st["transfers"] and sh.svc.time_wait_ms() == 0)

    def fresh(self):
        """Reads the time section again, so nothing acts on a value in
        memory the file no longer holds. False when it cannot be read or
        does not hold a confirmed clock with auto sync on. A read that
        fails keeps the values in use, the offset among them."""
        old = PREFS.values
        PREFS.load()
        if PREFS.reason:
            PREFS.values = old
            return False
        if (old["off"], old["h24"]) != (PREFS.get("off"), PREFS.get("h24")):
            VER[0] += 1
        return PREFS.get("auto") and PREFS.get("conf")

    def auto_check(self, sh):
        if not self.due(sh):
            return
        # Set first: whatever happens next, nothing is tried again for a day.
        self.auto_at = _ticks()
        if not self.fresh():
            self.note = "Auto sync: not asked; settings %s." % (PREFS.reason or "changed")
            return
        # Asked counts: a failure waits a day too. Unrecorded, it is not asked.
        good, msg = save(sh, last=rtc_now(sh.board))
        if not good:
            self.note = "Auto sync: not asked; " + msg
            return
        why = self.start(sh, True)
        if why:
            self.note = why

    def unsafe(self, sh):
        """Why an automatic answer may not be written now, or None."""
        ok, st = self.same_link(sh)
        if not PREFS.get("auto") or self.hold:
            return "cancelled."
        if not ok:
            return "the link changed."
        if st["transfers"]:
            return "a transfer is running."
        return None

    def auto_done(self, sh, r):
        if r[0] != OK:
            self.fail(sh, "Auto sync: %s." % CODES.get(r[0], "code %d" % r[0]))
            if r == (ERR_PROTOCOL, TIME_KISS):
                self.refused(sh)
            return
        why = self.unsafe(sh)
        if why:
            return self.fail(sh, "Auto sync: " + why)
        if not 0 <= self.q.rtt_ms <= RTT_MAX_MS:
            return self.fail(sh, "Auto sync: reply too slow.")
        if not self.fresh():
            return self.fail(sh, "Auto sync: not applied; settings %s." % (PREFS.reason or "changed"))
        u, now = self.answer(sh)
        if u is None or now is None:
            return self.fail(sh, "Auto sync: no usable answer.")
        d = u - now
        left = SUM_MAX_S - PREFS.get("sum")
        if abs(d) > STEP_MAX_S or abs(d) > left:
            return self.fail(sh, "Auto sync: %s off. Use Sync now." % delta_text(d))
        if d:
            # Counted before the clock moves: a write that fails or is cut
            # short has used its share. Unrecorded, nothing is written. One
            # second more, where the limits allow it, for the RTC's step
            # during the save.
            c = min(abs(d) + 1, STEP_MAX_S, left)
            good, msg = save(sh, sum=PREFS.get("sum") + c)
            if not good:
                return self.fail(sh, "Auto sync: not applied; " + msg)
            # The save can take a while: look again, then write at once.
            why = self.unsafe(sh)
            if why:
                return self.fail(sh, "Auto sync: " + why)
            u, now = self.answer(sh)
            if u is None or now is None:
                return self.fail(sh, "Auto sync: the answer went stale.")
            if abs(u - now) > c:
                # Never more than was counted: wait for the next day.
                return self.fail(sh, "Auto sync: not applied; the change grew to %d s after it was counted."
                                 % abs(u - now))
            d = u - now
            why = write_utc(sh.board, u)
            if why:
                return self.fail(sh, "Auto sync: " + why)
        self.reset()
        self.note = "Auto sync: %s." % delta_text(d)
        sh.log("time: " + self.note)


SYNC = Sync()


# ---- screens ----

def local_now(sh):
    now = rtc_now(sh.board)
    return None if now is None else zp.civil(now + PREFS.get("off") * 60)


def _back(sh):
    PAGE.open(sh)


def _set_by_hand(sh):
    """The editor set the clock: confirm it, and say so if that failed."""
    if confirm(sh):
        zp._CLOCK.message, zp._CLOCK.good = "Clock set. " + HOLD_CONF, False


class Page:
    repeat = UP | DOWN

    def __init__(self):
        self.sel = 0
        self.edit = None  # the offset being chosen, or None
        self.message = ""
        self.good = False
        self.shown = None
        self.at = 0

    def open(self, sh):
        self.edit = None
        self.message = ""
        sh.open_screen(MODE)

    def rows(self, sh):
        t = local_now(sh)
        h24 = PREFS.get("h24")
        off = PREFS.get("off") if self.edit is None else self.edit
        return (
            ("Set manually", "unset" if t is None else hm_text(t, h24), "Local time. The clock keeps UTC."),
            ("UTC offset", off_text(off), "Up/Down: 15 min. A saves, B cancels." if self.edit is not None
             else "No daylight saving: change it."),
            ("Clock format", "24h" if h24 else "12h", "How apps show the hours."),
            ("Sync now", "", "Asks %s. Not verified." % SERVER),
            ("Auto sync", ("Paused" if SYNC.hold else "On") if PREFS.get("auto") else "Off",
             SYNC.note or "Daily on saved Wi-Fi; small fixes only."),
        )

    def draw(self, sh):
        rows = self.rows(sh)
        t = local_now(sh)
        ui.screen(sh, "DATE & TIME", ui.position(self.sel, len(rows)))
        ui.status(sh, "Clock not set" if t is None else "%04d-%02d-%02d %s" % (t[0], t[1], t[2], zp_day(t)),
                  "UTC" + off_text(PREFS.get("off")))
        for i, r in enumerate(rows):
            ui.row(sh, ui.BODY_Y + i * ui.ROW, r[0], r[1], i == self.sel,
                   tag_color=ui.KEY if i == 1 and self.edit is not None else None)
        ui.message(sh, self.message, self.good)
        ui.paragraph(sh, ui.DETAIL_Y, rows[self.sel][2])
        ui.keys(sh, (("A", "SAVE"), ("B", "CANCEL")) if self.edit is not None
                else (("A", ("OPEN", "CHANGE", "SWITCH", "SYNC", "SWITCH")[self.sel]), ("C", "BACK")))
        self.shown = t
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            return sh.open_launcher("")
        if self.edit is not None:
            if keys & (UP | DOWN):
                e = self.edit + (OFF_STEP if keys & UP else -OFF_STEP)
                self.edit = OFF_MAX if e < OFF_MIN else OFF_MIN if e > OFF_MAX else e
            elif keys & A:
                self.good, self.message = save(sh, off=self.edit)
                self.edit = None
            elif keys & (B | C):
                self.edit = None
            return
        if keys & C:
            return zp.back(sh)
        if keys & (UP | DOWN):
            self.sel = (self.sel + (1 if keys & DOWN else -1)) % 5
            self.message = ""
        elif keys & A:
            self.message = ""
            if self.sel == 0:
                zp._CLOCK.open(sh.board, PREFS.get("off"), _back, _set_by_hand)
                sh.open_screen(zp.MODE_CLOCK)
            elif self.sel == 1:
                self.edit = PREFS.get("off")
            elif self.sel == 2:
                self.good, self.message = save(sh, h24=not PREFS.get("h24"))
            elif self.sel == 3:
                why = SYNC.start(sh, False)
                if why:
                    self.good, self.message = False, why
                else:
                    sh.open_screen(MODE_SYNC)
            else:
                on = not PREFS.get("auto")
                if on:
                    SYNC.kiss = False
                self.good, self.message = save(sh, auto=on)
                if not self.good and not on:
                    # Still on in the file: off in use until the next boot.
                    SYNC.hold = SYNC.note = HOLD_OFF
                elif self.good and SYNC.hold == HOLD_OFF:
                    SYNC.hold = ""
                if on and self.good and not PREFS.get("conf"):
                    self.message = "On. Set or sync the clock once first."

    def step(self, sh):
        # Once a second while it shows: redrawn when the minute changes.
        if sh.mode == MODE and _diff(_ticks(), self.at) >= 0:
            self.at = time.ticks_add(_ticks(), 1000)
            t = local_now(sh)
            if (t is None) != (self.shown is None) or t is not None and t[:5] != self.shown[:5]:
                sh.dirty = True


def zp_day(t):
    return ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")[t[6] % 7]


class SyncScreen:
    awake = True  # the wearer reads the answer before A

    def __init__(self):
        self.at = 0

    def draw(self, sh):
        s = SYNC
        ui.screen(sh, "SYNC CLOCK")
        ui.status(sh, "SNTP " + SERVER)
        y = ui.BODY_Y + 1
        k = (("B", "BACK"),)
        if s.phase == "asking":
            ui.paragraph(sh, y, "Asking on %s..." % s.net, rows=2)
            k = (("B", "CANCEL"),)
        elif s.phase == "answer":
            u, now = s.answer(sh)
            off = PREFS.get("off")
            if u is None:
                ui.paragraph(sh, y, "The answer is too old. Ask again.", ui.KEY)
                k = (("A", "ASK"), ("B", "BACK"))
            else:
                net = zp.civil(u + off * 60)
                lines = ["Net:   " + zp.time_text(net)]
                if now is None:
                    lines.append("Clock: not set")
                else:
                    lines.append("Clock: " + zp.time_text(zp.civil(now + off * 60)))
                    lines.append("Change: " + delta_text(u - now))
                for line in lines:
                    sh.text(ui.X, y + 1, line, ui.TEXT)
                    y += ui.ROW
                big = now is None or abs(u - now) > STEP_MAX_S
                ui.paragraph(sh, y + 2, ("Large change. " if big else "") + "Not verified: from %s, %d ms."
                             % (s.net, s.q.rtt_ms), ui.KEY if big else ui.SOFT, rows=3)
                k = (("A", "SET"), ("B", "CANCEL"))
        else:
            if s.phase == "failed":
                k = (("A", "ASK"), ("B", "BACK"))
            ui.message(sh, s.message, s.good, 3, ui.KEYS_Y - 1)
        ui.keys(sh, k)
        sh.present()

    def key(self, sh, keys):
        s = SYNC
        # Leaving ends the query or drops the answer (Sync.step).
        if keys & HOME:
            return sh.open_launcher("")
        if keys & (B | C):
            return _back(sh)
        if keys & A:
            if s.phase == "answer" and s.answer(sh)[0] is not None:
                s.apply(sh)
            elif s.phase in ("failed", "answer"):
                s.reset()
                why = s.start(sh, False)
                if why:
                    s.reset()
                    s.phase, s.message = "failed", why

    def step(self, sh):
        if sh.mode == MODE_SYNC and _diff(_ticks(), self.at) >= 0:
            self.at = time.ticks_add(_ticks(), 1000)
            sh.dirty = True


# ---- the API for later tasks (SET10) ----

def reset(sh):
    """Date & time defaults: UTC offset 0, 24h, auto sync off, no
    confirmation. The RTC keeps its time. Raises OSError or ValueError like
    zeniba_device.Section.reset(), with nothing changed."""
    PREFS.reset()
    SYNC.reset()
    VER[0] += 1
    sh.log("time settings reset")


PAGE = Page()
SYNC_SCREEN = SyncScreen()


def _open(sh, keys):
    PAGE.sel = 0
    PAGE.open(sh)


def _detail(sh):
    t = local_now(sh)
    return "%s, UTC%s, auto sync %s" % ("not set" if t is None else hm_text(t, PREFS.get("h24")),
                                        off_text(PREFS.get("off")), "on" if PREFS.get("auto") else "off")


def _step(sh):
    SYNC.step(sh)
    hand_over(sh)
    PAGE.step(sh)
    SYNC_SCREEN.step(sh)


def attach(sh):
    PREFS.load()
    SYNC.__init__()
    HAND["gen"], HAND["ver"] = 0, -1
    sh.log("time settings %s (%s)" % (_detail(sh), PREFS.reason or "saved"))
    sh.add_screen(MODE, PAGE)
    sh.add_screen(MODE_SYNC, SYNC_SCREEN)
    zp.add_page(sh, ORDER, "Date & time", _open, _detail)
    sh.on("step", lambda: _step(sh))

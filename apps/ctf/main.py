# SPDX-License-Identifier: Apache-2.0
#
# CTF Controls (docs/ctf-controls.md): the wearer's screen for the worker of
# this package. It keeps no game state. Every screen shows what the service
# "ctf" said last, and "hello" is asked once a second.
#
# One request is outstanding at a time. Leaving a screen cancels it, so an
# answer always belongs to the screen that is shown. One timer runs from the
# start to the end and drives the polls, the deadlines and late frames.
#
# Nothing happens inside the callback of one event while more are queued.
# After a Home hold the events from before it come first and EV_RESUMED last.
# Each callback only notes its event, and the one that finds the queue empty
# handles what is noted. After a resume, a full queue or a lack of memory all
# of it is dropped: Controls goes to its first screen and asks again.
#
# A press of A acts only on a screen that has been on the panel before it, so
# two quick presses never answer a question nobody has read.
#
# B is Stop CTF on every screen of a running game.
#
# The ticket is never drawn, printed or kept outside a request.
# The places for the hotspot are marked HOTSPOT.
import time

import _zeniba as z
import _zeniba_board as b
import zeniba_ipc as ipc

EV_BUTTONS = 0x4201
EV_RESUMED = 0x4202
A, B, C, UP, DOWN = 0x10, 0x08, 0x04, 0x02, 0x01

# The colours of the firmware's screens (docs/console-design.md).
CANVAS, PANEL, RULE = 0x0064, 0x116C, 0x2AB2
TEXT, SOFT, FOCUS, KEY, DANGER = 0xF7BF, 0xA5FC, 0x47BD, 0xFE8B, 0xFBAD

TICK_MS = 100
POLL_MS = 1000
PATIENCE_MS = 200  # a screen waits this long for its data before it says so
READ_MS = 3000
QUICK_MS = 5000  # requests of the running game, and stop
FLASH_MS = 15000  # save, reset and start wait for flash
AGAIN_MS = 1000  # after "busy"
TRIES = 10
CONFIRM_MS = 30000  # an open question goes away
GONE_MS = 3000  # for the worker's exit after its reply to stop

COLS, LINE, ROW = 26, 8, 10
ROWS, BODY_Y, DETAIL_Y = 5, 22, 74
DETAIL = 4  # lines
PAGE = 5  # of the board
FULL = 7  # see docs/citizen-app.md: what the first event out of a full queue leaves
SEASON_MAX = 24
CHARS = " abcdefghijklmnopqrstuvwxyz0123456789-"  # the space ends the name
MODES = ("offline", "phone", "hotspot")
IDS = ("lease", "cache", "route", "relay", "ranges", "zones")

HOME, READY, SETTINGS, SEASON, POINTS, PLAYERS, END, SCORES, INVITE, RESET, STOP, STOPPED, LOST = range(13)
TITLES = ("CTF CONTROLS", "READINESS", "SETTINGS", "SEASON NAME", "POINTS", "PLAYERS", "END SESSION?", "SCORES",
          "INVITATION", "RESET SEASON?", "STOP CTF?", "STOP CTF", "CTF CONTROLS")
QUESTIONS = (END, RESET, STOP)
WITH_DATA = (READY, SETTINGS, SCORES, INVITE)

# The first screen: label, what A does, and its explanation.
MENU_OFF = (
    ("Check readiness", "ready", "What the worker says about settings, scores and mode."),
    ("Start game", "start", "Opens the game to new players. Nothing starts by itself."),
    ("Settings", "settings", "Mode, season, points and players. Saved on the badge."),
    ("Invitation", "invite", "Preview of what players scan or read."),
    ("Reset season", "reset", "Deletes the scores of this season, after a question."),
)
MENU_ON = (
    ("Players", "players", "Who is playing. End one session here."),
    ("New players", "open", "A pauses or resumes admissions. Running sessions go on."),
    ("Scores", "scores", "All players of this season, with ranks."),
    ("Invitation", "invite", "What players scan or read."),
    ("Settings", "settings", "As this game was started. Fixed until it is stopped."),
    ("Check readiness", "ready", "What the worker says about settings, scores and mode."),
)  # HOTSPOT: the join credential ("key"), and pausing messages ("accept")
MENU_BAD = (("Check readiness", "ready", ""),)

NO_ANSWER = "The worker does not answer. It is asked again. If this stays: B STOP, or HOME and Processes."
BUSY = "The worker is busy. It is asked again."
BUSY_LONG = "The worker is still busy. Nothing was changed. Try again later."
HELD = "HOME came before the answer. This is the state now."
SHORT = "Memory ran out. Look at the state before you go on."
START_AGAIN = "Press HOME. In the launcher, press B on CTF Controls, then A."
BY_HAND = "Not verified. Press HOME and end CTF Controls in Processes, or switch the badge off."
USB = "Changed over USB only, in settings.json."
OTHER_RULES = "This season has scores with other points. Choose a new season name or reset the season."
DOING = {"start": "Starting. This can take 15 seconds.", "save": "Saving. This can take 15 seconds.",
         "reset": "Resetting. This can take 15 seconds.", "stop": "Stopping."}
REFUSED = {
    "start": {"dirty": "The settings have changes. Save or undo them first.",
              "radio": "This mode cannot be played now. The row Mode says why.",
              "season": OTHER_RULES,
              "store": "The scores cannot be read. Try again. A reset deletes damaged scores.",
              "full": "The badge has no room for scores."},
    "save": {"store": "Not saved, or not certain. The file was read again. Look at the settings.",
             "full": "Not saved: the badge has no room. The changes are still here."},
    "reset": {"dirty": "The settings have changes. Save or undo them first.",
              "store": "The reset failed or is not certain. Check readiness, then try again.",
              "args": "The season has changed. Nothing was reset."},
    "end": {"sid": "This session had ended already."},
}
# For each row of "ready": what to do if it is not fine.
ADVICE = {
    "Settings": "Correct settings.json over USB, then eject the drive.",
    "Changes": "Save or undo them in Settings.",
    "Scores": "Choose a new season name or reset the season.",
    "Mode": "Choose another mode, or correct the site over USB.",
    "Rounds": "Turn on lease, cache or route in Settings.",
}  # HOTSPOT: its row
WHY = {
    "waiting for the store": "If this stays, the image has no CTF store.",
    "cannot read the settings": "Restart the badge. If it stays, copy the file again over USB.",
    "other scoring rules": "Something else wrote this season, so the game was ended. B STOP, then start again.",
}

_ticks = time.ticks_ms


def after(ms):
    return time.ticks_add(_ticks(), ms)


def past(due):
    return time.ticks_diff(_ticks(), due) >= 0


def no_memory(e):
    """MicroPython leaves out the arguments of what it raises without memory."""
    return isinstance(e, MemoryError) or not e.args


def ticket():
    """The firmware's proof that this is Controls, or None for now."""
    try:
        import zeniba_ctfcontrols
    except ImportError:
        return None
    return zeniba_ctfcontrols.ticket()


def fold(text, rows):
    """Words in lines of the panel's width. What does not fit ends in "..":
    the tests require that this never happens."""
    out, line = [], ""
    for word in text.split(" "):
        while len(word) > COLS:
            if line:
                out.append(line)
                line = ""
            out.append(word[:COLS])
            word = word[COLS:]
        if not line:
            line = word
        elif len(line) + 1 + len(word) <= COLS:
            line += " " + word
        else:
            out.append(line)
            line = word
    out.append(line)
    if len(out) > rows:
        out[rows - 1:] = [out[rows - 1][:COLS - 2] + ".."]
    return out


# ---- drawing ----


def right(y, s, color):
    b.text(159 - len(s) * 6, y, s, 1, color)


def frame(title, note="", rail=PANEL):
    plain = rail == PANEL
    b.fill(0, 0, b.WIDTH, b.HEIGHT, CANVAS)
    b.fill(0, 0, b.WIDTH, 11, rail)
    b.text(2, 2, title, 1, TEXT if plain else CANVAS)
    right(2, note, KEY if plain else CANVAS)
    b.fill(0, 11, b.WIDTH, 1, RULE if plain else rail)


def row(y, label, value, selected, color=SOFT):
    ink = TEXT
    if selected:
        b.fill(0, y, b.WIDTH, 9, FOCUS)
        ink = color = CANVAS
    b.text(2, y + 1, (">" if selected else " ") + label, 1, ink)
    if value:
        right(y + 1, value, color)


def lines(y, text, color=SOFT, rows=DETAIL):
    for s in fold(text, rows):
        b.text(2, y, s, 1, color)
        y += LINE
    return y


def band(text, good):
    out = fold(text, DETAIL)
    b.fill(0, DETAIL_Y - 1, b.WIDTH, len(out) * LINE + 2, PANEL if good else DANGER)
    y = DETAIL_Y
    for s in out:
        b.text(2, y, s, 1, TEXT if good else CANVAS)
        y += LINE


def keys(*items):
    b.fill(0, 109, b.WIDTH, 11, PANEL)
    x = 2
    for cap, action in items:
        b.fill(x, 110, 9, 9, DANGER if action.startswith("STOP") else KEY)
        b.text(x + 2, 111, cap, 1, CANVAS)
        b.text(x + 12, 111, action, 1, TEXT)
        x += 18 + 6 * len(action)


class App:
    def __init__(self):
        self.noted = [0] * 8  # button masks that wait for an empty queue
        self.n = 0
        self.back = True  # start from the first screen and ask again
        self.stale = False  # memory ran out: the same, with a word about it
        # The request.
        self.rid = 0
        self.have = False  # its answer is in status and value
        self.status = 0
        self.value = None
        self.verb = ""
        self.what = None  # the request, to send again after "busy"
        self.arg = None  # what the message about its result needs
        self.limit = 0
        self.tries = 0
        self.again = None  # when to send it again
        self.doing = ""  # what the wearer waits for
        self.token = None
        self.due = _ticks()  # of the next hello
        # What the worker said.
        self.info = None
        self.rev = None
        self.data = None  # of this screen
        self.site = ""
        self.ended = None  # the reply to stop
        self.gone = False  # the worker's service is gone after it
        # The screen.
        self.screen = HOME
        self.marks = [0] * 13  # the row that was selected on each screen
        self.sel = self.top = 0
        self.shown = _ticks()  # when it was opened
        self.fresh = True  # to be drawn
        self.seen = False  # it is on the panel
        self.msg, self.good = "", False
        self.presses = 0  # of a reset
        self.sid, self.nick = 0, ""  # the session to end
        self.name = ""  # the season to reset
        self.text = [" "] * SEASON_MAX
        self.id, self.points, self.pace = "", 0, 1
        self.code = True  # the invitation as a QR code

    # ---- requests ----

    def drop(self):
        """Forgets the request that is under way. The worker may still do it."""
        if self.rid:
            ipc.cancel(self.rid)
        self.rid = 0
        self.have = False
        self.value = self.what = self.again = None
        self.doing = ""

    def send(self, verb, what, ms):
        self.drop()
        self.verb, self.limit, self.tries = verb, ms, 0
        self.what = what
        self.go()

    def go(self):
        self.again = None
        if self.token is None:
            self.token = ipc.lookup("ctf")
        rid = ipc.MISSING if self.token is None else ipc.request(self.token, self.what, on_reply, self.limit)
        if rid > 0:
            self.rid = rid
        else:  # MISSING, or no room for a request
            self.status, self.value, self.have = rid, None, True

    def admin(self, verb, *args, ms=READ_MS):
        t = ticket()
        if t is None:
            self.drop()
            self.verb, self.status, self.value, self.have = verb, ipc.OK, {"err": "denied"}, True
        else:
            self.send(verb, ["admin", t, verb] + list(args), ms)

    def do(self, verb, *args, ms=QUICK_MS):
        """A request of the wearer that changes something."""
        self.arg = args[0] if args else None
        self.admin(verb, *args, ms=ms)
        self.doing = DOING.get(verb, "One moment.")
        self.fresh = True

    def replied(self, rid, status, value):
        if rid == self.rid:
            self.rid = 0
            self.status, self.value, self.have = status, value, True

    def answer(self):
        """Handles the answer to the one request."""
        verb, status, v = self.verb, self.status, self.value
        self.have, self.value = False, None
        doing = self.doing
        if status == ipc.BUSY or status == ipc.LIMIT:
            status, v = ipc.OK, {"err": "busy"}
        err = v.get("err") if status == ipc.OK else None
        if doing and err == "busy" and self.tries < TRIES:
            # Nothing has changed, or the same request still runs.
            self.tries += 1
            self.again = after(AGAIN_MS if verb != "stop" else 2 * TICK_MS)
            return
        self.doing = ""
        self.what = None
        self.due = _ticks()
        if verb == "stop":
            return self.stopped(status, v, err)
        if status == ipc.MISSING or status == ipc.PEER_GONE:
            self.token = None
            return self.lost()
        if doing:
            self.fresh = True
            if status != ipc.OK:
                self.show(HOME)
                self.say("No answer in time. It may still be done. This is the state now.")
            elif err:
                self.refused(verb, err)
            else:
                self.done(verb, v)
            return
        if status != ipc.OK:
            self.info = None
            if self.screen != STOP:
                self.show(HOME)
            return self.say(NO_ANSWER)
        if err:
            self.due = after(POLL_MS)
            self.rev = None  # load it again
            if err != "state":
                self.say(BUSY)
            return
        if self.msg == BUSY or self.msg == NO_ANSWER:
            self.msg, self.fresh = "", True
        self.due = after(POLL_MS)
        if verb == "hello":
            self.heard(v)
        elif verb == "get" and self.screen == SETTINGS:
            self.admin("site")
            self.data = v  # drawn once the site is there, too
        elif verb == "site":
            if self.screen == INVITE:
                self.data = {"on": True, "qr": v["site"], "line": "Not active: no game is running."}
            self.site = v["site"]
            self.fresh = True
        else:
            self.data = v
            self.fresh = True
            if verb == "invite" and not v["on"] and self.info["state"] == "off" and self.info["mode"] == "phone":
                self.admin("site")  # what it will be

    def heard(self, v):
        """The answer to hello."""
        old, self.info = self.info, v
        if old is None or old["state"] != v["state"] or old["why"] != v["why"]:
            self.fresh = True
            if old is not None and old["state"] != v["state"]:
                self.marks[HOME] = 0
                if self.screen == HOME:
                    self.sel = self.top = 0
                    self.seen = False
                elif self.screen != STOP:
                    self.show(HOME)
                self.rev = None
        if v["rev"] == self.rev:
            return
        self.rev = v["rev"]
        self.fresh = True
        s, state = self.screen, v["state"]
        if s == PLAYERS:
            self.sel = min(self.sel, max(0, len(v["players"]) - 1))
        elif s == END and self.sid not in [p[0] for p in v["players"]]:
            self.show(PLAYERS)
            self.say(REFUSED["end"]["sid"])
        elif s == SCORES:
            self.send("board", ["board", self.sel], READ_MS)
        elif s == INVITE:
            self.send("invite", ["invite"], READ_MS)
        elif s == READY or s == HOME and state in ("off", "invalid"):
            self.admin("ready")
        elif s == SETTINGS or s == HOME and state == "on":
            self.admin("get")

    def done(self, verb, v):
        """The worker did what the wearer asked for."""
        if verb == "start":
            self.show(HOME)
            self.say("The game is on. New players can join.", True)
        elif verb == "save":
            self.say("Saved.", True)
        elif verb == "revert":
            self.say("The changes are gone.", True)
        elif verb == "reset":
            self.show(HOME)
            self.say("Season %s has no scores now." % self.arg, True)
        elif verb == "end":
            self.show(PLAYERS)
            self.say("The session has ended. The points stay.", True)
        elif verb == "open":
            self.say("New players can join." if v["open"] else "No new players. Running sessions go on.", True)
        elif self.screen != SETTINGS:  # set
            self.show(SETTINGS, True)

    def refused(self, verb, err):
        text = REFUSED.get(verb, {}).get(err)
        if verb == "set" and err == "args":
            if self.arg == "season":
                text = "Refused: 1 to 24 of a-z, 0-9 and -, with a letter or digit first."
            else:
                text = "Refused: at least one challenge has to stay on."
            if self.screen != SEASON:
                self.show(SETTINGS, True)
        elif verb == "start" and err == "radio":
            self.show(READY)
        elif verb == "end":
            self.show(PLAYERS)
        elif verb != "save" and verb != "revert":
            self.show(HOME, True)
        if text is None:
            text = {"busy": BUSY_LONG, "denied": "The firmware does not know Controls yet. Try again.",
                    "state": "The state has changed. Nothing was done."}.get(err, "Refused: %s." % err)
        self.say(text)

    def lost(self):
        if self.screen != LOST:
            self.show(LOST)

    # ---- stop ----

    def stop(self):
        self.ended = None
        self.gone = False
        self.show(STOPPED)
        self.do("stop")

    def stopped(self, status, v, err):
        """What the worker verified. Without its reply nothing is verified."""
        self.fresh = True
        self.ended = v if status == ipc.OK and not err else None
        self.due = after(GONE_MS)
        self.leaving()

    def leaving(self):
        """Whether the worker's service is gone."""
        if not self.gone and ipc.lookup("ctf") is None:
            self.gone = self.fresh = True

    def clean(self):
        e = self.ended
        return e is not None and self.gone and e["sessions"] is e["listeners"] is e["radio"] is True

    # ---- events ----

    def press(self, mask):
        self.noted[self.n] = mask
        self.n = min(self.n + 1, 7)

    def drain(self):
        left = z.queued(0)
        if left >= FULL:  # EV_RESUMED may be among what was refused
            self.back = True
        if self.back or self.stale:
            self.n = 0
        if left:
            return
        if self.back or self.stale:
            self.anew()
        if self.have:
            self.answer()
        i, n, self.n = 0, self.n, 0
        while i < n:
            self.key(self.noted[i])
            i += 1
        self.clock()
        self.paint()

    def anew(self):
        """After a hold, lost events or a lack of memory: no question, no
        edit and no request goes on."""
        text = SHORT if self.stale else HELD if self.doing else ""
        self.drop()
        self.token = self.info = None
        for i in range(len(self.marks)):
            self.marks[i] = 0
        self.show(HOME)
        self.say(text)
        self.back = self.stale = False

    def clock(self):
        if self.rid or self.have:
            return
        if self.again is not None:
            if past(self.again):
                self.go()
            return
        if self.screen == STOPPED:
            if not self.gone:
                self.leaving()
                if past(self.due) and not self.gone:
                    self.fresh = True  # it is late, and the screen says so
                    self.due = after(POLL_MS)
            return
        if self.screen in QUESTIONS and past(time.ticks_add(self.shown, CONFIRM_MS)):
            self.show(HOME)
        if past(self.due):
            self.due = after(POLL_MS)
            if self.screen == LOST:
                self.token = ipc.lookup("ctf")
                if self.token is None:
                    return
                self.info = None
                self.show(HOME)
            self.send("hello", ["hello"], READ_MS)

    # ---- screens ----

    def show(self, screen, back=False):
        """Opens a screen and drops what the one before it waited for."""
        self.drop()
        self.marks[self.screen] = self.sel
        self.screen = screen
        self.sel = self.marks[screen] if back else 0
        self.top = 0
        self.data = self.rev = None
        self.msg = ""
        self.presses = 0
        self.seen = False
        self.fresh = True
        self.shown = self.due = _ticks()

    def say(self, text, good=False):
        self.msg, self.good, self.fresh = text, good, True

    def state(self):
        return self.info["state"] if self.info else ""

    def menu(self):
        s = self.state()
        return MENU_ON if s == "on" else MENU_OFF if s == "off" else MENU_BAD if s == "invalid" else ()

    def fields(self):
        """The rows of Settings: key, label, value and an explanation."""
        d = self.data
        out = [("mode", "Mode", d["mode"], "offline: on this badge. phone: on a web site. hotspot: not built yet."),
               ("season", "Season", "", d["season"] + " - its points are fixed once someone has scored."),
               ("players", "Players at once", str(d["players"]), "1 or 2 sessions at a time."),
               ("accept", "Accept messages", "yes" if d["accept"] else "no", "From visitors, for the inbox. It needs the hotspot.")]
        for id, points in d["ch"]:
            text = "1 to 100 points, or off."
            if id in IDS[3:]:
                text += " Only with the hotspot, which is not built yet."
            out.append((id, id, "%d points" % points if points else "off", text))
        if d["dirty"]:
            out.append(("revert", "Undo all changes", "", "Back to the saved settings."))
        out.append(("", "Site", "", self.site + " " + USB))
        out.append(("", "Hotspot name", "", d["ssid"] + " " + USB))
        out.append(("", "Channel", str(d["channel"]), USB))
        return out

    def key(self, mask):
        """One press. Two buttons at once mean nothing."""
        if mask not in (A, B, C, UP, DOWN):
            return
        s, on = self.screen, self.state() == "on"
        if s == RESET and mask != B:  # any other button is a no
            return self.show(HOME, True)
        if mask == B and s != STOP and s != STOPPED and s != LOST and (
                on or self.doing or s not in (SETTINGS, SEASON, POINTS, RESET)):
            return self.show(STOP)
        if self.doing:
            return
        if self.msg:
            self.msg, self.fresh = "", True
        if mask == C:
            if s == STOPPED:
                self.token = None
                self.lost()
            elif s == SEASON or s == POINTS:
                self.show(SETTINGS, True)
            elif s == END:
                self.show(PLAYERS)
            elif s != HOME and s != LOST:
                self.show(HOME, True)
        elif mask == UP or mask == DOWN:
            self.move(-1 if mask == UP else 1)
        elif not self.seen:
            pass
        elif mask == B:
            self.press_b()
        else:
            self.press_a(on)

    def move(self, step):
        s = self.screen
        self.fresh = True
        if s == SEASON:
            i = CHARS.index(self.text[self.sel])
            self.text[self.sel] = CHARS[(i - step) % len(CHARS)]  # UP is the next one
        elif s == POINTS:
            self.points = max(0, min(100, self.points - step * self.pace))
        elif s == SCORES:
            if self.data:
                at = self.sel + step * PAGE
                if 0 <= at < self.data["n"]:
                    self.sel = at
                    self.send("board", ["board", at], READ_MS)
        elif s == INVITE:
            pass
        else:
            n = self.count()
            if n:
                self.sel = (self.sel + step) % n

    def count(self):
        s = self.screen
        if s == HOME:
            return len(self.menu())
        if s == READY:
            return len(self.data["rows"]) if self.data else 0
        if s == SETTINGS:
            return len(self.fields()) if self.data else 0
        if s == PLAYERS:
            return len(self.info["players"]) if self.info else 0
        return 2 if s == END else 0

    def press_b(self):
        s = self.screen
        if s == SETTINGS:
            if self.data and self.data["dirty"]:
                self.do("save", ms=FLASH_MS)
            else:
                self.say("Nothing to save.", True)
        elif s == SEASON:
            end = self.text[self.sel] == " " or self.sel == SEASON_MAX - 1
            self.sel = 0 if end else self.sel + 1
            self.fresh = True
        elif s == POINTS:
            self.pace = 11 - self.pace
            self.fresh = True
        elif s == RESET:
            self.presses += 1
            self.seen = False  # the next one counts once this one is drawn
            self.fresh = True
            if self.presses == 3:
                self.do("reset", self.name, ms=FLASH_MS)

    def press_a(self, on):
        s = self.screen
        if s == HOME:
            m = self.menu()
            if m:
                self.choose(m[self.sel][1])
            else:
                self.due = _ticks()
        elif s == LOST:
            self.due = _ticks()
            self.say("Looked again.", True)
        elif s == STOP:
            self.stop()
        elif s == STOPPED:
            if not self.clean():
                self.stop()
            else:
                self.token = None
                self.lost()
        elif s == PLAYERS:
            players = self.info["players"] if self.info else ()
            if players:
                self.sid, self.nick = players[self.sel][:2]
                self.show(END)
        elif s == END:
            if self.sel:
                self.do("end", self.sid)
            else:
                self.show(PLAYERS)
        elif s == INVITE:
            self.code = not self.code
            self.fresh = True
        elif s == POINTS:
            self.do("set", self.id, self.points)
        elif s == SEASON:
            self.do("set", "season", self.season())
        elif s == SETTINGS and self.data:
            self.change(on)

    def choose(self, what):
        if what == "start":
            # HOTSPOT: with this mode a question comes first, which names the
            # network and its channel, and then the join credential.
            self.do("start", ms=FLASH_MS)
        elif what == "open":
            self.do("open", not self.info["open"])
        elif what == "reset":
            self.name = self.info["season"]
            self.show(RESET)
        else:
            if what == "invite":
                self.code = True
            self.show({"ready": READY, "settings": SETTINGS, "players": PLAYERS, "scores": SCORES,
                       "invite": INVITE}[what])

    def change(self, on):
        """A on a row of Settings."""
        d = self.data
        field = self.fields()[self.sel][0]
        if not field:
            self.say(USB, True)
        elif on:
            self.say("Settings are fixed during a game. Stop it first.")
        elif field == "revert":
            self.do("revert")
        elif field == "mode":
            self.do("set", field, MODES[(MODES.index(d["mode"]) + 1) % len(MODES)])
        elif field == "players":
            self.do("set", field, 3 - d["players"])
        elif field == "accept":
            self.do("set", field, not d["accept"])
        elif field == "season":
            name = d["season"]
            for i in range(SEASON_MAX):
                self.text[i] = name[i] if i < len(name) else " "
            self.show(SEASON)
            self.sel = len(name) - 1
        else:
            for id, points in d["ch"]:
                if id == field:
                    self.points = points
            self.id, self.pace = field, 1
            self.show(POINTS)

    def season(self):
        return "".join(self.text).split(" ")[0]

    # ---- drawing ----

    def paint(self):
        if not self.fresh or not b.ready():
            return
        s = self.screen
        waits = self.info is None if s == HOME else s in WITH_DATA and self.data is None
        if waits and not self.msg and not past(time.ticks_add(self.shown, PATIENCE_MS)):
            return  # it is there in a moment
        try:
            self.draw(s, self.state() == "on")
            if b.present() == 0:
                self.fresh = False
                self.seen = True
        except OSError as e:  # the panel is busy: the next tick draws it
            if no_memory(e):
                raise

    def draw(self, s, on):
        if s == INVITE and self.code and not self.msg and self.data and self.data["qr"] and self.draw_code(on):
            return
        note = {"on": "GAME ON", "off": "NO GAME"}.get(self.state(), "")
        if s == PLAYERS or s == SETTINGS and self.data:
            note = "%d/%d" % (self.sel + 1 if self.count() else 0, self.count())
        elif s == LOST or s == STOPPED or s in QUESTIONS:
            note = ""
        frame(TITLES[s], note, DANGER if s in QUESTIONS else PANEL)
        stop = ("B", "STOP")
        if s == HOME:
            self.draw_home(on)
        elif s == READY:
            self.draw_ready()
        elif s == SETTINGS:
            self.draw_settings(on)
        elif s == SEASON:
            self.draw_season()
        elif s == POINTS:
            b.text(2, 14, "Challenge " + self.id, 1, SOFT)
            b.text(2, 34, "%d" % self.points if self.points else "off", 4, FOCUS)
            lines(DETAIL_Y, "UP and DOWN change it by %d. B changes the step. 0 turns the challenge off." % self.pace)
            keys(("A", "SET"), ("B", "STEP"), ("C", "BACK"))
        elif s == PLAYERS:
            self.draw_players()
        elif s == END:
            b.text(2, 16, self.nick, 1, TEXT)
            row(32, "Keep playing", "", self.sel == 0)
            row(42, "End this session", "", self.sel == 1)
            lines(DETAIL_Y, "The points stay. The same name can join again.")
            keys(("A", "OK"), stop, ("C", "BACK"))
        elif s == SCORES:
            self.draw_scores()
        elif s == INVITE:
            self.draw_invite()
        elif s == RESET:
            b.text(2, 16, "All scores of this season:", 1, SOFT)
            big = 2 if len(self.name) <= 13 else 1
            b.text(2, 28, self.name, big, KEY)
            for i in range(3):
                b.fill(2 + i * 16, 52, 12, 12, DANGER if i < self.presses else RULE)
            lines(DETAIL_Y, "are deleted and do not come back. Press B three times. Any other button cancels.")
            keys(("B", "RESET %d/3" % self.presses), ("C", "CANCEL"))
        elif s == STOP:
            lines(18, "Ends admissions, every session and the CTF worker.", TEXT)
            lines(42, "Saved scores stay. Nothing starts again by itself.")
            keys(("A", "STOP NOW"), ("C", "BACK"))
        elif s == STOPPED:
            self.draw_stopped()
        else:
            lines(16, "The CTF worker is not running. There is no game.", TEXT)
            lines(40, "To start it: " + START_AGAIN)
            keys(("A", "LOOK AGAIN"))
        if self.doing:
            band(self.doing, True)
            if s != STOPPED:
                b.fill(0, 109, b.WIDTH, 11, PANEL)
                keys(stop)
        elif self.msg:
            b.fill(0, DETAIL_Y - 1, b.WIDTH, 109 - DETAIL_Y + 1, CANVAS)
            band(self.msg, self.good)

    def rows(self, items, n):
        """The visible part of a list."""
        self.top = max(0, min(max(self.top, self.sel - n + 1), self.sel))
        y = BODY_Y
        for i in range(self.top, min(self.top + n, len(items))):
            row(y, items[i][0], items[i][1], i == self.sel, items[i][2] if len(items[i]) > 2 else SOFT)
            y += ROW

    def draw_home(self, on):
        v, m = self.info, self.menu()
        if v is None:
            lines(24, "Asking the CTF worker.", TEXT)
            keys(("A", "ASK AGAIN"), ("B", "STOP"))
            return
        b.text(2, 14, v["season"] or "", 1, SOFT)
        if not m or v["state"] == "invalid":
            lines(24 if not m else 34, v["why"] or v["state"], KEY)
            text = ADVICE["Settings"] if m else WHY.get(v["why"], "One moment.")
        else:
            right(14, " " + v["mode"] if len(v["season"]) < 18 else "", SOFT)
            text = m[self.sel][2]
        items = []
        for label, what, _ in m:
            value, color = "", SOFT
            if what == "players":
                value = "%d/%d" % (len(v["players"]), self.data["players"]) if self.data else "%d" % len(v["players"])
            elif what == "open" and on:
                value, color = ("open", FOCUS) if v["open"] else ("paused", KEY)
            elif what == "ready" and self.data and "rows" in self.data and not all([r[1] for r in self.data["rows"]]):
                value, color = "look here", KEY
            items.append((label, value, color))
        self.rows(items, ROWS)
        lines(DETAIL_Y, text)
        keys(("A", "OK" if m else "ASK AGAIN"), ("B", "STOP"))

    def draw_ready(self):
        if not self.data:
            lines(24, "Asking the CTF worker.", TEXT)
        else:
            rows = self.data["rows"]
            self.sel = min(self.sel, len(rows) - 1)
            self.rows([(r[0], "ok" if r[1] else "NO", FOCUS if r[1] else KEY) for r in rows], ROWS)
            name, ok, text = rows[self.sel]
            if name == "Settings" and not ok and self.info:
                text = self.info["why"]
            y = lines(DETAIL_Y, text, TEXT, 2)
            if not ok:
                lines(y, ADVICE.get(name, ""), SOFT, 5 - (y - DETAIL_Y) // LINE - 1)
        keys(("B", "STOP"), ("C", "BACK"))

    def draw_settings(self, on):
        if not self.data:
            lines(24, "Asking the CTF worker.", TEXT)
            keys(("C", "BACK"))
            return
        f = self.fields()
        self.sel = min(self.sel, len(f) - 1)
        dirty = self.data["dirty"]
        b.text(2, 14, "Changes are not saved yet" if dirty else "Fixed during a game" if on else "Saved", 1, KEY if dirty else SOFT)
        self.rows([(i[1], i[2], FOCUS) for i in f], ROWS)
        text = f[self.sel][3]
        if len(text) > len(USB) and text.endswith(USB) and len(fold(text, 9)) > DETAIL:
            text = text[:-len(USB)] + "USB only."
        lines(DETAIL_Y, text)
        keys(("A", "CHANGE"), ("B", "STOP" if on else "SAVE"), ("C", "BACK"))

    def draw_season(self):
        name = self.season()
        b.text(2, 18, name, 1, TEXT)
        b.fill(2 + self.sel * 6, 27, 5, 2, KEY)
        c = self.text[self.sel]
        b.text(2, 38, "end" if c == " " else c, 3, FOCUS)
        lines(DETAIL_Y, "UP and DOWN change the character, B goes to the next. A new name starts with no scores.")
        keys(("A", "SET"), ("B", "NEXT"), ("C", "BACK"))

    def draw_players(self):
        players = self.info["players"] if self.info else ()
        if not players:
            lines(24, "Nobody is playing.", TEXT)
            keys(("B", "STOP"), ("C", "BACK"))
            return
        self.rows([(p[1], str(p[2])) for p in players], ROWS)
        lines(DETAIL_Y, "A ends the session of one player, after a question.")
        keys(("A", "END"), ("B", "STOP"), ("C", "BACK"))

    def draw_scores(self):
        d = self.data
        if not d:
            lines(24, "Asking the CTF worker.", TEXT)
        elif not d["rows"]:
            lines(24, "No points in this season yet.", TEXT)
        else:
            b.text(2, 14, "%d-%d of %d" % (self.sel + 1, self.sel + len(d["rows"]), d["n"]), 1, SOFT)
            y = BODY_Y + 2
            for rank, nick, points in d["rows"]:
                b.text(2, y, "%2d" % rank, 1, KEY)
                b.text(20, y, nick, 1, TEXT)
                right(y, str(points), FOCUS)
                y += 12
            if d["n"] > PAGE:
                lines(DETAIL_Y + 16, "UP and DOWN turn the page.")
        keys(("B", "STOP"), ("C", "BACK"))

    def draw_invite(self):
        d = self.data
        if d:
            text = d["line"]
            if d["qr"] and self.state() == "off":
                lines(DETAIL_Y, text, KEY)
                text = d["qr"][8:]
            lines(24, text, TEXT)
        else:
            lines(24, "Asking the CTF worker.", TEXT)
        if d and d["qr"]:
            keys(("A", "CODE"), ("B", "STOP"), ("C", "BACK"))
        else:
            keys(("B", "STOP"), ("C", "BACK"))

    def draw_code(self, on):
        """The code, with the buttons beside it. False if there is none."""
        try:
            import cqr
        except ImportError:
            return False
        b.fill(0, 0, b.WIDTH, b.HEIGHT, CANVAS)
        if not cqr.draw(b, self.data["qr"]):
            return False
        b.text(123, 8, "SCAN" if on else "NOT", 1, KEY)
        b.text(123, 18, "TO" if on else "ACTIVE", 1, KEY)
        b.text(123, 28, "PLAY" if on else "YET", 1, KEY)
        b.text(123, 68, "A TEXT", 1, TEXT)
        b.text(123, 88, "B STOP", 1, DANGER)
        b.text(123, 108, "C BACK", 1, TEXT)
        return True

    def draw_stopped(self):
        e = self.ended
        y = 16
        for name, label, yes in (("sessions", "Sessions", "ended"), ("listeners", "Listeners", "closed"),
                                 ("radio", "Hotspot radio", "off")):
            ok = e is not None and e[name] is True
            row(y, label, yes if ok else "..." if self.doing else "NOT VERIFIED", False, FOCUS if ok else KEY)
            y += ROW
        late = not self.gone and not self.doing and past(self.due)
        row(y, "Worker", "ended" if self.gone else "STILL RUNS" if late else "...", False, FOCUS if self.gone else KEY)
        if self.doing:
            keys()
        elif self.clean():
            lines(DETAIL_Y - 12, "Stopped.", FOCUS)
            lines(DETAIL_Y, "To play again: " + START_AGAIN)
            keys(("A", "OK"))
        elif self.ended is None or late or self.gone:
            if e is not None and "why" in e:
                lines(DETAIL_Y - 16, e["why"], KEY, 2)
            band(BY_HAND, False)
            keys(("A", "TRY AGAIN"), ("C", "BACK"))
        else:
            keys()


APP = None


def step(what, *args):
    """Runs one callback. Without memory the state may be half changed, so
    the next event starts from the first screen."""
    try:
        if what is not None:
            what(*args)
        APP.drain()
    except Exception as e:  # noqa: BLE001
        if not no_memory(e):
            raise
        APP.stale = True


def on_reply(ctx, rid, status, value):
    step(APP.replied, rid, status, value)


def tick(ctx, handle):
    step(None)


def start(ctx):
    global APP
    APP = App()
    z.after(TICK_MS, tick, TICK_MS)
    step(None)


def on_event(ctx, kind, arg):
    if kind == EV_BUTTONS and arg:
        step(APP.press, arg)
    elif kind == EV_RESUMED:
        APP.back = True
        step(None)
    else:
        step(None)

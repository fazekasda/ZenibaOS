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
# A and UP act only on a screen that has been on the panel before the press,
# so two quick presses never answer a question nobody has read.
#
# B is Stop CTF on every screen of a running game.
#
# The ticket is never drawn, printed or kept outside a request. The hotspot's
# key is in the data of the join screen only and goes with that screen.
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
RADIO_MS = 45000  # a start of the hotspot, which has up to 30 seconds of tries
AGAIN_MS = 1000  # after "busy"
TRIES = 10
CONFIRM_MS = 30000  # an open question goes away
GONE_MS = 3000  # for the worker's exit after its reply to stop

COLS, LINE, ROW = 26, 8, 10
ROWS, BODY_Y, DETAIL_Y = 5, 22, 74
DETAIL = 4  # lines
PAGE = 5  # of the board
FULL = 7  # what the first event out of a full queue leaves (docs/citizen-app.md)
SEASON_MAX = 24
POINTS = (0, 5, 10, 15, 20, 30, 40, 50, 75, 100)  # what A goes through, 0 for off

HOME, SETTINGS, SCORES, JOIN, ASK, STOPPED, LOST = range(7)
TITLES = ("CTF", "SETTINGS", "SCORES", "JOIN", "", "STOP CTF", "CTF CONTROLS")
QUESTIONS = {"stop": "STOP CTF?", "start": "START THE HOTSPOT?", "end": "END SESSION?", "reset": "RESET SEASON?"}

NO_ANSWER = "The worker does not answer. It is asked again. If this stays: B STOP, or WK in Processes."
BUSY = "The worker is busy. It is asked again."
DENIED = "The firmware does not know Controls yet. It is asked again."
BUSY_LONG = "The worker is still busy. Nothing was changed. Try again later."
LATE = "No answer in time. It may still be done. This is the state now."
HELD = "HOME came before the answer. This is the state now."
SHORT = "Memory ran out. Look at the state before you go on."
START_AGAIN = "Press HOME. In the launcher, press B on CTF Controls, then A."
# Processes opens with this app selected (FG). The worker is the other row.
BY_HAND = "Not verified. Press HOME. In Processes, select WK and press B. Or switch the badge off."
SWITCH_OFF = "Not verified, and the worker has ended. Switch the badge off to be sure."
USB = "Changed over USB only, in settings.json."
NEEDS_SITE = "Phone mode needs a real site address in settings.json, over USB."
CHANGES = "The settings have changes. Save or undo them first."
DOING = {"start": "Starting. This can take 15 seconds.", "save": "Saving. This can take 15 seconds.",
         "reset": "Resetting. This can take 15 seconds.", "stop": "Stopping."}
# What the worker says in "why" about its hotspot (docs/ctf-worker.md).
STARTING, WENT_DOWN, STILL_UP = "starting the hotspot", "the hotspot went down", "the radio did not go down"
TURN_ON = "Starting the hotspot. This can take 30 seconds."
BRING_BACK = "B STOP, then start again to bring it back."
REFUSED = {
    "start": {"dirty": CHANGES,
              "radio": "This mode cannot be played now. The row Mode says why.",
              "season": "This season has scores with other points. Take the next season or reset this one.",
              "store": "The scores cannot be read. Try again. A reset deletes damaged scores.",
              "full": "The badge has no room for scores."},
    "save": {"store": "Not saved, or not certain. The file was read again. Look at the settings.",
             "full": "Not saved: the badge has no room. The changes are still here."},
    "reset": {"dirty": CHANGES,
              "store": "The reset failed or is not certain. Try again.",
              "args": "The season has changed. Nothing was reset."},
    "end": {"sid": "This session had ended already."},
    "open": {"radio": "The hotspot went down. " + BRING_BACK},
    "set": {"args": "The worker refused this value. Nothing was changed."},
}
# What to do about a row of "ready" that is not fine.
ADVICE = {
    "Settings": "Correct it over USB.",
    "Changes": "Save or undo them in Settings.",
    "Scores": "Take the next season in Settings, or reset this one.",
    "Mode": "Choose another mode in Settings.",
    "Radio": "B STOP, or switch the badge off.",
    "Rounds": "Turn on lease, cache or route in Settings.",
}
WHY = {
    STARTING: "This can take 30 seconds. B STOP ends it.",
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


def no_start(err, why):
    """Why a start failed: the worker's code, or None if only its reason is
    known, and the reason."""
    if not why or err == "store" and why == "cannot read the scores":
        return REFUSED["start"].get(err, "")
    if why == STILL_UP:
        return "The radio did not go down after the start. B STOP, or switch the badge off."
    return "The hotspot did not start: %s. Try again." % why


def next_season(name):
    """The name with the number at its end one higher: hamburg-1, hamburg-2."""
    i = len(name)
    while i and name[i - 1] in "0123456789":
        i -= 1
    number = str(int(name[i:]) + 1)[-SEASON_MAX:] if i < len(name) else "2" if name[-1] == "-" else "-2"
    return name[:min(i, SEASON_MAX - len(number))] + number


def wifi(ssid, key):
    """The text of a Wi-Fi QR code. A backslash goes before the characters
    that have a meaning in it."""
    def escape(s):
        return "".join(["\\" + c if c in "\;,:\"" else c for c in s])

    return "WIFI:T:WPA;S:%s;P:%s;;" % (escape(ssid), escape(key))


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


def frame(title, note, rail):
    plain = rail == PANEL
    b.fill(0, 0, b.WIDTH, b.HEIGHT, CANVAS)
    b.fill(0, 0, b.WIDTH, 11, rail)
    b.text(2, 2, title, 1, TEXT if plain else CANVAS)
    right(2, note, KEY if plain else CANVAS)
    b.fill(0, 11, b.WIDTH, 1, RULE if plain else rail)


def row(y, label, value, color, selected=False):
    ink = TEXT
    if selected:
        b.fill(0, y, b.WIDTH, 9, FOCUS)
        ink = color = CANVAS
    b.text(2, y + 1, (">" if selected else " ") + label, 1, ink)
    right(y + 1, value, color)


def lines(y, text, color=SOFT, rows=DETAIL):
    for s in fold(text, rows):
        b.text(2, y, s, 1, color)
        y += LINE


def big(y, s, color):
    """Up to 13 characters in double size, and longer ones in normal size."""
    b.text(2, y, s, 2 if len(s) <= 13 else 1, color)


def band(text, good):
    out = fold(text, DETAIL)
    b.fill(0, DETAIL_Y - 2, b.WIDTH, 109 - DETAIL_Y + 2, CANVAS)
    b.fill(0, DETAIL_Y - 2, b.WIDTH, len(out) * LINE + 2, PANEL if good else DANGER)
    y = DETAIL_Y - 1
    for s in out:
        b.text(2, y, s, 1, TEXT if good else CANVAS)
        y += LINE


def keys(*items):
    b.fill(0, 109, b.WIDTH, 11, PANEL)
    x = 2
    for cap, action in items:
        w = len(cap) * 6 + 3
        b.fill(x, 110, w, 9, DANGER if action.startswith("STOP") else KEY)
        b.text(x + 2, 111, cap, 1, CANVAS)
        b.text(x + w + 3, 111, action, 1, TEXT)
        x += w + 9 + 6 * len(action)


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
        self.site = None  # its site address, for Settings and a phone game
        self.ended = None  # the reply to stop
        self.gone = False  # the worker's service is gone after it
        self.late = False  # it should be
        self.died = False  # the worker was there before
        self.unsure = False  # a stop was cut off before its result was clean
        self.failed = ""  # the code of a start whose reason is not known yet
        self.pending = False  # a hotspot start whose end nobody has said yet
        # The screen.
        self.screen = HOME
        self.sel = self.top = 0
        self.shown = _ticks()  # when it was opened
        self.fresh = True  # to be drawn
        self.seen = False  # it is on the panel
        self.msg, self.good = "", False
        self.kind = ""  # of the question
        self.about = None  # the session [sid, nick, points] or the season it is about
        self.presses = 0  # of a reset

    # ---- requests ----

    def drop(self):
        """Forgets the request that is under way. The worker may still do it."""
        if self.rid:
            ipc.cancel(self.rid)
        self.rid = 0
        self.have = False
        self.value = self.what = self.again = None
        if self.doing == TURN_ON:  # after HOME, or behind the question of B
            self.pending = [self.info and self.info["rev"]]  # before the start
        self.doing = ""

    def send(self, verb, what, ms=READ_MS):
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
        self.admin(verb, *args, ms=ms)
        self.doing = DOING.get(verb, "One moment.")
        self.fresh = True

    def replied(self, rid, status, value):
        if rid == self.rid:
            self.rid = 0
            self.status, self.value, self.have = status, value, True

    def answer(self):
        """Handles the answer to the one request."""
        verb, status, v, doing = self.verb, self.status, self.value, self.doing
        self.have, self.value = False, None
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
            # What the worker verified. Without its reply nothing is.
            self.fresh = True
            self.ended = v if status == ipc.OK and not err else None
            self.due = after(GONE_MS)
            self.leaving()
        elif status == ipc.MISSING or status == ipc.PEER_GONE:
            self.token = None
            self.died = self.info is not None or status == ipc.PEER_GONE
            self.show(LOST)
        elif doing:
            if status != ipc.OK:
                self.info = None
                self.show(HOME)
                self.say(LATE)
            elif err:
                self.refused(verb, err)
            else:
                self.done(verb, v)
        elif status != ipc.OK:
            self.info = None
            if self.kind != "stop":
                self.show(HOME)
            self.due = _ticks()
            self.say(NO_ANSWER)
        elif err:
            self.due = after(POLL_MS)
            self.rev = None  # load it again
            if err not in ("state", "radio") and not (self.screen == JOIN and self.data):  # the code stays
                self.say(DENIED if err == "denied" else BUSY)
        else:
            self.due = after(POLL_MS)
            if self.msg in (BUSY, NO_ANSWER, DENIED):
                self.msg, self.fresh = "", True
            if verb == "hello":
                self.heard(v)
            else:
                if verb == "board":
                    v["at"] = self.sel
                elif verb == "site":
                    v = v["site"]
                # The rows of the first screen can move, and a question has
                # said nothing before its data is drawn.
                self.seen = self.seen and self.screen != HOME and self.data is not None
                if verb == "site":
                    self.site = v
                else:
                    self.data = v
                self.fresh = True
                if verb == "get" and self.screen == SETTINGS:
                    self.admin("site")

    def heard(self, v):
        """The answer to hello."""
        old, self.info = self.info, v
        state = v["state"]
        if state == "off":
            self.unsure = False  # a new worker: none goes back to off
        if state not in ("off", "on", "invalid"):
            self.due = after(2 * TICK_MS)  # it passes in a moment
        if old is not None and old["state"] != state and self.kind != "stop":
            self.show(HOME)
        if old is None or old["state"] != state or old["why"] != v["why"]:
            self.fresh = True
            self.rev = None
        if v["why"] == STARTING:
            self.pending = True
        elif (self.failed or self.pending) and self.screen != ASK:  # a question shows no message
            # The same rev as before the start: the worker never took it.
            text = "" if self.pending == [v["rev"]] and not self.failed else no_start(self.failed, v["why"])
            self.failed, self.pending = "", False
            if state == "off" and self.screen == HOME and text:
                self.say(text)
        if self.screen == JOIN and self.down():
            self.data = None  # the key of a network that is gone
            return
        if v["rev"] == self.rev:
            return
        self.rev = v["rev"]
        self.fresh = True
        s = self.screen
        if s == SCORES:
            self.send("board", ["board", self.sel])
        elif s == JOIN and self.data is None:
            self.admin("key")
        elif s == SETTINGS or s == ASK and self.kind == "start" or s == HOME and state == "on" and v["mode"] == "hotspot":
            self.admin("get")
        elif s == HOME and state == "on" and v["mode"] == "phone":
            self.admin("site")
        elif s == HOME and state in ("off", "invalid"):
            self.admin("ready")

    def done(self, verb, v):
        """The worker did what the wearer asked for."""
        if verb == "start":
            self.info["state"] = v["state"]
            if self.info["mode"] == "hotspot":
                self.show(JOIN)
            elif self.info["mode"] == "phone":
                self.show(HOME)
                self.say("The game is on. Citizen on this badge shows the invitation.", True)
            else:
                self.show(HOME)
                self.say("The game is on. Players join in Citizen on this badge.", True)
        elif verb == "save":
            self.say("Saved.", True)
        elif verb == "revert":
            self.say("The changes are gone.", True)
        elif verb == "reset":
            self.show(HOME)
            self.say("Season %s has no scores now." % self.about, True)
        elif verb == "end":
            self.show(HOME)
            self.say("The session has ended. The points stay.", True)
        elif verb == "open":
            self.say("New players can join." if v["open"] else "No new players. Running sessions go on.", True)
        elif verb == "accept":
            self.say("Visitors can send messages." if v["accept"] else "Messages are paused until you turn them on.", True)

    def refused(self, verb, err):
        if self.screen != SETTINGS:
            self.show(HOME)
        if verb == "start" and err == "radio" and self.info and self.info["mode"] == "phone":
            return self.say(NEEDS_SITE)  # the site is a placeholder
        if verb == "start" and err in ("radio", "store"):
            self.failed = err  # the next hello has the reason
            self.say("The game did not start.")
            return
        self.say(REFUSED.get(verb, {}).get(err) or {
            "busy": BUSY_LONG, "denied": "The firmware does not know Controls yet. Try again.",
            "state": "The state has changed. Nothing was done."}.get(err, "Refused: %s." % err))

    # ---- stop ----

    def stop(self):
        self.ended = None
        self.unsure = False
        self.gone = self.late = False
        self.show(STOPPED)
        self.pending = False  # Stop ends it, and the next worker did not try
        self.do("stop")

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
        if self.have:  # it was refused at once
            self.answer()
        self.clock()
        self.paint()

    def anew(self):
        """After a hold, lost events or a lack of memory: no question and no
        request goes on, and nothing that was shown is kept."""
        text = SHORT if self.stale else HELD if self.doing else ""
        if self.screen == STOPPED and not self.clean():
            self.unsure = True
        self.drop()
        self.token = self.info = None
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
                if past(self.due) and not self.gone and not self.late:
                    self.late = self.fresh = True
            return
        if self.screen == ASK and past(time.ticks_add(self.shown, CONFIRM_MS)):
            self.show(HOME)
        if past(self.due):
            self.due = after(POLL_MS)
            if self.screen == LOST:
                self.token = ipc.lookup("ctf")
                if self.token is None:
                    return
                self.info = None
                self.show(HOME)
            self.send("hello", ["hello"])

    # ---- screens ----

    def show(self, screen, kind=""):
        """Opens a screen and drops what the one before it waited for."""
        self.drop()
        self.screen, self.kind = screen, kind
        self.sel = self.top = 0
        self.data = self.site = self.rev = None
        self.msg = ""
        self.presses = 0
        self.seen = False
        self.fresh = True
        self.shown = self.due = _ticks()

    def say(self, text, good=False):
        self.msg, self.good, self.fresh = text, good, True

    def down(self):
        """Whether the game goes on without its network."""
        return self.state() == "on" and self.info["why"] == WENT_DOWN

    def state(self):
        return self.info["state"] if self.info else ""

    def items(self):
        """The rows of a list: what A does, label, value, its colour and an
        explanation."""
        v, d, state = self.info, self.data, self.state()
        if self.screen == SETTINGS:
            return self.fields() if d else ()
        if self.screen != HOME:
            return ()
        out = []
        if state == "on":
            hotspot = v["mode"] == "hotspot"
            if hotspot:
                out.append(("join", "Join screen", "GONE", KEY, "The hotspot went down. " + BRING_BACK) if self.down() else
                           ("join", "Join screen", "", SOFT, "The codes, the name and the key for a phone."))
            elif v["mode"] == "phone":
                out.append(("", "Invitation", "Citizen" if v["open"] else "paused", SOFT,
                            "In Citizen: B, Capture the flag, then INVITATION." if v["open"] else
                            "No new players, so Citizen shows no invitation."))
                out.append(("", "Site address", "", SOFT, self.site or "Asking the CTF worker."))
            out.append(("scores", "Scores", "", SOFT, "All players of this season, with ranks."))
            out.append(("open", "New players", "open" if v["open"] else "paused", FOCUS if v["open"] else KEY,
                        "A pauses or resumes. Running sessions go on."))
            if hotspot and d:
                out.append(("accept", "Messages", "on" if d["accept"] else "paused", FOCUS if d["accept"] else KEY,
                            "A pauses or resumes what visitors send, for this game."))
            for p in v["players"]:
                out.append((p, "End " + p[1], str(p[2]), SOFT, "A ends this session, after a question."))
        elif state == "off" and v["why"] == STARTING:
            pass  # HOME came during the start: only Stop is left
        elif state == "off" or state == "invalid":
            rows = d["rows"] if d else ()
            for name, ok, text in rows:
                if not ok:
                    if state == "invalid":
                        text = v["why"]
                    advice = "Try again in a moment." if text == "the radio is busy" else ADVICE.get(name, "")
                    out.append(("", name, "NO", KEY, NEEDS_SITE if text == "site is a placeholder" else text + ". " + advice))
            if state == "off":
                out.append(("settings", "Change settings", "", SOFT, "Mode, season, points and players."))
                out.append(("start", "Start game", v["mode"], SOFT, "Nothing starts by itself."))
                out.append(("reset", "Reset season", "", SOFT, "Deletes the scores of this season, after a question."))
            for name, ok, text in rows:
                if ok:
                    out.append(("", name, "ok", FOCUS, text))
        return out

    def fields(self):
        d = self.data
        fixed = "A changes the points. At least one stays on."
        out = [("mode", "Mode", d["mode"], FOCUS, "hotspot: phones join the badge. phone: a web site. offline: only here."),
               ("season", "Season", d["season"] if len(d["season"]) < 18 else "", FOCUS, d["season"] + ". A takes the next one. It starts without scores."),
               ("players", "Players at once", str(d["players"]), FOCUS, "1 or 2 sessions at a time."),
               ("accept", "Messages", "yes" if d["accept"] else "no", FOCUS, "Visitors can leave a message, in hotspot mode.")]
        for id, points in d["ch"]:
            out.append((id, id, "%d points" % points if points else "off", FOCUS, fixed))
        if d["dirty"]:
            out.append(("revert", "Undo all changes", "", FOCUS, "Back to the saved settings."))
        out.append(("", "Hotspot name", "", FOCUS, d["ssid"] + " " + USB))
        out.append(("", "Channel", str(d["channel"]), FOCUS, USB))
        out.append(("", "Site address", "", FOCUS, self.site or "Asking the CTF worker."))
        return out

    def stops(self):
        """Whether B is Stop CTF here. It is on every screen of a running
        game. Settings and the questions about a start and a reset are left
        when a game starts."""
        s = self.screen
        if self.doing and self.verb == "start":
            return True  # the hotspot may be up before the answer comes
        return s in (HOME, SCORES, JOIN) or s == ASK and self.kind == "end"

    def key(self, mask):
        """One press. Two buttons at once mean nothing."""
        if mask not in (A, B, C, UP, DOWN):
            return
        s = self.screen
        if mask == B and self.stops():
            return self.show(ASK, "stop")
        if self.doing:
            return
        if self.msg:
            self.msg, self.fresh = "", True
        if s == ASK:
            self.reply(mask)
        elif mask == C:
            if s == STOPPED:
                self.leave()
            elif s != HOME and s != LOST:
                self.show(HOME)
        elif mask == UP or mask == DOWN:
            self.move(-1 if mask == UP else 1)
        elif not self.seen:
            pass
        elif mask == B:
            if s == SETTINGS and self.data:
                if self.data["dirty"]:
                    self.do("save", ms=FLASH_MS)
                else:
                    self.say("Nothing to save.", True)
        elif s == LOST:
            self.due = _ticks()
        elif s == STOPPED:
            if self.gone:
                self.leave()
            else:
                self.stop()
        elif s == JOIN:
            self.move(1)
        else:
            rows = self.items()
            if rows:
                self.choose(rows[min(self.sel, len(rows) - 1)][0])

    def reply(self, mask):
        """A press on a question. The button that opened it never answers it,
        so a second press by mistake does nothing."""
        k = self.kind
        yes = A if k == "stop" else UP
        if mask == yes:
            if not self.seen:
                return
            if k == "stop":
                self.stop()
            elif k == "end":
                self.do("end", self.about[0])
            elif k == "start":
                if self.data:
                    self.do("start", ms=RADIO_MS)
                    self.doing = TURN_ON
            else:
                self.presses += 1
                self.seen = False  # the next one counts once this one is drawn
                self.fresh = True
                if self.presses == 3:
                    self.do("reset", self.about, ms=FLASH_MS)
        elif mask == C or k == "reset":
            self.show(HOME)

    def move(self, step):
        self.fresh = True
        if self.screen == SCORES:
            at = self.sel + step * PAGE
            if self.data and 0 <= at < self.data["n"]:
                self.sel = at
                self.send("board", ["board", at])
        else:
            n = 3 if self.screen == JOIN else len(self.items())
            if n:
                self.sel = (self.sel + step) % n

    def choose(self, what):
        d = self.data
        if type(what) is list:
            self.show(ASK, "end")
            self.about = what
        elif what == "start":
            if self.info["mode"] == "hotspot":
                self.show(ASK, "start")
            else:  # offline and phone: the radio stays off, nothing to ask
                self.do("start", ms=FLASH_MS)
        elif what == "reset":
            self.about = self.info["season"]
            self.show(ASK, "reset")
        elif what == "open":
            self.do("open", not self.info["open"])
        elif what == "accept" and self.screen == HOME:
            self.do("accept", not d["accept"])
        elif what in ("settings", "scores", "join"):
            self.show({"settings": SETTINGS, "scores": SCORES, "join": JOIN}[what])
        elif not what:
            if self.screen == SETTINGS:
                self.say(USB, True)
        elif what == "revert":
            self.do("revert")
        elif what == "mode":
            self.do("set", what, {"hotspot": "phone", "phone": "offline"}.get(d["mode"], "hotspot"))
        elif what == "season":
            self.do("set", what, next_season(d["season"]))
        elif what == "players":
            self.do("set", what, 3 - d["players"])
        elif what == "accept":
            self.do("set", what, not d["accept"])
        else:  # a challenge
            on = [c for c in d["ch"] if c[1]]
            now = [c[1] for c in d["ch"] if c[0] == what][0]
            more = [p for p in POINTS if p > now]
            # The last one that is on cannot be turned off.
            self.do("set", what, more[0] if more else POINTS[1 if len(on) == 1 else 0])

    def leave(self):
        """From the result of a stop to what is there now."""
        self.token = self.info = None
        self.died = False
        self.show(LOST if self.gone else HOME)

    # ---- drawing ----

    def waits(self):
        """Whether the screen has nothing to show yet."""
        s = self.screen
        if self.info is None:
            return s == HOME
        if s == HOME:
            return self.data is None and (self.state() in ("off", "invalid") or self.state() == "on" and self.info["mode"] == "hotspot")
        return self.data is None and (s in (SETTINGS, SCORES, JOIN) or self.kind == "start")

    def paint(self):
        if not self.fresh or not b.ready():
            return
        if not self.msg and not self.doing and self.waits() and not past(time.ticks_add(self.shown, PATIENCE_MS)):
            return  # it is there in a moment
        try:
            self.draw()
            if b.present() == 0:
                self.fresh = False
                self.seen = True
        except Exception as e:  # noqa: BLE001
            # The panel is busy, or memory ran out. The next tick draws it.
            if not isinstance(e, OSError) and not no_memory(e):
                raise

    def draw(self):
        s, d, state = self.screen, self.data, self.state()
        if s == JOIN and d and self.sel < 2 and not self.msg and self.draw_code():
            return
        note = {"on": "GAME ON", "off": "NO GAME"}.get(state, "")
        title, rail = TITLES[s], PANEL
        if s == ASK:
            title, rail, note = QUESTIONS[self.kind], DANGER, ""
        elif s == STOPPED or s == LOST:
            note = ""
        elif s == SETTINGS and d:
            note = "%d/%d" % (self.sel + 1, len(self.items()))
        elif s == HOME and state and self.info["mode"]:
            note = self.info["mode"] + (", " + note if note else "")
        frame(title, note, rail)
        if s == STOPPED:
            self.draw_stopped()
        elif s == LOST:
            lines(16, "The CTF worker has ended. The stop was not verified." if self.unsure else
                  "The CTF worker has stopped. There is no game." if self.died else
                  "The CTF worker is not running. There is no game.", TEXT)
            lines(40, "To start it: " + START_AGAIN)
            if self.unsure:
                band(BY_HAND, False)
            keys(("A", "LOOK AGAIN"))
        elif s == ASK:
            self.draw_question()
        elif s == JOIN and self.down():
            lines(24, "The hotspot went down. Its key is no longer valid.", TEXT)
            lines(DETAIL_Y, BRING_BACK)
            keys(("B", "STOP"), ("C", "BACK"))
        elif self.info is None or d is None and s != HOME:
            lines(24, "Asking the CTF worker.", TEXT)
            keys(*((("B", "STOP"),) if s != SETTINGS else (("C", "BACK"),)))
        elif s == HOME:
            self.draw_home(state)
        elif s == SETTINGS:
            dirty = d["dirty"]
            b.text(2, 14, "Not saved yet" if dirty else "Saved", 1, KEY if dirty else SOFT)
            self.rows()
            keys(("A", "CHANGE"), ("B", "SAVE"), ("C", "BACK"))
        elif s == SCORES:
            self.draw_scores()
        else:
            self.draw_key()
        if self.doing:
            band(self.doing, True)
            keys(*((("B", "STOP"),) if self.stops() else ()))
        elif self.msg:
            band(self.msg, self.good)

    def rows(self):
        """The visible part of a list, and the text of the selected row."""
        items = self.items()
        self.sel = min(self.sel, len(items) - 1)
        self.top = max(0, min(max(self.top, self.sel - ROWS + 1), self.sel))
        y = BODY_Y
        for i in range(self.top, min(self.top + ROWS, len(items))):
            row(y, items[i][1], items[i][2], items[i][3], i == self.sel)
            y += ROW
        lines(DETAIL_Y, items[self.sel][4])

    def draw_home(self, state):
        v = self.info
        b.text(2, 14, v["season"] or "", 1, SOFT)
        if self.items():
            self.rows()
            keys(("A", "OK"), ("B", "STOP"))
        else:
            lines(24, v["why"] or state, KEY)
            lines(DETAIL_Y, WHY.get(v["why"], "One moment."))
            keys(("B", "STOP"))

    def draw_question(self):
        k, d = self.kind, self.data
        if k == "stop":
            other = self.info and self.info["mode"] in ("phone", "offline")  # unknown: it may be up
            lines(18, "Ends every session and the CTF worker." if other else
                  "Ends the hotspot, every session and the CTF worker.", TEXT)
            lines(44, "Saved scores stay. Nothing starts again by itself.")
            keys(("A", "STOP NOW"), ("C", "BACK"))
        elif k == "end":
            big(18, self.about[1], KEY)
            lines(42, "The points stay. The same name can join again.")
            keys(("UP", "END"), ("B", "STOP"), ("C", "BACK"))
        elif k == "reset":
            lines(15, "All scores of this season are deleted for good:", TEXT)
            big(36, self.about, KEY)
            for i in range(3):
                b.fill(2 + i * 16, 56, 12, 12, DANGER if i < self.presses else RULE)
            lines(DETAIL_Y, "Press UP three times. Any other button cancels.")
            keys(("UP", "RESET %d/3" % self.presses), ("C", "CANCEL"))
        else:
            if d:
                b.text(2, 15, "Wi-Fi name", 1, SOFT)
                lines(25, d["ssid"], KEY, 2)
                b.text(2, 45, "Channel %d" % d["channel"], 1, TEXT)
                lines(56, "Phones near you can see it. It has no internet. Follow the rules of the venue. "
                      "Stop CTF turns it off at once.", SOFT, 6)
                keys(("UP", "START"), ("C", "BACK"))
            else:
                lines(24, "Asking the CTF worker.", TEXT)
                keys(("C", "BACK"))

    def draw_scores(self):
        d = self.data
        if not d["rows"]:
            lines(24, "No points in this season yet.", TEXT)
        else:
            b.text(2, 14, "%d-%d of %d" % (d["at"] + 1, d["at"] + len(d["rows"]), d["n"]), 1, SOFT)
            y = BODY_Y + 2
            for rank, nick, points in d["rows"]:
                b.text(2, y, "%2d" % rank, 1, KEY)
                b.text(20, y, nick, 1, TEXT)
                right(y, str(points), FOCUS)
                y += 12
            if d["n"] > PAGE:
                lines(DETAIL_Y + 16, "UP and DOWN turn the page.")
        keys(("B", "STOP"), ("C", "BACK"))

    def draw_code(self):
        """One of the two codes, with the buttons beside it. False if there
        is none: the third page has it all as text."""
        try:
            import cqr
        except ImportError:
            return False
        d = self.data
        b.fill(0, 0, b.WIDTH, b.HEIGHT, CANVAS)
        if not cqr.draw(b, d["url"] if self.sel else wifi(d["ssid"], d["key"])):
            return False
        y = 4
        for s in ("2 OF 2", "OPEN", "THE", "PAGE") if self.sel else ("1 OF 2", "JOIN", "THE", "WI-FI"):
            b.text(123, y, s, 1, KEY)
            y += 10
        b.text(123, 68, "A NEXT", 1, TEXT)
        b.text(123, 88, "B STOP", 1, DANGER)
        b.text(123, 108, "C BACK", 1, TEXT)
        return True

    def draw_key(self):
        d = self.data
        b.text(2, 14, "Wi-Fi name", 1, SOFT)
        lines(23, d["ssid"], TEXT, 2)
        k = d["key"]
        b.text(2, 42, "Key, without a space", 1, SOFT)
        b.text(2, 52, k[:12], 2, KEY)
        b.text(2, 70, k[12:], 2, KEY)
        b.text(2, 90, "Then open", 1, SOFT)
        b.text(2, 99, d["url"], 1, TEXT)
        keys(("A", "NEXT"), ("B", "STOP"), ("C", "BACK"))

    def draw_stopped(self):
        e = self.ended
        y = 14
        for name, label, yes in (("sessions", "Sessions", "ended"), ("listeners", "Web page", "closed"),
                                 ("radio", "Hotspot", "off")):
            ok = e is not None and e[name] is True
            row(y, label, yes if ok else "..." if self.doing else "NOT VERIFIED", FOCUS if ok else KEY)
            y += ROW
        row(y, "Worker", "ended" if self.gone else "STILL RUNS" if self.late else "...", FOCUS if self.gone else KEY)
        if self.clean():
            lines(DETAIL_Y, "To play again: " + START_AGAIN)
            keys(("A", "OK"))
        elif not self.doing and (e is None or self.gone or self.late):
            if e is not None and "why" in e:
                lines(56, e["why"], KEY, 2)
            band(SWITCH_OFF if self.gone else BY_HAND, False)
            keys(("A", "OK" if self.gone else "TRY AGAIN"), ("C", "BACK"))
        else:
            keys()


APP = None


def failed(e):
    """After an exception in a callback. Without memory the state may be half
    changed, so the next event starts from the first screen."""
    if not no_memory(e):
        raise e
    APP.stale = True


# The three callbacks. Everything that allocates is inside a try.


def on_reply(ctx, rid, status, value):
    try:
        APP.replied(rid, status, value)
        APP.drain()
    except Exception as e:  # noqa: BLE001
        failed(e)


def tick(ctx, handle):
    try:
        APP.drain()
    except Exception as e:  # noqa: BLE001
        failed(e)


def on_event(ctx, kind, arg):
    try:
        if kind == EV_BUTTONS and arg:
            APP.press(arg)
        elif kind == EV_RESUMED:
            APP.back = True
        APP.drain()
    except Exception as e:  # noqa: BLE001
        failed(e)


def start(ctx):
    global APP
    APP = App()
    z.after(TICK_MS, tick, TICK_MS)
    tick(ctx, 0)

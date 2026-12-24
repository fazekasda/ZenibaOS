# SPDX-License-Identifier: Apache-2.0
#
# The player's side of the CTF, opened from Citizen's Games menu
# (docs/ctf-citizen.md). It is a client of the service "ctf", which the worker
# of the package ctf provides, and only asks: it never starts, stops or
# administers the game.
#
# Offline, two players take turns on the badge. In a phone game they do too,
# and may solve a round on a phone: the view shows its address and takes the
# six buttons that the phone shows. In a hotspot game they play in the browsers
# of their phones, so the view has only the leaderboard and the invitation.
#
# main.py owns the buttons, the timer and present(). It calls open(), press(),
# tick() and answer(), then looks at `left` and `fresh`, and it calls draw().
# It never calls while more events are queued, so a request can be cancelled
# here at any time and its reply never arrives afterwards.
#
# One request is outstanding at a time. `due` is the one moment at which the
# view wants tick(): main.py sets its timer to that or to the idle time.
#
# If memory runs out in one of the calls, main.py calls fail(), which needs
# none.
import zeniba_ipc as ipc

A, B, UP, DOWN = 0x10, 0x08, 0x02, 0x01

# As in main.py.
DARK, LIGHT, GREEN, AMBER = 0x0080, 0xDF7A, 0x75A9, 0xFDC7

COLS = 26  # characters from x = 4
LINES = 8  # of a page of text

IDLE_MS = 180000  # reading, typing a name and solving on a phone take a while
ASK_MS = 4000
ANSWER_MS = 15000  # the reply to an answer waits for flash
SLOW_MS = 300  # until a request shows that it is waiting
AGAIN_MS = 1000  # after "busy"
TRIES = 5
POLL_MS = 5000  # the board, the invitation and a phone round, while they are shown
ENTRY_MS = 15000  # without a press, the code from a phone is given up
DEAF_MS = 1500  # no press counts after a phone view was taken away

# Screens.
(ASKING, MENU, NOTICE, NAMES, KEYS, ROUNDS, ROUND, CARDS, PICKS, CHECK, QR, BOARD, TEXT, MESSAGE,
 COUNT, SCAN, ENTER, ENTERED) = range(18)
LISTS = (MENU, NAMES, ROUNDS, ROUND)

PHONE = (SCAN, ENTER, ENTERED)  # of a round that is solved on a phone
SOLVING = ("pick", "code")  # the requests that send an answer
KEY = {UP: "U", DOWN: "D", A: "A", B: "B"}  # as a code is written

# What `due` is for.
SLOW, AGAIN, POLL, LOOK, SECOND = range(5)

# What a button or a row does.
(LEAVE, OPEN, SEND, GO_ON, NEW, JOIN, WRITE, SCORES, INVITE, LIST, PLAY, BACK, READ, ANSWER, HINT,
 LESSON, PHOTO, CODE, LAPTOP) = range(19)

# The address of the badge's page in its own Wi-Fi (docs/ctf-web.md).
ON_LAPTOP = "PLAY IT ON A LAPTOP IN THE BADGE'S WI-FI. THE PAGE IS AT 192.168.4.1"

TITLES = {
    "lease": "LEASE LOST",
    "cache": "YESTERDAY'S ADDRESS",
    "route": "WRONG PLATFORM",
    "relay": "RELAY DESK",
    "ranges": "PARTIAL DELIVERY",
    "zones": "SPLIT JURISDICTION",
}

# Pseudonyms: a word of each and a number, at most 16 characters.
FIRST = ("AMBER", "BRISK", "COBALT", "DUSTY", "EAGER", "FUZZY", "HUMBLE", "TEAL")
SECOND_WORD = ("BADGER", "COMET", "DINGO", "FERRET", "GECKO", "HERON", "LYNX", "OTTER")
NICK_MAX = 16

# The keyboard: ten columns and four rows a sheet, then a row of three keys.
SHEETS = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ-_. 0123456789",
    "abcdefghijklmnopqrstuvwxyz-_. 0123456789",
    "!\"#$%&'()*+,/:;<=>?@[\\]^`{|}~ 0123456789",
)
SHEET_KEYS = ("abc", "#+=", "ABC")  # the sheet that comes next

NO_MEMORY = ("THE BADGE HAS NO MEMORY", "FREE JUST NOW.")


def wrap(text):
    """The lines of a text. A word that is longer than a line is split."""
    out = []
    line = ""
    for word in text.split(" "):
        while len(word) > COLS:
            if line:
                out.append(line)
                line = ""
            out.append(word[:COLS])
            word = word[COLS:]
        if line and len(line) + 1 + len(word) > COLS:
            out.append(line)
            line = word
        else:
            line = line + " " + word if line else word
    if line:
        out.append(line)
    return out


class View:
    IDLE_MS = IDLE_MS
    raw = False  # C hides, as everywhere
    pending = None  # no call for main.py to make

    def __init__(self, time, reply):
        self.time = time
        self.reply = reply  # the callback of every request
        self.left = False  # the wearer has gone back to the Games menu
        self.fresh = False  # there is something new to draw
        self.screen = ASKING
        self.token = None  # of the worker's registration
        # The request.
        self.rid = 0
        self.value = self.then = None
        self.ms = 0
        self.tries = 0
        self.quiet = False  # nobody waits for it: a look for changes
        self.waiting = False  # somebody does
        self.slow = False  # and is told so
        self.got = self.status = 0
        self.data = None
        self.due = None
        self.job = SLOW
        self.looks = 0
        # The message screen.
        self.title = ""
        self.lines = ()
        self.flag = ""
        self.a = self.b = LEAVE
        self.a_text = self.b_text = ""
        self.until = 0  # another answer is allowed
        self.give_up = 0  # a code that is not finished
        self.deaf = None  # until then a press does nothing
        self.up = BACK  # A on a page of text
        self.forget()

    def forget(self):
        """Everything that belongs to one run of the worker."""
        self.rev = None
        self.season = ""
        self.link = self.line = ""  # the invitation
        self.plain = False
        self.rows = ()  # (action, argument, left text, right text, color, help)
        self.at = 0
        self.nick = ""
        self.sid = 0
        self.reset()
        self.scores = ()
        self.total = self.offset = 0
        self.text = ""  # the nickname being typed
        self.row = self.col = self.sheet = 0
        self.value = self.data = None  # an answer or a code of the old run

    def reset(self):
        """Everything that belongs to one round of one player."""
        self.id = None
        self.url = self.code = ""  # the round's address and the phone's answer
        self.done = False
        self.page = self.pages = 0
        self.prompt = ""
        self.labels = ()
        self.cur = 0
        self.answers = []  # (number, prompt, label) of each pick so far

    def mail(self):
        """A notice of the mailbox that was queued. Not for this view."""

    def close(self):
        """The view is left. A late reply reaches nobody."""
        self.drop()
        self.forget()

    # ---- the request ----

    def now(self):
        return self.time.ticks_ms()

    def wake(self, job, ms):
        self.due = self.time.ticks_add(self.now(), ms)
        self.job = job

    def drop(self):
        if self.rid:
            ipc.cancel(self.rid)
            self.rid = 0
        self.due = None
        self.waiting = False
        self.slow = False

    def ask(self, value, then, ms=ASK_MS, quiet=False):
        self.drop()
        self.value, self.then, self.ms, self.quiet = value, then, ms, quiet
        self.again()

    def again(self):
        """Sends the last request once more."""
        self.tries = 0
        self.waiting = not self.quiet
        self.send()

    def send(self):
        rid = ipc.request(self.token, self.value, self.reply, self.ms)
        if rid == ipc.MISSING:
            self.gone()
        elif rid < 0:
            self.later()
        else:
            self.rid = rid
            if self.waiting and not self.slow:
                self.wake(SLOW, SLOW_MS)

    def later(self):
        """Nothing has happened to the request. It goes out again soon."""
        self.tries += 1
        if self.tries > TRIES:
            self.drop()
            if self.quiet and self.screen in PHONE:
                self.watch()  # the next look may work
            elif self.value[0] in SOLVING:
                self.say("STILL SAVING", "THE BADGE IS NOT DONE WITH THIS ANSWER. NO POINTS YET. SEND IT AGAIN SOON.",
                         BACK, "ROUND", SEND, "SEND")
            else:
                self.trouble("CTF IS BUSY", "TRY AGAIN IN A MOMENT.")
            return
        if self.waiting and not self.slow:
            self.slow = self.fresh = True
        self.wake(AGAIN, AGAIN_MS)

    def hold(self, rid, status, data):
        """The callback of a request. Nothing happens before answer()."""
        self.got, self.status, self.data = rid, status, data

    def answer(self):
        if not self.rid or self.got != self.rid:
            return  # of a request that nobody waits for any more
        self.rid = 0
        self.due = None
        status, data, self.data = self.status, self.data, None
        if status == ipc.TIMEOUT:
            self.silent()
        elif status != ipc.OK:
            self.gone()
        elif data.get("err") == "busy":
            self.later()
        else:
            self.fresh = self.fresh or self.slow
            self.waiting = self.slow = False
            if "err" in data:
                self.refused(data["err"], data)
            else:
                self.then(data)

    def tick(self):
        if self.due is None or self.time.ticks_diff(self.due, self.now()) > 0:
            return
        self.due = None
        job = self.job
        if job == SLOW:
            self.slow = self.fresh = True
        elif job == AGAIN:
            self.send()
        elif job == LOOK:
            self.ask(["hello"], self.hello, quiet=True)
        elif job == SECOND:
            self.count()
        elif self.screen == ENTER and self.time.ticks_diff(self.give_up, self.now()) <= 0:
            self.scan()
        elif self.screen in PHONE:
            self.ask(["hello"], self.watched, quiet=True)
        elif self.screen == BOARD:
            self.ask(["hello"], self.compare, quiet=True)
        else:
            self.ask(["invite"], self.invited, quiet=True)

    # ---- what can go wrong ----

    def fail(self):
        """Memory ran out somewhere above. This needs none, so there is no
        assignment of several values, which can make a tuple."""
        self.drop()
        self.title = "NO MEMORY"
        self.lines = NO_MEMORY
        self.flag = ""
        self.a = LEAVE
        self.a_text = "BACK"
        self.b = OPEN
        self.b_text = "AGAIN"
        self.screen = MESSAGE
        self.fresh = True

    def say(self, title, text, a, a_text, b, b_text, flag=""):
        self.lines = wrap(text)
        self.title, self.flag = title, flag
        self.a, self.a_text, self.b, self.b_text = a, a_text, b, b_text
        self.show(MESSAGE)

    def trouble(self, title, text):
        """A request that came to nothing and can be sent again."""
        if self.value[0] == "hello":
            self.say(title, text, LEAVE, "BACK", OPEN, "AGAIN")
        else:
            self.say(title, text, OPEN, "MENU", SEND, "AGAIN")

    def gone(self):
        """The worker has stopped, or there is none."""
        ran = self.token is not None
        if self.screen in PHONE:
            self.taken()
        self.drop()
        self.forget()
        self.token = None
        self.say("CTF STOPPED" if ran else "NO CTF RUNS",
                 ("THE GAME HAS ENDED. SAVED POINTS STAY. " if ran else "") +
                 "THE WEARER CAN START THE CTF IN THE LAUNCHER: B ON CTF CONTROLS.", LEAVE, "BACK", OPEN, "AGAIN")

    def silent(self):
        self.drop()
        op = self.value[0]
        if self.quiet and self.screen in PHONE:
            self.watch()  # the next look may work
        elif op in SOLVING:
            self.say("NO REPLY YET", "THE ANSWER MAY HAVE ARRIVED. SEND IT AGAIN: A ROUND COUNTS ONLY ONCE.",
                     BACK, "ROUND", SEND, "SEND")
        elif op == "join":
            self.say("NO REPLY YET", "LOOK AT THE MENU. IF YOUR NAME IS THERE, GO ON WITH IT.",
                     OPEN, "MENU", OPEN, "MENU")
        else:
            self.trouble("NO REPLY", "THE CTF DID NOT ANSWER IN TIME.")

    def refused(self, err, data):
        op = self.value[0]
        solving = op in SOLVING
        if err == "wait":
            self.until = self.time.ticks_add(self.now(), data["ms"])
            self.show(COUNT)
            self.count()
        elif err == "store" and solving:
            self.say("NO POINTS YET", "THE ANSWER IS RIGHT, BUT THE BADGE COULD NOT SAVE IT. SEND IT AGAIN SOON.",
                     BACK, "ROUND", SEND, "SEND")
        elif err == "full" and solving:
            self.say("NO POINTS YET", "THE ANSWER IS RIGHT, BUT THE SCORE LIST IS FULL. TELL THE WEARER.",
                     BACK, "ROUND", SEND, "SEND")
        elif err == "full":
            self.say("NO FREE PLACE", "THE GAME HAS ALL ITS PLAYERS. THE WEARER CAN END A SESSION IN CTF CONTROLS.",
                     OPEN, "MENU", OPEN, "MENU")
        elif err == "taken":
            self.say("NAME IN USE", "SOMEBODY PLAYS WITH THIS NAME NOW. IF IT IS YOURS, GO ON WITH IT IN THE MENU.",
                     NEW, "NAMES", OPEN, "MENU")
        elif err == "nick":
            self.say("NOT A NAME", "A NICKNAME HAS 1 TO 16 CHARACTERS.", NEW, "NAMES", OPEN, "MENU")
        elif err == "state" and op == "join":
            self.say("NO JOINING", "NO NEW PLAYERS CAN JOIN JUST NOW.", OPEN, "MENU", OPEN, "MENU")
        elif err == "state":  # the game has ended: hello says what now
            self.open()
        elif err == "sid":
            self.forget()
            self.say("SESSION ENDED", "THE WEARER HAS ENDED THIS SESSION. SAVED POINTS STAY.",
                     OPEN, "MENU", OPEN, "MENU")
        elif err == "off":
            self.say("ROUND IS OFF", "THIS ROUND CANNOT BE PLAYED NOW.", LIST, "LIST", LIST, "LIST")
        else:
            self.say("REFUSED", "THE CTF REFUSED THIS WITH: " + str(err), OPEN, "MENU", OPEN, "MENU")

    # ---- the way through the screens ----

    def show(self, screen):
        self.screen = screen
        self.fresh = True

    def show_rows(self, screen, rows, at=0):
        self.rows = rows
        self.at = at
        self.show(screen)

    def open(self):
        self.looks = 0
        token = ipc.lookup("ctf")
        if token is None or token != self.token:
            self.forget()
            self.screen = ASKING
        if token is None:
            self.gone()
            return
        self.token = token
        self.ask(["hello"], self.hello)

    def hello(self, r):
        self.forget()
        if r["v"] != 1:
            self.say("NEW VERSION", "THIS CTF NEEDS ANOTHER VERSION OF THE BADGE APP.", LEAVE, "BACK", OPEN, "AGAIN")
            return
        state, why = r["state"], r["why"]
        self.rev = r["rev"]
        if state == "on":
            self.season = r["season"]
            rows = []
            about = "THE ADDRESS OF THE GAME"
            if r["mode"] == "hotspot":
                about = "THE GAME'S ADDRESS. THE WI-FI KEY IS IN CONTROLS."
            else:
                for sid, nick, points in r["players"]:
                    rows.append((GO_ON, (sid, nick), nick, "%d P" % points, GREEN, "GO ON AS THIS PLAYER"))
                if r["open"]:
                    rows.append((NEW, None, "NEW PLAYER", "", LIGHT, "JOIN THE GAME WITH A NICKNAME"))
            if not r["open"]:
                about = "NO NEW PLAYERS CAN JOIN JUST NOW"
            rows.append((SCORES, None, "LEADERBOARD", "", LIGHT, "THE POINTS OF ALL PLAYERS"))
            rows.append((INVITE, None, "INVITATION", "", LIGHT, about))
            if r["mode"] == "hotspot" and r.get("live"):
                rows.append((LAPTOP, None, "EXPERT ROUNDS", "", LIGHT, "THESE ARE PLAYED ON A LAPTOP"))
            self.show_rows(MENU, rows)
        elif state == "invalid":
            self.say("SETTINGS", "THE CTF CANNOT USE ITS SETTINGS FILE: " + why, LEAVE, "BACK", OPEN, "AGAIN")
        elif state == "off":
            self.say("NO GAME YET", "THE WEARER STARTS THE GAME IN CTF CONTROLS." + (" " + why if why else ""),
                     LEAVE, "BACK", OPEN, "AGAIN")
        elif state == "stopping":
            self.say("GAME OVER", "THE CTF IS STOPPING.", LEAVE, "BACK", OPEN, "AGAIN")
        else:
            # This state passes in a moment after every start.
            self.say("NOT READY", "THE CTF IS NOT READY: " + why, LEAVE, "BACK", OPEN, "AGAIN")
            self.looks += 1
            if self.looks <= TRIES:
                self.wake(LOOK, AGAIN_MS)

    def laptop(self, r):
        if r.get("live"):
            self.say("ON A LAPTOP", ON_LAPTOP, OPEN, "MENU", OPEN, "MENU")
        else:
            self.say("NOT NOW", "THE EXPERT ROUNDS CANNOT BE PLAYED. " + r["why"].upper(), OPEN, "MENU", OPEN, "MENU")

    def names(self):
        n = self.now()
        rows = []
        for _ in range(3):
            n = (n * 1103515245 + 12345) & 0x7FFFFFFF
            nick = "%s %s %d" % (FIRST[n >> 8 & 7], SECOND_WORD[n >> 12 & 7], 10 + (n >> 16) % 90)
            rows.append((JOIN, nick, nick, "", LIGHT, "JOIN WITH THIS NAME"))
        rows.append((WRITE, None, "WRITE A NAME", "", LIGHT, "ALSO TO GO ON WITH EARLIER POINTS"))
        self.show_rows(NAMES, rows)

    def joined(self, r):
        self.sid, self.nick = r["sid"], r["nick"]
        self.rounds()

    def rounds(self):
        self.ask(["list", self.sid], self.listed)

    def listed(self, r):
        rows = []
        at = 0
        for id, points, done, here in r["ch"]:
            if id == self.id:
                at = len(rows)
            rows.append((PLAY, (id, here), id.upper(),
                         "%d %s" % (points, "DONE" if done else "OPEN" if here else "NOT HERE"),
                         GREEN if done else LIGHT if here else AMBER, TITLES.get(id, "")))
        self.total = sum([points for id, points, done, here in r["ch"] if done])
        self.reset()
        self.show_rows(ROUNDS, rows, at)

    def opened(self, r):
        self.reset()
        self.id = self.value[2]
        self.done = r["done"]
        rows = [(READ, None, "READ THE CARDS", "", LIGHT, "WHAT IS KNOWN"),
                (ANSWER, None, "ANSWER", "", LIGHT, "THE QUESTIONS, ONE BY ONE"),
                (HINT, None, "HINT", "", LIGHT, "COSTS NO POINTS")]
        if self.done:
            rows.append((LESSON, None, "LESSON", "", GREEN, "WHAT THIS ROUND TEACHES"))
        if r["url"]:  # a phone game
            rows = [(PHOTO, None, "SCAN WITH A PHONE", "", LIGHT, "THE ADDRESS OF THIS ROUND"),
                    (CODE, None, "CODE FROM THE PHONE", "", LIGHT, "THE ANSWER VIEW: SIX BUTTONS")] + rows
        self.show_rows(ROUND, rows)
        if r["url"]:
            self.url = r["url"]
            self.scan()

    def scan(self):
        self.code = ""
        self.show(SCAN)
        self.watch()

    def enter(self):
        self.code = ""
        self.give_up = self.time.ticks_add(self.now(), ENTRY_MS)
        self.show(ENTER)
        self.watch()

    def watch(self):
        """Looks now and then whether the round can still be played. A request
        that is out does this when its reply comes."""
        if self.rid:
            return
        ms = POLL_MS
        if self.screen == ENTER:
            ms = max(1, min(ms, self.time.ticks_diff(self.give_up, self.now())))
        self.wake(POLL, ms)

    def watched(self, r):
        """A phone round is shown. Is it still this game and this session?"""
        if r["state"] != "on" or r["mode"] != "phone":
            self.taken()
            self.hello(r)
        elif self.sid not in [p[0] for p in r["players"]]:
            self.taken()
            self.refused("sid", r)
        else:
            self.watch()

    def taken(self):
        """A phone view goes away while the player may be pressing its code."""
        self.deaf = self.time.ticks_add(self.now(), DEAF_MS)

    def invited(self, r):
        if not r["on"]:
            self.link = self.line = ""
            self.say("NO INVITATION", r["line"].upper() + ".", OPEN, "MENU", INVITE, "AGAIN")
            return
        if self.screen != QR or r["qr"] != self.link or r["line"] != self.line:
            self.link, self.line = r["qr"], r["line"]
            self.plain = False
            self.show(QR)
        self.wake(POLL, POLL_MS)

    def board(self, offset, quiet=False):
        self.ask(["board", offset], self.boarded, quiet=quiet)

    def boarded(self, r):
        offset = self.value[1]
        if offset and not r["rows"]:
            self.board(0, self.quiet)
            return
        if self.screen != BOARD or (self.total, self.offset, self.scores) != (r["n"], offset, r["rows"]):
            self.total, self.offset, self.scores = r["n"], offset, r["rows"]
            self.show(BOARD)
        self.wake(POLL, POLL_MS)

    def compare(self, r):
        """The board is shown. Has anything changed?"""
        if r["state"] != "on":
            self.hello(r)
        elif r["rev"] != self.rev:
            self.board(self.offset, True)
            self.rev = r["rev"]
        else:
            self.wake(POLL, POLL_MS)

    def cards(self, page):
        self.ask(["cards", self.sid, self.id, page], self.dealt)

    def dealt(self, r):
        self.page, self.pages, self.lines = self.value[3], r["n"], r["lines"]
        self.show(CARDS)

    def question(self, n):
        self.ask(["picks", self.sid, self.id, n], self.asked)

    def asked(self, r):
        n = self.value[3]
        self.cur = self.answers[n][0] if n < len(self.answers) else 0
        self.page, self.pages, self.prompt, self.labels = n, r["n"], r["prompt"], r["labels"]
        self.show(PICKS)

    def judged(self, r):
        points = r["points"]
        if not r["ok"]:
            code = self.value[0] == "code"
            self.say("NOT RIGHT", "NO POINTS THIS TIME. %s AFTER THREE WRONG TRIES YOU WAIT 30 SECONDS." %
                     ("CHECK THE CODE ON THE PHONE." if code else "TRY AGAIN OR READ THE HINT."),
                     BACK, "ROUND", CODE if code else ANSWER, "AGAIN")
            return
        self.done = True
        self.say("SOLVED" if r["new"] else "SOLVED BEFORE",
                 ("YOU NOW HAVE %d POINTS." if r["new"] else "IT COUNTS ONLY ONCE. YOU HAVE %d POINTS.") % points +
                 " B EXPLAINS THE ROUND, A GOES TO THE NEXT.", LIST, "LIST", LESSON, "LESSON", r["flag"])

    def count(self):
        """The time until the next answer is allowed."""
        left = self.time.ticks_diff(self.until, self.now())
        self.fresh = True
        if left > 0:
            self.wake(SECOND, (left - 1) % 1000 + 1)

    def read(self, which):
        # The lesson comes after the solve, from the result or the round.
        self.up = LIST if self.screen == MESSAGE else BACK
        self.ask(["text", self.id, which], self.told)

    def told(self, r):
        self.lines = wrap(r["text"])
        self.title = self.value[2].upper()
        self.page, self.pages = 0, (len(self.lines) + LINES - 1) // LINES
        self.show(TEXT)

    def do(self, action, arg=None):
        if action == LEAVE:
            self.left = True
        elif action == OPEN:
            self.open()
        elif action == SEND:
            self.quiet = False
            self.again()
        elif action == GO_ON:
            self.sid, self.nick = arg
            self.rounds()
        elif action == NEW:
            self.show(NOTICE)
        elif action == JOIN:
            self.ask(["join", arg], self.joined)
        elif action == WRITE:
            self.text = ""
            self.row = self.col = self.sheet = 0
            self.show(KEYS)
        elif action == SCORES:
            self.board(0)
        elif action == INVITE:
            self.ask(["invite"], self.invited)
        elif action == LIST:
            self.rounds()
        elif action == LAPTOP:
            self.ask(["hello"], self.laptop)  # the hotspot may have gone down
        elif action == PLAY:
            if arg[1]:
                self.ask(["round", self.sid, arg[0]], self.opened)
            else:
                self.say("NOT HERE", "THIS ROUND NEEDS THE BADGE'S OWN WI-FI. IT IS NOT PART OF THIS GAME.",
                         LIST, "LIST", LIST, "LIST")
        elif action == BACK:
            self.show(ROUND)
        elif action == READ:
            self.cards(0)
        elif action == ANSWER:
            self.answers = []
            self.question(0)
        elif action == HINT:
            self.read("hint")
        elif action == PHOTO:
            self.scan()
        elif action == CODE:
            self.enter()
        else:
            self.read("lesson")

    # ---- buttons ----

    def press(self, mask):
        s = self.screen
        if self.deaf is not None:
            if self.time.ticks_diff(self.deaf, self.now()) > 0:
                return
            self.deaf = None
        if self.waiting:
            if mask == A:  # stop waiting
                joining = self.value[0] == "join"
                self.drop()
                self.fresh = True
                if s == ASKING:
                    self.left = True
                elif joining:
                    self.open()  # perhaps it has joined
                elif s == QR or s == BOARD:
                    self.wake(POLL, POLL_MS)  # still shown, so still looked after
                elif s in PHONE:
                    self.watch()
            return
        step = 1 if mask == DOWN else -1
        if s in LISTS:
            if mask == B:
                row = self.rows[self.at]
                self.do(row[0], row[1])
            elif mask == A:
                self.do(LEAVE if s == MENU else LIST if s == ROUND else OPEN)
            else:
                self.at = (self.at + step) % len(self.rows)
                self.fresh = True
        elif s == NOTICE:
            if mask == A:
                self.open()
            elif mask == B:
                self.names()
        elif s == KEYS:
            self.press_key(mask)
        elif s == CARDS or s == TEXT:
            if mask == A:
                self.do(BACK if s == CARDS else self.up)
            elif mask == B:
                if s == CARDS:
                    self.do(ANSWER)
            elif self.pages > 1:
                page = (self.page + step) % self.pages
                if s == CARDS:
                    self.cards(page)
                else:
                    self.page = page
                    self.fresh = True
        elif s == PICKS:
            if mask == B:
                n = self.page
                self.answers = self.answers[:n] + [(self.cur, self.prompt, self.labels[self.cur])]
                if n + 1 < self.pages:
                    self.question(n + 1)
                else:
                    self.show(CHECK)
            elif mask == A:
                if self.page:
                    self.question(self.page - 1)
                else:
                    self.show(ROUND)
            else:
                self.cur = (self.cur + step) % len(self.labels)
                self.fresh = True
        elif s == CHECK:
            if mask == B:
                value = ["pick", self.sid, self.id, [n for n, prompt, label in self.answers]]
                self.ask(value, self.judged, ANSWER_MS)
            elif mask != A:
                self.show(ROUND)
            else:
                self.question(self.pages - 1)
        elif s == SCAN:
            if mask == A:
                self.rounds()
            elif mask == B:
                self.enter()
            else:  # the badge's own cards
                self.drop()
                self.at = 2
                self.show(ROUND)
        elif s == ENTER:  # A and B belong to the code
            self.code += KEY[mask]
            self.give_up = self.time.ticks_add(self.now(), ENTRY_MS)
            self.fresh = True
            if len(self.code) == 6:
                self.show(ENTERED)
        elif s == ENTERED:
            if mask == B:
                self.ask(["code", self.sid, self.id, self.code], self.judged, ANSWER_MS)
            elif mask == A:
                self.enter()
            else:
                self.scan()
        elif s == QR:
            if mask == A:
                self.open()
            elif mask != B:
                self.plain = not self.plain
                self.fresh = True
        elif s == BOARD:
            if mask == A:
                self.open()
            elif mask != B and self.total > 5:
                pages = (self.total + 4) // 5
                self.board((self.offset // 5 + step) % pages * 5)
        elif mask == A:  # a message, or the wait after three wrong answers
            self.drop()
            self.do(self.a if s == MESSAGE else BACK)
        elif mask == B:
            if s == MESSAGE:
                self.drop()
                self.do(self.b)
            elif self.time.ticks_diff(self.until, self.now()) <= 0:
                self.again()

    def press_key(self, mask):
        self.fresh = True
        if mask == UP or mask == DOWN:
            self.row = (self.row + (1 if mask == DOWN else 4)) % 5
        elif self.row < 4:
            if mask == A:
                self.col = (self.col + 1) % 10
            elif len(self.text) < NICK_MAX:
                self.text += SHEETS[self.sheet][self.row * 10 + self.col]
        elif mask == A:
            self.col = (self.key() + 1) % 3 * 4
        elif self.key() == 0:
            self.sheet = (self.sheet + 1) % 3
        elif self.key() == 1:
            if self.text:
                self.text = self.text[:-1]
            else:
                self.names()
        elif self.text.strip(" "):
            self.do(JOIN, self.text)

    def key(self):
        """The key below a column: the next sheet, delete or done."""
        return min(self.col // 4, 2)

    # ---- drawing ----

    def draw(self, b):
        s = self.screen
        b.fill(0, 0, b.WIDTH, b.HEIGHT, DARK)
        if s == ASKING or self.slow:
            solving = self.value and self.value[0] in SOLVING
            self.head(b, "CTF")
            b.text(4, 24, "ONE MOMENT", 2, AMBER)
            b.text(4, 50, "CHECKING YOUR ANSWER." if solving else "ASKING THE CTF.", 1, LIGHT)
            if solving:
                b.text(4, 60, "SAVING IT CAN TAKE SOME", 1, LIGHT)
                b.text(4, 70, "SECONDS.", 1, LIGHT)
            self.foot(b, "A STOP", "")
        elif s in LISTS:
            self.draw_rows(b)
        elif s == NOTICE:
            self.head(b, "NEW PLAYER")
            b.text(4, 18, "NAME AND POINTS ARE PUBLIC", 1, AMBER)
            y = 32
            for line in ("EVERYBODY CAN SEE THEM ON", "THIS BADGE. TAKE A", "PSEUDONYM AND NOT YOUR", "REAL NAME.",
                         "THERE IS NO PASSWORD: WHO", "TYPES A NAME GETS ITS", "POINTS."):
                b.text(4, y, line, 1, LIGHT)
                y += 10
            self.foot(b, "A MENU", "B GO ON")
        elif s == KEYS:
            self.draw_keys(b)
        elif s == CARDS or s == TEXT:
            if s == CARDS:
                self.head(b, self.id.upper()[:5], self.page, self.pages)
            else:
                self.head(b, self.title)
            lines = self.lines if s == CARDS else self.lines[self.page * LINES:(self.page + 1) * LINES]
            y = 17
            for line in lines:
                b.text(4, y, line, 1, LIGHT)
                y += 11
            self.foot(b, "A BACK", "B ANSWER" if s == CARDS else "%d/%d" % (self.page + 1, self.pages))
        elif s == PICKS:
            self.head(b, self.id.upper()[:5], self.page, self.pages)
            y = 14
            for line in wrap(self.prompt)[:2]:
                b.text(4, y, line, 1, AMBER)
                y += 9
            y = 34
            for n, label in enumerate(self.labels):
                if n == self.cur:
                    b.fill(2, y - 1, 158, 9, GREEN)
                b.text(4, y, label, 1, DARK if n == self.cur else LIGHT)
                y += 9
            self.foot(b, "A BACK", "B TAKE")
        elif s == CHECK:
            self.draw_check(b)
        elif s == QR:
            self.draw_link(b)
        elif s == SCAN:
            self.draw_scan(b)
        elif s == ENTER:
            self.draw_enter(b)
        elif s == ENTERED:
            self.head(b, self.id.upper())
            b.text(4, 22, "THE CODE YOU ENTERED:", 1, LIGHT)
            b.text(14, 44, " ".join(self.code), 2, AMBER)
            b.text(4, 74, "IS IT THE PHONE'S CODE?", 1, LIGHT)
            b.text(4, 94, "UP OR DOWN: LEAVE IT", 1, AMBER)
            self.foot(b, "A AGAIN", "B SEND")
        elif s == BOARD:
            self.head(b, "SCORES", self.offset // 5, max(1, (self.total + 4) // 5), self.season)
            y = 24
            for rank, nick, points in self.scores:
                b.text(4, y, "%2d" % rank, 1, AMBER)
                b.text(22, y, nick, 1, LIGHT)
                self.right(b, y, str(points), GREEN)
                y += 15
            if not self.scores:
                b.text(4, 44, "NOBODY HAS POINTS YET.", 1, LIGHT)
            self.foot(b, "A MENU", "")
        elif s == COUNT:
            left = self.time.ticks_diff(self.until, self.now())
            self.head(b, "CTF")
            b.text(4, 18, "PLEASE WAIT" if left > 0 else "GO ON", 2, AMBER)
            b.text(4, 42, "THREE ANSWERS WERE WRONG.", 1, LIGHT)
            b.text(4, 52, "YOUR LAST ONE WAS NOT", 1, LIGHT)
            b.text(4, 62, "CHECKED.", 1, LIGHT)
            b.text(4, 78, "SEND IT IN %d S" % ((left + 999) // 1000) if left > 0 else "SEND IT NOW.", 1, AMBER)
            self.foot(b, "A ROUND", "" if left > 0 else "B SEND")
        else:
            self.head(b, "CTF")
            b.text(4, 18, self.title, 2, GREEN if self.flag else AMBER)
            y = 40
            if self.flag:
                b.text(4, y, self.flag, 1, AMBER)
                y += 14
            for line in self.lines:
                b.text(4, y, line, 1, LIGHT)
                y += 10
            # A and B can do the same. One of them is enough to read.
            self.foot(b, "A " + self.a_text, "B " + self.b_text if self.b_text != self.a_text else "")

    def right(self, b, y, text, color):
        b.text(157 - len(text) * 6, y, text, 1, color)

    def head(self, b, text, page=0, pages=0, right=None):
        """What is shown at the left, whose turn it is at the right."""
        if pages:
            text = "%s %d/%d" % (text, page + 1, pages)
        b.text(4, 4, text, 1, GREEN)
        right = self.nick if right is None else right[:25 - len(text)]
        b.text(160 - len(right) * 6, 4, right, 1, AMBER)

    def foot(self, b, a, bb):
        b.text(4, 108, a, 1, LIGHT)
        b.text(80 - len(bb) * 3, 108, bb, 1, LIGHT)
        b.text(121, 108, "C HIDE", 1, LIGHT)

    def draw_rows(self, b):
        s = self.screen
        if s == MENU:
            self.head(b, "CTF", right=self.season)
        elif s == NAMES:
            self.head(b, "YOUR NAME")
        elif s == ROUNDS:
            self.head(b, "%d P" % self.total)
        else:
            self.head(b, self.id.upper())
        y = 18
        for n, (action, arg, text, right, color, about) in enumerate(self.rows):
            if n == self.at:
                b.fill(2, y - 2, 158, 11, GREEN)
                color = DARK
                yy = 91
                for line in wrap(about):
                    b.text(4, yy, line, 1, AMBER)
                    yy += 8
            b.text(4, y, text, 1, color)
            self.right(b, y, right, color)
            y += 12
        self.foot(b, "A BACK" if s == MENU or s == ROUND else "A MENU",
                  "B JOIN" if s == NAMES and self.at < 3 else "B OPEN")

    def draw_keys(self, b):
        self.head(b, "YOUR NAME")
        b.text(4, 17, self.text, 1, AMBER)
        if len(self.text) < NICK_MAX:
            b.fill(4 + len(self.text) * 6, 25, 5, 1, AMBER)
        sheet = SHEETS[self.sheet]
        for i, ch in enumerate(sheet):
            x, y = 14 + i % 10 * 14, 33 + i // 10 * 14
            on = i == self.row * 10 + self.col
            if on:
                b.fill(x - 4, y - 3, 13, 13, GREEN)
            if ch == " ":
                b.fill(x, y + 5, 5, 2, DARK if on else LIGHT)
            else:
                b.text(x, y, ch, 1, DARK if on else LIGHT)
        for n, text in enumerate((SHEET_KEYS[self.sheet], "DELETE" if self.text else "BACK", "DONE")):
            x = (14, 60, 118)[n]
            on = self.row == 4 and self.key() == n
            if on:
                b.fill(x - 4, 89, len(text) * 6 + 7, 12, GREEN)
            b.text(x, 92, text, 1, DARK if on else LIGHT)
        self.foot(b, "A RIGHT", "B TAKE")

    def draw_check(self, b):
        self.head(b, self.id.upper())
        y = 15
        for n, prompt, label in self.answers:
            b.text(4, y, prompt[:COLS], 1, LIGHT)
            b.text(4, y + 9, label, 1, GREEN)
            y += 19
        b.text(4, 94, "UP OR DOWN: LEAVE IT", 1, AMBER)
        self.foot(b, "A CHANGE", "B SEND")

    def qr(self, b, text):
        """Draws the code. False if none could be made."""
        try:
            import cqr

            return cqr.draw(b, text)
        except OSError:
            raise  # the panel was busy: main.py tries again
        except Exception:  # never half a code
            return False

    def draw_link(self, b):
        problem = not self.plain and not self.qr(b, self.link)
        if self.plain or problem:
            b.fill(0, 0, b.WIDTH, b.HEIGHT, DARK)
            self.head(b, "INVITE")
            b.text(4, 20, "NO CODE COULD BE MADE." if problem else "THE ADDRESS IN THE CODE:", 1, AMBER)
            y = 36
            for line in wrap(self.line):
                b.text(4, y, line, 1, LIGHT)
                y += 10
            b.text(4, 90, "UP OR DOWN: THE CODE", 1, AMBER)
            self.foot(b, "A BACK", "")
            return
        b.text(123, 4, "INVITE", 1, AMBER)
        b.text(123, 18, "SCAN", 1, LIGHT)
        b.text(123, 27, "ME", 1, LIGHT)
        b.text(123, 54, "UP OR", 1, LIGHT)
        b.text(123, 63, "DOWN:", 1, LIGHT)
        b.text(123, 72, "TEXT", 1, LIGHT)
        b.text(121, 97, "A BACK", 1, LIGHT)
        b.text(121, 108, "C HIDE", 1, LIGHT)

    def draw_scan(self, b):
        """The address of the round. The nickname is never in it."""
        if not self.qr(b, self.url):
            b.fill(0, 0, b.WIDTH, b.HEIGHT, DARK)
            self.head(b, self.id.upper())
            b.text(4, 17, "NO CODE COULD BE MADE.", 1, AMBER)
            y = 30
            for line in wrap(self.url):
                b.text(4, y, line, 1, LIGHT)
                y += 10
            b.text(4, 80, "OPEN IT ON A PHONE.", 1, LIGHT)
            b.text(4, 94, "UP OR DOWN: CARDS", 1, AMBER)
            self.foot(b, "A LIST", "B CODE")
            return
        b.text(123, 4, self.id.upper(), 1, AMBER)
        y = 18
        for text in ("SCAN,", "SOLVE,", "THEN", "B CODE", "", "UP OR", "DOWN:", "CARDS"):
            b.text(121 if len(text) > 5 else 123, y, text, 1, LIGHT)
            y += 9
        b.text(121, 97, "A LIST", 1, LIGHT)
        b.text(121, 108, "C HIDE", 1, LIGHT)

    def draw_enter(self, b):
        self.head(b, self.id.upper())
        b.text(4, 18, "PHONE CODE", 2, AMBER)
        b.text(4, 40, "PRESS THE SIX BUTTONS", 1, LIGHT)
        b.text(4, 50, "THAT THE PHONE SHOWS.", 1, LIGHT)
        for n in range(6):
            x = 16 + n * 22
            b.fill(x, 64, 16, 14, LIGHT)
            if n >= len(self.code):
                b.fill(x + 1, 65, 14, 12, DARK)
        b.text(4, 84, "%d OF 6 ARE IN" % len(self.code), 1, LIGHT)
        b.text(4, 96, "NO PRESS FOR %d S: BACK" % (ENTRY_MS // 1000), 1, AMBER)
        self.foot(b, "", "")

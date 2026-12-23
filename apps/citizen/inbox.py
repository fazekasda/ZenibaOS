# SPDX-License-Identifier: Apache-2.0
#
# The wearer's inbox, opened from Citizen's Games menu (docs/ctf-citizen.md).
# Visitors leave messages through the CTF, and the mailbox keeps them behind a
# PIN (docs/ctf-mailbox.md). This view is loaded only when it is opened, and
# only if the image has the mailbox.
#
# main.py owns the buttons, the timer and present(). It calls open(), press(),
# tick() and mail(), then looks at `left` and `fresh`, and it calls draw().
# While `raw` is set every press comes here, C too. A call that writes to
# flash is not made here: it goes into `pending`, main.py makes it from its timer
# callback, which is as few frames deep as a call can be, and passes what it
# returned or raised to worked().
#
# Text of a message is in `lines` only, and only while it is shown. Whatever
# hides it first puts a blank frame on the panel and then drops it.
import _zeniba_board as b
import zeniba_mailbox as box

A, B, C, UP, DOWN = 0x10, 0x08, 0x04, 0x02, 0x01

# As in main.py.
DARK, LIGHT, GREEN, AMBER = 0x0080, 0xDF7A, 0x75A9, 0xFDC7

COLS = 26  # characters from x = 4
LINES = 8  # of a note on one screen
SCROLL = 4  # lines for one press
ROWS = 6  # of the list
IDLE_MS = 60000  # without a press
# As zeniba_mailbox has them.
PIN_MIN, PIN_MAX = 4, 8
KEYS = (("U", UP), ("D", DOWN), ("A", A), ("B", B))
CAPACITY = 50  # no mailbox holds more

EPERM, ENOENT, EACCES, ENODEV = 1, 2, 13, 19

# Screens.
LOCK, NOPIN, BUSY, LIST, NOTE, SURE, MESSAGE = range(7)
# What the pending call does.
UNLOCK, MARK, DELETE = range(3)
# What was asked for when an error came.
PIN, READ, LOOK, REMOVE = range(4)
# What a button of a message screen does. NONE has no button.
NONE, MENU, AGAIN, BACK, ASK = range(5)

NO_MEMORY = ("THE BADGE HAS NO MEMORY", "FREE JUST NOW.")


def clean(text):
    """The font draws printable ASCII only."""
    for c in text:
        if not " " <= c <= "~":
            return "".join([c if " " <= c <= "~" else "?" for c in text])
    return text


def wrap(text):
    """The lines of one line of text. A word that is longer is split."""
    out = []
    while len(text) > COLS:
        cut = text.rfind(" ", 0, COLS + 1)
        if cut > 0:
            out.append(text[:cut])
            text = text[cut + 1:]
        else:
            out.append(text[:COLS])
            text = text[COLS:]
    out.append(text)
    return out


class View:
    IDLE_MS = IDLE_MS

    def __init__(self, time, reply):
        self.time = time
        self.left = False  # the wearer has gone back to the Games menu
        self.fresh = False  # there is something new to draw
        self.screen = LOCK
        self.seen = False
        self.wipe()

    def wipe(self):
        """Drops everything that came from the mailbox or went to it. It
        needs no memory: fail() uses it."""
        self.raw = False  # every press comes here
        self.pending = None  # (function, argument) that main.py calls
        self.doing = None
        self.due = None
        self.pin = ""
        self.info = ""  # under the stars of the PIN
        self.lines = ()  # of the open message
        self.heads = ()  # which of them are our own labels
        self.top = 0
        self.warn = ""
        self.rows = ()  # of the list: [mid, unread, has_note, has_contact]
        self.total = 0
        self.at = 0
        self.mid = None  # of the selected or open message
        self.next = None  # to select after a deletion
        self.title = ""
        self.a = self.b = NONE
        self.a_text = self.b_text = ""
        self.back = LIST  # A on the question before a deletion

    def blank(self):
        """A frame with nothing on it, before anything is dropped."""
        try:
            b.fill(0, 0, b.WIDTH, b.HEIGHT, DARK)
            b.present()
        except OSError:  # main.py draws the next screen soon
            pass

    def close(self):
        """The view is left: Games menu, break, name card, time."""
        self.blank()
        self.wipe()
        box.unwatch()
        box.lock()

    def show(self, screen):
        self.screen = screen
        self.raw = screen == LOCK
        self.seen = False  # main.py sets it once the panel has the frame
        self.fresh = True

    def say(self, title, lines, a, a_text, b_=NONE, b_text=""):
        self.title = title
        self.lines = lines
        self.heads = ()
        self.a, self.a_text, self.b, self.b_text = a, a_text, b_, b_text
        self.show(MESSAGE)

    # ---- the calls ----

    def open(self):
        """Locked, as at the start: the PIN screen."""
        self.wipe()
        box.lock()
        try:
            self.show(LOCK if box.has_pin() else NOPIN)
        except OSError as e:
            self.error(e, LOOK)

    def shut(self):
        """The mailbox has locked itself."""
        self.blank()
        self.open()

    def call(self, what, fn, arg):
        """The call that writes is made by main.py, after this screen is up."""
        self.doing = what
        self.pending = (fn, arg)
        self.due = self.time.ticks_ms()

    def worked(self, result):
        """What the pending call returned or raised."""
        what = self.doing
        self.pending = self.doing = self.due = None
        if isinstance(result, BaseException):
            self.error(result, (PIN, None, REMOVE)[what])
        elif what == UNLOCK:
            if result == 0:
                self.load()
            else:
                self.info = "WRONG PIN." if result < 0 else "LOCKED. %d MIN LEFT." % ((result + 59999) // 60000)
                self.show(LOCK)
        elif what == DELETE:
            self.lines = ()
            self.mid = self.next
            self.load()

    def load(self):
        """Reads the list and shows it, with the selected message still
        selected, and asks to hear of the next one."""
        try:
            rows = box.list(0, CAPACITY)
            self.total = len(rows)
            at = self.at
            for n, row in enumerate(rows):
                if row[0] == self.mid:
                    at = n
            self.at = max(0, min(at, self.total - 1))
            first = self.at - self.at % ROWS
            self.rows = rows[first:first + ROWS]
            self.mid = rows[self.at][0] if rows else None
            box.watch(box.unread())
        except OSError as e:
            self.error(e, LOOK)
            return
        self.lines = ()
        self.warn = ""
        self.show(LIST)

    def mail(self):
        """The number of unread messages has changed."""
        if self.screen == LIST:
            self.load()

    def read(self):
        row = self.rows[self.at % ROWS]
        try:
            note, contact = box.read(self.mid)
        except OSError as e:
            self.error(e, READ)
            return
        lines = []
        heads = []
        if contact:
            heads.append(0)
            lines.append("CONTACT:")
            lines += wrap(clean(contact))
        if note:
            if lines:
                lines.append("")
            heads.append(len(lines))
            lines.append("NOTE:")
            for part in note.split("\n"):
                lines += wrap(clean(part))
        self.lines, self.heads = lines, heads
        self.top = 0
        self.warn = ""
        self.show(NOTE)
        if row[1]:
            self.call(MARK, box.mark, self.mid)

    def remove(self):
        """The wearer has confirmed. The message after it is selected next."""
        try:
            rows = box.list(0, CAPACITY)
        except OSError as e:
            self.error(e, LOOK)
            return
        ids = [row[0] for row in rows]
        self.next = None
        if self.mid in ids:
            n = ids.index(self.mid)
            ids.pop(n)
            if ids:
                self.next = ids[min(n, len(ids) - 1)]
        self.lines = ()
        self.show(BUSY)
        self.title = "DELETING"
        self.call(DELETE, box.delete, self.mid)

    def error(self, e, what):
        code = e.args[0] if isinstance(e, OSError) and e.args else None
        if code is None:  # memory ran out
            self.fail()
        elif code == EACCES:
            self.shut()
        elif what is None:  # the mark: the message stays on the screen
            if code != ENOENT:
                self.warn = "NOT MARKED AS READ."
                self.fresh = True
        elif code == EPERM and what == PIN:
            self.show(NOPIN)
        elif code == ENODEV:
            self.say("NO STORAGE", ("THE SETTINGS VOLUME IS NOT", "MOUNTED."), MENU, "BACK", AGAIN, "AGAIN")
        elif code == ENOENT:
            self.say("GONE", ("THIS MESSAGE IS NOT THERE", "ANY MORE."), BACK, "LIST")
        elif what == READ:
            self.say("DAMAGED", ("THIS MESSAGE CANNOT BE", "READ. YOU CAN DELETE IT."), BACK, "LIST", ASK, "DELETE")
        elif what == REMOVE:
            self.say("NOT SURE", ("THE BADGE COULD NOT DELETE", "IT. IT MAY BE GONE."), BACK, "LIST")
        elif what == PIN:
            self.say("NOT CHECKED", ("THE BADGE COULD NOT CHECK", "THE PIN. TRY AGAIN."), MENU, "BACK", AGAIN, "AGAIN")
        else:
            self.say("CANNOT READ", ("THEY CANNOT BE READ. TO", "DELETE ALL: SETTINGS,", "CITIZEN INBOX."),
                     MENU, "BACK", AGAIN, "AGAIN")

    def fail(self):
        """Memory ran out somewhere. This needs none."""
        self.blank()
        self.wipe()
        self.title = "NO MEMORY"
        self.lines = NO_MEMORY
        self.a = MENU
        self.a_text = "BACK"
        self.b = AGAIN
        self.b_text = "AGAIN"
        self.screen = MESSAGE
        self.fresh = True

    def tick(self):
        pass

    # ---- buttons ----

    def press(self, mask):
        s = self.screen
        if self.pending:
            return
        if s == LOCK:
            self.press_pin(mask)
        elif s == LIST:
            if mask == A:
                self.left = True
            elif not self.total:
                return
            elif mask == B:
                self.read()
            else:
                self.at = (self.at + (1 if mask == DOWN else -1)) % self.total
                self.mid = None
                self.load()
        elif s == NOTE:
            if mask == A:
                self.load()
            elif mask == B:
                self.back = NOTE
                self.show(SURE)
            else:
                top = self.top + (SCROLL if mask == DOWN else -SCROLL)
                self.top = max(0, min(top, len(self.lines) - LINES))
                self.fresh = True
        elif s == SURE:
            # Not B, which opened this: one press never deletes. And not
            # before the question is on the panel.
            if mask == UP and self.seen:
                self.remove()
            elif mask == A:
                if self.back == NOTE:
                    self.show(NOTE)
                else:
                    self.load()
        elif s == NOPIN:
            if mask == A:
                self.left = True
        else:
            action = self.a if mask == A else self.b if mask == B else NONE
            if action == MENU:
                self.left = True
            elif action == AGAIN:
                self.open()
            elif action == BACK:
                self.load()
            elif action == ASK:
                self.back = MESSAGE
                self.show(SURE)

    def press_pin(self, mask):
        if mask & C:
            if len(self.pin) < PIN_MIN:
                self.left = True
                return
            pin, self.pin = self.pin, ""
            self.info = ""
            self.show(BUSY)
            self.title = "CHECKING"
            self.call(UNLOCK, box.unlock, pin)
            return
        for c, key in KEYS:
            if mask & key and len(self.pin) < PIN_MAX:
                self.pin += c
                self.info = ""
                self.fresh = True

    # ---- drawing ----

    def head(self, text, right=""):
        b.text(4, 4, text, 1, GREEN)
        b.text(157 - len(right) * 6, 4, right, 1, AMBER)

    def foot(self, a, middle="", c="C HIDE"):
        b.text(4, 108, a, 1, LIGHT)
        b.text(80 - len(middle) * 3, 108, middle, 1, LIGHT)
        b.text(157 - len(c) * 6, 108, c, 1, LIGHT)

    def draw(self, board):
        s = self.screen
        b.fill(0, 0, b.WIDTH, b.HEIGHT, DARK)
        if s == LOCK:
            self.head("INBOX LOCKED")
            b.text(4, 20, "ENTER YOUR PIN WITH UP,", 1, LIGHT)
            b.text(4, 30, "DOWN, A AND B.", 1, LIGHT)
            b.text(4, 50, "*" * len(self.pin), 2, AMBER)
            b.text(4, 76, self.info, 1, AMBER)
            self.foot("", "", "C BACK" if len(self.pin) < PIN_MIN else "C DONE")
        elif s == NOPIN:
            self.head("INBOX")
            b.text(4, 24, "NO PIN SET", 2, AMBER)
            b.text(4, 50, "SET IT IN SETTINGS,", 1, LIGHT)
            b.text(4, 60, "CITIZEN INBOX.", 1, LIGHT)
            self.foot("A BACK")
        elif s == BUSY:
            self.head("INBOX")
            b.text(4, 40, self.title, 2, AMBER)
            self.foot("")
        elif s == LIST:
            self.draw_list()
        elif s == NOTE:
            self.draw_note()
        elif s == SURE:
            self.head("#%d" % self.mid)
            b.text(4, 22, "DELETE IT?", 2, AMBER)
            b.text(4, 48, "IT CANNOT BE UNDONE.", 1, LIGHT)
            b.text(4, 68, "PRESS UP TO DELETE.", 1, LIGHT)
            self.foot("A BACK")
        else:
            self.head("INBOX")
            b.text(4, 20, self.title, 2, AMBER)
            y = 46
            for line in self.lines:
                b.text(4, y, line, 1, LIGHT)
                y += 10
            self.foot("A " + self.a_text, "B " + self.b_text if self.b else "")

    def draw_list(self):
        self.head("INBOX", "%d/%d" % (self.at + 1, self.total) if self.total else "")
        if not self.total:
            b.text(4, 40, "NO MESSAGES.", 1, LIGHT)
            self.foot("A BACK")
            return
        y = 18
        for n, (mid, unread, note, contact) in enumerate(self.rows):
            color, mark = LIGHT, AMBER
            if n == self.at % ROWS:
                b.fill(2, y - 2, 158, 11, GREEN)
                color = mark = DARK
            if unread:
                b.text(4, y, "NEW", 1, mark)
            b.text(28, y, "#%d" % mid, 1, color)
            kind = "NOTE+CONTACT" if note and contact else "NOTE" if note else "CONTACT"
            b.text(157 - len(kind) * 6, y, kind, 1, color)
            y += 12
        self.foot("A BACK", "B OPEN")

    def draw_note(self):
        n = len(self.lines)
        self.head("#%d" % self.mid, "%d-%d/%d" % (self.top + 1, min(self.top + LINES, n), n) if n > LINES else "")
        y = 16
        for i in range(self.top, min(self.top + LINES, n)):
            b.text(4, y, self.lines[i], 1, AMBER if i in self.heads else LIGHT)
            y += 10
        b.text(4, 97, self.warn, 1, AMBER)
        self.foot("A BACK", "B DELETE")

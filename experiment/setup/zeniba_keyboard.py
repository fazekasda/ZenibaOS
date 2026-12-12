# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS SET02: an on-screen keyboard for the five buttons of the Tufty
# 2350, for network names, Wi-Fi keys and other short text. A library for
# shell screens, not an extension: it registers nothing and has no attach().
# docs/keyboard.md is the reference for callers.
#
# A Keyboard has the shell's screen methods, draw(sh) and key(sh, keys), so
# a caller can hand it to add_screen() or call both from its own screen.
# Each key() call is one press event. Keyboard.repeat names the buttons a
# held press may repeat, A, C, UP and DOWN, for the SET00 shell's
# screen.repeat; B and HOME never repeat. A screen that wraps a keyboard
# forwards that mask while the keyboard is in front. The shell marks a
# repeated call with sh.repeating; the discard confirmation ignores those,
# so a held navigation button cannot dismiss it.
#
#   UP/DOWN  previous/next row, wrapping      A/C  left/right, wrapping
#   B        press the key under the cursor   HOME cancel (asks first once
#                                                  something was typed)
#
# The text lives in one preallocated bytearray that is zeroed on Done, on
# discard and by wipe(). A hidden secret is drawn as one "*" per character
# and never as a str. Nothing here logs, prints or raises with the text.
import zeniba_ui as ui

# The shell's button bits (zeniba_shell.HOME, _zeniba_board.A ...).
DOWN, UP, C, B, A, HOME = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20

# Keyboard.state
EDITING, CONFIRM, DONE, CANCELLED = 0, 1, 2, 3

# The pages, in the order the page key steps through them. Together they
# hold every printable ASCII character but the space, which has its own key.
# The digits and the three symbols most common in network names are on
# both letter pages.
LOWER = ("abcdefghijklm", "nopqrstuvwxyz", "0123456789-_.")
UPPER = ("ABCDEFGHIJKLM", "NOPQRSTUVWXYZ", "0123456789-_.")
SYMBOLS = ("!\"#$%&'()*+,-", "./:;<=>?@[\\]^", "_`{|}~")
PAGES = (("abc", LOWER), ("ABC", UPPER), ("#+=", SYMBOLS))

# Action keys of the bottom row.
SPACE, BKSP, PAGE, SHOW, ENTER = "space", "bksp", "page", "show", "done"

# Geometry, in framebuffer pixels (docs/keyboard.md, "Layout").
FIELD_Y = 13  # the text being edited, on a PANEL bar
FIELD_H = 10
GRID_Y = 25  # first row of keys
PITCH = 11  # row pitch
KEY_H = 10  # height of a key's bar
CELL_W = 12  # a character key; 13 of them span 156 pixels
HINT_Y = 70  # page and row hint
NOTE_BOTTOM = ui.KEYS_Y - 1  # the feedback band ends above the key strip

# What B does on each action key, for the key strip.
VERB = {SPACE: "TYPE", BKSP: "DEL", PAGE: "PAGE", SHOW: "SHOW", ENTER: "DONE"}


def _printable(c):
    return " " <= c <= "~"


# ---- validators and limits for the presets ----
# A validator takes the text and returns None when Done may accept it, or a
# short reason in words (at most two lines of 26 characters). It never
# quotes the text. They mirror zeniba_wifi's rules, which the host fixture
# checks, so the keyboard cannot accept what zeniba_wifi.save() refuses.

SSID_MAX = 32
KEY_MIN, KEY_MAX, KEY_HEX = 8, 63, 64
_HEX = "0123456789abcdefABCDEF"


def ssid_problem(text):
    n = len(text.encode())
    if n == 0:
        return "Enter the network name."
    if n > SSID_MAX:
        return "At most %d characters." % SSID_MAX
    for c in text:
        if not _printable(c):
            return "Printable characters only."
    return None


def _all_hex(text):
    for c in text:
        if c not in _HEX:
            return False
    return True


def wpa2_problem(text):
    """An empty key is valid: it means an open network."""
    n = len(text)
    if n == 0:
        return None
    for c in text:
        if not _printable(c):
            return "Printable characters only."
    if n == KEY_HEX:
        return None if _all_hex(text) else "64 characters must all be hex digits."
    if n < KEY_MIN:
        return "At least %d characters: %d more." % (KEY_MIN, KEY_MIN - n)
    if n > KEY_MAX:
        return "At most %d characters, or %d hex digits." % (KEY_MAX, KEY_HEX)
    return None


def wpa2_limit(text):
    """64 while every character is a hex digit, else 63: a 64th character
    that would make the key neither a passphrase nor a raw PSK is refused."""
    return KEY_HEX if _all_hex(text) else KEY_MAX


def name_problem(text):
    if not text.strip():
        return "Enter a name."
    return None


# ---- the keyboard ----

class Keyboard:
    """See docs/keyboard.md. title is the masthead; value the text to start
    from, printable ASCII of at most limit (and limit_for(value))
    characters; limit the most
    characters the buffer holds; limit_for(text) an optional tighter limit
    for a candidate text; secret starts the text hidden and adds Show/Hide;
    validate(text) gives None or a reason; done(sh, text) and cancel(sh) are
    called once, when the keyboard finishes."""

    # The SET00 screen.repeat mask: navigation only. B types and HOME
    # leaves, so neither repeats.
    repeat = UP | DOWN | A | C

    def __init__(self, title, value="", limit=32, secret=False, validate=None, limit_for=None,
                 done=None, cancel=None):
        if not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive int")
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError("value is not a str of at most limit characters")
        for c in value:
            if not _printable(c):
                raise ValueError("value holds a character the keyboard cannot type")
        if limit_for is not None and len(value) > limit_for(value):
            raise ValueError("value is longer than the limit for it")
        self.title = title
        self.limit = limit
        self.secret = bool(secret)
        self.hidden = self.secret
        self.validate = validate
        self.limit_for = limit_for
        self.on_done = done
        self.on_cancel = cancel
        self._buf = bytearray(limit)
        self._n = 0
        for c in value:
            self._buf[self._n] = ord(c)
            self._n += 1
        self.state = EDITING
        self.page = 0
        self.row = 0
        self.col = 0
        self._x = None  # the x a vertical move aims for
        self.dirty = False  # something was typed or deleted
        self.note = ""  # feedback of the last press
        self.note_good = False

    def __repr__(self):
        # Never the text: a log line of a Keyboard shows its length only.
        return "<Keyboard %s %d/%d%s>" % (self.title, self._n, self.limit, " hidden" if self.hidden else "")

    # ---- text ----

    def __len__(self):
        return self._n

    def _text(self):
        return self._buf[:self._n].decode()

    def wipe(self):
        """Zeroes the buffer. done() and a discard call it; a caller that
        drops a keyboard before it finishes should too."""
        for i in range(len(self._buf)):
            self._buf[i] = 0
        self._n = 0

    def _limit_now(self, text=None):
        if self.limit_for is None:
            return self.limit
        return min(self.limit, self.limit_for(self._text() if text is None else text))

    def _problem(self):
        return self.validate(self._text()) if self.validate else None

    # ---- layout ----

    def rows(self):
        """The rows of the current page: each a list of (key, x, w), where
        key is a one-character str or an action name."""
        chars = PAGES[self.page][1]
        out = []
        for line in chars:
            out.append([(ch, ui.X + j * CELL_W, CELL_W) for j, ch in enumerate(line)])
        out.append(self._actions())
        return out

    def _actions(self):
        keys = [SPACE, BKSP, PAGE] + ([SHOW] if self.secret else []) + [ENTER]
        widths = [len(self.label(k)) * ui.CELL + 5 for k in keys]
        span = ui.COLS * ui.CELL
        gap = (span - sum(widths)) // (len(keys) - 1)
        out, x = [], ui.X
        for k, w in zip(keys, widths):
            out.append((k, x, w))
            x += w + gap
        return out

    def label(self, k):
        if len(k) == 1:
            return k
        if k == SPACE:
            return "Space"
        if k == BKSP:
            return "Bksp"
        if k == PAGE:
            return PAGES[(self.page + 1) % len(PAGES)][0]
        if k == SHOW:
            return "Show" if self.hidden else "Hide"
        return "Done"

    def at(self):
        """The key under the cursor: a character or an action name."""
        return self.rows()[self.row][self.col][0]

    # ---- input ----

    def key(self, sh, keys):
        """One press event: a mask of the shell's button bits. Returns the
        state. HOME is handled alone; otherwise UP, DOWN, A and C move, in
        that order, and B then presses the key under the cursor."""
        if self.state in (DONE, CANCELLED) or not keys:
            return self.state
        if self.state == CONFIRM:
            if getattr(sh, "repeating", False):
                return self.state  # a held button must not answer the question
            if keys & HOME or not keys & B:
                self.state = EDITING  # HOME, A, C, UP or DOWN keeps the text
            else:
                self._cancel(sh)
            return self.state
        if keys & HOME:
            if self.dirty:
                self.state = CONFIRM
            else:
                self._cancel(sh)
            return self.state
        self.note = ""
        if keys & UP:
            self._move_row(-1)
        if keys & DOWN:
            self._move_row(1)
        if keys & A:
            self._move_col(-1)
        if keys & C:
            self._move_col(1)
        if keys & B:
            self._press(sh)
        return self.state

    def _move_row(self, step):
        rows = self.rows()
        if self._x is None:
            k = rows[self.row][self.col]
            self._x = k[1] + k[2] // 2
        self.row = (self.row + step) % len(rows)
        self.col = self._nearest(rows[self.row], self._x)

    @staticmethod
    def _nearest(row, x):
        best, dist = 0, None
        for i, k in enumerate(row):
            d = abs(k[1] + k[2] // 2 - x)
            if dist is None or d < dist:
                best, dist = i, d
        return best

    def _move_col(self, step):
        row = self.rows()[self.row]
        self.col = (self.col + step) % len(row)
        self._x = None

    def _say(self, text, good=False):
        self.note, self.note_good = text, good

    def _press(self, sh):
        k = self.at()
        if len(k) == 1 or k == SPACE:
            self._type(k if len(k) == 1 else " ")
        elif k == BKSP:
            if self._n:
                self._n -= 1
                self._buf[self._n] = 0
                self.dirty = True
        elif k == PAGE:
            x = self._x
            if x is None:
                cur = self.rows()[self.row][self.col]
                x = cur[1] + cur[2] // 2
            self.page = (self.page + 1) % len(PAGES)
            self.col = self._nearest(self.rows()[self.row], x)
        elif k == SHOW:
            self.hidden = not self.hidden
        else:
            self._enter(sh)

    def _type(self, c):
        if self._n >= self.limit:
            return self._say("Limit: %d characters." % self.limit)
        if self.limit_for is not None:
            # The limit of the text this character would make: after 63 hex
            # digits a non-hex 64th meets the 63 of a passphrase.
            room = self.limit_for(self._text() + c)
            if self._n + 1 > room:
                return self._say("Limit: %d characters." % room)
        self._buf[self._n] = ord(c)
        self._n += 1
        self.dirty = True

    def _enter(self, sh):
        why = self._problem()
        if why:
            return self._say(why)
        self.state = DONE
        text = self._text()
        self.wipe()
        if self.on_done is not None:
            self.on_done(sh, text)

    def _cancel(self, sh):
        self.wipe()
        self.state = CANCELLED
        if self.on_cancel is not None:
            self.on_cancel(sh)

    # ---- drawing ----

    def _field(self):
        """What the field shows: "*" per character while hidden."""
        n = self._n
        room = ui.COLS - 1  # one cell for the cursor
        if self.hidden:
            return ("<" + "*" * (room - 1)) if n > room else "*" * n
        if n > room:
            return "<" + self._buf[n - room + 1:n].decode()
        return self._text()

    def draw(self, sh):
        if self.state == CONFIRM:
            return self._draw_confirm(sh)
        ui.screen(sh, self.title, "%d/%d" % (self._n, self._limit_now()))
        sh.fill(0, FIELD_Y, ui.W, FIELD_H, ui.PANEL)
        shown = self._field()
        if shown:
            sh.text(ui.X, FIELD_Y + 2, shown, ui.TEXT)
        sh.text(ui.X + len(shown) * ui.CELL, FIELD_Y + 2, "_", ui.FOCUS)
        problem = self._problem()
        for r, row in enumerate(self.rows()):
            y = GRID_Y + r * PITCH
            for c, (k, x, w) in enumerate(row):
                sel = r == self.row and c == self.col
                lab = self.label(k)
                if len(k) == 1:
                    if sel:
                        sh.fill(x, y, w, KEY_H, ui.FOCUS)
                    sh.text(x + (w - ui.CELL + 1) // 2, y + 2, lab, ui.INK if sel else ui.TEXT)
                    continue
                live = k != ENTER or problem is None
                if sel:
                    bg, fg = ui.FOCUS, ui.INK
                elif live:
                    bg, fg = ui.RULE, ui.TEXT
                else:
                    # Done while the validator refuses: an outline only.
                    sh.fill(x, y, w, KEY_H, ui.RULE)
                    sh.fill(x + 1, y + 1, w - 2, KEY_H - 2, ui.CANVAS)
                    sh.text(x + 3, y + 2, lab, ui.SOFT)
                    continue
                sh.fill(x, y, w, KEY_H, bg)
                sh.text(x + 3, y + 2, lab, fg)
        ui.status(sh, "Page " + PAGES[self.page][0] + ("  hidden" if self.hidden else ""), "^v ROW", y=HINT_Y)
        if self.note:
            ui.message(sh, self.note, good=self.note_good, rows=2, bottom=NOTE_BOTTOM)
        elif problem:
            ui.paragraph(sh, NOTE_BOTTOM - 2 * ui.LINE, problem, ui.SOFT, rows=2)
        else:
            ui.paragraph(sh, NOTE_BOTTOM - ui.LINE, "Ready: Done accepts.", ui.FOCUS, rows=1)
        ui.keys(sh, (("A", "<"), ("B", VERB.get(self.at(), "TYPE")), ("C", ">"), ("HOME", "EXIT")))
        sh.present()

    def _draw_confirm(self, sh):
        ui.screen(sh, "Discard?", rail=ui.DANGER)
        y = ui.paragraph(sh, ui.BODY_Y + 4, "Leave %s and discard what you typed?" % self.title, ui.TEXT, rows=3)
        ui.paragraph(sh, y + 6, "%d characters. Nothing is saved." % self._n, ui.SOFT, rows=2)
        ui.keys(sh, (("A", "KEEP"), ("B", "DISCARD"), ("C", "KEEP")), danger="B")
        sh.present()


# ---- presets ----

def wifi_key(title="Wi-Fi key", value="", done=None, cancel=None):
    """A WPA2 key: hidden, empty (open network), 8-63 printable characters
    or 64 hex digits, as zeniba_wifi.save() accepts."""
    return Keyboard(title, value, limit=KEY_HEX, secret=True, validate=wpa2_problem, limit_for=wpa2_limit,
                    done=done, cancel=cancel)


def ssid(title="Network name", value="", done=None, cancel=None):
    """A network name typed by hand: 1-32 printable characters."""
    return Keyboard(title, value, limit=SSID_MAX, validate=ssid_problem, done=done, cancel=cancel)


def name(title="Name", value="", limit=26, done=None, cancel=None):
    """A name: anything but blank, at most limit characters."""
    return Keyboard(title, value, limit=limit, validate=name_problem, done=done, cancel=cancel)

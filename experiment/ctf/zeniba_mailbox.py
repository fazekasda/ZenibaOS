# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS CTF06: the wearer's side of the CTF mailbox, a shell extension
# frozen into the CTF badge image after zeniba_ctfstore, which owns the
# records (docs/ctf-mailbox.md).
#
#   foreground of the package "citizen"
#             gets one Mailbox as "zeniba_mailbox" once its start() has
#             returned, and EV_STORE (0x4230) with 0. No other package gets
#             it, and no worker: a visitor's request reaches the worker of
#             the package ctf, which can only append.
#   settings  the page "Citizen inbox" sets, changes and resets the PIN.
#
# Everything here runs on core 0: in a callback of Citizen, on the page or
# in the "step" hook. No log line has text of a message, a PIN or its hash.
#
# Errors: OSError(EINVAL) malformed argument, EACCES not unlocked, EPERM no
# PIN, ENOENT no such message, ENODEV volume not mounted. EIO means that a
# record is damaged or a write failed: read again. A MemoryError means that
# nothing was written.
import binascii
import hashlib
import os
import time

import zeniba_ctfstore as cs
import zeniba_prefs as zp
import zeniba_shell
import zeniba_ui as ui

PACKAGE = "citizen"
NAME = "zeniba_mailbox"
EV_MAIL = 0x4231
FG = cs.FG
RUNNING = 2

PIN_MIN, PIN_MAX = 4, 8
KEYS = (("U", 0x02), ("D", 0x01), ("A", 0x10), ("B", 0x08))
C, HOME = 0x04, 0x20
TRIES = 5
LOCKOUT_MS = 5 * 60 * 1000
OPEN_MS = 60 * 1000

EPERM = 1
KNOWN = (EPERM, cs.ENOENT, cs.EACCES, cs.ENODEV, cs.EINVAL)
NO_MEMORY = MemoryError()  # as in zeniba_ctfstore, for core 0

_diff = time.ticks_diff


def _ticks():
    return zeniba_shell._ticks()


def _refuse(code):
    cs._refuse(code, cs.FAILED if code == cs.EIO else NO_MEMORY)


def _do(fn, *args):
    """A call's work. It ends in a value or in an error of the list above,
    never in the exception that both cores share."""
    try:
        return fn(*args)
    except OSError as e:
        code = cs._errno(e)
        if code not in KNOWN:
            code = cs.EIO
    except MemoryError:
        code = 0
    if code:
        _refuse(code)
    raise NO_MEMORY


# ---- the PIN ----
#
# _until is the end of a period in which five wrong attempts in a row lock
# the inbox, or None. It starts with every boot and with the fifth attempt.
# The "step" hook ends it, long before ticks_diff() can wrap.
_until = [None]


def _pin(s):
    return type(s) is str and PIN_MIN <= len(s) <= PIN_MAX and all(c in "UDAB" for c in s)


def _hash(salt, pin):
    return binascii.hexlify(hashlib.sha256((salt + pin).encode()).digest()).decode()


def _period():
    """Milliseconds left of the period, or 0."""
    if _until[0] is not None:
        left = _diff(_until[0], _ticks())
        if left > 0:
            return left
        _until[0] = None
    return 0


def _count(box, right):
    """In one _commit(): a failure between the two is EIO as well."""
    cs.put_mailbox(box)
    if right:
        box[cs.PIN][2] = 0
        cs.put_mailbox(box)


def attempt(pin):
    """0 for the right PIN, -1 for a wrong one, or the milliseconds until
    the next attempt. The attempt is on flash before its result is known."""
    box = cs.mailbox()
    rec = box[cs.PIN]
    if rec is None:
        raise OSError(EPERM)
    left = _period()
    if rec[2] >= TRIES:
        if left:
            return left
        rec[2] = 0
    right = _hash(rec[0], pin) == rec[1]
    rec[2] += 1
    if rec[2] >= TRIES:
        _until[0] = time.ticks_add(_ticks(), LOCKOUT_MS)
    cs._commit(_count, box, right)
    return 0 if right else -1


def set_pin(pin):
    box = cs.mailbox()
    salt = binascii.hexlify(os.urandom(8)).decode()
    box[cs.PIN] = [salt, _hash(salt, pin), 0]
    cs._commit(cs.put_mailbox, box)


def _shrink(box):
    cs.put_mailbox(box)  # from here on its other messages do not exist
    cs.sweep(box)


def reset():
    """Deletes the PIN and every message, also those of a damaged index."""
    try:
        box = cs.mailbox()
        old = box[cs.OLD] + [m[4] for m in box[cs.MSGS]]
        box = [1, box[cs.MIDS], [], old[-cs.SUBS:], None]
    except OSError as e:
        if cs._errno(e) != cs.EIO:
            raise
        box = [1, 1, [], [], None]
    cs._commit(_shrink, box)


# ---- messages ----


def _find(box, mid):
    for i, m in enumerate(box[cs.MSGS]):
        if m[0] == mid:
            return i
    raise OSError(cs.ENOENT)


def _list(offset, limit):
    msgs = cs.mailbox()[cs.MSGS]
    msgs.reverse()
    return [[m[0], m[1] == 1, m[2] & 1 == 1, m[2] & 2 == 2] for m in msgs[offset:offset + limit]]


def _message(mid):
    box = cs.mailbox()
    m = box[cs.MSGS][_find(box, mid)]
    limit = cs.CONTACT_MAX + 1 + cs.NOTE_MAX
    body = cs._read(cs.mail_file(mid), limit)
    if body is None or len(body) > limit or binascii.crc32(body) & 0xFFFFFFFF != m[3]:
        raise OSError(cs.EIO)
    contact, note = body.decode().split("\n", 1)
    return note, contact


def _mark(mid):
    box = cs.mailbox()
    m = box[cs.MSGS][_find(box, mid)]
    if m[1]:
        m[1] = 0
        cs._commit(cs.put_mailbox, box)


def _delete(mid):
    box = cs.mailbox()
    m = box[cs.MSGS].pop(_find(box, mid))
    box[cs.OLD] = (box[cs.OLD] + [m[4]])[-cs.SUBS:]
    cs._commit(_shrink, box)


class Mailbox:
    """One per instance of Citizen. Its unlock ends with it."""

    EV_STORE = cs.EV_STORE
    EV_MAIL = EV_MAIL

    def __init__(self):
        self._t = None  # when an unlocked call last came, or None
        self._watch = None

    def unread(self):
        return _do(cs.unread)

    def watch(self, count):
        if type(count) is not int:
            _refuse(cs.EINVAL)
        self._watch = count

    def unwatch(self):
        self._watch = None

    def has_pin(self):
        return _do(cs.mailbox)[cs.PIN] is not None

    def unlock(self, pin):
        self._t = None
        if not _pin(pin):
            _refuse(cs.EINVAL)
        r = _do(attempt, pin)
        if r == 0:
            self._t = _ticks()
        return r

    def lock(self):
        self._t = None

    def _gate(self, *numbers):
        """Refuses a locked call. Another one starts the 60 seconds again."""
        now = _ticks()
        if self._t is None or not 0 <= _diff(now, self._t) < OPEN_MS:
            self._t = None
            _refuse(cs.EACCES)
        self._t = now
        for n in numbers:
            if type(n) is not int or n < 0:
                _refuse(cs.EINVAL)

    def list(self, offset, limit):
        self._gate(offset, limit)
        return _do(_list, offset, limit)

    def read(self, mid):
        self._gate(mid)
        return _do(_message, mid)

    def mark(self, mid):
        self._gate(mid)
        _do(_mark, mid)

    def delete(self, mid):
        self._gate(mid)
        _do(_delete, mid)


# ---- the Settings page ----

MODE = "citizeninbox"
MENU, OLD, NEW, AGAIN, RESET = range(5)
TITLES = ("CITIZEN INBOX", "OLD PIN", "NEW PIN", "NEW PIN AGAIN", "DELETE ALL?")


class Page:
    """Sets, changes and resets the PIN. The buttons of a PIN are not shown,
    and what was entered is forgotten when the page closes or nobody presses
    a button for OPEN_MS."""

    def __init__(self):
        self.close()

    had = False  # whether a PIN was set when this change began

    def close(self, text="", good=False):
        self.stage, self.sel = MENU, 0
        self.pin = self.first = ""
        self.text, self.good = text, good

    def look(self):
        """[whether a PIN is set, unread, messages], or None."""
        try:
            box = _do(cs.mailbox)
            return [box[cs.PIN] is not None, _do(cs.unread), len(box[cs.MSGS])]
        except (OSError, MemoryError):
            return None

    @staticmethod
    def count(now):
        return "Cannot read the messages" if now is None else "Messages %d, unread %d" % (now[2], now[1])

    def draw(self, sh):
        stage, now = self.stage, self.look()
        ui.screen(sh, TITLES[stage], rail=ui.DANGER if stage == RESET else ui.PANEL)
        if stage == RESET:
            ui.paragraph(sh, 30, "This deletes the PIN and every message.\n" + self.count(now), ui.TEXT, 4)
            ui.keys(sh, (("A", "DELETE"), ("C", "BACK")), danger="A")
        elif stage == MENU:
            ui.status(sh, self.count(now))
            ui.row(sh, ui.BODY_Y + 4, "Change PIN" if now is None or now[0] else "Set PIN", selected=self.sel == 0)
            ui.row(sh, ui.BODY_Y + 4 + ui.ROW, "Reset PIN and messages", selected=self.sel == 1)
            if self.text:
                ui.message(sh, self.text, self.good, 3, ui.KEYS_Y - 1)
            else:
                ui.paragraph(sh, ui.DETAIL_Y - ui.LINE, "Citizen asks for the PIN before it shows a message."
                             if self.sel == 0 else "For a forgotten PIN. Deletes every message too.", rows=3)
            ui.keys(sh, (("A", "OPEN"), ("C", "BACK")))
        else:
            ui.status(sh, "%d to %d presses" % (PIN_MIN, PIN_MAX), "%d" % len(self.pin))
            sh.text(ui.X + 12, 44, "*" * len(self.pin), ui.FOCUS, 2)
            if self.text:
                ui.message(sh, self.text, self.good, 3, ui.KEYS_Y - 1)
            else:
                ui.paragraph(sh, ui.DETAIL_Y, "Up, Down, A and B are the PIN. HOME: exit")
            ui.keys(sh, (("C", "BACK" if len(self.pin) < PIN_MIN else "DONE"),))
        sh.present()

    def key(self, sh, keys):
        if keys & HOME:
            self.close()
            return sh.open_launcher("")
        stage = self.stage
        if stage == RESET:
            if keys & C:
                self.close()
            elif keys & 0x10:
                self.finish(sh, "reset", reset, "PIN and messages deleted.")
        elif stage == MENU:
            if keys & C:
                self.close()
                return zp.back(sh)
            self.text = ""
            if keys & 0x03:
                self.sel ^= 1
            elif keys & 0x10:
                if self.sel:
                    self.stage = RESET
                else:
                    now = self.look()
                    if now is None:
                        self.text, self.good = "Cannot read the PIN.", False
                    else:
                        self.had = now[0]  # for the text of a failure
                        self.stage = OLD if self.had else NEW
        elif keys & C:
            if len(self.pin) < PIN_MIN:
                self.close()
            else:
                self.entered(sh, stage)
        else:
            self.text = ""
            for c, k in KEYS:
                if keys & k and len(self.pin) < PIN_MAX:
                    self.pin += c

    def entered(self, sh, stage):
        pin, self.pin = self.pin, ""
        if stage == NEW:
            self.first, self.stage = pin, AGAIN
        elif stage == AGAIN:
            if pin == self.first:
                self.finish(sh, "PIN", lambda: set_pin(pin), "PIN saved.")
            else:
                self.first, self.stage = "", NEW
                self.text, self.good = "The two differ. Enter the new PIN.", False
        else:
            try:
                r = _do(attempt, pin)
            except (OSError, MemoryError) as e:
                return self.failed(sh, "old PIN", e)
            if r == 0:
                self.stage = NEW
            else:
                self.text, self.good = "Wrong PIN." if r < 0 else "Locked for %d s." % (r // 1000 + 1), False

    def finish(self, sh, what, fn, text):
        try:
            _do(fn)
        except (OSError, MemoryError) as e:
            return self.failed(sh, what, e)
        self.close(text, True)

    def failed(self, sh, what, e):
        # After an error the change may be on flash or not.
        new = "the old and the new PIN" if self.had else "the new PIN"
        self.close("Failed. Try %s." % (new if what == "PIN" else "again"))
        sh.log("citizen inbox: %s: %r" % (what, e))


_PAGE = Page()


def _open(sh, keys):
    _PAGE.close()
    sh.open_screen(MODE)


def _detail(sh):
    now = _PAGE.look()
    return _PAGE.count(now) + ("" if now is None else ". PIN set" if now[0] else ". No PIN")


# ---- the hooks ----

_hand = [0, 0, None]  # as zeniba_ctfstore.hand() keeps it


def expire(sh):
    if cs.gone(sh, FG, _hand):
        _hand[2].lock()
        _hand[2] = None


def step(sh):
    expire(sh)
    _period()
    if _PAGE.stage and (sh.mode != MODE or sh.idle_ms() >= OPEN_MS):
        _PAGE.close()
        sh.dirty = True
    gen = cs.hand(sh, FG, PACKAGE, NAME, _hand, Mailbox)
    box = _hand[2]
    if box is None:
        return
    running = sh.z.phase(FG) == RUNNING
    if box._t is not None and (not running or _diff(_ticks(), box._t) >= OPEN_MS):
        box.lock()  # the 60 seconds, and a held app; HOME has locked already
    if gen and running and box._watch is not None:
        try:
            if cs.unread() == box._watch:
                return
        except Exception:  # noqa: BLE001 - the app asks and gets the error
            pass
        if sh.z.post(FG, gen, EV_MAIL, 0) != cs.FULL:
            box._watch = None


def attach(sh):
    _hand[0], _hand[1], _hand[2] = 0, 0, None
    _until[0] = time.ticks_add(_ticks(), LOCKOUT_MS)
    _PAGE.close()
    sh.on("notice", lambda n: expire(sh))
    sh.on("step", lambda: step(sh))
    sh.add_screen(MODE, _PAGE)
    zp.SHORT["Citizen inbox"] = "inbox"
    zp.add_page(sh, 70, "Citizen inbox", _open, _detail)
    real = sh.home

    def home(gen):
        # Here and not in step(): with HOME and A in one poll the launcher
        # resumes the app before the next step.
        box = _hand[2]
        if box is not None:
            box.lock()
        return real(gen)

    sh.home = home

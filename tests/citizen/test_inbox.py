# SPDX-License-Identifier: Apache-2.0
#
# The envelope on the name card and the wearer's inbox (apps/citizen/inbox.py,
# docs/ctf-citizen.md) under the shell as tufty2350-ctf has it: the real app,
# the real store and mailbox on the fake flash, and every V1 extension.
# experiment/launcher/test/run.py starts it:
#
#   micropython -X heapsize=96M test_inbox.py <src> <fakes> <volumes test dir>
#
# The buttons go through the shell. Messages are stored by the function that
# the worker's requests run. What a screen says comes from the frames that
# were presented, and every one of them must fit the panel. What the app
# still has comes from a walk over its variables.
#
# The clock is virtual and all text is made up. After the three arguments,
# names of cases run only those. Prints "test_inbox: ok".
import gc
import io
import sys

SRC = sys.argv[1]


def _read(path):
    with open(path, "rb") as f:
        return f.read()


CITIZEN = ("app.json", "cart.py", "circuit.py", "cqr.py", "ctf.py", "escape.py", "inbox.py", "jersey10.bin", "main.py",
           "runner.py", "settings.py")
# Read now, while the host root is still mounted.
FILES = dict([("apps/citizen/" + n, _read(SRC + "/apps/citizen/" + n)) for n in CITIZEN])

import shellkit as k  # noqa: E402
from shellkit import A, B, BASE, C, DOWN, FG, HOME, UP, WK, board, check, h, z, zdc  # noqa: E402

V1 = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")
k.EXTRA = k.EXTRA + V1 + ("zeniba_wifi_page", "zeniba_keyboard", "zeniba_display", "zeniba_device",
                          "zeniba_power_page", "zeniba_time_page", "zeniba_profile", "zeniba_system",
                          "zeniba_ctfstore", "zeniba_mailbox")

EIO, ENOENT, ENODEV, MEMORY = 5, 2, 19, "memory"
WHITE, DARK = 0xFFFF, 0x0080
KEYS = {"U": UP, "D": DOWN, "A": A, "B": B}
PIN = "UDAB"
NAME = "PIXEL"
NOTE = "Zebrafish note"
CONTACT = "quagga@example.org"
# What must be on no screen and in no variable once the inbox is hidden.
SECRETS = ("Zebrafish", "quagga", "okapi", "meet me at", "WWWW")
LONG = ("Zebrafish note: meet me at the bar after the talk.\n\nCafé ü naïve end\n" +
        "W" * 34 + "\n1\n2\n3\n4\n5\n6\n7\n8\n9")
LINES = ["CONTACT:", CONTACT, "", "NOTE:", "Zebrafish note: meet me at", "the bar after the talk.", "",
         "Caf? ? na?ve?end", "W" * 26, "W" * 8] + [str(n) for n in range(1, 10)]

FILES["apps/citizen/settings.json"] = b'{"name": "PIXEL", "topics": ["ONE"], "motion": false, "contacts": []}'
# The worker of the package ctf, which alone gets the store.
FILES["apps/ctf/app.json"] = b'{"name": "CTF Controls", "worker": "worker.py"}'
FILES["apps/ctf/worker.py"] = b"""OUT = []


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    import zeniba_ctfstore as st
    if arg:
        try:
            OUT.append(st.result(arg))
        except OSError as e:
            OUT.append(e.errno)
"""


# ---- the clock, and a shell without the mailbox ----


class Clock:
    def ticks_ms(self):
        return z._ticks_ms()

    def ticks_add(self, t, ms):
        return t + ms

    def ticks_diff(self, a, b):
        return a - b


_launch = z._launch


def launch(slot, gen, app):
    r = _launch(slot, gen, app)
    mods = z.modules(slot)
    if slot == FG and "main" in mods and hasattr(mods["main"], "APP"):
        mods["main"].time = Clock()
    return r


z._launch = launch
_detail = z._detail


def detail(e):
    """An app that stops says why in the log."""
    sys.print_exception(e)
    return _detail(e)


z._detail = detail

with_mailbox = [True]
_fresh = k._fresh


def fresh(b):
    """A V1 image: the module is there, the shell does not attach it."""
    _fresh(b)
    if not with_mailbox[0]:
        sys.modules["zeniba_mailbox"].attach = lambda sh: None


k._fresh = fresh


# ---- the panel ----


class Recorder:
    def __init__(self):
        self.ops = []

    def fill(self, *a):
        self.ops.append(("fill",) + a)

    def text(self, *a):
        self.ops.append(("text",) + a)


def drawing(function, *args):
    r = Recorder()
    function(r, *args)
    return r.ops


sys.path.insert(0, SRC + "/apps/citizen")
sys.modules["_zeniba"] = type("Files", (), {"read": staticmethod(lambda n: FILES["apps/citizen/" + n])})
import cart  # noqa: E402

CARD = drawing(cart.card, NAME, "ONE", 0)
QUIET = drawing(cart.quiet, NAME)


def envelope(n):
    return CARD + drawing(cart.envelope, n)


sys.modules["_zeniba"] = z
sys.path.pop(0)
del sys.modules["cart"]


def box_of(op):
    return op[1], op[2], op[1] + (len(op[3]) * 6 - 1) * op[4], op[2] + 7 * op[4]


class Panel:
    """Stands in for present(). Keeps the app's last frame and checks each."""

    def __init__(self):
        self.real = board.present
        self.ops = []
        self.seen = []  # the texts of every frame of the app
        self.bad = []

    def words(self):
        return [op[3] for op in self.ops if op[0] == "text"]

    def present(self, vsync=False):
        cur = z.current()
        if cur is None or cur[0] != FG or not hasattr(z.modules(FG).get("main"), "APP"):
            return self.real(vsync)
        self.ops = ops = list(board._state["ops"])
        texts = [op for op in ops if op[0] == "text"]
        self.seen.append([op[3] for op in texts])
        for i, op in enumerate(texts):
            x0, y0, x1, y1 = box_of(op)
            s = op[3]
            if s and (x0 < 0 or y0 < 0 or x1 > 160 or y1 > 120):
                self.bad.append("%r does not fit" % s)
            if [c for c in s if not " " <= c <= "~"]:
                self.bad.append("%r is not ASCII" % s)
            for other in texts[:i]:
                a = box_of(other)
                if s and other[3] and x0 < a[2] and a[0] < x1 and y0 < a[3] and a[1] < y1:
                    self.bad.append("%r is on %r" % (s, other[3]))
        del board._state["frames"][:]
        return self.real(vsync)


PANEL = Panel()


def words():
    return PANEL.words()


def sees(*parts):
    all = " ".join(words())
    return not [p for p in parts if p not in all]


def see(what, *parts):
    check(sees(*parts), "%s: %r (%r)" % (what, parts, words()))


def secret(texts):
    """The secrets that are in one of the texts."""
    return [s for s in SECRETS for t in texts if s in t]


def held():
    """Every str that the app's modules and objects can still reach."""
    out, seen = [], set()
    todo = [z.modules(FG)[n] for n in ("main", "inbox") if n in z.modules(FG)]
    while todo:
        o = todo.pop()
        if isinstance(o, str):
            out.append(o)
            continue
        if id(o) in seen or isinstance(o, (int, bytes, type(None))):
            continue
        seen.add(id(o))
        if isinstance(o, (list, tuple, set)):
            todo.extend(o)
        elif isinstance(o, dict):
            todo.extend(o.keys())
            todo.extend(o.values())
        else:
            for name in dir(o):
                if name.startswith("__") or name == "b":
                    continue
                v = getattr(o, name, None)
                if not callable(v) and not type(v) is type(sys):
                    todo.append(v)
    return out


# ---- the wearer ----


def boot(messages=(), pin=PIN, mailbox=True, files=None):
    """The badge with its messages and Citizen in front."""
    with_mailbox[0] = mailbox
    h.make_private()
    f = dict(BASE)
    f.update(FILES)
    f.update(files or {})
    k.volume(f, (None, "ctf"))
    board.present = PANEL.present
    sh = k.shell()
    k.run(sh, 100)
    if pin:
        mb().set_pin(pin)
    for note, contact in messages:
        send(sh, note, contact)
    del PANEL.seen[:]
    open_app(sh, "Model Citizens")
    return sh


def mb():
    return sys.modules["zeniba_mailbox"]


def cs():
    return sys.modules["zeniba_ctfstore"]


sent = [0]


def send(sh, note=NOTE, contact=CONTACT):
    sent[0] += 1
    r = cs().mail_append([True, 50], note, contact, "%016x" % sent[0])
    k.run(sh, 60)
    return r


def open_app(sh, label):
    if sh.mode == "app":
        k.press(sh, HOME)
    check(k.select(sh, label), "%s is listed" % label)
    k.press(sh, A)
    k.run(sh, 100)


def wait(sh, ms):
    """k.run() for a longer time: leaps to the next timer."""
    end = z._ticks_ms() + ms
    while z._ticks_ms() < end:
        now = z._ticks_ms()
        until = min([end, now + 250] + [t[2] for t in z._s["timers"].values() if not t[5]])
        if until - now > 5:
            z._advance(until - now - 5)
        k.run(sh, 5)


def tap(sh, *masks):
    for mask in masks:
        k.press(sh, mask)
        k.run(sh, 40)


def app():
    return z.modules(FG)["main"].APP


def view():
    return app().view


def box():
    return z.modules(FG)["zeniba_mailbox"]


def locked():
    b = z.modules(FG).get("zeniba_mailbox") if z.modules(FG) else None
    return b is None or b._t is None


def card(sh):
    """To the name card from wherever Citizen is."""
    if app().screen != 1:
        k.press(sh, HOME)
        open_app(sh, "Model Citizens")
    if app().screen == 6:  # the break
        tap(sh, C)


def inbox(sh):
    """To the inbox: the name card, then the last entry of Games."""
    card(sh)
    tap(sh, B, UP, B)


def enter(sh, pin, done=True):
    for c in pin:
        tap(sh, KEYS[c])
    if done:
        tap(sh, C)


def unlock(sh, pin=PIN):
    inbox(sh)
    enter(sh, pin)


def chosen():
    """The number of the marked message."""
    for op in PANEL.ops:
        if op[0] == "text" and op[-1] == DARK and op[3].startswith("#"):
            return int(op[3][1:])
    return None


def done(sh):
    check(PANEL.bad == [], "every frame fits (%r)" % (PANEL.bad[:3],))
    del PANEL.bad[:]
    lines = " ".join(sh.logged.lines) + repr(sh.events)
    check(not secret([lines]) and PIN not in lines, "no text, contact or PIN in a log or an event")
    h.down()


def part(name):
    print("-- " + name)


def hidden(what):
    """Nothing of a message is left on the screen or in the app."""
    check(not secret(words()), "%s: nothing of a message on the screen (%r)" % (what, words()))
    left = secret(held())
    check(not left, "%s: nothing of a message in the app (%r)" % (what, left))
    check(locked(), "%s: the inbox is locked" % what)


def alive(sh):
    check(z.occupant(FG) and z.phase(FG) == k.RUNNING and sh.mode == "app", "Citizen still runs")


# ---- cases ----


def case_none():
    h.case("an image without the mailbox")
    sh = boot(pin=None, mailbox=False)
    check(PANEL.ops == CARD and "zeniba_mailbox" not in z.modules(FG), "the card as it always is")
    tap(sh, B)
    see("four entries", "1/4", "ESCAPE")
    tap(sh, UP)
    see("the CTF is the last", "4/4", "THE FLAG", "B PLAY")
    tap(sh, A)
    check(z.post(FG, z.occupant(FG), 0x4230, 0) == 0, "another service's EV_STORE")
    k.run(sh, 50)
    check(z.post(FG, z.occupant(FG), 0x4231, 0) == 0, "and a stray EV_MAIL")
    k.run(sh, 50)
    alive(sh)
    check(PANEL.ops == CARD and app().box is None and "inbox" not in z.modules(FG), "change nothing")
    done(sh)


def case_card():
    h.case("the envelope")
    sh = boot()
    check(app().box is not None and PANEL.ops == CARD, "with no message the card is as without the mailbox")
    watched = []
    b = box()
    real = b.watch
    b.watch = lambda n: (watched.append(n), real(n))
    calls = [0]
    count = cs().unread

    def counted():
        calls[0] += 1
        return count()

    cs().unread = counted
    send(sh)
    check(PANEL.ops == envelope(1), "a message that arrives: the envelope and 1, nothing else (%r)" % (words(),))
    check(watched == [1], "one watch with the count that was read (%r)" % (watched,))
    send(sh, "", "okapi@example.org")
    check(PANEL.ops == envelope(2) and watched == [1, 2], "and 2 (%r)" % (watched,))
    before = (calls[0], len(PANEL.seen))
    wait(sh, 20000)
    # The shell's step asks the count for the notice. The app asks nothing.
    check(len(PANEL.seen) == before[1] and watched == [1, 2], "a still card draws and arms nothing")
    check(not secret(held()), "no text, contact or preview came with it")
    part("not in a game, on the break or in the menu")
    tap(sh, C)
    check(PANEL.ops == QUIET, "the break shows the name alone (%r)" % (words(),))
    send(sh)
    check(PANEL.ops == QUIET and b._watch is None, "a message during a break shows nothing and is not watched")
    tap(sh, C)
    check(PANEL.ops == envelope(3), "back on the card it is 3 (%r)" % (words(),))
    tap(sh, B)
    check("3" not in words() and b._watch is None, "the menu has none (%r)" % (words(),))
    tap(sh, B)
    check(app().game is not None and "3" not in words(), "and no game")
    send(sh)
    check("4" not in words(), "also not for a new message")
    tap(sh, C, C)
    check(PANEL.ops == envelope(4), "then 4 (%r)" % (words(),))
    part("HOME and back")
    k.press(sh, HOME)
    send(sh)
    check(b._watch == 4 or b._watch is None, "the held app is not told")
    open_app(sh, "Model Citizens")
    check(PANEL.ops == envelope(5), "on resume it reads the count again (%r)" % (words(),))
    part("a count that cannot be read")
    real_list = cs().unread

    def broken():
        raise OSError(EIO)

    cs().unread = broken
    del watched[:]
    tap(sh, C, C)
    check(PANEL.ops == CARD and watched == [], "no envelope and no watch (%r, %r)" % (words(), watched))
    send(sh)
    cs().unread = real_list
    tap(sh, C, C)
    check(PANEL.ops == envelope(6) and watched == [6], "the next time it works (%r)" % (watched,))
    alive(sh)
    b.watch = real
    cs().unread = count
    done(sh)


def case_pin():
    h.case("no PIN and the lockout")
    sh = boot(messages=[(NOTE, CONTACT)], pin=None)
    check(PANEL.ops == envelope(1), "the envelope needs no PIN")
    inbox(sh)
    see("without a PIN", "NO PIN SET", "SET IT IN SETTINGS", "CITIZEN INBOX", "A BACK", "C HIDE")
    check(not secret(words()) and "#1" not in words(), "and nothing about the messages")
    tap(sh, A)
    see("A goes back", "GAMES", "CITIZEN", "INBOX", "5/5", "B OPEN", "OPENS WITH YOUR PIN")
    part("the PIN screen")
    tap(sh, A)
    mb().set_pin(PIN)
    inbox(sh)
    see("locked", "INBOX LOCKED", "ENTER YOUR PIN", "C BACK")
    check(not secret(words()) and "#1" not in words() and "1" not in words(), "nothing about the messages")
    enter(sh, "UDA", False)
    see("a star for each press", "***", "C BACK")
    check("****" not in words(), "three")
    tap(sh, C)
    see("fewer than four and C goes back", "GAMES", "5/5")
    check(box().unlock("AAAA") == -1, "which was no attempt: four more are free")
    box().lock()
    tap(sh, B)
    see("opened again", "INBOX LOCKED")
    enter(sh, "UUUUDDDDA", False)
    see("eight stars at most", "********", "C DONE")
    check("*********" not in words(), "no ninth")
    part("wrong PINs")
    tap(sh, C)
    see("wrong", "WRONG PIN.", "INBOX LOCKED")
    check("*" not in "".join(words()), "the stars are gone")
    for _ in range(3):
        enter(sh, "BBBB")
        see("wrong again", "WRONG PIN.")
    enter(sh, "BBBB")  # the fifth
    enter(sh, PIN)
    see("locked out, also with the right one", "LOCKED. 5 MIN LEFT.")
    check("#1" not in words(), "and nothing shows")
    wait(sh, 3 * 60000)
    check(PANEL.ops[0] and app().screen == 1, "the PIN screen gives way to the card after its minute")
    inbox(sh)
    enter(sh, PIN)
    see("minutes are counted down", "MIN LEFT.")
    wait(sh, 2 * 60000 + 10000)
    inbox(sh)
    enter(sh, PIN)
    see("then the right one opens", "INBOX", "NEW", "#1", "NOTE+CONTACT", "A BACK", "B OPEN", "C HIDE")
    tap(sh, C)
    hidden("C on the list")
    done(sh)


def case_read():
    h.case("the list, a note and marking as read")
    sh = boot(messages=[("", "okapi@example.org"), ("Zebrafish only", ""), (LONG, CONTACT)])
    check(PANEL.ops == envelope(3), "three unread")
    unlock(sh)
    see("newest first with its kind", "#3", "NOTE+CONTACT", "#2", "NOTE", "#1", "CONTACT", "1/3")
    words_ = words()
    check(words_.index("#3") < words_.index("#2") < words_.index("#1"), "in this order (%r)" % (words_,))
    check(words_.count("NEW") == 3 and chosen() == 3, "all unread, the newest selected (%r)" % (words_,))
    check(not secret(words()), "the list shows no text")
    tap(sh, B)
    seen = []
    top = lambda: words()[2:2 + min(8, len(LINES))]
    check(words()[0] == "#3" and words()[1] == "1-8/19", "the header (%r)" % (words()[:2],))
    check(words()[2:10] == [s for s in LINES[:8]], "the first lines (%r)" % (words(),))
    heads = [op[3] for op in PANEL.ops if op[0] == "text" and op[-1] == 0xFDC7 and op[3].endswith(":")]
    check(heads == ["CONTACT:", "NOTE:"], "the labels are our own colour (%r)" % (heads,))
    for _ in range(5):
        tap(sh, DOWN)
    check(words()[1] == "12-19/19" and words()[2:10] == LINES[11:], "DOWN to the end and no further (%r)" % (words(),))
    tap(sh, UP, UP, UP, UP, UP)
    check(words()[2:10] == LINES[:8], "UP to the start (%r)" % (words(),))
    check(box().unread() == 2, "it is marked as read")
    tap(sh, A)
    see("back in the list", "1/3", "#3")
    check(words().count("NEW") == 2 and chosen() == 3, "two are unread (%r)" % (words(),))
    part("note only, contact only")
    tap(sh, DOWN)
    tap(sh, B)
    check(words()[0] == "#2" and words()[1] == "" and words()[2:4] == ["NOTE:", "Zebrafish only"], "no contact (%r)" % (words(),))
    tap(sh, A, DOWN, B)
    check(words()[0] == "#1" and words()[2:4] == ["CONTACT:", "okapi@example.org"], "no note (%r)" % (words(),))
    check(box().unread() == 0, "all read")
    tap(sh, A, A)
    see("A leaves the inbox", "GAMES", "5/5")
    check(locked(), "and locks it")
    tap(sh, A)
    check(PANEL.ops == CARD, "no envelope with nothing unread (%r)" % (words(),))
    done(sh)


def case_pages():
    h.case("0, 1 and 50 messages, and one that arrives")
    sh = boot()
    unlock(sh)
    see("none", "NO MESSAGES.", "A BACK")
    tap(sh, B, UP, DOWN)
    alive(sh)
    send(sh)
    see("one arrives while the list is shown", "#1", "NEW", "1/1")
    check(chosen() == 1, "and is selected")
    part("fifty")
    for n in range(48):
        send(sh, "", "n%d@example.org" % n)
    check(chosen() == 1 and sees("49/49"), "the selection stays on its message as others arrive (%r)" % (words(),))
    send(sh)
    check(chosen() == 1 and sees("50/50"), "also the last page (%r)" % (words(),))
    tap(sh, DOWN)
    check(chosen() == 50 and sees("1/50") and len([w for w in words() if w.startswith("#")]) == 6,
          "DOWN wraps to the newest, six rows (%r)" % (words(),))
    tap(sh, UP)
    check(chosen() == 1 and sees("50/50"), "UP wraps to the oldest")
    tap(sh, UP, UP)
    check(chosen() == 3, "up through a page (%r)" % (words(),))
    tap(sh, DOWN, DOWN, DOWN)
    check(chosen() == 50, "and down")
    for n in range(6):
        tap(sh, DOWN)
    check(chosen() == 44 and sees("7/50") and "#44" in words() and "#50" not in words(), "the second page (%r)" % (words(),))
    check(box().unread() == 50, "the mailbox is full")
    tap(sh, A, A)
    check(PANEL.ops == envelope(50), "50 on the card (%r)" % (words(),))
    done(sh)


def case_delete():
    h.case("delete needs two presses")
    sh = boot(messages=[(NOTE, CONTACT)] * 3)
    unlock(sh)
    tap(sh, DOWN, B)
    see("the message", "#2")
    tap(sh, B)
    see("a question", "#2", "DELETE IT?", "PRESS UP TO DELETE.", "A BACK")
    check(len(mb().cs.mailbox()[2]) == 3, "one press deletes nothing")
    check(not secret(words()), "the question has no text of it")
    for mask in (B, B, DOWN):
        tap(sh, mask)
    check(len(mb().cs.mailbox()[2]) == 3 and sees("DELETE IT?"), "nor a second press of the same button")
    tap(sh, A)
    see("A goes back to the note", "#2", "NOTE:")
    check(len(mb().cs.mailbox()[2]) == 3, "nothing is gone")
    tap(sh, B)
    send(sh)  # while the question is shown
    tap(sh, UP)
    see("the message that was asked about is gone", "3/3")
    check([m[0] for m in mb().cs.mailbox()[2]] == [1, 3, 4] and chosen() == 1,
          "and the older one is selected (%r, %r)" % ([m[0] for m in mb().cs.mailbox()[2]], words()))
    part("delete the last one")
    tap(sh, B, B, UP)
    check(chosen() == 3 and [m[0] for m in mb().cs.mailbox()[2]] == [3, 4], "the oldest: the one before is selected")
    tap(sh, UP, B, B, UP)
    check(chosen() == 3 and sees("1/1"), "the newest: the next is (%r)" % (words(),))
    tap(sh, B, B, UP)
    see("none is left", "NO MESSAGES.")
    hidden("after the last one") if False else check(not secret(held()), "no text is kept")
    done(sh)


def case_damaged():
    h.case("damaged records and errors")
    sh = boot(messages=[(NOTE, CONTACT)] * 3)
    with open(mb().cs.mail_file(2), "wb") as f:
        f.write(b"damaged")
    unlock(sh)
    tap(sh, DOWN, B)
    see("a damaged message", "DAMAGED", "CANNOT BE", "A LIST", "B DELETE")
    tap(sh, A)
    see("A goes back", "#2", "2/3")
    tap(sh, B, B)
    see("B asks", "#2", "DELETE IT?")
    tap(sh, UP)
    see("and it can be deleted", "2/2")
    check([m[0] for m in mb().cs.mailbox()[2]] == [1, 3] and chosen() == 1, "the others stay")
    part("EIO, ENODEV, ENOENT, memory")

    def fails(name, error):
        real = getattr(mb(), name)

        def broken(*a):
            raise MemoryError() if error == MEMORY else OSError(error)

        setattr(mb(), name, broken)
        return lambda: setattr(mb(), name, real)

    def again(what, *parts):
        see(what, *parts)
        check(not secret(words()) and not secret(held()), "%s: no text" % what)
        alive(sh)

    for error, parts in ((EIO, ("CANNOT BE READ",)), (ENODEV, ("NO STORAGE",)), (MEMORY, ("NO MEMORY",))):
        undo = fails("_list", error)
        tap(sh, DOWN)
        again("list: %r" % error, *parts)
        undo()
        tap(sh, B)
        see("and a way back", "INBOX LOCKED")
        enter(sh, PIN)
        see("which works", "#")
    for error, parts in ((EIO, ("DAMAGED",)), (ENODEV, ("NO STORAGE",)), (ENOENT, ("GONE",)), (MEMORY, ("NO MEMORY",))):
        undo = fails("_message", error)
        tap(sh, B)
        again("read: %r" % error, *parts)
        undo()
        tap(sh, A)
        if error in (ENODEV, MEMORY):
            see("A leaves", "GAMES")
            tap(sh, B)
            enter(sh, PIN)
        see("a way back", "#")
    for error in (EIO, ENODEV, MEMORY):
        send(sh)
        unlock(sh)
        undo = fails("_mark", error)
        tap(sh, B)
        if error == MEMORY:
            again("mark: memory", "NO MEMORY")
            tap(sh, A)
            unlock(sh)
        else:
            see("a failed mark leaves the note", "NOTE:", "NOT MARKED AS READ.")
            tap(sh, A)
            see("and the message is still new", "NEW")
        undo()
    for error, parts in ((EIO, ("NOT SURE",)), (ENODEV, ("NO STORAGE",)), (MEMORY, ("NO MEMORY",)),
                         (ENOENT, ("GONE",))):
        undo = fails("_delete", error)
        tap(sh, B, B, UP)
        again("delete: %r" % error, *parts)
        undo()
        tap(sh, A)
        if error in (ENODEV, MEMORY):
            tap(sh, B)
            enter(sh, PIN)
        see("a way back", "#")
    part("the PIN cannot be checked")
    tap(sh, C, C)
    for error, parts in ((EIO, ("NOT CHECKED",)), (ENODEV, ("NO STORAGE",)), (MEMORY, ("NO MEMORY",))):
        inbox(sh)
        undo = fails("attempt", error)
        enter(sh, PIN)
        again("unlock: %r" % error, *parts)
        undo()
        tap(sh, B)
        see("again", "INBOX LOCKED")
        tap(sh, C)
        tap(sh, A)
    part("a damaged index")
    with open(mb().cs.MAIL_INDEX, "wb") as f:
        f.write(b"damaged")
    mb().cs._unread[0] = None
    tap(sh, C, C)
    check(PANEL.ops == CARD, "no envelope (%r)" % (words(),))
    inbox(sh)
    see("the inbox says so", "CANNOT BE", "A BACK", "B AGAIN")
    tap(sh, B)
    see("again", "CANNOT BE")
    tap(sh, A)
    see("and leaves", "GAMES")
    alive(sh)
    done(sh)


def reach(sh, screen):
    """Opens the inbox on a screen with something to hide."""
    card(sh)
    if screen == "pin":
        inbox(sh)
        enter(sh, "UD", False)
        return
    unlock(sh)
    if screen == "note":
        tap(sh, B, DOWN)
    elif screen == "question":
        tap(sh, B, B)
    check(app().screen == 7 and view().screen == {"list": 3, "note": 4, "question": 5}[screen],
          "on the %s (%r)" % (screen, words()))


def case_hide():
    h.case("what hides the inbox")
    sh = boot(messages=[(LONG, CONTACT)] * 8)
    for screen in ("pin", "list", "note", "question"):
        part("C, HOME and time on the " + screen)
        if screen != "pin":
            reach(sh, screen)
            tap(sh, C)
            check(PANEL.ops == QUIET, "%s: C shows the break (%r)" % (screen, words()))
            hidden(screen + " and C")
        reach(sh, screen)
        k.press(sh, HOME)
        k.run(sh, 100)
        check(locked(), "%s: HOME locks at once" % screen)
        del PANEL.seen[:]
        open_app(sh, "Model Citizens")
        check(app().screen == 1 and not [s for f in PANEL.seen for s in secret(f)],
              "%s: after HOME no frame has a message (%r)" % (screen, PANEL.seen))
        hidden(screen + " after HOME")
        reach(sh, screen)
        k.press(sh, HOME | A)
        k.run(sh, 100)
        check(sh.mode == "app", "%s: HOME and A at once resume it" % screen)
        hidden(screen + " after HOME and A")
        reach(sh, screen)
        wait(sh, 59000)
        check(app().screen == 7, "%s: 59 seconds without a press keep it" % screen)
        wait(sh, 2000)
        check(app().screen == 1, "%s: after 60 seconds without a press the card" % screen)
        hidden(screen + " after 60 seconds")
    part("a press starts the time again")
    reach(sh, "note")
    wait(sh, 40000)
    tap(sh, DOWN)
    wait(sh, 40000)
    check(app().screen == 7, "still open")
    part("the mailbox has locked itself")
    tap(sh, B, A)
    see("the note again, the mailbox 80 seconds old", "#8")
    tap(sh, A)
    see("is locked, not an error", "INBOX LOCKED")
    hidden("EACCES from list")
    enter(sh, PIN)
    real = mb()._mark

    def lock_first(mid):
        raise OSError(13)

    for way in ("read", "mark", "delete"):
        send(sh, LONG)
        reach(sh, "list")  # the new message is selected
        if way == "read":
            box().lock()
            tap(sh, B)
        elif way == "mark":
            mb()._mark = lock_first
            tap(sh, B)
            mb()._mark = real
        else:
            tap(sh, B, B)
            box().lock()
            tap(sh, UP)
        see("%s with a locked mailbox" % way, "INBOX LOCKED")
        hidden("EACCES from " + way)
    enter(sh, PIN)
    part("a lock while a note is shown and a message arrives")
    tap(sh, B)
    send(sh)
    see("the note stays", "NOTE:")
    check(not sees("LOCKED"), "no change")
    tap(sh, A)
    see("the list has it", "NEW")
    part("another app, sleep, stop")
    reach(sh, "note")
    old = view()
    open_app(sh, "clock")
    check(locked(), "another app: locked")
    open_app(sh, "Model Citizens")
    check(app().view is None and PANEL.ops == envelope(box().unread()) or PANEL.ops == CARD,
          "a new instance starts on the card")
    hidden("after another app")
    inbox(sh)
    see("and locked", "INBOX LOCKED")
    tap(sh, C)
    reach(sh, "note")
    check(sh.quiesce(), "quiesce, as for Sleep and USB disk mode")
    check(not z.occupant(FG), "the app is gone")
    sh.start_defaults()
    k.run(sh, 100)
    open_app(sh, "Model Citizens")
    hidden("after sleep")
    reach(sh, "note")
    check(sh.stop_slot(FG, z.occupant(FG)), "a stop")
    k.run(sh, 100)
    check(sh.mode != "app" or app().view is None, "ends it")
    done(sh)


def case_full():
    h.case("HOME with a full event queue and an open note")
    sh = boot(messages=[(LONG, CONTACT)] * 2)
    for screen in ("note", "list", "question"):
        part(screen)
        reach(sh, screen)
        g = z.occupant(FG)
        full = 0
        while z.post(FG, g, 0x4207, full) == 0 and full < 200:
            full += 1
        k.press(sh, HOME, 1)
        check(full > 5 and locked(), "%s: %d events queued, and locked" % (screen, full))
        del PANEL.seen[:]
        check(k.select(sh, "Model Citizens"), "listed")
        k.press(sh, A)
        k.run(sh, 200)
        check(app().screen == 1, "%s: it comes back on the card (%r)" % (screen, words()))
        check(not [s for f in PANEL.seen for s in secret(f)], "no frame has a message (%r)" % (PANEL.seen,))
        hidden(screen + " after HOME with a full queue")
    part("a confirmed deletion with HOME behind it")
    reach(sh, "question")
    g = z.occupant(FG)
    z.post(FG, g, 0x4201, UP)
    while z.post(FG, g, 0x4207, 0) == 0:
        pass
    k.press(sh, HOME, 1)
    check(k.select(sh, "Model Citizens"), "listed")
    k.press(sh, A)
    k.run(sh, 200)
    check(len(mb().cs.mailbox()[2]) == 2, "a press that came before HOME deletes nothing after it")
    hidden("the queued press")
    done(sh)


def case_worker():
    h.case("the worker stopped")
    sh = boot()
    st = z.modules(WK)["zeniba_ctfstore"]
    st.mail_limit(True, 50)
    k.run(sh, 50)
    st.mail_append(NOTE, CONTACT, "00112233445566ff")
    k.run(sh, 100)
    check(z.modules(WK)["worker"].OUT[-1] is True and PANEL.ops == envelope(1), "the worker's message is on the card")
    check(sh.stop_slot(WK, z.occupant(WK)), "the worker stops")
    k.run(sh, 100)
    unlock(sh)
    tap(sh, B)
    see("and the inbox works", "NOTE:", NOTE)
    done(sh)


def case_memory():
    h.case("what an open inbox adds")
    sh = boot(messages=[(LONG, CONTACT)] * 50)

    def used():
        """Without what the fixture and the shell have noted."""
        del PANEL.seen[:], board._state["frames"][:], sh.events[:], sh.logged.lines[:]
        PANEL.ops = []
        board._state["ops"], board._state["texts"], board._state["shown"] = [], [], []
        gc.collect()
        return gc.mem_alloc()

    before = used()
    unlock(sh)
    tap(sh, A, A)
    card = used()  # the module is loaded now
    print("heap: loading inbox.py adds %d" % (card - before))
    unlock(sh)
    listed = used()
    tap(sh, B)
    noted = used()
    tap(sh, A, A, A)
    left = used()
    print("heap on the card %d, list of 50 %+d, open note %+d, after leaving %+d" %
          (card, listed - card, noted - card, left - card))
    check(noted - card < 12000, "an open note of 50 adds little (%d)" % (noted - card))
    check(left - card < 2000, "and all of it goes (%d)" % (left - card))
    done(sh)


class Deep(BaseException):
    """Ends the run at the write, so that its traceback names every frame."""


def depth(e):
    """The names of the frames between the dispatcher and the write."""
    buf = io.StringIO()
    sys.print_exception(e, buf)
    names = [line.rsplit(" in ", 1)[1] for line in buf.getvalue().split("\n") if line.startswith("  File ")]
    return names[names.index("_dispatch") + 1:]


def case_stack():
    h.case("the frames of the calls that write")
    for what, keys in (("unlock", (C,)), ("mark", (B,)), ("delete", (UP,))):
        sh = boot(messages=[(NOTE, CONTACT)])
        inbox(sh)
        enter(sh, PIN, False)
        if what != "unlock":
            tap(sh, C)
        if what == "delete":
            mb().cs.mailbox()  # read it first
            tap(sh, B)
            tap(sh, B)
        real = cs()._put

        def put(*a):
            raise Deep()

        cs()._put = put
        frames = None
        try:
            tap(sh, *keys)
        except Deep as e:
            frames = depth(e)
        cs()._put = real
        # Above these: the image's main.py, main(), loop() and step().
        check(frames is not None and len(frames) <= 8 and frames[0] == "tick" and frames[1] == what,
              "%s: %d frames from the callback down to the write (%r)" % (what, len(frames or ()), frames))
        h.down()


CASES = (case_none, case_card, case_pin, case_read, case_pages, case_delete, case_damaged, case_hide, case_full,
         case_worker, case_memory, case_stack)
only = sys.argv[4:]
for case in CASES:
    if not only or case.__name__[5:] in only:
        case()
h.finish("test_inbox")

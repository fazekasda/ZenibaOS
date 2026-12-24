# SPDX-License-Identifier: Apache-2.0
#
# The CTF view of the citizen app (apps/citizen/ctf.py, docs/ctf-citizen.md)
# under the shell of the CTF image: the real app, the real worker with
# its rules and rounds, and the real store on the fake flash.
# experiment/launcher/test/run.py starts it:
#
#   micropython -X heapsize=96M test_ctf.py <src> <fakes> <volumes test dir>
#
# The buttons go through the shell. Only a program in the place of CTF Controls
# starts the game, because only that package gets a ticket. One case plays the
# hotspot mode with the real worker on tests/ctf/fake_znet.py. The others have a
# small service in its place that follows the contract for that mode
# (docs/ctf-interfaces.md). What a screen says
# comes from the frames that were presented. Every one of them must fit the
# panel, and the app may have one timer and one request at a time, may send
# only what a player may ask, and may only send it to the worker's token.
#
# The clock is virtual. Lines that start with "frame: " hold a picture of each
# kind of screen and "code: " a QR code with the address it must have, for
# ctf_frames.py. After the three arguments, names of cases run only those.
# Prints "test_ctf: ok".
import json
import sys

SRC = sys.argv[1]


def _read(path):
    with open(path, "rb") as f:
        return f.read()


CITIZEN = ("app.json", "cart.py", "circuit.py", "cqr.py", "ctf.py", "escape.py", "jersey10.bin", "main.py", "runner.py",
           "settings.py")
WORKER = ("app.json", "game.py", "live.py", "ranges.py", "relay.py", "rounds.py", "settings.py", "web.py", "worker.py",
          "zones.py")
WWW = ("badge.html", "badge.js", "page.js", "rounds.js", "style.css")

# Read and imported now, while the host root is still mounted.
FILES = dict([("apps/citizen/" + n, _read(SRC + "/apps/citizen/" + n)) for n in CITIZEN] +
             [("apps/ctf/" + n, _read(SRC + "/apps/ctf/" + n)) for n in WORKER])
sys.path.insert(0, SRC + "/apps/ctf")
import rounds  # noqa: E402
import settings as schema  # noqa: E402

sys.path.pop(0)
for name in ("rounds", "settings"):
    del sys.modules[name]

sys.path.append(__file__.rsplit("/", 1)[0] + "/../ctf" if "/" in __file__ else "../ctf")
import fake_znet  # noqa: E402
import shellkit as k  # noqa: E402
from shellkit import A, B, C, DOWN, FG, HOME, UP, WK, board, check, h, z, zdc  # noqa: E402

import zeniba_ipc as ipc  # noqa: E402

k.EXTRA = k.EXTRA + ("zeniba_procman", "zeniba_ctfstore")
NET = fake_znet.install(z, WK)
PAGES = dict([("apps__ctf__www__" + n, _read(SRC + "/apps/ctf/www/" + n)) for n in WWW])
PHONE = rounds.PHONE
EIO, ENOSPC, EBUSY = 5, 28, 16
NAME = "PIXEL"
WHITE, DARK = 0xFFFF, 0x0080
SITE = "https://ctf.example.org/play/"
BADGE = "http://192.168.4.1/"
FLAGS = {"lease": "CTF{four_messages_one_xid}", "cache": "CTF{cached_until_the_ttl}", "route": "CTF{longest_prefix_wins}"}
POINTS = {"lease": 10, "cache": 15, "route": 20}

FILES["apps/citizen/settings.json"] = b"""{"name": "PIXEL", "topics": ["ONE"], "motion": false,
"contacts": [{"service": "Email", "enabled": true, "payload": "mailto:pixel@example.org"}]}"""
# In the place of CTF Controls: sends what the fixture puts in TODO.
FILES["apps/ctf/main.py"] = b"""import _zeniba as z
import zeniba_ipc as ipc
TODO, OUT = [], []


def reply(ctx, rid, status, value):
    OUT.append((status, value))


def pump(ctx, handle):
    import zeniba_ctfcontrols as c
    while TODO:
        ipc.request("ctf", ["admin", c.ticket()] + TODO.pop(0), reply, 5000)


def start(ctx):
    z.after(20, pump, 20)


def on_event(ctx, kind, arg):
    pass
"""
# In the place of the worker: a hotspot game, as far as Citizen may ask.
HOTSPOT = b"""import zeniba_ipc as ipc


class Service:
    def __init__(self):
        self.state, self.why, self.open, self.rev = "on", "", True, 1
        self.qr, self.line = "http://192.168.4.1/", "192.168.4.1"
        self.players = [[1, "Ada", 45], [2, "Bob", 10]]
        self.rows = [[1, "Ada", 45], [2, "Bob", 10], [2, "cyd", 10], [4, "Dee", 5], [4, "Eve", 5], [4, "Flo", 5]]
        self.other = []

    def answer(self, rid, a):
        if a == ["hello"]:
            on = self.state == "on"
            return {"v": 1, "state": self.state, "why": self.why, "mode": "hotspot", "season": "hamburg-1",
                    "open": on and self.open, "rev": self.rev, "players": self.players if on else []}
        if a == ["invite"]:
            if self.state != "on":
                return {"on": False, "qr": "", "line": "no game is running"}
            if not self.open:
                return {"on": False, "qr": "", "line": "no new players now"}
            return {"on": True, "qr": self.qr, "line": self.line}
        if self.state != "on":
            return {"err": "state"}
        if a[0] == "board":
            return {"n": len(self.rows), "rows": self.rows[a[1]:a[1] + 5]}
        self.other.append(a)
        return {"err": "args"}


W = Service()


def on_request(ctx, rid, value):
    out = W.answer(rid, value)
    if out is not None:
        ipc.reply(rid, out)


def start(ctx):
    ipc.register("ctf", on_request)


def on_event(ctx, kind, arg):
    pass
"""


def document(**changes):
    d = {"version": 1, "season": "hamburg-1", "mode": "offline", "site": SITE, "ssid": "ParcelDesk-7", "channel": 1,
         "maxPlayers": 2, "inbox": {"acceptMessages": True, "capacity": 50},
         "challenges": [{"id": id, "points": POINTS[id]} for id in PHONE] + [{"id": "relay", "points": 30}]}
    d.update(changes)
    return schema.dump(schema.Settings(d))


# ---- the clocks and the random numbers ----


class Clock:
    """The app's clock on the fixture's virtual time."""

    def ticks_ms(self):
        return z._ticks_ms()

    def ticks_add(self, t, ms):
        return t + ms

    def ticks_diff(self, a, b):
        return a - b


drawn = [0]


def rand():
    drawn[0] += 1
    return rounds.mix(drawn[0])


_launch = z._launch


def launch(slot, gen, app):
    r = _launch(slot, gen, app)
    mods = z.modules(slot)
    if slot == WK and "worker" in mods and hasattr(mods["worker"], "W"):
        mods["worker"]._ticks = z._ticks_ms
        if hasattr(mods["worker"], "web"):  # the stand-in has no server
            mods["worker"].web._ticks = z._ticks_ms
        mods["worker"].rand = rand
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

# ---- what the app may ask ----

asked = []  # operations sent by the app
faults = []  # rules it broke
allowed = ("hello", "board", "join", "list", "round", "cards", "picks", "pick", "code", "text", "invite")
_request, _spawn, _stop = ipc.request, z.spawn_worker, z.stop


def in_app():
    return z.current() is not None and z.current()[0] == FG and hasattr(z.modules(FG).get("main"), "APP")


def request(service, value, callback, timeout_ms=2000):
    if in_app():
        asked.append(value)
        if type(service) is not int:
            faults.append("a request to %r" % (service,))
        if value[0] not in allowed:
            faults.append("the request %r" % (value,))
        if value[0] in ("pick", "code") and timeout_ms < 10000:
            faults.append("an answer with a timeout of %d" % timeout_ms)
        if len(ipc._records((FG, z.occupant(FG)))) > 0:
            faults.append("two requests at a time")
    return _request(service, value, callback, timeout_ms)


def guest(real, what):
    def call(*args):
        if z.current() is not None:
            faults.append("the app calls " + what)
        return real(*args)

    return call


ipc.request = request
z.spawn_worker, z.stop = guest(_spawn, "spawn_worker"), guest(_stop, "stop")


# ---- the panel ----


class Recorder:
    def __init__(self):
        self.ops = []

    def fill(self, *a):
        self.ops.append(("fill",) + a)

    def text(self, *a):
        self.ops.append(("text",) + a)


def drawing(function, *args):
    """What a function of the app's artwork draws, without the app."""
    r = Recorder()
    function(r, *args)
    return r.ops


# The fixture's own copies of the artwork, also from the host root.
sys.path.insert(0, SRC + "/apps/citizen")
sys.modules["_zeniba"] = type("Files", (), {"read": staticmethod(lambda n: FILES["apps/citizen/" + n])})
import cart  # noqa: E402
import cqr  # noqa: E402

QUIET = drawing(cart.quiet, NAME)
CARD = drawing(cart.card, NAME, "ONE", 0)
sys.modules["_zeniba"] = z
sys.path.pop(0)
for name in ("cart", "cqr"):
    del sys.modules[name]


def box(op):
    return op[1], op[2], op[1] + (len(op[3]) * 6 - 1) * op[4], op[2] + 7 * op[4]


class Panel:
    """Stands in for present(). Keeps the app's last frame and checks each."""

    def __init__(self):
        self.real = board.present
        self.ops = []
        self.count = 0
        self.busy = 0  # frames that the panel refuses
        self.bad = []
        self.crowded = 0
        self.kinds = {}  # of screen: the picture with the most text
        self.codes = {}

    def words(self):
        return [op[3] for op in self.ops if op[0] == "text"]

    def present(self, vsync=False):
        if z.current() is None or not in_app():
            return self.real(vsync)
        self.ops = ops = list(board._state["ops"])
        self.count += 1
        self.look(ops)
        self.crowded = max(self.crowded, z.operations(FG))
        del board._state["frames"][:]
        return self.real(vsync)

    def look(self, ops):
        texts = [op for op in ops if op[0] == "text"]
        code = any([op[-1] == WHITE for op in ops])
        for i, op in enumerate(texts):
            x0, y0, x1, y1 = box(op)
            s = op[3]
            if s and (x0 < 0 or y0 < 0 or x1 > 160 or y1 > 120):
                self.bad.append("%r does not fit" % s)
            if [c for c in s if not " " <= c <= "~"]:
                self.bad.append("%r is not ASCII" % s)
            if s and code and x0 < 120:
                self.bad.append("%r is on the code" % s)
            for other in texts[:i]:
                a = box(other)
                if s and other[3] and x0 < a[2] and a[0] < x1 and y0 < a[3] and a[1] < y1:
                    self.bad.append("%r is on %r" % (s, other[3]))
        app = z.modules(FG)["main"].APP
        view = app and app.view
        if view:
            self.keep(view, ops, texts, code)

    def keep(self, view, ops, texts, code):
        s = view.screen
        kind = "code" if code else "waiting" if s == 0 or view.slow else "%02d" % s
        if kind == "01":  # the menu, with two rows in a hotspot game
            kind += " %d" % len(view.rows)
        elif kind == "04":  # the keyboard's sheets
            kind += " %d" % view.sheet
        elif kind == "13":
            kind += " " + view.title
        size = sum([len(op[3]) for op in texts])
        if size > self.kinds.get(kind, (0,))[0]:
            self.kinds[kind] = (size, ops)


PANEL = Panel()


def words():
    return PANEL.words()


def sees(*parts):
    all = " ".join(words())
    return not [p for p in parts if p not in all]


def see(what, *parts):
    check(sees(*parts), "%s: %r (%r)" % (what, parts, words()))


def link():
    """The operations of the code in the last frame."""
    return [op for op in PANEL.ops[1:] if op[0] == "fill"]


def shows_code(what, address):
    want = drawing(cqr.draw, address)
    ok = link() == want
    check(ok, "%s: the code holds %s (%r)" % (what, address, words()))
    if ok:
        PANEL.codes[address] = PANEL.ops


# ---- the wearer ----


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
        k.run(sh, 30)


def chosen():
    """The text of the row that is marked."""
    return ([op[3] for op in PANEL.ops if op[0] == "text" and op[-1] == DARK] or [None])[0]


def choose(sh, *labels):
    """Moves to a row that starts with the label and presses B."""
    for label in labels:
        for _ in range(12):
            if (chosen() or "").startswith(label):
                break
            tap(sh, DOWN)
        else:
            check(False, "there is a row %r (%r)" % (label, words()))
            return
        tap(sh, B)


def app():
    return z.modules(FG)["main"].APP


def worker():
    return z.modules(WK)["worker"].W


def cs():
    return sys.modules["zeniba_ctfstore"]


def direct(*value):
    """A request that some other client makes, past IPC."""
    r = worker().answer(0, list(value))
    check(type(r) is dict and "err" not in r, "%r works (%r)" % (value, r))
    return r


def controls(sh, *verbs):
    """Opens the program in the place of Controls for these verbs."""
    open_app(sh, "CTF Controls")
    m = z.modules(FG)["main"]
    m.TODO.extend([list(v) for v in verbs])
    k.run(sh, 200)
    return [r[1] for r in m.OUT[-len(verbs):]]


def open_app(sh, label, key=A):
    if sh.mode == "app":
        k.press(sh, HOME)
    check(k.select(sh, label), "%s is listed" % label)
    k.press(sh, key)
    k.run(sh, 100)


def boot(json=document(), start=True, citizen=True, names=(), wk="ctf", **files):
    """The badge with the game on and Citizen in front."""
    h.make_private()
    drawn[0] = 0
    f = dict(k.BASE)
    f.update(FILES)
    f["apps/ctf/settings.json"] = json
    f.update([(n.replace("__", "/"), data) for n, data in files.items()])
    k.volume(dict([(n, d) for n, d in f.items() if d is not None]), (None, wk))
    board.present = PANEL.present
    sh = k.shell()
    k.run(sh, 100)
    if start:
        r = controls(sh, ["start"])
        check(r == [{"state": "on"}], "the game starts (%r)" % (r,))
        for name in names:
            direct("join", name)
    if citizen:
        open_app(sh, "Model Citizens")
        check(PANEL.ops == CARD, "Citizen opens on the name")
    return sh


def hotspot():
    """Citizen in front of a hotspot game."""
    return boot(start=False, **{"apps__ctf__worker.py": HOTSPOT})


def enter(sh):
    """From the name to the CTF."""
    tap(sh, B, DOWN, DOWN, DOWN, B)


def done(sh):
    """The end of every case."""
    check(faults == [], "the app asks only what a player may (%r)" % (faults[:3],))
    check(PANEL.bad == [], "every frame fits (%r)" % (PANEL.bad[:3],))
    check(PANEL.crowded <= 2, "never more than a timer and a request (%d)" % PANEL.crowded)
    # Not twice for a defect that one case has found.
    del faults[:], PANEL.bad[:]
    PANEL.crowded = 0
    h.down()
    NET[0] = None


def part(name):
    """A new part of a case. h.case() would unmount the volumes."""
    print("-- " + name)


def alive(sh):
    check(z.occupant(FG) and z.phase(FG) == k.RUNNING and sh.mode == "app", "Citizen still runs")


# ---- the worker's replies ----


class Hold:
    """Requests of the kind wait until let() answers them."""

    def __init__(self, *ops):
        self.ops, self.held = ops, []
        self.real = worker().answer
        worker().answer = self

    def __call__(self, rid, value):
        if value[0] in self.ops or not self.ops:
            self.held.append((rid, value))
            return None
        return self.real(rid, value)

    def let(self):
        """Answers them now, as the worker does. The number that was heard."""
        z._s["cur"] = (WK, z.occupant(WK))
        try:
            out = 0
            for rid, value in self.held:
                r = self.real(rid, value)
                out += r is None or ipc.reply(rid, r)
            self.held = []
            return out
        finally:
            z._s["cur"] = None

    def end(self):
        worker().answer = self.real


class Say:
    """The next requests of the kind get these replies."""

    def __init__(self, op, *replies):
        self.op, self.replies = op, list(replies)
        self.real = worker().answer
        worker().answer = self

    def __call__(self, rid, value):
        if value[0] != self.op:
            return self.real(rid, value)
        reply = self.replies.pop(0)
        if not self.replies and worker().answer is self:
            worker().answer = self.real
        return reply if reply else self.real(rid, value)


class Failing:
    """The store's award raises these errors, then works again. With late, it
    has done its work before."""

    def __init__(self, *errors, late=False):
        self.errors, self.late, self.real = list(errors), late, cs().award
        self.__name__ = "award"
        cs().award = self

    def __call__(self, *args):
        if self.errors:
            e = self.errors.pop(0)
            if self.late:
                self.real(*args)
            raise OSError(e)
        return self.real(*args)


def seed(sid, id):
    return int(direct("round", sid, id)["seed"], 16)


def answer_of(sid, id):
    n = seed(sid, id)
    return rounds.solve(id, rounds.make(id, n))


def take(sh, answer):
    """Chooses the numbers in the compact view, up to the last look."""
    for n, want in enumerate(answer):
        labels = [w for w in words() if w[1:2] == " " and w[0].isdigit()]
        for _ in range(9):
            if (chosen() or "")[:2] == "%d " % want:
                break
            tap(sh, DOWN if want > len(labels) // 2 or n % 2 else UP)
        check((chosen() or "")[:2] == "%d " % want, "number %d can be chosen (%r)" % (want, words()))
        tap(sh, B)


def solve_here(sh, sid, id):
    choose(sh, id.upper(), "ANSWER")
    take(sh, answer_of(sid, id))
    tap(sh, B)
    k.run(sh, 100)


def on_menu(what, *rows):
    see(what, "CTF", "LEADERBOARD", "INVITATION", *rows)


# ---- cases ----


def case_play():
    h.case("offline: two players take turns")
    sh = boot()
    tap(sh, B)
    see("the Games menu", "GAMES", "1/4", "ESCAPE")
    tap(sh, DOWN, DOWN, DOWN)
    see("the CTF is its last entry", "CAPTURE", "THE FLAG", "4/4", "A BACK", "B PLAY", "C HIDE")
    check("ctf" not in z.modules(FG) and asked == [], "nothing is loaded or asked before it is opened")
    tap(sh, B)
    on_menu("no player yet", "NEW PLAYER", "hamburg-1")
    check(asked == [["hello"]], "one hello (%r)" % (asked,))
    choose(sh, "NEW PLAYER")
    see("before a name is taken", "NAME AND POINTS ARE PUBLIC", "PSEUDONYM", "NO PASSWORD", "B GO ON")
    tap(sh, B)
    offered = [w for w in words() if w[-2:].isdigit()]
    check(len(set(offered)) == 3 and max([len(w) for w in offered]) <= 16, "three pseudonyms (%r)" % (offered,))
    tap(sh, B)
    see("the rounds of the first player", offered[0], "0 P", "LEASE", "10 OPEN", "15 OPEN", "20 OPEN", "RELAY", "30 NOT HERE")
    check(worker().names == [offered[0], ""], "it has joined under the name (%r)" % (worker().names,))
    choose(sh, "RELAY")
    see("a round that this image lacks", "NOT HERE", "WI-FI")
    tap(sh, B, A)
    # The second player comes with a name of their own.
    choose(sh, "NEW PLAYER")
    tap(sh, B)
    choose(sh, "WRITE A NAME")
    write(sh, "Bob")
    see("the rounds of the second player", "Bob", "0 P", "LEASE")
    tap(sh, A)
    on_menu("both are listed", offered[0], "Bob", "0 P")
    check("NEW PLAYER" in words(), "admissions are open")

    # The facts on the cards are enough.
    names = {1: offered[0], 2: "Bob"}
    total = {1: 0, 2: 0}
    for id in PHONE:
        for sid in (1, 2):
            choose(sh, names[sid])
            see("whose turn it is", names[sid], "%d P" % total[sid])
            choose(sh, id.upper())
            see("the round", names[sid], "READ THE CARDS", "ANSWER", "HINT")
            check(not sees("LESSON"), "no lesson yet (%r)" % words())
            pages = rounds.cards(id, seed(sid, id))
            choose(sh, "READ THE CARDS")
            for n, lines in enumerate(pages):
                see("card %d" % n, names[sid], "%s %d/%d" % (id.upper(), n + 1, len(pages)), *lines)
                tap(sh, DOWN)
            see("the first follows the last", *pages[0])
            tap(sh, UP)
            see("and the other way round", *pages[-1])
            tap(sh, B)
            picks = rounds.picks(id, seed(sid, id))
            want = answer_of(sid, id)
            see("the first question", "%s 1/%d" % (id.upper(), len(picks)), picks[0][0], *picks[0][1])
            take(sh, want)
            see("the last look", "B SEND", "A CHANGE", names[sid], *[p[1][n] for p, n in zip(picks, want)])
            check(id not in worker().game._session(sid).player.done, "nothing is sent yet")
            tap(sh, B)
            k.run(sh, 100)
            total[sid] += POINTS[id]
            see("solved", "SOLVED", FLAGS[id], "YOU NOW HAVE %d POINTS" % total[sid], names[sid], "A LIST", "B LESSON")
            check(asked[-1] == ["pick", sid, id, want], "the answer goes to the player's own session (%r)" % (asked[-1],))
            tap(sh, B)
            see("the lesson", "LESSON", "1/", rounds.lesson(id)[:20].strip())
            tap(sh, A)
            see("the list", names[sid], "%d P" % total[sid], "%d DONE" % POINTS[id])
            tap(sh, A)
    check(cs().season("hamburg-1")["players"] == [[names[1], list(PHONE)], ["Bob", list(PHONE)]] or
          cs().season("hamburg-1")["players"] == [["Bob", list(PHONE)], [names[1], list(PHONE)]], "all is on flash")
    on_menu("at the end", "45 P")
    check(len([w for w in words() if w == "45 P"]) == 2, "for both")
    # Solved before.
    choose(sh, "Bob")
    solve_here(sh, 2, "cache")
    see("again", "SOLVED BEFORE", "IT COUNTS ONLY ONCE", "45 POINTS", FLAGS["cache"])
    tap(sh, A)
    choose(sh, "CACHE")
    see("a solved round has its lesson", "LESSON", "HINT")
    choose(sh, "HINT")
    see("the hint", "HINT", "1/2", "Take the deliveries in")
    tap(sh, DOWN)
    see("its second page", "HINT", "2/2")
    tap(sh, DOWN, A, A, A, A)
    see("back in the Games menu", "GAMES", "THE FLAG")
    tap(sh, A)
    check(PANEL.ops == CARD, "and on the name")
    # The other entries are as they were.
    for downs in range(3):
        tap(sh, B, *[DOWN] * downs)
        tap(sh, B)
        check(app().game is not None, "game %d starts" % downs)
        tap(sh, C, C)
    tap(sh, UP)
    shows_code("a contact", "mailto:pixel@example.org")
    done(sh)


def until(there, step):
    """A defect must fail here and not go round for ever."""
    for _ in range(12):
        if there():
            return
        step()
    raise RuntimeError("no way to the key")


def write(sh, text, send=True):
    """Types a nickname on the keyboard."""
    v = app().view
    sheets = z.modules(FG)["ctf"].SHEETS
    for ch in text:
        until(lambda: ch in sheets[v.sheet], lambda: key(sh, 0))
        i = sheets[v.sheet].find(ch)
        until(lambda: v.row == i // 10, lambda: tap(sh, DOWN))
        until(lambda: v.col == i % 10, lambda: tap(sh, A))
        tap(sh, B)
    see("the name so far", text[:16])
    if send:
        key(sh, 2)


def key(sh, n):
    """Presses the sheet key, delete or done."""
    v = app().view
    until(lambda: v.row == 4, lambda: tap(sh, UP))
    until(lambda: v.key() == n, lambda: tap(sh, A))
    tap(sh, B)


def case_names():
    h.case("nicknames")
    sh = boot(names=("Ada",))
    enter(sh)
    choose(sh, "NEW PLAYER")
    tap(sh, A)
    on_menu("A goes back to the menu", "Ada")
    choose(sh, "NEW PLAYER")
    tap(sh, B)
    choose(sh, "WRITE A NAME")
    key(sh, 2)
    see("no name is not sent", "YOUR NAME", "DONE", "BACK")
    write(sh, "  ", False)
    key(sh, 2)
    see("nor are spaces", "YOUR NAME", "DELETE")
    key(sh, 1)
    key(sh, 1)
    write(sh, "ADa", False)
    key(sh, 1)
    see("delete", "AD", "DELETE")
    write(sh, "A")
    see("a name that plays", "NAME IN USE", "GO ON WITH IT", "A NAMES", "B MENU")
    tap(sh, A)
    see("another name", "NAME AND POINTS ARE PUBLIC")
    tap(sh, B)
    choose(sh, "WRITE A NAME")
    key(sh, 1)
    see("delete without a name goes back", "WRITE A NAME", "B JOIN")
    choose(sh, "WRITE A NAME")
    write(sh, "{q|7} ~a\\\"Zz-_.@!", False)
    see("sixteen characters", "{q|7} ~a\\\"Zz-_.@")
    check(app().view.text == "{q|7} ~a\\\"Zz-_.@", "and no more (%r)" % app().view.text)
    key(sh, 2)
    see("all of them reach the worker", "{q|7} ~a\\\"Zz-_.@", "0 P")
    tap(sh, A)
    choose(sh, "NEW PLAYER")
    tap(sh, B, B)
    see("a third player", "NO FREE PLACE", "ALL ITS PLAYERS")
    tap(sh, B)
    worker().open = False
    choose(sh, "NEW PLAYER")
    tap(sh, B, B)
    see("admissions closed meanwhile", "NO JOINING")
    tap(sh, B)
    on_menu("the menu knows it", "Ada")
    check("NEW PLAYER" not in words(), "no new players")
    # A lost reply.
    worker().open = True
    direct_end(2)
    tap(sh, A, B)
    held = Hold("join")
    choose(sh, "NEW PLAYER")
    tap(sh, B)
    nick = chosen()
    tap(sh, B)
    k.run(sh, 400)
    see("it takes a while", "ONE MOMENT", "A STOP")
    wait(sh, 4000)
    see("no reply to a join", "NO REPLY YET", "GO ON WITH", "A MENU")
    check(held.let() == 0, "the reply comes too late")
    held.end()
    tap(sh, B)
    on_menu("the session is there", nick)
    choose(sh, nick)
    see("and can be used", nick, "0 P", "LEASE")
    # Given up by the player.
    tap(sh, A)
    direct_end(3)
    tap(sh, A, B)
    held = Hold("join")
    choose(sh, "NEW PLAYER")
    tap(sh, B)
    tap(sh, B)
    k.run(sh, 100)
    tap(sh, UP, DOWN, B)
    check(len(held.held) == 1, "other buttons wait with it")
    held.end()
    tap(sh, A)
    on_menu("A looks at the menu", "Ada")
    wait(sh, 1000)
    on_menu("and stays there", "Ada")
    Say("join", {"err": "nick"})
    choose(sh, "NEW PLAYER")
    tap(sh, B, B)
    see("a name that is refused", "NOT A NAME", "A NAMES")
    done(sh)


def direct_end(sid):
    """Controls ends a session. Citizen would not be in front then."""
    check(worker().end(sid) == {"ok": True}, "session %d ends" % sid)


def case_texts():
    h.case("a session that Controls ends")
    sh = boot(names=("Ada", "Bob"))
    enter(sh)
    choose(sh, "Ada", "ROUTE", "ANSWER")
    tap(sh, A)
    see("A leaves the first question", "ANSWER", "HINT")
    direct_end(1)
    tap(sh, A)
    see("an ended session", "SESSION ENDED")
    tap(sh, B)
    on_menu("is not in the menu", "Bob")
    check("Ada" not in words(), "it is gone")
    done(sh)

    h.case("the longest texts")
    long = ("W" * 16, "X" * 16)
    sh = boot(document(season="s" * 24, challenges=[{"id": i, "points": 100} for i in schema.CHALLENGES]),
              names=long)
    g = worker().game
    g.reload({"rules": None, "players": [["%016d" % i, ["lease"]] for i in range(62)]})
    for sid in (1, 2):
        for id in schema.CHALLENGES:
            g.committed(long[sid - 1], id)
    enter(sh)
    on_menu("the menu", "600 P", *long)
    choose(sh, "LEADERBOARD")
    see("the board", "SCORES 1/13", "600", *long)
    tap(sh, UP)
    see("its last page", "SCORES 13/13", "100")
    tap(sh, A)
    choose(sh, long[0])
    see("six rounds", "600 P", "100 DONE", "ZONES")
    for id in PHONE:
        choose(sh, id.upper())
        for n in range(3):
            choose(sh, "READ THE CARDS")
            tap(sh, *[DOWN] * n)
            tap(sh, A)
        choose(sh, "ANSWER")
        take(sh, answer_of(1, id))
        tap(sh, UP)
        for text in ("HINT", "LESSON"):
            choose(sh, text)
            tap(sh, DOWN, A)
        tap(sh, A)
    # The contract's bounds, beyond what this worker sends.
    Say("cards", {"n": 9, "lines": ["M" * 26] * 8})
    choose(sh, "CACHE", "READ THE CARDS")
    see("the largest card", "CACHE 1/9", "M" * 26)
    Say("picks", {"n": 4, "prompt": "P" * 26 + " " + "Q" * 25, "labels": ["L" * 26] * 8})
    tap(sh, B)
    see("the largest question", "P" * 26, "Q" * 25)
    Say("picks", *[{"n": 4, "prompt": "P" * 26 + " " + "Q" * 25, "labels": ["L" * 26] * 8}] * 3)
    tap(sh, B, B, B, B)
    see("and its answers", "L" * 26, "B SEND")
    Say("pick", {"ok": True, "new": False, "points": 600, "flag": "CTF{" + "f" * 21 + "}"})
    tap(sh, B)
    see("the longest flag", "SOLVED BEFORE", "CTF{" + "f" * 21 + "}", "600 POINTS")
    Say("text", {"text": " ".join(["seventeen letters"] * 13)})
    tap(sh, B)
    see("a long text", "LESSON", "1/2")
    done(sh)


def case_wrong():
    h.case("wrong answers")
    sh = boot(names=("Ada", "Bob"))
    enter(sh)
    choose(sh, "Ada", "LEASE", "ANSWER")
    take(sh, [0, 1])
    see("the third card", "LEASE 3/4")
    tap(sh, A)
    see("A takes the last one back", "LEASE 2/4")
    check(chosen()[:2] == "1 ", "with its choice (%r)" % chosen())
    tap(sh, DOWN, B)
    take(sh, [3, 4])
    check(sees("B SEND") and [n for n, p, l in app().view.answers] == [0, 2, 3, 4], "the answers (%r)" % (app().view.answers,))
    tap(sh, A)
    see("A changes the last", "LEASE 4/4")
    check(chosen()[:2] == "4 ", "which is still marked")
    tap(sh, B)
    tap(sh, DOWN)
    see("DOWN leaves it", "ANSWER")
    choose(sh, "ANSWER")
    for n in range(3):
        take(sh, [0, 0, 0, 0])
        tap(sh, B)
        see("a wrong answer", "NOT RIGHT", "THREE WRONG TRIES", "A ROUND", "B AGAIN", "Ada")
        tap(sh, B)
        see("B asks again", "LEASE 1/4")
    want = answer_of(1, "lease")
    take(sh, want)
    tap(sh, B)
    see("the fourth", "PLEASE WAIT", "IN 30 S", "NOT CHECKED", "A ROUND") if sees("IN 30 S") else see(
        "the fourth", "PLEASE WAIT", "IN 29 S")
    check("B SEND" not in words(), "it cannot be sent")
    sent = len(asked)
    tap(sh, B, UP)
    wait(sh, 10000)
    see("the time goes on", "PLEASE WAIT", "IN 19 S")
    count = PANEL.count
    wait(sh, 5000)
    check(PANEL.count - count in (5, 6), "a frame each second (%d)" % (PANEL.count - count))
    wait(sh, 15000)
    see("it is over", "GO ON", "SEND IT NOW", "B SEND")
    check(len(asked) == sent and z.operations(FG) == 1, "nothing was sent meanwhile")
    tap(sh, B)
    k.run(sh, 100)
    see("the same answer counts", "SOLVED", "10 POINTS")
    # Bob has no wait for it.
    tap(sh, A, A)
    choose(sh, "Bob")
    solve_here(sh, 2, "lease")
    see("the other player", "SOLVED", "10 POINTS", "Bob")
    tap(sh, A)
    choose(sh, "ROUTE", "ANSWER")
    for n in range(4):
        take(sh, [0, 0, 0])
        tap(sh, B)
        if n < 3:
            tap(sh, B)
    see("a wait that is left", "PLEASE WAIT")
    tap(sh, A)
    see("the round", "ANSWER")
    count = PANEL.count
    wait(sh, 40000)
    check(PANEL.count == count, "nothing draws the seconds then")
    done(sh)


def case_store():
    h.case("answers that are not saved")
    sh = boot(names=("Ada",))
    enter(sh)
    choose(sh, "Ada")
    Failing(EBUSY + 100, ENOSPC)
    solve_here(sh, 1, "lease")
    see("a refused write", "NO POINTS YET", "COULD NOT SAVE", "A ROUND", "B SEND")
    check(worker().points(1, "") == 0, "no points")
    tap(sh, B)
    k.run(sh, 100)
    see("a full store", "NO POINTS YET", "FULL", "TELL THE WEARER")
    tap(sh, B)
    k.run(sh, 100)
    see("then it is saved", "SOLVED", "10 POINTS")
    tap(sh, A)
    # Uncertain: the season has to be read again, which fails for a while.
    Failing(EIO, late=True)
    real, errors = cs().season, [EIO, EIO]

    def season(name):
        if errors:
            raise OSError(errors.pop())
        return real(name)

    cs().season = season
    solve_here(sh, 1, "cache")
    see("an uncertain write", "NO POINTS YET", "COULD NOT SAVE")
    tap(sh, B)
    k.run(sh, 200)
    see("a repeat waits", "ONE MOMENT", "CHECKING YOUR ANSWER", "SAVING")
    wait(sh, 9000)
    if sees("STILL SAVING"):
        see("it says so", "NO POINTS YET", "SEND IT AGAIN")
        tap(sh, B)
        wait(sh, 12000)
    see("the award was on flash", "SOLVED BEFORE", "25 POINTS")
    tap(sh, A)
    # Flash takes its time.
    step, cs().step = cs().step, lambda sh: None
    choose(sh, "ROUTE", "ANSWER")
    take(sh, answer_of(1, "route"))
    tap(sh, B)
    wait(sh, 9000)
    see("nothing is claimed", "ONE MOMENT", "SAVING")
    wait(sh, 6500)
    see("nor after the time is up", "NO REPLY YET", "COUNTS ONLY ONCE", "B SEND")
    tap(sh, B)
    wait(sh, 6500)
    see("a repeat while it is saved", "STILL SAVING", "NO POINTS YET")
    cs().step = step
    k.run(sh, 100)
    tap(sh, B)
    k.run(sh, 100)
    see("once it is saved", "SOLVED BEFORE", "45 POINTS")
    # A gives up while it is saved.
    cs().step = lambda sh: None
    direct_end(1)
    direct("join", "Cyd")
    tap(sh, A, A)
    choose(sh, "Cyd", "LEASE", "ANSWER")
    take(sh, answer_of(2, "lease"))
    tap(sh, B)
    k.run(sh, 100)
    tap(sh, A)
    see("A stops waiting", "B SEND", "A CHANGE")
    cs().step = step
    wait(sh, 1000)
    see("the reply changes nothing", "B SEND", "A CHANGE")
    tap(sh, UP, A)
    see("but the list has the points", "Cyd", "10 P", "10 DONE")
    done(sh)


def case_states():
    h.case("no package, no worker, no game")
    nothing = dict([(n, None) for n in FILES if n.startswith("apps/ctf/")])
    sh = boot(None, start=False, wk=None, **nothing)
    enter(sh)
    see("without the package", "NO CTF RUNS", "B ON CTF CONTROLS", "A BACK", "B AGAIN")
    tap(sh, B)
    see("again", "NO CTF RUNS")
    tap(sh, UP, DOWN, A)
    see("back", "GAMES", "THE FLAG")
    tap(sh, UP, B)
    check(app().game is not None, "a game can be played")
    done(sh)

    sh = boot(start=False, wk=None)
    enter(sh)
    see("with a stopped worker", "NO CTF RUNS")
    open_app(sh, "CTF Controls", B)
    open_app(sh, "Model Citizens")
    check(PANEL.ops == CARD, "the name comes first")
    enter(sh)
    see("without a game", "NO GAME YET", "IN CTF CONTROLS", "A BACK", "B AGAIN")
    controls(sh, ["start"])
    open_app(sh, "Model Citizens")
    enter(sh)
    on_menu("with a game", "NEW PLAYER")
    done(sh)

    h.case("every state of hello")
    sh = boot(b"[]", start=False)
    enter(sh)
    see("invalid settings", "SETTINGS", "must be an object")
    w = worker()
    for why in ("no settings.json", "larger than 2048 bytes", "challenges[2].points: must be 1 to 100", "x" * 52,
                "y" * 25 + " " + "z" * 26):
        for state, title in (("invalid", "SETTINGS"), ("off", "NO GAME YET"), ("nostore", "NOT READY")):
            w.state, w.why = state, why
            tap(sh, B)
            see(state, title, "B AGAIN", "A BACK")
            whole = "".join("".join(words()).split(" "))
            check("".join(why.split(" ")) in whole, "the whole reason: %s (%r)" % (why, words()))
    w.state, w.why = "stopping", ""
    tap(sh, B)
    see("stopping", "GAME OVER", "STOPPING")
    w.state, w.why = "nostore", "reading the settings"
    tap(sh, B)
    see("a start", "NOT READY", "reading the settings")
    count = len(asked)
    wait(sh, 3000)
    check(2 <= len(asked) - count <= 4, "it asks again by itself (%d)" % (len(asked) - count))
    w.state, w.why = "off", ""
    wait(sh, 1100)
    see("and sees the next state", "NO GAME YET")
    w.state = "nostore"
    tap(sh, B)
    count = len(asked)
    wait(sh, 60000)
    check(len(asked) - count == 5, "five times and no more (%d)" % (len(asked) - count))
    see("it stays", "NOT READY")
    Say("hello", {"v": 2})
    tap(sh, B)
    see("another version", "NEW VERSION")
    Say("hello", {"err": "strange"})
    tap(sh, B)
    see("an unknown error", "REFUSED", "strange")
    done(sh)

    h.case("an image without the store")
    k.EXTRA = tuple([n for n in k.EXTRA if n != "zeniba_ctfstore"])
    try:
        sh = boot(start=False)
        enter(sh)
        see("it says so", "NOT READY", "B AGAIN")
        done(sh)
    finally:
        k.EXTRA = k.EXTRA + ("zeniba_ctfstore",)


def case_replies():
    h.case("every error, on every request")
    sh = boot(names=("Ada",))
    # How each request is made from the menu, and where its error leads.
    ways = {
        "hello": (),
        "board": ("LEADERBOARD",),
        "list": ("Ada",),
        "round": ("Ada", "LEASE"),
        "cards": ("Ada", "LEASE", "READ THE CARDS"),
        "picks": ("Ada", "LEASE", "ANSWER"),
        "text": ("Ada", "LEASE", "HINT"),
        "invite": ("INVITATION",),
    }
    titles = {"args": "REFUSED", "sid": "SESSION ENDED", "off": "ROUND IS OFF", "denied": "REFUSED", "unknown": "REFUSED",
              "season": "REFUSED", "radio": "REFUSED", "dirty": "REFUSED", "store": "REFUSED", "full": "NO FREE PLACE",
              "taken": "NAME IN USE", "nick": "NOT A NAME", "state": "LEADERBOARD", "wait": "PLEASE WAIT"}
    for op in sorted(ways):
        for err in sorted(titles):
            if op == "hello" and err == "wait":
                continue
            way = ways[op]
            if err == "wait" and op != "picks":
                continue
            enter(sh)
            choose(sh, *way[:-1])
            Say(op, {"err": err, "ms": 1000})
            if way:
                choose(sh, way[-1])
            else:
                tap(sh, A, B)
            if not sees(titles[err], "C HIDE") or app().view is None:
                check(False, "%s on %s says %r (%r)" % (err, op, titles[err], words()))
            tap(sh, C, C)
    check(PANEL.ops == CARD, "all of them can be left")

    part("busy")
    for op in sorted(ways):
        enter(sh)
        way = ways[op]
        choose(sh, *way[:-1])
        for times, title in ((3, None), (6, "CTF IS BUSY")):
            Say(op, *[{"err": "busy"}] * times)
            before = len(asked)
            if way:
                choose(sh, way[-1])
            else:
                tap(sh, A, B)
            see("busy on %s" % op, "ONE MOMENT", "A STOP")
            wait(sh, times * 1000 + 100)
            same = asked[before:][-times:]
            check(len(asked) - before >= times and not [r for r in same if r != same[0]] and not sees("ONE MOMENT"),
                  "%s goes out again (%r)" % (op, asked[before:]))
            if title:
                see("a busy %s" % op, title, "B AGAIN")
                tap(sh, B)
                check(not sees("BUSY") and not sees("ONE MOMENT"), "and B asks once more (%r)" % (words(),))
            else:
                check(not sees("BUSY"), "%s works in the end (%r)" % (op, words()))
                if op != "hello":
                    tap(sh, C, C)
                    enter(sh)
                    choose(sh, *way[:-1])
        tap(sh, C, C)

    part("no reply")
    for op in sorted(ways):
        way = ways[op]
        enter(sh)
        choose(sh, *way[:-1])
        held = Hold(op)
        if way:
            choose(sh, way[-1])
        else:
            tap(sh, A, B)
        k.run(sh, 200)
        check(not sees("ONE MOMENT") or op == "hello", "a short wait is not shown")
        k.run(sh, 200)
        see("%s takes long" % op, "ONE MOMENT", "A STOP", "C HIDE")
        wait(sh, 4000)
        see("no reply to %s" % op, "NO REPLY", "IN TIME", "B AGAIN")
        shown = PANEL.ops
        check(held.let() == 0, "the late reply is dropped")
        k.run(sh, 100)
        check(PANEL.ops == shown, "and changes nothing")
        held.end()
        tap(sh, B)
        check(not sees("NO REPLY"), "B asks again (%r)" % (words(),))
        tap(sh, C, C)

    part("a reply to an old request")
    for op in sorted(ways):
        for route, name in (((A,), "A"), ((C,), "C"), ((C, C, B), "C, C, B")):
            way = ways[op]
            enter(sh)
            choose(sh, *way[:-1])
            held = Hold(op)
            if way:
                choose(sh, way[-1])
            else:
                tap(sh, A, B)
            tap(sh, *route)
            shown = PANEL.ops
            heard = held.let()
            k.run(sh, 500)
            check1(heard == 0 and PANEL.ops == shown, "%s after %s: nobody hears it (%d)" % (op, name, heard))
            held.end()
            to_name(sh)
    check(True, "every request was given up in three ways")
    # Both in the queue: the button first, then the reply.
    enter(sh)
    choose(sh, "Ada", "LEASE")
    for first in (True, False):
        held = Hold("cards")
        choose(sh, "READ THE CARDS")
        if first:
            z.post(FG, sh.fg_gen, k.EV_BUTTONS, A)
        check(held.let() == 1, "the reply is on its way")
        if not first:
            ipc._z._fire()
            z.post(FG, sh.fg_gen, k.EV_BUTTONS, A)
        check(z.queued(FG) >= 1, "with a button")
        k.run(sh, 100)
        see("A wins" if first else "the card, then A", "READ THE CARDS", "HINT")
        held.end()
    done(sh)


def check1(ok, what):
    if not ok:
        check(False, what)


def to_name(sh):
    tap(sh, C)
    if PANEL.ops == QUIET:
        tap(sh, C)
    check1(PANEL.ops == CARD, "back on the name (%r)" % (words(),))


def case_worker():
    h.case("the worker ends")
    ways = (("menu", ()), ("board", ("LEADERBOARD",)), ("rounds", ("Ada",)), ("round", ("Ada", "LEASE")),
            ("cards", ("Ada", "LEASE", "READ THE CARDS")), ("picks", ("Ada", "LEASE", "ANSWER")),
            ("hint", ("Ada", "LEASE", "HINT")))
    press = {"menu": B, "board": None, "rounds": B, "round": B, "cards": DOWN, "picks": B, "hint": (A, B)}
    sh = boot(names=("Ada",))
    for name, way in ways:
        for restart in (False, True):
            end_worker(sh)
            begin(sh)
            game(sh)
            enter(sh)
            choose(sh, *way)
            old = app().view.token
            end_worker(sh)
            if restart:
                begin(sh)
                game(sh, "Eve")
            if press[name]:
                tap(sh, *(press[name] if type(press[name]) is tuple else (press[name],)))
            else:
                shown = PANEL.count
                wait(sh, 5200)
                check(PANEL.count == shown + 1, "it notices by itself")
            see("%s, %s" % (name, "restarted" if restart else "stopped"), "CTF STOPPED", "SAVED POINTS STAY", "B AGAIN")
            v = app().view
            check((v.sid, v.nick, v.id, v.answers, v.token, v.rows) == (0, "", None, [], None, ()),
                  "nothing of the old run is kept (%r)" % ((v.sid, v.nick, v.id),))
            tap(sh, B)
            if restart:
                on_menu("the new run", "Eve", "0 P")
                check("Ada" not in words() and app().view.token != old, "has its own token and sessions")
            else:
                see("no worker", "NO CTF RUNS")
            tap(sh, C, C)
    part("the worker ends with a request under way")
    end_worker(sh)
    begin(sh)
    game(sh)
    enter(sh)
    choose(sh, "Ada", "LEASE")
    Hold("cards")
    choose(sh, "READ THE CARDS")
    end_worker(sh)
    k.run(sh, 50)
    see("at once", "CTF STOPPED")
    alive(sh)
    done(sh)

    h.case("the wearer stops and starts the worker in the launcher")
    sh = boot(names=("Ada",))
    enter(sh)
    choose(sh, "Ada", "LEASE", "READ THE CARDS")
    k.press(sh, HOME)
    end_worker(sh)  # as the process manager does
    check(k.select(sh, "CTF Controls"), "Controls is listed")
    k.press(sh, B)
    k.run(sh, 200)
    check(z.occupant(WK) != 0, "B starts it, as the message says")
    check(k.select(sh, "Model Citizens"), "Citizen is listed")
    k.press(sh, A)
    k.run(sh, 50)
    check(PANEL.ops == CARD, "Citizen comes back on the name")
    enter(sh)
    see("and asks again", "NO GAME YET")
    done(sh)


def end_worker(sh):
    if z.occupant(WK):
        _stop(WK, z.occupant(WK))
        k.run(sh, 20)
    check1(z.occupant(WK) == 0, "the worker has stopped")


def begin(sh):
    """Starts the worker as the launcher does, behind the app."""
    p = [i.pkg for i in sh.items if i.pkg is not None and i.pkg.id == "ctf"][0]
    mode = sh.mode
    sh.launch(p, "worker")
    sh.mode = mode
    k.run(sh, 100)
    check1(z.occupant(WK) != 0, "the worker has started (%r)" % (sh.logged.lines[-4:],))


def game(sh, *names):
    """The game without Controls, which would take Citizen's place."""
    w = worker()
    check1(w.state == "off", "no game yet (%s %s)" % (w.state, w.why))
    job = z.modules(WK)["worker"].Job("start")  # as after the season was read
    job.value = cs().season("hamburg-1")
    w.jobs.append(job)
    w.job = job
    w.begin(job)
    for name in names or ("Ada",):
        direct("join", name)


def case_board():
    h.case("the leaderboard")
    sh = boot()
    enter(sh)
    choose(sh, "LEADERBOARD")
    see("nobody yet, and no session", "SCORES 1/1", "NOBODY HAS POINTS YET", "hamburg-1")
    g = worker().game
    count = len(asked)
    wait(sh, 11000)
    check(asked[count:] == [["hello"]] * 2, "it asks for changes every 5 seconds (%r)" % (asked[count:],))

    def award(nick, *ids):
        for id in ids:
            g.committed(nick, id)
        worker().rev += 1

    award("Ada", "lease")
    wait(sh, 5200)
    see("an award shows up", " 1", "Ada", "10")
    award("Bob", "cache")
    award("cyd", "lease")
    award("Dee", "lease")
    award("Eve", "route")
    wait(sh, 5200)
    rows = [(op[2], op[3]) for op in PANEL.ops if op[0] == "text" and 20 < op[2] < 100]
    want = [(24 + 15 * i, s) for i, row in enumerate(((" 1", "Eve", "20"), (" 2", "Bob", "15"), (" 3", "Ada", "10"),
                                                     (" 3", "cyd", "10"), (" 3", "Dee", "10"))) for s in row]
    check(rows == want, "equal points have the same rank (%r)" % (rows,))
    count = len(asked)
    tap(sh, DOWN, UP)
    check(len(asked) == count, "one page has no other")
    for i in range(7):
        award("P%d" % i, "lease")
    wait(sh, 5200)
    see("more pages", "SCORES 1/3")
    tap(sh, DOWN)
    see("the second", "SCORES 2/3", " 3", "P0")
    award("P9", "lease", "cache")
    wait(sh, 5200)
    see("it stays on its page", "SCORES 2/3", "P0")
    tap(sh, DOWN)
    see("the third", "SCORES 3/3", "P6")
    tap(sh, DOWN)
    see("the first again", "SCORES 1/3", "P9", "25")
    tap(sh, UP)
    see("and back", "SCORES 3/3")
    count = PANEL.count
    wait(sh, 20000)
    check(PANEL.count == count, "nothing is drawn without a change")
    g.reload({"rules": None, "players": []})
    Say("board", {"n": 1, "rows": []}, {"n": 1, "rows": [[1, "Ada", 10]]})
    worker().rev += 1
    wait(sh, 5200)
    see("a page that is gone", "SCORES 1/1", "Ada")
    worker().state, worker().why = "off", ""
    wait(sh, 5200)
    see("the game ends", "NO GAME YET")
    done(sh)


def case_hotspot():
    h.case("offline mode has no invitation")
    sh = boot(names=("Ada",))
    enter(sh)
    choose(sh, "INVITATION")
    see("it says why", "NO INVITATION", "PLAY ON THIS BADGE")
    tap(sh, A)
    on_menu("back", "Ada")
    done(sh)

    h.case("a hotspot game with the real worker")
    NET[0] = fake_znet.shell_net(z)
    sh = boot(json=document(mode="hotspot"), start=False, citizen=False, **PAGES)
    controls(sh, ["start"])
    wait(sh, 1500)
    check(NET[0].mode == NET[0].MODE_HOTSPOT and worker().state == "on", "the network is up")
    open_app(sh, "Model Citizens")
    enter(sh)
    choose(sh, "INVITATION")
    shows_code("the invitation", BADGE)
    tap(sh, A)
    choose(sh, "EXPERT ROUNDS")
    see("the rounds for a laptop", "ON A LAPTOP", "BADGE'S WI-FI. THE PAGE IS", "192.168.4.1")
    tap(sh, A)
    NET[0].gone()
    wait(sh, 7000)
    choose(sh, "EXPERT ROUNDS")
    see("a menu from before the network went", "NOT NOW", "THE HOTSPOT WENT DOWN")
    tap(sh, A)
    check(not sees("EXPERT ROUNDS"), "the rounds are not offered without the network (%r)" % (words(),))
    choose(sh, "INVITATION")
    see("without the network", "NO INVITATION")
    check(not link(), "there is no code")
    done(sh)

    h.case("a hotspot game")
    sh = hotspot()
    enter(sh)

    def rows():
        return [op[3] for op in PANEL.ops if op[0] == "text" and op[1] == 4 and 18 <= op[2] < 90]

    check(rows() == ["LEADERBOARD", "INVITATION"], "only two entries (%r)" % (rows(),))
    check(not sees("Ada") and not sees("NEW PLAYER"), "no player, no joining")
    tap(sh, DOWN)
    see("where the key is", "THE GAME'S ADDRESS", "WI-FI KEY IS IN CONTROLS")
    tap(sh, B)
    shows_code("the invitation", BADGE)
    see("beside it", "INVITE", "SCAN", "A BACK", "C HIDE")
    tap(sh, B)
    shows_code("B does nothing", BADGE)
    tap(sh, DOWN)
    see("the line", "THE ADDRESS IN THE CODE", "192.168.4.1")
    wait(sh, 11000)
    see("it stays as text", "192.168.4.1")
    tap(sh, DOWN)
    count = PANEL.count
    wait(sh, 11000)
    check(PANEL.count == count and asked[-1] == ["invite"], "and is drawn once")
    w = worker()
    w.open = False
    wait(sh, 5200)
    see("admissions close", "NO INVITATION", "NO NEW PLAYERS NOW")
    check(app().view.link == "" and not link(), "the code is gone")
    tap(sh, B)
    see("still closed", "NO INVITATION")
    tap(sh, A, DOWN)
    see("the menu says so", "NO NEW PLAYERS CAN JOIN")
    w.open = True
    tap(sh, B)
    shows_code("admissions open", BADGE)
    w.state = "off"
    wait(sh, 5200)
    see("the game ends", "NO INVITATION", "NO GAME IS RUNNING")
    check(not link(), "without a code")
    w.state = "on"
    tap(sh, B)
    held = Hold("invite")
    wait(sh, 9500)
    see("a worker that does not answer", "NO REPLY")
    check(not link(), "takes it away, too")
    held.end()
    # A twice before the reply to hello: the screen stays, and so does the look.
    w.qr = BADGE
    for label in ("LEADERBOARD", "INVITATION"):
        to_name(sh)
        enter(sh)
        choose(sh, label)
        held = Hold("hello")
        tap(sh, A, A)
        held.end()
        check(sees("SCORES") or link(), "A, A leaves the screen up (%r)" % (words(),))
        w.state = "off"
        wait(sh, 5200)
        see("A, A on %s, then the game ends" % label, "NO GAME")
        check(not link(), "and no code is left")
        w.state = "on"
    tap(sh, B)
    w.qr = "http://" + "a" * 112 + "/"
    w.line = "l" * 52
    wait(sh, 5200)
    shows_code("the longest address", w.qr)
    tap(sh, UP)
    see("the longest line", "l" * 26)
    # The panel fails in the middle of a code.
    w.qr, w.line = BADGE, "192.168.4.1"
    tap(sh, A, DOWN, B)
    fill, errors = board.fill, [110]

    def stuck(*args):
        if errors and args[-1] == WHITE:
            raise OSError(errors.pop())
        return fill(*args)

    board.fill = stuck
    tap(sh, UP, DOWN)
    k.run(sh, 50)
    board.fill = fill
    shows_code("half a code is never shown", BADGE)
    cqr = z.modules(FG)["cqr"]
    real, cqr.draw = cqr.draw, lambda b, payload: b.fill(0, 0, 50, 50, WHITE) and False
    tap(sh, UP, DOWN)
    see("without a code", "NO CODE COULD BE MADE", "192.168.4.1")
    top = max([i for i, op in enumerate(PANEL.ops) if op == ("fill", 0, 0, 160, 120, DARK)])
    check(not [op for op in PANEL.ops[top:] if op[-1] == WHITE], "and nothing of it is left on the screen")
    cqr.draw = real
    # The leaderboard needs no session here either.
    tap(sh, A)
    choose(sh, "LEADERBOARD")
    see("the board", "SCORES 1/2", "Ada", "45", "Eve")
    w.rows[1] = [1, "Bob", 45]
    w.rev += 1
    wait(sh, 5200)
    check(words().count("45") == 2 and words().count(" 1") == 2, "it follows rev (%r)" % (words(),))
    tap(sh, DOWN)
    see("its second page", "SCORES 2/2", "Flo")
    check(w.other == [], "nothing else was asked (%r)" % (w.other,))

    part("the hotspot's worker ends")
    for way in ((), ("LEADERBOARD",), ("INVITATION",)):
        for restart in (False, True):
            end_worker(sh)
            begin(sh)
            to_name(sh)
            enter(sh)
            choose(sh, *way)
            check1(way != ("INVITATION",) or link(), "the code is shown")
            old = app().view.token
            end_worker(sh)
            if restart:
                begin(sh)
            if way:
                wait(sh, 5200)
            else:
                tap(sh, B)
            see("%r, %s" % (way, "restarted" if restart else "stopped"), "CTF STOPPED", "B AGAIN")
            v = app().view
            check(not link() and (v.link, v.line, v.token) == ("", "", None), "the invitation is forgotten")
            tap(sh, B)
            if restart:
                on_menu("the new run")
                check(app().view.token != old, "has its own token")
            else:
                see("no worker", "NO CTF RUNS")
            tap(sh, A, A)
    done(sh)


# ---- a phone game ----

BUTTON = {"U": UP, "D": DOWN, "A": A, "B": B}


def address(sid, id):
    """What the worker sends for the round, with the badge's address in it."""
    url = direct("round", sid, id)["url"]
    check1(url.startswith(SITE + "#" + id + ".") and len(url) == len(SITE) + len(id) + 10, "the address (%r)" % url)
    return url


def phone(url):
    """The six buttons that a phone shows after a right answer: all it knows is the address."""
    id, seed = url.split("#")[1].split(".")
    seed = int(seed, 16)
    return rounds.code(id, seed, rounds.solve(id, rounds.make(id, seed)))


def press_code(sh, code):
    for ch in code:
        tap(sh, BUTTON[ch])


def send(sh, code):
    """From the address of a round to the reply to a code."""
    tap(sh, B)
    press_code(sh, code)
    tap(sh, B)
    k.run(sh, 100)


def scanned(sh, sid, id, nick):
    url = address(sid, id)
    shows_code("round %s of %s" % (id, nick), url)
    see("what to do", id.upper(), "SCAN,", "SOLVE,", "B CODE", "UP OR", "CARDS", "A LIST", "C HIDE")
    check(nick not in url and not sees(nick), "without the nickname")
    return url


def phone_game(*names, **changes):
    changes["mode"] = "phone"
    sh = boot(document(**changes), names=names or ("Ada", "Bob"))
    enter(sh)
    return sh


def nothing_left(what):
    v = app().view
    check(v is None or (v.url, v.code, v.value, v.data) == ("", "", None, None) and not sees("SOLVE,"),
          "%s: no address, seed or code is left (%r)" % (what, v and (v.url, v.code, v.value)))


def case_phone():
    h.case("phone: the answer view without six presses")
    sh = phone_game()
    choose(sh, "Ada", "LEASE")
    shown = PANEL.ops
    tap(sh, B, UP, A, B)
    see("three are in", "3 OF 6")
    wait(sh, 14000)
    tap(sh, DOWN)
    wait(sh, 14000)
    see("a press starts the time again", "4 OF 6")
    wait(sh, 1100)
    check(PANEL.ops == shown, "without a press the address shows again (%r)" % (words(),))
    check(app().view.code == "", "and the presses are gone")
    tap(sh, B)
    see("from the start", "0 OF 6")
    tap(sh, UP)
    wait(sh, 181000)
    check(PANEL.ops == CARD, "three minutes on the phone: the name card (%r)" % (words(),))
    enter(sh)
    choose(sh, "Ada", "LEASE")
    check(PANEL.ops == shown, "the way back shows the same address (%r)" % (words(),))
    tap(sh, B)
    see("and the answer view", "0 OF 6")
    press_code(sh, "UDABUD")
    tap(sh, A)
    see("A enters it again", "0 OF 6")
    press_code(sh, "UDABUD")
    for mask in (UP, DOWN):
        tap(sh, mask)
        check(PANEL.ops == shown and app().view.code == "", "UP and DOWN leave it (%r)" % (words(),))
        tap(sh, B)
        press_code(sh, "UDABUD")
    count = len(asked)
    wait(sh, 20000)
    check(asked[count:] == [["hello"]] * 4, "it looks every 5 seconds (%r)" % (asked[count:],))
    see("and keeps the code", "U D A B U D")
    done(sh)

    h.case("phone: two players solve all rounds through the address and the code")
    sh = phone_game()
    on_menu("players take turns, as offline", "Ada", "Bob", "NEW PLAYER")
    total = 0
    for id in PHONE:
        total += POINTS[id]
        for sid, nick in ((1, "Ada"), (2, "Bob")):
            choose(sh, nick, id.upper())
            url = scanned(sh, sid, id, nick)
            code = phone(url)
            tap(sh, B)
            see("the answer view, and its press does not count", "PHONE CODE", "0 OF 6 ARE IN", "NO PRESS FOR 15 S",
                "C HIDE", nick)
            for n, ch in enumerate(code[:5]):
                tap(sh, BUTTON[ch])
                see("press %d" % (n + 1), "%d OF 6 ARE IN" % (n + 1))
            tap(sh, BUTTON[code[5]])
            see("the entered code", "THE CODE YOU ENTERED", " ".join(code), "A AGAIN", "B SEND", "UP OR DOWN")
            check(asked[-1][0] != "code", "nothing is sent yet")
            tap(sh, B)
            k.run(sh, 100)
            check(asked[-1] == ["code", sid, id, code], "the code goes to the player's session (%r)" % (asked[-1],))
            see("solved", "SOLVED", FLAGS[id], "YOU NOW HAVE %d POINTS" % total, nick)
            tap(sh, A, A)
    on_menu("both have all points", "45 P")
    choose(sh, "Ada", "LEASE")
    send(sh, phone(address(1, "lease")))
    see("again", "SOLVED BEFORE", "45 POINTS")
    tap(sh, A)
    choose(sh, "LEASE")
    tap(sh, UP)
    see("the round of a solved one", "SCAN WITH A PHONE", "CODE FROM THE PHONE", "READ THE CARDS", "ANSWER", "HINT",
        "LESSON")
    choose(sh, "SCAN")
    shows_code("the address again", address(1, "lease"))
    tap(sh, A)
    see("A goes to the list", "LEASE", "45 P")
    nothing = app().view
    check(nothing.url == "", "which drops the address (%r)" % nothing.url)
    done(sh)

    h.case("phone: the badge's cards as the second way")
    sh = phone_game()
    choose(sh, "Ada", "LEASE")
    for mask in (UP, DOWN):
        tap(sh, mask)
        check(chosen() == "READ THE CARDS" and not sees("SOLVE,"), "the cards are marked (%r)" % chosen())
        check(z.operations(FG) == 1, "and nothing looks after the address (%d)" % z.operations(FG))
        count = len(asked)
        wait(sh, 6000)
        check(asked[count:] == [] and sees("READ THE CARDS"), "the list stays (%r %r)" % (asked[count:], words()))
        choose(sh, "SCAN")
    tap(sh, UP)
    choose(sh, "ANSWER")
    take(sh, answer_of(1, "lease"))
    tap(sh, B)
    k.run(sh, 100)
    see("they count, too", "SOLVED", "10 POINTS")
    done(sh)

    h.case("phone: a code of another round, seed or player")
    sh = phone_game()
    choose(sh, "Ada", "LEASE")
    url = address(1, "lease")
    seed_text = url.split(".")[-1]
    right = phone(url)
    others = (("round", phone(address(1, "cache"))), ("player", phone(address(2, "lease"))),
              ("seed", phone(url.replace(seed_text, "%08x" % (int(seed_text, 16) ^ 1)))))
    for what, code in others:
        check1(code != right, "the codes differ")
        send(sh, code)
        see("a code of another %s" % what, "NOT RIGHT", "CHECK THE CODE ON THE PHONE", "THREE WRONG", "B AGAIN")
        tap(sh, B)
        see("B enters again", "0 OF 6")
        wait(sh, 15100)
    check(worker().points(1, "") == 0, "no points")
    send(sh, right)
    see("then the player waits", "PLEASE WAIT", "NOT CHECKED", "B SEND" if sees("SEND IT NOW") else "A ROUND")
    wait(sh, 31000)
    tap(sh, B)
    k.run(sh, 100)
    see("the same code counts", "SOLVED", "10 POINTS")
    check(asked[-1] == ["code", 1, "lease", right] and asked[-2] == asked[-1], "it was sent again (%r)" % (asked[-2:],))
    done(sh)

    h.case("phone: every reply to a code")
    sh = phone_game("Ada")
    choose(sh, "Ada", "LEASE")
    code = phone(address(1, "lease"))
    before = len(asked)
    Failing(EBUSY + 100)
    send(sh, code)
    see("not saved", "NO POINTS YET", "COULD NOT SAVE", "B SEND")
    Say("code", {"err": "full"})
    tap(sh, B)
    k.run(sh, 100)
    see("no room", "NO POINTS YET", "TELL THE WEARER", "B SEND")
    held = Hold("code")
    tap(sh, B)
    k.run(sh, 400)
    see("it takes a while", "CHECKING YOUR ANSWER", "SAVING", "A STOP")
    wait(sh, 15000)
    see("no reply yet", "NO REPLY YET", "COUNTS ONLY ONCE", "A ROUND", "B SEND")
    held.end()
    tap(sh, B)
    k.run(sh, 100)
    check([a for a in asked[before:] if a[0] == "code"] == [["code", 1, "lease", code]] * 4, "a repeat sends the same code")
    see("then it counts", "SOLVED", "10 POINTS")
    tap(sh, A)
    choose(sh, "CACHE")
    tap(sh, B)
    press_code(sh, "UUUUUU")
    Say("code", *[{"err": "busy"}] * 6)
    tap(sh, B)
    wait(sh, 6100)
    see("busy", "STILL SAVING", "B SEND")
    tap(sh, A)
    choose(sh, "SCAN")
    tap(sh, B)
    press_code(sh, "UUUUUU")
    held = Hold("code")
    tap(sh, B)
    tap(sh, A)
    see("A stops waiting", "U U U U U U", "B SEND")
    count = len(asked)
    wait(sh, 5200)
    check(asked[count:] == [["hello"]], "and the view looks on (%r)" % (asked[count:],))
    held.end()
    direct_end(1)
    tap(sh, B)
    see("the session is over", "SESSION ENDED")
    nothing_left("an ended session")
    done(sh)

    h.case("phone: the longest texts")
    long = ("W" * 16, "X" * 16)
    site = "https://" + "a" * 60 + ".dev/" + "p" * 6 + "/"
    check1(len(site) == 80, "the longest site")
    sh = phone_game(*long, site=site, season="s" * 24)
    choose(sh, long[0], "ROUTE")
    url = direct("round", 1, "route")["url"]
    shows_code("the longest address of a round", url)
    cqr_ = z.modules(FG)["cqr"]
    real, cqr_.draw = cqr_.draw, lambda b, payload: False
    tap(sh, UP)
    choose(sh, "SCAN")
    see("without a code", "NO CODE COULD BE MADE", url[:26], url[78:], "A LIST", "B CODE", "CARDS")
    cqr_.draw = real
    send(sh, phone(url))
    see("the longest name", "SOLVED", long[0])
    done(sh)

    h.case("phone: the game or the session ends behind the view")
    views = (("address", ()), ("answer view", (B, UP)), ("entered", (B, UP, UP, UP, UP, UP, UP)))
    sh = phone_game("Ada")
    for name, masks in views:
        for what in ("session", "mode", "state", "worker", "restart"):
            to_name(sh)
            end_worker(sh)
            begin(sh)
            game(sh)
            enter(sh)
            choose(sh, "Ada", "LEASE")
            tap(sh, *masks)
            if what == "session":
                direct_end(1)
            elif what == "mode":
                worker().settings.mode = "offline"
            elif what == "state":
                worker().state, worker().why = "off", ""
            else:
                end_worker(sh)
                if what == "restart":
                    begin(sh)
                    game(sh, "Eve")
            wait(sh, 5100)
            want = {"session": "SESSION ENDED", "mode": "LEADERBOARD", "state": "NO GAME YET"}.get(what, "CTF STOPPED")
            see("%s, %s" % (name, what), want)
            nothing_left("%s, %s" % (name, what))
            shown, count = PANEL.ops, len(asked)
            tap(sh, B, UP, DOWN, A, B)
            check(PANEL.ops == shown and len(asked) == count,
                  "%s, %s: a press meant for the code does nothing (%r)" % (name, what, words()))
            if what == "session":
                wait(sh, 1500)
                tap(sh, B)
                on_menu("%s: then B leads to the menu" % name)
    done(sh)

    h.case("phone: a look that gets no reply")
    sh = phone_game("Ada")
    choose(sh, "Ada", "LEASE")
    for name, masks, text in (("address", (), "SOLVE,"), ("answer view", (B, UP), "1 OF 6"),
                              ("entered", (B, UP, UP, UP, UP, UP, UP), "U U U U U U")):
        tap(sh, *masks)
        shown = PANEL.ops
        held = Hold("hello")
        wait(sh, 9500)
        check(PANEL.ops == shown, "%s, no reply: the view stays (%r)" % (name, words()))
        held.end()
        if name == "answer view":
            tap(sh, UP)  # its time starts again
            text = "2 OF 6"
        Say("hello", *[{"err": "busy"}] * 6)
        wait(sh, 11500)
        see("%s, busy" % name, text)
        count = len(asked)
        wait(sh, 5100)
        check(asked[count:] == [["hello"]], "%s: it looks on (%r)" % (name, asked[count:]))
        if name == "answer view":
            wait(sh, 15000)  # given up, for the next part
    done(sh)

    h.case("phone: hide, HOME, a full queue and time")
    sh = phone_game()

    def way(*masks):
        return lambda sh: (choose(sh, "Ada", "LEASE"), tap(sh, *masks) if masks else None)

    every_screen(sh, (("address", way(), "SOLVE,"), ("answer view", way(B, UP), "1 OF 6"),
                      ("entered", way(B, UP, UP, UP, UP, UP, UP), "B SEND")))
    done(sh)


# How to reach the screens of a hotspot game.
def shared():
    def way(*path):
        return lambda sh: [choose(sh, step) if type(step) is str else tap(sh, step) for step in path]

    return (
        ("hotspot menu", way(), "LEADERBOARD"),
        ("hotspot board", way("LEADERBOARD"), "SCORES 1/2"),
        ("invitation", way("INVITATION"), "INVITE"),
        ("invitation, text", way("INVITATION", UP), "192.168.4.1"),
    )


# How to reach every screen from the menu, offline with Ada and Bob.
def screens():
    def answer(sh, wrong):
        choose(sh, "Ada", "ROUTE", "ANSWER")
        take(sh, [0, 0, 0] if wrong else answer_of(1, "route"))

    def three(sh):
        answer(sh, True)
        for _ in range(4):
            if sees("PLEASE WAIT"):
                break
            tap(sh, B, B)
            if sees("ROUTE 1/3"):
                take(sh, [0, 0, 0])
            elif not sees("PLEASE WAIT"):
                break

    def solved(sh):
        wait(sh, 31000)  # after three()
        solve_bob(sh)

    def solve_bob(sh):
        choose(sh, "Bob")
        solve_here(sh, 2, "cache")

    def held(sh):
        Hold("pick")
        answer(sh, False)
        tap(sh, B)
        k.run(sh, 400)

    def go(*labels):
        return lambda sh: choose(sh, *labels)

    def then(way, *masks):
        return lambda sh: (way(sh), tap(sh, *masks))

    names = then(go("NEW PLAYER"), B)
    return (
        ("menu", go(), "LEADERBOARD"),
        ("notice", go("NEW PLAYER"), "PUBLIC"),
        ("names", names, "WRITE A NAME"),
        ("keys", lambda sh: (names(sh), choose(sh, "WRITE A NAME"), write(sh, "Me", False)), "Me"),
        ("rounds", go("Ada"), "LEASE"),
        ("round", go("Ada", "LEASE"), "HINT"),
        ("cards", go("Ada", "LEASE", "READ THE CARDS"), "LEASE 1/3"),
        ("picks", go("Ada", "LEASE", "ANSWER"), "Card 1 of 4"),
        ("last look", lambda sh: answer(sh, False), "B SEND"),
        ("board", go("LEADERBOARD"), "SCORES"),
        ("hint", go("Ada", "LEASE", "HINT"), "A phone discovers"),
        ("message", go("Ada", "RELAY"), "NOT HERE"),
        ("three wrong answers", three, "PLEASE WAIT"),
        ("solved", solved, "SOLVED"),
        ("lesson", lambda sh: (solve_bob(sh), tap(sh, B)), "LESSON"),
        ("waiting for an answer", held, "ONE MOMENT"),
    )


def reach(sh, way, text):
    if PANEL.ops != CARD:
        to_name(sh)
    w = worker()
    if type(w.answer) is Hold:
        w.answer.end()
    enter(sh)
    way(sh)
    check1(sees(text), "the screen shows %r (%r)" % (text, words()))


def case_screens():
    h.case("hide, HOME, a full queue and time on every screen")
    sh = boot(names=("Ada", "Bob"))
    every_screen(sh, screens())
    check(worker().state == "on" and [n for n in worker().names if n] == ["Ada", "Bob"], "both still play")
    done(sh)
    h.case("the same in a hotspot game")
    sh = hotspot()
    every_screen(sh, shared())
    done(sh)


def every_screen(sh, all):
    gen = z.occupant(WK)
    for name, way, text in all:
        reach(sh, way, text)
        # C covers it at once, and nothing runs until the next C.
        PANEL.count = 0
        k.press(sh, C)
        check(PANEL.count == 1 and PANEL.ops == QUIET, "%s: C shows the break in one frame (%d %r)" % (
            name, PANEL.count, words()))
        check(z.operations(FG) == 0 and app().view is None, "%s: no timer, request or view on the break (%d)" % (
            name, z.operations(FG)))
        wait(sh, 6000)
        tap(sh, A, B, UP, DOWN)
        check(PANEL.count == 1 and z.operations(FG) == 0, "%s: the break stays" % name)
        tap(sh, C)
        check(PANEL.ops == CARD, "%s: then the name" % name)

        # HOME, with a button that was pressed before it.
        for before in ((), (B,), (C,), (UP, B, A)):
            reach(sh, way, text)
            for mask in before:
                z.post(FG, sh.fg_gen, k.EV_BUTTONS, mask)
            if before:
                z.press_home()
                k.run(sh, 20)
            else:
                k.press(sh, HOME)
            check1(z.phase(FG) == k.HELD, "%s: HOME holds the app" % name)
            PANEL.count = 0
            wait(sh, 200000 if not before else 100)
            check1(PANEL.count == 0, "%s: a held app draws nothing" % name)
            count = len(asked)
            k.press(sh, A)
            k.run(sh, 50)
            check(PANEL.ops == CARD and PANEL.count == 1 and app().view is None and len(asked) == count,
                  "%s, %r, HOME: back on the name in one frame (%d %r)" % (name, before, PANEL.count, words()))
        tap(sh, B, DOWN, DOWN, DOWN)
        count = len(asked)
        tap(sh, B)
        check(asked[count:] == [["hello"]], "%s: then the CTF asks hello (%r)" % (name, asked[count:]))
        tap(sh, C, C)

        # A full queue may have swallowed EV_RESUMED.
        for masks, want in (((B, A) * 4, "name"), ((B, DOWN, C, B, B, B, B, A), "break")):
            reach(sh, way, text)
            PANEL.count = 0
            for mask in masks:
                z.post(FG, sh.fg_gen, k.EV_BUTTONS, mask)
            k.run(sh, 50)
            check((PANEL.ops == CARD if want == "name" else PANEL.ops == QUIET) and PANEL.count == 1 and app().view is None,
                  "%s, a full queue: the %s (%r)" % (name, want, words()))

        # Time.
        reach(sh, way, text)
        wait(sh, 178000)
        check(PANEL.ops != CARD, "%s: three minutes without a button" % name)
        wait(sh, 2500)  # neither a countdown nor a reply starts them again
        check(PANEL.ops == CARD and app().view is None, "%s: then the name (%r)" % (name, words()))
        check1(z.operations(FG) == 0, "%s: without a timer" % name)
    check(z.occupant(WK) == gen, "the worker never stopped")


def case_display():
    h.case("a dark panel, a busy one, sleep and USB")
    sh = boot(names=("Ada", "Bob"))
    enter(sh)
    choose(sh, "Ada", "LEASE", "ANSWER")
    sh.set_auto_blank(30000)
    wait(sh, 31000)
    check(sh.blanked, "the panel is dark")
    k.press(sh, A)
    k.run(sh, 30)
    check(not sh.blanked and sees("LEASE 1/4"), "the first press only lights it (%r)" % (words(),))
    tap(sh, A)
    see("the second counts", "READ THE CARDS")
    sh.set_auto_blank(0)
    # The panel is still busy with the last frame.
    real, board.ready = board.ready, lambda: False
    count = PANEL.count
    tap(sh, B, DOWN, B, B, B)
    check(PANEL.count == count and app().view.page == 3, "a busy panel holds up no button")
    board.ready = real
    k.run(sh, 20)
    check(PANEL.count == count + 1 and sees("LEASE 4/4"), "it gets the last screen once it is ready")
    text, errors = board.text, [110, 110]

    def late(*args):
        if errors and z.current() is not None:
            raise OSError(errors.pop())
        return text(*args)

    board.text = late
    tap(sh, B)
    k.run(sh, 50)
    board.text = text
    see("a timeout of the display", "B SEND")
    # Sleep, and the start after it.
    check(sh.quiesce() and z.occupant(FG) == 0 and z.occupant(WK) == 0, "sleep stops both")
    sh.start_defaults()
    k.run(sh, 200)
    open_app(sh, "Model Citizens")
    enter(sh)
    see("no game comes back by itself", "NO GAME YET")
    controls(sh, ["start"])
    direct("join", "Ada")
    open_app(sh, "Model Citizens")
    enter(sh)
    choose(sh, "Ada", "LEASE", "READ THE CARDS")
    k.press(sh, HOME)
    check(k.select(sh, "USB disk mode"), "USB disk mode is listed")
    try:
        k.press(sh, A)
        check(False, "disk mode did not reset")
    except SystemExit:
        pass
    h.down()
    k.disk_boot()
    zdc._sim_eject()
    h.down()
    sh = k.shell()
    k.run(sh, 100)
    open_app(sh, "Model Citizens")
    check(PANEL.ops == CARD, "after USB the name")
    enter(sh)
    see("and no game", "NO GAME YET")
    done(sh)


class Short:
    """Stands in for a function of the app that runs out of memory."""

    def __init__(self, where, name, times=1):
        self.where, self.name, self.times = where, name, times
        self.real = getattr(where, name)
        setattr(where, name, self)

    def __call__(self, *args):
        if self.times:
            self.times -= 1
            raise MemoryError
        return self.real(*args)

    def end(self):
        check1(self.times == 0, "%s ran out of memory" % self.name)
        setattr(self.where, self.name, self.real)


def case_memory():
    h.case("lack of memory")
    sh = boot(names=("Ada",))
    m = z.modules(FG)["main"]
    short = Short(m, "load_game")
    enter(sh)
    see("no memory for the module", "GAMES", "NOT ENOUGH MEMORY JUST NOW")
    short.end()
    tap(sh, B)
    on_menu("the next try", "Ada")
    ctf = z.modules(FG)["ctf"]
    # In a button, a reply, a request and the timer.
    for what, name, then in (("a button", "press", lambda: tap(sh, B)), ("a reply", "answer", lambda: tap(sh, B)),
                             ("a request", "ask", lambda: tap(sh, B)),
                             ("the timer", "tick", lambda: wait(sh, 5200))):
        if name == "tick":
            choose(sh, "LEADERBOARD")
        short = Short(app().view, name)
        then()
        see("no memory in " + what, "NO MEMORY", "FREE JUST NOW", "A BACK", "B AGAIN")
        check(app().view.rid == 0 and z.operations(FG) == 1, "only the idle timer is left (%d)" % z.operations(FG))
        short.end()
        tap(sh, B)
        on_menu("B asks again", "Ada")
    # While a screen is drawn, the last one stays and the new one follows.
    short = Short(app().view, "draw", 2)
    tap(sh, DOWN)
    wait(sh, 300)
    short.end()
    check(chosen() == "NEW PLAYER", "the screen follows (%r)" % chosen())
    # Before the app knows the button. C must cover the screen all the same.
    for mask, want in ((B, CARD), (C, QUIET)):
        for name in ("note", "drain"):
            to_name(sh)
            enter(sh)
            choose(sh, "Ada", "LEASE")
            short = Short(app(), name)
            tap(sh, mask)
            wait(sh, 300)
            short.end()
            check(PANEL.ops == want and app().view is None, "a lost button, %s in %s (%r)" % (mask, name, words()))
    # A C behind the button that runs out of memory.
    to_name(sh)
    enter(sh)
    short = Short(app(), "press")
    z.post(FG, sh.fg_gen, k.EV_BUTTONS, DOWN)
    z.post(FG, sh.fg_gen, k.EV_BUTTONS, C)
    wait(sh, 300)
    short.end()
    check(PANEL.ops == QUIET and app().view is None, "a C behind it still opens the break (%r)" % (words(),))
    done(sh)


def case_missing():
    h.case("a copy without ctf.py")
    f = FILES.pop("apps/citizen/ctf.py")
    try:
        sh = boot()
        enter(sh)
        see("it says so", "GAMES", "THIS GAME IS NOT INSTALLED")
        tap(sh, DOWN)
        check("THIS GAME IS NOT INSTALLED" not in words(), "the next entry is a game")
        tap(sh, B)
        check(app().game is not None, "which can be played")
        done(sh)
    finally:
        FILES["apps/citizen/ctf.py"] = f


def case_long():
    h.case("the heap over many rounds")
    import gc

    sh = boot(names=("Ada", "Bob"))
    used = []
    ways = [s for s in screens() if s[0] not in ("three wrong answers", "waiting for an answer")]
    for n in range(5):
        for name, way, text in ways:
            reach(sh, way, text)
            to_name(sh)
        del sh.logged.lines[:], sh.events[:], asked[:]
        z._s["launches"][:] = []
        for _ in range(3):
            gc.collect()
        used.append(gc.mem_alloc())
    print("heap in use on the name card, by round: %s" % " ".join([str(v) for v in used]))
    check(abs(used[-1] - used[1]) <= 1024, "it does not grow (%d)" % (used[-1] - used[1]))
    done(sh)


only = sys.argv[4:]
for name in sorted([n for n in globals() if n.startswith("case_")], key=lambda n: (n != "case_play", n)):
    if not only or name[5:] in only:
        try:
            globals()[name]()
        except Exception as e:  # noqa: BLE001 - an app that has stopped, say
            sys.print_exception(e)
            check(False, "%s was cut short: %r" % (name, e))
            del faults[:], PANEL.bad[:]
            h.down()
for kind in sorted(PANEL.kinds):
    print("frame: " + json.dumps([kind, PANEL.kinds[kind][1]]))
for address in sorted(PANEL.codes):
    print("code: " + json.dumps([address, PANEL.codes[address]]))
h.finish("test_ctf")

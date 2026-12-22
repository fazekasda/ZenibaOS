# SPDX-License-Identifier: Apache-2.0
#
# The whole citizen badge app under the V1 shell, with its real artwork, QR
# encoder and games, on the unix port of the shell checks
# (experiment/launcher/test/run.py starts it):
#
#   micropython -X heapsize=96M test_smoke.py <src> <fakes> <volumes test dir>
#
# Each round wins, loses, replays and leaves the three games and shows every
# contact. The buttons go through the shell and the clock is virtual, so a
# run repeats exactly. What a screen is comes from what was presented, not
# from the app's own idea of it:
#
# - a contact frame must hold exactly the code of an enabled contact, and
#   only the button that asks for a code may lead to one;
# - a break frame must hold the name and nothing else, and nothing runs;
# - the app never has more than one timer, and as much memory in use after
#   the last round as after the second.
#
# The games' internals are read only to choose the next button. The clock
# says nothing about how long a callback takes. Prints "test_smoke: ok".
import gc
import sys

APP = sys.argv[1] + "/apps/citizen/"
NAMES = ("app.json", "cart.py", "circuit.py", "cqr.py", "escape.py", "jersey10.bin", "main.py", "runner.py",
         "settings.py")


def _read(name):
    with open(APP + name, "rb") as f:
        return f.read()


# Read now, while the host root is still mounted.
FILES = dict(("apps/citizen/" + n, _read(n)) for n in NAMES)

import shellkit as k  # noqa: E402
from shellkit import A, B, C, DOWN, FG, HOME, UP, board, check, h, z  # noqa: E402

ROUNDS = 6
SLACK = 512  # bytes the heap may move by between rounds
NAME = "Zoë"
TOPICS = ("ASK ME ABOUT ZENIBAOS", "SECOND TOPIC")
CONTACTS = (
    ("Email", True, "mailto:pixel@example.org"),
    ("GitHub", True, "https://github.com/example-citizen"),
    ("Signal", True, "https://signal.me/#eu/" + "Ab9-_xYz" * 8),
    ("Discord", False, "https://discord.gg/hidden-invite"),
    ("Telegram", True, "https://t.me/example_citizen"),
    ("Matrix", True, "https://matrix.to/#/@pixel:example.org"),
)
SHOWN = [c for c in CONTACTS if c[1]]
WHITE = 0xFFFF  # only a code's light modules have it
PICKS = ("ESCAPE", "PACKET", "CIRCUIT")


class Clock:
    """The app's clock on the fixture's virtual time."""

    def ticks_ms(self):
        return z._ticks_ms()

    def ticks_add(self, t, ms):
        return t + ms

    def ticks_diff(self, a, b):
        return a - b


class Recorder:
    def __init__(self):
        self.ops = []

    def fill(self, *a):
        self.ops.append(("fill",) + a)

    def text(self, *a):
        self.ops.append(("text",) + a)


def expected():
    """The operations of every code, name card and break frame, drawn by the
    app's own artwork and encoder without the app."""
    sys.path.insert(0, APP[:-1])
    real, sys.modules["_zeniba"] = z, type("Files", (), {"read": staticmethod(_read)})
    try:
        import cart
        import cqr

        def ops(draw, *args):
            r = Recorder()
            draw(r, *args)
            return r.ops

        codes = [ops(cqr.draw, c[2]) for c in SHOWN]
        cards = [ops(cart.card, NAME, topic, frame) for topic in TOPICS for frame in range(40)]
        return codes, cards, ops(cart.quiet, NAME)
    finally:
        sys.modules["_zeniba"] = real
        sys.path.pop(0)


CODES, CARDS, QUIET = expected()


class Panel:
    """Stands in for present(): says what each of the app's frames is and
    keeps that word only, so the fixture's own memory does not grow."""

    def __init__(self):
        self.real = board.present
        self.total = 0
        self.crowded = 0  # the most timers seen at once
        self.odd = []  # frames that are nothing the app may show
        self.clear()

    def clear(self):
        self.kinds = []  # without repeats
        self.count = 0

    def kind(self):
        ops, texts = board._state["ops"], board._state["texts"]
        if any(link in t for t in texts for link in LINKS):
            return "LINK IN TEXT"
        if any(op[-1] == WHITE for op in ops):
            for i, code in enumerate(CODES):
                rest = ops[1 + len(code):]
                if ops[1:1 + len(code)] == code and all(op[0] == "text" and op[1] >= 120 for op in rest):
                    return "CODE %d" % i
            return "UNKNOWN CODE"
        if ops == QUIET or ops[1:] == QUIET:
            return "BREAK"
        if ops in CARDS:
            return "NAME"
        if "GAMES" in texts and "B PLAY" in texts:
            return "PICK " + texts[2]
        if "LEVEL CLEAR" in texts or "RUN OVER" in texts:
            return "WON" if "LEVEL CLEAR" in texts else "LOST"
        if "A LEFT" in texts:
            return "PLAY 0"
        if "A SHIELD" in texts:
            return "PLAY 1"
        if "CIRCUIT" in texts and "B TURN" in texts:
            return "PLAY 2"
        return "UNKNOWN %r" % texts

    def present(self, vsync=False):
        if z.current() is None:
            return self.real(vsync)
        kind = self.kind()
        self.total += 1
        self.count += 1
        if kind.startswith(("UNKNOWN", "LINK")):
            self.odd.append(kind)
        if not self.kinds or self.kinds[-1] != kind:
            self.kinds.append(kind)
        timers()
        del board._state["frames"][:]
        return self.real(vsync)


# Without the scheme, and the disabled contact's too.
LINKS = [c[2].split(":", 1)[1].lstrip("/") for c in CONTACTS]
PANEL = Panel()


def launch(motion=True):
    entries = ", ".join('{"service": "%s", "enabled": %s, "payload": "%s"}' % (s, "true" if on else "false", link)
                        for s, on, link in CONTACTS)
    files = dict(FILES)
    files["apps/citizen/settings.json"] = ('{"name": "%s", "topics": ["%s", "%s"], "motion": %s, "contacts": [%s]}' % (
        (NAME,) + TOPICS + ("true" if motion else "false", entries))).encode()
    k.volume(files)
    sh = k.shell()
    board.present = PANEL.present
    check(k.select(sh, "Model Citizens"), "the launcher lists the app")
    PANEL.clear()
    k.press(sh, A)
    app().time = Clock()
    k.run(sh, 20)
    check(PANEL.kinds == ["NAME"], "it opens on the name (%r)" % PANEL.kinds)
    return sh


def app():
    return z.modules(FG)["main"]


def game():
    return app().APP.game


def timers():
    PANEL.crowded = max(PANEL.crowded, z.operations(FG))


def push(sh, mask, *want):
    """One press. Everything presented until the panel is quiet must be want."""
    PANEL.clear()
    k.press(sh, mask)
    timers()
    if PANEL.kinds != list(want):
        check(False, "button %d shows only %r (%r)" % (mask, want, PANEL.kinds))


def wait(sh, ms, *want):
    PANEL.clear()
    k.run(sh, ms)
    timers()
    check(PANEL.kinds == list(want), "%d s without a button: %r (%r)" % (ms // 1000, want, PANEL.kinds))


def rest(sh):
    """The app is on a break: nothing runs until C is pressed."""
    a = app().APP
    check(z.operations(FG) == 0 and z.queued(FG) == 0, "no timer on a break")
    check(a.game is None and a.result is None, "no game is kept on a break")
    PANEL.clear()
    k.run(sh, 100000)
    check(PANEL.count == 0 and z.operations(FG) == 0, "nothing is drawn during it (%d)" % PANEL.count)
    for mask in (UP, DOWN, A, B):
        push(sh, mask)  # and draws nothing
    push(sh, C, "NAME")


def pick(sh, i):
    push(sh, B, "PICK ESCAPE")
    for j in range(i):
        push(sh, DOWN, "PICK " + PICKS[j + 1])


# ---- playing. Each returns once the game is over. ----


def lose_escape(g, e):
    """The shortest way into a drone's view, as buttons."""
    m = g.map
    seen, todo = {m.start}, [(m.start, ())]
    for state, route in todo:
        for button, to in zip((e.UP, e.DOWN, e.LEFT, e.RIGHT), m.near[state & 255]):
            new = None if to < 0 else e.step(m, state, to)
            if new is None or new in seen:
                continue
            if new < 0:
                return route + (button,)
            seen.add(new)
            todo.append((new, route + (button,)))


def play_escape(sh, win):
    g, e = game(), z.modules(FG)["escape"]
    route = e.solve(g.map, 100000)[0] if win else lose_escape(g, e)
    for button in route[:-1]:
        push(sh, button, "PLAY 0")
    push(sh, route[-1], "WON" if win else "LOST")


def play_circuit(sh, win):
    g = game()
    if win:
        turns = [(cell, g.turns_needed(cell)) for cell in range(len(g.tiles))]
    else:
        # Spend every move on one tile that cannot restore the power alone.
        turns = [(cell, 1000) for cell in range(len(g.tiles)) if cell not in g.locked and whole(g, cell)][:1]
    for cell, count in turns:
        while count and g.row != cell // g.size:
            push(sh, DOWN, "PLAY 2")
        while count and g.col != cell % g.size:
            push(sh, A, "PLAY 2")
        while count and app().APP.game is g:
            k.press(sh, B)
            count -= 1
        if app().APP.game is not g:
            break


def whole(g, cell):
    """No turn of this tile alone restores the power."""
    tiles, good = g.tiles, True
    g.tiles = list(tiles)
    for _ in range(4):
        g.tiles[cell] = (g.tiles[cell] << 1 | g.tiles[cell] >> 3) & 15
        g.trace()
        good = good and not g.solved()
    g.tiles = tiles
    g.trace()
    return good


def play_runner(sh, win):
    g, r = game(), z.modules(FG)["runner"]
    used = [False, False]
    for _ in range(20000):
        if app().APP.game is not g:
            return used
        if g.row < g.rows and not g.inside:
            cells = [g.cells[3 * g.row + lane] for lane in range(3)]
            bad = [lane for lane in range(3) if cells[lane] in (r.FIREWALL, r.CORRUPT)]
            near = sorted(range(3), key=lambda lane: abs(lane - g.lane))
            if win:
                lanes = [n for n in near if abs(n - g.lane) < 2 and n not in bad]
                lanes = [n for n in lanes if cells[n] == r.BANDWIDTH] or lanes
            else:
                lanes = [n for n in near if n in bad]
            if lanes[0] != g.lane:
                k.press(sh, DOWN if lanes[0] > g.lane else UP)
                continue
            if win and not used[1] and g.charge >= r.BOOST_COST:
                k.press(sh, B)
                used[1] = g.boost > 0
                continue
            if win and used[1] and not used[0] and g.charge >= r.SHIELD_COST:
                k.press(sh, A)
                used[0] = g.shield
                continue
        k.run(sh, 20)
    return used


PLAY = (play_escape, play_runner, play_circuit)


def play(sh, i, win):
    PANEL.clear()
    used = PLAY[i](sh, win)
    k.run(sh, 20)
    want = "WON" if win else "LOST"
    a = app().APP
    check(PANEL.kinds[-1] == want and set(PANEL.kinds) <= {"PLAY %d" % i, want},
          "%s: %s (%r)" % (PICKS[i], want, PANEL.kinds))
    check(a.game is None and not a.live, "the finished game is let go")
    if i == 1 and win:
        check(used == [True, True], "the runner used its shield and its boost")


def case_game(sh, i):
    pick(sh, i)
    push(sh, B, "PLAY %d" % i)
    first = seed_of()
    play(sh, i, False)
    push(sh, B, "PLAY %d" % i)
    check(seed_of() == first, "a lost level is played again on the same map")
    play(sh, i, True)
    push(sh, UP)
    push(sh, B, "PLAY %d" % i)
    check(seed_of()[0] == 2, "a won one leads to level 2")
    PANEL.clear()
    k.run(sh, 200)
    check(PANEL.kinds == (["PLAY 1"] if i == 1 else []), "only the runner moves by itself (%r)" % PANEL.kinds)
    # Each way out of a running game.
    push(sh, C, "BREAK")
    rest(sh)
    pick(sh, i)
    push(sh, B, "PLAY %d" % i)
    home(sh, "NAME")


def seed_of():
    a = app().APP
    return (a.level, a.seed)


def home(sh, want):
    """HOME and back. The app must come back to want, whatever it showed."""
    PANEL.clear()
    k.press(sh, HOME)
    check(sh.mode == "launcher" and z.phase(FG) == k.HELD, "HOME holds the app")
    k.run(sh, 95000)
    check(PANEL.count == 0, "a held app draws nothing")
    k.press(sh, A)
    k.run(sh, 100)
    check(sh.mode == "app" and PANEL.kinds == [want], "it comes back on %s (%r)" % (want, PANEL.kinds))


def case_contacts(sh):
    push(sh, UP, "CODE 0")
    for i in range(1, len(SHOWN) + 1):
        push(sh, DOWN, "CODE %d" % (i % len(SHOWN)))
    push(sh, UP, "CODE %d" % (len(SHOWN) - 1))
    push(sh, A, "NAME")
    push(sh, DOWN, "CODE 1")
    push(sh, B, "NAME")
    push(sh, UP, "CODE 0")
    push(sh, C, "BREAK")
    rest(sh)
    push(sh, UP, "CODE 0")
    home(sh, "NAME")
    push(sh, UP, "CODE 0")
    wait(sh, 31000, "NAME")


def case_idle(sh):
    push(sh, A, "NAME")
    push(sh, A, "NAME")
    pick(sh, 0)
    wait(sh, 31000, "NAME")
    pick(sh, 0)
    push(sh, B, "PLAY 0")
    PANEL.clear()
    k.run(sh, 89000)
    check(PANEL.count == 0, "89 s without a button leave the puzzle up")
    wait(sh, 2000, "NAME")
    push(sh, C, "BREAK")
    home(sh, "BREAK")
    rest(sh)


def used(sh):
    """Bytes in use on the name card, without what the shell and the
    fixture log about each switch. The shell keeps its last 128 events."""
    del sh.logged.lines[:]
    del sh.events[:]
    for _ in range(3):
        gc.collect()
    return gc.mem_alloc()


h.case("%d rounds of three games and %d codes" % (ROUNDS, len(SHOWN)))
sh = launch()
heap = [used(sh)]
for n in range(ROUNDS):
    print("round %d" % (n + 1))
    for i in range(3):
        case_game(sh, i)
        # A code right after each game, and then no trace of either.
        push(sh, UP, "CODE 0")
        push(sh, A, "NAME")
    case_contacts(sh)
    case_idle(sh)
    check(z.operations(FG) == 1, "the moving name card has one timer")
    check(z.operations(k.WK) == 0 and z.occupant(k.WK) == 0, "the app starts no worker")
    # Each round, because a defect may stop the next one.
    check(not PANEL.odd, "every frame is one the app may show (%r)" % PANEL.odd[:3])
    check(PANEL.crowded <= 1, "never more than one timer (%d)" % PANEL.crowded)
    heap.append(used(sh))
print("frames: %d" % PANEL.total)
print("heap in use on the name card, by round: %s" % " ".join(str(v) for v in heap))
check(abs(heap[-1] - heap[2]) <= SLACK, "the heap does not grow over the rounds (%d)" % (heap[-1] - heap[2]))
h.down()

h.case("motion off")
sh = launch(motion=False)
check(z.operations(FG) == 0, "a still name card has no timer")
wait(sh, 10000)
for i in range(3):
    pick(sh, i)
    push(sh, B, "PLAY %d" % i)
    push(sh, C, "BREAK")
    rest(sh)
    check(z.operations(FG) == 0, "nor after a game")
push(sh, UP, "CODE 0")
push(sh, A, "NAME")
check(z.operations(FG) == 0, "nor after a code")
h.finish("test_smoke")

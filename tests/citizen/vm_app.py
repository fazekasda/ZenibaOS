# SPDX-License-Identifier: Apache-2.0
# The citizen badge under the real launcher shell, package loader and Rust
# supervisor, on the launcher fixtures' unix port. test_vm.py runs it:
#
#   micropython vm_app.py <src> <fakes> <volumes test dir> <apps/citizen>
#
# cart, cqr and the games are stand-ins. What matters here is the order in
# which the supervisor delivers events around a Home hold.
import sys

APP = sys.argv[4]


def _read(name):
    with open(APP + "/" + name, "rb") as f:
        return f.read()


# Read now, while the host root is still mounted.
FILES = dict(("apps/citizen/" + n, _read(n)) for n in ("app.json", "main.py", "settings.py"))

import shellkit as k  # noqa: E402
from shellkit import board, check, h, z  # noqa: E402

FILES["apps/citizen/cart.py"] = b"""
def fits(name):
    return True


def card(b, name, topic, frame, key):
    b.fill(0, 0, 160, 120, 0)
    b.text(0, 0, "CARD", 1, 1)
    b.text(0, 10, key, 1, 1)


def quiet(b, name):
    b.text(0, 0, "QUIET", 1, 1)
"""
FILES["apps/citizen/cqr.py"] = b"""
def draw(b, payload):
    b.text(0, 0, "CODE", 1, 0)
    return True
"""
FILES["apps/citizen/escape.py"] = FILES["apps/citizen/runner.py"] = b"""
class Game:
    def __init__(self, level, seed):
        pass

    def press(self, mask):
        pass

    def advance(self, ms):
        pass

    def draw(self, b):
        b.fill(0, 0, 160, 120, 0)
        b.text(0, 0, "GAME", 1, 1)

    def result(self):
        return None
"""
SETTINGS = (b'{"name": "PIXEL", "topics": ["ONE"], "motion": %s, "contacts": ['
            b'{"service": "Email", "enabled": true, "payload": "mailto:pixel@example.org"}%s]}')
A, B, C, UP, DOWN = k.A, k.B, k.C, k.UP, k.DOWN
WORDS = ("CARD", "QUIET", "CODE", "GAME", "GAMES", "BADGE SETUP")


class Clock:
    """The app's clock on the fixture's virtual time."""

    def ticks_ms(self):
        return z._ticks_ms()

    def ticks_add(self, t, ms):
        return t + ms

    def ticks_diff(self, a, b):
        return a - b


def launch(motion=True, comma=b""):
    files = dict(FILES)
    files["apps/citizen/settings.json"] = SETTINGS % (b"true" if motion else b"false", comma)
    k.volume(files)
    sh = k.shell()
    check(k.select(sh, "Model Citizens"), "the launcher lists the app")
    k.press(sh, A)
    z._s["instances"][0].time = Clock()
    k.run(sh, 50)
    if not comma:  # else the app shows the setup screen, not the card
        check("A TOPIC" in board._frames(0, 0)[-1][2], "the name card draws its footer")
    return sh


def drawn(since=0):
    """The screens the app presented, one word each."""
    out = []
    for f in board._frames(0, since):
        out.extend([t for t in f[2] if t in WORDS][:1])
    return out


def post(sh, *masks):
    # As Shell.input() does for the foreground.
    return [z.post(0, sh.fg_gen, k.EV_BUTTONS, m) for m in masks]


def hold(sh, masks, ms=0):
    """The presses are queued, HOME takes effect before any is delivered and
    A on the held app's row resumes it. Returns what the app then drew."""
    check(post(sh, *masks) == [0] * len(masks), "queued %r" % (masks,))
    z.press_home()
    k.run(sh, 20)
    check(sh.mode == "launcher" and z.phase(0) == k.HELD, "HOME holds the app")
    if ms:
        k.run(sh, ms)
    check(z.queued(0) >= len(masks), "the presses wait (%d)" % z.queued(0))
    since = z._ticks_ms()
    k.press(sh, A)
    check(sh.mode == "app", "the app is in front again")
    k.run(sh, 30)
    check(z.queued(0) == 0, "the queue is empty")
    return drawn(since)


ROUTES = (("name", ()), ("contact", (UP,)), ("picker", (B,)), ("escape", (B, B)), ("runner", (B, DOWN, B)))


def reach(motion, masks):
    sh = launch(motion)
    for m in masks:
        k.press(sh, m)
    k.run(sh, 20)
    return sh


h.case("normal use")
sh = launch()
for mask, want in ((UP, "CODE"), (C, "QUIET"), (UP, "QUIET"), (C, "CARD"), (B, "GAMES"), (B, "GAME"), (C, "QUIET")):
    k.press(sh, mask)
    k.run(sh, 20)
    check(drawn()[-1] == want, "%d shows %s (%s)" % (mask, want, drawn()[-1]))
check(z.operations(0) == 0, "no timer on a break")
h.down()

h.case("a break outlasts presses queued before HOME")
for masks in ((C, UP), (C,), (C, B, B), (UP, C, UP)):
    sh = reach(True, (C,))
    got = hold(sh, masks)
    check(got and set(got) == {"QUIET"}, "%r then resume stays on the break (%r)" % (masks, got))
    check(z.operations(0) == 0, "and no timer runs")
    k.press(sh, C)
    k.run(sh, 20)
    check(drawn()[-1] == "CARD", "C still ends it")
    h.down()

h.case("everything else returns to the name")
for name, route in ROUTES:
    for motion in (True, False):
        # 95 seconds: every timer the app can have set comes due while held.
        for masks, ms in (((UP,), 0), ((B, B), 0), ((UP, DOWN), 95000), ((), 95000)):
            sh = reach(motion, route)
            got = hold(sh, masks, ms)
            check(got and set(got) == {"CARD"}, "%s, %r, %d ms: only the name (%r)" % (name, masks, ms, got))
            h.down()

h.case("a full queue refuses EV_RESUMED")
for route, masks, want in (((C,), (C, UP), "QUIET"), ((UP,), (C, UP), "QUIET"), ((UP,), (UP, B), "CARD"),
                           ((C,), (UP, B), "QUIET")):
    sh = reach(False, route)
    got = hold(sh, masks * 4)
    check(got and set(got) == {want}, "%r then %r: only %s (%r)" % (route, masks, want, got))
    k.press(sh, C)
    k.run(sh, 20)
    check(drawn()[-1] == ("CARD" if want == "QUIET" else "QUIET"), "the buttons work again")
    h.down()

h.case("a trailing comma in the contacts")
sh = launch(comma=b",")
k.press(sh, UP)
k.run(sh, 50)
check(drawn() == ["BADGE SETUP"], "setup, and no code (%r)" % drawn())
h.finish("citizen")

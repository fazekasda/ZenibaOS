# SPDX-License-Identifier: Apache-2.0
#
# cqr.py as a package file under the V1 shell, on the unix port of the shell
# checks (experiment/launcher/test/run.py starts it):
#
#   micropython -X heapsize=96M test_qr_shell.py <src> <fakes> <volumes test dir>
#
# The clock of these fixtures is virtual, so this shows the order of events
# around a draw and not how long one takes. Prints "test_qr_shell: ok".
import sys

import shellkit
from shellkit import A, B, BASE, FG, HELD, HOME, RUNNING, board, check, h, press, run, shell, volume, z

with open(sys.argv[1] + "/apps/citizen/cqr.py", "rb") as f:
    CQR = f.read()

LONG = "https://signal.me/#eu/" + "Ab9-_xYz" * 16 + "=="  # 152 bytes, the limit
MAIN = b"""import _zeniba_board as b
import cqr
OUT = []
LINKS = %r
AT = [0]


def show():
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0x0084)
    ok = cqr.draw(b, LINKS[AT[0]])
    if not ok:
        b.text(4, 50, "LINK TOO LONG", 1, 0xFFFF)
    OUT.append(ok)
    b.present()


def start(ctx):
    show()


def on_event(ctx, kind, arg):
    if kind == 0x4201 and arg & 0x18:
        AT[0] = 1 if arg & 0x10 else 2
        show()
    if kind == 0x4202:
        show()
"""
LINKS = ("https://github.com/example-citizen", LONG, LONG + "x")


class Recorder:
    def __init__(self):
        self.ops = []

    def fill(self, x, y, w, h, color):
        self.ops.append(("fill", x, y, w, h, color))


def expected(payload):
    import cqr

    r = Recorder()
    check(cqr.draw(r, payload), "the direct draw succeeds")
    return r.ops


def app():
    return z.modules(FG)["main"]


def booted():
    files = dict(BASE)
    files["apps/citizen/main.py"] = MAIN % (LINKS,)
    files["apps/citizen/cqr.py"] = CQR
    volume(files, selection=("citizen", None))
    return shell()


def case_draw():
    h.case("a package imports cqr and draws; a long link is drawn whole; a longer one is refused")
    sh = booted()
    run(sh, 100)
    check(z.phase(FG) == RUNNING, "the app runs")
    check(app().OUT == [True], "the first code is drawn (%r)" % (app().OUT,))
    check(board._state["shown"][1:] == WANT[0], "the frame holds the code of the first link")
    press(sh, A)
    check(app().OUT[-1] is True and board._state["shown"][1:] == WANT[1], "the 152-byte link is drawn whole")
    press(sh, B)
    shown = board._state["shown"]
    check(app().OUT[-1] is False and len(shown) == 2 and shown[1][3] == "LINK TOO LONG",
          "a refused link leaves the frame to the app (%r)" % (shown[1:4],))


def case_home():
    h.case("Home right after a press that draws: the draw ends, then the launcher opens; resume draws again")
    sh = booted()
    run(sh, 100)
    board._press(A)
    board._press(HOME)
    sh.loop(6)
    check(app().OUT == [True, True], "the draw of the press completed (%r)" % (app().OUT,))
    check(z.phase(FG) == HELD and board._frames()[-1][1] == "shell", "then the app is held and the launcher shows")
    count = len(app().OUT)
    check(sh.resume(), "the held app resumes")
    run(sh, 50)
    check(len(app().OUT) == count + 1 and board._state["shown"][1:] == WANT[1], "resume draws the same code again")


sys.path.insert(0, sys.argv[1] + "/apps/citizen")
WANT = [expected(link) for link in LINKS[:2]]
sys.path.pop(0)

case_draw()
case_home()
h.finish("test_qr_shell")

# SPDX-License-Identifier: Apache-2.0
#
# K16: what the native images' shell shows after a hold of HOME stopped an app,
# and the offer for a worker that ignores its stop. Runs in
# netnative-shell-workflow on the patched shell; _zeniba's take_stuck() and
# stuck_worker() come from the lines that check appends to the stand-in.
#
#   micropython -X heapsize=96M k16_stuck.py <src> <fakes> <volumes test dir>
#
# Prints "k16_stuck: ok".
import sys

from shellkit import A, B, BASE, FG, HOME, check, h, press, shell, volume, z


class Machine:
    resets = 0

    def soft_reset(self):
        Machine.resets += 1
        raise SystemExit


def boot():
    volume(BASE, ("clock", "ticker"))
    sh = shell()
    check(sh.mode == "app" and z.occupant(FG), "a saved foreground runs")
    return sh


def case_stuck_app():
    h.case("the hold that stopped an app is shown, and its HOME press goes nowhere")
    sh = boot()
    gen = sh.fg_gen
    z.stuck = gen
    z._board()._press(HOME)
    sh.ended(FG, gen, 1, 3)
    check(sh.mode == "launcher", "the launcher opens")
    check("did not respond and was stopped" in sh.reason, "the reason names it: %r" % sh.reason)
    sh.loop(1)
    check(not sh.panel, "the queued HOME press does not open the panel")
    press(sh, HOME)
    check(sh.panel, "a later HOME press does")


def case_other_error():
    h.case("another instance's hold leaves the ordinary message")
    sh = boot()
    z.stuck = sh.fg_gen + 100
    sh.ended(FG, sh.fg_gen, 1, 3)
    check("did not respond" not in sh.reason and sh.reason, "ordinary reason: %r" % sh.reason)


def case_worker_offer():
    h.case("a worker that ignores its stop: an offer in the launcher, A restarts, B closes")
    sh = boot()
    z.stuck_gen = 7
    sh.loop(2)
    check(sh.mode == "app", "a running app keeps the display")
    press(sh, HOME)
    sh.loop(2)
    check(sh.mode == "stuck_worker", "offered once the launcher is up: %r" % sh.mode)
    press(sh, B)
    sh.loop(2)
    check(sh.mode == "launcher", "B closes it, and it is not offered again: %r" % sh.mode)
    check(Machine.resets == 0, "nothing restarts on its own")
    z.stuck_gen = 9
    sh.loop(2)
    check(sh.mode == "stuck_worker", "a later worker is offered")
    try:
        press(sh, A)
        left = False
    except SystemExit:
        left = True
    check(left and Machine.resets == 1, "A restarts the VM and leaves the shell")


def case_offer_from_recovery():
    h.case("the offer replaces recovery and B goes back to it")
    sh = boot()
    press(sh, HOME)
    sh.open_recovery("test")
    z.stuck_gen = 11
    sh.loop(2)
    check(sh.mode == "stuck_worker", "offered over recovery: %r" % sh.mode)
    press(sh, B)
    check(sh.mode == "recovery" and sh.reason == "test", "B returns to recovery: %r" % sh.mode)


sys.modules["machine"] = Machine()
for case in (case_stuck_app, case_other_error, case_worker_offer, case_offer_from_recovery):
    z.stuck = z.stuck_gen = 0
    case()
h.finish("k16_stuck")

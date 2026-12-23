# SPDX-License-Identifier: Apache-2.0
#
# K09: the waits of the native images' shell keep polling the network, and a
# network shutdown that raised can be finished. Runs in
# netnative-shell-workflow, on the shell with the N45 and K09 patches; the V1
# shell has neither. It also checks clear_refs() of
# launch-pending-shell.patch.
#
#   micropython -X heapsize=96M k09_tick.py <src> <fakes> <volumes test dir>
#
# shellkit.py describes the arguments and the helpers. Prints "k09_tick: ok".
import sys

import shellkit
from shellkit import (A, BASE, FG, HOME, WIFI, WK, check, dev, h, last_shell_text, live_format, press, run,
                      select, shell, stuck, volume, z, zdc)


def occupants():
    return z.occupant(FG), z.occupant(WK)


def record_polls(sh):
    polls = []
    poll = sh.svc.poll

    def timed_poll():
        polls.append(z._ticks_ms())
        poll()

    sh.svc.poll = timed_poll
    return polls


def check_poll_gap(waiter, start, polls):
    end = z._ticks_ms()
    check(end - start == 3000, "%s waiter spans 3 s" % waiter)
    times = [start] + polls + [end]
    gap = max(b - a for a, b in zip(times, times[1:]))
    print("%s waiter: maximum network poll gap %d ms" % (waiter, gap))
    check(gap < 50, "%s waiter network poll gap %d ms is below 50 ms" % (waiter, gap))


def case_stop_poll():
    h.case("quiesce: network stays serviced while a slot does not stop")
    volume(BASE, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    wk = z.occupant(WK)
    polls = record_polls(sh)
    start = z._ticks_ms()
    undo = stuck(WK)
    try:
        ok = sh.quiesce()
    finally:
        undo()
    check(not ok, "quiesce reports a slot that did not stop")
    check(z.occupant(WK) == wk and sh.svc is not None, "the worker and the network are left running")
    check_poll_gap("stop", start, polls)
    h.down()


def case_shutdown_retry():
    h.case("quiesce: retry the same service after shutdown raises")
    volume(BASE, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    run(sh, 700)
    svc = sh.svc
    note = sh.net_note
    shutdown = svc.shutdown
    attempts = []

    def fail_once():
        attempts.append(occupants())
        if len(attempts) == 1:
            raise RuntimeError("injected shutdown failure")
        shutdown()

    svc.shutdown = fail_once
    check(not sh.quiesce(), "quiesce reports the shutdown exception")
    check(attempts == [(0, 0)] and sh.svc is svc and sh.net_note == note,
          "slots stopped and the service retained for retry")
    check(sh.quiesce(), "second quiesce succeeds")
    check(attempts == [(0, 0), (0, 0)] and sh.svc is None and sh.net_note == "off"
          and dev.log[-1][0] == "leave", "retry shuts down the same service")
    h.down()


def failing_shutdown(sh):
    def shutdown():
        raise RuntimeError("injected shutdown failure")

    sh.svc.shutdown = shutdown


def case_stop_poll_success():
    h.case("quiesce: network polled through pump while a slot is slow to stop")
    volume(BASE, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    polls = record_polls(sh)
    real = z.stop
    asked = []

    def slow_stop(slot, gen):
        if slot != WK:
            return real(slot, gen)
        asked.append(gen)
        return 0

    poll = sh.svc.poll
    start = z._ticks_ms()

    def poll_then_stop():
        poll()
        if asked and z._ticks_ms() - start >= 1000:
            real(WK, asked.pop())

    sh.svc.poll = poll_then_stop
    z.stop = slow_stop
    try:
        ok = sh.quiesce()
    finally:
        z.stop = real
    end = z._ticks_ms()
    check(ok and sh.svc is None and not z.occupant(WK), "quiesce succeeds once the slot stops")
    check(end - start >= 1000, "the slot took 1 s to stop (%d ms)" % (end - start))
    times = [start] + polls + [end]
    gap = max(b - a for a, b in zip(times, times[1:]))
    check(gap < 50, "successful stop: network poll gap %d ms is below 50 ms" % gap)
    h.down()


def case_format_refused_network():
    h.case("format: refused and nothing written when the network shutdown raises")
    volume(BASE, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    failing_shutdown(sh)
    pub = h.digest(h.PUBLIC)
    seen, w0 = live_format(sh)
    check(seen is None and h.writes() == w0 and h.digest(h.PUBLIC) == pub, "the volume is untouched")
    text = last_shell_text()
    check(sh.mode == "recovery" and "Network shutdown failed, so nothing was erased." == sh.reason
          and "nothing was erased" in text, "the refusal names the network (%r, %r)" % (sh.reason, text))
    h.down()


def case_disk_refused_network():
    h.case("USB disk mode: refused when the network shutdown raises")
    volume(BASE, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    failing_shutdown(sh)
    press(sh, HOME)
    check(select(sh, "USB disk mode"), "listed")
    reset = False
    try:
        press(sh, A)
    except SystemExit:
        reset = True
    check(not reset and zdc._sim_log()[3] == 0, "no reset")
    check(sh.reason == "Network shutdown failed; USB disk mode was refused.", "reason: %r" % sh.reason)
    check(sh.svc is not None, "the service is kept for a retry")
    h.down()


def case_sleep_refused_network():
    h.case("Sleep: refused with 'Shutdown incomplete' when the network shutdown raises")
    volume(BASE, ("clock", "ticker"), wifi=WIFI)
    extra = shellkit.EXTRA
    shellkit.EXTRA = extra + ("zeniba_power",)  # imported while src is mounted
    try:
        sh = shell()
    finally:
        shellkit.EXTRA = extra
    failing_shutdown(sh)
    zeniba_power = sys.modules["zeniba_power"]
    check(not zeniba_power.sleep(sh, 0), "sleep is refused")
    check(sh.message == "Shutdown incomplete" and not zeniba_power.STATE["asleep"], "message: %r" % sh.message)
    h.down()


def case_register_poll():
    h.case("register: network stays serviced while a package cannot register")
    volume(BASE, ("clock", "ticker"), wifi=WIFI)
    sh = shell()
    polls = record_polls(sh)
    register = z.register_package

    def busy(*args):
        raise OSError(16)  # EBUSY, as while a launch is pending

    z.register_package = busy
    start = z._ticks_ms()
    try:
        why = sh.register(1, "/system/apps/clock", "main.py")
    finally:
        z.register_package = register
    check(why == "another program is still starting; try again", "registration times out")
    check_poll_gap("register", start, polls)
    h.down()


def case_clear_refs():
    h.case("clear_refs: a reference that is busy does not delay the other")
    volume(BASE, ("clock", "ticker"))
    sh = shell()
    register = z.register_package
    done = []

    def busy_one(ref, root, entry):
        if ref == 1:
            raise OSError(16)  # EBUSY, as while a launch of this entry is pending
        done.append((ref, root, entry))

    sh.ref_roots = {1: "/system/apps/clock", 2: "/system/apps/ticker"}
    sh.to_clear = [1, 2]
    z.register_package = busy_one
    try:
        sh.clear_refs()
    finally:
        z.register_package = register
    check(done == [(2, "/system/apps/ticker", "")], "reference 2 is cleared: %r" % done)
    check(sh.to_clear == [1], "reference 1 is kept for later: %r" % sh.to_clear)
    h.down()


case_clear_refs()
case_stop_poll()
case_stop_poll_success()
case_format_refused_network()
case_disk_refused_network()
case_sleep_refused_network()
case_shutdown_retry()
case_register_poll()
h.finish("k09_tick")

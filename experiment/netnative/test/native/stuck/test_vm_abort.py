# SPDX-License-Identifier: Apache-2.0
#
# K16: a real VM abort on the unix port with the k16-vm-abort-gate patch.
import micropython

import _k16test as k

log = []


def check(ok, what):
    if not ok:
        print("FAIL " + what)
        raise SystemExit(1)
    print("case " + what + ": ok")


def stuck():
    k.abort()
    while True:
        pass


def catches():
    try:
        k.interrupt()
        while True:
            pass
    except:
        log.append("caught")
    try:
        k.abort()
        while True:
            pass
    except BaseException:
        log.append("caught the abort")
    finally:
        log.append("finally")


def locked():
    k.lock()
    k.abort()
    for i in range(1000):
        pass
    log.append("work done under the lock")
    k.unlock()
    while True:
        pass


check(k.guarded(stuck), "abort_loop")
check(k.guarded(catches) and log == ["caught"], "abort_after_caught_interrupt")
log.clear()
check(k.guarded(locked) and log == ["work done under the lock"], "abort_deferred_while_locked")
def scheduled(_):
    log.append(k.spans())
    k.interrupt()
    while True:
        pass


log.clear()
micropython.schedule(scheduled, 0)
for i in range(10):
    pass
# The interrupt ends the callback inside the span, and the span is left.
check(log == [(1, 1)] and k.spans() == (1, 0), "scheduled_span_balanced")
check(not k.guarded(lambda: None) and sum(range(10)) == 45, "usable_after_abort")
print("vm_abort: ok")

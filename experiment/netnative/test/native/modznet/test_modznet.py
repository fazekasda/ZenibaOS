# SPDX-License-Identifier: Apache-2.0
# N14: the znet base module (firmware/runtime/modznet.c) on the unix port,
# with _zntest playing the runtime and core 0. Prints "<case>: ok" for each
# case and "modznet: ok" last.
import sys

import _zntest as zt
import micropython
import znet

if sys.implementation._build != "zeniba-netznet":
    raise SystemExit("wrong port: " + sys.implementation._build)

FG, WK = 0, 1
STATION, DOWN, UP, LOST, FAILED = 1, znet.PHASE_DOWN, znet.PHASE_UP, znet.PHASE_LOST, znet.PHASE_FAILED
IO = -7
LINK, RES = znet.SOURCE_LINK, znet.SOURCE_RESOURCE
INITIAL, CHANGE, READY = znet.KIND_INITIAL, znet.KIND_CHANGE, znet.KIND_READY


def check(cond, what):
    if not cond:
        raise AssertionError(what)


def raises(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return
    raise AssertionError("no " + exc.__name__)


class Owner:
    """One instance: its ctx, its watch handle and what its callback saw."""

    def __init__(self, slot, gen, limit=znet.EVENTS_MAX):
        self.slot, self.gen, self.limit = slot, gen, limit
        self.ctx = zt.launch(slot, gen)
        self.calls = []
        self.batches = []
        self.handle = None

    def cb(self, ctx, handle):
        self.calls.append((ctx, handle))
        self.batches.append(znet.events(handle, self.limit))

    def start(self):
        def start(ctx):
            check(ctx is self.ctx, "start ctx")
            self.handle = znet.watch(self.cb)

        zt.call(self.slot, self.gen, start)
        return self

    def run(self, fn):
        return zt.call(self.slot, self.gen, lambda ctx: fn())

    def flush(self):
        n = zt.dispatch(self.slot)
        out = self.batches
        self.batches = []
        return n, out


def snap(kind, phase, epoch, seq, error=0, mode=STATION, cause=0):
    return (LINK, kind, (mode, phase, cause, epoch, seq), error)


def res(index, seq, bits):
    return (RES, READY, (index, seq, bits), 0)


def clean():
    zt.reset()


def case_register_before_service():
    clean()
    fg = Owner(FG, 1).start()
    wk = Owner(WK, 1).start()
    check(fg.handle is not None and wk.handle is not None, "handles")
    check(zt.state(FG, 1) == (1, 1, fg.handle), "fg watch state")
    check(zt.state(WK, 1) == (1, 1, wk.handle), "worker watch state")
    # No service yet: nothing signals and a take is empty.
    check(fg.flush() == (0, []) and wk.flush() == (0, []), "no early callback")
    check(fg.run(lambda: znet.events(fg.handle)) == [], "empty before service")
    # The service publishes offline: one initial record each, in each
    # instance's own callback with its own ctx and handle.
    zt.publish(STATION, DOWN, 0, 0, 1, 0)
    for o in (fg, wk):
        n, b = o.flush()
        check(n == 1, "one callback")
        check(o.calls[-1][0] is o.ctx and o.calls[-1][1] == o.handle, "callback ctx and handle")
        check(b == [[snap(INITIAL, DOWN, 0, 1)]], "initial offline snapshot %r" % (b,))
    # Then up: a change record.
    zt.publish(STATION, UP, 0, 7, 2, 0)
    for o in (fg, wk):
        check(o.flush() == (1, [[snap(CHANGE, UP, 7, 2)]]), "up change")
    check(zt.stats()[4:] == (0, 0), "no guest code under a port lock")


def case_error_snapshot():
    clean()
    fg = Owner(FG, 3).start()
    zt.publish(0, FAILED, 8, 0, 1, IO)
    check(fg.flush() == (1, [[snap(INITIAL, FAILED, 0, 1, IO, mode=0, cause=8)]]), "boot failure record")
    zt.publish(STATION, UP, 0, 2, 2, 0)
    check(fg.flush() == (1, [[snap(CHANGE, UP, 2, 2)]]), "recovery clears error")


def case_watch_after_service():
    clean()
    zt.publish(STATION, UP, 0, 4, 9, 0)
    fg = Owner(FG, 1).start()
    check(fg.flush() == (1, [[snap(INITIAL, UP, 4, 9)]]), "immediate initial snapshot")
    check(fg.flush() == (0, []), "only once")


def case_publish_races_watch():
    # The first publish lands after the owner record is set and before
    # zno_watch(): the publisher finds no live watch, so watch() itself must
    # signal. The callback alone delivers INITIAL; no manual take, no later
    # publish.
    for slot in (FG, WK):
        clean()
        zt.publish_before_watch(STATION, UP, 0, 5, 1, 0)
        o = Owner(slot, 2).start()
        check(zt.race() == (False, 0), "hook ran once, no port lock held")
        check(o.flush() == (1, [[snap(INITIAL, UP, 5, 1)]]), "slot %d: callback delivers INITIAL" % slot)
        check(o.flush() == (0, []), "only once")
    # The same with a service already up: the racing publish is a change,
    # still one callback and one record.
    clean()
    zt.publish(STATION, DOWN, 0, 0, 1, 0)
    zt.publish_before_watch(STATION, UP, 0, 6, 2, 0)
    fg = Owner(FG, 1).start()
    check(fg.flush() == (1, [[snap(INITIAL, UP, 6, 2)]]), "latest state, one record")
    # A watch that fails before the hook leaves it armed and nothing behind.
    clean()
    zt.publish_before_watch(STATION, UP, 0, 1, 1, 0)
    zt.fail(1)
    raises(MemoryError, Owner(FG, 1).start)
    check(zt.race()[0] is True and zt.state(FG, 1) == (0, 0, None), "failed watch: hook not run")
    fg = Owner(FG, 1).start()
    check(fg.flush() == (1, [[snap(INITIAL, UP, 1, 1)]]), "next watch races and delivers")


def case_coalescing():
    clean()
    fg = Owner(FG, 1).start()
    zt.publish(STATION, DOWN, 0, 0, 1, 0)
    zt.publish(STATION, UP, 0, 1, 2, 0)
    zt.publish(STATION, LOST, 3, 1, 3, 0)
    check(fg.flush() == (1, [[snap(INITIAL, LOST, 1, 3, cause=3)]]), "three publishes, one record")
    check(zt.track(FG, 1, 5, 11) == 0, "track")
    for bits in (1, 2, 4):
        check(zt.ready(FG, 1, 5, 11, bits) == 0, "ready")
    check(fg.flush() == (1, [[res(5, 11, 7)]]), "three reports, one record")


def case_bounded_batch():
    clean()
    fg = Owner(FG, 1, limit=1).start()
    zt.publish(STATION, UP, 0, 1, 1, 0)
    zt.track(FG, 1, 2, 1)
    zt.ready(FG, 1, 2, 1, 1)
    # limit 1: the snapshot first, then the rest rearms the watch.
    check(fg.flush() == (2, [[snap(INITIAL, UP, 1, 1)], [res(2, 1, 1)]]), "rearm after a full batch")
    clean()
    fg = Owner(FG, 1).start()
    for i in range(10):
        zt.track(FG, 1, i, 1)
        zt.ready(FG, 1, i, 1, 1)
    n, b = fg.flush()
    check(n == 2 and len(b[0]) == 8 and len(b[1]) == 2, "8 then 2: %r" % (b,))
    check([r[2][0] for r in b[0] + b[1]] == list(range(10)), "lowest index first")
    raises(ValueError, fg.run, lambda: znet.events(fg.handle, 0))
    raises(ValueError, fg.run, lambda: znet.events(fg.handle, 9))


def case_no_retained_buffer():
    clean()
    fg = Owner(FG, 1).start()
    zt.publish(STATION, UP, 0, 1, 1, 0)
    _, b1 = fg.flush()
    zt.publish(STATION, DOWN, 3, 2, 2, 0)
    _, b2 = fg.flush()
    first = b1[0][0]
    check(first == snap(INITIAL, UP, 1, 1), "earlier record unchanged by a later publish")
    check(b1[0] is not b2[0], "a new list each take")

    def only_ints(v):
        if isinstance(v, tuple):
            return all(only_ints(x) for x in v)
        return isinstance(v, int)

    check(only_ints(first) and only_ints(b2[0][0]), "records hold only ints and tuples")
    b2[0].append("x")
    zt.publish(STATION, UP, 0, 3, 3, 0)
    check(fg.flush() == (1, [[snap(CHANGE, UP, 3, 3)]]), "a mutated batch changes nothing")


def case_failed_rooting():
    clean()
    fg = Owner(FG, 1)
    zt.publish(STATION, UP, 0, 1, 1, 0)
    zt.fail(1)
    raises(MemoryError, fg.start)
    check(zt.state(FG, 1) == (0, 0, None), "nothing left: %r" % (zt.state(FG, 1),))
    check(fg.flush() == (0, []), "no callback")
    raises(TypeError, fg.run, lambda: znet.watch(5))
    check(zt.state(FG, 1) == (0, 0, None), "not callable leaves nothing")
    fg.start()
    check(fg.flush() == (1, [[snap(INITIAL, UP, 1, 1)]]), "a later watch works")
    raises(RuntimeError, fg.run, lambda: znet.watch(fg.cb))
    check(zt.state(FG, 1) == (1, 1, fg.handle), "second watch refused, first kept")


def case_failed_take_restores():
    clean()
    fg = Owner(FG, 1).start()
    zt.publish(STATION, UP, 0, 1, 1, 0)
    zt.track(FG, 1, 3, 1)
    zt.ready(FG, 1, 3, 1, 6)

    def locked():
        micropython.heap_lock()
        try:
            znet.events(fg.handle)
        finally:
            micropython.heap_unlock()

    raises(MemoryError, fg.run, locked)
    check(zt.stats()[3] == 1, "restored once")
    # Everything is delivered on the next signal.
    n, b = fg.flush()
    check(b == [[snap(INITIAL, UP, 1, 1), res(3, 1, 6)]], "nothing lost: %r" % (b,))


def case_cancel_and_unwatch():
    clean()
    fg = Owner(FG, 1).start()
    check(zt.cancel(FG, 1, fg.handle), "cancel the watch handle")
    zt.publish(STATION, UP, 0, 1, 1, 0)
    check(fg.flush() == (0, []), "no callback after cancel")
    check(fg.run(lambda: znet.events(fg.handle)) == [], "empty after cancel")
    fg.start()
    check(fg.flush() == (1, [[snap(INITIAL, UP, 1, 1)]]), "rewatch gets the snapshot")
    check(fg.run(znet.unwatch) is True, "unwatch")
    check(zt.state(FG, 1) == (0, 0, None), "unwatch frees handle and root")
    check(fg.run(znet.unwatch) is False, "second unwatch")
    zt.publish(STATION, DOWN, 0, 1, 2, 0)
    check(fg.flush() == (0, []), "no callback after unwatch")


def case_generation_isolation():
    clean()
    old = Owner(WK, 1).start()
    zt.publish(STATION, UP, 0, 1, 1, 0)
    check(old.flush()[0] == 1, "old generation delivered")
    zt.track(WK, 1, 4, 1)
    zt.ready(WK, 1, 4, 1, 1)
    zt.stop(WK)
    check(zt.state(WK, 1) == (0, 0, None), "stop ends the watch")
    new = Owner(WK, 2).start()
    # The new generation starts over: its own initial snapshot, none of the
    # old generation's readiness.
    check(new.flush() == (1, [[snap(INITIAL, UP, 1, 1)]]), "fresh initial for new generation")
    check(old.run(lambda: znet.events(new.handle)) == [], "old generation takes nothing")
    zt.track(WK, 2, 6, 1)
    zt.ready(WK, 2, 6, 1, 2)
    check(new.flush() == (1, [[res(6, 1, 2)]]), "new generation's own resource")
    # Another instance's handle is refused, outside an instance is an error.
    fg = Owner(FG, 1).start()
    raises(ValueError, fg.run, lambda: znet.events(new.handle))
    raises(RuntimeError, znet.events, new.handle)
    raises(RuntimeError, znet.watch, fg.cb)


def case_reset():
    clean()
    fg = Owner(FG, 1).start()
    zt.publish(STATION, UP, 0, 1, 1, 0)
    fg.flush()
    zt.reset()
    fg = Owner(FG, 1).start()
    check(fg.flush() == (0, []), "nothing published after reset")
    zt.publish(STATION, DOWN, 0, 0, 1, 0)
    check(fg.flush() == (1, [[snap(INITIAL, DOWN, 0, 1)]]), "initial again after reset")


def case_last_published():
    # What a restarted service continues from (N45).
    clean()
    check(zt.last() is None, "nothing published, nothing to continue")
    zt.publish(STATION, UP, 0, 3, 5, 0)
    zt.publish(STATION, DOWN, 0, 4, 6, 0)
    check(zt.last() == (4, 6), "the last snapshot, not the first (%r)" % (zt.last(),))
    zt.reset()
    check(zt.last() is None, "a new VM starts again")


CASES = [
    case_register_before_service,
    case_error_snapshot,
    case_watch_after_service,
    case_publish_races_watch,
    case_coalescing,
    case_bounded_batch,
    case_no_retained_buffer,
    case_failed_rooting,
    case_failed_take_restores,
    case_cancel_and_unwatch,
    case_generation_isolation,
    case_reset,
    case_last_published,
]

for case in CASES:
    case()
    check(zt.stats()[4:] == (0, 0), case.__name__ + ": lock state")
    print(case.__name__ + ": ok")
print("modznet: ok")

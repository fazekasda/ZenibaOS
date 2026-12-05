# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS P04 experiment: threaded VM and protected dispatch on Tufty 2350.
#
# Runs on core 0 as system code standing in for the shell. It starts the
# persistent worker dispatcher on core 1, then drives the Rust supervisor
# through `_zeniba` in six phases and prints one "P04 ..." line per event and
# check. docs/threaded-vm.md explains each check and the bench procedure.

import gc
import time

import _thread
import _zeniba as z

FG = 0
WORKER = 1
TICK = 1
NAMES = ("foreground", "worker")

# AppRef values registered with the adapter.
ALLOC = 1
RAISE_EVENT = 2
RAISE_START = 3
OWNER = 4
INTERRUPTER = 5

# Error classes from firmware/runtime/zeniba_supervisor.h.
EXC_KEYBOARD_INTERRUPT = 3
EXC_VALUE = 6
STARTED = 1
STOPPED = 2
REQUESTED = 1
OWNER_STOPPED = 3
START_FAILED = 6
RAISED = 7
REASONS = {
    1: "requested",
    2: "stopped-by-owner",
    3: "owner-stopped",
    4: "replaced",
    5: "exited",
    6: "start-failed",
    7: "raised",
}
PHASE_FREE = 0

WORKER_STACK = 16 * 1024
TICK_MS = 10
# Raiser raises ValueError on this event, owners raise on event OWNER_FAILS.
RAISE_AT = 20
OWNER_FAILS = 10

# Per-slot counters written by the app running in that slot and read by the
# system code. Each slot writes only its own list, by index, so the two cores
# never resize a shared object.
STATS = [[0] * 11, [0] * 11]
(
    EVENTS,
    IDENTITY,
    INTEGRITY,
    COLLECTIONS,
    GC_MAX_US,
    OVERLAPS,
    CORE,
    WRONG_CORE,
    # Generation of the slot's latest callback and its events so far.
    GEN,
    GEN_EVENTS,
    # Forced collections started while the other core was inside a callback.
    GC_WITH_PEER_BUSY,
) = range(11)
# 1 while a callback of that slot runs.
BUSY = [0, 0]

T0 = time.ticks_ms()
results = []
notices = []
# What the supervisor must report, filled in as the phases reserve slots.
expected_started = []
expected_stopped = []
next_generation = [1, 1]


def log(text):
    print("P04 %7d ms %s" % (time.ticks_diff(time.ticks_ms(), T0), text))


def check(name, ok, detail=""):
    results.append((name, ok))
    log("CHECK %s %s %s" % ("PASS" if ok else "FAIL", name, detail))


def identity(ctx):
    s = STATS[ctx[0]]
    if z.current() != ctx:
        s[IDENTITY] += 1
    core = z.core()
    s[CORE] = core
    if core != ctx[0]:
        s[WRONG_CORE] += 1


def count_event(ctx):
    s = STATS[ctx[0]]
    if s[GEN] != ctx[1]:
        s[GEN] = ctx[1]
        s[GEN_EVENTS] = 0
    s[GEN_EVENTS] += 1
    s[EVENTS] += 1


def generation_events(slot, generation):
    s = STATS[slot]
    return s[GEN_EVENTS] if s[GEN] == generation else 0


class Allocator:
    """Allocates on every event, keeps a window of objects with known
    contents, verifies all of them, and forces a collection every 8 events."""

    def start(self, ctx):
        identity(ctx)
        self.n = 0
        self.keep = []

    def on_event(self, ctx, kind, arg):
        slot = ctx[0]
        BUSY[slot] = 1
        s = STATS[slot]
        if BUSY[1 - slot]:
            s[OVERLAPS] += 1
        identity(ctx)
        n = self.n
        self.keep.append(
            {
                "n": n,
                "data": bytearray((n + i) & 0xFF for i in range(96)),
                "items": [n * 3 + i for i in range(24)],
                "text": "obj-%d" % n,
            }
        )
        if len(self.keep) > 48:
            self.keep.pop(0)
        garbage = [str(i) * 3 for i in range(32)]
        del garbage
        for o in self.keep:
            m = o["n"]
            d = o["data"]
            if (
                d[0] != m & 0xFF
                or d[95] != (m + 95) & 0xFF
                or sum(o["items"]) != m * 72 + 276
                or o["text"] != "obj-%d" % m
            ):
                s[INTEGRITY] += 1
        if n % 8 == 7:
            if BUSY[1 - slot]:
                s[GC_WITH_PEER_BUSY] += 1
            began = time.ticks_us()
            gc.collect()
            took = time.ticks_diff(time.ticks_us(), began)
            s[COLLECTIONS] += 1
            if took > s[GC_MAX_US]:
                s[GC_MAX_US] = took
        self.n = n + 1
        count_event(ctx)
        BUSY[slot] = 0


class Raiser:
    """Counts events and raises ValueError at `at`. 0 raises in start."""

    def __init__(self, at):
        self.at = at
        self.n = 0

    def start(self, ctx):
        identity(ctx)
        if self.at == 0:
            raise ValueError("start failure")

    def on_event(self, ctx, kind, arg):
        identity(ctx)
        self.n += 1
        count_event(ctx)
        if self.n == self.at:
            raise ValueError("deliberate")


class Owner(Allocator):
    """Spawns an owned worker from start, then raises `fail` at event
    OWNER_FAILS."""

    spawned = 0
    fail = ValueError

    def start(self, ctx):
        Allocator.start(self, ctx)
        type(self).spawned = z.spawn_worker(ALLOC)

    def on_event(self, ctx, kind, arg):
        Allocator.on_event(self, ctx, kind, arg)
        if self.n == OWNER_FAILS:
            raise self.fail("owner failure")


class Interrupter(Owner):
    """An owner interrupted the way Ctrl-C interrupts a foreground callback."""

    spawned = 0
    fail = KeyboardInterrupt


def reserve(name, slot, generation, starts=True):
    """Checks that a reservation got the slot's next generation exactly and
    records the started notice it must produce."""
    want = next_generation[slot]
    next_generation[slot] = want + 1
    check(
        "%s-generation" % name,
        generation == want,
        "%s gen=%d want=%d" % (NAMES[slot], generation, want),
    )
    if starts:
        expected_started.append((slot, want))
    return want


def collect_notices():
    for n in z.notices():
        kind, slot, generation, reason, detail = n
        notices.append(n)
        log(
            "NOTICE %s slot=%d gen=%d reason=%s class=%d line=%d"
            % (
                "started" if kind == STARTED else "stopped",
                slot,
                generation,
                REASONS.get(reason, "-"),
                detail >> 24,
                detail & 0xFFFFFF,
            )
        )


def tick(n):
    for slot in (FG, WORKER):
        generation = z.occupant(slot)
        if generation:
            z.post(slot, generation, TICK, n)


def pump(ms):
    """Posts a tick to each occupied slot every TICK_MS and runs both
    dispatchers for `ms` milliseconds."""
    end = time.ticks_add(time.ticks_ms(), ms)
    n = 0
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        n += 1
        tick(n)
        z.run(TICK_MS)
        collect_notices()


def find_stop(slot, generation):
    for n in notices:
        if n[0] == STOPPED and n[1] == slot and n[2] == generation:
            return n
    return None


def wait_stopped(slot, generation, ms=3000):
    end = time.ticks_add(time.ticks_ms(), ms)
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        n = find_stop(slot, generation)
        if n is not None:
            return n
        pump(TICK_MS)
    return find_stop(slot, generation)


def stop(slot):
    generation = z.occupant(slot)
    if generation:
        expected_stopped.append((slot, generation, REQUESTED))
        z.stop(slot, generation)
        wait_stopped(slot, generation)


def progresses(name, slot, generation, ms, minimum):
    """Pumps for `ms` and checks that this exact instance handled at least
    `minimum` new events and still holds its slot."""
    before = generation_events(slot, generation)
    pump(ms)
    after = generation_events(slot, generation)
    check(
        name,
        z.occupant(slot) == generation and after - before >= minimum,
        "%s gen=%d events %d -> %d" % (NAMES[slot], generation, before, after),
    )


def error_notice(name, slot, generation, reason, error_class, ms=5000):
    n = wait_stopped(slot, generation, ms)
    expected_stopped.append((slot, generation, reason))
    check(
        name,
        n is not None and n[3] == reason and n[4] >> 24 == error_class and n[4] & 0xFFFFFF > 0,
        "notice=%r" % (n,),
    )


def gc_counters():
    st = z.stats()
    return {key: st[key] for key in st if key.startswith("gc_")}


def phase_alloc():
    log("PHASE 1 allocating callbacks on both cores with forced collections")
    before = gc_counters()
    w = reserve("phase1-worker", WORKER, z.spawn_worker(ALLOC))
    f = reserve("phase1-foreground", FG, z.launch_foreground(ALLOC))
    pump(8000)
    after = gc_counters()
    for slot in (FG, WORKER):
        s = STATS[slot]
        name = NAMES[slot]
        generation = w if slot == WORKER else f
        check(
            "%s-allocates" % name,
            z.occupant(slot) == generation
            and generation_events(slot, generation) >= 100
            and s[INTEGRITY] == 0,
            "gen=%d events=%d integrity_failures=%d"
            % (generation, generation_events(slot, generation), s[INTEGRITY]),
        )
        check(
            "%s-collects" % name,
            s[COLLECTIONS] >= 10,
            "collections=%d gc_max_us=%d" % (s[COLLECTIONS], s[GC_MAX_US]),
        )
        check(
            "%s-identity" % name,
            s[IDENTITY] == 0 and s[WRONG_CORE] == 0 and s[CORE] == slot,
            "core=%d identity_failures=%d wrong_core=%d" % (s[CORE], s[IDENTITY], s[WRONG_CORE]),
        )
        # Every collection on this core, forced or automatic, parked the
        # other core, which was running its dispatcher throughout.
        parked = after["gc_parked"][slot] - before["gc_parked"][slot]
        alone = after["gc_alone"][slot] - before["gc_alone"][slot]
        check(
            "%s-collections-park-peer" % name,
            parked >= s[COLLECTIONS] and alone == 0,
            "parked=%d alone=%d forced=%d park_max_us=%d"
            % (parked, alone, s[COLLECTIONS], after["gc_park_max_us"][slot]),
        )
    check(
        "parallel-callbacks",
        STATS[FG][OVERLAPS] + STATS[WORKER][OVERLAPS] > 0,
        "overlaps fg=%d worker=%d" % (STATS[FG][OVERLAPS], STATS[WORKER][OVERLAPS]),
    )
    check(
        "collections-during-peer-callbacks",
        STATS[FG][GC_WITH_PEER_BUSY] + STATS[WORKER][GC_WITH_PEER_BUSY] > 0,
        "fg=%d worker=%d" % (STATS[FG][GC_WITH_PEER_BUSY], STATS[WORKER][GC_WITH_PEER_BUSY]),
    )
    check("system-has-no-instance", z.current() is None)


def phase_foreground_raises():
    log("PHASE 2 foreground raises while the worker allocates")
    worker = z.occupant(WORKER)
    stop(FG)
    f = reserve("phase2-raiser", FG, z.launch_foreground(RAISE_EVENT))
    error_notice("foreground-exception-reported", FG, f, RAISED, EXC_VALUE)
    progresses("worker-progresses-after-foreground-raise", WORKER, worker, 2000, 50)
    reserve("phase2-relaunch", FG, z.launch_foreground(ALLOC))


def phase_worker_raises():
    log("PHASE 3 worker raises while the relaunched foreground allocates")
    foreground = z.occupant(FG)
    stop(WORKER)
    w = reserve("phase3-raiser", WORKER, z.spawn_worker(RAISE_EVENT))
    error_notice("worker-exception-reported", WORKER, w, RAISED, EXC_VALUE)
    progresses("relaunched-foreground-progresses-after-worker-raise", FG, foreground, 2000, 50)


def phase_worker_start_fails():
    log("PHASE 4 worker start raises")
    w = reserve("phase4-failing-start", WORKER, z.spawn_worker(RAISE_START), starts=False)
    error_notice("worker-start-failure-reported", WORKER, w, START_FAILED, EXC_VALUE)
    w2 = reserve("phase4-relaunch", WORKER, z.spawn_worker(ALLOC))
    progresses("reclaimed-worker-progresses", WORKER, w2, 1000, 25)


def owned_pair(name, app, cls):
    """Launches an owner, which spawns a worker from start, and returns both
    generations."""
    f = reserve("%s-owner" % name, FG, z.launch_foreground(app))
    cls.spawned = 0
    end = time.ticks_add(time.ticks_ms(), 1000)
    while cls.spawned == 0 and time.ticks_diff(end, time.ticks_ms()) > 0:
        pump(TICK_MS)
    child = reserve("%s-owned-worker" % name, WORKER, cls.spawned)
    return f, child


def relaunch_both(name):
    w = reserve("%s-worker-relaunch" % name, WORKER, z.spawn_worker(ALLOC))
    f = reserve("%s-foreground-relaunch" % name, FG, z.launch_foreground(ALLOC))
    before = (generation_events(FG, f), generation_events(WORKER, w))
    pump(1500)
    after = (generation_events(FG, f), generation_events(WORKER, w))
    check(
        "%s-relaunched-pair-progresses" % name,
        z.occupant(FG) == f
        and z.occupant(WORKER) == w
        and after[0] - before[0] >= 30
        and after[1] - before[1] >= 30,
        "fg gen=%d %d -> %d, worker gen=%d %d -> %d"
        % (f, before[0], after[0], w, before[1], after[1]),
    )


def phase_owner():
    log("PHASE 5 owner raises and its spawned worker stops")
    stop(WORKER)
    stop(FG)
    f, child = owned_pair("phase5", OWNER, Owner)
    error_notice("owner-exception-reported", FG, f, RAISED, EXC_VALUE)
    n = wait_stopped(WORKER, child, 5000)
    expected_stopped.append((WORKER, child, OWNER_STOPPED))
    check("owned-worker-stopped", n is not None and n[3] == OWNER_STOPPED, "child=%r" % (n,))
    relaunch_both("phase5")


def phase_interrupt():
    log("PHASE 6 KeyboardInterrupt in an owner leaves run() after both stops")
    stop(WORKER)
    stop(FG)
    f, child = owned_pair("phase6", INTERRUPTER, Interrupter)
    interrupted = False
    end = time.ticks_add(time.ticks_ms(), 3000)
    n = 0
    while not interrupted and time.ticks_diff(end, time.ticks_ms()) > 0:
        n += 1
        tick(n)
        try:
            z.run(TICK_MS)
        except KeyboardInterrupt:
            interrupted = True
    # Read the slots before anything else runs the dispatchers again.
    phases = (z.phase(FG), z.phase(WORKER))
    occupants = (z.occupant(FG), z.occupant(WORKER))
    drains = z.stats()["drains"]
    collect_notices()
    check(
        "interrupt-leaves-after-stop-handshakes",
        interrupted and phases == (PHASE_FREE, PHASE_FREE) and occupants == (0, 0),
        "interrupted=%s phases=%r occupants=%r drains=%r" % (interrupted, phases, occupants, drains),
    )
    owner = find_stop(FG, f)
    worker = find_stop(WORKER, child)
    expected_stopped.append((FG, f, RAISED))
    expected_stopped.append((WORKER, child, OWNER_STOPPED))
    check(
        "interrupt-stops-reported-before-it-escapes",
        owner is not None
        and owner[3] == RAISED
        and owner[4] >> 24 == EXC_KEYBOARD_INTERRUPT
        and worker is not None
        and worker[3] == OWNER_STOPPED
        and drains[0] >= 1
        and drains[1] == 0,
        "owner=%r worker=%r" % (owner, worker),
    )
    relaunch_both("phase6")
    try:
        z.register(ALLOC, Allocator)
        frozen = False
    except RuntimeError:
        frozen = True
    check("registry-frozen-after-run", frozen)
    stop(WORKER)
    stop(FG)


def notices_match():
    started = sorted((n[1], n[2]) for n in notices if n[0] == STARTED)
    stopped = sorted((n[1], n[2], n[3]) for n in notices if n[0] == STOPPED)
    want_started = sorted(expected_started)
    want_stopped = sorted(expected_stopped)
    check(
        "started-notices-exact",
        started == want_started,
        "unexpected=%r missing=%r"
        % ([x for x in started if x not in want_started], [x for x in want_started if x not in started]),
    )
    check(
        "stopped-notices-exact",
        stopped == want_stopped,
        "unexpected=%r missing=%r"
        % ([x for x in stopped if x not in want_stopped], [x for x in want_stopped if x not in stopped]),
    )


def report():
    st = z.stats()
    for key in sorted(st):
        log("STAT %s %r" % (key, st[key]))
    check("no-rejected-acknowledgements", st["acks_rejected"][0] == 0, "%r" % (st["acks_rejected"],))
    check("callbacks-outside-native-locks", st["lock_violations"] == (0, 0), "%r" % (st["lock_violations"],))
    check("dispatchers-on-own-core", st["wrong_core"] == (0, 0) and st["core1_refused"] == 0)
    check("no-dropped-notices", st["notices_dropped"] == (0, 0))
    check(
        "every-collection-safe",
        st["gc_unparked"] == (0, 0) and st["gc_timed_out"] == (0, 0) and st["gc_nested"] == (0, 0),
        "unparked=%r timed_out=%r nested=%r" % (st["gc_unparked"], st["gc_timed_out"], st["gc_nested"]),
    )
    check("stop-drains-completed", st["drains"][1] == 0, "%r" % (st["drains"],))
    stack_ok = all(0 < st["stack_peak"][i] < st["stack_size"][i] for i in (FG, WORKER))
    check("stack-headroom", stack_ok, "peak=%r size=%r" % (st["stack_peak"], st["stack_size"]))
    check(
        "heap-bounded",
        0 < st["heap_peak_used"] < st["heap_total"],
        "peak=%d total=%d" % (st["heap_peak_used"], st["heap_total"]),
    )
    failed = [name for name, ok in results if not ok]
    log("RESULT %s %d/%d checks passed%s" % (
        "PASS" if not failed else "FAIL",
        len(results) - len(failed),
        len(results),
        "" if not failed else " failed: " + " ".join(failed),
    ))


def main():
    import sys

    log("ZenibaOS P04 threaded VM experiment, %s" % sys.implementation._machine)
    z.init()
    z.register(ALLOC, Allocator)
    z.register(RAISE_EVENT, lambda: Raiser(RAISE_AT))
    z.register(RAISE_START, lambda: Raiser(0))
    z.register(OWNER, Owner)
    z.register(INTERRUPTER, Interrupter)
    _thread.stack_size(WORKER_STACK)
    _thread.start_new_thread(z.worker_loop, ())
    end = time.ticks_add(time.ticks_ms(), 1000)
    while not z.worker_ready() and time.ticks_diff(end, time.ticks_ms()) > 0:
        time.sleep_ms(1)
    check("worker-loop-started", z.worker_ready())
    phase_alloc()
    phase_foreground_raises()
    phase_worker_raises()
    phase_worker_start_fails()
    phase_owner()
    phase_interrupt()
    collect_notices()
    notices_match()
    report()

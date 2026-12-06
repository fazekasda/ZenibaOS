# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS P04 experiment: threaded VM and protected dispatch on Tufty 2350.
#
# Runs on core 0 as system code standing in for the shell. It starts the
# persistent worker dispatcher on core 1, then drives the Rust supervisor
# through `_zeniba` in ten phases and prints one "P04 ..." line per event and
# check. docs/threaded-vm.md explains each check and the bench procedure.

import gc
import socket
import time

import _thread
import machine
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
SOCKETS = 6
SLEEPER = 7
LONG_OWNER = 8

# Error classes from firmware/runtime/zeniba_supervisor.h.
EXC_KEYBOARD_INTERRUPT = 3
EXC_VALUE = 6
STARTED = 1
STOPPED = 2
REQUESTED = 1
OWNER_STOPPED = 3
EXITED = 5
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
PHASE_STOPPING = 4
CORE1_OFF = 0
CORE1_RUNNING = 2

WORKER_STACK = 16 * 1024
TICK_MS = 10
# Raiser raises ValueError on this event, owners raise on event OWNER_FAILS.
RAISE_AT = 20
OWNER_FAILS = 10
# A Sleeper's first event outlasts the 2 s Stop drain bound by 1 s.
LONG_CALLBACK_MS = 3000

# Per-slot counters written by the app running in that slot and read by the
# system code. Each slot writes only its own list, by index, so the two cores
# never resize a shared object.
STATS = [[0] * 12, [0] * 12]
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
    # Sockets created and dropped, and creations refused for lack of a PCB.
    SOCKETS_MADE,
    SOCKETS_REFUSED,
) = range(12)
# Hard timer interrupts, and those that ran while a collector had the world
# stopped. Written only by the timer handler on core 0.
IRQ = [0, 0]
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


class SocketChurn(Allocator):
    """Allocates like Allocator and creates and drops an lwIP socket every
    other event, then collects. A socket's finaliser closes it under the
    PendSV/lwIP mutex, which the other core takes for its own sockets."""

    def on_event(self, ctx, kind, arg):
        Allocator.on_event(self, ctx, kind, arg)
        if self.n % 2 == 0:
            s = STATS[ctx[0]]
            try:
                sock = socket.socket()
            except OSError:
                # Every PCB is in use; earlier sockets wait for their
                # finaliser. Counted, not fatal.
                s[SOCKETS_REFUSED] += 1
                return
            sock = None
            s[SOCKETS_MADE] += 1
            gc.collect()


class Sleeper:
    """A worker whose first event runs for LONG_CALLBACK_MS."""

    def start(self, ctx):
        identity(ctx)
        self.n = 0

    def on_event(self, ctx, kind, arg):
        identity(ctx)
        self.n += 1
        count_event(ctx)
        if self.n == 1:
            time.sleep_ms(LONG_CALLBACK_MS)


class LongOwner(Owner):
    """Spawns a Sleeper, then raises KeyboardInterrupt while it sleeps."""

    spawned = 0
    fail = KeyboardInterrupt

    def start(self, ctx):
        Allocator.start(self, ctx)
        type(self).spawned = z.spawn_worker(SLEEPER)


def hard_tick(timer):
    # Runs in an interrupt handler: no allocation.
    IRQ[0] += 1
    if z.world_stopped():
        IRQ[1] += 1


# Written by the thread started in phase 0.
ALT = [0, 0, 0]
(ALT_ROUNDS, ALT_FAILURES, ALT_DONE) = range(3)


def alternative_thread(ms):
    """A core 1 thread that is not the worker loop. Allocates, checks and
    collects for `ms`, then returns."""
    keep = []
    end = time.ticks_add(time.ticks_ms(), ms)
    n = 0
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        keep.append([n] * 16)
        if len(keep) > 32:
            keep.pop(0)
        for item in keep:
            if len(item) != 16 or item[0] != item[15]:
                ALT[ALT_FAILURES] += 1
        if n % 16 == 15:
            gc.collect()
        n += 1
    ALT[ALT_ROUNDS] = n
    ALT[ALT_DONE] = 1


# Written by the threads started in phase 0b: the last round that finished,
# and whether every round found its own list intact.
QUICK = [0, 0]
(QUICK_DONE, QUICK_FAILURES) = range(2)


def quick_thread(i):
    """A core 1 thread that allocates and returns at once."""
    items = [i] * 8
    if len(items) != 8 or items[7] != i:
        QUICK[QUICK_FAILURES] += 1
    QUICK[QUICK_DONE] = i + 1


def napping_thread():
    """A core 1 thread that only sleeps, until a retirement ends it."""
    while True:
        time.sleep_ms(5)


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


def phase_alternative_thread():
    log("PHASE 0 a core 1 thread other than the worker loop starts, collects and returns")
    before = gc_counters()
    off_before = z.core1_state()
    _thread.start_new_thread(alternative_thread, (1500,))
    # The launch returns only once core 1 can be parked.
    started = z.core1_state()
    keep = []
    forced = 0
    end = time.ticks_add(time.ticks_ms(), 4000)
    while not ALT[ALT_DONE] and time.ticks_diff(end, time.ticks_ms()) > 0:
        keep.append(bytearray(64))
        if len(keep) > 16:
            keep.pop(0)
        gc.collect()
        forced += 1
        time.sleep_ms(5)
    end = time.ticks_add(time.ticks_ms(), 1000)
    while not z.core1_reusable() and time.ticks_diff(end, time.ticks_ms()) > 0:
        time.sleep_ms(1)
    after = gc_counters()
    delta = {key: [after[key][i] - before[key][i] for i in (0, 1)] for key in after if isinstance(after[key], tuple)}
    check(
        "alternative-thread-parkable-from-start",
        off_before == CORE1_OFF and started == CORE1_RUNNING and z.core1_state() == CORE1_OFF and z.core1_reusable(),
        "states %d -> %d -> %d" % (off_before, started, z.core1_state()),
    )
    check(
        "alternative-thread-runs-and-returns",
        ALT[ALT_DONE] == 1 and ALT[ALT_ROUNDS] > 100 and ALT[ALT_FAILURES] == 0,
        "rounds=%d failures=%d" % (ALT[ALT_ROUNDS], ALT[ALT_FAILURES]),
    )
    # Every collection either parked the other core or ran with core 1 off.
    # None fell back to scanning a running core's stack.
    check(
        "alternative-thread-collections-park",
        delta["gc_parked"][0] + delta["gc_alone"][0] >= forced
        and delta["gc_parked"][0] >= forced - 1
        and delta["gc_parked"][1] > 0
        and delta["gc_refused"] == [0, 0]
        and delta["gc_timed_out"] == [0, 0],
        "forced=%d parked=%r alone=%r refused=%r timed_out=%r"
        % (forced, delta["gc_parked"], delta["gc_alone"], delta["gc_refused"], delta["gc_timed_out"]),
    )


def phase_immediate_restart():
    log("PHASE 0b a new core 1 thread starts while the last one is still leaving")
    rounds = 40
    launches = z.stats()["core1"][0]
    errors = 0
    late = 0
    # Rounds whose launch found core 1 off but its departure not finished.
    leaving = 0
    for i in range(rounds):
        try:
            _thread.start_new_thread(quick_thread, (i,))
        except OSError:
            errors += 1
            continue
        # Busy-wait without sleeping until core 1 itself has published OFF,
        # the first departure step after its thread returned and took the GC
        # mutex. QUICK_DONE is written before the thread returns, so a launch
        # timed from it could find the thread still running. The next start
        # follows OFF by microseconds, while core 1 may still hold the GC
        # mutex and core1_entry is still set, so the launch has to wait for
        # the departure to finish.
        end = time.ticks_add(time.ticks_ms(), 500)
        while QUICK[QUICK_DONE] != i + 1 or z.core1_state() != CORE1_OFF:
            if time.ticks_diff(end, time.ticks_ms()) <= 0:
                late += 1
                break
        if not z.core1_reusable():
            leaving += 1
        if i % 4 == 3:
            # The next launch's stack allocation then has to collect while
            # core 1's previous stack is still in use.
            gc.collect()
    end = time.ticks_add(time.ticks_ms(), 1000)
    while not z.core1_reusable() and time.ticks_diff(end, time.ticks_ms()) > 0:
        time.sleep_ms(1)
    started = z.stats()["core1"][0] - launches
    check(
        "immediate-restart",
        errors == 0
        and late == 0
        and started == rounds
        and QUICK[QUICK_DONE] == rounds
        and QUICK[QUICK_FAILURES] == 0
        and z.core1_state() == CORE1_OFF
        and z.core1_reusable(),
        "errors=%d late=%d started=%d done=%d failures=%d state=%d leaving=%d"
        % (errors, late, started, QUICK[QUICK_DONE], QUICK[QUICK_FAILURES], z.core1_state(), leaving),
    )


def phase_alloc():
    log("PHASE 1 allocating callbacks on both cores with forced collections")
    before = gc_counters()
    w = reserve("phase1-worker", WORKER, z.spawn_worker(ALLOC))
    f = reserve("phase1-foreground", FG, z.launch_foreground(ALLOC))
    # A hard interrupt every millisecond on core 0 checks that none runs
    # while a collector has the world stopped.
    timer = machine.Timer(mode=machine.Timer.PERIODIC, period=1, callback=hard_tick, hard=True)
    pump(8000)
    timer.deinit()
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
        refused = after["gc_refused"][slot] - before["gc_refused"][slot]
        check(
            "%s-collections-park-peer" % name,
            parked >= s[COLLECTIONS] and alone == 0 and refused == 0,
            "parked=%d alone=%d refused=%d forced=%d park_max_us=%d stopped_max_us=%d"
            % (parked, alone, refused, s[COLLECTIONS], after["gc_park_max_us"][slot], after["gc_stopped_max_us"][slot]),
        )
    check(
        "parallel-callbacks",
        STATS[FG][OVERLAPS] + STATS[WORKER][OVERLAPS] > 0,
        "overlaps fg=%d worker=%d" % (STATS[FG][OVERLAPS], STATS[WORKER][OVERLAPS]),
    )
    # Counted by the parked core when it acknowledged the park: it was inside
    # a callback at that moment.
    busy = [after["gc_parked_busy"][i] - before["gc_parked_busy"][i] for i in (FG, WORKER)]
    check(
        "collections-park-peer-inside-callbacks",
        busy[FG] > 0 and busy[WORKER] > 0,
        "by core 0=%d by core 1=%d" % (busy[FG], busy[WORKER]),
    )
    check(
        "hard-irqs-never-run-in-stopped-world",
        IRQ[0] > 4000 and IRQ[1] == 0,
        "irqs=%d during_stop=%d" % (IRQ[0], IRQ[1]),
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


def phase_finalisers():
    log("PHASE 7 socket finalisers run outside collections while both cores use lwIP")
    stop(WORKER)
    stop(FG)
    before = z.stats()
    made = [STATS[i][SOCKETS_MADE] for i in (FG, WORKER)]
    w = reserve("phase7-worker", WORKER, z.spawn_worker(SOCKETS))
    f = reserve("phase7-foreground", FG, z.launch_foreground(SOCKETS))
    pump(4000)
    check(
        "socket-churn-keeps-both-slots",
        z.occupant(FG) == f and z.occupant(WORKER) == w,
        "fg=%d worker=%d" % (z.occupant(FG), z.occupant(WORKER)),
    )
    stop(WORKER)
    stop(FG)
    # Collect the last sockets and let run() drain their finalisers.
    for _ in range(3):
        gc.collect()
        pump(50)
    after = z.stats()
    made = [STATS[i][SOCKETS_MADE] - made[i] for i in (FG, WORKER)]
    fin_before, fin = before["finalisers"], after["finalisers"]
    ran = fin[1] - fin_before[1]
    check(
        "sockets-made-on-both-cores",
        made[FG] >= 20 and made[WORKER] >= 20,
        "made=%r refused=%r" % (made, [STATS[i][SOCKETS_REFUSED] for i in (FG, WORKER)]),
    )
    check(
        "socket-finalisers-ran-outside-collections",
        ran >= made[FG] + made[WORKER] and fin[2] == 0 and fin[5] == fin_before[5],
        "made=%d ran=%d finalisers=%r" % (made[FG] + made[WORKER], ran, fin),
    )
    socks = []
    try:
        for _ in range(4):
            socks.append(socket.socket())
        released = True
    except OSError:
        released = False
    for sock in socks:
        sock.close()
    check("socket-pcbs-released", released, "opened=%d" % len(socks))
    check(
        "no-collection-timed-out-under-lwip",
        after["gc_timed_out"] == before["gc_timed_out"],
        "%r" % (after["gc_timed_out"],),
    )


def interrupt_run(ms):
    """Ticks and runs until run() raises KeyboardInterrupt or `ms` passes."""
    end = time.ticks_add(time.ticks_ms(), ms)
    n = 0
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        n += 1
        tick(n)
        try:
            z.run(TICK_MS)
        except KeyboardInterrupt:
            return True
    return False


def phase_long_return():
    log("PHASE 8 a worker callback outlasts the Stop drain; its Stop completes without run()")
    stop(WORKER)
    stop(FG)
    before = z.stats()["drains"]
    f, child = owned_pair("phase8", LONG_OWNER, LongOwner)
    interrupted = interrupt_run(5000)
    raised_at = time.ticks_ms()
    drains = z.stats()["drains"]
    phases = (z.phase(FG), z.phase(WORKER))
    check(
        "long-worker-drain-is-bounded",
        interrupted and drains[1] - before[1] == 1 and phases == (PHASE_FREE, PHASE_STOPPING),
        "interrupted=%s drains=%r phases=%r" % (interrupted, drains, phases),
    )
    # From here on nothing calls run(). The core 0 scheduler finishes the
    # handshake while this code sleeps.
    end = time.ticks_add(raised_at, LONG_CALLBACK_MS + 1000)
    while z.phase(WORKER) != PHASE_FREE and time.ticks_diff(end, time.ticks_ms()) > 0:
        time.sleep_ms(10)
    took = time.ticks_diff(time.ticks_ms(), raised_at)
    drains = z.stats()["drains"]
    roots = z.roots()
    collect_notices()
    owner = find_stop(FG, f)
    worker = find_stop(WORKER, child)
    expected_stopped.append((FG, f, RAISED))
    expected_stopped.append((WORKER, child, OWNER_STOPPED))
    check(
        "long-worker-stop-completes-without-run",
        z.phase(WORKER) == PHASE_FREE
        and z.occupant(WORKER) == 0
        and roots == (False, False)
        and drains[2] - before[2] == 1
        and owner is not None
        and owner[3] == RAISED
        and owner[4] >> 24 == EXC_KEYBOARD_INTERRUPT
        and worker is not None
        and worker[3] == OWNER_STOPPED,
        "took=%d ms drains=%r roots=%r owner=%r worker=%r" % (took, drains, roots, owner, worker),
    )


def start_worker_loop():
    _thread.start_new_thread(z.worker_loop, ())
    end = time.ticks_add(time.ticks_ms(), 1000)
    while not z.worker_ready() and time.ticks_diff(end, time.ticks_ms()) > 0:
        time.sleep_ms(1)
    return z.worker_ready()


def phase_retire():
    log("PHASE 9 a soft reset's retirement of core 1, from a callback and from another thread")
    stop(WORKER)
    stop(FG)
    w = reserve("phase9-sleeper", WORKER, z.spawn_worker(SLEEPER))
    pump(100)
    # The Sleeper is inside its long first event now.
    ms = z.retire_core1()
    check(
        "retire-ends-worker-callback",
        0 <= ms < 500 and z.core1_state() == CORE1_OFF and not z.worker_ready(),
        "ms=%d state=%d" % (ms, z.core1_state()),
    )
    _thread.start_new_thread(napping_thread, ())
    time.sleep_ms(20)
    napping = z.core1_state()
    ms = z.retire_core1()
    check(
        "retire-ends-other-thread",
        napping == CORE1_RUNNING and 0 <= ms < 500 and z.core1_state() == CORE1_OFF,
        "ms=%d states %d -> %d" % (ms, napping, z.core1_state()),
    )
    # A new worker loop picks up where the retired one left off: the
    # Sleeper's callback ended in SystemExit, so it exits and is stopped.
    check("worker-loop-restarts", start_worker_loop())
    n = wait_stopped(WORKER, w)
    expected_stopped.append((WORKER, w, EXITED))
    check("retired-callback-exits", n is not None and n[3] == EXITED, "notice=%r" % (n,))
    st = z.stats()
    check("core1-relaunched", st["core1"][0] >= 4 and st["core1"][1] >= 2, "core1=%r" % (st["core1"],))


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
        st["gc_refused"] == (0, 0)
        and st["gc_timed_out"] == (0, 0)
        and st["gc_nested"] == (0, 0)
        and st["gc_irq_refused"] == (0, 0),
        "refused=%r timed_out=%r nested=%r irq_refused=%r"
        % (st["gc_refused"], st["gc_timed_out"], st["gc_nested"], st["gc_irq_refused"]),
    )
    check("late-drains-all-completed", st["drains"][1] == 1 and st["drains"][2] == 1, "%r" % (st["drains"],))
    check(
        "finalisers-settled",
        st["finalisers"][2] == 0 and st["finalisers"][5] == 0,
        "finalisers=%r" % (st["finalisers"],),
    )
    stack_ok = all(0 < st["stack_peak"][i] < st["stack_size"][i] for i in (FG, WORKER))
    check("stack-headroom", stack_ok, "peak=%r size=%r" % (st["stack_peak"], st["stack_size"]))
    # The worker paints exactly its stack limit: the allocation less the
    # 512 bytes mp_thread_create() keeps back, which it publishes before core
    # 1 starts, less the rp2 port's MICROPY_STACK_CHECK_MARGIN of 256. A
    # thread that read the size before the 512 came off would get a larger
    # limit, and the adapter would clamp the paint to the allocation instead.
    check(
        "worker-stack-limit",
        st["stack_size"][WORKER] == WORKER_STACK - 512 - 256,
        "size=%d allocated=%d" % (st["stack_size"][WORKER], WORKER_STACK),
    )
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
    # Since boot: a soft reset retires core 1, so after Ctrl-D the retired
    # count has grown.
    log("BOOT core1 launches=%d retired=%d start_timeouts=%d" % z.stats()["core1"])
    z.register(ALLOC, Allocator)
    z.register(RAISE_EVENT, lambda: Raiser(RAISE_AT))
    z.register(RAISE_START, lambda: Raiser(0))
    z.register(OWNER, Owner)
    z.register(INTERRUPTER, Interrupter)
    z.register(SOCKETS, SocketChurn)
    z.register(SLEEPER, Sleeper)
    z.register(LONG_OWNER, LongOwner)
    _thread.stack_size(WORKER_STACK)
    phase_alternative_thread()
    phase_immediate_restart()
    check("worker-loop-started", start_worker_loop())
    phase_alloc()
    phase_foreground_raises()
    phase_worker_raises()
    phase_worker_start_fails()
    phase_owner()
    phase_interrupt()
    phase_finalisers()
    phase_long_return()
    phase_retire()
    collect_notices()
    notices_match()
    report()

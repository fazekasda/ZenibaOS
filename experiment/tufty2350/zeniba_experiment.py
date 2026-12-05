# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS P04 experiment: threaded VM and protected dispatch on Tufty 2350.
#
# Runs on core 0 as system code standing in for the shell. It starts the
# persistent worker dispatcher on core 1, then drives the Rust supervisor
# through `_zeniba` in five phases and prints one "P04 ..." line per event and
# check. docs/threaded-vm.md explains each check and the bench procedure.

import gc
import time

import _thread
import _zeniba as z

FG = 0
WORKER = 1
TICK = 1

# AppRef values registered with the adapter.
ALLOC = 1
RAISE_EVENT = 2
RAISE_START = 3
OWNER = 4

# Error classes from firmware/runtime/zeniba_supervisor.h.
EXC_VALUE = 6
REASONS = {
    1: "requested",
    2: "stopped-by-owner",
    3: "owner-stopped",
    4: "replaced",
    5: "exited",
    6: "start-failed",
    7: "raised",
}

WORKER_STACK = 16 * 1024
TICK_MS = 10
# Raiser raises ValueError on this event.
RAISE_AT = 20

# Per-slot counters written by the app running in that slot and read by the
# system code. Each slot writes only its own list, by index, so the two cores
# never resize a shared object.
# [events, identity_failures, integrity_failures, collections, gc_max_us,
#  overlaps, core_seen, wrong_core]
STATS = [[0] * 8, [0] * 8]
EVENTS, IDENTITY, INTEGRITY, COLLECTIONS, GC_MAX_US, OVERLAPS, CORE, WRONG_CORE = range(8)
# 1 while a callback of that slot runs.
BUSY = [0, 0]

T0 = time.ticks_ms()
results = []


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
        s[EVENTS] += 1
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
        STATS[ctx[0]][EVENTS] += 1
        if self.n == self.at:
            raise ValueError("deliberate")


class Owner(Allocator):
    """Spawns an owned worker from start, then raises at event 10."""

    spawned = 0

    def start(self, ctx):
        Allocator.start(self, ctx)
        Owner.spawned = z.spawn_worker(ALLOC)

    def on_event(self, ctx, kind, arg):
        Allocator.on_event(self, ctx, kind, arg)
        if self.n == 10:
            raise ValueError("owner failure")


notices = []


def pump(ms):
    """Posts a tick to each occupied slot every TICK_MS and runs both
    dispatchers for `ms` milliseconds."""
    end = time.ticks_add(time.ticks_ms(), ms)
    tick = 0
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        tick += 1
        for slot in (FG, WORKER):
            generation = z.occupant(slot)
            if generation:
                z.post(slot, generation, TICK, tick)
        z.run(TICK_MS)
        for n in z.notices():
            kind, slot, generation, reason, detail = n
            notices.append(n)
            log(
                "NOTICE %s slot=%d gen=%d reason=%s class=%d line=%d"
                % (
                    "started" if kind == 1 else "stopped",
                    slot,
                    generation,
                    REASONS.get(reason, "-"),
                    detail >> 24,
                    detail & 0xFFFFFF,
                )
            )


def wait_stopped(slot, generation, ms=3000):
    end = time.ticks_add(time.ticks_ms(), ms)
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        for n in notices:
            if n[0] == 2 and n[1] == slot and n[2] == generation:
                return n
        pump(TICK_MS)
    return None


def stop(slot):
    generation = z.occupant(slot)
    if generation:
        z.stop(slot, generation)
        wait_stopped(slot, generation)


def phase_alloc():
    log("PHASE 1 allocating callbacks on both cores with forced collections")
    w = z.spawn_worker(ALLOC)
    f = z.launch_foreground(ALLOC)
    log("worker gen=%d foreground gen=%d" % (w, f))
    pump(8000)
    for slot, name in ((FG, "foreground"), (WORKER, "worker")):
        s = STATS[slot]
        check(
            "%s-allocates" % name,
            s[EVENTS] >= 100 and s[INTEGRITY] == 0,
            "events=%d integrity_failures=%d" % (s[EVENTS], s[INTEGRITY]),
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
    check(
        "parallel-callbacks",
        STATS[FG][OVERLAPS] + STATS[WORKER][OVERLAPS] > 0,
        "overlaps fg=%d worker=%d" % (STATS[FG][OVERLAPS], STATS[WORKER][OVERLAPS]),
    )
    check("system-has-no-instance", z.current() is None)


def raised_notice(slot, generation):
    n = wait_stopped(slot, generation, 5000)
    return n is not None and n[3] == 7 and n[4] >> 24 == EXC_VALUE and n[4] & 0xFFFFFF > 0, n


def phase_foreground_raises():
    log("PHASE 2 foreground raises while the worker allocates")
    stop(FG)
    worker = z.occupant(WORKER)
    f = z.launch_foreground(RAISE_EVENT)
    ok, n = raised_notice(FG, f)
    check("foreground-exception-reported", ok, "notice=%r" % (n,))
    before = STATS[WORKER][EVENTS]
    pump(2000)
    after = STATS[WORKER][EVENTS]
    check(
        "worker-progresses-after-foreground-raise",
        z.occupant(WORKER) == worker and after - before >= 50,
        "worker gen=%d events %d -> %d" % (worker, before, after),
    )
    f2 = z.launch_foreground(ALLOC)
    check("foreground-relaunch", f2 > f, "gen %d -> %d" % (f, f2))


def phase_worker_raises():
    log("PHASE 3 worker raises while the foreground allocates")
    stop(WORKER)
    w = z.spawn_worker(RAISE_EVENT)
    ok, n = raised_notice(WORKER, w)
    check("worker-exception-reported", ok, "notice=%r" % (n,))
    foreground = z.occupant(FG)
    before = STATS[FG][EVENTS]
    pump(2000)
    after = STATS[FG][EVENTS]
    check(
        "foreground-progresses-after-worker-raise",
        z.occupant(FG) == foreground and after - before >= 50,
        "foreground gen=%d events %d -> %d" % (foreground, before, after),
    )


def phase_worker_start_fails():
    log("PHASE 4 worker start raises")
    w = z.spawn_worker(RAISE_START)
    n = wait_stopped(WORKER, w)
    ok = n is not None and n[3] == 6 and n[4] >> 24 == EXC_VALUE
    check("worker-start-failure-reported", ok, "notice=%r" % (n,))
    w2 = z.spawn_worker(ALLOC)
    check("worker-slot-reclaimed", w2 > w, "gen %d -> %d" % (w, w2))
    pump(500)


def phase_owner():
    log("PHASE 5 owner raises and its spawned worker stops")
    stop(WORKER)
    stop(FG)
    f = z.launch_foreground(OWNER)
    pump(200)
    child = Owner.spawned
    check("owner-spawns-worker", child > 0, "child gen=%d" % child)
    stopped_owner = wait_stopped(FG, f, 5000)
    stopped_child = wait_stopped(WORKER, child, 5000) if child > 0 else None
    check(
        "owned-worker-stopped",
        stopped_owner is not None
        and stopped_owner[3] == 7
        and stopped_child is not None
        and stopped_child[3] == 3,
        "owner=%r child=%r" % (stopped_owner, stopped_child),
    )
    w = z.spawn_worker(ALLOC)
    f2 = z.launch_foreground(ALLOC)
    check("slots-reusable", w > child and f2 > f, "worker gen=%d foreground gen=%d" % (w, f2))
    pump(500)


def report():
    st = z.stats()
    for key in sorted(st):
        log("STAT %s %r" % (key, st[key]))
    check("no-rejected-acknowledgements", st["acks_rejected"][0] == 0, "%r" % (st["acks_rejected"],))
    check("callbacks-outside-native-locks", st["lock_violations"] == 0)
    check("dispatchers-on-own-core", st["wrong_core"] == 0)
    check("no-dropped-notices", st["notices_dropped"] == (0, 0))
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
    report()

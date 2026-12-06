# SPDX-License-Identifier: Apache-2.0
#
# Host test of the guest open sequence (firmware/runtime/zeniba_op_open.h)
# on the unix port built from the pinned MicroPython source (flake.nix,
# check runtime-host-loader).
#
#   micropython test_op_open.py
#
# A guest owns an operation only once after() or listen() returns its
# handle. On the badge, converting a handle above 0x3fffffff to a Python
# int allocates, and the allocation can raise MemoryError after the table
# entry exists. This test raises there, by injection and by a full heap,
# with small and large handles, and checks after every fault that no entry,
# root or armed timer is left and that the entry is reused with a new
# handle. Prints "host_op_open: ok" when every check passes.

import gc

import _zotest as zo

PER_SLOT = 8
SMALL_MAX = 0x3FFFFFFF
SLOT = 1
GEN = 7
failures = []


def check(name, ok, detail=""):
    if not ok:
        failures.append(name)
        print("FAIL", name, detail)


def callback(ctx, handle):
    pass


def counters():
    c = zo.counters()
    return {"conversions": c[0], "converted": c[1], "injected": c[2], "large": c[3], "last": c[4],
            "opened": c[5], "closed": c[6]}


def raises(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return True
    return False


def empty(name):
    check(name + "-entries", zo.count(SLOT) == 0, "count=%d" % zo.count(SLOT))
    check(name + "-roots", zo.roots(SLOT) == 0, "roots=%d" % zo.roots(SLOT))


def opens(name, fn):
    """fn opens one operation. Injects a fault into its conversion more
    times than the slot has entries, then checks that the failed handles
    are dead and the whole slot still opens."""
    for i in range(PER_SLOT * 3):
        before = counters()
        zo.fail(1)
        check("%s-raises-%d" % (name, i), raises(MemoryError, fn))
        after = counters()
        check("%s-injected-%d" % (name, i), after["injected"] == before["injected"] + 1
              and after["converted"] == before["converted"])
        bad = after["last"]
        check("%s-dead-%d" % (name, i), not zo.live(bad, SLOT, GEN) and not zo.signal(bad), "handle=%x" % bad)
        empty("%s-%d" % (name, i))
        # No timer survives either: nothing becomes ready.
        check("%s-no-timer-%d" % (name, i), zo.ready(SLOT, 2000) is None)
    handles = [fn() for _ in range(PER_SLOT)]
    check(name + "-slot-reusable", zo.count(SLOT) == PER_SLOT and zo.roots(SLOT) == PER_SLOT
          and len(set(handles)) == PER_SLOT)
    check(name + "-then-full", raises(RuntimeError, fn))
    check(name + "-stop", zo.stop(SLOT) == PER_SLOT)
    empty(name + "-stopped")
    return handles


listen = lambda: zo.listen(SLOT, GEN, callback)  # noqa: E731
after = lambda: zo.after(SLOT, GEN, 1, callback)  # noqa: E731

# ---- small handles: the conversion never allocates on the badge ----
zo.reset()
h = listen()
check("small-handle", 0 < h <= SMALL_MAX and zo.live(h, SLOT, GEN) and zo.roots(SLOT) == 1, "handle=%x" % h)
check("small-cancel", zo.cancel(h, SLOT, GEN))
empty("small-cancelled")
small = opens("small-listen", listen)
check("small-not-large", counters()["large"] == 0)
opens("small-after", after)

# ---- a failed open, then the same entry reused ----
zo.fail(1)
check("reuse-raises", raises(MemoryError, listen))
bad = counters()["last"]
h = listen()
check("reuse-same-entry", h & 0xFF == bad & 0xFF and h != bad, "bad=%x new=%x" % (bad, h))
check("reuse-old-stale", not zo.signal(bad) and zo.signal(h))
check("reuse-cancel", zo.cancel(h, SLOT, GEN))
empty("reuse")

# ---- large handles: move every entry's sequence past 2**22 ----
zo.reset()
zo.advance(SLOT, GEN, 1 << 22)
h = listen()
c = counters()
check("large-handle", h > SMALL_MAX and c["large"] == 1 and zo.live(h, SLOT, GEN), "handle=%x" % h)
check("large-cancel", zo.cancel(h, SLOT, GEN))
large = opens("large-listen", listen)
check("large-all", all(x > SMALL_MAX for x in large), " ".join("%x" % x for x in large))
opens("large-after", after)

# A timer opened with a large handle still fires, so the order (convert,
# root, arm) loses nothing on the good path.
h = after()
check("large-timer-fires", zo.ready(SLOT, 2) == h)
zo.stop(SLOT)
empty("large-timer")

# ---- a full heap: the conversion's own allocation raises ----
# Fill the heap, then open with large handles until nothing can be
# allocated. Every open that raised must leave nothing behind.
before = counters()
genuine = 0
calls = 0
# A chain of fixed-size links, so no growing container gives memory back
# when it fails. The last pass takes every remaining single block.
hog = None
for size in (4096, 256, 16, 1):
    while True:
        try:
            hog = (bytearray(size), hog)
        except MemoryError:
            break
while True:
    try:
        hog = (hog,)
    except MemoryError:
        break
for _ in range(PER_SLOT * 3):
    calls += 1
    try:
        h = listen()
    except MemoryError:
        genuine += 1
        continue
    # The heap had room for one more: give it back.
    zo.cancel(h, SLOT, GEN)
hog = None
gc.collect()
after_full = counters()
started = after_full["conversions"] - before["conversions"]
failed = started - (after_full["converted"] - before["converted"])
check("full-heap-raised-in-conversion", genuine >= PER_SLOT and failed >= PER_SLOT
      and after_full["injected"] == before["injected"],
      "calls=%d raised=%d conversions=%d failed_in_conversion=%d" % (calls, genuine, started, failed))
check("full-heap-open-closed", after_full["opened"] - before["opened"] == after_full["closed"] - before["closed"],
      "opened=%d closed=%d" % (after_full["opened"] - before["opened"], after_full["closed"] - before["closed"]))
empty("full-heap")
h = listen()
check("full-heap-recovers", h > SMALL_MAX and zo.signal(h) and zo.count(SLOT) == 1)
zo.stop(SLOT)
empty("end")

if failures:
    print("host_op_open: FAIL", len(failures))
    raise SystemExit(1)
print("host_op_open: ok")

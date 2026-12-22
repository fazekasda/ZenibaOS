# SPDX-License-Identifier: Apache-2.0
#
# CTF05 fixture: the request queue of zeniba_ctfstore between the two cores
# (docs/ctf-store.md, "Between the cores"). The file work is replaced by a
# function that records its argument, so what is tested is the queue alone.
#
# First every interleaving with one switch: while one side works, the other
# side's work is run at each single access to a field of the queue. This has
# no threads and always takes the same course. Then the same queue between
# two real threads of a unix port without a global lock.
#
#   micropython -X heapsize=96M threads.py <src> <fakes> <volumes test dir>
#
# Prints "threads: ok".
import gc
import sys
import time

import _thread

sys.path.insert(0, sys.argv[1])


class Volumes:  # no volume is used here
    APPS_DIR = "/system/apps"


sys.modules["zeniba_volumes"] = Volumes

import zeniba_ctfstore as cs  # noqa: E402

FULL = -5
failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


class Sh:
    """The shell and its supervisor for one worker, with room for 3 events."""

    runtime = True

    def __init__(self):
        self.z = self
        self.procs = [None, self]
        self.gen, self.pkg_id = 1, "ctf"
        self.mods, self.events, self.lock = {}, [], _thread.allocate_lock()
        self.full = 0

    def on(self, event, fn):
        if event == "step":
            self.step = fn

    def log(self, s):
        pass

    def occupant(self, slot):
        return slot

    def phase(self, slot):
        return 2 * slot

    def modules(self, slot):
        return self.mods

    def post(self, slot, gen, kind, arg):
        with self.lock:
            if self.full or len(self.events) >= 3:
                self.full = max(0, self.full - 1)
                return FULL
            self.events.append(arg)
            return 0

    def take(self):
        with self.lock:
            return self.events.pop(0) if self.events else None


ran = []


def season(name):
    ran.append(name)
    if name[-1] == "2":
        raise OSError(cs.ENOSPC)
    return [name] * 3


def right(name, r):
    return r == (cs.ENOSPC if name[-1] == "2" else [name] * 3)


cs.season = season

# ---- every single switch ----


class Switch:
    def __init__(self):
        self.left, self.fn = -1, None

    def __call__(self):
        if self.left > 0:
            self.left -= 1
        elif self.left == 0:
            self.left = -1
            self.fn()


switch = Switch()


class Row:
    """A list of the queue whose every access is a place to switch."""

    def __init__(self, v):
        self.v = v

    def __getitem__(self, i):
        switch()
        return self.v[i]

    def __setitem__(self, i, x):
        switch()
        self.v[i] = x


class Queue:
    """Both sides of one queue. problems collects what went wrong."""

    def __init__(self, asked, steps, full):
        del ran[:]
        self.names, self.waiting, self.events, self.problems = [], {}, [], []
        self.sh = Sh()
        cs.attach(self.sh)
        self.sh.step()
        self.st = st = self.sh.mods["zeniba_ctfstore"]
        st._ask, st._ans = [Row(q) for q in st._ask], [Row(a) for a in st._ans]
        self.sh.take()
        for _ in range(asked):
            self.ask()
        for _ in range(steps):
            self.step()
        self.sh.full = full

    def step(self):
        try:
            self.sh.step()
        except Exception as e:  # noqa: BLE001
            self.problems.append(repr(e))
            return
        while self.sh.events:
            self.events.append(self.sh.take())

    def ask(self):
        name = "r%d" % (len(self.names) + 1)
        held = len(self.waiting)
        try:
            n = self.st.season(name)
        except OSError as e:
            if e.errno != cs.EBUSY or held != 4:
                self.problems.append("call: %r with %d held" % (e, held))
            return
        self.names.append(name)
        self.waiting[n] = name

    def reap(self):
        for n in sorted(self.waiting):
            try:
                r = self.st.result(n)
            except OSError as e:
                if e.errno == cs.EAGAIN:
                    continue
                r = e.errno
            name = self.waiting.pop(n)
            if not right(name, r):
                self.problems.append("%s got %r" % (name, r))

    def finish(self):
        for _ in range(12):
            self.step()
            self.reap()
            if not self.waiting and len(self.events) >= len(self.names):
                break
        if self.waiting:
            self.problems.append("never done: %r" % self.waiting)
        if ran != self.names:
            self.problems.append("ran %r of %r" % (ran, self.names))
        if self.events != list(range(1, len(self.names) + 1)):
            self.problems.append("events %r" % self.events)


CORE0 = (("step",), ("step", "step"))
WORKER = (("ask",), ("ask", "ask"), ("reap",), ("reap", "ask", "ask"), ("ask", "reap", "ask"))
runs, problems = 0, []
for asked in range(5):
    for steps in range(asked + 1):
        for full in (0, 1, 2):
            for mine, others in ((CORE0[:1], WORKER), ((("ask",), ("reap",)), CORE0)):
                for first in mine:
                    for other in others:
                        k = 0
                        while True:
                            q = Queue(asked, steps, full)
                            switch.left, switch.fn = k, lambda: [getattr(q, o)() for o in other]
                            getattr(q, first[0])()
                            fired, switch.left = switch.left < 0, -1
                            if not fired:
                                break
                            q.finish()
                            runs += 1
                            for p in q.problems:
                                problems.append("%s with %s at access %d, %d asked, %d done, %d refused: %s"
                                                % (first[0], "+".join(other), k, asked, steps, full, p))
                            k += 1
check(runs > 3000 and not problems, "each request ran once, in order, with its own result and event, in %d interleavings (%d %r)"
      % (runs, len(problems), problems[:2]))
if failures:
    print("%d checks failed" % len(failures))
    sys.exit(1)

# ---- two threads ----

# This port's collector does not stop the other thread, as the badge's
# runtime does. So nothing is collected from here on, and the worker asks
# for no more once half of the heap is used or ASK_MS have passed. How far it
# gets depends on the host, a busy one manages 15 requests a second: the
# only a small number is needed, and it is printed only if the test fails, so
# that the log is the same for every build.
gc.collect()
gc.disable()
ROUNDS, LEAST, ASK_MS = 3000, 20, 20000
FREE = gc.mem_free() // 2
del ran[:]
sh = Sh()
cs.attach(sh)
state = {"bad": [], "got": 0, "done": False}


def more(asked):
    return asked < ROUNDS and gc.mem_free() > FREE and time.ticks_diff(time.ticks_ms(), begun) < ASK_MS


def worker():
    """Asks for as much as the queue takes and checks every result."""
    try:
        while sh.take() != 0:
            time.sleep_us(50)
        st = sh.mods["zeniba_ctfstore"]
        waiting, asked, got = {}, 0, 0
        while waiting or more(asked):
            while len(waiting) < 4 and more(asked):
                waiting[st.season("r%d" % asked)] = "r%d" % asked
                asked += 1
            n = sh.take()
            if n is None:
                time.sleep_us(20)
                continue
            name = waiting.pop(n)
            try:
                r = st.result(n)
            except OSError as e:
                r = e.errno
            if not right(name, r):
                state["bad"].append((n, name, r))
            got += 1
        state["got"] = got
    except Exception as e:  # noqa: BLE001
        state["bad"].append(repr(e))
    state["done"] = True


begun = time.ticks_ms()
_thread.start_new_thread(worker, ())
end = time.ticks_add(begun, 6 * ASK_MS)
idle = 0
while not state["done"] and time.ticks_diff(end, time.ticks_ms()) > 0:
    seen = len(ran)
    try:
        sh.step()
    except Exception as e:  # noqa: BLE001
        state["bad"].append(repr(e))
        break
    idle = idle + 1 if len(ran) == seen else 0
    if idle > 20:
        time.sleep_us(50)
check(state["done"] and not state["bad"], "two threads: every request got its own result (%r)" % (state["bad"][:3],))
check(ran == ["r%d" % i for i in range(state["got"])] and state["got"] >= LEAST, "two threads: each ran once, in order")
if failures:
    print("two threads: %d requests" % state["got"])
    print("%d checks failed" % len(failures))
    sys.exit(1)
print("threads: ok")

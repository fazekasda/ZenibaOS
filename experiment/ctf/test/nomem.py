# SPDX-License-Identifier: Apache-2.0
#
# CTF05 fixture: what zeniba_ctfstore makes of exceptions that MicroPython
# raises without memory. It then uses one static exception object for both
# cores and leaves out the arguments, the errno among them. The other host
# tests' port has a static buffer for the arguments, the badge has none, so
# this runs on a port without it. The heap is locked at the point where it
# is to be full. The file work is replaced (docs/ctf-store.md, "Tests").
#
#   micropython -X heapsize=96M nomem.py <src> <fakes> <volumes test dir>
#
# Prints "nomem: ok".
import sys

import micropython

sys.path.insert(0, sys.argv[1])


class Volumes:  # no volume is used here
    APPS_DIR = "/system/apps"


sys.modules["zeniba_volumes"] = Volumes

import zeniba_ctfstore as cs  # noqa: E402

RULES = [["lease", 10]]
failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


class Sh:
    """The shell and its supervisor for one worker."""

    runtime = True

    def __init__(self):
        self.z = self
        self.procs = [None, self]
        self.gen, self.pkg_id = 1, "ctf"
        self.mods, self.events = {}, 0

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
        self.events += 1
        return 0


class Answer:
    """Core 0's list of a pair. The heap is full once the worker has read
    the error in it."""

    full = False

    def __init__(self, v):
        self.v = v

    def __getitem__(self, i):
        if i == 2 and Answer.full:
            full()
        return self.v[i]

    def __setitem__(self, i, x):
        self.v[i] = x


locked = [False]


def full():
    locked[0] = True
    micropython.heap_lock()


def caught(fn, *args):
    """(type, args) of the exception, or the value. The heap may be locked
    when it comes."""
    e = None
    try:
        r = fn(*args)
    except Exception as x:  # noqa: BLE001
        e = x
        t, a = type(x), x.args
    if locked[0]:
        micropython.heap_unlock()
        locked[0] = False
    return r if e is None else (t, a)


def static():
    """Another exception without memory, as the other core may raise it."""
    try:
        micropython.heap_lock()
        raise OSError(cs.ENODEV)
    except OSError as e:
        r = e.args
    micropython.heap_unlock()
    return r


check(static() == (), "without memory this port leaves out an exception's arguments, as the badge does")

sh = Sh()
cs.attach(sh)
sh.step()
st = sh.mods["zeniba_ctfstore"]
st._ans = [Answer(a) for a in st._ans]


def season(name):
    when, what = name.split("-")
    code = getattr(cs, what)
    if when == "full":
        full()
    raise OSError(code)


cs.season = season


def asked(n):
    """Runs request n, then takes its result with a full heap and again
    with an empty one."""
    caught(sh.step)
    Answer.full = True
    first = caught(st.result, n)
    Answer.full = False
    static()
    return first, caught(st.result, n), caught(st.result, n)


GONE = (OSError, (cs.EINVAL,))
for name, want in (("later-EIO", cs.EIO), ("later-ENOSPC", cs.ENOSPC), ("full-EIO", cs.EIO), ("full-ENOSPC", cs.EIO)):
    r = asked(st._request(cs.season, name))
    check(r == ((MemoryError, ()), (OSError, (want,)), GONE),
          "%s: result() without memory is a MemoryError, then the errno, once (%r)" % (name, r))


RECORD = [[["other", 10]], [["ada", 1]]]


def load(name):
    if name == "full":
        full()
    return RECORD


cs._load = load
for name in ("rules", "full"):
    r = asked(st.award(name, RULES, "ada", "lease"))
    check(r == ((MemoryError, ()), (ValueError, ("the season has other rules",)), GONE),
          "other rules (%s): a MemoryError, then the ValueError, once (%r)" % (name, r))
if failures:
    print("%d checks failed" % len(failures))
    sys.exit(1)
print("nomem: ok")

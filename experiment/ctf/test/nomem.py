# SPDX-License-Identifier: Apache-2.0
#
# CTF05 fixture: what zeniba_ctfstore makes of exceptions that MicroPython
# raises without memory (docs/ctf-store.md, "Tests"). memory.py makes every
# allocation of a request fail.
#
# Without memory MicroPython uses one static exception object for both
# cores. It leaves out the arguments, the errno among them, or it finds
# memory for them and the other core then replaces them. The other host
# tests' port has a static buffer for the arguments, the badge has none, so
# this runs on a port without it. That port also makes allocation n fail
# (nomem-port.patch).
#
#   micropython -X heapsize=96M nomem.py <src> <fakes> <volumes test dir>
#
# Prints "nomem: ok".
import micropython

from ctfkit import EINVAL, EIO, ENODEV, ENOSPC, RULES, Bed, case, check, err, h

ENOENT = 2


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
    return r if e is None else (t, a, "shared") if e is cs.SHARED else (t, a)


def static():
    """Another exception without memory, as the other core may raise it."""
    try:
        micropython.heap_lock()
        raise OSError(ENODEV)
    except OSError as e:
        r = e.args
    micropython.heap_unlock()
    return r


def other_core(code):
    """The other core raises OSError(code) and finds memory for its argument
    only. Returns the static object, which now has that argument."""
    for n in range(1, 9):
        micropython.fail_alloc(n, False)
        try:
            raise OSError(code)
        except OSError as e:
            x = e
        micropython.fail_alloc(0, False)
        if x is cs.SHARED and x.args == (code,):
            return x


case("errors without memory")
b = Bed()
cs, st = b.cs, b.st
check(static() == (), "without memory this port leaves out an exception's arguments, as the badge does")
check(other_core(ENOSPC) is cs.SHARED and cs.SHARED.args == (ENOSPC,), "the static object can have another core's argument")
st._ans = [Answer(a) for a in st._ans]


def season(name):
    when, what = name.split("-")
    if when == "full":
        full()
    raise OSError(EIO if what == "EIO" else ENOSPC)


def asked(n):
    """Runs request n, then takes its result with a full heap and again
    with an empty one."""
    caught(b.sh.hooks["step"])
    Answer.full = True
    first = caught(st.result, n)
    Answer.full = False
    static()
    return first, caught(st.result, n), caught(st.result, n)


GONE = (OSError, (EINVAL,))
for name, want in (("later-EIO", EIO), ("later-ENOSPC", ENOSPC), ("full-EIO", EIO), ("full-ENOSPC", EIO)):
    r = asked(st._request(season, name))
    check(r == ((MemoryError, ()), (OSError, (want,)), GONE),
          "%s: result() without memory is a MemoryError, then the errno, once (%r)" % (name, r))

RECORD = [[["other", 10]], [["ada", 1]]]


def load(name):
    if name == "full":
        full()
    return RECORD


real, cs._load = cs._load, load
for name in ("rules", "full"):
    r = asked(st.award(name, RULES, "ada", "lease"))
    check(r == ((MemoryError, ()), (ValueError, ("the season has other rules",)), GONE),
          "other rules (%s): a MemoryError, then the ValueError, once (%r)" % (name, r))
cs._load = real

case("the other core's error in the static object")
b = Bed()
cs, st = b.cs, b.st
b("award", "s1", RULES, "ada", "lease")


def overwritten(code):
    def fail(*args):
        raise other_core(code)
    return fail


r = caught(cs._commit, overwritten(ENOSPC))
check(r[0] is OSError and r[1][0] == EIO and len(r) == 2, "a write that fails so is EIO (%r)" % (r,))


def last():
    other_core(ENOSPC)
    full()
    raise OSError(ENODEV)


r = caught(cs._commit, last)
check(r == (OSError, (EIO,)), "also if there is no memory for the EIO (%r)" % (r,))
cs._open = overwritten(ENOENT)
d0 = h.digests()
r = [err(b("season", "s1")), err(b("award", "s1", RULES, "bob", "lease")), err(b("reset_season", "s1"))]
check(r == [EIO] * 3 and h.digests() == d0, "a read that fails so is EIO, not a missing record (%r)" % (r,))
r = err(b.run(st._request(overwritten(ENOSPC))))
check(r == EIO, "a request that fails so is EIO, not refused (%r)" % (r,))
n = st._request(season, "later-EIO")
b.sh.step()
cs.OSError = lambda code: other_core(ENODEV)
first = caught(st.result, n)
r = [caught(st.season, "../x"), caught(st.result, 99), caught(st.result, st.season("s1"))]
for _ in range(2):
    st.season("s1")
r.append(caught(st.season, "s1"))
del cs.OSError
check(first == (MemoryError, ()), "result() does not pass such an error on: a MemoryError of its own (%r)" % (first,))
check(r == [(MemoryError, ())] * 4,
      "nor does a call that is refused, for its argument, its number, too early or one too many (%r)" % (r,))
r = caught(st.result, n)
check(r == (OSError, (EIO,)), "and then the errno (%r)" % (r,))

h.finish("nomem")

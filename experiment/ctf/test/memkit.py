# SPDX-License-Identifier: Apache-2.0
#
# What memory.py and mailmem.py share: a request whose allocation n fails,
# for every n, on the port of nomem-port.patch.
import micropython

import ctfkit
from ctfkit import EAGAIN, EIO, ENODEV, EV_STORE, Bed, case, check, err, h, rp2

NONE = OSError()  # no memory
# zeniba_volumes calls a volume absent if it finds no memory to look for it.
OUTCOMES = {EIO: "EIO", ENODEV: "ENODEV"}


def uncounted(cls, name):
    """The stand-in's method, with its own allocations not counted: it
    stands for C code that makes none."""
    real = getattr(cls, name)

    def method(self, a, b=None, c=None, d=None):
        micropython.fail_hold(True)
        try:
            if d is not None:
                return real(self, a, b, c, d)
            if c is not None:
                return real(self, a, b, c)
            return real(self, a, b)
        finally:
            micropython.fail_hold(False)

    setattr(cls, name, method)


for name in ("readblocks", "writeblocks", "ioctl"):
    uncounted(rp2.Flash, name)
uncounted(ctfkit.Sv, "post")


def short(fn, shared, a=None):
    """fn's result, or its exception, or NONE. Allocates nothing itself."""
    try:
        return fn() if a is None else fn(a)
    except OSError as e:
        return NONE if e is shared else e
    except MemoryError:
        return NONE


def sweep(label, prepare, ask, look, old, new, bed=Bed):
    """ask(store) makes one request that turns look(bed) from old into new.
    Allocation n of it fails, from the call to the result, alone or with
    every later one. Stops at the first n that goes wrong."""
    case("memory sweep: " + label)
    b = bed()
    prepare(b)
    h.down()
    base = bytes(rp2.FLASH)
    for on in (False, True):
        bad, n, seen = None, 0, {}
        while bad is None:
            n += 1
            rp2.FLASH[:] = base
            b = bed()
            look(b)
            shared, hook, take, posts = b.cs.SHARED, b.sh.hooks["step"], b.st.result, b.sh.z.posts
            del posts[:]
            micropython.fail_alloc(n, on)
            k = short(ask, shared, b.st)
            if type(k) is int:
                short(hook, shared)
                r = short(take, shared, k)
            if not micropython.fail_alloc(0, False):
                break
            if type(k) is int:
                for _ in range(3):
                    b.sh.step()
                    if r is NONE or (isinstance(r, OSError) and r.errno == EAGAIN):  # it had not run
                        r = short(take, shared, k)
                what = OUTCOMES.get(r.errno, repr(r)) if isinstance(r, OSError) else "done"
                told = posts == [(1, 7, EV_STORE, k)]
            else:
                what, told = "not asked" if k is NONE else repr(k), not posts
            seen[what] = seen.get(what, 0) + 1
            now = look(b)
            if not on:
                h.down()
                b = bed()
            kept = look(b) == now
            if what == "done":
                good = now == new
            elif what == "EIO":
                good = now in (old, new)
            else:
                good = what in ("ENODEV", "not asked") and now == old
            again = b.run(ask(b.st))
            if not (good and told and kept) or err(again) or look(b) != new:
                bad = (n, what, told, kept, now, again)
        tag = "%s, %s" % (label, "allocation n and all later ones" if on else "allocation n")
        print("outcomes, %s, n to %d: %r" % (tag, n - 1, sorted(seen.items())))
        check(n > 20 and bad is None, "%s: the old or the new record, one event, and the next try works (%r)" % (tag, bad))
        h.down()

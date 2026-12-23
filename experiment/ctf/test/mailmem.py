# SPDX-License-Identifier: Apache-2.0
#
# CTF06 fixture: memory that runs out at every allocation of an append and of
# each call that writes for Citizen or the Settings page (docs/ctf-mailbox.md,
# "Tests"). Runs on the port of nomem-port.patch.
#
#   micropython -X heapsize=96M mailmem.py <src> <fakes> <volumes test dir>
#
# Prints "mailmem: ok".
import micropython

from ctfkit import EIO, ENODEV, case, check, h
from mailkit import MailBed, again, clock, messages, pin, remount, save, sub
from memkit import NONE, short, sweep

PIN, WRONG = "UDAB", "UDAA"


def three(b):
    b.mb.set_pin(PIN)
    for i in range(3):
        b("mail_append", "note %d" % i, "c", sub(i))


THREE = [(i + 1, 1, "note %d" % i, "c") for i in range(3)]
ME = (1, 1, "hello", "me")


def append(st):
    return st.mail_append("hello", "me", sub(99))


kept = []


def bed():
    """The first bed of a case, booted again."""
    if not kept:
        kept.append(MailBed())
    else:
        remount(kept[0])
    return kept[0]


sweep("the first message", lambda b: None, append, messages, [], [ME], bed)
del kept[:]
sweep("the fourth message", three, append, messages, THREE, THREE + [(4,) + ME[1:]], bed)


def state(b):
    rec = pin(b)
    return messages(b), rec and b.mb._hash(rec[0], PIN) == rec[1], rec and rec[2]


def calls(label, act, arg, want, between=None):
    """act(b) gives the function that is called with arg. It returns want or
    ends in an error, and the volume then holds the old state, the new one
    or, after an EIO, between(old). A MemoryError wrote nothing."""
    case("memory sweep: " + label)
    b = MailBed()
    three(b)
    old = state(b)
    save()
    again(b)
    b.box._t = clock[0]
    fn = act(b)
    r = fn() if arg is None else fn(arg)
    new = state(b)
    check(r == want, "%s works (%r)" % (label, r))
    middle = [old, new] + ([between(old)] if between else [])
    for on in (False, True):
        bad, n, seen = None, 0, {}
        while bad is None:
            n += 1
            again(b)
            b.box._t = clock[0]
            fn = act(b)
            micropython.fail_alloc(n, on)
            r = short(fn, b.cs.SHARED, arg)
            if not micropython.fail_alloc(0, False):
                break
            if r is NONE:
                what, good = "no memory", (old,)
            elif isinstance(r, OSError):
                what, good = r.errno, middle if r.errno == EIO else (old,) if r.errno == ENODEV else ()
            else:
                what, good = "done", (new,) if r == want else ()
            seen[str(what)] = seen.get(str(what), 0) + 1
            now, count = state(b), b.fg("unread")
            opened = b.box._t is not None
            b.box._t = clock[0]
            once = short(act(b), b.cs.SHARED, arg)
            if now not in good or count != sum(m[1] for m in now[0]) or isinstance(once, OSError) and once.errno != 2 or \
                    state(b) != new or (label == "a wrong PIN" and opened):
                bad = (n, what, now, count, once)
        tag = "%s, %s" % (label, "allocation n and all later ones" if on else "allocation n")
        print("outcomes, %s, n to %d: %r" % (tag, n - 1, sorted(seen.items())))
        check(n > 20 and bad is None, "%s: the old or the new state, the right count, and the next try works (%r)" % (tag, bad))


def counted(old):
    return old[0], old[1], old[2] + 1


calls("a mark", lambda b: b.box.mark, 2, None)
calls("a deletion", lambda b: b.box.delete, 2, None)
calls("a right PIN", lambda b: b.box.unlock, PIN, 0, counted)
calls("a PIN change", lambda b: lambda p: b.mb._do(b.mb.set_pin, p), "BBBB", None)
calls("a reset", lambda b: lambda: b.mb._do(b.mb.reset), None, None)

h.finish("mailmem")

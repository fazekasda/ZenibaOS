# SPDX-License-Identifier: Apache-2.0
#
# CTF06 fixture: flash that fails under the mailbox (docs/ctf-mailbox.md,
# "Power cuts"). The power is cut before and half way into every erase and
# program of an append, a mark, a deletion, a PIN change, an attempt and a
# reset, and the flash service refuses it. Then one failed read at every
# read, and a volume with little space.
#
#   micropython -X heapsize=96M mailcuts.py <src> <fakes> <volumes test dir>
#
# Prints "mailcuts: ok".
import os

from ctfkit import EIO, ENOSPC, case, check, err, h, rp2, writes
from mailkit import MailBed, again, files, fill, load, messages, pin, save, sub

PIN, WRONG, OTHER = "UDAB", "UDAA", "BBBB"


def flash(fn):
    r, w = writes(fn)
    return r, w == (0, 0)


def opened(b, p=PIN):
    r = b.fg("unlock", p)
    if r != 0:
        check(False, "unlock (%r)" % (r,))
    return b


def state(b):
    """(messages, which PIN is set, attempts counted)."""
    try:
        rec = pin(b)
    except OSError as e:
        return e.errno
    known = None if rec is None else [p for p in (PIN, OTHER) if b.mb._hash(rec[0], p) == rec[1]][0]
    return messages(b), known, 0 if rec is None else rec[2]


def sweep(label, prepare, act, again_is, middle=()):
    """act(b) turns one state into another. Whatever stops it, the volume
    then holds the old state, the new one or one of middle(old), the count
    of unread messages fits, and act(b) once more ends in the new state.
    again_is are the results it may then have."""
    case("sweep: " + label)
    b = MailBed()
    prepare(b)
    old = state(b)
    save()
    b = MailBed()
    act(b)
    new = state(b)
    between = [m(old) for m in middle]
    for how in ("cut", "half", "refused", "one refused"):
        seen, bad, k = [], None, -1
        while bad is None:
            k += 1
            again(b)
            if how in ("cut", "half"):
                rp2.cut["after"], rp2.cut["partial"], rp2.cut["hits"] = k, how == "half", 0
            else:
                rp2.refuse["after"], rp2.refuse["count"] = k, 1 if how == "one refused" else 1000
            n0 = rp2.counts["refused"]
            r = act(b)
            hit = rp2.cut["hits"] > 0 or rp2.counts["refused"] > n0
            rp2.cut["after"], rp2.refuse["count"] = -1, 0
            if not hit:
                check(err(r) is None and state(b) == new, "%s, %s: it completes without a fault" % (label, how))
                break
            now = state(b) if how == "one refused" else None
            h.down()
            b = MailBed()
            got = state(b)
            left = len(files())
            if err(r) not in (EIO, None) or (err(r) is None and got != new) or got not in [old, new] + between:
                bad = "result %r, then %r" % (r, got)
            elif now is not None and now != got:
                bad = "%r before the reboot, %r after it" % (now, got)
            elif b.fg("unread") != sum(m[1] for m in got[0]):
                bad = "%r unread" % (b.fg("unread"),)
            elif not len(got[0]) <= left <= max(len(old[0]), len(got[0])) + 1:
                bad = "%d files" % left
            else:
                r = act(b)
                if r not in again_is and err(r) not in again_is or state(b) != new:
                    bad = "once more: %r, then %r" % (r, state(b))
            seen.append("old" if got == old else "new" if got == new else "between")
        check(k > 1 and bad is None, "%s, %s: the old or the new state at each of %d writes (%s)"
              % (label, how, k, "at %d: %s" % (k, bad) if bad else "%d old, %d between, %d new"
                 % (seen.count("old"), seen.count("between"), seen.count("new"))))
        h.down()


def three(b):
    b.mb.set_pin(PIN)
    for i in range(3):
        b("mail_append", "note %d" % i, "c", sub(i))


def many(b):
    b.mb.set_pin(PIN)
    for i in range(40):
        b("mail_append", "n" * 280, "c" * 120, sub(i))


def after_unlock(act):
    """act without the unlock's own writes in the way."""
    def run(b):
        b.box._t = b.mb._ticks()
        return act(b)
    return run


def counted(old):
    return old[0], old[1], old[2] + 1


def append(b):
    return b("mail_append", "hello", "me", sub(99))


sweep("the first append", lambda b: None, append, (True, False))
sweep("an append", three, append, (True, False))
sweep("an append to 40 long messages", many, append, (True, False))
sweep("a mark", three, after_unlock(lambda b: b.fg("mark", 2)), (None,))
sweep("a deletion", three, after_unlock(lambda b: b.fg("delete", 2)), (None, 2))
sweep("a deletion from 40 long messages", many, after_unlock(lambda b: b.fg("delete", 20)), (None, 2))


def do(fn, *args):
    """fn as the page calls it."""
    def run(b):
        try:
            return b.mb._do(getattr(b.mb, fn), *args)
        except OSError as e:
            return b.failed(e)
    return run


sweep("the first PIN", lambda b: b("mail_append", "x", "", sub(1)), do("set_pin", PIN), (None,))
sweep("a PIN change", three, do("set_pin", OTHER), (None,))
sweep("a reset", three, do("reset"), (None,))
sweep("a reset of 40 long messages", many, do("reset"), (None,))
sweep("a right PIN", three, lambda b: b.fg("unlock", PIN), (0,), (counted,))

case("a wrong PIN, cut at every write")
b = MailBed()
three(b)
save()
for how in (False, True):
    told, k = [], -1
    while True:
        k += 1
        load()
        b = MailBed()
        rp2.cut["after"], rp2.cut["partial"], rp2.cut["hits"] = k, how, 0
        r = b.fg("unlock", WRONG)
        hit, rp2.cut["after"] = rp2.cut["hits"] > 0, -1
        h.down()
        b = MailBed()
        if not (err(r) == EIO or r == -1 and pin(b)[2] == 1) or pin(b)[2] > 1:
            told.append((k, r, pin(b)[2]))
        if not hit:
            break
    check(k > 1 and not told, "a wrong PIN is only told once it is counted, %d writes%s (%r)" % (k, ", each half done" if how else "", told))
h.down()

case("one failed read of the private volume")
real_read, reads = rp2.Flash.readblocks, [0, -1]


def readblocks(flash, block, buf, *offset):
    reads[0] += 1
    if reads[0] == reads[1]:
        return -5
    return real_read(flash, block, buf, *offset)


rp2.Flash.readblocks = readblocks


def failing(at, fn):
    reads[:] = [0, at]
    r = fn()
    reads[1] = -1
    return r, reads[0] >= at


def lookup():
    """Another user of the volume, whose failed read leaves the cache."""
    try:
        os.stat("/zeniba")
        os.stat("/zeniba/mail/index")
    except OSError:
        pass


b = MailBed()
b.mb.set_pin(PIN)
for i in range(3):
    b("mail_append", "note %d" % i, "", sub(i))
b.fg("unread")
save()
three = [(i + 1, 1, "note %d" % i, "") for i in range(3)]
zoe = three + [(4, 1, "zoe", "")]
for what, act, new in (("an append", lambda: b("mail_append", "zoe", "", sub(9)), zoe),
                       ("a repeat", lambda: b("mail_append", "note 1", "", sub(1)), three),
                       ("a mark", lambda: b.fg("mark", 2), three[:1] + [(2, 0, "note 1", "")] + three[2:]),
                       ("a deletion", lambda: b.fg("delete", 2), three[:1] + three[2:]),
                       ("an unlock", lambda: b.fg("unlock", PIN), three),
                       ("a count", lambda: b.fg("unread"), three)):
    wrong, at, ways = [], 0, [True, False]
    while ways:
        at += 1
        for before in list(ways):
            again(b)
            opened(b)
            if before:
                hit = failing(at, lookup)[1]
                r = act()
            else:
                r, hit = failing(at, act)
            if not hit:
                ways.remove(before)
            got = messages(b)
            done = err(r) is None
            if not (got == new and done) and not (err(r) == EIO and got in (three, new)) or (what == "a count" and done and r != 3):
                wrong.append((at, before, r, got))
    print("reads, %s: %d" % (what, at))
    check(at > 5 and not wrong, "a failed read before or in %s loses nothing and is EIO or done (%r)" % (what, wrong[:2]))
rp2.Flash.readblocks = real_read

for count in (0, 1, 30):
    case("little space on the private volume, %d messages" % count)
    b = MailBed()
    for i in range(count):
        b("mail_append", "n" * 280, "c" * 120, sub(i))
    fill(14)
    save()
    outcomes = []
    for left in range(1, 13):
        again(b)
        fill(left)
        r, still = flash(lambda: b("mail_append", "n" * 280, "c" * 120, sub(99)))
        ok = len(messages(b)) == count + (r is True)
        outcomes.append("ok" if r is True and ok else "full" if err(r) == ENOSPC and still and ok else "bad %r" % (r,))
    check(set(outcomes) == {"ok", "full"} and outcomes == sorted(outcomes),
          "with %d messages a volume with too little space refuses the next one whole (%s)" % (count, " ".join(outcomes)))

h.finish("mailcuts")

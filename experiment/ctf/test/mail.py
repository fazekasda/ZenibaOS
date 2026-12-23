# SPDX-License-Identifier: Apache-2.0
#
# CTF06 fixture: the mailbox of zeniba_ctfstore and zeniba_mailbox on the
# real littlefs driver: what is stored, counted, refused, remembered and
# shown, the PIN and its lockout, the unlock and damaged records
# (docs/ctf-mailbox.md). mailshell.py runs the real shell, mailcuts.py has
# the power cuts and failing flash, mailmem.py runs out of memory.
#
#   micropython -X heapsize=96M mail.py <src> <fakes> <volumes test dir>
#
# Prints "mail: ok".
import json
import os

from ctfkit import (ADA, EBUSY, EINVAL, EIO, ENODEV, ENOSPC, EV_STORE, ONE, RULES, case, check, err, h, players,
                    rp2, writes)
from mailkit import (EACCES, ENOENT, EPERM, EV_MAIL, FG, HELD, RUNNING, STOPPING, WRAP, MailBed, clock, files,
                     holds, later, messages, pin, sub)

PIN, WRONG = "UDAB", "UDAA"
MINUTE = 60000


def flash(fn):
    r, w = writes(fn)
    return r, w == (0, 0)


def opened(b, p=PIN):
    r = b.fg("unlock", p)
    if r != 0:
        check(False, "unlock (%r)" % (r,))
    return b


def reset(b):
    """What the page's reset does."""
    try:
        return b.mb._do(b.mb.reset)
    except OSError as e:
        return b.failed(e)


# ---- the worker's side ----
case("what a worker may store")
b = MailBed(capacity=0)
r, still = flash(lambda: b("mail_append", "hi", "", sub(1)))
check(err(r) == EACCES and still and files() == [], "before the first mail_limit() a message is EACCES (%r)" % (r,))
check(b("mail_limit", True, 50) is None and b.fg("unread") == 0, "mail_limit() returns None, and nothing is unread")
check(b("mail_append", "hi there\nyou", "ada@example.org", sub(1)) is True and b.fg("unread") == 1, "a message is stored and counted")
r, still = flash(lambda: b("mail_append", "hi there\nyou", "ada@example.org", sub(1)))
check(r is False and still and b.fg("unread") == 1, "the same submission again is False and writes nothing")
check(b("mail_append", "", "@bob", sub(0xAB).upper()) is True and b("mail_append", "", "@bob", sub(0xAB)) is False,
      "a contact alone is enough, and an ID may have capitals")
check(b("mail_append", "just a note", "", sub(3)) is True and b.fg("unread") == 3, "so is a note alone, and three are unread")
want = [(1, 1, "hi there\nyou", "ada@example.org"), (2, 1, "", "@bob"), (3, 1, "just a note", "")]
check(messages(b) == want, "all are there as they were sent (%r)" % (messages(b),))
b("mail_limit", False, 50)
r, still = flash(lambda: (b("mail_append", "x", "", sub(4)), b("mail_append", "just a note", "", sub(3))))
check(err(r[0]) == EACCES and r[1] is False and still, "while paused a new message is EACCES, and a stored one still False")
b("mail_limit", True, 2)
r, still = flash(lambda: (b("mail_append", "x", "", sub(4)), b("mail_append", "just a note", "", sub(3))))
check(err(r[0]) == ENOSPC and r[1] is False and still and messages(b) == want,
      "a capacity below the count discards nothing and refuses the next, not a stored one")
b("mail_limit", True, 4)
check(b("mail_append", "x", "", sub(4)) is True and err(b("mail_append", "y", "", sub(5))) == ENOSPC, "a full mailbox is ENOSPC")
b("award", "s1", RULES, "ada", "lease")
b("reset_season", "s1")
b.sh.z.gen, b.sh.procs[1] = 0, None
b.sh.hooks["notice"](None)
b.sh.step()
b.fg("unread")
check(len(messages(b)) == 4 and b.fg("unread") == 4, "a season reset and the worker's stop keep every message")
h.down()
b = MailBed(capacity=0)
check(len(messages(b)) == 4 and b.fg("unread") == 4, "and so does a reboot")
check(err(b("mail_append", "y", "", sub(5))) == EACCES and b("mail_append", "x", "", sub(4)) is False,
      "a new worker stores nothing until its mail_limit(), but knows what is stored")

case("a burst")
b = MailBed()
ns = [b.st.mail_append("note %d" % i, "", sub(i)) for i in range(4)]
try:
    b.st.mail_append("note 4", "", sub(4))
    r = None
except OSError as e:
    r = e.errno
check(r == EBUSY and files() == [], "a fifth message at once is EBUSY, and the call itself writes nothing")
del b.sh.z.posts[:]
seen = []
for n in ns:
    b.sh.step()
    seen.append(b.fg("unread"))
check(seen == [1, 2, 3, 4] and [b.st.result(n) for n in ns] == [True] * 4, "each step stores one (%r)" % (seen,))
two = [b.st.mail_append("same", "", sub(9)) for _ in range(2)]
b.sh.step()
b.sh.step()
check([b.st.result(n) for n in two] == [True, False] and b.fg("unread") == 5, "a repeat that waits behind its first is False")

case("malformed messages")
b = MailBed()
d0 = h.digests()
LONG4 = "\U0001f600" * 70
for what, a in (
        ("nothing", ("", "", sub(1))), ("blanks", (" \n ", " ", sub(1))), ("a long note", ("x" * 281, "", sub(1))),
        ("a note of 281 bytes", (LONG4 + "x", "", sub(1))), ("a long contact", ("", "x" * 121, sub(1))),
        ("a contact of 121 bytes", ("", "\xe9" * 60 + "x", sub(1))), ("a line break in the contact", ("", "a\nb", sub(1))),
        ("a carriage return", ("a\r\nb", "", sub(1))), ("a tab", ("a\tb", "", sub(1))), ("a null", ("a\0", "", sub(1))),
        ("DEL", ("a\x7f", "", sub(1))), ("a C1 control", ("a\x85", "", sub(1))), ("an escape", ("", "\x1b[2J", sub(1))),
        ("a surrogate", (str(b"\xed\xa0\x80", "utf-8"), "", sub(1))), ("bytes", (b"a", "", sub(1))), ("None", (None, "a", sub(1))),
        ("no contact", ("a", None, sub(1))), ("a short ID", ("a", "", "1" * 15)), ("a long ID", ("a", "", "1" * 17)),
        ("an ID with a path", ("a", "", "../../../../../x")), ("no ID", ("a", "", None)), ("a number as ID", ("a", "", 1))):
    check(err(b("mail_append", *a)) == EINVAL, "%s is EINVAL" % what)
for a in ((1, 50), (None, 50), (True, 0), (True, 51), (True, -1), (True, True), (True, "5"), (True, 5.0)):
    check(err(b("mail_limit", *a)) == EINVAL, "mail_limit%r is EINVAL" % (a,))
check(h.digests() == d0, "nothing of it is written")
check(b("mail_append", LONG4, "\xe9" * 60, sub(1)) is True and messages(b) == [(1, 1, LONG4, "\xe9" * 60)],
      "280 and 120 bytes fit, counted in UTF-8")

case("the largest mailbox")
b = MailBed()
box = b.cs.mailbox()
box[b.cs.MIDS] = 10000001  # as after ten million messages
b.cs.put_mailbox(box)
for i in range(16):
    b("mail_append", "gone", "", sub(1000 + i))
b.mb.set_pin("UDABUDAB")
opened(b, "UDABUDAB")
for m in b.fg("list", 0, 50):
    b.fg("delete", m[0])
w0 = [0, 0]
for i in range(50):
    r, w = writes(lambda: b("mail_append", "n" * 280, "c" * 120, sub(i)))
    if r is not True:
        check(False, "message %d (%r)" % (i, r))
    w0 = [w0[0] + w[0], w0[1] + w[1]]
print("flash: 50 messages of 400 bytes: %.2f sector erases and %.1f programs each" % (w0[0] / 50, w0[1] / 50))
size = os.stat(b.cs.MAIL_INDEX)[6]
check(size <= 4096 and err(b("mail_append", "x", "", sub(99))) == ENOSPC, "the index of 50 messages is %d bytes, within one sector" % size)
d0 = h.digests()
check([err(b("mail_append", "x", "", sub(i))) or b("mail_append", "x", "", sub(i)) for i in (0, 49, 1000, 1015)] == [False] * 4
      and h.digests() == d0, "a full mailbox still knows its messages and the last 16 deleted")
h.down()
b = MailBed()
check(len(messages(b)) == 50 and b.fg("unread") == 50, "50 messages are there after a reboot")
for what, fn in (("mark", lambda: b.fg("mark", 10000040)), ("delete", lambda: b.fg("delete", 10000041)),
                 ("a wrong PIN", lambda: b.fg("unlock", WRONG)), ("a right PIN", lambda: b.fg("unlock", "UDABUDAB"))):
    opened(b, "UDABUDAB")
    _, w = writes(fn)
    print("flash: %s with 50 messages: %d sector erases, %d programs" % (what, w[0], w[1]))

case("submissions of deleted messages")
b = MailBed()
b.mb.set_pin(PIN)
opened(b)
for i in range(17):
    b("mail_append", "m%d" % i, "", sub(i))
    check(b.fg("unread") == 1, "one unread")
    b.fg("delete", i + 1)
    if b.fg("unread") or files():
        check(False, "after a deletion nothing is unread and no file is left (%r)" % (files(),))
b("mail_limit", False, 1)
r, still = flash(lambda: [b("mail_append", "m%d" % i, "", sub(i)) for i in range(17)])
check(err(r[0]) == EACCES and r[1:] == [False] * 16 and still, "the last 16 deleted submissions are known, also while paused")
h.down()
b = MailBed()
check(b("mail_append", "m1", "", sub(1)) is False and b.fg("unread") == 0, "also after a reboot")
check(b("mail_append", "m0", "", sub(0)) is True and messages(b)[0][0] == 18, "the 17th is not, and no mid is used again")

# ---- the wearer's side ----
case("reading")
b = MailBed()
check(b.fg("has_pin") is False and err(b.fg("unlock", PIN)) == EPERM, "without a PIN there is no unlock")
b.mb.set_pin(PIN)
check(b.fg("has_pin") is True, "has_pin() tells without an unlock")
for i in range(5):
    b("mail_append", "note %d" % i if i != 3 else "", "c%d" % i if i > 2 else "", sub(i))
calls = (("list", 0, 9), ("read", 1), ("mark", 1), ("delete", 1))
r, still = flash(lambda: [err(b.fg(*c)) for c in calls])
check(r == [EACCES] * 4 and still, "every call that shows or changes a message needs the unlock (%r)" % (r,))
opened(b)
check(b.fg("list", 0, 2) == [[5, True, True, True], [4, True, False, True]] and b.fg("list", 2, 9) == [[i, True, True, False] for i in (3, 2, 1)]
      and b.fg("list", 5, 9) == [] == b.fg("list", 0, 0), "list() pages newest first and tells the parts")
r, still = flash(lambda: (b.fg("read", 5), b.fg("read", 4), b.fg("read", 1)))
check(r == (("note 4", "c4"), ("", "c3"), ("note 0", "")) and still and b.fg("unread") == 5, "read() changes nothing")
check(b.fg("mark", 5) is None and b.fg("unread") == 4 and b.fg("list", 0, 1) == [[5, False, True, True]], "mark() makes it read")
r, still = flash(lambda: b.fg("mark", 5))
check(r is None and still, "again writes nothing")
check(b.fg("delete", 4) is None and [m[0] for m in b.fg("list", 0, 9)] == [5, 3, 2, 1] and files() == [1, 2, 3, 5] and b.fg("unread") == 3,
      "delete() takes one message and its file")
check(b.fg("delete", 5) is None and b.fg("unread") == 3, "deleting a read one leaves the count")
r, still = flash(lambda: [err(b.fg(c, m)) for c in ("read", "mark", "delete") for m in (4, 0, 99)])
check(r == [ENOENT] * 9 and still, "an unknown message is ENOENT")
r = [err(b.fg(*c)) for c in (("list", -1, 1), ("list", 0, -1), ("list", None, 1), ("read", "1"), ("mark", None), ("delete", -1), ("watch", "1"))]
check(r == [EINVAL] * 7, "malformed arguments are EINVAL (%r)" % (r,))
h.down()
b = MailBed()
opened(b)
check([m[:2] for m in b.fg("list", 0, 9)] == [[3, True], [2, True], [1, True]] and b.fg("unread") == 3, "marks and deletions are there after a reboot")

case("the PIN")
b = MailBed()
for bad in ("", "UDA", "UDABUDABU", "UDAC", "udab", "1234", None, 1234, b"UDAB"):
    r, still = flash(lambda: b.fg("unlock", bad))
    check(err(r) == EINVAL and still, "PIN %r is EINVAL and no attempt" % (bad,))
b.mb.set_pin(PIN)
salt = pin(b)[0]
b.mb.set_pin(PIN)
check(pin(b)[0] != salt and len(salt) == 16 and len(pin(b)[1]) == 64, "every PIN gets a new salt")
check([b.fg("unlock", p) for p in (WRONG, "UDABU", "BADU")] == [-1] * 3 and err(b.fg("list", 0, 1)) == EACCES and pin(b)[2] == 3,
      "a wrong PIN is -1, opens nothing and is counted")
check(b.fg("unlock", PIN) == 0 and pin(b)[2] == 0 and b.fg("list", 0, 1) == [], "the right one opens and clears the count")
check(b.fg("unlock", WRONG) == -1 and err(b.fg("list", 0, 1)) == EACCES, "a wrong PIN also ends an unlock")
opened(b)

real, order = b.cs.put_mailbox, []


def refused(box):
    raise OSError(EIO)


b.cs.put_mailbox = refused
r = [err(b.fg("unlock", p)) for p in (PIN, WRONG)]
b.cs.put_mailbox = real
check(r == [EIO] * 2 and err(b.fg("list", 0, 1)) == EACCES, "if the count cannot be written, a right PIN opens nothing either (%r)" % (r,))


def once(box):
    order.append(box[b.cs.PIN][2])
    if len(order) == 2:
        raise OSError(EIO)
    real(box)


b.cs.put_mailbox = once
r = b.fg("unlock", PIN)
b.cs.put_mailbox = real
check(err(r) == EIO and order == [1, 0] and err(b.fg("list", 0, 1)) == EACCES and pin(b)[2] == 1,
      "a right PIN is counted first too, and opens only once the count is cleared (%r, %r)" % (r, order))
opened(b)

case("five wrong PINs")


def five(b):
    return [b.fg("unlock", WRONG) for _ in range(5)]


b = MailBed()
b("mail_append", "secret", "", sub(1))
b.mb.set_pin(PIN)
later(6 * MINUTE)
b.sh.step()
check(five(b) == [-1] * 5, "five wrong PINs are -1 each")
r, still = flash(lambda: b.fg("unlock", PIN))
check(r == 5 * MINUTE and still, "then the right one gets the time left, and writes nothing (%r)" % (r,))
later(5 * MINUTE - 1)
b.sh.step()
check(b.fg("unlock", PIN) == 1 and b.fg("unlock", WRONG) == 1, "until the last millisecond")
b("mail_append", "another", "", sub(2))
check(b.fg("unread") == 2 and b.fg("unlock", PIN) == 1, "mail still arrives and is counted meanwhile")
later(1)
check(b.fg("unlock", WRONG) == -1 and pin(b)[2] == 1, "then the count starts again")
check([b.fg("unlock", WRONG) for _ in range(4)] == [-1] * 4 and b.fg("unlock", PIN) == 5 * MINUTE, "and five more lock again")
later(3 * MINUTE)
h.down()
b = MailBed()
check(b.fg("unlock", PIN) == 5 * MINUTE, "a restart during the lockout starts the 5 minutes again")
b.new_app()
check(b.fg("unlock", PIN) == 5 * MINUTE, "and another instance does not end them")
later(5 * MINUTE)
check(b.fg("unlock", PIN) == 0 and pin(b)[2] == 0, "after them the right PIN opens")
check([b.fg("unlock", WRONG) for _ in range(4)] == [-1] * 4 and b.fg("unlock", PIN) == 0 and five(b)[:4] == [-1] * 4,
      "only wrong PINs in a row count")
h.down()
clock[0] = WRAP - 2 * MINUTE
b = MailBed()
later(4 * MINUTE)
b.sh.step()
r = b.fg("unlock", PIN)
check(clock[0] < WRAP // 2 and r == MINUTE, "the clock may go round during a lockout (%r)" % (r,))
later(MINUTE)
b.sh.step()
later(WRAP // 2 + 7)
b.sh.step()
check(b.fg("unlock", PIN) == 0, "and a lockout that is over does not come back half a clock later")

case("the unlock")
b = MailBed()
b.mb.set_pin(PIN)
b("mail_append", "secret", "", sub(1))
opened(b)
for _ in range(5):
    later(59999)
    b.sh.step()
    if b.fg("read", 1) != ("secret", ""):
        check(False, "each call starts the 60 seconds again")
later(30000)
b.fg("unread")
b.fg("has_pin")
b.fg("watch", 1)
later(30000)
check(err(b.fg("read", 1)) == EACCES, "60 seconds without a call end it, and unread(), has_pin() and watch() are no such calls")
opened(b)
later(MINUTE)
b.sh.step()
later(WRAP - MINUTE + 5)
check(err(b.fg("read", 1)) == EACCES, "it does not come back when the clock has gone round")
opened(b)
later(WRAP // 2 + 5)
check(err(b.fg("read", 1)) == EACCES, "nor if no step ran for half a clock")
opened(b)
b.fg("lock")
b.fg("lock")
check(err(b.fg("read", 1)) == EACCES, "lock() ends it")
for what, phase in (("HOME", HELD), ("a stop", STOPPING)):
    opened(b)
    b.sh.z.fg[1] = phase
    b.sh.step()
    b.sh.z.fg[1] = RUNNING
    check(err(b.fg("read", 1)) == EACCES, "%s ends it before the app runs again" % what)
opened(b)
old = b.box
b.new_app(12)
check(b.box is not old and err(b.fg("read", 1)) == EACCES, "another instance starts locked")
try:
    old.read(1)
    r = 0
except OSError as e:
    r = e.errno
check(r == EACCES, "and the object of the last one is locked")
opened(b)
h.down()
b = MailBed()
check(err(b.fg("read", 1)) == EACCES, "a reboot ends it")

case("the notice")
b = MailBed()
b.mb.set_pin(PIN)
z = b.sh.z


def mails():
    """The EV_MAIL posted since the last look, after three steps."""
    for _ in range(3):
        b.sh.step()
    r = [p for p in z.posts if p[2] == EV_MAIL]
    del z.posts[:]
    return r


NOTICE = [(FG, 9, EV_MAIL, 0)]
check(z.posts[1:2] == [(1, 7, EV_STORE, 0)] or (FG, 9, EV_STORE, 0) in z.posts, "the hand-over is EV_STORE with 0")
mails()
b("mail_append", "a", "", sub(1))
check(mails() == [], "no notice without watch()")
b.fg("watch", 1)
check(mails() == [], "none while the count is the one given")
b("mail_append", "b", "", sub(2))
check(mails() == NOTICE, "one when it changes, once")
b("mail_append", "c", "", sub(3))
check(mails() == [], "and no second without another watch()")
b.fg("watch", 1)
check(mails() == NOTICE, "at once if the count differs already")
b.fg("watch", 3)
b.fg("watch", 2)
b.fg("watch", 3)
check(mails() == [], "a later watch() replaces the earlier")
b.fg("unwatch")
b("mail_append", "d", "", sub(4))
check(mails() == [], "unwatch() drops it")
b.fg("watch", 4)
opened(b)
b.fg("mark", 1)
check(mails() == NOTICE, "a mark changes the count too")
b.fg("watch", 3)
z.full = 2
b("mail_append", "e", "", sub(5))
b.sh.step()
check(mails() == NOTICE, "a full event queue delays it")
b.fg("watch", 4)
z.fg[1] = HELD
b("mail_append", "f", "", sub(6))
check(mails() == [], "a held app gets none")
z.fg[1] = RUNNING
check(mails() == NOTICE, "until it runs again")
b.fg("watch", 5)
with open(b.cs.MAIL_INDEX, "wb") as f:
    f.write(b"x")
b.cs._unread[0] = None
check(mails() == NOTICE and err(b.fg("unread")) == EIO, "a count that cannot be read is told once, and unread() says why")

case("damaged records")
b = MailBed()
b.mb.set_pin(PIN)
for i in range(3):
    b("mail_append", "note %d" % i, "", sub(i))
good = h.read(b.cs.MAIL_INDEX)
crc = b.cs._crc


def signed(rec):
    body = json.dumps(rec).encode()
    return crc(body) + body


rec = json.loads(good[8:])
M = rec[2]
for what, data in (
        ("empty", b""), ("cut", good[:-1]), ("one bit", good[:40] + bytes([good[40] ^ 1]) + good[41:]), ("not JSON", crc(b"{") + b"{"),
        ("an object", signed({})), ("version 2", signed([2] + rec[1:])), ("a mid twice", signed([1, 4, [M[0], M[0]], [], None])),
        ("a mid still to come", signed([1, 3] + rec[2:])), ("a message without parts", signed([1, 4, [[1, 1, 0, 5, sub(1)]], [], None])),
        ("a wrong ID", signed([1, 4, [[1, 1, 1, 5, "../x"]], [], None])), ("51 messages", signed([1, 99, [[i, 1, 1, 5, sub(i)] for i in range(1, 52)], [], None])),
        ("a PIN without a count", signed([1, 4, M, [], ["a", "b"]])), ("too large", good + b" " * 4096)):
    with open(b.cs.MAIL_INDEX, "wb") as f:
        f.write(data)
    h.down()
    b = MailBed()
    d0 = h.digests()
    r = [err(b("mail_append", "x", "", sub(9))), err(b("mail_append", "x", "", sub(1)))] + \
        [err(b.fg(*c)) for c in (("unread",), ("has_pin",), ("unlock", PIN))]
    check(r == [EIO] * 5 and h.digests() == d0, "a damaged index (%s) is EIO for every call and stays as it is (%r)" % (what, r))
os.remove(b.cs.MAIL_INDEX)
h.down()
b = MailBed()
check(err(b.fg("unread")) == EIO and err(b("mail_append", "x", "", sub(9))) == EIO, "messages without an index are no empty mailbox")
r = reset(b)
check(r is None and b.fg("unread") == 0 and files() == [] and b.fg("has_pin") is False and b("mail_append", "x", "", sub(9)) is True,
      "a reset starts a new one")
b.mb.set_pin(PIN)
b("mail_append", "whole", "", sub(8))
opened(b)
for what, data in (("changed", b"\ny"), ("cut", b"\n"), ("long", b"\nx" + b"y" * 400), ("missing", None)):
    if data is None:
        os.remove(b.cs.mail_file(1))
    else:
        with open(b.cs.mail_file(1), "wb") as f:
            f.write(data)
    r = b.fg("read", 1)
    check(err(r) == EIO and b.fg("read", 2) == ("whole", "") and b.fg("unread") == 2, "a message whose file is %s is EIO, the others are fine" % what)
check(b.fg("delete", 1) is None and b.fg("unread") == 1, "and it can be deleted")

case("a reset")
b = MailBed()
b.mb.set_pin(PIN)
for i in range(3):
    b("mail_append", "note %d" % i, "", sub(i))
five(b)
reset(b)
check(messages(b) == [] and files() == [] and pin(b) is None and b.fg("unread") == 0 and err(b.fg("unlock", PIN)) == EPERM,
      "a reset deletes the PIN, the lockout and every message")
check(b("mail_append", "note 1", "", sub(1)) is False and b("mail_append", "new", "", sub(7)) is True and messages(b)[0][0] == 4,
      "it keeps the last submissions, and no mid comes again")
b.mb.set_pin("BBBB")
check(b.fg("unlock", PIN) == -1 and b.fg("unlock", "BBBB") == 0, "a new PIN works at once")

case("an unavailable volume")
h.down()
for i in range(0, h.PRIVATE[1], 101):
    rp2.FLASH[h.PRIVATE[0] + i] = 0x33
b = MailBed()
r, still = flash(lambda: [err(b("mail_append", "x", "", sub(1)))] + [err(b.fg(*c)) for c in (("unread",), ("has_pin",), ("unlock", PIN))])
check(r == [ENODEV] * 4 and still, "without the private volume every call is ENODEV (%r)" % (r,))
r = err(b.fg("list", 0, 1))
check(r == EACCES, "and nothing is open")

# ---- flash ----
case("what is left on the volume")
b = MailBed()
b.mb.set_pin(PIN)
opened(b)
b("mail_append", "one", "", sub(1))
with open(b.cs.mail_file(2), "wb") as f:
    f.write(b"\nhalf")  # as an append cut before its index
with open(b.cs.mail_file(7), "wb") as f:
    f.write(b"\nold")  # as a deletion cut after its index
h.down()
b = MailBed()
check(messages(b) == [(1, 1, "one", "")] and b.fg("unread") == 1, "a file without an entry is no message")
b("mail_append", "two", "", sub(2))
check(files() == [1, 2] and messages(b)[1] == (2, 1, "two", ""), "and the first append after a boot removes it")

case("where the text goes")
b = MailBed()
NOTE, CONTACT = "Zebrafish-note", "quagga@example.org"
b("save_settings", ONE, "none")
b("award", "s1", RULES, "ada", "lease")
b("mail_append", NOTE, CONTACT, sub(77))
b("mail_append", NOTE, CONTACT, "nonsense")
b.mb.set_pin("UUDDABAB")
opened(b, "UUDDABAB")
b.fg("unlock", "BBBBBBBB")
opened(b, "UUDDABAB")
b.fg("read", 1)
digest = pin(b)[1]
real = b.cs._write
b.cs._write = refused
b("mail_append", NOTE, CONTACT, sub(78))
b.fg("mark", 1)
b.cs._write = real
b.fg("mark", 1)
b.fg("delete", 1)
b("mail_append", NOTE, CONTACT, sub(79))
b.fg("unread")
score = h.read("/zeniba/ctf/s-s1.json") + h.read("/system/apps/ctf/settings.json")
words = [w.encode() for w in (NOTE, CONTACT, "UUDDABAB", digest)]
check(holds(h.PRIVATE, words[0]) and holds(h.PRIVATE, words[1]) and holds(h.PRIVATE, words[3]), "the private volume holds the messages as plain text and the PIN's hash")
check(not holds(h.PRIVATE, words[2]), "but not the PIN")
check(not any(holds(h.PUBLIC, w) or w in score for w in words), "the USB volume, the settings and the scores hold none of it")
check(len(b.sh.lines) > 2 and not any(w.decode() in s or sub(77) in s for w in words for s in b.sh.lines),
      "no log line has text, contact, PIN, hash or ID (%d lines)" % len(b.sh.lines))
check(all(p[3] in (0,) or p[2] == EV_STORE for p in b.sh.z.posts), "no event carries more than a number")
names = sorted(n for n in dir(b.st) if n[0] != "_")
check(names == ["EV_STORE", "award", "controls", "mail_append", "mail_limit", "page", "reset_season", "result", "save_settings",
                "season", "settings"], "the worker's object has no call that reads, lists or deletes (%r)" % (names,))
check(players(b) == [ADA] and len(messages(b)) == 1, "scores and messages are apart")

h.finish("mail")

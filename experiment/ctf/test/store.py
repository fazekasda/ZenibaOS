# SPDX-License-Identifier: Apache-2.0
#
# CTF05 fixture: what zeniba_ctfstore reads, checks and keeps on flash, and
# how its request queue behaves (docs/ctf-store.md). handover.py runs the
# real shell, cuts.py cuts the power.
#
#   micropython -X heapsize=96M store.py <src> <fakes> <volumes test dir>
#
# Prints "store: ok".
import json
import micropython
import os

from ctfkit import (ADA, EAGAIN, EBUSY, EINVAL, EIO, ENODEV, ENOSPC, ESTALE, EV_STORE, JSON, NEW, ONE, RULES, TWO, WWW,
                    Bed, Proc, case, check, err, h, players, rp2, stored, usb, writes)

LONG = json.dumps({"pad": "x" * 1990}).encode()

# ---- settings ----
case("settings")
b = Bed()
r, w = writes(lambda: b("settings"))
check(r == (None, "none") and w == (0, 0), "no file: None, and reading writes nothing (%r)" % (r,))
tok = b("save_settings", ONE, "none")
check(type(tok) is str and stored(JSON) == ONE and stored(NEW) is None,
      "the first save is on flash when its result is, with no temporary file left")
check(b("settings") == (ONE, tok), "settings() returns the document and the token of the save")
_, w = writes(lambda: b("save_settings", ONE, tok))
check(w == (0, 0), "the same document writes nothing")
r, w = writes(lambda: b("save_settings", TWO, "none"))
check(err(r) == ESTALE and w == (0, 0) and stored(JSON) == ONE, "a stale token is ESTALE with nothing written")
tok2, w = writes(lambda: b("save_settings", TWO, tok))
print("flash: a settings save of %d bytes: %d sector erases, %d programs" % (len(TWO), w[0], w[1]))
check(tok2 != tok and stored(JSON) == TWO, "a save with the current token replaces the file")
_, w = writes(lambda: b("save_settings", LONG, tok2))
print("flash: a settings save of %d bytes: %d sector erases, %d programs" % (len(LONG), w[0], w[1]))
usb(JSON, b"\xef\xbb\xbf{\r\n}\r\n")
b = Bed()
r = b("settings")
check(r[0] == b"\xef\xbb\xbf{\r\n}\r\n", "an edit over USB is read as it is, byte-order mark included")
check(err(b("save_settings", ONE, tok2)) == ESTALE and stored(JSON) == r[0], "a token from before the USB edit is ESTALE")
check(type(b("save_settings", ONE, r[1])) is str and stored(JSON) == ONE, "the new token saves over the USB edit")
usb(JSON, None)
b = Bed()
check(b("settings") == (None, "none"), "a file deleted over USB reads as None")
usb(JSON, b'{"broken')
b = Bed()
r = b("settings")
check(r[0] == b'{"broken', "a broken file is returned for the app to report")
check(type(b("save_settings", ONE, r[1])) is str and stored(JSON) == ONE, "an explicit save replaces a broken file")
big = b'{"pad": "' + b"y" * 3000 + b'"}'
usb(JSON, big)
b = Bed()
r, w = writes(lambda: (b("settings"), b("save_settings", ONE, "none")))
check([err(x) for x in r] == [EINVAL] * 2 and w == (0, 0) and stored(JSON) == big,
      "a file over 2,048 bytes is EINVAL to read and to save over")

case("settings.new without settings.json", {NEW: ONE})
b = Bed()
r, w = writes(lambda: b("settings"))
check(r[0] == ONE and w == (0, 0), "a whole settings.new is read when it is the only file, and nothing is written")
usb(JSON, ONE)
b = Bed()
check(b("settings")[0] == ONE and err(b("save_settings", TWO, r[1])) == ESTALE,
      "the token names the file that was read, not only its content")
usb(JSON, None)
usb(NEW, ONE)
b = Bed()
tok = b("save_settings", ONE, b("settings")[1])
check(stored(JSON) == ONE and stored(NEW) is None and b("settings") == (ONE, tok), "saving the same document moves it to settings.json")
for data in (b'{"version": 1, "sea', b"[1]", b"", big):
    usb(JSON, None)
    usb(NEW, data)
    b = Bed()
    check(b("settings") == (None, "none"), "settings.new with %d bytes that are no document reads as None" % len(data))
    check(type(b("save_settings", ONE, "none")) is str and stored(JSON) == ONE and stored(NEW) is None, "and a save replaces it")

case("full public volume", {JSON: ONE})
b = Bed()
tok = b("settings")[1]
i = 0
try:
    while True:
        with open("/system/fill%d" % i, "wb") as f:
            i += 1
            f.write(bytes(262144))
except OSError:
    pass
r, w = writes(lambda: b("save_settings", TWO, tok))
check(err(r) == ENOSPC and w == (0, 0) and b("settings") == (ONE, tok), "a full volume is ENOSPC with nothing written (%r)" % (r,))
b.cs._space = lambda root, blocks: None
r, w = writes(lambda: b("save_settings", TWO, tok))
check(err(r) == EIO and w[0] > 0 and b("settings") == (ONE, tok), "running out of space after the first write is EIO (%r)" % (r,))
h.down()
b = Bed()
check(b("settings") == (ONE, tok), "the old document is there after a reboot")

case("pages", {WWW + "index.html": b"<!doctype html>", WWW + "Big-1_a.bin": bytes(range(256)) * 256,
               WWW + "huge.bin": b"z" * 65537, WWW + "empty.css": b"", WWW + "sub/x.js": b"x"})
b = Bed()
d0 = h.digests()
check(b("page", "index.html") == b"<!doctype html>" and b("page", "empty.css") == b"", "page() returns the file")
check(b("page", "Big-1_a.bin") == bytes(range(256)) * 256, "a page may have 64 KiB")
check(err(b("page", "huge.bin")) == EINVAL, "a larger one is EINVAL")
check(b("page", "none.html") is None, "a page that is not there is None")
check(b("page", "sub") is None, "a folder is None")
for bad in ("", ".", "..", "../settings.json", "sub/x.js", "/index.html", "a\\b", "a:b", ".hidden", "a b", "x" * 65, "\xe9",
            "a\x00", None, b"index.html", 1):
    check(err(b("page", bad)) == EINVAL, "page %r is EINVAL" % (bad,))
b.b.zv.release_public()
check(err(b("page", "index.html")) == ENODEV and h.digests() == d0, "ENODEV without the volume, and pages write nothing")

case("malformed settings")
b = Bed()
tok = b("save_settings", ONE, "none")
d0 = h.digests()
for what, raw, t in (
        ("a str", "{}", tok), ("a bytearray", bytearray(b"{}"), tok), ("2,049 bytes", b"{}" + b" " * 2047, tok),
        ("empty", b"", tok), ("not JSON", b"{", tok), ("a list", b"[1]", tok), ("a number", b"1", tok),
        ("null", b"null", tok), ("two documents", b"{} {}", tok), ("Latin-1", b'{"a": "\xe9"}', tok),
        ("a surrogate", b'{"a": "\xed\xa0\x80"}', tok), ("an overlong sequence", b'{"a": "\xc1\x81"}', tok),
        ("a cut sequence", b'{"a": 1}\xc3', tok), ("no token", TWO, None), ("a bytes token", TWO, b"none")):
    check(err(b("save_settings", raw, t)) == EINVAL, "settings refused with EINVAL: " + what)
check(h.digests() == d0, "refused settings write nothing")
check(type(b("save_settings", b"{}" + b" " * 2046, tok)) is str, "2,048 bytes are accepted")

case("unreadable and unavailable settings")
b = Bed()
tok = b("save_settings", ONE, "none")
first = h.PUBLIC[0] // h.SECTOR
bad = []
for blk in range(first, first + 64):
    rp2.fail_status.add(blk)
    if err(b("settings")) and b("settings") is not None:
        try:
            os.stat("/system/" + JSON)
            bad.append(blk)
        except OSError:
            pass
    rp2.fail_status.discard(blk)
for blk in bad:
    rp2.fail_status.add(blk)
r, w = writes(lambda: b("save_settings", TWO, tok))
check(bad and err(r) == EIO and w == (0, 0), "a save over an unreadable file is EIO and writes nothing (%r)" % (r,))
r, w = writes(lambda: b("save_settings", TWO, "none"))
check(err(r) == EIO and w == (0, 0), "an unreadable file is not taken for a missing one")
rp2.fail_status.clear()
rp2.flaky["first"], rp2.flaky["last"], rp2.flaky["reads"] = first, first + 200, 2
check(b("settings") == (ONE, tok), "two failed reads are retried")
b.b.zv.release_public()
check(err(b("settings")) == ENODEV and err(b("save_settings", TWO, tok)) == ENODEV,
      "ENODEV while the volume is released for USB")
check(b("award", "s1", RULES, "ada", "lease") is True, "scores work without the public volume")
h.down()
for i in range(0, 4 * h.SECTOR, 7):
    rp2.FLASH[h.PUBLIC[0] + i] = 0xA5
b = Bed()
check(err(b("settings")) == ENODEV and b.b.zv.needs_recovery(), "ENODEV on a corrupt volume, and the boot offers recovery")
check(players(b) == [["ada", ["lease"]]], "a corrupt public volume leaves the scores readable")

# ---- scores ----
case("scores")
b = Bed()
r, w = writes(lambda: b("season", "s1"))
check(r == {"rules": None, "players": []} and w == (0, 0), "an unknown season is empty and creates nothing")
check(b("award", "s1", RULES, " Ada ", "cache") is True, "a new award is True")
r, w = writes(lambda: b("award", "s1", RULES, "ADA", "cache"))
check(r is False and w == (0, 0), "a repeat by the same nickname key is False and writes nothing")
check(b("award", "s1", RULES, "aDa", "lease") is True and b("award", "s1", RULES, "bob", "route") is True,
      "other challenges and players are new")
want = {"rules": RULES, "players": [["Ada", ["lease", "cache"]], ["bob", ["route"]]]}
check(b("season", "s1") == want, "the name is shown as first written, trimmed (%r)" % (b("season", "s1"),))
d0 = h.digests()
for other in (RULES[:2], RULES[::-1], [["lease", 11]] + RULES[1:]):
    check(err(b("award", "s1", other, "cyd", "lease")) == "ValueError", "other rules are a ValueError")
check(h.digests() == d0 and b("season", "s1") == want, "and write nothing")
check(b("award", "s2", [["lease", 1]], "Ada", "lease") is True and b("season", "s1") == want, "seasons are separate")
h.down()
b = Bed()
check(b("season", "s1") == want, "acknowledged awards are there after a reboot")
check(b("reset_season", "s1") is None and b("season", "s1") == {"rules": None, "players": []},
      "reset_season() drops awards and rules")
check(players(b, "s2") == [["Ada", ["lease"]]], "and only that season's")
r, w = writes(lambda: b("reset_season", "s1"))
check(r is None and w == (0, 0), "a reset of nothing is fine and writes nothing")
check(b("award", "s1", RULES[:1], "ada", "lease") is True, "a season can start again with other rules")

case("malformed score arguments")
b = Bed()
d0 = h.digests()
for bad in ("", "-a", "A", "a b", "a/b", "..", "../x", "a.b", "x" * 25, "\xe9", "a\x00", None, 1, b"a"):
    check([err(b(m, bad, *a)) for m, a in (("season", ()), ("reset_season", ()),
                                           ("award", (RULES, "ada", "lease")))] == [EINVAL] * 3,
          "season %r is EINVAL" % (bad,))
for bad in ("", "  ", "x" * 17, "a\n", "\x7f", "\xe9", None, 5, b"ada"):
    check(err(b("award", "s1", RULES, bad, "lease")) == EINVAL, "nickname %r is EINVAL" % (bad,))
for bad in (None, [], {}, "lease", [["lease"]], [["lease", 0]], [["lease", 101]], [["lease", True]], [["lease", 1.5]],
            [["../x", 1]], [[1, 1]], [["lease", 1], ["lease", 2]], [["c%d" % i, 1] for i in range(7)]):
    check(err(b("award", "s1", bad, "ada", "lease")) == EINVAL, "rules %r are EINVAL" % (bad,))
for bad in ("zones", "", None, 0, ["lease"]):
    check(err(b("award", "s1", RULES, "ada", bad)) == EINVAL, "challenge %r is EINVAL" % (bad,))
check(h.digests() == d0, "refused arguments write nothing")

case("full tables")
b = Bed()
six = [["challenge-name-%d" % i, 100] for i in range(6)]
for i in range(64):
    if b("award", "x" * 24, six, "\\" * 14 + "%02d" % i, six[0][0]) is not True:
        check(False, "award %d" % i)
r, w = writes(lambda: b("award", "x" * 24, six, "one more", six[0][0]))
check(err(r) == ENOSPC and w == (0, 0) and len(players(b, "x" * 24)) == 64, "the 65th player is ENOSPC")
for i in range(64):
    for c in six[1:]:
        b("award", "x" * 24, six, "\\" * 14 + "%02d" % i, c[0])
r = b("season", "x" * 24)
check([len(p[1]) for p in r["players"]] == [6] * 64, "64 players hold 6 awards each")
size = os.stat("/zeniba/ctf/s-" + "x" * 24 + ".json")[6]
check(size <= 4096, "the largest record is %d bytes, within one sector" % size)
b("reset_season", "x" * 24)
for i in range(63):
    b("award", "full", RULES, "player %d" % i, "lease")
_, w = writes(lambda: b("award", "full", RULES, "last", "lease"))
print("flash: an award in a season of 64 players: %d sector erases, %d programs" % w)
b("reset_season", "full")
total, n = [0, 0], 200
for i in range(n):
    _, w = writes(lambda: b("award", "w%d" % (i // 50), RULES, "p%d" % (i % 50), "lease"))
    total = [total[0] + w[0], total[1] + w[1]]
print("flash: %d awards in seasons of up to 50 players: %.2f sector erases and %.1f programs each"
      % (n, total[0] / n, total[1] / n))
for i in range(4):
    b("award", "t%d" % i, RULES, "ada", "lease")
r, w = writes(lambda: b("award", "ninth", RULES, "ada", "lease"))
check(err(r) == ENOSPC and w == (0, 0), "a ninth season is ENOSPC")
check(b("award", "t0", RULES, "bob", "lease") is True, "a full table still takes awards in its seasons")
b("reset_season", "t0")
check(b("award", "ninth", RULES, "ada", "lease") is True, "a reset makes room for a season")

case("full private volume")
b = Bed()
for i in range(50):  # a record too large to be kept in the folder's metadata
    b("award", "s1", RULES, "p%d" % i, "lease")
before = players(b)
i = 0
for size in (32768, 1024, 64):
    try:
        while True:
            with open("/fill%d" % i, "wb") as f:
                i += 1
                f.write(b"z" * size)
    except OSError:
        pass
r, w = writes(lambda: b("award", "s1", RULES, "bob", "lease"))
check(err(r) == ENOSPC and w == (0, 0) and len(before) == 50 and players(b) == before, "a full volume is ENOSPC with the record intact (%r)" % (r,))
h.down()
b = Bed()
check(players(b) == before, "also after a reboot")
b.cs._space = lambda root, blocks: None
r, w = writes(lambda: b("award", "s1", RULES, "bob", "lease"))
check(err(r) == EIO and players(b) == before, "running out of space after the first write is EIO (%r)" % (r,))
h.down()
b = Bed()
check(players(b) == before, "and the record is intact after a reboot")
for k in range(i):
    try:
        os.remove("/fill%d" % k)
    except OSError:
        pass
check(b("award", "s1", RULES, "bob", "lease") is True, "with space again the award succeeds")

case("a little space on the private volume")
b = Bed()
b("award", "s1", RULES, "ada", "lease")
i = 0
while os.statvfs("/")[3] > 7:
    with open("/fill%d" % i, "wb") as f:
        i += 1
        f.write(b"z" * 4096)
r, w = writes(lambda: b("award", "s1", RULES, "bob", "lease"))
check(err(r) == ENOSPC and w == (0, 0) and players(b) == [ADA],
      "fewer free blocks than an award may need is ENOSPC (%d, %r)" % (os.statvfs("/")[3], r))

case("writes that go wrong without an error")
real_write, fault = rp2.Flash.writeblocks, None


def writeblocks(flash, block, buf, *offset):
    if fault is None or not fault(buf):
        return real_write(flash, block, buf, *offset)


rp2.Flash.writeblocks = writeblocks  # before the boot: a mount keeps the method
b = Bed()
tok = b("save_settings", ONE, "none")
lost = []


def fault(buf):
    """The write with the document never reaches flash."""
    if bytes(buf[:len(TWO)]) == TWO:
        lost.append(1)
        return True


r = b("save_settings", TWO, tok)
fault = None
check(lost == [1] and err(r) == EIO and b("settings") == (ONE, tok),
      "a lost write of settings.new is EIO, with settings.json untouched (%r)" % (r,))


def fault(buf):
    """The write that ends the rename also damages the document. It is the
    folder's sector with the real name only."""
    names = [bytes(buf[i:i + 11]) for i in range(0, len(buf), 32)]
    if b"SETTIN~1JSO" in names and b"SETTINGSNEW" not in names:
        rp2.FLASH[bytes(rp2.FLASH).find(TWO)] ^= 1


r = b("save_settings", TWO, tok)
fault = None
check(err(r) == EIO and b("settings")[0] not in (ONE, TWO), "a settings.json that reads back wrong is EIO (%r)" % (r,))


class Short:
    """A file that takes one byte less than it is given."""

    def __init__(self, path, mode):
        self.f = open(path, mode)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.f.close()

    def close(self):
        self.f.close()

    def seek(self, *at):
        return self.f.seek(*at)

    def read(self, n):
        return self.f.read(n)

    def flush(self):
        self.f.flush()

    def write(self, data):
        return self.f.write(data[:-1])


b("award", "s1", RULES, "ada", "lease")
b.cs.open = Short
r = b("award", "s1", RULES, "bob", "lease")
del b.cs.open
check(err(r) == EIO and players(b) == [ADA], "a short write is EIO, with the record intact (%r)" % (r,))

case("one failed read of the private volume")
three = [ADA, ["bob", ["lease"]], ["eve", ["lease"]]]
real_read, reads = rp2.Flash.readblocks, [0, -1]


def readblocks(flash, block, buf, *offset):
    reads[0] += 1
    if reads[0] == reads[1]:
        return -5
    return real_read(flash, block, buf, *offset)


rp2.Flash.readblocks = readblocks
b = Bed()
for p in three:
    b("award", "s1", RULES, p[0], "lease")


def failing(at, fn):
    """fn's result if its read number at fails, and whether it had one."""
    reads[:] = [0, at]
    r = fn()
    reads[1] = -1
    return r, reads[0] >= at


def listing():
    """Another user of the volume, whose failed read leaves the cache."""
    try:
        os.stat("/zeniba")
        os.stat(SCORE)
    except OSError:
        pass


SCORE = "/zeniba/ctf/s-s1.json"
for what, before in (("inside the request", None), ("just before it", listing)):
    lost, at, more = [], 0, True
    while more:
        at += 1
        if before:
            more = failing(at, before)[1]
            r = b("award", "s1", RULES, "zoe", "lease")
        else:
            r, more = failing(at, lambda: b("award", "s1", RULES, "zoe", "lease"))
        got = players(b)
        if got != three + [["zoe", ["lease"]]] and not (err(r) == EIO and got == three):
            lost.append((at, r, got))
        rec = b.cs._load("s1")
        rec[1] = [[p[0], 1] for p in three]
        b.cs._store("s1", rec)
    check(at > 5 and not lost, "a failed read %s costs no award (%r)" % (what, lost[:2]))
lost, at, more = [], 0, True
while more:
    at += 1
    more = failing(at, listing)[1]
    r = b("reset_season", "s1")
    if err(r) is None and players(b) != []:
        lost.append(at)
    b.cs._store("s1", [RULES, [["ada", 1]]])
check(at > 5 and not lost, "after a failed read reset_season() does not call a record gone that is there (%r)" % (lost,))
rp2.Flash.readblocks = real_read


class Listing:
    """os, with a listing of its own."""

    def __init__(self, fn):
        self.ilistdir, self.scans = fn, 0

    def __getattr__(self, name):
        return getattr(os, name)


def told(fn):
    """The award of a ninth season while fn(scan) gives the listing."""
    def ilistdir(path):
        fake.scans += 1
        return fn(fake.scans)

    fake = Listing(ilistdir)
    b.cs.os = fake
    try:
        r, w = writes(lambda: b("award", "ninth", RULES, "ada", "lease"))
    finally:
        b.cs.os = os
    if r is True:
        b("reset_season", "ninth")
    return err(r) or r, w, fake.scans


def unreadable(n):
    raise OSError(EIO)


EIGHT = [("s-%d.json" % i, 0x8000, 0, 9) for i in range(8)]
r = told(unreadable)
check(r[:2] == (EIO, (0, 0)), "a folder that cannot be listed is EIO, not an empty table (%r)" % (r,))
r = told(lambda n: iter(EIGHT[n % 2:]))
check(r == (EIO, (0, 0), b.cs.SCANS), "a listing that never agrees with itself is EIO after a few scans (%r)" % (r,))
r = told(lambda n: iter(EIGHT[:7] if n == 1 else EIGHT))
check(r == (ENOSPC, (0, 0), 3), "one scan that leaves a season out is not believed (%r)" % (r,))
r = told(lambda n: iter(EIGHT[:7] + EIGHT[6:7]))
check(r[0] is True, "a season listed twice counts once (%r)" % (r,))

case("damaged score records")
b = Bed()
b("award", "s1", RULES, "ada", "lease")
path = "/zeniba/ctf/s-s1.json"
good = h.read(path)
crc = b.cs._crc


def signed(body):
    return crc(body) + body


for what, data in (
        ("empty", b""), ("cut", good[:-1]), ("one bit", good.replace(b"ada", b"adb")),
        ("not JSON", signed(b"{")), ("an object", signed(b"{}")), ("version 2", signed(good[8:].replace(b"[1,", b"[2,", 1))),
        ("no player", signed(b'[1,[["lease",10]],[]]')), ("an unknown award", signed(b'[1,[["lease",10]],[["ada",2]]]')),
        ("a nickname with a line break", signed(b'[1,[["lease",10]],[["a\\nb",1]]]')),
        ("a nickname of 17 characters", signed(b'[1,[["lease",10]],[["' + b"x" * 17 + b'",1]]]')),
        ("a player twice", signed(b'[1,[["lease",10]],[["ada",1],["ADA",1]]]')), ("too large", good + b" " * 4096)):
    with open(path, "wb") as f:
        f.write(data)
    d0 = h.digests()
    check(err(b("season", "s1")) == EIO and err(b("award", "s1", RULES, "bob", "lease")) == EIO and h.digests() == d0,
          "a damaged record (%s) is EIO and is not overwritten" % what)
check(b("award", "s2", RULES, "ada", "lease") is True, "other seasons go on")
check(b("reset_season", "s1") is None and players(b) == [], "reset_season() removes a damaged record")

case("unavailable private volume")
h.down()
for i in range(0, h.PRIVATE[1], 101):
    rp2.FLASH[h.PRIVATE[0] + i] = 0x33
b = Bed()
r, w = writes(lambda: (b("season", "s1"), b("award", "s1", RULES, "ada", "lease"), b("reset_season", "s1")))
check([err(x) for x in r] == [ENODEV] * 3 and w == (0, 0), "every score call is ENODEV and nothing is written")
check(type(b("save_settings", ONE, "none")) is str, "settings work without the private volume")

# ---- the queue ----


def error(fn, *args):
    try:
        fn(*args)
    except OSError as e:
        return e.errno
    return None


case("requests")
b = Bed()
st, sv = b.st, b.sh.z
check(sv.posts == [(1, 7, EV_STORE, 0)], "the hand-over posts EV_STORE with 0 (%r)" % (sv.posts,))
del sv.posts[:]
d0 = h.digests()
ns = [st.award("q", RULES, "p%d" % i, "lease") for i in range(4)]
check(len(set(ns)) == 4 and min(ns) > 0 and h.digests() == d0, "four requests get four numbers and write nothing yet")
check(error(st.settings) == EBUSY, "a fifth is EBUSY")
check(error(st.result, ns[0]) == EAGAIN, "result() before the work is done is EAGAIN")
b.sh.step()
check(sv.posts == [(1, 7, EV_STORE, ns[0])], "one step does the oldest request only (%r)" % (sv.posts,))
check(error(st.settings) == EBUSY, "a result not yet taken still counts")
check(st.result(ns[0]) is True and error(st.result, ns[0]) == EINVAL, "result() gives the value once")
n5 = st.season("q")
for _ in range(4):
    b.sh.step()
check([p[3] for p in sv.posts] == ns + [n5], "requests run in order, also in a slot used again")
check([p[0] for p in st.result(n5)["players"]] == ["p0", "p1", "p2", "p3"], "the later read sees every earlier award")
check([st.result(n) for n in ns[1:]] == [True] * 3, "results wait until they are taken")
check([error(st.result, n) for n in (0, -1, 99, None, "1")] == [EINVAL] * 5, "an unknown number is EINVAL")
del sv.posts[:]
sv.full = 3
n = st.settings()
for _ in range(3):
    b.sh.step()
check(sv.posts == [], "a full event queue takes no event")
b.sh.step()
b.sh.step()
check(sv.posts == [(1, 7, EV_STORE, n)], "the event is posted again until it is taken, once (%r)" % (sv.posts,))
st.result(n)
del sv.posts[:]
sv.full = 2
n = st.settings()
b.sh.step()
st.result(n)
ns = [st.settings() for _ in range(4)]
for _ in range(6):
    b.sh.step()
check([p[3] for p in sv.posts] == [n] + ns, "an event still due is not lost when its slot is used again (%r)" % (sv.posts,))
for n in ns:
    st.result(n)
rules = [["lease", 10]]
n = st.award("copy", rules, "ada", "lease")
rules[0][1] = 99
b.sh.step()
st.result(n)
check(b("season", "copy")["rules"] == [["lease", 10]], "arguments are copied when the call is made")
real = b.cs.season
b.cs._score_file = None
r = b("season", "q")
check(err(r) == EIO and b("settings")[0] is None, "an unexpected exception is EIO for the worker, and the hook goes on")

b = Bed()
real = b.cs._space


def refused(*args):
    raise OSError(1)


b.cs._space = refused
r = b("award", "q", RULES, "zoe", "lease")
b.cs._space = real
check(err(r) == EIO, "an errno that no call documents is EIO, also before the first write (%r)" % (r,))

case("no memory")


def boom(*args):
    raise MemoryError


def raised(fn, *args):
    """The exception's type, or None. Allocates nothing before it returns."""
    try:
        fn(*args)
    except BaseException as e:  # noqa: BLE001
        return type(e)


b = Bed()
sv, hook = b.sh.z, b.sh.hooks["step"]
real = b.cs.award


def locked(*args):
    r = real(*args)
    micropython.heap_lock()
    return r


def locked_boom(*args):
    real(*args)
    micropython.heap_lock()
    raise MemoryError


for what, fn, want in (("ends", locked, True), ("fails", locked_boom, EIO)):
    b.cs.award = fn
    n = b.st.award("mem", RULES, what, "lease")
    del sv.posts[:]
    sv.posts = tuple(sv.posts)  # the stand-in's post() needs memory too
    raised(hook)
    micropython.heap_unlock()
    b.cs.award = real
    sv.posts = []
    b.sh.step()
    b.sh.step()
    try:
        r = b.st.result(n)
    except OSError as e:
        r = e.errno
    check(r == want and sv.posts == [(1, 7, EV_STORE, n)] and what in [p[0] for p in players(b, "mem")],
          "no memory from the moment the work %s: a result and one event (%r, %r)" % (what, r, sv.posts))
for what, exc in (("no memory", MemoryError), ("an interrupt", KeyboardInterrupt)):
    def stop(*args):
        real(*args)
        raise exc

    b.cs.award, b.sh.log = stop, boom
    n = b.st.award("mem", RULES, what, "lease")
    del sv.posts[:]
    raised(hook)
    b.cs.award = real
    b.sh.step()
    check(error(b.st.result, n) == EIO and sv.posts == [(1, 7, EV_STORE, n)],
          "%s after the work, and none for the log: EIO and one event (%r)" % (what, sv.posts))
n = b.st.award("mem", [["lease", 1]], "ada", "lease")
post, sv.post = sv.post, boom
del sv.posts[:]
raised(hook)
raised(hook)
sv.post = post
b.sh.step()
b.sh.step()
check(sv.posts == [(1, 7, EV_STORE, n)] and raised(b.st.result, n) is ValueError,
      "post() without memory: the event stays due (%r)" % (sv.posts,))
real, b.cs.season = b.cs.season, boom
n = b.st.season("mem")
b.cs.season = real
b.sh.step()
b.cs.OSError = lambda *a: OSError()  # as MicroPython does without memory, see nomem.py
first = raised(b.st.result, n)
del b.cs.OSError
check(first is MemoryError and error(b.st.result, n) == EIO, "result() without memory for the error can be called again")


class Full:
    """The worker's modules, with no memory for one more."""

    __setitem__ = boom


b.sh.procs[1], sv.gen, sv.mods = Proc(8, "ctf"), 8, Full()
del sv.posts[:]
first = raised(hook)
sv.mods, sv.post = {}, boom
second = raised(hook)
sv.post = post
for _ in range(3):
    b.sh.step()
check(first is second is MemoryError and len(sv.mods) == 1 and sv.posts == [(1, 8, EV_STORE, 0)],
      "the hand-over is made again if memory ran out in it or in its post, and told once (%r)" % (sv.posts,))

case("a worker that is starting")
b = Bed()
sv = b.sh.z
b.sh.procs[1], sv.gen, sv.ph, sv.mods = Proc(8, "ctf"), 8, 1, {}
b.sh.step()
check(sv.mods == {} and sv.posts[1:] == [], "nothing is handed over before start() has returned")
sv.ph = 2
b.sh.step()
check(len(sv.mods) == 1 and sv.posts[1:] == [(1, 8, EV_STORE, 0)], "and once it has, the store and its event")

case("a stopped worker")
b = Bed()
st, sv = b.st, b.sh.z
n1, n2 = st.award("s1", RULES, "ada", "lease"), st.award("s1", RULES, "bob", "lease")
b.sh.step()
b.sh.procs[1], sv.gen, sv.ph = None, 0, 0
del sv.posts[:]
b.sh.hooks["notice"](None)
b.sh.step()
b.sh.procs[1], sv.gen, sv.ph = Proc(8, "ctf"), 8, 2
sv.mods = {}
for _ in range(3):
    b.sh.step()
new = sv.mods["zeniba_ctfstore"]
check(new is not st and sv.posts == [(1, 8, EV_STORE, 0)], "the next instance gets its own store and no old event (%r)" % (sv.posts,))
check(new._ask != st._ask and error(new.result, n1) == EINVAL, "and none of the old requests")
b.st = new
check(players(b) == [ADA], "the request that had run is kept, the one that had not is dropped (%r)" % (players(b),))
n = new.award("s1", RULES, "cyd", "lease")
d0 = h.digests()
sv.ph = 4
b.sh.step()
check(error(new.result, n) == EAGAIN and h.digests() == d0, "a worker that is stopping runs no more requests")
check(not any("ada" in s or "s1" in s for s in b.sh.lines), "no log line has a nickname")

case("one failed read and the number of seasons")  # last, because it takes longest
rp2.Flash.readblocks = readblocks
b = Bed()
for i in range(7):
    b("award", "a-longer-name-%d" % i, RULES, "ada", "lease")
wrong, at, more, before = [], 0, True, True
while more or before:
    at += 1
    if before:
        before = failing(at, listing)[1]
        r = b("award", "eighth", RULES, "ada", "lease")
        if r is not True and err(r) != EIO:
            wrong.append((at, "before", r))
        b("reset_season", "eighth")
    r, more = failing(at, lambda: b("award", "eighth", RULES, "ada", "lease"))
    if r is not True and err(r) != EIO:
        wrong.append((at, "inside", r))
    b("reset_season", "eighth")
check(at > 5 and not wrong, "with 7 seasons a failed read never says that the table is full (%r)" % (wrong[:3],))
b("award", "eighth", RULES, "ada", "lease")
wrong, at, more, before = [], 0, True, True
while more or before:
    at += 1
    if before:
        before = failing(at, listing)[1]
        r = b("award", "ninth", RULES, "ada", "lease")
        if err(r) not in (ENOSPC, EIO):
            wrong.append((at, "before", r))
    r, more = failing(at, lambda: b("award", "ninth", RULES, "ada", "lease"))
    if err(r) not in (ENOSPC, EIO) or players(b, "ninth"):
        wrong.append((at, "inside", r))
    b("reset_season", "ninth")
check(at > 5 and not wrong, "with 8 seasons a failed read never makes room for a ninth (%r)" % (wrong[:3],))
rp2.Flash.readblocks = real_read

h.finish("store")

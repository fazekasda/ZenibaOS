# SPDX-License-Identifier: Apache-2.0
#
# S03 host fixture: the boot selection in the private littlefs. Power is cut
# at every erase and program of a save, whole and half done; the flash
# service refuses a save at several points; reads fail transiently and
# persistently; the record is malformed. After each, a reboot through the
# image's _boot_fat.py must see the previous selection or the new one, write
# nothing while mounting and loading, and accept the next save.
# docs/volumes.md, "Boot selection", lists the cases.
import os

from s03_harness import (
    ENODEV, PRIVATE, PUBLIC, TAIL, boot, case, check, digest, digests, down, errno_of, finish,
    make_vendor_fat, read, writes,
)
import rp2

OLD = ("clock", "weather")
NEW = ("tennis", None)
THIRD = ("menu", "weather")


def pair(sel):
    return (sel["foreground"], sel["worker"])


# ---- defaults, validation, a plain save ----
case("no saved selection")
make_vendor_fat()
b = boot()
w0 = writes()
sel = b.st.load()
check(sel["source"] == b.st.DEFAULT and pair(sel) == (None, None) and sel["reason"] == "no saved selection",
      "fresh private volume: defaults, no foreground, no worker (%r)" % (sel,))
check(writes() == w0, "load() writes nothing")
d0 = digests()
for fg, wk in (("", None), (".", None), ("..", None), ("a/b", None), ("a\\b", None), ("x" * 65, None),
               (5, None), ("clock", "a\nb"), ("clock", ""), ("clock", b"bytes")):
    try:
        b.st.save(fg, wk)
        check(False, "save(%r, %r) refused" % (fg, wk))
    except ValueError:
        check(digests() == d0, "save(%r, %r) refused with ValueError, nothing written" % (fg, wk))
check(b.st.valid_name("x" * 64) and b.st.valid_name("ünïcode") and b.st.valid_name(None),
      "64-byte, non-ASCII and None names are valid")
pub0, tail0 = digest(PUBLIC), digest(TAIL)
check(pair(b.st.save(*OLD)) == OLD and pair(b.st.load()) == OLD, "save and load on the same mount")
check(pair(b.st.save("clock", None)) == ("clock", None), "worker None saves")
check(digest(PUBLIC) == pub0 and digest(TAIL) == tail0, "a save writes the private partition only")
b.st.save(*OLD)
down()
b = boot()
sel = b.st.load()
check(sel["source"] == b.st.SAVED and pair(sel) == OLD and b.writes == 0,
      "after a reboot the selection loads, the boot wrote nothing (%r)" % (sel,))
check(sorted(os.listdir(b.st.SELECTION_DIR)) == ["selection.json"], "only selection.json is left")
base = bytes(rp2.FLASH)
down()

# ---- power lost at every operation of a save ----


def cut_sweep(start, old, name):
    """From flash image `start`, whose saved selection is `old`, cuts power
    before each erase and program of saving NEW, whole and half done."""
    outcomes = []
    for partial in (False, True):
        seen_new = False
        for k in range(400):
            rp2.FLASH[:] = start
            pub0 = digest(PUBLIC)
            b = boot()
            rp2.cut["after"], rp2.cut["partial"], rp2.cut["hits"] = k, partial, 0
            try:
                b.st.save(*NEW)
                ok = True
            except OSError:
                ok = False
            hit = rp2.cut["hits"] > 0
            rp2.cut["after"] = -1
            d0 = digests()
            b = boot()
            sel = b.st.load()
            label = "%s, cut after %d%s" % (name, k, " (half done)" if partial else "")
            got = pair(sel) if sel["source"] == b.st.SAVED else ("default", sel["reason"])
            check(got in (old, NEW), "%s: the reboot loads the old or the new selection (%r)" % (label, got))
            check(b.writes == 0 and digests() == d0, "%s: mount and load wrote nothing" % label)
            check(d0[0] == pub0, "%s: the public partition untouched by the save" % label)
            if seen_new:
                check(got == NEW, "%s: once a cut point gives the new selection, later ones do too" % label)
            seen_new = seen_new or got == NEW
            if ok and hit:
                check(False, "%s: a save that lost power must not return" % label)
            if ok:
                check(got == NEW, "%s: a save that returned is the one that loads" % label)
            # The next save on the rebooted badge succeeds and survives a reboot.
            check(pair(b.st.save(*THIRD)) == THIRD, "%s: the next save succeeds" % label)
            down()
            b = boot()
            check(pair(b.st.load()) == THIRD and b.writes == 0, "%s: and loads after another reboot" % label)
            down()
            outcomes.append("%d%s:%s%s" % (k, "h" if partial else "", "new" if got == NEW else "old",
                                          "" if hit else "(no cut)"))
            if not hit:
                break
        check(seen_new, "%s%s: the commit point was reached" % (name, " (half done)" if partial else ""))
    check(sum(1 for o in outcomes if "no cut" in o) == 2 and sum(1 for o in outcomes if ":old" in o) >= 2,
          "%s: every operation of the save interrupted in both modes (%d cases)" % (name, len(outcomes)))
    print("     %s: %s" % (name, " ".join(outcomes)))
    return len(outcomes)


case("power lost at every erase and program of a save")
cut_sweep(base, OLD, "inline save")

case("power lost at every operation of a save that compacts the metadata")
# Save until the next save needs an erase: littlefs then compacts or
# relocates the directory's metadata pair inside the commit.
rp2.FLASH[:] = base
b = boot()
start, before = None, OLD
for n in range(300):
    snap = bytes(rp2.FLASH)
    e0 = rp2.counts["erase"]
    sel = ("app%d" % n, "worker%d" % (n % 7))
    b.st.save(*sel)
    if rp2.counts["erase"] > e0 and n > 0:
        start = snap
        break
    before = sel
down()
check(start is not None, "found a save that erases (after %d saves)" % n)
if start is not None:
    rp2.FLASH[:] = start
    b = boot()
    check(pair(b.st.load()) == before, "the compacting save starts from %r" % (before,))
    down()
    cases = cut_sweep(start, before, "compacting save")
    check(cases > 8, "the compacting save has more cut points than the inline one (%d)" % cases)

# ---- the flash service refuses part of a save (transient EBUSY) ----
for after in (0, 1, 2, 4, 8):
    case("save refused by the flash service after %d operations" % after)
    rp2.FLASH[:] = base
    b = boot()
    rp2.refuse["after"], rp2.refuse["count"] = after, 10 ** 6
    try:
        b.st.save(*NEW)
        failed = None
    except OSError as e:
        failed = e
    rp2.refuse["count"] = 0
    refused = rp2.counts["refused"]
    if failed is None:
        check(refused == 0 and pair(b.st.load()) == NEW, "refused after %d: the save finished first" % after)
    else:
        check(failed.errno in (5, 16), "refused after %d: save raises EBUSY or EIO (%r)" % (after, failed))
        check(pair(b.st.load()) == OLD and pair(b.st.current()) == OLD,
              "refused after %d: the old selection loads on the same mount" % after)
        check(pair(b.st.save(*NEW)) == NEW, "refused after %d: the retry on the same mount succeeds" % after)
    down()
    b = boot()
    check(pair(b.st.load()) == NEW and b.writes == 0, "refused after %d: a reboot loads the retried save" % after)
    down()

# ---- reads that fail ----
case("one failed read while loading")
rp2.FLASH[:] = base
b = boot()
# Each attempt opens and reads the file afresh; fail the first attempt's
# reads of the private partition.
rp2.flaky["reads"], rp2.flaky["first"], rp2.flaky["last"] = 1, PRIVATE[0] // 4096, (PRIVATE[0] + PRIVATE[1]) // 4096 - 1
w0 = writes()
sel = b.st.load()
print("     transient load: %d failed reads consumed" % rp2.flaky["hits"])
check(rp2.flaky["hits"] == 1 and sel["source"] == b.st.SAVED and pair(sel) == OLD,
      "transient read failure: retried, the saved selection loads (%r)" % (sel,))
check(writes() == w0, "transient read failure: nothing written")
down()

case("reads of the private partition keep failing while loading")
rp2.FLASH[:] = base
b = boot()
rp2.flaky["reads"], rp2.flaky["first"], rp2.flaky["last"] = 10 ** 6, PRIVATE[0] // 4096, (PRIVATE[0] + PRIVATE[1]) // 4096 - 1
d0 = digests()
sel = b.st.load()
check(sel["source"] == b.st.DEFAULT and "unreadable" in sel["reason"] and digests() == d0,
      "persistent read failure: defaults with the reason, nothing written (%r)" % (sel,))
rp2.flaky["reads"] = 0
check(pair(b.st.load()) == OLD, "persistent read failure cleared: the saved selection loads again")
down()

# ---- malformed records: defaults, never rewritten ----
BAD = (
    (b"not json", "not JSON"),
    (b"[1, 2]", "not a JSON object"),
    (b'{"v": 2, "foreground": "clock", "worker": null}', "unsupported version"),
    (b'{"v": 1, "foreground": "../x", "worker": null}', "invalid package name"),
    (b'{"v": 1, "foreground": 7, "worker": null}', "invalid package name"),
    (b'{"v": 1, "foreground": "clock", "worker": null, "pad": "' + b"x" * 600 + b'"}', "larger than"),
    (b"", "not JSON"),
)
for data, why in BAD:
    case("malformed record: " + why)
    rp2.FLASH[:] = base
    b = boot()
    with open(b.st.SELECTION_FILE, "wb") as f:
        f.write(data)
    down()
    b = boot()
    d0 = digests()
    sel = b.st.load()
    check(sel["source"] == b.st.DEFAULT and pair(sel) == (None, None) and why in sel["reason"],
          "%s: defaults with the reason (%r)" % (why, sel["reason"]))
    check(digests() == d0 and read(b.st.SELECTION_FILE) == data, "%s: the file is left as it was" % why)
    check(pair(b.st.save(*NEW)) == NEW, "%s: an explicit save replaces it" % why)
    down()

# ---- the private volume is not mounted ----
case("private volume unmounted", private=False)
make_vendor_fat()
for i in range(0, PRIVATE[1], 101):
    rp2.FLASH[PRIVATE[0] + i] = 0x33
b = boot()
d0 = digests()
check(b.private[0] == b.zs.UNMOUNTED and b.writes == 0, "unknown private data: unmounted, nothing written")
sel = b.st.load()
check(sel["source"] == b.st.DEFAULT and "not mounted" in sel["reason"], "unmounted: defaults (%r)" % (sel,))
check(errno_of(lambda: b.st.save(*NEW)) == ENODEV and digests() == d0, "unmounted: save refused, nothing written")
down()

finish("selection_commit")

# SPDX-License-Identifier: Apache-2.0
#
# CTF05 fixture: power cuts and refused flash operations at every write of
# a settings save, an award and a season reset (docs/ctf-store.md, "Power
# cuts").
#
#   micropython -X heapsize=96M cuts.py <src> <fakes> <volumes test dir>
#
# Prints "cuts: ok".
from ctfkit import (ADA, BOB, EIO, FILES, JSON, NEW, ONE, RULES, TWO, Bed, case, check, err, h, players, rp2, stored, usb,
                    writes)


class Tap:
    """Watches every write of a whole sector, which is how FAT writes: an
    erase and a program in one call. `erased` cuts the power between the
    two at that write, which rp2.cut cannot."""

    def __init__(self):
        self.places, self.erased = [], -1
        real = rp2.Flash.writeblocks

        def writeblocks(flash, block, buf, offset=None):
            if offset is None:
                a = flash.base + block * h.SECTOR
                fat, root = h.fat_root_block() * h.SECTOR - 1, h.fat_root_block() * h.SECTOR
                self.places.append("dir" if a == root or bytes(buf[:11]) == b".          " else
                                   "fat" if a <= fat else "data")
                if len(self.places) - 1 == self.erased:
                    rp2._s02._erase(a, len(buf))
                    rp2.cut["after"], rp2.cut["partial"], rp2.cut["hits"] = 0, False, 1
                    return -5
            return real(flash, block, buf, offset)

        rp2.Flash.writeblocks = writeblocks


tap = Tap()

# ---- power cuts and refusals at every write of a settings save ----


def reported(b):
    """What a boot with a damaged volume shows of the package."""
    if b.b.zv.needs_recovery():
        return "recovery"
    try:
        kept = [h.read("/system/" + n) for n in sorted(FILES)] == [FILES[n] for n in sorted(FILES)]
    except OSError:
        kept = False
    return "mounted" if kept else "no app"


def shown(r, old, new):
    if err(r):
        return "error %s" % err(r)
    return "old" if r[0] == old else "new" if r[0] == new else "other %r" % (r[0],)


def settings_sweep(label, prepare, old):
    """Every sector replacement of one save of TWO: the power cut before
    it, half way into it and between its erase and its program, and the
    flash service refusing it. A replacement of a directory or allocation
    sector that is cut inside promises nothing: what the boot then reports
    is printed and only the scores are checked."""
    case("settings sweep: " + label)
    b = Bed()
    prepare(b)
    h.down()
    base = bytes(rp2.FLASH)
    for how in ("cut", "half", "erased", "refused", "one refused"):
        seen = []
        for k in range(100):
            rp2.FLASH[:] = base
            b = Bed()
            tok = b("settings")[1]
            tap.places, tap.erased, rp2.cut["hits"] = [], -1, 0
            if how == "erased":
                tap.erased = k
            elif how in ("cut", "half"):
                rp2.cut["after"], rp2.cut["partial"], rp2.cut["hits"] = k, how == "half", 0
            else:
                rp2.refuse["after"], rp2.refuse["count"] = k, 1 if how == "one refused" else 1000
            n0 = rp2.counts["refused"]
            r = b("save_settings", TWO, tok)
            hit = rp2.cut["hits"] > 0 or rp2.counts["refused"] > n0
            rp2.cut["after"], rp2.refuse["count"], tap.erased = -1, 0, -1
            place = tap.places[k] if hit else None
            tag = "%s, %s at %d" % (label, how, k)
            if not hit:
                check(err(r) is None and b("settings") == (TWO, r), tag + ": no fault left, the save completes")
                if how == "cut":
                    print("sectors, %s: %s" % (label, " ".join(tap.places)))
                break
            check(err(r) in (EIO, None) and (err(r) or b("settings")[0] == TWO), tag + ": EIO, or a save that holds (%r)" % (r,))
            if how == "one refused" and err(r):
                now = shown(b("settings"), old, TWO)
                check(now in ("old", "new"), tag + ": reading again tells old or new (%s)" % now)
            h.down()
            b = Bed()
            check(players(b, "keep") == [["ada", ["lease"]]], tag + ": the scores are intact")
            if how in ("half", "erased") and place != "data":
                seen.append("%s:%s" % (place, reported(b)))
            else:
                r2, w = writes(lambda: b("settings"))
                got = shown(r2, old, TWO)
                check(w == (0, 0), tag + ": reading writes nothing")
                check(got == "old" if how in ("half", "erased") else got in ("old", "new"),
                      tag + ": the next boot has a whole document (%s)" % got)
                check(err(r) is not None or got == "new", tag + ": a save that returned is kept")
                r = b("save_settings", TWO, b("settings")[1])
                check(err(r) is None and stored(JSON) == TWO and stored(NEW) is None, tag + ": the next save succeeds")
                seen.append(got)
        else:
            check(False, label + ": the sweep ended")
        print("outcomes, %s, %s: %s" % (label, how, " ".join(seen)))
        check("old" in seen and ("new" in seen or how in ("half", "erased")), label + ", " + how + ": the outcomes occur")
        h.down()


def with_one(b):
    b("award", "keep", RULES, "ada", "lease")
    b("save_settings", ONE, "none")


def only_new(b):
    with_one(b)
    h.down()
    usb(JSON, None)
    usb(NEW, ONE)


settings_sweep("over a file", with_one, ONE)
settings_sweep("first save", lambda b: b("award", "keep", RULES, "ada", "lease"), None)
settings_sweep("from settings.new alone", only_new, ONE)


def torn_new(b):
    b("award", "keep", RULES, "ada", "lease")
    h.down()
    usb(NEW, ONE[:-3])


# A settings.new that is no document is overwritten, never promoted.
settings_sweep("over a broken settings.new alone", torn_new, None)

# ---- power cuts and refusals at every write of an award and a reset ----


def score_sweep(label, prepare, act, old, new):
    case("score sweep: " + label)
    b = Bed()
    prepare(b)
    h.down()
    base = bytes(rp2.FLASH)
    for how in ("cut", "half", "refused", "one refused"):
        seen = []
        for k in range(100):
            rp2.FLASH[:] = base
            b = Bed()
            if how in ("cut", "half"):
                rp2.cut["after"], rp2.cut["partial"], rp2.cut["hits"] = k, how == "half", 0
            else:
                rp2.refuse["after"], rp2.refuse["count"] = k, 1 if how == "one refused" else 1000
            n0 = rp2.counts["refused"]
            r = act(b)
            hit = rp2.cut["hits"] > 0 or rp2.counts["refused"] > n0
            rp2.cut["after"], rp2.refuse["count"] = -1, 0
            tag = "%s, %s at %d" % (label, how, k)
            if not hit:
                check(err(r) is None and players(b) == new, tag + ": no fault left, it completes")
                break
            check(err(r) in (EIO, None), tag + ": EIO or done (%r)" % (r,))
            if how == "one refused":
                now = players(b)
                check(now in (old, new) and (err(r) or now == new), tag + ": reading again tells old or new")
            h.down()
            b = Bed()
            got = players(b)
            check(got in (old, new), tag + ": the next boot has the old or the new record (%r)" % (got,))
            check(err(r) is not None or got == new, tag + ": what was acknowledged is kept")
            check(err(act(b)) is None and players(b) == new, tag + ": repeating it ends in the new record")
            seen.append("old" if got == old else "new")
        else:
            check(False, label + ": the sweep ended")
        print("outcomes, %s, %s: %s" % (label, how, " ".join(seen)))
        h.down()


score_sweep("first award", lambda b: None, lambda b: b("award", "s1", RULES, "ada", "lease"), [], [ADA])
score_sweep("second player", lambda b: b("award", "s1", RULES, "ada", "lease"),
            lambda b: b("award", "s1", RULES, "bob", "lease"), [ADA], [ADA, BOB])
MANY = [["p%d" % i, ["lease"]] for i in range(50)]
score_sweep("51st player", lambda b: [b("award", "s1", RULES, p[0], "lease") for p in MANY],
            lambda b: b("award", "s1", RULES, "bob", "lease"), MANY, MANY + [BOB])
score_sweep("reset", lambda b: b("award", "s1", RULES, "ada", "lease"), lambda b: b("reset_season", "s1"), [ADA], [])

h.finish("cuts")
